"""Run disposable Ubuntu archive transactions with a real guest reboot.

This is independent of the enrolled, full service graph exercise. Never import
these observations into that protocol or use them to approve a field client.
"""

from __future__ import annotations

import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "backend")]
from scripts import clientflow_distribution_vm as vm
from scripts import clientflow_lab_domains as domains, clientflow_lab_customer as customer
from scripts import clientflow_lab_graphics as graphics, clientflow_lab_registered as registered
from scripts.clientflow_lab_guest import PROTOCOL, SHA, check_request, proof_fields
from scripts.prepare_clientflow_distribution_lab import build
from service1.clientflow_distribution import matrix, DIGEST, NO_GRANT
from service1.clientflow_managed_release_registry import require
from service1.clientflow_rotation_planning import fingerprint

# Canonical's dated manifest is beside this specific read-only image.
BASE = "https://cloud-images.ubuntu.com/releases/resolute/release-20260927/"
IMAGE = "ubuntu-26.04-server-cloudimg-amd64.img"
LANES = 4
FIRMWARE = Path("/usr/share/OVMF/OVMF_CODE_4M.fd")
VARS = Path("/usr/share/OVMF/OVMF_VARS_4M.fd")
DENIALS = dict(
    counts_as_live=False,
    direct_forward_certified=False,
    vm_matrix_complete=False,
    enrolled_services_verified=False,
    **NO_GRANT,
)

USER_DATA = """#!/bin/bash
set -euo pipefail
umask 022
trap 'echo "CF_SEED_ERROR_$LINENO" >/dev/ttyS0; systemctl poweroff --no-block' ERR
echo CF_CLOUD_INIT >/dev/ttyS0
test "$(systemd-detect-virt --vm)" = kvm
test ! -e /opt/clientflow
test ! -e /etc/clientflow
test ! -e /opt/cf-lab
test "$(ls /sys/class/net)" = lo
mkdir -m 755 /opt/cf-lab /run/cf-seed
mount -o ro,nosuid,nodev,noexec /dev/disk/by-label/cidata /run/cf-seed
echo '@SHA@  /run/cf-seed/kit.tar' | sha256sum --check
tar --no-same-owner -xf /run/cf-seed/kit.tar -C /opt/cf-lab
install -m 0444 /run/cf-seed/source.tar /opt/cf-lab/source.tar
install -m 0444 /run/cf-seed/target.tar /opt/cf-lab/target.tar
if test -f /run/cf-seed/via.tar; then
  install -m 0444 /run/cf-seed/via.tar /opt/cf-lab/via.tar
fi
umount /run/cf-seed
echo '@SHA@' > /opt/cf-lab/kit.sha256
cat >/etc/systemd/system/cf-archive-proof.service <<'UNIT'
[Unit]
Description=ClientFlow isolated archive proof
ConditionVirtualization=kvm
After=local-fs.target systemd-modules-load.service
[Service]
Type=exec
Environment=PYTHONDONTWRITEBYTECODE=1
ExecStartPre=/usr/sbin/modprobe qemu_fw_cfg
ExecStartPre=/usr/bin/udevadm settle --timeout=30
ExecStart=/usr/bin/python3 -IB /opt/cf-lab/scripts/clientflow_lab_guest.py
StandardOutput=journal+console
StandardError=inherit
NoNewPrivileges=yes
UMask=0077
Restart=no
[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable --now cf-archive-proof.service
"""


def sources(plan, lane):
    expected = {1273: 22, 1274: 23}.get(plan.target["target_release_sequence"])
    require(type(lane) is int and 0 <= lane < LANES and len(plan.sources) == expected,
            "Wrong lane or review")
    vm.review_matrix(plan)
    ordered = sorted(plan.sources, key=lambda s: plan.sources[s]["target_release_sequence"])
    return ordered[lane::LANES]


