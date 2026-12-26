"""Multi-boot Ubuntu lab. Only the root supervisor handles the fixed virtual media.

Archive replay runs as nobody. A separate service test starts the actual system units.
Only the root-owned guest service can reboot this disposable, NIC-less machine.
"""

from pathlib import Path
import hashlib
import json
import os
import platform
import re
import signal
import stat
import subprocess
import sys
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "backend"), str(ROOT / "client/release/lib")]
from service1.clientflow_distribution import matrix, DIGEST
from service1.clientflow_managed_release_registry import require
from service1.clientflow_rotation_planning import fingerprint
from scripts import clientflow_legacy_preparation as bridge
from scripts import clientflow_lab_domains as domains, clientflow_lab_customer as customer
from scripts import clientflow_lab_registered as registered
from scripts.clientflow_distribution_vm import PORT, unique_pairs

WORK = Path("/cf")
CHANNEL = Path("/dev/virtio-ports") / PORT
BEFORE = ROOT / "before.json"
INITIAL = ROOT / "initial.json"
FW = Path("/sys/firmware/qemu_fw_cfg/by_name/opt/planiq/distribution/raw")
ENV = dict(
    PATH="/usr/sbin:/usr/bin:/sbin:/bin", LANG="C.UTF-8", PIP_CONFIG_FILE="/dev/null", PIP_NO_INDEX="1"
)
SHA = "8800651811af9a85465ad1d552add729947bb16488dddb4a9b5305a3d97332b2"
PROTOCOL = "clientflow-archive-reboot-v4"


def check_request(req):
    plan = matrix()
    sid = req["edge"]["source"]["target_release_id"]
    fields = {"edge", "preparation", "uuid", "nonce", "protocol", "image_sha256", "kit_sha256"}
    if "delivery" in req:
        fields.add("delivery")
        receipt = req["delivery"]
        require(
            req["protocol"] in (PROTOCOL, registered.PROTOCOL)
            and req["preparation"] == bridge.ASSISTED
            and set(receipt)
            == {
                "operation",
                "edge_sha256",
                "commit",
                "credential_sha256",
                "successful_downloads",
                "replay_status",
            }
            and receipt["operation"] == req["uuid"]
            and receipt["edge_sha256"] == fingerprint(req["edge"])
            and re.fullmatch("[a-f0-9]{40}", receipt["commit"])
            and DIGEST.fullmatch(receipt["credential_sha256"])
            and type(receipt["successful_downloads"]) is int
            and receipt["successful_downloads"] == 1
            and type(receipt["replay_status"]) is int
            and receipt["replay_status"] == 403,
            "Invalid assisted transfer",
        )
    if req["protocol"] == registered.PROTOCOL:
        fields.update(("graphics_sha256", "service_route"))
        require(DIGEST.fullmatch(req.get("graphics_sha256", "")), "Missing desktop package inventory")
        registered.check(req)
    if req["protocol"] == customer.PROTOCOL:
        fields.add("api_sha256")
        require(DIGEST.fullmatch(req.get("api_sha256", "")), "Missing API media")
    if req["protocol"] in (domains.PROTOCOL, customer.PROTOCOL):
        fields.add("graphics_sha256")
        require(DIGEST.fullmatch(req.get("graphics_sha256", "")), "Missing graphics media")
    require(
        set(req) == fields
        and req["image_sha256"] == SHA
        and req["protocol"] in (PROTOCOL, registered.PROTOCOL, domains.PROTOCOL, customer.PROTOCOL)
        and str(uuid.UUID(req["uuid"])) == req["uuid"]
        and all(DIGEST.fullmatch(req[k]) for k in ("nonce", "image_sha256", "kit_sha256")),
        "Unexpected lab request",
    )
    if req["protocol"] in (domains.PROTOCOL, customer.PROTOCOL):
        require(
            req["preparation"]
            == ("domain_services" if req["protocol"] == domains.PROTOCOL else "customer"),
            "Wrong service test request",
        )
        domains.check_edge(plan, req["edge"])
        return sid
    require(
        fingerprint(req["edge"]) == fingerprint(plan.edge(sid))
        and req["preparation"] == bridge.preparation(plan, sid),
        "Unexpected lab request",
    )
    return sid


