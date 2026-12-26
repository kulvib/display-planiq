"""Entry point installed only in a dedicated, disposable, networkless test guest.

The host provides a fixed request via fw_cfg and a read-only target TAR.
The guest never receives operator credentials or a production backend URL.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import platform
import runpy
import secrets
import signal
import stat
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "backend"), str(ROOT / "client/release/lib")]
from scripts.clientflow_distribution_vm import PORT, validate_request, validate_result, unique_pairs
from service1.clientflow_distribution import DIGEST
from scripts import clientflow_legacy_preparation as bridge
from scripts.clientflow_legacy_preparation import checked_library
from service1.clientflow_rotation_planning import fingerprint
from service1.clientflow_managed_release_registry import require

INSTALL = Path("/opt/clientflow")
ID = Path("/etc/clientflow/identity.json")
STATE = Path("/var/lib/clientflow-disposable-proof")
RESULT = STATE / "before-reboot.json"
RECEIPT = STATE / "stage-receipt.json"
GRAPHS = STATE / "observed-units.json"
FW = Path("/sys/firmware/qemu_fw_cfg/by_name/opt/planiq/distribution/raw")
CHANNEL = Path("/dev/virtio-ports") / PORT
MEDIA = Path("/dev/disk/by-id/virtio-cf-target")
DROP = Path("/run/systemd/system/clientflow-status-agent.service.d/90-disposable-health.conf")


def boot():
    return Path("/proc/sys/kernel/random/boot_id").read_text().strip()


def identity():
    require(
        not ID.is_symlink()
        and ID.stat().st_uid == 0
        and json.loads(ID.read_bytes())["client_id"] == 424242,
        "Expected lab enrollment",
    )
    return hashlib.sha256(ID.read_bytes()).hexdigest()


def isolated_request():
    require(
        os.geteuid() == 0
        and platform.machine() == "x86_64"
        and Path("/run/systemd/system").is_dir()
        and Path("/proc/1/comm").read_text().strip() == "systemd"
        and {n.name for n in Path("/sys/class/net").iterdir()} == {"lo"}
        and platform.freedesktop_os_release()["VERSION_ID"] == "26.04"
        and platform.freedesktop_os_release()["ID"] == "ubuntu"
        and subprocess.check_output(["/usr/bin/systemd-detect-virt", "--vm"], timeout=5).strip() == b"kvm"
        and Path("/etc/clientflow-disposable-lab").read_bytes() == b"isolated-424242\n"
        and stat.S_ISCHR(CHANNEL.stat().st_mode)
        and MEDIA.is_block_device()
        and subprocess.check_output(["/usr/sbin/blockdev", "--getro", str(MEDIA)], timeout=5).strip()
        == b"1",
        "Wrong guest boundary",
    )
    raw = FW.read_bytes()
    require(len(raw) <= 16384, "Oversized request")
    data = json.loads(raw, object_pairs_hook=unique_pairs)
    validate_request(data)
    require(
        data["uuid"] == Path("/sys/class/dmi/id/product_uuid").read_text().strip().lower(),
        "Guest source or request differs",
    )
    identity()
    return data


def assisted(request, operation, artifact=None):
    """Use a separate, reviewed interpreter without importing over historical modules."""
    data = {"request": request, "operation": operation, "artifact": str(artifact) if artifact else None}
    result = subprocess.run(
        [
            "/opt/clientflow-distribution-lab/venv/bin/python",
            "-IB",
            str(Path(__file__).resolve()),
            "--assisted",
        ],
        input=json.dumps(data).encode(),
        timeout=480,
        check=True,
        stdout=subprocess.PIPE,
        env={
            "PATH": "/usr/sbin:/usr/bin:/bin",
            "LC_ALL": "C.UTF-8",
            "PIP_CONFIG_FILE": os.devnull,
            "PIP_NO_INDEX": "1",
        },
    )
    receipt = result.stdout.decode("ascii").strip()
    require(DIGEST.fullmatch(receipt), "Unexpected preparation result")
    return receipt


def assisted_worker(request, data):
    require(
        request == data["request"] and request["preparation"] == bridge.ASSISTED,
        "Unexpected assisted request",
    )
    from clientflow_release import transaction as tx

    params = (tx.Layout(), request["edge"], data["operation"])
    if data["artifact"] is None:
        return bridge.verify(*params)
    artifact = Path(data["artifact"])
    require(
        artifact.resolve(strict=True) == artifact
        and artifact.parent.parent == STATE
        and artifact.name == data["operation"] + ".tar"
        and artifact.stat().st_uid == 0
        and artifact.parent.stat().st_uid == 0
        and not artifact.parent.stat().st_mode & 0o077,
        "Expected isolated operation download",
    )
    return bridge.prepare(*params, artifact)


def prepared_receipt(tx, request, operation):
    if request["preparation"] == bridge.ASSISTED:
        return assisted(request, operation)
    target = request["edge"]["target"]
    layout = tx.Layout()
    rid = target["target_release_id"]
    state = tx.load_state(layout)
    record = state["installed"][rid]
    receipt = record["prepared_runtime_sha256"]
    require(
        state["staged_release_id"] == rid
        and record["bundle_sha256"] == target["bundle_sha256"]
        and DIGEST.fullmatch(receipt),
        "Missing original preparation receipt",
    )
    tx._verify_prepared_runtime_seal(layout.releases / rid, record, required=True)
    return receipt


def enrolled_graph(tx, layout, rid):
    """Record the exact required active set after the archive's systemd health check."""
    services, sockets = tx._expected_active_units(layout.releases / rid)
    names = services + sockets
    require(
        services
        and sockets
        and "clientflow-status-agent.service" in services
        and len(names) == len(set(names)) <= 256,
        "Incomplete required unit graph",
    )
    units = {}
    for name in names:
        path = layout.unit_root / name
        info = path.lstat()
        require(
            path.name == name
            and name.startswith("clientflow")
            and stat.S_ISREG(info.st_mode)
            and info.st_uid == 0
            and not info.st_mode & 0o022
            and 0 < info.st_size <= 131072,
            "Invalid active unit definition",
        )
        raw = path.read_bytes()
        require(b"@CLIENTFLOW_" not in raw, "Unresolved active unit")
        units[name] = hashlib.sha256(raw).hexdigest()
    from clientflow_release.constants import DOMAIN_NAMES

    credentials = {}
    for domain in DOMAIN_NAMES:
        path = layout.path("/etc/clientflow/credentials") / (domain + ".json")
        require(path.lstat().st_uid == 0, "Wrong enrollment owner")
        row = tx.load_secure_json(path, max_bytes=16384, forbidden_mode_bits=0o077)
        require(
            row["domain"] == domain
            and row["client_id"] == 424242
            and row["credential_id"]
            and row["client_secret"],
            "Missing enrollment",
        )
        credentials[domain] = row["credential_id"]
    require(
        len(set(credentials.values())) == 6
        and credentials["terminal"] == tx.load_secure_json(ID)["terminal_credential_id"],
        "Incomplete enrolled domains",
    )
    return dict(
        release_id=rid,
        services=len(services),
        sockets=len(sockets),
        units_sha256=fingerprint(units),
        enrollment_sha256=fingerprint(credentials),
    )


