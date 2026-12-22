#!/usr/bin/env python3
"""Engineering-only recovery/preflight of the dedicated qualification VM.

No release authority, client installation, browser login, signing or gate
mutation. Run only on the approved physical qualification host.
"""
import argparse
import fcntl
import hashlib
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
BOOT_CONFIG = ADMIN / "qualification-preflight.json"
MACHINE_ID = Path("/etc/machine-id")
MAX_CONFIG_BYTES = 4096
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


def distinct_json(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "duplicate_boot_config_key")
        result[key] = value
    return result


def validated_identity(args):
    require(all(isinstance(value, str) and pattern.fullmatch(value)
                for pattern, value in ((RELEASE, args.release),
                                       (COMMIT, args.runtime_commit),
                                       (DIGEST, args.source_digest),
                                       (SOURCE, args.guest_source)))
            and type(getattr(args, "recover_pinned_source", False)) is bool,
            "invalid_reviewed_identity")


def boot_config_values(data, machine_id):
    require(isinstance(data, dict) and set(data) == {
        "schema_version", "client_id", "machine_id", "release_id",
        "runtime_commit", "guest_source", "source_digest", "recover_pinned_source",
    } and type(data["schema_version"]) is int and data["schema_version"] == 1
        and type(data["client_id"]) is int and data["client_id"] == 3,
        "invalid_boot_config_schema")
    require(isinstance(machine_id, str) and re.fullmatch(r"[0-9a-f]{32}", machine_id)
            and machine_id != "0" * 32 and data["machine_id"] == machine_id,
            "qualification_host_mismatch")
    args = argparse.Namespace(release=data["release_id"], runtime_commit=data["runtime_commit"],
                              guest_source=data["guest_source"], source_digest=data["source_digest"],
                              recover_pinned_source=data["recover_pinned_source"])
    validated_identity(args)
    return args


def load_boot_config():
    require(os.geteuid() == 0, "root_required")
    directory(ROOT, 0)
    directory(ADMIN, 0)
    # No symlink, hardlink, FIFO, broad permissions, or unbounded read.
    fd = os.open(BOOT_CONFIG, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and info.st_nlink == 1
                and stat.S_IMODE(info.st_mode) == 0o600 and 0 < info.st_size <= MAX_CONFIG_BYTES,
                "unsafe_boot_config")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            raw = stream.read(MAX_CONFIG_BYTES + 1)
        require(len(raw) <= MAX_CONFIG_BYTES, "unsafe_boot_config")
    finally:
        os.close(fd)
    try:
        data = json.loads(raw, object_pairs_hook=distinct_json)
    except (UnicodeError, ValueError, RecursionError):
        raise PreflightError("invalid_boot_config_json") from None
    with MACHINE_ID.open("r", encoding="ascii") as stream:
        machine_id = stream.read(65).strip()
    return boot_config_values(data, machine_id)


def git_bytes(repo, *args, limit=1_000_000):
    # Local, reviewed Git object access only, with no inherited Git overrides
    # or credential prompts. Pin derivation does not deploy or authorize.
    env = dict(ENV, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null",
               GIT_NO_REPLACE_OBJECTS="1", GIT_TERMINAL_PROMPT="0", GIT_NO_LAZY_FETCH="1")
    result = sp.run(["git", "-C", str(repo), *args], env=env, stdin=sp.DEVNULL,
                    stdout=sp.PIPE, stderr=sp.DEVNULL, timeout=10)
    require(result.returncode == 0 and len(result.stdout) <= limit, "git_pin_unavailable")
    return result.stdout