def proof_fields(req):
    if req["protocol"] == domains.PROTOCOL:
        return domains.FIELDS
    # One independent clean installation per matrix, alongside the immediate predecessor.
    fields = {"seal", "state_sha256", "identity_sha256"}
    if req["preparation"] == bridge.ASSISTED:
        fields.add("approved_preparer_sha256")
    if (req["edge"]["source"]["target_release_sequence"] + 1
            == req["edge"]["target"]["target_release_sequence"]):
        fields.add("fresh_install_sha256")
    if req["protocol"] == registered.PROTOCOL:
        fields.update(registered.FIELDS)
    return fields


def archive_user(req, phase):
    from clientflow_release import transaction as tx

    require(
        os.geteuid() == 65534
        and WORK.stat().st_uid == os.geteuid()
        and WORK.resolve() == WORK
        and Path.cwd() == WORK,
        "Wrong lab user",
    )
    sid = check_request(req)
    edge = req["edge"]
    source, target = edge["source"], edge["target"]
    tid = target["target_release_id"]
    layout = tx.Layout(WORK)
    require(
        Path(tx.__file__).resolve()
        == bridge.checked_library(ROOT / "client", target) / "clientflow_release/transaction.py",
        "Wrong target verifier",
    )
    if phase == "prepare":
        manifest, payload, size, digest, handle = tx.open_verified_bundle(ROOT / "source.tar")
        with handle:
            require((size, digest) == (source["bundle_size"], source["bundle_sha256"]), "Wrong source")
            root = tx.extract_verified_payload(
                payload, WORK / "src", expected_root=manifest["payload"]["root"]
            )
            payload.assert_unchanged()
        bridge.checked_library(root, source)
        tx.prepare_runtime(root, manifest)
        print("CF_PHASE_enroll", file=sys.stderr, flush=True)
        issued = domains.enroll(WORK, layout.path("/etc/clientflow"), source, manifest)
        require(
            issued == domains.credentials(WORK, layout.path("/etc/clientflow")),
            "Wrong persisted credentials",
        )
    else:
        require(phase == "rebooted", "Unknown guest phase")
        root = layout.releases / tid
        bridge.checked_library(root, target)

    def registration():
        _, credentials = domains.credentials(WORK, layout.path("/etc/clientflow"))
        identity = tx.load_secure_json(
            layout.path("/etc/clientflow/identity.json"), forbidden_mode_bits=0o077
        )
        require(
            identity
            == dict(
                schema_version=1,
                client_id=424242,
                kiosk_user="clientflow-kiosk",
                terminal_credential_id=credentials["terminal"]["credential_id"],
            ),
            "Identity changed",
        )
        return fingerprint(
            dict(
                identity=identity,
                credentials=credentials,
                update=tx.load_secure_json(
                    layout.path("/etc/clientflow/update/credential.json"), forbidden_mode_bits=0o077
                ),
            )
        )

    before = registration()

    def invoke(what, expected=0):
        print("CF_PHASE_" + what, file=sys.stderr, flush=True)
        proc = subprocess.run(
            [
                str(root / "runtime/bin/python"),
                "-IB",
                str(ROOT / "scripts/clientflow_lab_transaction.py"),
                what,
            ],
            input=json.dumps(dict(req, extracted=str(root))).encode(),
            timeout=360,
            env=ENV,
        )
        require(proc.returncode == expected, "Failed historical phase " + what)

    if phase == "prepare":
        invoke("source")
        source_record = tx.load_state(layout)["installed"][sid]
        if req["preparation"] == bridge.ASSISTED:
            child = os.fork()
            if child == 0:
                try:
                    bridge.prepare_from_artifact(layout, edge, req["uuid"], ROOT / "target.tar")
                    os.kill(os.getpid(), signal.SIGKILL)
                finally:
                    os._exit(1)
            _, status = os.waitpid(child, 0)
            require(os.waitstatus_to_exitcode(status) == -signal.SIGKILL, "Missing interruption")
        else:
            invoke("stage", -signal.SIGKILL)
        state = tx.load_state(layout)
        require(
            state["installed"][sid] == source_record
            and state["active_release_id"] == sid
            and state["staged_release_id"] == tid
            and state["activation_intent"] is None
            and tx.install_coordinator.snapshot(
                root=layout.path("/var/lib/clientflow/install-coordinator")
            )
            == dict(schema_version=1, owner="update_clientflow", operation_id=req["uuid"]),
            "Lost interrupted transaction",
        )
        initial = state["installed"][tid]["prepared_runtime_sha256"]
        manifest = tx.load_secure_json(
            layout.releases / tid / "release-manifest.json", forbidden_mode_bits=0o022
        )
        tx._verify_live_runtime_seal(layout, tid, manifest)
        invoke("recover")
    else:
        invoke("rebooted")
    state = tx.load_state(layout)
    seal = state["installed"][tid]["prepared_runtime_sha256"]
    require(DIGEST.fullmatch(seal) and (phase == "rebooted" or seal == initial), "Original seal changed")
    result = dict(
        seal=seal,
        state_sha256=fingerprint(state),
        identity_sha256=before,
    )

    require(before == registration(), "Enrolled credentials changed during transaction")
    if req["preparation"] == bridge.ASSISTED:
        library = bridge.checked_library(layout.releases / tid, target)
        result["approved_preparer_sha256"] = hashlib.sha256(
            (library / "clientflow_release/transaction.py").read_bytes()
        ).hexdigest()

    if "fresh_install_sha256" in proof_fields(req):
        from clientflow_release.builder import _create_installer_pyz

        print("CF_PHASE_fresh", file=sys.stderr, flush=True)
        # Rebuild from the read-only export on each boot. Never execute a
        # cached installer supplied by the previous boot.
        package = WORK / ("installer-" + phase + ".pyz")
        require(not os.path.lexists(package), "Unexpected installer")
        _create_installer_pyz(ROOT, package, epoch=315532800)
        receipt = (
            subprocess.check_output(
                ["/usr/bin/python3", "-IB", str(Path(__file__).resolve()), "fresh", phase],
                input=json.dumps(req).encode(),
                timeout=360,
                env=ENV,
                cwd=WORK,
            )
            .decode()
            .strip()
        )
        require(DIGEST.fullmatch(receipt), "Invalid fresh proof")
        result["fresh_install_sha256"] = fingerprint(
            [hashlib.sha256(package.read_bytes()).hexdigest(), receipt]
        )
    return result