def check_state(tx, snapshot, high_water, graphs):
    layout = tx.Layout()
    rid = snapshot["target_release_id"]
    state = tx.load_state(layout)
    require(
        layout.root == Path("/")
        and tx._read_active_release_id(layout) == rid
        and state["active_release_id"] == rid
        and state["activation_intent"] is None
        and all(
            state["installed"][rid][k] == snapshot[k]
            for k in (
                "bundle_sha256",
                "bundle_size",
                "release_candidate_sha256",
                "source_commit",
                "release_approval_reference",
            )
        )
        and state["installed"][rid]["version"] == snapshot["target_version"]
        and state["installed"][rid]["release_sequence"] == snapshot["target_release_sequence"]
        and state["highest_release_sequence"] == high_water,
        "Activation identity differs",
    )
    # Real systemd checks and historical tree validation, no monkeypatching.
    tx._health_check(layout, rid, timeout=120)
    graphs.append(enrolled_graph(tx, layout, rid))
    return state


def interrupt_stage(tx, artifact, request, operation):
    """Kill a single-threaded historical staging worker at the durable boundary."""
    target = request["edge"]["target"]
    tid = target["target_release_id"]
    pid = os.fork()
    if pid == 0:
        try:
            tx.install_coordinator.claim(owner="update_clientflow", operation_id=operation)
            if request["preparation"] == bridge.ASSISTED:
                assisted(request, operation, artifact)
            else:
                staged = tx.stage_bundle(
                    artifact, release_id=tid, expected_bundle_sha256=target["bundle_sha256"]
                )
                require(staged["status"] == "staged", "Expected fresh native preparation")
            os.kill(os.getpid(), signal.SIGKILL)
        finally:
            os._exit(1)
    _, status = os.waitpid(pid, 0)
    require(
        os.WIFSIGNALED(status) and os.WTERMSIG(status) == signal.SIGKILL,
        "Staging did not reach the interruption boundary",
    )