def inputs(directory, lane):
    from scripts import clientflow_approved_direct as approved

    plan = matrix()
    rows, refs, binding = approved.scope()
    require(
        binding["target"] == plan.target and set(binding["sources"]) == set(plan.sources),
        "Approved inventory changed",
    )
    by_id = {r["snapshot"]["target_release_id"]: r for r in rows}
    ids = [*sources(plan, lane), plan.target_id]
    if os.environ.get("GITHUB_EVENT_NAME") == "pull_request":
        from service1.clientflow_distribution_route import INTERMEDIATE

        if INTERMEDIATE not in ids:
            ids.append(INTERMEDIATE)
    batch = [by_id[s] for s in ids]
    approved.fetch(directory / "media", batch, refs)


def require_host(directory):
    for attempt in range(4):
        blockers = vm.host_blockers()
        print(
            "LAB_CAPACITY="
            + json.dumps(
                dict(
                    blockers=blockers,
                    uid=os.geteuid(),
                    gid=os.getegid(),
                    cpus=os.cpu_count(),
                    scratch=shutil.disk_usage(directory).free,
                )
            ),
            flush=True,
        )
        if not blockers:
            return
        if attempt < 3:
            time.sleep(5)
    raise RuntimeError("Unavailable runner resources: " + ", ".join(blockers))


def prepare(directory):
    require_host(directory)
    require(
        FIRMWARE.is_file() and VARS.is_file() and shutil.disk_usage(directory).free > 10 * 1024**3,
        "Missing KVM capacity or tools",
    )
    # KVM_GET_API_VERSION on the real device. Do not silently use emulation.
    import fcntl

    with open("/dev/kvm", "r+b", buffering=0) as kvm:
        require(fcntl.ioctl(kvm, 0xAE00, 0) == 12, "Invalid KVM API")
    print("LAB_HOST_KVM_API=12", flush=True)
    probe_devices(directory)
    cloud = directory / IMAGE
    require(not os.path.lexists(cloud), "Unexpected image")
    subprocess.run(
        [
            "curl",
            "--fail",
            "--silent",
            "--show-error",
            "--proto",
            "=https",
            "--max-filesize",
            "1200000000",
            "--max-time",
            "240",
            "--retry",
            "2",
            "-o",
            str(cloud),
            BASE + IMAGE,
        ],
        check=True,
        timeout=760,
    )
    cloud.chmod(0o400)
    vm.verified_file(cloud, SHA)
    info = json.loads(
        subprocess.check_output(
            [vm.IMAGE_TOOL, "info", "--output=json", "-f", "qcow2", str(cloud)], timeout=15
        )
    )
    require(
        info["format"] == "qcow2"
        and not info.get("backing-filename")
        and 0 < info["virtual-size"] <= 12 * 1024**3,
        "Unexpected Ubuntu base",
    )
    return build(directory / "kit.tar")


def make_seed(work, req, kit, media, *, pr_bundle=None):
    require(
        (pr_bundle is not None) == (req["protocol"] in (domains.PROTOCOL, customer.PROTOCOL)),
        "Wrong VM media type",
    )
    extra = []
    if req["protocol"] == registered.PROTOCOL:
        path = registered.stops(req)
        if len(path) == 3:
            via = media / (path[1]["target_release_id"] + ".tar")
            vm.verified_file(via, path[1]["bundle_sha256"], size=path[1]["bundle_size"])
            extra.append("via.tar=" + str(via))
    data = work / "user-data"
    meta = work / "meta-data"
    network = work / "network-config"
    network.write_text("version: 2\nethernets: {}\n")
    data.write_text(USER_DATA.replace("@SHA@", req["kit_sha256"]))
    meta.write_text("instance-id: cf-" + req["uuid"] + "\nlocal-hostname: cf-lab\n")
    subprocess.run(
        [
            "genisoimage",
            "-quiet",
            "-R",
            "-graft-points",
            "-J",
            "-V",
            "cidata",
            "-o",
            str(work / "seed.iso"),
            str(data),
            str(meta),
            str(kit),
            str(network),
            *(
                ["api.tar=" + str(kit.parent / "api.tar")]
                if req["protocol"] == customer.PROTOCOL
                else []
            ),
            *(["graphics=" + str(kit.parent / "graphics")] if "graphics_sha256" in req else []),
            *extra,
            *[
                name
                + ".tar="
                + str(
                    pr_bundle
                    if name == "target" and pr_bundle is not None
                    else kit.parent / "assisted.tar"
                    if name == "target" and "delivery" in req
                    else media / (req["edge"][name]["target_release_id"] + ".tar")
                )
                for name in ("source", "target")
            ],
        ],
        check=True,
        timeout=90,
    )