def packaged_install(req, phase):
    import runpy

    check_request(req)
    require(
        phase in ("prepare", "rebooted")
        and os.geteuid() == 65534
        and Path.cwd() == WORK
        and "fresh_install_sha256" in proof_fields(req),
        "Wrong installer scenario",
    )
    package = WORK / ("installer-" + phase + ".pyz")
    sys.path.insert(0, str(package))
    from scripts.clientflow_lab_install import cli, exercise

    require(Path(cli.__file__) == package / "clientflow_release/cli.py", "Expected packaged CLI")
    probe = runpy.run_path(str(ROOT / "scripts/clientflow_isolated_client.py"))["runtime_health"]
    return exercise(WORK, req["edge"]["target"], ROOT / "target.tar", phase, probe)


def boundary():
    require(
        os.geteuid() == 0
        and ROOT == Path("/opt/cf-lab")
        and Path("/proc/1/comm").read_text().strip() == "systemd"
        and platform.freedesktop_os_release()["ID"] == "ubuntu"
        and platform.freedesktop_os_release()["VERSION_ID"] == "26.04"
        and platform.machine() == "x86_64"
        and subprocess.check_output(["systemd-detect-virt", "--vm"], timeout=5).strip() == b"kvm"
        and {n.name for n in Path("/sys/class/net").iterdir()} == {"lo"}
        and stat.S_ISCHR(CHANNEL.stat().st_mode),
        "Expected blank networkless guest",
    )
    raw = FW.read_bytes()
    require(0 < len(raw) <= 16384, "Unexpected request size")
    req = json.loads(raw, object_pairs_hook=unique_pairs)
    check_request(req)
    installed = req["protocol"] in (domains.PROTOCOL, customer.PROTOCOL) and INITIAL.is_file()
    if req["protocol"] == registered.PROTOCOL:
        installed = BEFORE.is_file()
    for path in (Path("/etc/clientflow"), Path("/opt/clientflow")):
        require(
            (path.is_dir() and not path.is_symlink() and path.stat().st_uid == 0)
            if installed
            else not os.path.lexists(path),
            "Unexpected guest installation",
        )
    require(
        req["uuid"] == Path("/sys/class/dmi/id/product_uuid").read_text().strip().lower()
        and req["kit_sha256"] == (ROOT / "kit.sha256").read_text().strip(),
        "Wrong boot media",
    )
    return req


