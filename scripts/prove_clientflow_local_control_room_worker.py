"""Actual isolated-worker Chromium proof with synthetic data; hosted CI only."""
import argparse
import asyncio
import hashlib
import os
from pathlib import Path
import subprocess
import socket
import sys
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/"client/runtime"))
from clientflow_runtime import local_control_room_assets as assets
from clientflow_runtime import local_control_room_worker as worker
from clientflow_runtime.local_control_room_agent import exchange
from clientflow_runtime.local_control_room_wire import projection_digest
from clientflow_runtime.native_rdp_qualification_wire import Wire
from prove_clientflow_native_rdp_browser_start import ci_browser


def sample(sequence):
    measured = "2026-12-12T12:00:00Z" if sequence == 1 else "2026-12-12T12:00:21Z"
    sampled = "2026-12-12T12:00:01Z" if sequence == 1 else "2026-12-12T12:00:22Z"
    return {"schema_version": 2, "sequence": sequence, "sampled_at": sampled,
            "media": {"generation_id": "fixture-generation", "generation_state": "running",
                      "generation_current": True, "agent_fresh": True, "media_recent": True,
                      "producer_state": "running", "sequence": sequence,
                      "last_manifest_at": measured, "last_upload_at": measured, "agent_reported_at": measured},
            "scope": {"runtime_commit": "a"*40, "source_commit": "b"*40,
                      "release_id": "clientflow-1.4.15-seq-1265", "client_id": 3, "epoch": "c"*64},
            "browser_qualification": False, "physical_qualification": False,
            "deployment_authorized": False, "promotion_authorized": False,
            "private_fields": {"active_network_type": "LAN", "active_network_ip": f"192.0.2.{sequence}",
                               "active_network_interface": "eth0", "kiosk_url": "https://example.invalid/kiosk"},
            "control": {"client_id": 3, "client_version": "1.4.15", "ubuntu_version": "26.04",
                "network_status": "ok", "network_has_connection": True, "browser_fullscreen": "fullscreen",
                "system_timezone": "Europe/Copenhagen", "ntp_enabled": True, "ntp_synchronized": True,
                "browser_refresh_interval_sec": 60,
                "presence": {"is_online": True, "system": {"is_online": True},
                             "status": {"reported_at": measured, "status_reported_at": measured}},
                "diagnostics": {"uptime": str(sequence*120), "updated_at": measured, "client_time_utc": measured,
                                "services": {k: "active" for k in ("service_clientflow_status",
                                     "service_browser_guard_status", "service_remote_terminal_status",
                                     "service_remote_desktop_status")}},
                "ubuntu_update_inventory": {"state": "known", "error": None,
                                            "update_count": 0 if sequence == 1 else 3},
                "firmware": {"supported": True, "error": None, "stale": False,
                             "update_count": 0 if sequence == 1 else 1,
                             "update_available": sequence == 2}}}


async def prove(raw):
    digest = hashlib.sha256(raw).hexdigest()
    assets.validate_archive(raw, size=len(raw), sha256=digest)
    calls = []
    processes = []
    real_spawn = subprocess.Popen

    async def read_second():
        calls.append(time.monotonic())
        # Exercise pending retry as well as a genuinely advancing second read.
        return None if len(calls) == 1 else sample(2)

    def spawn(args, **kwargs):
        assert "--no-sandbox" not in args and args[-1] == "about:blank"
        process = real_spawn([args[0], "--no-sandbox", *args[1:]], **kwargs)
        processes.append(process)
        return process

    left, right = socket.socketpair()
    agent = Wire(*(await asyncio.open_connection(sock=left)))
    browser = Wire(*(await asyncio.open_connection(sock=right)))

    async def serve():
        try:
            await worker.serve_job(browser, startup_timeout=90)
        finally:
            await browser.close()

    with patch.object(worker, "trusted_chrome", ci_browser), patch.object(worker.subprocess, "Popen", spawn):
        task = asyncio.create_task(serve())
        try:
            result = await exchange(agent, raw, digest, sample(1), read_second,
                                    deadline=time.monotonic()+150)
            await task
        finally:
            await agent.close()
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    domains = {k: True for k in ("system", "network", "configuration", "diagnostics", "update_inventory")}
    assert result == {"schema_version": 2, "first_domains": domains, "last_domains": domains,
                      "same_document_verified": True,
                      "rendered_first": True, "rendered_second": True, "measured_pair": True,
                      "cleanup_verified": True, "browser_qualification": False, "physical_qualification": False,
                      "deployment_authorized": False, "promotion_authorized": False,
                      "first_projection_sha256": projection_digest(sample(1)),
                      "last_projection_sha256": projection_digest(sample(2))}
    assert len(calls) == 2 and calls[1]-calls[0] >= 4
    assert len(processes) == 1 and processes[0].poll() is not None
    print("LOCAL_CONTROL_ROOM_REAL_WORKER=PASS (synthetic only; physical qualification=false)")


if __name__ == "__main__":
    if os.environ.get("GITHUB_ACTIONS") != "true":
        raise SystemExit("Only run this synthetic proof in hosted CI")
    parser = argparse.ArgumentParser()
    parser.add_argument("--archive", required=True, type=Path)
    args = parser.parse_args()
    with args.archive.open("rb") as stream:
        raw = stream.read(assets.MAX_ARCHIVE+1)
    if not 0 < len(raw) <= assets.MAX_ARCHIVE:
        raise SystemExit("Qualification archive size differs")
    asyncio.run(asyncio.wait_for(prove(raw), timeout=160))
