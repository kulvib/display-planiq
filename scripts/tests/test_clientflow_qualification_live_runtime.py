from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import json

import pytest

from scripts import clientflow_qualification_live_runtime as live

NOW = datetime(2026, 12, 3, 12, tzinfo=timezone.utc)
BOOT = "11111111-2222-4333-8444-555555555555"
POLICY = SimpleNamespace(target={"target_version": "1.4.5"})


@pytest.fixture
def sample():
    def domain(name, payload):
        return SimpleNamespace(domain=name, is_online=True, observed_state="online",
            agent_version="1.4.5", boot_id=BOOT, status_reported_at=NOW - timedelta(seconds=15),
            status_payload=payload)
    status = domain("status", {"services": {name: "active" for name in live.CRITICAL_UNITS},
        "network_status": "ok", "network_has_connection": True, "ntp_enabled": True,
        "ntp_synchronized": True, "system_timezone": "Europe/Copenhagen",
        "diagnostics_updated_at": NOW.isoformat(), "client_time_utc": NOW.isoformat(),
        "active_network_ip": "private-network-field"})
    display = domain("display", {"runtime": {"schema_version": 1, "state": "running",
        "browser_requested": True, "browser_pid": 123, "browser_fullscreen": "fullscreen",
        "browser_fullscreen_updated_at": NOW.timestamp(), "configuration_revision": 5,
        "configuration_schema_version": 1, "browser_refresh_interval_sec": 900},
        "kiosk_lockdown": {"schema_version": 1, "desired": True, "status": "applied",
                           "enforcement": {"ok": True}}})
    system = domain("system", {"broker_socket": True,
        "ubuntu_update_inventory": {"schema_version": 1, "provider": "apt-cache", "state": "known",
            "error": None, "update_count": 0, "checked_at": NOW.isoformat(),
            "index_checked_at": NOW.isoformat()},
        "firmware": {"provider": "fwupd", "supported": True, "error": None,
                     "update_count": 0, "update_available": False, "checked_at": NOW.isoformat()}})
    presence = SimpleNamespace(status=status, display=display, system=system)
    desired = SimpleNamespace(schema_version=1, revision=5, kiosk_url="https://private.example/",
                              browser_refresh_interval_sec=900)
    return presence, desired


def run(sample):
    return live.evaluate_live_runtime(*sample[:1], POLICY, sample[1], NOW,
                                      NOW - timedelta(minutes=10))


def test_live_runtime_reports_only_allowlisted_observations(sample):
    results = run(sample)
    assert [row["check"] for row in results] == list(live.CHECKS)
    assert all(row["state"] == "PASS" for row in results)
    assert results[1]["evidence"]["actual_screen_content_verified"] is False
    assert results[5]["evidence"]["rendered_content_verified"] is False
    serialized = json.dumps(results)
    assert "private-network-field" not in serialized and "private.example" not in serialized


@pytest.mark.parametrize("change", ["wrong_boot", "old_version", "offline", "stale_durable",
    "before_deployment", "future_report", "missing_boot"])
def test_failed_identity_blocks_dependent_checks(sample, change):
    presence, _ = sample
    domain = presence.display
    if change == "wrong_boot":
        domain.boot_id = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
    elif change == "old_version":
        domain.agent_version = "1.4.4"
    elif change == "offline":
        domain.is_online = False
    elif change == "stale_durable":
        domain.status_reported_at = NOW - timedelta(seconds=121)
        domain.reported_at = NOW  # ephemeral heartbeat must not refresh payload
    elif change == "before_deployment":
        results = live.evaluate_live_runtime(presence, POLICY, sample[1], NOW, NOW)
        assert results[0]["state"] == "FAIL"
        return
    elif change == "future_report":
        domain.status_reported_at = NOW + timedelta(seconds=1)
    else:
        domain.boot_id = None
    results = run(sample)
    assert results[0]["state"] == "FAIL"
    assert all(row["state"] == "NOT_OBSERVED" for row in results[1:])


@pytest.mark.parametrize("index,change", [(1,"fullscreen"), (1,"stale_fullscreen"), (2,"lockdown"),
    (3,"service"), (4,"ntp"), (4,"stale_diagnostics"), (5,"configuration"),
    (6,"unknown_apt"), (6,"firmware_error"), (6,"fake_zero"), (6,"stale_firmware")])
def test_no_false_pass_on_partial_runtime(sample, index, change):
    presence, desired = sample
    status, display, system = (presence.status.status_payload,
        presence.display.status_payload, presence.system.status_payload)
    if change == "fullscreen":
        display["runtime"]["browser_fullscreen"] = "unknown"
    elif change == "stale_fullscreen":
        display["runtime"]["browser_fullscreen_updated_at"] = NOW.timestamp() - 121
    elif change == "lockdown":
        display["kiosk_lockdown"]["enforcement"] = {}
    elif change == "service":
        status["services"].pop(live.CRITICAL_UNITS[0])
    elif change == "ntp":
        status["ntp_synchronized"] = False
    elif change == "stale_diagnostics":
        status["diagnostics_updated_at"] = (NOW - timedelta(seconds=121)).isoformat()
    elif change == "configuration":
        desired.revision += 1
    elif change == "unknown_apt":
        system["ubuntu_update_inventory"]["state"] = "unknown"
    elif change == "firmware_error":
        system["firmware"]["error"] = "unavailable"
    elif change == "fake_zero":
        system["firmware"]["update_count"] = False
    else:
        system["firmware"]["checked_at"] = (NOW - timedelta(hours=7)).isoformat()
    results = run(sample)
    assert results[index]["state"] == "FAIL"
    assert results[0]["state"] == "PASS"
