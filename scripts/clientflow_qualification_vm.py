#!/usr/bin/env python3
"""Engineering-only recovery/preflight of the dedicated qualification VM.

No release authority, client installation, browser login, signing or gate
mutation. Run only on the approved physical qualification host.
"""
import argparse
import fcntl
import json
import os
from pathlib import Path
import pwd
import re
import stat
import subprocess as sp
import sys
import time

ROOT = Path("/var/lib/clientflow-qualification-vm")
VM = ROOT / "vm"
ADMIN = ROOT / "admin"
SOCK = VM / "console.sock"
UNIT = "clientflow-qualification-vm.service"
QUSER = "clientflow-qualvm"
OVMF = Path("/usr/share/OVMF/OVMF_CODE_4M.fd")
QEMU = Path("/usr/bin/qemu-system-x86_64")
LOCK = Path("/run/clientflow-qualification-vm.prepare.lock")
ACTIVE = Path("/opt/clientflow/active")
RELEASE = re.compile(r"clientflow-\d+\.\d+\.\d+-seq-[1-9]\d*\Z")
COMMIT = re.compile(r"[0-9a-f]{40}\Z")
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
SOURCE = re.compile(r"/opt/planiq-qualification-[a-zA-Z0-9-]+-source\Z")
ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C",
       "SYSTEMD_PAGER": "cat", "SYSTEMD_COLORS": "0"}
FILES = (
    "frontend/scripts/liveOperatorAdministrativeEvidence.mjs",
    "frontend/scripts/liveOperatorQualificationContract.mjs",
    "frontend/scripts/liveOperatorSigningKey.mjs",
    "frontend/scripts/runLiveOperatorQualification.mjs",
    "frontend/src/pages/adminpages/clientflowDeploymentHistory.mjs",
    "frontend/src/pages/adminpages/clientflowRollbackPreview.mjs",
    "frontend/src/pages/adminpages/clientflowSelectedRollback.mjs",
    "frontend/src/pages/adminpages/clientflowStandardOrders.mjs",
    "frontend/src/utils/controlRoomPresentation.mjs",
    "frontend/src/utils/controlRoomReadValues.mjs",
)


class PreflightError(RuntimeError):
    pass


def require(condition, reason):
    if not condition:
        raise PreflightError(reason)


def command(*args, timeout=10, allowed=(0,), input_data=None):
    result = sp.run(args, input=input_data,
                    stdin=sp.DEVNULL if input_data is None else None,
                    stdout=sp.PIPE, stderr=sp.DEVNULL, env=ENV,
                    text=True, timeout=timeout)
    require(result.returncode in allowed, "command_failed:" + Path(args[0]).name)
    return result


def active_release(expected):
    require(ACTIVE.resolve(strict=True) == Path("/opt/clientflow/releases") / expected,
            "active_release_mismatch")


def directory(path, owner):
    info = path.lstat()
    require(stat.S_ISDIR(info.st_mode) and path.resolve() == path
            and info.st_uid == owner and not info.st_mode & 0o022,
            "unsafe_directory:" + path.name)


def regular(path, owner=None, private=False):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and path.resolve() == path
            and info.st_size > 0 and not info.st_mode & 0o022
            and (owner is None or info.st_uid == owner)
            and (not private or (info.st_nlink == 1 and not info.st_mode & 0o077)),
            "unsafe_file:" + path.name)


def inventory(uid):
    directory(ROOT, 0)
    directory(ADMIN, 0)
    # The unprivileged QEMU account may own its private data directory.
    require(VM.lstat().st_uid in (0, uid), "vm_directory_owner")
    directory(VM, VM.lstat().st_uid)
    for name in ("disk.qcow2", "seed.img", "vars.fd"):
        regular(VM / name)
        require((VM / name).lstat().st_uid in (0, uid), "vm_file_owner:" + name)
    regular(ADMIN / "guest-access", 0, private=True)
    regular(ADMIN / "known_hosts", 0)
    regular(OVMF, 0)
    regular(QEMU, 0)
    require(os.access(QEMU, os.X_OK), "qemu_not_executable")
    require(stat.S_ISCHR(Path("/dev/kvm").stat().st_mode), "kvm_unavailable")


def state():
    result = command("systemctl", "--no-pager", "show", UNIT,
                     "-p", "LoadState", "-p", "ActiveState", "-p", "SubState",
                     "-p", "User", "-p", "MainPID", "-p", "Result")
    fields = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
    require(set(fields) == {"LoadState", "ActiveState", "SubState", "User", "MainPID", "Result"},
            "vm_state_unavailable")
    return fields


def running(fields):
    return (fields["LoadState"] == "loaded" and fields["ActiveState"] == "active"
            and fields["SubState"] == "running" and fields["User"] == QUSER
            and fields["MainPID"].isdigit() and int(fields["MainPID"]) > 0)


def ssh_args():
    return ["ssh", "-T", "-F", "/dev/null", "-p", "46221",
            "-i", str(ADMIN / "guest-access"), "-o", "IdentitiesOnly=yes",
            "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
            "-o", "UserKnownHostsFile=" + str(ADMIN / "known_hosts"),
            "-o", "GlobalKnownHostsFile=/dev/null", "-o", "ConnectTimeout=5",
            "-o", "ClearAllForwardings=yes", "-o", "ForwardAgent=no",
            "-o", "ForwardX11=no", "vmadmin@127.0.0.1"]


