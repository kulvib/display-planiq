"""Canonical single-owner GNOME RDP lifecycle with independent pinned firewall and watchdog."""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import tempfile
import time

from . import clientflow_63d53_rdp_proof as proof

SOURCE: Path | None = None
STAGE = Path("/var/lib/clientflow/rdp-pilot-bundle-63d30")
LOCK = Path("/run/clientflow/rdp-lifecycle-v1.lock")
WATCHDOG_LOCK = Path("/run/clientflow-63d30-pilot.lock")
RENEW_SECONDS = 90
RUNNER = "clientflow_63d30_local_rdp_pilot.py"
GUARD = "clientflow_63d29_persistent_rdp_guard.py"
BROWSER = "clientflow_native_rdp_browser_pilot.py"
PINNED = {
    RUNNER: "e2465bf68687ba9de866c4ba359f9196df743193a513b2f83f54b66eb8aaaee0",
    GUARD: "b1ece1303f524fd81b2ea7d86c4a3131cf26cf1bb343c0e4025ed8e9a84231fa",
    BROWSER: "a347e87f013a45f15d125eb7f74f0b6210e1bba302894744f2414ee2290167ff",
}


class LifecycleDenied(RuntimeError):
    pass


def safe_directory(path: Path) -> None:
    meta = path.lstat()
    if not stat.S_ISDIR(meta.st_mode) or meta.st_uid != 0 or meta.st_mode & 0o022:
        raise LifecycleDenied("UNTRUSTED_LIFECYCLE_DIRECTORY")


def verified_source(directory: Path, name: str) -> Path:
    safe_directory(directory)
    path = directory / name
    meta = path.lstat()
    if (not stat.S_ISREG(meta.st_mode) or meta.st_uid != 0 or meta.st_mode & 0o022
            or not 0 < meta.st_size <= 128 * 1024
            or hashlib.sha256(path.read_bytes()).hexdigest() != PINNED[name]):
        raise LifecycleDenied("UNTRUSTED_PINNED_SOURCE")
    return path


def present(path: Path) -> bool:
    return path.exists() or path.is_symlink()