def transaction(config):
    """Run by the PREDECESSOR interpreter inside the disposable VM."""
    request = isolated_request()
    require(config["request"] == request, "Request changed")
    source, target = (request["edge"][k] for k in ("source", "target"))
    sid, tid = source["target_release_id"], target["target_release_id"]
    root = INSTALL / "releases" / sid
    library = checked_library(root, source)
    sys.path.insert(0, str(library))
    from clientflow_release import transaction as tx

    require(
        Path(tx.__file__).resolve().is_relative_to(library)
        and Path(sys.prefix).resolve() == (root / "runtime").resolve(),
        "Unexpected runtime",
    )
    graphs = []
    before = check_state(tx, source, source["target_release_sequence"], graphs)
    require(before["staged_release_id"] is None and tid not in before["installed"], "Dirty source")
    previous = before["installed"][sid]
    original = identity()
    probe = runpy.run_path(str(ROOT / "scripts/clientflow_isolated_client.py"))["Client"](config, library)
    sequence = target["target_release_sequence"]
    for attempt in range(2):
        artifact = Path(probe.download(attempt))
        if attempt == 0:
            interrupt_stage(tx, artifact, request, probe.operation)
            original_seal = prepared_receipt(tx, request, probe.operation)
            with RECEIPT.open("x") as stream:
                json.dump({"request_sha256": fingerprint(request), "seal": original_seal}, stream)
                stream.flush()
                os.fsync(stream.fileno())
            interrupted = check_state(tx, source, sequence, graphs)
            require(
                interrupted["staged_release_id"] == tid
                and interrupted["installed"][sid] == previous
                and interrupted["installed"][tid]["bundle_sha256"] == target["bundle_sha256"]
                and identity() == original,
                "Interrupted staging did not preserve the active source",
            )
        tx.install_coordinator.claim(owner="update_clientflow", operation_id=probe.operation)
        stage = tx.stage_bundle(artifact, release_id=tid, expected_bundle_sha256=target["bundle_sha256"])
        require(stage["status"] == "already_staged", "Unexpected stage")
        require(
            prepared_receipt(tx, request, probe.operation) == original_seal,
            "Restaging changed the preparation seal",
        )
        probe.report("staged")
        if not attempt:
            # Only the target fails. Recovery runs the actual source unit.
            DROP.parent.mkdir(exist_ok=True)
            with DROP.open("x") as stream:
                stream.write(
                    "[Service]\nExecCondition=/usr/bin/test /opt/clientflow/active -ef " + str(root) + "\n"
                )
            subprocess.run(["/usr/bin/systemctl", "daemon-reload"], timeout=30, check=True)
        probe.report("activation_started")
        try:
            activation = tx.activate_release(
                tid,
                expected_release_approval_reference=target["release_approval_reference"],
                expected_update_deployment_id=probe.operation,
            )
        except tx.TransactionError:
            if attempt:
                raise
            state = check_state(tx, source, sequence, graphs)
            last = state["history"][-1]
            failure = last["activation_failure"]
            require(
                last["event"] == "automatic_rollback_completed"
                and last["failed_release_id"] == tid
                and last["restored_release_id"] == sid
                and failure["step"] == "health_check"
                and failure["error_type"]
                == last["error"]
                == ("TransactionError" if source["target_release_sequence"] < 1254 else "HealthCheckError")
                and state["installed"][sid] == previous
                and state["installed"][tid]["prepared_runtime_sha256"] == original_seal
                and (
                    source["target_release_sequence"] < 1254
                    or failure["failed_units"] == ["clientflow-status-agent.service"]
                )
                and identity() == original,
                "Unexpected fault or incomplete recovery",
            )
            probe.report("health_failed")
            probe.report("automatic_rollback_completed")
            DROP.unlink()
            subprocess.run(["/usr/bin/systemctl", "daemon-reload"], timeout=30, check=True)
        else:
            require(
                attempt == 1 and activation["status"] == "active", "Fault or activation was not observed"
            )
            state = check_state(tx, target, sequence, graphs)
            require(
                state["previous_release_id"] == sid
                and state["history"][-1]["event"] == "activated"
                and state["installed"][sid] == previous
                and state["staged_release_id"] is None
                and identity() == original,
                "Retry differs",
            )
            require(
                state["installed"][tid]["prepared_runtime_sha256"] == original_seal,
                "Activation changed the preparation seal",
            )
            probe.report("succeeded")
        tx.install_coordinator.release(owner="update_clientflow", operation_id=probe.operation)
        artifact.unlink()
    with GRAPHS.open("x") as stream:
        json.dump({"request_sha256": fingerprint(request), "graphs": graphs}, stream)
        stream.flush()
        os.fsync(stream.fileno())