def start_missing_vm(uid):
    require(command("pgrep", "-u", QUSER, allowed=(0, 1)).returncode == 1,
            "existing_vm_process")
    require(not command("ss", "-H", "-ltn", "sport = :46221").stdout.strip(),
            "existing_ssh_listener")
    require(not any(str(SOCK) in line
                    for line in command("ss", "-H", "-xl").stdout.splitlines()),
            "existing_console_listener")
    if os.path.lexists(SOCK):
        info = SOCK.lstat()
        require(stat.S_ISSOCK(info.st_mode) and info.st_uid == uid
                and stat.S_IMODE(info.st_mode) == 0o700,
                "unsafe_stale_console_socket")
        SOCK.unlink()
    command("systemd-run", "--unit=" + UNIT.removesuffix(".service"),
            "--property=User=" + QUSER, "--property=Group=" + QUSER,
            "--property=SupplementaryGroups=kvm", "--property=UMask=0077",
            "--property=MemoryMax=6G", "--property=CPUWeight=80",
            "--property=NoNewPrivileges=yes", str(QEMU),
            "-machine", "q35,accel=kvm", "-cpu", "host", "-smp", "4", "-m", "4096",
            "-drive", f"if=pflash,format=raw,readonly=on,file={OVMF}",
            "-drive", f"if=pflash,format=raw,file={VM / 'vars.fd'}",
            "-drive", f"if=virtio,format=qcow2,file={VM / 'disk.qcow2'}",
            "-drive", f"if=virtio,format=raw,readonly=on,file={VM / 'seed.img'}",
            "-netdev", "user,id=n0,hostfwd=tcp:127.0.0.1:46221-:22",
            "-device", "virtio-net-pci,netdev=n0", "-device", "virtio-rng-pci",
            "-display", "none", "-vnc", f"unix:{SOCK}",
            "-serial", f"file:{VM / 'serial.log'}", "-monitor", "none", timeout=15)


def wait_ssh():
    deadline = time.monotonic() + 100
    while time.monotonic() < deadline:
        fields = state()
        require(running(fields) or fields["ActiveState"] == "activating",
                "vm_not_running")
        if running(fields):
            try:
                result = command(*ssh_args(), "true", timeout=min(8, max(1, deadline-time.monotonic())),
                                 allowed=(0, 255))
                if result.returncode == 0:
                    return
            except sp.TimeoutExpired:
                pass
        time.sleep(2)
    raise PreflightError("verified_ssh_timeout")


# Executed only in the pinned SSH guest, not on the host. The values come
# from validated CLI arguments; no credentials or private key content are read.
GUEST_HELPERS = r"""
import hashlib, os, pwd, stat, subprocess as sp, sys
from pathlib import Path

def require(ok):
    if not ok:
        raise RuntimeError("guest_precondition")

def safe(p, kind, owner, private=False):
    s = p.lstat()
    require(kind(s.st_mode) and p.resolve() == p and s.st_uid == owner
            and not s.st_mode & 0o022
            and (not private or not s.st_mode & 0o077))
    return s

def verify_source(src, expected, names, owner=0):
    safe(src, stat.S_ISDIR, owner)
    found = []
    for p in src.rglob("*"):
        s = p.lstat()
        require(s.st_uid == owner and not s.st_mode & 0o022
                and p.resolve() == p
                and (stat.S_ISDIR(s.st_mode) or stat.S_ISREG(s.st_mode)))
        if stat.S_ISREG(s.st_mode):
            require(s.st_size <= 131072 and s.st_nlink == 1)
            found.append(p.relative_to(src).as_posix())
    require(sorted(found) == sorted(names) and len(found) == 10)
    dig = hashlib.sha256()
    for name in sorted(found):
        h = hashlib.sha256((src / name).read_bytes()).hexdigest()
        dig.update(f"{h} {name}\n".encode())
    require(dig.hexdigest() == expected)
"""

