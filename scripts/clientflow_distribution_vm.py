"""Run one disposable, networkless KVM guest at a time. Never attach the browser VM.

Only the laboratory observation layer is produced here. No VM result is an
order, a live field journal or authority to change an installed client.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "backend")]
from service1.clientflow_distribution import DIGEST, NO_GRANT, matrix
from service1.clientflow_managed_release_registry import require
from service1.clientflow_rotation_planning import fingerprint
from service1.clientflow_distribution_seals import review_matrix
from scripts.clientflow_legacy_preparation import preparation, ASSISTED

QEMU = "/usr/bin/qemu-system-x86_64"
IMAGE_TOOL = "/usr/bin/qemu-img"
EVENTS = [
    "staged",
    "activation_started",
    "health_failed",
    "automatic_rollback_completed",
    "staged",
    "activation_started",
    "succeeded",
]
PROTOCOL = "clientflow-disposable-systemd-v4"
PORT = "org.planiq.distribution"
MAX_RESULT = 32768


def runner_digest():
    files = (
        "scripts/clientflow_distribution_vm.py",
        "scripts/clientflow_distribution_guest.py",
        "scripts/clientflow_legacy_preparation.py",
        "backend/service1/clientflow_distribution_1273.json",
        "client/release/lib/clientflow_release/transaction.py",
        "client/release/lib/clientflow_release/runtime_prepare.py",
        "client/release/lib/clientflow_release/install_coordinator.py",
        "scripts/clientflow_isolated_authority.py",
        "scripts/clientflow_isolated_client.py",
        "scripts/distribution-lab/clientflow-disposable-proof.service",
        "backend/service1/clientflow_distribution.py",
        "backend/service1/clientflow_distribution_seals.py",
        "backend/service1/clientflow_closed_selection.py",
        "backend/requirements.lock.txt",
    )
    return fingerprint({p: hashlib.sha256((ROOT / p).read_bytes()).hexdigest() for p in files})


def unique_pairs(items):
    result = {}
    for key, value in items:
        require(key not in result, "Duplicate input key")
        result[key] = value
    return result


def read_json(path, limit):
    require(not path.is_symlink() and path.is_file(), "Expected plain file")
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    require(0 < len(raw) <= limit, "Empty or oversized input")
    return json.loads(raw, object_pairs_hook=unique_pairs)


def validate_request(request):
    require(
        set(request)
        == {"edge", "preparation", "uuid", "protocol", "nonce", "image_sha256", "runner_sha256"}
        and request["runner_sha256"] == runner_digest()
        and request["protocol"] == PROTOCOL
        and DIGEST.fullmatch(request["nonce"])
        and DIGEST.fullmatch(request["image_sha256"])
        and str(uuid.UUID(request["uuid"])) == request["uuid"],
        "Malformed or outdated request",
    )
    plan = matrix()
    sid = request["edge"]["source"]["target_release_id"]
    require(
        fingerprint(request["edge"]) == fingerprint(plan.edge(sid))
        and request["preparation"] == preparation(plan, sid),
        "Unreviewed or incompatible source",
    )


def validate_result(data, request):
    validate_request(request)
    require(
        isinstance(data, dict)
        and set(data)
        == {
            "request",
            "preparation",
            "boot",
            "reboot",
            "active",
            "restored",
            "high_water",
            "exchange",
            "interruption",
            "failure",
            "identity_sha256",
            "prepared_runtime_sha256",
            "services",
            "graphs",
        }
        and data["preparation"] == request["preparation"]
        and fingerprint(data["request"]) == fingerprint(request),
        "Unexpected test result",
    )
    edge = request["edge"]
    source, target = edge["source"], edge["target"]
    for key in ("boot", "reboot"):
        require(str(uuid.UUID(data[key])) == data[key], "Invalid boot")
    require(
        data["boot"] != data["reboot"]
        and data["active"] == target["target_release_id"]
        and data["restored"] == source["target_release_id"]
        and data["high_water"] == target["target_release_sequence"]
        and DIGEST.fullmatch(data["identity_sha256"])
        and DIGEST.fullmatch(data["prepared_runtime_sha256"])
        and type(data["high_water"]) is int
        and data["services"] == ["source", "restored", "target", "rebooted"]
        and data["interruption"] == "staged_sigkill_resumed"
        and data["failure"] == "health_check",
        "Missing recovery, service or reboot evidence",
    )
    graphs = data["graphs"]
    require(type(graphs) is list and len(graphs) == 5, "Missing enrolled observations")
    for row, snap in zip(graphs, (source, source, source, target, target), strict=True):
        require(
            isinstance(row, dict)
            and set(row) == {"release_id", "services", "sockets", "units_sha256", "enrollment_sha256"}
            and row["release_id"] == snap["target_release_id"]
            and all(type(row[k]) is int and 0 < row[k] <= 256 for k in ("services", "sockets"))
            and row["services"] + row["sockets"] <= 256
            and all(
                isinstance(row[k], str) and DIGEST.fullmatch(row[k])
                for k in ("units_sha256", "enrollment_sha256")
            ),
            "Invalid enrolled service graph",
        )
    require(
        graphs[0] == graphs[1] == graphs[2]
        and graphs[3] == graphs[4]
        and graphs[0]["enrollment_sha256"] == graphs[3]["enrollment_sha256"],
        "Service graph or enrollment changed during recovery",
    )
    exchange = data["exchange"]
    require(
        set(exchange)
        == {
            "source",
            "source_sha256",
            "target",
            "target_sha256",
            "credential_sha256",
            "journal_sha256",
            "authenticated_downloads",
            "events",
        }
        and exchange["source"] == data["restored"]
        and exchange["target"] == data["active"]
        and exchange["source_sha256"] == source["bundle_sha256"]
        and exchange["target_sha256"] == target["bundle_sha256"]
        and type(exchange["authenticated_downloads"]) is int
        and exchange["authenticated_downloads"] == 2
        and exchange["events"] == EVENTS
        and all(DIGEST.fullmatch(exchange[key]) for key in ("credential_sha256", "journal_sha256")),
        "Missing isolated transport evidence",
    )
    return {
        "source": data["restored"],
        "preparation": request["preparation"],
        "edge_sha256": fingerprint(edge),
        "result_sha256": fingerprint(data),
        "image_sha256": request["image_sha256"],
        "journal_sha256": exchange["journal_sha256"],
        "credential_sha256": exchange["credential_sha256"],
        "boot": data["boot"],
        "reboot": data["reboot"],
    }


def readonly_media(path, role):
    require(role in {"cf-source", "cf-target", "cf-seed"}, "Unknown guest medium")
    # Modern QEMU assigns the serial number to the device, never the raw format.
    return [
        "-drive",
        f"file={path},if=none,id={role},format=raw,readonly=on",
        "-device",
        f"virtio-blk-pci,drive={role},serial={role}",
    ]


def command(overlay, target, result, request_file, machine_uuid, *, medium="cf-target"):
    # All paths are under our temporary directory. No guest NIC, shell,
    # SSH port, shared writable host directory or host device passthrough.
    return [
        QEMU,
        "-nodefaults",
        "-no-user-config",
        "-machine",
        "q35,accel=kvm",
        "-cpu",
        "host",
        "-smp",
        "2",
        "-m",
        "4096",
        "-nic",
        "none",
        "-display",
        "none",
        "-vga",
        "virtio",
        "-monitor",
        "none",
        "-serial",
        "none",
        "-uuid",
        machine_uuid,
        "-drive",
        f"file={overlay},if=virtio,format=qcow2,cache=none",
        *readonly_media(target, medium),
        "-fw_cfg",
        f"name=opt/planiq/distribution,file={request_file}",
        "-device",
        "virtio-serial",
        "-chardev",
        f"file,id=proof,path={result}",
        "-device",
        f"virtserialport,chardev=proof,name={PORT}",
    ]


def verified_file(path, digest, *, size=None):
    info = path.lstat()
    require(
        stat.S_ISREG(info.st_mode)
        and info.st_size > 0
        and info.st_nlink == 1
        and not info.st_mode & 0o022
        and (size is None or info.st_size == size)
        and DIGEST.fullmatch(digest),
        "Expected immutable regular input",
    )
    with path.open("rb") as stream:
        require(
            os.path.samestat(info, os.fstat(stream.fileno()))
            and hashlib.file_digest(stream, "sha256").hexdigest() == digest,
            "Input changed",
        )
    return info


def unchanged(before, path):
    after = path.lstat()
    require(
        os.path.samestat(before, after) and before.st_ctime_ns == after.st_ctime_ns,
        "Image or target changed during run",
    )


def execute(base, target, edge, image_sha, scratch):
    sid = edge["source"]["target_release_id"]
    info = verified_file(base, image_sha)
    request = {
        "protocol": PROTOCOL,
        "edge": edge,
        "preparation": preparation(matrix(), sid),
        "nonce": secrets.token_hex(32),
        "uuid": str(uuid.uuid4()),
        "image_sha256": image_sha,
        "runner_sha256": runner_digest(),
    }
    validate_request(request)
    with tempfile.TemporaryDirectory(dir=scratch, prefix="case-") as work:
        directory = Path(work)
        disk, output, config = (directory / n for n in ("root.qcow2", "proof", "request"))
        config.write_text(json.dumps(request))
        require(shutil.disk_usage(directory).free > 6 * 1024**3, "Insufficient guest scratch capacity")
        subprocess.run(
            [IMAGE_TOOL, "create", "-q", "-f", "qcow2", "-F", "raw", "-b", str(base), str(disk)],
            timeout=30,
            check=True,
        )
        subprocess.run(
            command(disk, target, output, config, request["uuid"]),
            timeout=1800,
            stdin=subprocess.DEVNULL,
            check=True,
            env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
        )
        unchanged(info, base)
        require(0 < output.stat().st_size <= MAX_RESULT, "Missing or excessive guest proof: " + sid)
        payload = read_json(output, MAX_RESULT)
        if isinstance(payload, dict) and set(payload) == {"stage", "request_sha256"}:
            require(
                payload["request_sha256"] == fingerprint(request)
                and payload["stage"] in ("exercise", "reboot_verification"),
                "Unbound guest failure",
            )
            raise GuestFailure(payload["stage"])
        case = validate_result(payload, request)
        # Keep the actual sanitized evidence, never a count without its inputs.
        return {**case, "proof": payload}


def append_case(completed, case):
    for old in completed:
        require(
            all(
                case[key] != old[key]
                for key in ("source", "image_sha256", "credential_sha256", "journal_sha256")
            )
            and not {case["boot"], case["reboot"]}.intersection((old["boot"], old["reboot"]))
            and all(case["proof"]["request"][k] != old["proof"]["request"][k] for k in ("nonce", "uuid")),
            "Repeated VM evidence",
        )
    completed.append(case)


class GuestFailure(ValueError):
    pass


def check_images(plan, images, selected=None):
    blocked = review_matrix(plan)
    eligible = {rid for rid, reason in blocked.items() if not reason}
    required = {selected} if selected is not None else eligible
    require(
        type(images) is dict
        and required <= set(images) <= set(plan.sources)
        and all(isinstance(digest, str) and DIGEST.fullmatch(digest) for digest in images.values())
        and len(set(images.values())) == len(images),
        "Unexpected lab inventory",
    )
    return blocked


def revalidate(plan, images, case):
    proof = case["proof"]
    request = proof["request"]
    sid = case["source"]
    require(
        sid in images
        and request["edge"] == plan.edge(sid)
        and request["image_sha256"] == images[sid]
        and fingerprint(case) == fingerprint({**validate_result(proof, request), "proof": proof}),
        "Unbound batch result",
    )


def collect(paths, images):
    """Combine disjoint passing cases without allowing a partial or forged total."""
    plan = matrix()
    check_images(plan, images)
    require(0 < len(paths) <= len(plan.sources), "Unexpected batch count")
    completed = []
    for path in paths:
        report = read_json(path, 2 * MAX_RESULT * len(plan.sources))
        cases = report["completed"]
        require(
            type(cases) is list
            and 0 < len(cases) <= len(plan.sources)
            and fingerprint(report) == fingerprint(summary(plan, cases, [])),
            "Incomplete batch",
        )
        for case in cases:
            revalidate(plan, images, case)
            append_case(completed, case)
    return summary(plan, completed, [])


def checkpoint(directory, plan, case):
    """Publish a complete result without replacing an earlier observation."""
    path = directory / (case["source"] + ".json")
    with tempfile.NamedTemporaryFile(dir=directory, mode="w") as tmp:
        json.dump(summary(plan, [case], []), tmp, sort_keys=True)
        tmp.flush()
        os.fsync(tmp.fileno())
        os.link(tmp.name, path)
        fd = os.open(directory, os.O_DIRECTORY | os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def previous_case(directory, plan, sid, images):
    path = directory / (sid + ".json")
    if not os.path.lexists(path):
        return None
    data = read_json(path, MAX_RESULT * 2)
    (case,) = data["completed"]
    require(
        case["source"] == sid and fingerprint(data) == fingerprint(summary(plan, [case], [])),
        "Changed checkpoint",
    )
    revalidate(plan, images, case)
    return case


def host_blockers():
    failures = []
    if os.geteuid() == 0:
        failures.append("dedicated_nonroot_account_required")
    if not os.access("/dev/kvm", os.R_OK | os.W_OK):
        failures.append("kvm_unavailable")
    if (os.cpu_count() or 0) < 4:
        failures.append("insufficient_cpu")
    memory = Path("/proc/meminfo")
    available = (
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
    if available <= 4 * 1024**2:
        failures.append("insufficient_available_memory")
    for tool in (QEMU, IMAGE_TOOL):
        if not os.access(tool, os.X_OK):
            failures.append(Path(tool).name + "_unavailable")
    return failures


def check_directory(directory):
    require(
        directory.is_dir()
        and directory.is_absolute()
        and directory.resolve(strict=True) == directory
        and directory.stat().st_uid == os.geteuid()
        and not directory.stat().st_mode & 0o077
        and not directory.is_relative_to(Path("/var/lib/clientflow-qualification-vm"))
        and not directory.is_relative_to(Path("/opt/clientflow"))
        and "," not in str(directory),
        "Use a private, separate lab directory",
    )


def preflight(directory, images):
    """Check all independent inputs once without creating a lock, overlay or result."""
    plan = matrix()
    failures = host_blockers()
    check_directory(directory)
    if shutil.disk_usage(directory).free <= 6 * 1024**3:
        failures.append("insufficient_scratch")
    try:
        check_images(plan, images)
    except (ValueError, TypeError):
        failures.append("invalid_image_map")
        images = {}
    missing, invalid = [], []
    for sid in [plan.target_id, *plan.sources]:
        target = sid == plan.target_id
        path = directory / (sid + (".tar" if target else ".raw"))
        if not os.path.lexists(path) or (not target and sid not in images):
            missing.append(sid)
            continue
        try:
            if target:
                verified_file(path, plan.target["bundle_sha256"], size=plan.target["bundle_size"])
            else:
                verified_file(path, images[sid])
        except (OSError, ValueError):
            invalid.append(sid)
    return dict(
        host_blockers=failures,
        missing_inputs=missing,
        invalid_inputs=invalid,
        ready_for_lab=not (failures or missing or invalid),
        runner_sha256=runner_digest(),
        **summary(plan, [], []),
    )


def run(directory, images, *, selected=None, resume=False):
    plan = matrix()
    require(not host_blockers(), "Dedicated non-root KVM account and tools required")
    check_directory(directory)
    sources = [selected] if selected else list(plan.sources)
    check_images(plan, images, selected)
    cache = directory / "results-v4"
    if resume:
        cache.mkdir(mode=0o700, exist_ok=True)
        require(
            not cache.is_symlink()
            and cache.is_dir()
            and cache.stat().st_uid == os.geteuid()
            and not cache.stat().st_mode & 0o077,
            "Unsafe checkpoint directory",
        )
    target = directory / (plan.target_id + ".tar")
    completed, failed = [], []
    with os.fdopen(
        os.open(directory / ".matrix.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), "r+b"
    ) as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        original = verified_file(target, plan.target["bundle_sha256"], size=plan.target["bundle_size"])
        # Validate all existing results before paying for another guest.
        pending = []
        for sid in sources:
            if sid not in images:
                failed.append({"source": sid, "error": "missing_reviewed_image"})
                continue
            case = previous_case(cache, plan, sid, images) if resume else None
            if case is None:
                pending.append(sid)
            else:
                append_case(completed, case)
        for sid in pending:
            try:
                case = execute(directory / (sid + ".raw"), target, plan.edge(sid), images[sid], directory)
                unchanged(original, target)
                append_case(completed, case)
            except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as error:
                failed.append(
                    {
                        "source": sid,
                        "error": str(error) if isinstance(error, GuestFailure) else type(error).__name__,
                    }
                )
            else:
                if resume:
                    checkpoint(cache, plan, case)
            unchanged(original, target)
        unchanged(original, target)
    return summary(plan, completed, failed)


def summary(plan, completed, failed):
    return {
        "protocol": PROTOCOL,
        "registry_sha256": plan.registry_sha256,
        "target": plan.target_id,
        "completed": completed,
        "failed": failed,
        "required": len(plan.sources),
        "vm_matrix_complete": (
            not failed
            and all(c["preparation"] == preparation(plan, c["source"]) for c in completed)
            and len(completed) == len(plan.sources)
            and {c["source"] for c in completed} == set(plan.sources)
        ),
        "missing_sources": sorted(set(plan.sources) - {c["source"] for c in completed}),
        "assisted_sources": sorted(c["source"] for c in completed if c["preparation"] == ASSISTED),
        "direct_forward_certified": False,
        "native_preparation_blockers": {sid: v for sid, v in review_matrix(plan).items() if v},
        "counts_as_live": False,
        **NO_GRANT,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lab", type=Path)
    parser.add_argument("--preflight", action="store_true", help="Verify inputs without guest execution")
    parser.add_argument("--source")
    parser.add_argument(
        "--resume", action="store_true", help="Recheck and save private per-source checkpoints"
    )
    parser.add_argument(
        "--check-host", action="store_true", help="Inspect prerequisites without launching guests"
    )
    parser.add_argument("--collect", type=Path, nargs="+")
    parser.add_argument("--images", type=Path, help="Reviewed raw image SHA-256 map")
    args = parser.parse_args()
    plan = matrix()
    if args.preflight:
        if not args.lab or not args.images or args.source or args.collect or args.resume or args.check_host:
            parser.error("--preflight requires only --lab and --images")
        report = preflight(args.lab, read_json(args.images, 65536))
        print(json.dumps(report, sort_keys=True))
        return 0 if report["ready_for_lab"] else 3
    if args.check_host:
        if args.lab or args.images or args.source or args.collect or args.resume:
            parser.error("--check-host runs alone")
        missing = host_blockers()
        print(
            json.dumps(
                {"host_blockers": missing, "runner_sha256": runner_digest(), **summary(plan, [], [])}
            )
        )
        return 3 if missing else 0
    if args.resume and (not args.lab or not args.images):
        parser.error("--resume requires --lab and --images")
    if args.collect:
        if args.lab or args.source or not args.images or args.images.stat().st_size > 65536:
            parser.error("Use --collect with the complete reviewed --images map only")
        report = collect(args.collect, read_json(args.images, 65536))
        print(json.dumps(report, sort_keys=True))
        return 0 if report["vm_matrix_complete"] else 3
    if args.lab is None and args.images is None and args.source is None:
        blockers = review_matrix(plan)
        print(
            json.dumps(
                {
                    "protocol": PROTOCOL,
                    "target": plan.target_id,
                    "runner_sha256": runner_digest(),
                    "sources": [
                        {
                            "id": sid,
                            "binding": fingerprint(plan.edge(sid)),
                            "preparation": preparation(plan, sid),
                            "native_preparation_blocker": blockers[sid],
                        }
                        for sid in plan.sources
                    ],
                    **NO_GRANT,
                }
            )
        )
        return 0
    if not args.lab or not args.images or args.images.stat().st_size > 65536:
        parser.error("Provide a bounded image map and a private lab directory")
    result = run(args.lab, read_json(args.images, 65536), selected=args.source, resume=args.resume)
    print(json.dumps(result, sort_keys=True))
    return int(bool(result["failed"]))


if __name__ == "__main__":
    raise SystemExit(main())