def exercise(request):
    os.environ.update(
        SECRET_KEY=secrets.token_urlsafe(48),
        DATABASE_URL="sqlite://",
        ENVIRONMENT="development",
        HLS_BASE_DIR=str(STATE / "isolated-hls"),
    )
    from scripts.clientflow_isolated_authority import authority

    source, target = (request["edge"][k] for k in ("source", "target"))
    sid = source["target_release_id"]
    root = INSTALL / "releases" / sid
    require((INSTALL / "active").resolve(strict=True) == root and root.is_dir(), "Wrong image")
    checked_library(root, source)
    before = identity()
    with tempfile.TemporaryDirectory(dir=STATE) as folder:
        work = Path(folder)
        final = work / "approved.tar"
        digest = hashlib.sha256()
        with MEDIA.open("rb") as src, final.open("xb") as dst:
            remaining = target["bundle_size"]
            while remaining:
                chunk = src.read(min(remaining, 1024**2))
                require(chunk, "Truncated archive")
                digest.update(chunk)
                dst.write(chunk)
                remaining -= len(chunk)
            require(not src.read(1) and digest.hexdigest() == target["bundle_sha256"], "Unexpected target")
        with authority(work, source, target, final) as (exchange, settings):
            config = dict(
                request=request,
                target=target,
                operations=exchange.operations,
                binding=exchange.binding,
                settings=settings,
            )
            subprocess.run(
                [
                    str(root / "runtime/bin/python"),
                    "-I",
                    "-B",
                    str(Path(__file__).resolve()),
                    "--historical",
                ],
                input=json.dumps(config).encode(),
                timeout=1350,
                check=True,
                env={
                    "PATH": "/usr/sbin:/usr/bin:/bin",
                    "LC_ALL": "C.UTF-8",
                    "PIP_CONFIG_FILE": os.devnull,
                    "PIP_NO_INDEX": "1",
                },
            )
        receipt = json.loads(RECEIPT.read_bytes(), object_pairs_hook=unique_pairs)
        require(
            receipt["request_sha256"] == fingerprint(request) and DIGEST.fullmatch(receipt["seal"]),
            "Missing staging evidence",
        )
        observations = json.loads(GRAPHS.read_bytes(), object_pairs_hook=unique_pairs)
        require(observations["request_sha256"] == fingerprint(request), "Unbound service observations")
        result = {
            "request": request,
            "preparation": request["preparation"],
            "prepared_runtime_sha256": receipt["seal"],
            "graphs": observations["graphs"],
            "exchange": exchange.evidence(),
            "boot": boot(),
            "active": target["target_release_id"],
            "restored": sid,
            "high_water": target["target_release_sequence"],
            "identity_sha256": before,
            "interruption": "staged_sigkill_resumed",
            "failure": "health_check",
            "services": ["source", "restored", "target"],
        }
        with RESULT.open("x") as stream:
            json.dump(result, stream)
            stream.flush()
            os.fsync(stream.fileno())
    subprocess.run(["/usr/bin/systemctl", "reboot"], check=True, timeout=30)