GUEST = GUEST_HELPERS + r"""
source, expected, commit, *names = sys.argv[1:]
src = Path(source)
node = Path("/opt/node-v24.21.0-linux-x64/bin/node")
home = Path("/home/qualifier")
key = home / ".local/share/planiq-operator-qualification/runner.pem"
tmp = home / "qualification-tmp"
stage = "guest_identity"
try:
    require(os.geteuid() == 0 and pwd.getpwnam("qualifier").pw_uid == 1001)
    stage = "source_identity"
    safe(Path("/opt"), stat.S_ISDIR, 0)
    verify_source(src, expected, names)
    stage = "runtime_identity"
    safe(node.parent.parent, stat.S_ISDIR, 0)
    safe(node.parent, stat.S_ISDIR, 0)
    safe(node, stat.S_ISREG, 0)
    require(sp.check_output([str(node), "--version"], text=True, timeout=5).strip() == "v24.21.0")
    require(os.access("/snap/bin/chromium", os.X_OK))
    stage = "signer_metadata"
    for p in (home, home / ".local", home / ".local/share", key.parent):
        safe(p, stat.S_ISDIR, 1001)
    s = safe(key, stat.S_ISREG, 1001, private=True)
    require(s.st_nlink == 1 and s.st_size > 0 and stat.S_IMODE(s.st_mode) == 0o600)
    stage = "private_temp_directory"
    s = safe(tmp, stat.S_ISDIR, 1001, private=True)
    require(stat.S_IMODE(s.st_mode) == 0o700)
    env = ["runuser", "-u", "qualifier", "--", "env", "-i",
           "HOME=/home/qualifier", "PATH=/usr/bin:/bin:/snap/bin", "LANG=C.UTF-8",
           "TMPDIR=" + str(tmp), "DISPLAY=:0", "XAUTHORITY=/home/qualifier/.Xauthority",
           "XDG_RUNTIME_DIR=/run/user/1001", "XDG_SESSION_TYPE=x11"]
    stage = "node_syntax"
    for name in names:
        sp.run(env + [str(node), "--check", str(src / name)], check=True,
               timeout=5, stdout=sp.DEVNULL, stderr=sp.DEVNULL)
    stage = "graphical_session"
    sp.run(env + ["xdpyinfo"], check=True, timeout=5,
           stdout=sp.DEVNULL, stderr=sp.DEVNULL)
    stage = "deployed_frontend_identity"
    js = ("import {verifyLiveOperatorPreflight} from "
          + repr(str(src / "frontend/scripts/liveOperatorQualificationContract.mjs")) + ";"
          + "await verifyLiveOperatorPreflight({origin:'https://display.planiq.dk',"
          + "apiOrigin:'https://api.display.planiq.dk',clientId:3,commit:"
          + repr(commit) + ",backendCommit:" + repr(commit) + "});")
    sp.run(env + [str(node), "--input-type=module", "-"], input=js, text=True,
           check=True, timeout=25, stdout=sp.DEVNULL, stderr=sp.DEVNULL)
    print("GUEST_VERIFIED", flush=True)
except (OSError, RuntimeError, sp.SubprocessError):
    print("GUEST_PREFLIGHT_PENDING:" + stage, flush=True)
    sys.exit(1)
"""


def guest_preflight(args):
    # All arguments are fixed inventory paths or regex-validated ASCII.
    remote = "sudo -n /usr/bin/python3 -I -B - " + " ".join(
        (args.guest_source, args.source_digest, args.runtime_commit, *FILES))
    result = command(*ssh_args(), remote, input_data=GUEST, timeout=90, allowed=(0, 1))
    value = result.stdout.strip()
    if result.returncode == 1 and value in {
        "GUEST_PREFLIGHT_PENDING:" + stage for stage in (
            "guest_identity", "source_identity", "runtime_identity", "signer_metadata",
            "private_temp_directory", "node_syntax", "graphical_session",
            "deployed_frontend_identity")
    }:
        raise PreflightError(value.lower())
    require(result.returncode == 0 and value == "GUEST_VERIFIED",
            "guest_preflight_unavailable")


def prepare(args):
    require(os.geteuid() == 0, "root_required")
    require(RELEASE.fullmatch(args.release) and COMMIT.fullmatch(args.runtime_commit)
            and DIGEST.fullmatch(args.source_digest) and SOURCE.fullmatch(args.guest_source),
            "invalid_reviewed_identity")
    fd = os.open(LOCK, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == 0
                and info.st_nlink == 1 and stat.S_IMODE(info.st_mode) == 0o600,
                "unsafe_lock")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise PreflightError("preparation_already_running") from None
        active_release(args.release)
        uid = pwd.getpwnam(QUSER).pw_uid
        require(uid != 0, "vm_user_invalid")
        inventory(uid)
        fields = state()
        reused = running(fields)
        if not reused:
            require(fields["LoadState"] == "not-found" and fields["ActiveState"] == "inactive",
                    "unexpected_existing_vm_unit")
            start_missing_vm(uid)
        wait_ssh()
        guest_preflight(args)
        active_release(args.release)
        require(running(state()), "vm_not_running")
        return {"vm_preflight": "ready", "vm_reused": reused, "release_id": args.release,
                "runtime_commit": args.runtime_commit, "source_digest": args.source_digest,
                "ordinary_login_required": True, "browser_started": False,
                "qualification_pass_claimed": False, "promotion_authorized": False,
                "deployment_authorized": False}
    finally:
        os.close(fd)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", required=True)
    parser.add_argument("--runtime-commit", required=True)
    parser.add_argument("--guest-source", required=True)
    parser.add_argument("--source-digest", required=True)
    args = parser.parse_args(argv)
    try:
        result = prepare(args)
    except PreflightError as exc:
        print(json.dumps({"vm_preflight": "pending", "reason": str(exc),
                          "qualification_pass_claimed": False}))
        return 1
    except (OSError, KeyError, sp.SubprocessError):
        print(json.dumps({"vm_preflight": "pending", "reason": "environment_unavailable",
                          "qualification_pass_claimed": False}))
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