def check_media(path, snap):
    info = path.lstat()
    require(
        stat.S_ISREG(info.st_mode)
        and info.st_uid == 0
        and info.st_nlink == 1
        and not info.st_mode & 0o222
        and info.st_size == snap["bundle_size"],
        "Unexpected archive metadata",
    )
    with path.open("rb") as f:
        require(
            os.path.samestat(info, os.fstat(f.fileno()))
            and hashlib.file_digest(f, "sha256").hexdigest() == snap["bundle_sha256"],
            "Unexpected archive bytes",
        )


def emit(req, stage, **fields):
    message = dict(request_sha256=fingerprint(req), stage=stage, **fields)
    CHANNEL.write_bytes(json.dumps(message, sort_keys=True).encode() + b"\n")


def boot_metrics(req, phase):
    """Report only bounded timing data, separately from the proof channel."""
    try:
        now = time.clock_gettime_ns(time.CLOCK_BOOTTIME) // 1_000_000
        raw = subprocess.check_output(
            [
                "systemctl",
                "show",
                "--all",
                "systemd-networkd-wait-online.service",
                "--property=ExecMainStartTimestampMonotonic,ExecMainExitTimestampMonotonic",
                "--property=Result,ExecMainStatus",
            ],
            timeout=3,
            text=True,
            stderr=subprocess.DEVNULL,
        )
        fields = dict(line.split("=", 1) for line in raw.splitlines())
        start = int(fields["ExecMainStartTimestampMonotonic"]) // 1000
        stop = int(fields["ExecMainExitTimestampMonotonic"]) // 1000
        failure = int(fields["Result"] == "exit-code" and fields["ExecMainStatus"] == "1")
        if 0 <= start <= now <= 1_800_000 and 0 <= stop <= now:
            # One fixed-format write. No unit output or journal text.
            with open("/dev/ttyS0", "wb", buffering=0) as serial:
                serial.write(
                    f"CF_BOOT_MS {fingerprint(req)} {phase} {now} {start} {stop} {failure} END\n".encode()
                )
    except (OSError, KeyError, ValueError, subprocess.SubprocessError):
        # A missing sample selects stock boot on the host. Never retry a guest.
        return