# The first validated guest in a job is a stock control. The other guests
# still boot independently from the pinned image with fresh overlays.
# systemd consumes a volatile SMBIOS credential. The condition leaves the
# normal command untouched in the initrd or with any non-loopback interface.
WAIT_CONDITION = """[Service]
ExecCondition=:/bin/sh -c 'set -- /sys/class/net/*; [ "$*" != /sys/class/net/lo ] || [ -e /etc/initrd-release ]'
"""
WAIT_CREDENTIAL = (
    "type=11,value=io.systemd.credential.binary:"
    "systemd.unit-dropin.systemd-networkd-wait-online.service="
    + base64.b64encode(WAIT_CONDITION.encode()).decode("ascii")
)


def timing(console, req):
    """Never use console data as proof, shell input or a dynamic unit."""
    if not console.is_file() or console.stat().st_size > 4 * 1024**2:
        return {}
    raw = console.read_bytes()
    prefix = b"CF_BOOT_MS " + fingerprint(req).encode() + b" "
    rows = re.findall(
        prefix + rb"(prepare|recovery|rebooted|verified_reboot) (\d{1,7}) (\d{1,7}) (\d{1,7}) ([01]) END",
        raw,
    )
    samples = {}
    if raw.count(b"CF_BOOT_MS ") != len(rows):
        return {}
    for phase, now, start, stop, failed in rows:
        key = phase.decode()
        now, start, stop = int(now), int(start), int(stop)
        if key in samples or not (0 <= start <= now <= 1_800_000 and 0 <= stop <= now):
            return {}
        samples[key] = {"uptime": now, "start": start, "stop": stop, "failed": bool(int(failed))}
    return samples


def measured_wait(samples):
    first = samples.get("prepare")
    return bool(
        first
        and first["failed"]
        and first["start"] > 0
        and 115_000 <= first["stop"] - first["start"] <= 130_000
        and 0 <= first["uptime"] - first["stop"] <= 30_000
    )


def control_key(req):
    # A new empty directory per runner. Bind the control to both immutable
    # inputs across the separate candidate and archive processes in that job.
    return fingerprint([req["image_sha256"], req["kit_sha256"]]).encode()


def offline_wait(directory, req):
    if req["protocol"] not in (PROTOCOL, registered.PROTOCOL):
        return False
    marker = directory / "measured-wait"
    try:
        st = marker.lstat()
        return (
            stat.S_ISREG(st.st_mode)
            and st.st_size == 64
            and st.st_nlink == 1
            and st.st_uid == os.geteuid()
            and marker.read_bytes() == control_key(req)
        )
    except OSError:
        return False


def report_boot(directory, console, req, sid, optimized):
    samples = timing(console, req)
    print(
        "LAB_BOOT_MS=" + json.dumps({"source": sid, "offline_condition": optimized, "samples": samples}),
        flush=True,
    )
    if not optimized and measured_wait(samples):
        try:
            with (directory / "measured-wait").open("xb") as marker:
                marker.write(control_key(req))
        except OSError:
            # Missing or conflicting control data must never block a stock boot.
            pass


def command(work, req, *, optimized=False):
    cmd = vm.command(
        work / "disk.qcow2",
        work / "seed.iso",
        work / "proof",
        work / "request",
        req["uuid"],
        medium="cf-seed",
    )
    if req.get("protocol") == registered.PROTOCOL:
        # A registered desktop owns this runner while it boots. Do not
        # oversubscribe GNOME, dpkg, the six agents and the capture helper.
        cmd[cmd.index("-smp") + 1] = "4"
    if optimized:
        require(
            req["protocol"] in (PROTOCOL, registered.PROTOCOL)
            and cmd[cmd.index("-nic") + 1] == "none",
            "Offline condition restricted to NIC-less archive guests",
        )
        cmd.extend(["-smbios", WAIT_CREDENTIAL])
    cmd[cmd.index("-serial") + 1] = "file:" + str(work / "console")
    return cmd + [
        "-drive",
        f"if=pflash,unit=0,format=raw,readonly=on,file={FIRMWARE}",
        "-drive",
        f"if=pflash,unit=1,format=raw,file={work / 'vars.fd'}",
        "-device",
        "virtio-rng-pci",
    ]