class PhysicalOperations:
    """Fixed commands only; no browser-controlled command, path or argument."""

    def preflight(self) -> None:
        self.client_id = proof.bound_client_id()
        if SOURCE is None:
            raise LifecycleDenied("VERIFIED_RELEASE_SOURCE_REQUIRED")
        safe_directory(proof.PROOF.parent)
        for name in PINNED:
            verified_source(SOURCE, name)
        # Never adopt, overwrite or stop a pre-existing operator session.
        if any(present(p) for p in (STAGE, proof.STATE.parent, proof.APPROVAL, proof.PROOF)):
            raise LifecycleDenied("PREEXISTING_RDP_STATE")

    def run(self, name: str, action: str, *, staged: bool = False) -> str:
        allowed = {RUNNER: {"stage", "start", "stop", "unstage", "status"},
                   BROWSER: {"arm", "disarm"}}
        if action not in allowed.get(name, set()) or (staged and name != RUNNER):
            raise LifecycleDenied("UNSUPPORTED_LIFECYCLE_ACTION")
        directory = STAGE if staged else SOURCE
        if directory is None:
            raise LifecycleDenied("VERIFIED_RELEASE_SOURCE_REQUIRED")
        verified_source(directory, GUARD)
        verified_source(directory, RUNNER)
        source = verified_source(directory, name)
        bootstrap = (
            "import sys,runpy; p=sys.argv[1]; "
            "sys.path.insert(0,p.rsplit('/',1)[0]); "
            "sys.argv=[p,sys.argv[2]]; runpy.run_path(p,run_name='__main__')"
        )
        # The privileged subprocess uses only the checked root-owned directory.
        result = subprocess.run(
            ["/usr/bin/python3", "-I", "-B", "-c", bootstrap, str(source), action],
            env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8"},
            capture_output=True, text=True, timeout=110, check=False,
        )
        if result.returncode:
            raise LifecycleDenied("PHYSICAL_" + action.upper() + "_FAILED")
        # Raw output may contain local diagnostics; do not relay it to a user.
        return result.stdout

    def stage(self) -> None:
        if "WATCHDOG_STAGED=True" not in self.run(RUNNER, "stage").splitlines():
            raise LifecycleDenied("WATCHDOG_NOT_ATTESTED")

    def start(self) -> None:
        if "RDP_EXISTING_SESSION_PILOT_ACTIVE=True" not in self.run(
                RUNNER, "start", staged=True).splitlines():
            raise LifecycleDenied("GNOME_NOT_ATTESTED")

    def arm(self) -> str:
        lines = self.run(BROWSER, "arm").splitlines()
        matches = [line.removeprefix("GNOME_TLS_SHA256=") for line in lines
                   if line.startswith("GNOME_TLS_SHA256=")]
        if ("NATIVE_RDP_BROWSER_GRANT=ARMED" not in lines or len(matches) != 1
                or not re.fullmatch(r"(?:[0-9A-F]{2}:){31}[0-9A-F]{2}", matches[0])):
            raise LifecycleDenied("BROWSER_GRANT_NOT_ATTESTED")
        return matches[0].replace(":", "").lower()

    def publish(self, session_id: str, fingerprint: str) -> None:
        grant = proof.root_json(proof.APPROVAL, 0o644)
        boot = proof.BOOT.read_text().strip()
        if (proof.bound_client_id() != self.client_id
                or type(grant.get("client_id")) is not int or grant["client_id"] != self.client_id
                or grant.get("boot_id") != boot or grant.get("hostname") != socket.gethostname()):
            raise LifecycleDenied("WRONG_PHYSICAL_GRANT")
        left = proof.remaining(grant.get("expires_wall"), grant.get("expires_mono"))
        if not 5 < left <= 360:
            raise LifecycleDenied("PHYSICAL_GRANT_EXPIRED")
        left = min(left, proof.MAX_PROOF_SECONDS)
        packet = {
            "schema": 1, "client_id": self.client_id, "boot_id": boot,
            "session_id": session_id, "pid": os.getpid(),
            "process_start": proof.process_start(os.getpid()),
            "expires_wall": time.time() + left,
            "expires_mono": time.monotonic() + left,
            "fingerprint": fingerprint,
        }
        fd = os.open(proof.PROOF, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w", encoding="ascii") as stream:
            os.fchmod(stream.fileno(), 0o600)
            json.dump(packet, stream, separators=(",", ":"))
            stream.flush()
            os.fsync(stream.fileno())
        proof.authorize(session_id)

    def renew(self, session_id: str) -> None:
        """Refresh only the currently owned live lease under the watchdog lock."""
        proof.canonical_session(session_id)
        # Reuse the physically tested, pinned GNOME/guard status operation.
        lines = self.run(RUNNER, "status", staged=True).splitlines()
        if not {"PILOT_STATE_EXISTS= True", "GUARD_KERNEL_VERIFIED= True",
                "ROOT_WATCHDOG_VERIFIED= True", "GNOME_RDP_SETTING= true",
                "RDP_LISTENERS_3389_3398= [3389]", "PILOT_EXPIRED= False"}.issubset(lines):
            raise LifecycleDenied("PHYSICAL_RENEWAL_NOT_ATTESTED")
        safe_directory(WATCHDOG_LOCK.parent)
        fd = os.open(WATCHDOG_LOCK, os.O_RDWR | os.O_NOFOLLOW)
        with os.fdopen(fd, "r+b") as lock:
            meta = os.fstat(lock.fileno())
            if (not stat.S_ISREG(meta.st_mode) or meta.st_uid != 0
                    or stat.S_IMODE(meta.st_mode) != 0o600):
                raise LifecycleDenied("UNTRUSTED_WATCHDOG_LOCK")
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                # The existing watchdog is checking the state. The caller
                # may retry on a later authorized renewal; never race cleanup.
                raise LifecycleDenied("WATCHDOG_BUSY") from None
            owner = proof.root_json(proof.PROOF, 0o600)
            state = proof.root_json(proof.STATE, 0o600)
            grant = proof.root_json(proof.APPROVAL, 0o644)
            boot = proof.BOOT.read_text().strip()
            if (proof.bound_client_id() != self.client_id
                    or type(owner.get("client_id")) is not int or owner["client_id"] != self.client_id
                    or owner.get("session_id") != session_id
                    or owner.get("pid") != os.getpid()
                    or owner.get("process_start") != proof.process_start(os.getpid())
                    or owner.get("boot_id") != boot
                    or state.get("phase") != "63D-30" or state.get("boot_id") != boot
                    or type(state.get("client_id")) is not int or state["client_id"] != self.client_id
                    or state.get("hostname") != socket.gethostname()
                    or grant.get("boot_id") != boot or grant.get("hostname") != socket.gethostname()
                    or type(grant.get("client_id")) is not int or grant["client_id"] != self.client_id
                    or grant.get("schema") != 1):
                raise LifecycleDenied("RENEWAL_BINDING_INVALID")
            for record, wall, mono in ((state, "deadline_wall", "deadline_mono"),
                                       (grant, "expires_wall", "expires_mono")):
                left = proof.remaining(record.get(wall), record.get(mono))
                if not 0 < left <= 360:
                    raise LifecycleDenied("RENEWAL_EXPIRED")
            wall = time.time() + RENEW_SECONDS
            mono = time.monotonic() + RENEW_SECONDS
            state.update(deadline_wall=wall, deadline_mono=mono)
            grant.update(expires_wall=wall, expires_mono=mono)
            # The watchdog sees the state atomically. If the process dies
            # between replacements the earlier expiry still fails closed.
            replace_root_json(proof.STATE, state, 0o600)
            replace_root_json(proof.APPROVAL, grant, 0o644)

    def revoke(self) -> None:
        # This path was absent at preflight and reserved by our exclusive lock.
        if present(proof.PROOF):
            meta = proof.PROOF.lstat()
            if not stat.S_ISREG(meta.st_mode) or meta.st_uid != 0:
                raise LifecycleDenied("UNKNOWN_PROOF_STATE")
            proof.PROOF.unlink()
        if present(proof.APPROVAL):
            self.run(BROWSER, "disarm")

    def stop(self) -> bool:
        verified = False
        if present(proof.STATE):
            output = self.run(RUNNER, "stop", staged=True).splitlines()
            if not {"RDP_STOPPED_AND_VERIFIED=True", "RDP_CREDENTIALS_AND_TLS_REMOVED=True",
                    "ROOT_WATCHDOG_AND_STAGED_CODE_REMOVED=True"}.issubset(output):
                raise LifecycleDenied("GNOME_CLEANUP_NOT_ATTESTED")
            verified = True
        elif present(STAGE):
            output = self.run(RUNNER, "unstage", staged=True).splitlines()
            if "ROOT_WATCHDOG_AND_STAGED_CODE_REMOVED=True" not in output:
                raise LifecycleDenied("WATCHDOG_CLEANUP_NOT_ATTESTED")
        if any(present(p) for p in (STAGE, proof.STATE.parent, proof.APPROVAL, proof.PROOF)):
            raise LifecycleDenied("LOCAL_RDP_CLEANUP_INCOMPLETE")
        return verified


def replace_root_json(path: Path, data: dict, mode: int) -> None:
    safe_directory(path.parent)
    fd, name = tempfile.mkstemp(prefix=".rdp-renew-", dir=path.parent)
    temp = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="ascii") as stream:
            os.fchmod(stream.fileno(), mode)
            json.dump(data, stream, separators=(",", ":"), ensure_ascii=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        if temp.exists():
            temp.unlink()


def run_owned_session(session_id: str, hold, *, operations=None, on_cleaned=None) -> None:
    """Hold the exclusive physical lease only while the authorized owner lives.

    The caller ties hold() to the authenticated agent socket. Only explicit
    authorized renewals refresh the independent watchdog deadline. Failure in cleanup
    propagates; never remove the independent firewall or watchdog ourselves.
    """
    proof.canonical_session(session_id)
    ops = operations if operations is not None else PhysicalOperations()
    safe_directory(LOCK.parent)
    fd = os.open(LOCK, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+b") as lock:
        meta = os.fstat(lock.fileno())
        if not stat.S_ISREG(meta.st_mode) or meta.st_uid != 0 or stat.S_IMODE(meta.st_mode) != 0o600:
            raise LifecycleDenied("UNTRUSTED_LIFECYCLE_LOCK")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise LifecycleDenied("RDP_LIFECYCLE_BUSY") from None
        ops.preflight()
        try:
            ops.stage()
            ops.start()
            fingerprint = ops.arm()
            ops.publish(session_id, fingerprint)
            completion = hold()
        finally:
            # Even if revoking the grant fails, attempt GNOME-first cleanup.
            try:
                ops.revoke()
            finally:
                verified = ops.stop()
        # This callback is still inside the exclusive lifecycle lock. It is
        # unreachable after any failed operation, even when cleanup succeeded.
        # Ordinary disconnects/expiry remain cleanup-only, not receipts.
        if on_cleaned is not None and completion is not None:
            if verified is not True:
                raise LifecycleDenied("GNOME_CLEANUP_NOT_ATTESTED")
            on_cleaned(completion)