def supervise():
    print("CF_SUPERVISOR", flush=True)
    req = boundary()
    current = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    phase = "rebooted" if BEFORE.exists() else ("recovery" if INITIAL.exists() else "prepare")
    boot_metrics(req, phase)
    emit(req, phase, boot=current)
    try:
        if phase == "prepare":
            WORK.mkdir(mode=0o700)
            os.chown(WORK, 65534, 65534)
            for name in ("source", "target"):
                print("CF_PHASE_" + name, flush=True)
                check_media(ROOT / (name + ".tar"), req["edge"][name])
            if req["protocol"] == registered.PROTOCOL and len(registered.stops(req)) == 3:
                check_media(ROOT / "via.tar", registered.stops(req)[1])
            emit(req, "verified_media")
        print("CF_RUNNING_" + phase, flush=True)
        if req["protocol"] == customer.PROTOCOL:
            customer.run(req, phase, current, emit)
            return
        if req["protocol"] == domains.PROTOCOL:
            proof = domains.exercise(req, phase)
        else:
            actual = req["protocol"] == registered.PROTOCOL
            services = registered.observe(req, phase) if actual and phase == "rebooted" else {}
            result = subprocess.run(
                ["/usr/bin/python3", "-IB", str(Path(__file__).resolve()), phase],
                input=json.dumps(req).encode(),
                env=ENV,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=810,
                user=65534,
                group=65534,
                extra_groups=(),
                cwd=WORK,
                check=True,
            )
            proof = json.loads(result.stdout, object_pairs_hook=unique_pairs)
            if actual:
                require(set(proof) == proof_fields(req) - registered.FIELDS, "Unexpected archive proof")
                if phase == "prepare":
                    services = registered.observe(req, phase)
                require(set(services) == registered.FIELDS, "Incomplete registered proof")
                proof.update(services)
        require(
            set(proof) == proof_fields(req) and all(DIGEST.fullmatch(v) for v in proof.values()),
            "Malformed observation",
        )
        evidence = dict(request_sha256=fingerprint(req), **proof)
        if phase != "rebooted":
            initial = phase == "prepare" and req["protocol"] == domains.PROTOCOL
            with (INITIAL if initial else BEFORE).open("x") as f:
                json.dump(dict(evidence, boot=current), f)
                f.flush()
                os.fsync(f.fileno())
            emit(req, "initial" if initial else "committed", **proof)
            subprocess.run(["systemctl", "reboot", "--no-block"], check=True, timeout=20)
            return
        before = json.loads(BEFORE.read_bytes())
        first = before.pop("boot")
        require(before == evidence and current != first, "Changed state or missing reboot")
        boot_metrics(req, "verified_reboot")
        emit(req, "verified_reboot", **proof)
    except Exception as error:
        import traceback

        stderr = getattr(error, "stderr", None) or ""
        if isinstance(stderr, bytes):
            stderr = stderr.decode(errors="replace")
        frames = re.findall(r'File "[^"]*/([a-zA-Z0-9_]+\.py)", line (\d+)', stderr)
        classes = re.findall(r"\b([A-Za-z]+Error|RegistryDenied):", stderr)
        phases = re.findall(r"CF_PHASE_(source|stage|recover|rebooted|fresh)", stderr)
        if req["protocol"] in (domains.PROTOCOL, customer.PROTOCOL, registered.PROTOCOL):
            from scripts import clientflow_lab_seat

            cause = error
            for _ in range(5):
                classes.append(type(cause).__name__)
                for tag in (
                    "seal_missing",
                    "seal_mismatch",
                    "stable updater",
                    "rollback",
                    "quiesce",
                    "activation",
                    "runtime",
                    "transaction",
                    "staging",
                    "release",
                    "fresh_install",
                    "credential",
                    "provenance",
                    "socket",
                    "Kiosk",
                ):
                    if tag in str(cause):
                        domains.mark("failure_" + tag.replace(" ", "_"))
                for stage in getattr(cause, "failed_units", []):
                    domains.mark("failed_" + stage.replace("-", "_").replace(".", "_"))
                frames.extend(
                    (Path(f.filename).name, f.lineno) for f in traceback.extract_tb(cause.__traceback__)
                )
                cause = cause.__cause__
                if cause is None:
                    break
            phases = domains.STEPS[-10:]
            clientflow_lab_seat.diagnostics()
            if req["protocol"] == customer.PROTOCOL:
                customer.diagnostics()
        else:
            traceback.print_exc()
        print("CF_PROOF_ERROR_" + type(error).__name__, flush=True)
        emit(
            req,
            "failed",
            phase=phase,
            code=type(error).__name__,
            frames=frames[-14:],
            exceptions=classes[-8:],
            steps=phases[-10:],
            line=traceback.extract_tb(error.__traceback__)[-1].lineno,
        )
        subprocess.run(["systemctl", "poweroff", "--no-block"], check=True, timeout=20)
        raise
    subprocess.run(["systemctl", "poweroff", "--no-block"], check=True, timeout=20)


if __name__ == "__main__":
    os.umask(0o077)
    if len(sys.argv) == 1:
        supervise()
    elif len(sys.argv) == 3 and sys.argv[1] == "fresh":
        print(packaged_install(json.load(sys.stdin), sys.argv[2]))
    else:
        print(json.dumps(archive_user(json.load(sys.stdin), sys.argv[1])))