def probe_devices(directory):
    """Require QEMU to instantiate the exact devices on blank disks before fetching releases."""
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        work = Path(tmp)
        req = dict(uuid=str(uuid.uuid4()))
        shutil.copyfile(VARS, work / "vars.fd")
        (work / "request").write_bytes(b"probe")
        (work / "seed.iso").write_bytes(bytes(4096))
        subprocess.run(
            [vm.IMAGE_TOOL, "create", "-q", "-f", "qcow2", str(work / "disk.qcow2"), "1M"],
            check=True,
            timeout=10,
        )
        # Local stdin only, no guest instructions and no management port.
        commands = [dict(execute=name) for name in ("qmp_capabilities", "query-status", "quit")]
        raw = subprocess.check_output(
            command(work, req) + ["-S", "-qmp", "stdio"],
            input=b"".join(json.dumps(c).encode() + b"\n" for c in commands),
            timeout=30,
            env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
        )
        responses = [json.loads(line) for line in raw.splitlines()]
        require(
            not any("error" in r for r in responses)
            and any(r.get("return", {}).get("status") == "prelaunch" for r in responses),
            "Guest device preflight failed",
        )
        print("LAB_DEVICES=prelaunch", flush=True)


def validate(proof, req, seen):
    sid = check_request(req)
    if req["protocol"] == customer.PROTOCOL:
        return customer.validate(req, proof, seen, DENIALS)
    boots = ["boot", "reboot"]
    if req["protocol"] == domains.PROTOCOL:
        boots.append("recovery_boot")
    ids = {proof.get(k) for k in boots}
    require(
        set(proof) == {"request_sha256", *boots} | proof_fields(req)
        and all(isinstance(proof[k], str) and DIGEST.fullmatch(proof[k]) for k in proof_fields(req))
        and proof["request_sha256"] == fingerprint(req)
        and all(str(uuid.UUID(proof[k])) == proof[k] for k in boots)
        and len(ids) == len(boots)
        and not seen.intersection({*ids, req["uuid"], req["nonce"], sid}),
        "Replayed, missing or unbound guest proof",
    )
    if req["preparation"] == vm.ASSISTED:
        from service1.clientflow_distribution_seals import checked_record

        require(
            proof["approved_preparer_sha256"]
            == checked_record(req["edge"]["target"])["transaction_sha256"],
            "Wrong archived preparer",
        )

    case = dict(source=sid, preparation=req["preparation"], request=req, proof=proof, **DENIALS)
    if req["protocol"] == registered.PROTOCOL:
        require(
            proof["service_plan"] == registered.binding(req)
            and len({proof[k] for k in proof}) == len(proof),
            "Unbound or substituted service observation",
        )
        case.update(
            registered_path=registered.schedule(req),
            systemd_transaction=True,
            runtime_token_grants=sum(s["legacy_status"] for s in registered.schedule(req)),
            legacy_status_only=True,
            synthetic_approval=True,
            logind_wayland=True,
        )
    if req["protocol"] == domains.PROTOCOL:
        require(proof["gui_sha256"] == domains.gui_binding(req), "Wrong registered desktop proof")
        case.update(
            registered_gui_sequences=list(domains.SEQUENCES),
            required_services=14,
            logind_wayland=True,
            systemd_transaction=True,
            post_boot_recovery=True,
            synthetic_approval=True,
            domain_agents=6,
            service_recovery_verified=True,
            required_sockets=13,
            desktop_verified=False,
            activation_verified=False,
            runtime_token_grants=0,
            approval_token_grants=1,
            canonical_build=False,
        )
    seen.update([*ids, req["uuid"], req["nonce"], sid])
    return case


