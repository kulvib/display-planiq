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
PROTOCOL = "clientflow-disposable-systemd-v1"
PORT = "org.planiq.distribution"
MAX_RESULT = 32768


def validate_result(data, request):
    require(
        set(request) == {"edge", "uuid", "protocol", "nonce", "image_sha256"}
        and request["protocol"] == PROTOCOL
        and DIGEST.fullmatch(request["nonce"])
        and DIGEST.fullmatch(request["image_sha256"])
        and str(uuid.UUID(request["uuid"])) == request["uuid"],
        "Malformed request",
    )
    require(
        isinstance(data, dict)
        and set(data)
        == {
            "request",
            "boot",
            "reboot",
            "active",
            "restored",
            "high_water",
            "exchange",
            "interruption",
            "failure",
            "identity_sha256",
            "services",
        }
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
        and data["services"] == ["source", "restored", "target", "rebooted"]
        and data["interruption"] == "staged_sigkill_resumed"
        and data["failure"] == "health_check",
        "Missing recovery, service or reboot evidence",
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
        and exchange["authenticated_downloads"] == 2
        and exchange["events"] == EVENTS
        and all(DIGEST.fullmatch(exchange[key]) for key in ("credential_sha256", "journal_sha256")),
        "Missing isolated transport evidence",
    )
    return {
        "source": data["restored"],
        "edge_sha256": fingerprint(edge),
        "result_sha256": fingerprint(data),
        "image_sha256": request["image_sha256"],
        "journal_sha256": exchange["journal_sha256"],
        "credential_sha256": exchange["credential_sha256"],
        "boot": data["boot"],
        "reboot": data["reboot"],
    }


def command(overlay, target, result, request_file, machine_uuid):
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
        "-drive",
        f"file={target},if=virtio,format=raw,readonly=on,serial=cf-target",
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
        "nonce": secrets.token_hex(32),
        "uuid": str(uuid.uuid4()),
        "image_sha256": image_sha,
    }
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
        payload = json.loads(output.read_bytes())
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


def collect(paths, images):
    """Revalidate batches against the reviewed map. Treat even a full set as diagnostic."""
    plan = matrix()
    require(
        0 < len(paths) <= len(plan.sources)
        and set(images) == set(plan.sources)
        and len(set(images.values())) == len(images),
        "Unexpected lab inventory",
    )
    completed = []
    for path in paths:
        require(
            path.is_file() and path.stat().st_size <= 2 * MAX_RESULT * len(plan.sources), "Oversized batch"
        )
        report = json.loads(path.read_bytes())
        require(
            report["protocol"] == PROTOCOL
            and report["target"] == plan.target_id
            and report["registry_sha256"] == plan.registry_sha256
            and report["failed"] == []
            and report["counts_as_live"] is False
            and all(report[k] is False for k in NO_GRANT)
            and 0 < len(report["completed"]) <= len(plan.sources),
            "Incomplete batch",
        )
        for case in report["completed"]:
            data = case["proof"]
            request = data["request"]
            sid = case["source"]
            require(
                sid in images
                and request["edge"] == plan.edge(sid)
                and request["image_sha256"] == images[sid]
                and case == {**validate_result(data, request), "proof": data},
                "Unbound batch result",
            )
            append_case(completed, case)
    return summary(plan, completed, [])


def run(directory, images, *, selected=None):
    plan = matrix()
    require(
        os.geteuid() != 0 and os.access("/dev/kvm", os.R_OK | os.W_OK) and os.cpu_count() >= 4,
        "Dedicated non-root KVM account required",
    )
    require(
        directory.is_absolute()
        and directory.resolve(strict=True) == directory
        and directory.stat().st_uid == os.geteuid()
        and not directory.stat().st_mode & 0o077
        and not directory.is_relative_to(Path("/var/lib/clientflow-qualification-vm"))
        and not directory.is_relative_to(Path("/opt/clientflow"))
        and "," not in str(directory),
        "Use a private, separate lab directory",
    )
    sources = [selected] if selected else list(plan.sources)
    require(
        set(sources) == set(images)
        and set(images) <= set(plan.sources)
        and len(set(images.values())) == len(images),
        "Unexpected guest inventory",
    )
    target = directory / (plan.target_id + ".tar")
    completed, failed = [], []
    with os.fdopen(
        os.open(directory / ".matrix.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), "r+b"
    ) as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        original = verified_file(target, plan.target["bundle_sha256"], size=plan.target["bundle_size"])
        for sid in sources:
            try:
                case = execute(directory / (sid + ".raw"), target, plan.edge(sid), images[sid], directory)
                append_case(completed, case)
            except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as error:
                failed.append({"source": sid, "error": type(error).__name__})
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
        "vm_matrix_complete": len(completed) == len(plan.sources),
        "counts_as_live": False,
        **NO_GRANT,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lab", type=Path)
    parser.add_argument("--source")
    parser.add_argument("--collect", type=Path, nargs="+")
    parser.add_argument("--images", type=Path, help="Reviewed raw image SHA-256 map")
    args = parser.parse_args()
    plan = matrix()
    if args.collect:
        if args.lab or args.source or not args.images or args.images.stat().st_size > 65536:
            parser.error("Use --collect with the complete reviewed --images map only")
        report = collect(args.collect, json.loads(args.images.read_bytes()))
        print(json.dumps(report, sort_keys=True))
        return 0 if report["vm_matrix_complete"] else 3
    if args.lab is None and args.images is None and args.source is None:
        print(
            json.dumps(
                {
                    "protocol": PROTOCOL,
                    "target": plan.target_id,
                    "sources": [{"id": sid, "binding": fingerprint(plan.edge(sid))} for sid in plan.sources],
                    **NO_GRANT,
                }
            )
        )
        return 0
    if not args.lab or not args.images or args.images.stat().st_size > 65536:
        parser.error("Provide a bounded image map and a private lab directory")
    result = run(args.lab, json.loads(args.images.read_bytes()), selected=args.source)
    print(json.dumps(result, sort_keys=True))
    return int(bool(result["failed"]))


if __name__ == "__main__":
    raise SystemExit(main())