def finish(request):
    result = json.loads(RESULT.read_bytes())
    require(
        result["request"] == request
        and result["boot"] != boot()
        and result["identity_sha256"] == identity(),
        "Reboot or identity not verified",
    )
    target = request["edge"]["target"]
    library = checked_library(INSTALL / "releases" / target["target_release_id"], target)
    sys.path.insert(0, str(library))
    from clientflow_release import transaction as tx

    require(Path(tx.__file__).resolve().is_relative_to(library), "Expected target verifier")
    state = check_state(tx, target, target["target_release_sequence"], result["graphs"])
    require(
        state["staged_release_id"] is None
        and state["installed"][target["target_release_id"]]["prepared_runtime_sha256"]
        == result["prepared_runtime_sha256"]
        and state["previous_release_id"] == result["restored"]
        and state["installed"][result["restored"]]["bundle_sha256"]
        == request["edge"]["source"]["bundle_sha256"]
        and tx.install_coordinator.snapshot() is None
        and not DROP.exists(),
        "Incomplete reboot recovery",
    )
    result["reboot"] = boot()
    result["services"].append("rebooted")
    validate_result(result, request)
    CHANNEL.write_bytes(json.dumps(result).encode())
    subprocess.run(["/usr/bin/systemctl", "poweroff"], check=True, timeout=30)


if __name__ == "__main__":
    os.umask(0o077)
    request = isolated_request()
    if sys.argv[1:] == ["--assisted"]:
        print(assisted_worker(request, json.load(sys.stdin)))
    elif sys.argv[1:] == ["--historical"]:
        transaction(json.load(sys.stdin))
    else:
        require(
            not sys.argv[1:]
            and STATE.is_dir()
            and not STATE.is_symlink()
            and STATE.stat().st_uid == 0
            and not STATE.stat().st_mode & 0o077,
            "Unsafe state",
        )
        stage = "reboot_verification" if RESULT.exists() else "exercise"
        try:
            if stage == "reboot_verification":
                finish(request)
            else:
                exercise(request)
        except Exception:
            # Only inside the already verified, isolated test guest. Never
            # export credentials, a traceback or arbitrary exception content.
            try:
                CHANNEL.write_bytes(
                    json.dumps({"stage": stage, "request_sha256": fingerprint(request)}).encode()
                )
            finally:
                subprocess.run(["/usr/bin/systemctl", "poweroff"], check=True, timeout=30)
            raise