def diagnostics(path):
    # No raw console, arbitrary exception content, token or credential in CI output.
    if not path.is_file():
        return
    with path.open("rb") as file:
        data = file.read(4 * 1024**2).decode(errors="replace")
    markers = (
        "CF_CLOUD_INIT",
        "CF_SUPERVISOR",
        "CF_RUNNING_prepare",
        "CF_RUNNING_rebooted",
        "Linux version",
        "Cloud-init",
        "cf-archive-proof",
        "Traceback",
        "Kernel panic",
        "No bootable",
    )
    stages = re.findall(r"CF_(?:SEED_ERROR_|PROOF_ERROR_|PHASE_)[a-zA-Z0-9_]{1,60}", data)
    lines = re.findall(r'File "[^"]*/([a-zA-Z0-9_]+\.py)", line (\d+)', data)
    errors = re.findall(r"\b([A-Za-z]+Error|RegistryDenied):", data)
    print(
        "GUEST_DIAGNOSTICS",
        json.dumps(
            dict(
                markers=[m for m in markers if m in data],
                stages=stages[-95:],
                frames=lines[-15:],
                errors=errors[-8:],
            )
        ),
        flush=True,
    )


PROGRESS = ["prepare", "verified_media", "committed", "rebooted", "verified_reboot"]


def stages(req):
    if req["protocol"] == customer.PROTOCOL:
        return customer.STAGES
    return (
        PROGRESS[:2] + ["initial", "recovery"] + PROGRESS[2:]
        if req["protocol"] == domains.PROTOCOL
        else PROGRESS
    )


def read_progress(path, req, *, complete=False):
    if not path.exists() and not complete:
        return []
    require(
        path.is_file() and not path.is_symlink() and path.stat().st_size <= 8192,
        "Unexpected guest report file",
    )
    raw = path.read_bytes()
    lines = raw.split(b"\n")
    tail = lines.pop()
    require(not complete or not tail, "Truncated report")
    frames = []
    for i, line in enumerate(lines):
        data = json.loads(line, object_pairs_hook=vm.unique_pairs)
        require(data.pop("request_sha256") == fingerprint(req), "Unbound progress")
        stage = data.pop("stage")
        if stage == "failed":
            require(
                data["phase"] in ("prepare", "recovery", "rebooted")
                and data["code"].isalpha()
                and len(data["code"]) < 64
                and type(data["line"]) is int,
                "Unknown diagnostic",
            )
            print(
                "GUEST_TRACE",
                json.dumps({k: data[k] for k in ("frames", "exceptions", "steps")}, ensure_ascii=True)[
                    :1400
                ],
                flush=True,
            )
            raise RuntimeError(f"Guest {data['phase']} failed: {data['code']} line {data['line']}")
        require(i < len(stages(req)) and stage == stages(req)[i], "Unexpected guest progress")
        frames.append(data)
    if not complete:
        return frames
    require(len(frames) == len(stages(req)), "Missing guest progress")
    if req["protocol"] == customer.PROTOCOL:
        return customer.collect(req, frames)
    extra = {}
    if req["protocol"] == domains.PROTOCOL:
        initial, restart = frames[2:4]
        final = frames[4]
        require(
            set(restart) == {"boot"}
            and set(initial) == proof_fields(req)
            and DIGEST.fullmatch(initial["state_sha256"])
            and initial["state_sha256"] != final["state_sha256"]
            and all(initial[k] == final[k] for k in initial if k != "state_sha256"),
            "Recovery changed the sealed installation or missed the transaction",
        )
        extra = dict(recovery_boot=restart["boot"])
        del frames[2:4]
    start, media, before, end, after = frames
    require(
        set(start) == set(end) == {"boot"}
        and media == {}
        and before == after
        and set(before) == proof_fields(req),
        "State changed across boots",
    )
    return dict(
        request_sha256=fingerprint(req), boot=start["boot"], reboot=end["boot"], **extra, **before
    )