def derive_pins(repo, commit):
    require(isinstance(commit, str) and COMMIT.fullmatch(commit), "invalid_reviewed_identity")
    require(git_bytes(repo, "cat-file", "-t", commit, limit=32) == b"commit\n",
            "git_pin_unavailable")
    inventory = ("SHA256SUMS.txt", *FILES)
    tree = git_bytes(repo, "ls-tree", "-r", "-z", "--full-tree", commit, "--", *inventory,
                     limit=10000)
    require(tree.endswith(b"\0"), "git_pin_unavailable")
    entries = {}
    try:
        for record in tree[:-1].split(b"\0"):
            prefix, path = record.decode("ascii").split("\t", 1)
            mode, kind, oid = prefix.split(" ")
            require(mode == "100644" and kind == "blob" and COMMIT.fullmatch(oid)
                    and path in inventory and path not in entries, "git_pin_unavailable")
            entries[path] = oid
    except (UnicodeError, ValueError):
        raise PreflightError("git_pin_unavailable") from None
    require(set(entries) == set(inventory), "git_pin_unavailable")

    def blob(path, limit):
        oid = entries[path]
        size = git_bytes(repo, "cat-file", "-s", oid, limit=32).strip()
        require(size.isdigit() and 0 < int(size) <= limit, "git_pin_unavailable")
        data = git_bytes(repo, "cat-file", "blob", oid, limit=limit)
        require(len(data) == int(size), "git_pin_unavailable")
        return data

    manifest = {}
    try:
        for line in blob("SHA256SUMS.txt", 1_000_000).decode("utf-8").splitlines():
            h, name = line.split("  ", 1)
            if name in FILES:
                require(DIGEST.fullmatch(h) and name not in manifest, "git_pin_unavailable")
                manifest[name] = h
    except (UnicodeError, ValueError):
        raise PreflightError("git_pin_unavailable") from None
    require(set(manifest) == set(FILES), "git_pin_unavailable")
    for path in FILES:
        require(hashlib.sha256(blob(path, 131072)).hexdigest() == manifest[path],
                "git_pin_checksum_mismatch")
    digest = hashlib.sha256("".join(
        f"{manifest[path]} {path}\n" for path in sorted(FILES)).encode()).hexdigest()
    return {"runtime_commit": commit, "source_digest": digest,
            "guest_source": "/opt/planiq-qualification-" + commit + "-source",
            "qualification_pass_claimed": False, "promotion_authorized": False,
            "deployment_authorized": False}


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
import ctypes, hashlib, os, pwd, re, shutil, stat, subprocess as sp, sys, tempfile, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.request import build_opener, HTTPRedirectHandler, ProxyHandler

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