def execute(directory, plan, sid, kit_sha, seen, *, desktop=None):
    require(shutil.disk_usage(directory).free > 6 * 1024**3, "Insufficient scratch")
    req = dict(
        protocol=PROTOCOL,
        uuid=str(uuid.uuid4()),
        nonce=secrets.token_hex(32),
        edge=plan.edge(sid),
        preparation=vm.preparation(plan, sid),
        image_sha256=SHA,
        kit_sha256=kit_sha,
    )
    if req["preparation"] == vm.ASSISTED and os.environ.get("GITHUB_EVENT_NAME") == "pull_request":
        row = json.loads((directory / "delivery.json").read_bytes(), object_pairs_hook=vm.unique_pairs)
        require(row["commit"] == os.environ["GITHUB_SHA"], "Mixed delivery commits")
        req.update(uuid=row["operation"], delivery=row)
        vm.verified_file(
            directory / "assisted.tar", plan.target["bundle_sha256"], size=plan.target["bundle_size"]
        )
    if desktop is not None:
        operations = [str(uuid.uuid4())]
        if "delivery" in req:
            route = json.loads(
                (directory / "route.json").read_bytes(), object_pairs_hook=vm.unique_pairs
            )
            require(
                route["source"] == sid and route["commit"] == os.environ["GITHUB_SHA"], "Mixed routes"
            )
            operations = route["operations"]
        req.update(
            protocol=registered.PROTOCOL,
            graphics_sha256=desktop,
            service_route=dict(commit=os.environ["GITHUB_SHA"], operations=operations),
        )
    check_request(req)
    return run_guest(directory, req, sid, seen)


def service_guest(directory, snapshot, bundle, reference, *, fresh=False):
    require_host(directory)
    plan = matrix()
    vm.verified_file(directory / IMAGE, SHA)
    vm.verified_file(bundle, snapshot["bundle_sha256"], size=snapshot["bundle_size"])
    (chrome,) = (bundle.parent / "inputs").rglob("google-chrome-stable_*.deb")
    graphics.prepare(directory, directory / IMAGE, chrome, customer=fresh)
    req = dict(
        protocol=domains.PROTOCOL,
        uuid=str(uuid.uuid4()),
        nonce=secrets.token_hex(32),
        edge=dict(source=plan.target, target=snapshot),
        preparation="domain_services",
        graphics_sha256=graphics.inventory(directory / "graphics"),
        image_sha256=SHA,
        kit_sha256=hashlib.sha256((directory / "kit.tar").read_bytes()).hexdigest(),
    )
    if fresh:
        from scripts.clientflow_lab_customer_media import package

        req.update(
            protocol=customer.PROTOCOL,
            preparation="customer",
            api_sha256=package(directory, bundle.parent / "inputs"),
        )
    sid = check_request(req)
    require(shutil.disk_usage(directory).free > 6 * 1024**3, "Insufficient service VM scratch")
    case = run_guest(directory, req, sid, set(), pr_bundle=bundle)
    if fresh:
        print("PR_CUSTOMER_REBOOT=" + json.dumps(case, sort_keys=True), flush=True)
        return
    require(
        reference["snapshot"] == plan.target
        and reference["downloaded_bytes_verified"] is True
        and case["proof"]["local_source_sha256"] == reference["source_tree_sha256"]
        and case["proof"]["local_manifest_sha256"] == reference["manifest_sha256"],
        "Local rollback source differs from approved bytes",
    )
    print("PR_DOMAIN_REBOOT=" + json.dumps(case, sort_keys=True), flush=True)


def run_guest(directory, req, sid, seen, *, pr_bundle=None):
    media = directory / "media"
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        work = Path(tmp)
        (work / "request").write_text(json.dumps(req))
        make_seed(work, req, directory / "kit.tar", media, pr_bundle=pr_bundle)
        shutil.copyfile(VARS, work / "vars.fd")
        subprocess.run(
            [
                vm.IMAGE_TOOL,
                "create",
                "-q",
                "-f",
                "qcow2",
                "-F",
                "qcow2",
                "-b",
                str(directory / IMAGE),
                str(work / "disk.qcow2"),
                "20G" if req["protocol"] == registered.PROTOCOL else "12G",
            ],
            check=True,
            timeout=30,
        )
        optimized = offline_wait(directory, req)
        try:
            with subprocess.Popen(
                command(work, req, optimized=optimized),
                env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
                stdin=subprocess.DEVNULL,
            ) as proc:
                start = time.monotonic()
                reported = 0
                try:
                    while proc.poll() is None:
                        elapsed = time.monotonic() - start
                        console = work / "console"
                        require(
                            not console.exists() or console.stat().st_size <= 4 * 1024**2,
                            "Excessive guest output",
                        )
                        frames = read_progress(work / "proof", req)
                        while reported < len(frames):
                            print("LAB_PROGRESS", sid, stages(req)[reported], round(elapsed), flush=True)
                            reported += 1
                        require(elapsed < 360 or frames, "No boot receipt before guest deadline")
                        require(
                            elapsed
                            < (1800 if pr_bundle or req["protocol"] == registered.PROTOCOL else 1320),
                            "Guest deadline",
                        )
                        time.sleep(2)
                    require(proc.returncode == 0, "Guest process failed")
                finally:
                    if proc.poll() is None:
                        proc.kill()
            proof = read_progress(work / "proof", req, complete=True)
            case = validate(proof, req, seen)
            report_boot(directory, work / "console", req, sid, optimized)
            return case
        except Exception:
            diagnostics(work / "console")
            raise