def download_source(commit, name):
    class NoRedirect(HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None
    url = "https://raw.githubusercontent.com/kulvib/display-planiq/" + commit + "/" + name
    opener = build_opener(ProxyHandler({}), NoRedirect())
    with opener.open(url, timeout=8) as response:
        require(response.status == 200 and response.geturl() == url)
        data = response.read(131073)
    require(0 < len(data) <= 131072)
    return data

def publish_no_replace(stage, dest):
    # Linux renameat2 with RENAME_NOREPLACE prevents even a competing empty
    # directory from being overwritten. Fail closed if unavailable.
    rename = ctypes.CDLL(None, use_errno=True).renameat2
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    if rename(-100, os.fsencode(stage), -100, os.fsencode(dest), 1) != 0:
        raise OSError("source_publish_denied")

def ensure_source(src, expected, commit, names, recover, owner=0, fetch=download_source):
    if os.path.lexists(src):
        verify_source(src, expected, names, owner)
        return False
    require(recover is True and re.fullmatch(r"[0-9a-f]{40}", commit))
    require(len(names) == len(set(names)) == 10 and all(
        re.fullmatch(r"frontend/(?:scripts|src)/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+\.mjs", name)
        for name in names))
    safe(src.parent, stat.S_ISDIR, owner)
    stage = Path(tempfile.mkdtemp(prefix=".qualification-source-", dir=src.parent))
    try:
        def retrieve(name):
            data = fetch(commit, name)
            require(isinstance(data, bytes) and 0 < len(data) <= 131072)
            return name, data
        # The stage remains private until every byte matches the independently
        # approved inventory digest. No downloaded code executes during fetch.
        with ThreadPoolExecutor(max_workers=4) as pool:
            for name, data in pool.map(retrieve, names):
                p = stage / name
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(data)
        verify_source(stage, expected, names, owner)
        for p in stage.rglob("*"):
            p.chmod(0o755 if p.is_dir() else 0o644)
        stage.chmod(0o755)
        publish_no_replace(stage, src)
        verify_source(src, expected, names, owner)
        return True
    finally:
        if stage.exists():
            shutil.rmtree(stage)

def wait_graphical_session(env):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            result = sp.run(env + ["xdpyinfo"], timeout=min(5, max(1, deadline-time.monotonic())),
                            stdout=sp.DEVNULL, stderr=sp.DEVNULL)
            if result.returncode == 0:
                return
        except sp.TimeoutExpired:
            pass
        time.sleep(2)
    raise RuntimeError("graphical_session_pending")

"""

GUEST = GUEST_HELPERS + r"""
source, expected, commit, recover, *names = sys.argv[1:]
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
    require(recover in {"0", "1"})
    recovered = ensure_source(src, expected, commit, names, recover == "1")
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
    wait_graphical_session(env)
    stage = "deployed_frontend_identity"
    js = ("import {verifyLiveOperatorPreflight} from "
          + repr(str(src / "frontend/scripts/liveOperatorQualificationContract.mjs")) + ";"
          + "await verifyLiveOperatorPreflight({origin:'https://display.planiq.dk',"
          + "apiOrigin:'https://api.display.planiq.dk',clientId:3,commit:"
          + repr(commit) + ",backendCommit:" + repr(commit) + "});")
    sp.run(env + [str(node), "--input-type=module", "-"], input=js, text=True,
           check=True, timeout=25, stdout=sp.DEVNULL, stderr=sp.DEVNULL)
    print("GUEST_VERIFIED:RECOVERED" if recovered else "GUEST_VERIFIED", flush=True)
except (OSError, RuntimeError, AttributeError, sp.SubprocessError):
    print("GUEST_PREFLIGHT_PENDING:" + stage, flush=True)
    sys.exit(1)
"""


def guest_preflight(args):
    # All arguments are fixed inventory paths or regex-validated ASCII.
    remote = "sudo -n /usr/bin/timeout -k 5s 150s /usr/bin/python3 -I -B - " + " ".join(
        (args.guest_source, args.source_digest, args.runtime_commit,
         "1" if getattr(args, "recover_pinned_source", False) else "0", *FILES))
    result = command(*ssh_args(), remote, input_data=GUEST, timeout=165, allowed=(0, 1, 124, 137))
    require(result.returncode not in (124, 137), "guest_preflight_timeout")
    value = result.stdout.strip()
    if result.returncode == 1 and value in {
        "GUEST_PREFLIGHT_PENDING:" + stage for stage in (
            "guest_identity", "source_identity", "runtime_identity", "signer_metadata",
            "private_temp_directory", "node_syntax", "graphical_session",
            "deployed_frontend_identity")
    }:
        raise PreflightError(value.lower())
    require(result.returncode == 0 and value in {"GUEST_VERIFIED", "GUEST_VERIFIED:RECOVERED"},
            "guest_preflight_unavailable")
    recovered = value == "GUEST_VERIFIED:RECOVERED"
    require(not recovered or getattr(args, "recover_pinned_source", False),
            "unexpected_source_recovery")
    return recovered


def prepare(args):
    require(os.geteuid() == 0, "root_required")
    validated_identity(args)
    started = time.monotonic()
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
        ssh_ready = time.monotonic()
        recovered = guest_preflight(args)
        active_release(args.release)
        require(running(state()), "vm_not_running")
        return {"vm_preflight": "ready", "vm_reused": reused, "release_id": args.release,
                "runtime_commit": args.runtime_commit, "source_digest": args.source_digest,
                "source_recovered": recovered is True,
                "ssh_ready_ms": round((ssh_ready - started) * 1000),
                "preflight_total_ms": round((time.monotonic() - started) * 1000),
                "ordinary_login_required": True, "browser_started": False,
                "qualification_pass_claimed": False, "promotion_authorized": False,
                "deployment_authorized": False}
    finally:
        os.close(fd)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pin-from-git", type=Path,
                        help="derive exact source pins from a reviewed local Git commit; no host writes")
    parser.add_argument("--boot-config", action="store_true",
                        help="read only the fixed root-owned host-bound boot job")
    parser.add_argument("--release")
    parser.add_argument("--runtime-commit")
    parser.add_argument("--guest-source")
    parser.add_argument("--source-digest")
    parser.add_argument("--recover-pinned-source", action="store_true")
    args = parser.parse_args(argv)
    manual = (args.release, args.runtime_commit, args.guest_source, args.source_digest)
    if args.pin_from_git is not None:
        if (args.boot_config or args.runtime_commit is None or args.release is not None
                or args.guest_source is not None or args.source_digest is not None
                or args.recover_pinned_source):
            parser.error("--pin-from-git requires only --runtime-commit")
    elif args.boot_config:
        if any(value is not None for value in manual) or args.recover_pinned_source:
            parser.error("--boot-config cannot be combined with manual pins")
    elif not all(value is not None for value in manual):
        parser.error("all four reviewed identity pins are required")
    try:
        if args.pin_from_git is not None:
            result = derive_pins(args.pin_from_git, args.runtime_commit)
        else:
            if args.boot_config:
                args = load_boot_config()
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