def batch_width(started, directory, *, registered_desktop=False):
    if registered_desktop:
        return 1
    if not started or shutil.disk_usage(directory).free <= 30 * 1024**3:
        return 1
    memory = Path("/proc/meminfo")
    kib = (
        next(
            (
                int(line.split()[1])
                for line in memory.read_text().splitlines()
                if line.startswith("MemAvailable:")
            ),
            0,
        )
        if memory.is_file()
        else 0
    )
    return 2 if kib >= 11 * 1024**2 and len(os.sched_getaffinity(0)) >= 4 else 1


def replay(directory, lane):
    plan = matrix()
    selected = sources(plan, lane)
    require_host(directory)
    cloud = vm.verified_file(directory / IMAGE, SHA)
    kit = directory / "kit.tar"
    digest = hashlib.sha256(kit.read_bytes()).hexdigest()
    info = vm.verified_file(kit, digest)
    seen = set()

    desktop = None
    if os.environ.get("GITHUB_EVENT_NAME") == "pull_request":
        from scripts import clientflow_general_candidate_contract as contract

        version, spec = contract.identity(ROOT)
        if (version, spec["release_sequence"]) != (
            plan.target["target_version"],
            plan.target["target_release_sequence"],
        ):
            desktop = graphics.inventory(directory / "graphics")
            print("REGISTERED_MEDIA=" + desktop, flush=True)

    def one(sid):
        require_host(directory)
        print("LAB_START=" + sid, flush=True)
        for snapshot in (plan.sources[sid], plan.target):
            vm.verified_file(
                directory / "media" / (snapshot["target_release_id"] + ".tar"),
                snapshot["bundle_sha256"],
                size=snapshot["bundle_size"],
            )
        case = execute(directory, plan, sid, digest, set(), desktop=desktop)
        vm.unchanged(cloud, directory / IMAGE)
        vm.unchanged(info, kit)
        return case

    # Only the unprivileged 2-vCPU replay may share a runner.
    pending = list(selected)
    with ThreadPoolExecutor(max_workers=2) as pool:
        while pending:
            width = batch_width(bool(seen), directory, registered_desktop=desktop is not None)
            batch, pending = pending[:width], pending[width:]
            for case in pool.map(one, batch):
                require(
                    case == validate(case["proof"], case["request"], seen), "Repeated lane observation"
                )
                print("ARCHIVE_REBOOT_OBSERVED=" + json.dumps(case, sort_keys=True), flush=True)
    print(json.dumps(dict(lane=lane, observed=selected, total_required=len(plan.sources), **DENIALS)))


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=["prepare", "inputs", "replay"])
    parser.add_argument("directory", type=Path)
    parser.add_argument("lane", type=int, choices=range(LANES))
    args = parser.parse_args()
    require(os.geteuid() != 0, "Nonroot runner required")
    vm.check_directory(args.directory)
    if args.phase == "inputs":
        inputs(args.directory, args.lane)
    else:
        require(
            not any(
                os.environ.get(k) for k in ("GH_TOKEN", "GITHUB_TOKEN", "CLIENTFLOW_ARCHIVE_READ_TOKEN")
            ),
            "Repository credentials in lab",
        )
        if args.phase == "prepare":
            print(json.dumps(prepare(args.directory)))
        else:
            replay(args.directory, args.lane)
