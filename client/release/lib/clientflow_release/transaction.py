from __future__ import annotations

from dataclasses import dataclass
from copy import deepcopy
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import stat
import subprocess
import tempfile
import time
import uuid
from typing import Any, Callable

from .bundle import extract_verified_payload, open_verified_bundle
from . import install_coordinator
from .constants import INSTALL_MODE_UPDATE
from .crypto import sha256_file
from .filesystem import (
    atomic_symlink,
    atomic_write_bytes,
    atomic_write_json,
    ensure_real_directory,
    fsync_directory,
    load_secure_json,
    remove_tree_no_symlink,
)
from .runtime_prepare import prepare_runtime
from .rollback_verifier import verify_for_transaction
from clientflow_release_format.rollback_permit import SIGNED_ROLLBACK_MIN_SOURCE_SEQUENCE
from clientflow_release_format.rollback_permit import RollbackPermitError
from clientflow_release_format.constants import MAX_MEMBER_BYTES, MAX_PAYLOAD_BYTES

_RELEASE_ID_RE = re.compile(r"^clientflow-\d+\.\d+\.\d+-seq-[1-9]\d*$")
_APPROVAL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._:/@+-]{0,199}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
STATE_SCHEMA = 2
FIRST_ACTIVATION_GUI_HANDOFF = "/run/clientflow/preactivation-gui-handoff.json"


class TransactionError(RuntimeError):
    pass


class RuntimeIntegrityError(TransactionError):
    """Classify a sealed-runtime failure without recording paths or exception text."""

    REASONS = frozenset({
        "root_unsealed", "unreadable", "ownership_or_device", "directory_unsealed",
        "file_unsafe_or_bound", "link_or_special", "entry_bound", "empty",
        "directory_changed", "file_changed", "file_grew", "root_changed",
        "seal_missing", "seal_mismatch", "manifest_mismatch",
    })

    def __init__(self, reason: str, message: str) -> None:
        if reason not in self.REASONS:
            raise ValueError("Invalid runtime integrity failure category")
        self.reason = reason
        super().__init__(message)


class HealthCheckError(TransactionError):
    """Only bounded canonical unit names may enter durable failure evidence."""

    def __init__(self, units: list[str]) -> None:
        self.failed_units = sorted({
            unit for unit in units
            if isinstance(unit, str) and len(unit) <= 128
            and re.fullmatch(r"[A-Za-z0-9_.@:-]+\.(?:service|socket)", unit)
        })[:64]
        super().__init__("Health checks fejlede for: " + ", ".join(self.failed_units))


class CommandExecutionError(TransactionError):
    """A failed host command; expose only non-secret metadata in durable history."""

    def __init__(self, command: list[str], returncode: int, output: str) -> None:
        self.program = Path(command[0]).name
        self.returncode = returncode
        # Do not change the existing local exception diagnostics. The durable
        # release history below never stores the untrusted command output.
        super().__init__(
            f"Kommando fejlede ({returncode}): {' '.join(command)}\n{output[-4000:]}"
        )


def _safe_failure_details(exc: Exception, step: str) -> dict[str, Any]:
    """Bounded, credential-free diagnostics for root-owned release history."""
    details: dict[str, Any] = {
        "step": step,
        "error_type": type(exc).__name__,
    }
    if isinstance(exc, RuntimeIntegrityError):
        details["integrity_reason"] = exc.reason
    elif isinstance(exc, HealthCheckError):
        details["failed_units"] = list(exc.failed_units)
    elif isinstance(exc, CommandExecutionError):
        details["program"] = exc.program
        details["exit_code"] = exc.returncode
    elif isinstance(exc, subprocess.TimeoutExpired):
        details["program"] = Path(str(exc.cmd[0])).name if isinstance(exc.cmd, (list, tuple)) else "unknown"
        details["timeout_seconds"] = exc.timeout
    return details


@dataclass(frozen=True, slots=True)
class Layout:
    root: Path = Path("/")

    def path(self, absolute: str) -> Path:
        if not absolute.startswith("/"):
            raise ValueError("Layout paths must be absolute")
        if self.root == Path("/"):
            return Path(absolute)
        return self.root / absolute.lstrip("/")

    @property
    def install_root(self) -> Path:
        return self.path("/opt/clientflow")

    @property
    def releases(self) -> Path:
        return self.install_root / "releases"

    @property
    def active(self) -> Path:
        return self.install_root / "active"

    @property
    def state_root(self) -> Path:
        return self.path("/var/lib/clientflow/release")

    @property
    def state_file(self) -> Path:
        return self.state_root / "state.json"

    @property
    def lock_file(self) -> Path:
        return self.state_root / "transaction.lock"

    @property
    def unit_root(self) -> Path:
        return self.path("/etc/systemd/system")

    @property
    def sysusers_file(self) -> Path:
        return self.path("/usr/lib/sysusers.d/clientflow.conf")

    @property
    def tmpfiles_file(self) -> Path:
        return self.path("/usr/lib/tmpfiles.d/clientflow.conf")

    @property
    def stable_support_root(self) -> Path:
        return self.path("/usr/lib/clientflow")

    @property
    def stable_updater_root(self) -> Path:
        return self.stable_support_root / "updater"

    @property
    def stable_updater_pyz(self) -> Path:
        return self.stable_updater_root / "clientflow-updater.pyz"


class TransactionLock:
    def __init__(self, layout: Layout) -> None:
        self.layout = layout
        self.fd: int | None = None

    def __enter__(self):
        ensure_real_directory(self.layout.state_root, mode=0o700)
        self.fd = os.open(self.layout.lock_file, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        fcntl.flock(self.fd, fcntl.LOCK_EX)
        return self

    def __exit__(self, *_args):
        assert self.fd is not None
        fcntl.flock(self.fd, fcntl.LOCK_UN)
        os.close(self.fd)
        self.fd = None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _initial_state() -> dict[str, Any]:
    return {
        "schema_version": STATE_SCHEMA,
        "highest_release_sequence": 0,
        "active_release_id": None,
        "previous_release_id": None,
        "staged_release_id": None,
        "activation_intent": None,
        "installed": {},
        "history": [],
        "rollback_reports": {},
    }


def load_state(layout: Layout) -> dict[str, Any]:
    if not layout.state_file.exists():
        return _initial_state()
    state = load_secure_json(layout.state_file)
    if state.get("schema_version") != STATE_SCHEMA:
        raise TransactionError("Release state har forkert schema")
    if not isinstance(state.get("installed"), dict) or not isinstance(state.get("history"), list):
        raise TransactionError("Release state er korrupt")
    return state


def save_state(layout: Layout, state: dict[str, Any]) -> None:
    state["schema_version"] = STATE_SCHEMA
    state["history"] = list(state.get("history") or [])[-200:]
    atomic_write_json(layout.state_file, state, mode=0o600)


def _require_no_retention(state: dict[str, Any]) -> None:
    if state.get("retention_intent") is not None:
        raise TransactionError("Uafsluttet retentiontransaktion blokerer releaseændringer")


def _append_history(state: dict[str, Any], event: str, **details: Any) -> None:
    state.setdefault("history", []).append({"at": _now(), "event": event, **details})


def _validate_release_id(value: str) -> str:
    if not _RELEASE_ID_RE.fullmatch(value):
        raise TransactionError("release_id er ugyldigt")
    return value


def _validate_approval(value: str) -> str:
    if not _APPROVAL_RE.fullmatch(value):
        raise TransactionError("approval_reference er ugyldig")
    return value


def _read_active_release_id(layout: Layout) -> str | None:
    try:
        metadata = layout.active.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISLNK(metadata.st_mode):
        raise TransactionError("/opt/clientflow/active er ikke et symlink")
    target = os.readlink(layout.active)
    target_path = (layout.active.parent / target).resolve(strict=False)
    releases_root = layout.releases.resolve(strict=False)
    if target_path.parent != releases_root:
        raise TransactionError("Active-symlink peger uden for releases-kataloget")
    release_id = target_path.name
    _validate_release_id(release_id)
    return release_id


def _manifest_digest(manifest: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _manifest_provenance(
    manifest: dict[str, Any],
    *,
    bundle_size: int,
    bundle_sha256: str,
) -> dict[str, Any]:
    approval = manifest.get("release_approval") or {}
    source = manifest.get("source") or {}
    reference = _validate_approval(str(approval.get("reference") or ""))
    candidate_sha256 = str(approval.get("candidate_sha256") or "").strip().lower()
    source_commit = str(source.get("commit") or "").strip().lower()
    bundle_sha256 = str(bundle_sha256 or "").strip().lower()
    if not _SHA256_RE.fullmatch(candidate_sha256):
        raise TransactionError("Release manifest mangler canonical candidate SHA-256")
    if not _COMMIT_RE.fullmatch(source_commit):
        raise TransactionError("Release manifest mangler canonical source commit")
    if not _SHA256_RE.fullmatch(bundle_sha256):
        raise TransactionError("Staged bundle mangler canonical SHA-256")
    if not isinstance(bundle_size, int) or bundle_size <= 0:
        raise TransactionError("Staged bundle mangler canonical størrelse")
    return {
        "bundle_sha256": bundle_sha256,
        "bundle_size": bundle_size,
        "release_approval_reference": reference,
        "release_candidate_sha256": candidate_sha256,
        "source_commit": source_commit,
    }


def _assert_record_provenance(record: dict[str, Any], provenance: dict[str, Any]) -> None:
    for key, expected in provenance.items():
        if record.get(key) != expected:
            raise TransactionError(f"Installeret release har inkonsistent provenance: {key}")


def _canonical_activation_approval(
    layout: Layout,
    state: dict[str, Any],
    release_id: str,
    *,
    expected_approval_reference: str,
) -> str:
    installed = state.get("installed") or {}
    record = installed.get(release_id)
    if not isinstance(record, dict):
        raise TransactionError("Releasen er ikke staged")
    release_root = layout.releases / release_id
    manifest = load_secure_json(
        release_root / "release-manifest.json",
        max_bytes=8 * 1024 * 1024,
        forbidden_mode_bits=0o022,
    )
    if manifest.get("release_id") != release_id:
        raise TransactionError("Staged release-manifest matcher ikke release_id")
    if record.get("manifest_sha256") != _manifest_digest(manifest):
        raise TransactionError("Staged release-manifest matcher ikke release-state")
    provenance = _manifest_provenance(
        manifest,
        bundle_size=int(record.get("bundle_size") or 0),
        bundle_sha256=str(record.get("bundle_sha256") or ""),
    )
    _assert_record_provenance(record, provenance)
    _verify_prepared_runtime_seal(release_root, record, required=False)
    expected = _validate_approval(expected_approval_reference)
    canonical = provenance["release_approval_reference"]
    if expected != canonical:
        raise TransactionError(
            "approval_reference matcher ikke den immutable release-approval, som er bundet til artifactet"
        )
    return canonical


def _fsync_tree(root: Path) -> None:
    directories: list[Path] = [root]
    for path in sorted(root.rglob("*")):
        metadata = path.lstat()
        if stat.S_ISLNK(metadata.st_mode):
            raise TransactionError(f"Symlink blev fundet i releasekataloget: {path}")
        if stat.S_ISDIR(metadata.st_mode):
            directories.append(path)
            continue
        if not stat.S_ISREG(metadata.st_mode):
            raise TransactionError(f"Specialfil blev fundet i releasekataloget: {path}")
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    for directory in sorted(directories, key=lambda item: len(item.parts), reverse=True):
        fsync_directory(directory)


def _source_tree_digest(root: Path) -> str:
    """Digest only files originating in the verified payload, excluding generated runtime state."""
    excluded_roots = {"runtime", "runtime-python", ".python-extract"}
    excluded_files = {"release-ready.json", "release-manifest.json"}
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*"), key=lambda item: item.relative_to(root).as_posix()):
        relative = path.relative_to(root)
        if relative.parts and relative.parts[0] in excluded_roots:
            continue
        if relative.as_posix() in excluded_files:
            continue
        metadata = path.lstat()
        if stat.S_ISLNK(metadata.st_mode):
            raise TransactionError(f"Symlink blev fundet i releasekataloget: {path}")
        encoded = relative.as_posix().encode("utf-8")
        if stat.S_ISDIR(metadata.st_mode):
            digest.update(b"D\0" + encoded + b"\0")
            continue
        if not stat.S_ISREG(metadata.st_mode):
            raise TransactionError(f"Specialfil blev fundet i releasekataloget: {path}")
        file_digest = hashlib.sha256()
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            while chunk := os.read(descriptor, 1024 * 1024):
                file_digest.update(chunk)
        finally:
            os.close(descriptor)
        executable = b"1" if metadata.st_mode & stat.S_IXUSR else b"0"
        digest.update(
            b"F\0"
            + encoded
            + b"\0"
            + executable
            + b"\0"
            + str(metadata.st_size).encode("ascii")
            + b"\0"
            + file_digest.digest()
        )
    return digest.hexdigest()


def _prepared_runtime_digest(release_root: Path) -> str:
    """Bounded digest of the *sealed, generated* runtime, not a bundle digest.

    Use only after preparation from verified inputs, or for comparison with
    a previously recorded digest. Never execute the inspected interpreter.
    """
    runtime = release_root / "runtime"
    owner = os.geteuid()
    root = runtime.lstat()
    if not stat.S_ISDIR(root.st_mode) or root.st_uid != owner or stat.S_IMODE(root.st_mode) != 0o555:
        raise RuntimeIntegrityError("root_unsealed", "Generated runtime root is not sealed")
    entries = []
    total = 0

    def walk_error(exc):
        raise RuntimeIntegrityError("unreadable", "Generated runtime cannot be inspected") from exc

    for parent, directories, files in os.walk(runtime, followlinks=False, onerror=walk_error):
        for name in directories + files:
            path = Path(parent) / name
            meta = path.lstat()
            mode = stat.S_IMODE(meta.st_mode)
            if meta.st_uid != owner or meta.st_dev != root.st_dev:
                raise RuntimeIntegrityError("ownership_or_device", "Generated runtime ownership or device differs")
            if stat.S_ISDIR(meta.st_mode):
                if mode != 0o555:
                    raise RuntimeIntegrityError("directory_unsealed", "Generated runtime directory is not sealed")
            elif stat.S_ISREG(meta.st_mode):
                total += meta.st_size
                if (mode not in {0o444, 0o555} or meta.st_nlink != 1
                        or meta.st_size > MAX_MEMBER_BYTES or total > MAX_PAYLOAD_BYTES):
                    raise RuntimeIntegrityError("file_unsafe_or_bound", "Generated runtime file is unsafe or exceeds bound")
            else:
                raise RuntimeIntegrityError("link_or_special", "Generated runtime contains link or special file")
            entries.append((path.relative_to(runtime).as_posix(), path, meta))
            if len(entries) > 250000:
                raise RuntimeIntegrityError("entry_bound", "Generated runtime exceeds entry bound")
    if not entries:
        raise RuntimeIntegrityError("empty", "Generated runtime is empty")
    digest = hashlib.sha256(b"clientflow-prepared-runtime-v1\0")

    def identity(meta):
        return (meta.st_dev, meta.st_ino, meta.st_mode, meta.st_uid,
                meta.st_nlink, meta.st_size, meta.st_mtime_ns, meta.st_ctime_ns)

    for name, path, meta in sorted(entries):
        encoded = name.encode("utf-8")
        if stat.S_ISDIR(meta.st_mode):
            if identity(path.lstat()) != identity(meta):
                raise RuntimeIntegrityError("directory_changed", "Generated runtime directory changed")
            digest.update(b"D\0" + encoded + b"\0")
            continue
        file_digest = hashlib.sha256()
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            if identity(os.fstat(fd)) != identity(meta):
                raise RuntimeIntegrityError("file_changed", "Generated runtime file changed before hashing")
            count = 0
            while chunk := os.read(fd, 1024 * 1024):
                count += len(chunk)
                if count > meta.st_size:
                    raise RuntimeIntegrityError("file_grew", "Generated runtime file grew during hashing")
                file_digest.update(chunk)
            if count != meta.st_size or identity(os.fstat(fd)) != identity(meta):
                raise RuntimeIntegrityError("file_changed", "Generated runtime file changed during hashing")
        finally:
            os.close(fd)
        digest.update(b"F\0" + encoded + b"\0" +
                      str(stat.S_IMODE(meta.st_mode)).encode("ascii") + b"\0" +
                      str(meta.st_size).encode("ascii") + b"\0" + file_digest.digest())
    if identity(runtime.lstat()) != identity(root):
        raise RuntimeIntegrityError("root_changed", "Generated runtime root changed")
    return digest.hexdigest()


def _verify_prepared_runtime_seal(release_root: Path, record: dict, *, required: bool = True):
    """Legacy/orphan records stay unsealed; never backfill from observed bytes."""
    if "prepared_runtime_sha256" not in record and not required:
        return None
    expected = record.get("prepared_runtime_sha256")
    if not isinstance(expected, str) or not _SHA256_RE.fullmatch(expected):
        raise RuntimeIntegrityError("seal_missing", "Generated runtime has no trusted preparation seal")
    if _prepared_runtime_digest(release_root) != expected:
        raise RuntimeIntegrityError("seal_mismatch", "Generated runtime differs from preparation seal")
    return expected


def _make_immutable(root: Path, *, seal_root: bool = True) -> None:
    _fsync_tree(root)
    for path in sorted(root.rglob("*"), key=lambda item: len(item.parts), reverse=True):
        metadata = path.lstat()
        if stat.S_ISLNK(metadata.st_mode):
            raise TransactionError(f"Symlink blev fundet i releasekataloget: {path}")
        if stat.S_ISDIR(metadata.st_mode):
            os.chmod(path, 0o555)
        elif stat.S_ISREG(metadata.st_mode):
            executable = bool(metadata.st_mode & stat.S_IXUSR)
            os.chmod(path, 0o555 if executable else 0o444)
        else:
            raise TransactionError(f"Specialfil blev fundet i releasekataloget: {path}")
    os.chmod(root, 0o555 if seal_root else 0o755)
    _fsync_tree(root)
    fsync_directory(root.parent)


def _seal_published_release(root: Path) -> None:
    """Seal an atomically published release root before state is committed."""
    try:
        metadata = root.lstat()
    except FileNotFoundError as exc:
        raise TransactionError(
            "Publiceret releasekatalog mangler under forsegling"
        ) from exc
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
        raise TransactionError(
            "Publiceret releasekatalog er ugyldigt under forsegling"
        )
    os.chmod(root, 0o555)
    _fsync_tree(root)
    fsync_directory(root.parent)


def _validate_release_tree(release_root: Path, manifest: dict[str, Any]) -> None:
    if (release_root / "VERSION").read_text(encoding="utf-8").strip() != manifest["version"]:
        raise TransactionError("Payloadens VERSION matcher ikke manifestet")
    required = (
        "client-runtime/systemd/clientflow.target",
        "client-runtime/sysusers.d/clientflow.conf",
        "client-runtime/tmpfiles.d/clientflow.conf",
        "release/bin/clientflow-release-transaction",
        "release/updater/clientflow-updater.pyz",
        "release/lib/clientflow_release/transaction.py",
        "release/lib/clientflow_release_format/manifest.py",
    )
    for relative in required:
        path = release_root / relative
        if not path.is_file() or path.is_symlink():
            raise TransactionError(f"Releasepayloaden mangler {relative}")


def _validate_prepared_release_tree(release_root: Path, manifest: dict[str, Any]) -> None:
    _validate_release_tree(release_root, manifest)
    ready_path = release_root / "release-ready.json"
    runtime_python = release_root / "runtime/bin/python"
    helper_path = release_root / "release/bin/clientflow-release-transaction"
    for path in (ready_path, runtime_python, helper_path):
        try:
            metadata = path.lstat()
        except FileNotFoundError as exc:
            raise TransactionError(f"Forberedt release mangler {path.relative_to(release_root)}") from exc
        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
            raise TransactionError(f"Forberedt releasefil er ugyldig: {path.relative_to(release_root)}")
    if not os.access(runtime_python, os.X_OK):
        raise TransactionError("Forberedt runtime-Python er ikke eksekverbar")
    ready = load_secure_json(ready_path, max_bytes=64 * 1024, forbidden_mode_bits=0o022)
    expected = {
        "version": manifest["version"],
        "release_id": manifest["release_id"],
        "release_sequence": int(manifest["release_sequence"]),
        "python": str(manifest["runtime"]["python"]),
    }
    for key, value in expected.items():
        if ready.get(key) != value:
            raise TransactionError(f"release-ready.json matcher ikke manifestet: {key}")
    try:
        with helper_path.open("r", encoding="utf-8") as helper_file:
            first_line = helper_file.readline().rstrip("\n")
    except UnicodeDecodeError as exc:
        raise TransactionError("Releasehelperens shebang kunne ikke læses") from exc
    if first_line != "#!/opt/clientflow/active/runtime/bin/python":
        raise TransactionError("Releasehelperen bruger ikke den aktive, bundlede runtime")


def stage_bundle(
    bundle: Path,
    *,
    release_id: str,
    expected_bundle_sha256: str,
    install_mode: str = INSTALL_MODE_UPDATE,
    layout: Layout = Layout(),
) -> dict[str, Any]:
    release_id = _validate_release_id(release_id)
    expected_bundle_sha256 = str(expected_bundle_sha256 or "").strip().lower()
    if not _SHA256_RE.fullmatch(expected_bundle_sha256):
        raise TransactionError("expected_bundle_sha256 er ugyldig")

    bundle_handle = None
    try:
        try:
            manifest, payload, bundle_size, actual_bundle_sha256, bundle_handle = open_verified_bundle(
                bundle,
                require_deployable=True,
                required_install_mode=install_mode,
            )
        except (OSError, ValueError, RuntimeError) as exc:
            raise TransactionError(f"Releasebundlen kunne ikke verificeres sikkert: {exc}") from exc
        if actual_bundle_sha256 != expected_bundle_sha256:
            raise TransactionError("Releasebundlens SHA-256 matcher ikke den godkendte bundle-hash")
        if manifest["release_id"] != release_id:
            raise TransactionError("Bundle og release_id matcher ikke")

        provenance = _manifest_provenance(
            manifest,
            bundle_size=bundle_size,
            bundle_sha256=actual_bundle_sha256,
        )

        # Keep the verified bundle inode pinned for the complete extraction.
        # The payload is a bounded view into this exact handle, so no pathname
        # reopen or payload-sized memory copy participates in staging.
        with TransactionLock(layout):
            state = load_state(layout)
            _require_no_retention(state)
            if state.get("activation_intent") is not None:
                raise TransactionError(
                    "Ny release kan ikke stages, mens en activation transaction er uafsluttet"
                )
            sequence = int(manifest["release_sequence"])
            highest = int(state.get("highest_release_sequence") or 0)
            installed = state.setdefault("installed", {})
            final_root = layout.releases / release_id
            digest = _manifest_digest(manifest)
            if release_id in installed:
                record = installed[release_id]
                try:
                    final_metadata = final_root.lstat()
                except FileNotFoundError as exc:
                    raise TransactionError("Installeret release mangler på disk") from exc
                if stat.S_ISLNK(final_metadata.st_mode) or not stat.S_ISDIR(final_metadata.st_mode):
                    raise TransactionError("Installeret releasekatalog er ugyldigt")
                existing_manifest = load_secure_json(
                    final_root / "release-manifest.json",
                    max_bytes=8 * 1024 * 1024,
                    forbidden_mode_bits=0o022,
                )
                if record.get("manifest_sha256") != digest or _manifest_digest(existing_manifest) != digest:
                    raise TransactionError("Installeret release har samme ID men andet indhold")
                _assert_record_provenance(record, provenance)
                _validate_prepared_release_tree(final_root, existing_manifest)
                _verify_prepared_runtime_seal(final_root, record, required=False)
                state["staged_release_id"] = release_id
                _append_history(
                    state,
                    "stage_idempotent",
                    release_id=release_id,
                    bundle_sha256=actual_bundle_sha256,
                    release_approval_reference=provenance["release_approval_reference"],
                )
                save_state(layout, state)
                return {"status": "already_staged", "release_id": release_id, "release_sequence": sequence}
            if sequence <= highest:
                raise TransactionError("Anti-rollback afviste en ikke-stigende release sequence")
            ensure_real_directory(layout.releases, mode=0o755)
            if final_root.exists() or final_root.is_symlink():
                try:
                    final_metadata = final_root.lstat()
                except FileNotFoundError as exc:  # pragma: no cover - race protection
                    raise TransactionError("Releasekataloget forsvandt under recovery") from exc
                if stat.S_ISLNK(final_metadata.st_mode) or not stat.S_ISDIR(final_metadata.st_mode):
                    raise TransactionError("Orphan releasekatalog er ugyldigt")
                existing_manifest = load_secure_json(
                    final_root / "release-manifest.json",
                    max_bytes=8 * 1024 * 1024,
                    forbidden_mode_bits=0o022,
                )
                if _manifest_digest(existing_manifest) != digest:
                    raise TransactionError("Orphan releasekatalog matcher ikke den verificerede bundle")
                _validate_prepared_release_tree(final_root, existing_manifest)
                recovery_parent = Path(tempfile.mkdtemp(prefix=f".{release_id}.recovery.", dir=layout.releases))
                try:
                    source_root = extract_verified_payload(
                        payload,
                        recovery_parent / "payload",
                        expected_root=manifest["payload"]["root"],
                    )
                    payload.assert_unchanged()
                    if _source_tree_digest(source_root) != _source_tree_digest(final_root):
                        raise TransactionError("Orphan releasekatalogets source tree matcher ikke den verificerede bundle")
                finally:
                    shutil.rmtree(recovery_parent, ignore_errors=True)
                _seal_published_release(final_root)
                installed[release_id] = {
                    "version": manifest["version"],
                    "release_sequence": sequence,
                    "manifest_sha256": digest,
                    **provenance,
                    "staged_at": _now(),
                    "recovered_after_interrupted_stage": True,
                }
                state["highest_release_sequence"] = sequence
                state["staged_release_id"] = release_id
                _append_history(
                    state,
                    "stage_recovered",
                    release_id=release_id,
                    release_sequence=sequence,
                    bundle_sha256=actual_bundle_sha256,
                    release_approval_reference=provenance["release_approval_reference"],
                )
                save_state(layout, state)
                return {"status": "recovered_staged", "release_id": release_id, "release_sequence": sequence}
            temp_parent = Path(tempfile.mkdtemp(prefix=f".{release_id}.", dir=layout.releases))
            try:
                extracted_root = extract_verified_payload(
                    payload,
                    temp_parent / "payload",
                    expected_root=manifest["payload"]["root"],
                )
                payload.assert_unchanged()
                staged_root = temp_parent / release_id
                os.replace(extracted_root, staged_root)
                remove_tree_no_symlink(temp_parent / "payload")
                _validate_release_tree(staged_root, manifest)
                prepare_runtime(staged_root, manifest)
                atomic_write_json(staged_root / "release-manifest.json", manifest, mode=0o444)
                _validate_prepared_release_tree(staged_root, manifest)
                _make_immutable(staged_root, seal_root=False)
                prepared_runtime_sha256 = _prepared_runtime_digest(staged_root)
                os.replace(staged_root, final_root)
                _seal_published_release(final_root)
                temp_parent.rmdir()
            except Exception:
                if temp_parent.exists():
                    shutil.rmtree(temp_parent, ignore_errors=True)
                raise
            installed[release_id] = {
                "version": manifest["version"],
                "release_sequence": sequence,
                "manifest_sha256": digest,
                **provenance,
                "prepared_runtime_sha256": prepared_runtime_sha256,
                "staged_at": _now(),
            }
            state["highest_release_sequence"] = sequence
            state["staged_release_id"] = release_id
            _append_history(
                state,
                "staged",
                release_id=release_id,
                release_sequence=sequence,
                bundle_sha256=actual_bundle_sha256,
                release_approval_reference=provenance["release_approval_reference"],
            )
            save_state(layout, state)
            return {"status": "staged", "release_id": release_id, "release_sequence": sequence}
    finally:
        if bundle_handle is not None:
            bundle_handle.close()


def _atomic_copy(source: Path, destination: Path, *, mode: int) -> None:
    if not source.is_file() or source.is_symlink():
        raise TransactionError(f"Managed source er ugyldig: {source}")
    atomic_write_bytes(destination, source.read_bytes(), mode=mode)


_BOOTSTRAP_ONLY_UNITS = frozenset({
    "clientflow-first-activation.service",
    "clientflow-preactivation-gui.service",
})


# Independent physical containment must survive a failed release swap.
_NATIVE_RDP_PHYSICAL_PATHS = (
    "/var/lib/clientflow/rdp-pilot-63d30",
    "/var/lib/clientflow/rdp-pilot-bundle-63d30",
    "/run/clientflow/native-rdp-approved",
    "/run/clientflow/rdp-session-proof-v1.json",
    "/run/clientflow-rdp-63d30",
    "/etc/clientflow/rdp-guard-63d29",
    "/etc/systemd/system/clientflow-63d29-rdp-guard.service",
    "/etc/systemd/system/clientflow-63d30-rdp-watchdog.service",
    "/etc/systemd/system/clientflow-63d30-rdp-watchdog.timer",
    "/etc/systemd/system/display-manager.service.d/clientflow-63d29-rdp-guard.conf",
)
_NATIVE_RDP_TEMPLATES = frozenset({
    "clientflow-rdp-lifecycle@.service", "clientflow-rdp-sealer@.service",
})
_NATIVE_RDP_SOCKET_UNITS = ("clientflow-rdp-lifecycle.socket", "clientflow-rdp-sealer.socket")


def _native_rdp_physical_pending(layout: Layout) -> bool:
    return any(layout.path(name).exists() or layout.path(name).is_symlink()
               for name in _NATIVE_RDP_PHYSICAL_PATHS)


_NATIVE_RDP_TEMPORARY_PATHS = (
    "/usr/local/libexec/clientflow/native-rdp-pilot",
    "/run/clientflow-63d54-operator/shadow",
)


def _assert_no_temporary_rdp_override(layout: Layout) -> None:
    # An interrupted pilot can leave privileged sources without unit files.
    # The passive operator receipt left after rollback is not an override.
    for name in _NATIVE_RDP_TEMPORARY_PATHS:
        path = layout.path(name)
        if path.exists() or path.is_symlink():
            raise TransactionError("Temporary RDP source must be rolled back before activation")
    for name in (*_NATIVE_RDP_SOCKET_UNITS, *_NATIVE_RDP_TEMPLATES):
        path = layout.path("/run/systemd/system/" + name)
        if path.exists() or path.is_symlink():
            raise TransactionError("Temporary RDP unit must be rolled back before activation")
    for base in ("/run/systemd/system", "/etc/systemd/system"):
        folder = layout.path(base + "/clientflow-remote-desktop-agent.service.d")
        if folder.is_symlink() or (folder.is_dir() and any(folder.glob("*native-rdp*.conf"))):
            raise TransactionError("Temporary RDP agent override must be rolled back before activation")


_TEMPORARY_LIVESTREAM_PATHS = (
    "/run/clientflow-63d77-hls",
    "/run/clientflow-63d76-livestream",
    "/run/clientflow-63d72f-hls",
)


def _assert_no_temporary_livestream_override(layout: Layout) -> None:
    for name in _TEMPORARY_LIVESTREAM_PATHS:
        path = layout.path(name)
        if path.exists() or path.is_symlink():
            raise TransactionError("Temporary Livestream source must be rolled back before activation")
    for base in ("/run/systemd/system", "/etc/systemd/system"):
        for unit in ("clientflow-livestream-producer.service", "clientflow-livestream-uploader.service"):
            folder = layout.path(base + "/" + unit + ".d")
            if folder.is_symlink() or (folder.is_dir() and any(folder.glob("63d*.conf"))):
                raise TransactionError("Temporary Livestream override must be rolled back before activation")


def _assert_no_temporary_media_override(layout: Layout) -> None:
    _assert_no_temporary_rdp_override(layout)
    _assert_no_temporary_livestream_override(layout)


def _managed_unit_paths(layout: Layout) -> list[Path]:
    """Return release-owned ClientFlow units, never temporary bootstrap units.

    First-activation and pre-activation GUI units are installed by the outer
    bootstrap and must survive the release transaction until the bootstrap
    lifecycle cleans them up after durable activation health.
    """
    if not layout.unit_root.exists():
        return []
    paths: set[Path] = set()
    for pattern in ("clientflow*.service", "clientflow*.socket", "clientflow*.target", "clientflow*.timer"):
        paths.update(layout.unit_root.glob(pattern))
    target = layout.unit_root / "clientflow.target"
    if target.exists() or target.is_symlink():
        paths.add(target)
    return sorted(path for path in paths if path.name not in _BOOTSTRAP_ONLY_UNITS)


def _remove_managed_units(layout: Layout) -> None:
    _assert_no_temporary_media_override(layout)
    if _native_rdp_physical_pending(layout):
        raise TransactionError("RDP physical cleanup pending; preserve guard and watchdog")
    for path in _managed_unit_paths(layout):
        metadata = path.lstat()
        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
            raise TransactionError(f"Managed systemd-definition er ikke en almindelig fil: {path}")
        path.unlink()
    if layout.unit_root.exists():
        fsync_directory(layout.unit_root)


def _validated_kiosk_user(value: str) -> str:
    value = str(value or "").strip()
    if not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", value):
        raise TransactionError("kiosk-user i managed definition er ugyldig")
    if value == "root":
        raise TransactionError("kiosk-user i managed definition er ugyldig")
    if value.startswith("clientflow") and value != "clientflow-kiosk":
        raise TransactionError("kiosk-user i managed definition er ugyldig")
    return value


def _definition_kiosk_user(layout: Layout, explicit: str | None) -> str:
    if explicit:
        return _validated_kiosk_user(explicit)
    identity_path = layout.path("/etc/clientflow/identity.json")
    try:
        identity = load_secure_json(identity_path, max_bytes=64 * 1024, forbidden_mode_bits=0o077)
        return _validated_kiosk_user(str(identity["kiosk_user"]))
    except (KeyError, TypeError, ValueError, OSError) as exc:
        raise TransactionError("Kiosk-user kunne ikke læses fra ClientFlow identity") from exc


def _definition_kiosk_uid(
    layout: Layout,
    kiosk_user: str | None = None,
    explicit: int | None = None,
) -> int:
    username = _definition_kiosk_user(layout, kiosk_user)
    if explicit is not None:
        try:
            uid = int(explicit)
        except (TypeError, ValueError) as exc:
            raise TransactionError("Kiosk UID er ugyldigt") from exc
        if uid < 1000 or uid == 0:
            raise TransactionError("Kiosk UID matcher ikke en normal lokal bruger")
        return uid
    if layout.root != Path("/"):
        raise TransactionError("Kiosk UID kræver eksplicit værdi uden for den aktive host")
    try:
        record = pwd.getpwnam(username)
    except KeyError as exc:
        raise TransactionError("Kiosk UID kunne ikke slås op fra canonical kiosk-user") from exc
    if record.pw_uid < 1000 or record.pw_uid == 0:
        raise TransactionError("Kiosk UID matcher ikke en normal lokal bruger")
    return record.pw_uid


def _definition_client_id(layout: Layout, explicit: int | None = None) -> int:
    if explicit is not None:
        try:
            client_id = int(explicit)
        except (TypeError, ValueError) as exc:
            raise TransactionError("Client ID i managed definition er ugyldigt") from exc
        if client_id <= 0:
            raise TransactionError("Client ID i managed definition er ugyldigt")
        return client_id
    identity_path = layout.path("/etc/clientflow/identity.json")
    try:
        identity = load_secure_json(identity_path, max_bytes=64 * 1024, forbidden_mode_bits=0o077)
        client_id = int(identity["client_id"])
    except (KeyError, TypeError, ValueError, OSError) as exc:
        raise TransactionError("Client ID kunne ikke læses fra ClientFlow identity") from exc
    if client_id <= 0:
        raise TransactionError("Client ID i managed definition er ugyldigt")
    return client_id


# Host compatibility policy survives swaps of immutable historical unit files.
# Use distinct names: systemd's more-specific same-name drop-in overrides the
# common prefix file. The updater must retain its separate write authority.
_RUNTIME_ENV_DROPIN = b"[Service]\nEnvironment=PYTHONDONTWRITEBYTECODE=1\n"
_RUNTIME_MOUNT_DROPIN = b"[Service]\nReadOnlyPaths=/opt/clientflow/releases -/usr/lib/clientflow/system-runtime\n"
_RUNTIME_MOUNT_UNITS = (
    "clientflow-platform-prepare.service",
    "clientflow-display-platform-prepare.service",
    "clientflow-system-broker.service",
)


def _runtime_protection_paths(layout: Layout) -> dict[Path, bytes]:
    result = {
        layout.unit_root / "clientflow-.service.d" /
        "60-planiq-sealed-runtime-environment.conf": _RUNTIME_ENV_DROPIN,
    }
    for unit in _RUNTIME_MOUNT_UNITS:
        result[layout.unit_root / (unit + ".d") /
               "61-planiq-sealed-runtime-mount.conf"] = _RUNTIME_MOUNT_DROPIN
    return result


def _check_runtime_protection_file(path: Path, expected: bytes) -> bool:
    """Only our exact host-owned file may be reused or removed."""
    for directory in (path.parent.parent, path.parent):
        try:
            meta = directory.lstat()
        except FileNotFoundError:
            return False
        if (not stat.S_ISDIR(meta.st_mode) or meta.st_uid != os.geteuid()
                or meta.st_mode & 0o022):
            raise TransactionError("Unsafe runtime protection directory")
    try:
        meta = path.lstat()
    except FileNotFoundError:
        return False
    if (not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.geteuid()
            or meta.st_nlink != 1 or stat.S_IMODE(meta.st_mode) != 0o644
            or meta.st_size != len(expected)):
        raise TransactionError("Unsafe runtime protection file")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as stream:
        actual = os.fstat(stream.fileno())
        if ((actual.st_dev, actual.st_ino, actual.st_size)
                != (meta.st_dev, meta.st_ino, meta.st_size)
                or stream.read(len(expected) + 1) != expected):
            raise TransactionError("Runtime protection file differs")
    return True


def _install_runtime_protection(layout: Layout) -> None:
    paths = _runtime_protection_paths(layout)
    # Validate every existing path before making changes.
    missing = [path for path, content in paths.items()
               if not _check_runtime_protection_file(path, content)]
    for path in missing:
        atomic_write_bytes(path, paths[path], mode=0o644)


def _remove_runtime_protection(layout: Layout) -> None:
    paths = _runtime_protection_paths(layout)
    existing = [path for path, content in paths.items()
                if _check_runtime_protection_file(path, content)]
    for path in existing:
        path.unlink()
        fsync_directory(path.parent)


def _apply_definitions(
    layout: Layout,
    release_root: Path,
    *,
    kiosk_user: str | None = None,
    kiosk_uid: int | None = None,
    client_id: int | None = None,
) -> list[str]:
    unit_source = release_root / "client-runtime/systemd"
    ensure_real_directory(layout.unit_root, mode=0o755)
    _install_runtime_protection(layout)
    _remove_managed_units(layout)
    unit_names: list[str] = []
    for source in sorted(unit_source.iterdir()):
        if source.suffix not in {".service", ".socket", ".target", ".timer"}:
            continue
        if not source.name.startswith("clientflow"):
            raise TransactionError("Uventet systemd unit i releasepayload")
        raw = source.read_bytes()
        kiosk_placeholder = b"@CLIENTFLOW_KIOSK_USER@"
        if kiosk_placeholder in raw:
            resolved = _definition_kiosk_user(layout, kiosk_user).encode("ascii")
            raw = raw.replace(kiosk_placeholder, resolved)
        kiosk_uid_placeholder = b"@CLIENTFLOW_KIOSK_UID@"
        if kiosk_uid_placeholder in raw:
            raw = raw.replace(
                kiosk_uid_placeholder,
                str(_definition_kiosk_uid(layout, kiosk_user, kiosk_uid)).encode("ascii"),
            )
        client_id_placeholder = b"@CLIENTFLOW_CLIENT_ID@"
        if client_id_placeholder in raw:
            raw = raw.replace(client_id_placeholder, str(_definition_client_id(layout, client_id)).encode("ascii"))
        atomic_write_bytes(layout.unit_root / source.name, raw, mode=0o644)
        unit_names.append(source.name)
    _atomic_copy(release_root / "client-runtime/sysusers.d/clientflow.conf", layout.sysusers_file, mode=0o644)
    _atomic_copy(release_root / "client-runtime/tmpfiles.d/clientflow.conf", layout.tmpfiles_file, mode=0o644)
    return unit_names


def _remove_definitions(layout: Layout) -> None:
    _remove_managed_units(layout)
    _remove_runtime_protection(layout)
    for path in (layout.sysusers_file, layout.tmpfiles_file):
        if path.exists() or path.is_symlink():
            metadata = path.lstat()
            if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
                raise TransactionError(f"Managed definition er ikke en almindelig fil: {path}")
            path.unlink()
            fsync_directory(path.parent)


def _run(command: list[str], *, timeout: int = 180, check: bool = True) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        command,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=timeout,
        env={"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
             "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1"},
    )
    if check and result.returncode != 0:
        raise CommandExecutionError(command, result.returncode, result.stdout)
    return result


def _prepare_remote_desktop_home_access(layout: Layout, kiosk_user: str = "clientflow-kiosk") -> None:
    """Grant only the isolated RD agent ACL access to the canonical kiosk home."""
    if layout.root != Path("/"):
        return
    if kiosk_user != "clientflow-kiosk":
        raise TransactionError("Remote Desktop filadgang kræver canonical kiosk-user")
    home = Path(f"/home/{kiosk_user}")
    try:
        metadata = home.lstat()
    except FileNotFoundError as exc:
        raise TransactionError("Remote Desktop kiosk-home mangler") from exc
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
        raise TransactionError("Remote Desktop kiosk-home er ikke en almindelig mappe")
    resolved = home.resolve(strict=True)
    if resolved != home:
        raise TransactionError("Remote Desktop kiosk-home må ikke være et symlink")

    agent = "clientflow-remote-desktop-agent"
    # -P is deliberately physical: ACL provisioning must never follow symlinks
    # out of /home/clientflow-kiosk. rwX grants write to files and traverse/write
    # to directories while preserving the agent's non-root identity.
    _run(["/usr/bin/setfacl", "-P", "-R", "-m", f"u:{agent}:rwX", str(home)], timeout=600)
    _run([
        "/usr/bin/find", str(home), "-xdev", "-type", "d", "-exec",
        "/usr/bin/setfacl", "-m", f"d:u:{agent}:rwx", "{}", "+",
    ], timeout=600)


def _systemd_prepare(layout: Layout) -> None:
    if layout.root != Path("/"):
        return
    _run(["/usr/bin/systemd-sysusers", str(layout.sysusers_file)])
    _run(["/usr/bin/systemd-tmpfiles", "--create", str(layout.tmpfiles_file)])
    _prepare_remote_desktop_home_access(layout)
    _run(["/usr/bin/systemctl", "daemon-reload"])


_UPDATE_CONTROL_PLANE_UNITS = frozenset({
    "clientflow-updater.service",
    "clientflow-updater.timer",
    "clientflow-update-controller.service",
})


def _runtime_unit_names(layout: Layout) -> list[str]:
    names = {path.name for path in _managed_unit_paths(layout)}
    excluded = _UPDATE_CONTROL_PLANE_UNITS | _BOOTSTRAP_ONLY_UNITS | _NATIVE_RDP_TEMPLATES
    return sorted(name for name in names if name not in excluded)


def _native_rdp_active_instances() -> bool:
    result = _run(["/usr/bin/systemctl", "list-units", "--all", "--plain", "--no-legend", "--no-pager",
                   "clientflow-rdp-lifecycle@*.service", "clientflow-rdp-sealer@*.service"], timeout=10)
    for line in result.stdout.splitlines():
        fields = line.split()
        if not fields:
            continue
        if len(fields) < 4 or not re.fullmatch(r"clientflow-rdp-(?:lifecycle|sealer)@.+\.service", fields[0]):
            raise TransactionError("Unknown native RDP instance state")
        if fields[2] not in {"inactive", "failed"}:
            return True
    return False


def _quiesce_native_rdp(layout: Layout) -> None:
    """Close admission, then agent; never kill a physical recovery owner."""
    _assert_no_temporary_rdp_override(layout)
    admission = layout.unit_root / _NATIVE_RDP_SOCKET_UNITS[0]
    if not admission.is_file():
        if _native_rdp_physical_pending(layout):
            raise TransactionError("Previous RDP pilot must be safely stopped before activation")
        return
    _run(["/usr/bin/systemctl", "stop", _NATIVE_RDP_SOCKET_UNITS[0]], timeout=30)
    _run(["/usr/bin/systemctl", "stop", "clientflow-remote-desktop-agent.service"], timeout=45)
    for name in (_NATIVE_RDP_SOCKET_UNITS[0], "clientflow-remote-desktop-agent.service"):
        result = _run(["/usr/bin/systemctl", "show", name, "-p", "ActiveState", "--value"], timeout=10, check=False)
        if result.returncode != 0 or result.stdout.strip() not in {"inactive", "failed"}:
            raise TransactionError("RDP admission or agent did not stop")
    deadline = time.monotonic() + 150
    while _native_rdp_active_instances() or _native_rdp_physical_pending(layout):
        if time.monotonic() >= deadline:
            raise TransactionError("RDP physical cleanup pending; preserve guard and watchdog")
        time.sleep(1)


def _quiesce_runtime(layout: Layout, *, require_target: bool = True) -> None:
    _assert_no_temporary_livestream_override(layout)
    if layout.root != Path("/"):
        return
    _quiesce_native_rdp(layout)
    units = _runtime_unit_names(layout)
    if require_target and "clientflow.target" not in units:
        raise TransactionError("Canonical clientflow.target mangler før runtime-quiesce")
    if not units:
        return
    _run(["/usr/bin/systemctl", "stop", *units])
    still_active: list[str] = []
    for unit in units:
        result = _run(
            ["/usr/bin/systemctl", "show", unit, "-p", "ActiveState", "--value"],
            check=False,
        )
        state = result.stdout.strip() if result.returncode == 0 else ""
        if state not in {"inactive", "failed"}:
            still_active.append(f"{unit}={state or 'unknown'}")
    if still_active:
        raise TransactionError(
            "ClientFlow runtime kunne ikke quiesces før release-swap: " + ", ".join(still_active)
        )


def _start_target(layout: Layout) -> None:
    if layout.root == Path("/"):
        # Activation health must run without making the target persistent across
        # reboot.  Boot enablement is a later lifecycle step after health has
        # been durably recorded in activation_intent/history.
        _run(["/usr/bin/systemctl", "start", "clientflow.target"])


def _enable_target(layout: Layout) -> None:
    if layout.root == Path("/"):
        _run(["/usr/bin/systemctl", "enable", "clientflow.target"])


def _disable_target(layout: Layout) -> None:
    if layout.root == Path("/"):
        _run(["/usr/bin/systemctl", "disable", "clientflow.target"])


def _enable_stable_updater_timer(layout: Layout) -> None:
    if layout.root == Path("/"):
        _run(["/usr/bin/systemctl", "enable", "--now", "clientflow-updater.timer"])


def _disable_stable_updater_timer(layout: Layout) -> None:
    if layout.root == Path("/"):
        _run(["/usr/bin/systemctl", "disable", "--now", "clientflow-updater.timer"])


_POWER_LIFECYCLE_REPORTER_UNITS = (
    "clientflow-local-reboot-reporter.service",
    "clientflow-local-shutdown-reporter.service",
)


def _disable_power_lifecycle_reporters(layout: Layout) -> None:
    if layout.root != Path("/"):
        return
    for unit in _POWER_LIFECYCLE_REPORTER_UNITS:
        _run(["/usr/bin/systemctl", "disable", unit], check=False)


def _enable_power_lifecycle_reporters(layout: Layout) -> None:
    if layout.root != Path("/"):
        return
    for unit in _POWER_LIFECYCLE_REPORTER_UNITS:
        path = layout.unit_root / unit
        if path.is_file() and not path.is_symlink():
            _run(["/usr/bin/systemctl", "enable", unit])
        else:
            _run(["/usr/bin/systemctl", "disable", unit], check=False)


def _first_activation_gui_handoff_path(layout: Layout) -> Path:
    return layout.path(FIRST_ACTIVATION_GUI_HANDOFF)


def _write_first_activation_gui_handoff(layout: Layout, release_id: str) -> None:
    """Publish a root-controlled same-window GUI handoff for first activation only."""
    _validate_release_id(release_id)
    path = _first_activation_gui_handoff_path(layout)
    ensure_real_directory(path.parent, mode=0o755)
    atomic_write_json(
        path,
        {
            "schema_version": 1,
            "state": "activating",
            "release_id": release_id,
            "authorized_at": _now(),
        },
        mode=0o644,
    )


def _commit_first_activation_gui_handoff(layout: Layout, release_id: str) -> None:
    """Mark the root-controlled GUI handoff healthy for the remainder of this boot."""
    _validate_release_id(release_id)
    path = _first_activation_gui_handoff_path(layout)
    ensure_real_directory(path.parent, mode=0o755)
    atomic_write_json(
        path,
        {
            "schema_version": 1,
            "state": "committed",
            "release_id": release_id,
            "committed_at": _now(),
        },
        mode=0o644,
    )


def _remove_first_activation_gui_handoff(layout: Layout) -> None:
    _first_activation_gui_handoff_path(layout).unlink(missing_ok=True)


def _retire_preserved_first_activation_gui_before_update(layout: Layout) -> None:
    """Do not carry the first-activation GUI process across later in-place updates."""
    path = _first_activation_gui_handoff_path(layout)
    if not path.exists():
        return
    if layout.root == Path("/"):
        _run(
            ["/usr/bin/systemctl", "stop", "clientflow-preactivation-gui.service"],
            check=False,
        )
    path.unlink(missing_ok=True)


def _restore_pending_first_activation(layout: Layout, release_root: Path) -> None:
    """Restore the exact pre-activation fresh-install operating state.

    Failed first activation must return to staged/pending with no active release,
    runtime target disabled, complete managed definitions present, and the stable
    updater plane disabled and inactive until a later backend-approved activation.
    """
    layout.active.unlink(missing_ok=True)
    _disable_power_lifecycle_reporters(layout)
    _apply_definitions(layout, release_root)
    _systemd_prepare(layout)
    _disable_target(layout)
    _disable_stable_updater_timer(layout)


_ACTIVATION_HEALTH_OPTIONAL_MARKER = "# ClientFlow-Activation-Health: optional"


def _expected_active_units(release_root: Path) -> tuple[list[str], list[str]]:
    """Return units that must be active for activation health.

    Only units carrying the explicit ClientFlow activation-health optional
    marker are excluded.  A generic systemd Condition*= directive is *not*
    sufficient: credential-gated and other required units must still fail
    activation when their prerequisites are absent.
    """
    services: list[str] = []
    sockets: list[str] = []
    for path in (release_root / "client-runtime/systemd").iterdir():
        text = path.read_text(encoding="utf-8")
        if path.suffix == ".socket":
            sockets.append(path.name)
        elif path.suffix == ".service" and "WantedBy=clientflow.target" in text:
            if _ACTIVATION_HEALTH_OPTIONAL_MARKER in text:
                continue
            services.append(path.name)
    return sorted(services), sorted(sockets)


def _verify_live_runtime_seal(layout: Layout, release_id: str, manifest: dict) -> None:
    """Verify the original preparation receipt, never generate a replacement seal."""
    record = load_state(layout)["installed"].get(release_id)
    if (not isinstance(record, dict) or manifest.get("release_id") != release_id
            or record.get("manifest_sha256") != _manifest_digest(manifest)):
        raise RuntimeIntegrityError("manifest_mismatch", "Live runtime manifest differs from installation receipt")
    # Older retained releases may predate preparation seals. New releases
    # must have one; existing seals are always checked, including on rollback.
    _verify_prepared_runtime_seal(layout.releases / release_id, record,
                                  required=manifest["release_sequence"] >= 1258)


def _health_check(layout: Layout, release_id: str, *, timeout: int) -> None:
    active = _read_active_release_id(layout)
    if active != release_id:
        raise TransactionError("Active-symlink matcher ikke den forventede release")
    release_root = layout.releases / release_id
    manifest = load_secure_json(
        release_root / "release-manifest.json",
        max_bytes=8 * 1024 * 1024,
        forbidden_mode_bits=0o022,
    )
    _validate_prepared_release_tree(release_root, manifest)
    if layout.root != Path("/"):
        return
    services, sockets = _expected_active_units(release_root)
    deadline = time.monotonic() + timeout
    pending = services + sockets
    failed = list(pending)
    while time.monotonic() < deadline:
        failed = []
        for unit in pending:
            result = _run(["/usr/bin/systemctl", "is-active", "--quiet", unit], check=False)
            if result.returncode != 0:
                failed.append(unit)
        if not failed:
            _verify_live_runtime_seal(layout, release_id, manifest)
            return
        time.sleep(2)
    raise HealthCheckError(failed)


def _switch_active(layout: Layout, release_id: str) -> None:
    _validate_release_id(release_id)
    release_root = layout.releases / release_id
    try:
        metadata = release_root.lstat()
    except FileNotFoundError as exc:
        raise TransactionError("Målreleasen er ikke installeret") from exc
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
        raise TransactionError("Målreleasen er ikke et reelt katalog")
    atomic_symlink(f"releases/{release_id}", layout.active)


def _activation_intent(
    layout: Layout,
    state: dict[str, Any],
    *,
    release_id: str,
    release_approval_reference: str,
    current_release_id: str | None,
    manual_rollback_permit_id: str | None = None,
) -> tuple[dict[str, Any], bool]:
    existing = state.get("activation_intent")
    if existing is not None:
        if not isinstance(existing, dict):
            raise TransactionError("Release state har ugyldig activation_intent")
        if (
            existing.get("release_id") != release_id
            or existing.get("release_approval_reference") != release_approval_reference
            or existing.get("manual_rollback_permit_id") != manual_rollback_permit_id
        ):
            raise TransactionError("En anden activation er allerede committed lokalt")
        previous = existing.get("previous_release_id")
        if previous is not None:
            previous = _validate_release_id(str(previous))
        expected_previous = state.get("active_release_id")
        if expected_previous != previous:
            raise TransactionError("Activation-intent matcher ikke den durable pre-activation state")
        if current_release_id not in {previous, release_id}:
            raise TransactionError("Active-symlink matcher hverken activation target eller oprindelig release")
        return existing, False

    if current_release_id == release_id:
        if state.get("active_release_id") == release_id:
            return {
                "release_id": release_id,
                "previous_release_id": state.get("previous_release_id"),
                "release_approval_reference": release_approval_reference,
                "started_at": None,
            }, False
        raise TransactionError("Target er aktivt uden durable activation-intent")

    if state.get("active_release_id") != current_release_id:
        raise TransactionError("Durable active release-state matcher ikke active-symlink før activation")
    intent = {
        "release_id": release_id,
        "previous_release_id": current_release_id,
        "release_approval_reference": release_approval_reference,
        "started_at": _now(),
    }
    if manual_rollback_permit_id is not None:
        intent["manual_rollback_permit_id"] = manual_rollback_permit_id
    state["activation_intent"] = intent
    _append_history(
        state,
        "activation_intent_committed",
        release_id=release_id,
        previous_release_id=current_release_id,
        release_approval_reference=release_approval_reference,
    )
    save_state(layout, state)
    return intent, True


_STABLE_ROLLBACK_UNITS = (
    "planiq-rollback-outbox-export.service", "planiq-rollback-outbox-export.timer",
)


_STABLE_SYSTEM_RUNTIME_LIMIT = 2
_STABLE_SYSTEM_RUNTIME_RESERVE = 64 * 1024 * 1024
_STABLE_SYSTEM_RUNTIME_AUTO_PREPARE = "CLIENTFLOW_STABLE_SYSTEM_RUNTIME_AUTO_PREPARE"
_STABLE_SYSTEM_RUNTIME_RETRY_SECONDS = 3600
_STABLE_SYSTEM_ENTRYPOINTS = {
    "clientflow-system-agent.service": "clientflow_runtime.system_agent",
    "clientflow-system-broker.service": "clientflow_runtime.system_broker",
}


def _trusted_system_runtime_directory(path: Path, *, sealed: bool = False) -> None:
    meta = path.lstat()
    if (not stat.S_ISDIR(meta.st_mode) or meta.st_uid != os.geteuid()
            or meta.st_mode & 0o022 or (sealed and stat.S_IMODE(meta.st_mode) != 0o555)):
        raise TransactionError("Stable System runtime directory is not trusted")


def _system_runtime_root(layout: Layout, *, create: bool) -> Path:
    path = layout.stable_support_root / "system-runtime"
    # Check every component rather than normalizing permissions of an
    # existing host path or following an unexpected symlink.
    parent = layout.root
    for component in path.relative_to(layout.root).parts:
        parent = parent / component
        if not parent.exists() and not parent.is_symlink() and create:
            parent.mkdir(mode=0o755)
            fsync_directory(parent.parent)
        _trusted_system_runtime_directory(parent)
    return path


def _stable_system_runtime_receipt(generation: Path) -> dict[str, Any]:
    _trusted_system_runtime_directory(generation, sealed=True)
    if {entry.name for entry in generation.iterdir()} != {"runtime", "generation.json"}:
        raise TransactionError("Stable System runtime generation inventory differs")
    path = generation / "generation.json"
    meta = path.lstat()
    if (not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.geteuid()
            or meta.st_nlink != 1 or stat.S_IMODE(meta.st_mode) != 0o444):
        raise TransactionError("Stable System runtime receipt is not trusted")
    value = load_secure_json(path, max_bytes=4096, forbidden_mode_bits=0o222)
    if (set(value) != {"schema_version", "release_id", "release_sequence", "manifest_sha256",
                       "bundle_sha256", "prepared_runtime_sha256"}
            or value["schema_version"] != 1
            or not isinstance(value["release_id"], str)
            or _validate_release_id(value["release_id"]) != value["release_id"]
            or generation.name not in {value["release_id"], ".pending-" + value["release_id"]}
            or type(value["release_sequence"]) is not int
            or value["release_sequence"] != int(value["release_id"].rsplit("-seq-", 1)[1])
            or any(not isinstance(value[k], str) or not _SHA256_RE.fullmatch(value[k])
                   for k in ("manifest_sha256", "bundle_sha256", "prepared_runtime_sha256"))):
        raise TransactionError("Stable System runtime receipt differs")
    _verify_prepared_runtime_seal(generation, value)
    executable = generation / "runtime/bin/python"
    metadata = executable.lstat()
    if not stat.S_ISREG(metadata.st_mode) or stat.S_IMODE(metadata.st_mode) != 0o555:
        raise TransactionError("Stable System Python executable differs")
    return value


def _assert_stable_system_maintenance_idle(layout, state):
    # A controller journal may be durable before its coordinator claim.
    # Do not infer quiescence from an empty coordinator alone.
    from . import managed_rollback_preparation, retention_controller
    if (managed_rollback_preparation.has_pending(layout)
            or retention_controller.has_pending(layout)
            or state.get("rollback_reports", {}) != {}):
        raise TransactionError("Pending release operation blocks stable System maintenance")


def maybe_prepare_stable_system_runtime(*, layout: Layout = Layout()):
    """Optional bounded preparation in the existing idle update controller.

    No service changes, central calls or deletion. The default is off until
    the independent runtime has passed physical acceptance. Avoid rehashing
    a published copy or retrying failed staging on each updater tick.
    """
    if os.environ.get(_STABLE_SYSTEM_RUNTIME_AUTO_PREPARE, "false").strip().lower() != "true":
        return None
    state = load_state(layout)
    rid = state.get("active_release_id")
    if (not isinstance(rid, str) or state.get("staged_release_id") is not None
            or state.get("activation_intent") is not None
            or state.get("retention_intent") is not None
            or state.get("rollback_reports", {}) != {}):
        return None
    _validate_release_id(rid)
    record = state["installed"].get(rid)
    if (not isinstance(record, dict)
            or not isinstance(record.get("prepared_runtime_sha256"), str)
            or not _SHA256_RE.fullmatch(record["prepared_runtime_sha256"])):
        return None  # never manufacture a historical preparation seal
    destination = layout.stable_support_root / "system-runtime" / rid
    if destination.exists() or destination.is_symlink():
        return None  # explicit review verifies existing bytes, not each tick
    return prepare_stable_system_runtime(layout=layout, expected_active_release_id=rid,
                                         automatic=True)


def prepare_stable_system_runtime(*, layout: Layout = Layout(),
                                  expected_active_release_id=None, automatic=False):
    """Stage an independent, byte-verified generation, never switch services.

    The root-owned prepared-runtime seal is established during verified bundle
    preparation. Copying an old unsealed runtime or inferring the seal from
    its current bytes is forbidden. TransactionLock excludes release mutation.
    An incomplete private copy is a hard stop, not an instruction to remove
    a directory. Retiring generations and changing systemd are separate gates.
    """
    if layout.root == Path("/") and os.geteuid() != 0:
        raise TransactionError("Stable System runtime preparation requires root")
    coordinator = layout.path("/var/lib/clientflow/install-coordinator")
    with TransactionLock(layout), install_coordinator._locked(coordinator):
        if install_coordinator._load(coordinator) is not None:
            raise TransactionError("Another installation is active or in doubt")
        state = load_state(layout)
        _assert_stable_system_maintenance_idle(layout, state)
        release_id = _read_active_release_id(layout)
        if (release_id is None or state.get("active_release_id") != release_id
                or (expected_active_release_id is not None and release_id != expected_active_release_id)
                or state.get("activation_intent") is not None
                or state.get("retention_intent") is not None
                or state.get("staged_release_id") is not None):
            raise TransactionError("A committed quiescent source release is required")
        seq = int(release_id.rsplit("-seq-", 1)[1])
        record = state["installed"].get(release_id)
        if (not isinstance(record, dict) or type(record.get("release_sequence")) is not int
                or record["release_sequence"] != seq or state.get("highest_release_sequence") != seq
                or not record.get("activated_at")
                or any(not isinstance(record.get(k), str) or not _SHA256_RE.fullmatch(record[k])
                       for k in ("manifest_sha256", "bundle_sha256", "prepared_runtime_sha256"))):
            raise TransactionError("Committed source identity or preparation seal differs")
        # Keep failed automatic attempts bounded even before expensive source
        # verification. Explicit root review/repair is not rate-limited.
        if automatic:
            if expected_active_release_id != release_id:
                raise TransactionError("Automatic stable System source not bound")
            destination = layout.stable_support_root / "system-runtime" / release_id
            if destination.exists() or destination.is_symlink():
                return None
            stamp = layout.state_root / "system-runtime-prepare-attempt.json"
            now = int(time.time())
            if stamp.exists() or stamp.is_symlink():
                meta = stamp.lstat()
                if (not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.geteuid()
                        or meta.st_nlink != 1 or stat.S_IMODE(meta.st_mode) != 0o600):
                    raise TransactionError("Untrusted stable System retry marker")
                previous = load_secure_json(stamp, max_bytes=4096)
                if (set(previous) != {"release_id", "attempted_at"}
                        or not isinstance(previous["release_id"], str)
                        or type(previous["attempted_at"]) is not int
                        or not 0 < previous["attempted_at"] <= now):
                    raise TransactionError("Invalid stable System retry marker")
                _validate_release_id(previous["release_id"])
                if (previous["release_id"] == release_id
                        and now - previous["attempted_at"] < _STABLE_SYSTEM_RUNTIME_RETRY_SECONDS):
                    return None
            atomic_write_json(stamp, {"release_id": release_id, "attempted_at": now}, mode=0o600)
        source = layout.releases / release_id
        for parent in (layout.install_root, layout.releases, source):
            _trusted_system_runtime_directory(parent, sealed=parent == source)
        manifest = load_secure_json(source / "release-manifest.json", forbidden_mode_bits=0o022)
        if (_manifest_digest(manifest) != record["manifest_sha256"]
                or manifest.get("release_id") != release_id or manifest.get("release_sequence") != seq
                or manifest.get("version") != record.get("version")):
            raise TransactionError("Committed source manifest differs")
        _validate_prepared_release_tree(source, manifest)
        _verify_prepared_runtime_seal(source, record)
        expected = {"schema_version": 1, "release_id": release_id, "release_sequence": seq,
                    **{k: record[k] for k in ("manifest_sha256", "bundle_sha256", "prepared_runtime_sha256")}}
        root = _system_runtime_root(layout, create=True)
        destination = root / release_id
        pending = root / (".pending-" + release_id)
        existing = []
        for item in root.iterdir():
            if item == pending:
                continue
            receipt = _stable_system_runtime_receipt(item)
            if item.name != receipt["release_id"]:
                raise TransactionError("Unrelated pending stable System generation")
            existing.append(receipt)
        if any(value["release_sequence"] > seq for value in existing):
            raise TransactionError("Stable System runtime downgrade refused")
        if len(existing) > _STABLE_SYSTEM_RUNTIME_LIMIT:
            raise TransactionError("Stable System runtime generation limit exceeded")
        if destination.exists() or destination.is_symlink():
            if pending.exists() or pending.is_symlink() or _stable_system_runtime_receipt(destination) != expected:
                raise TransactionError("Stable System runtime generation differs")
        else:
            if len(existing) >= _STABLE_SYSTEM_RUNTIME_LIMIT:
                raise TransactionError("Stable System runtime retirement review required")
            if pending.exists() or pending.is_symlink():
                # A crash after sealing but before rename is resumable. A
                # partial or foreign copy is not silently discarded.
                if _stable_system_runtime_receipt(pending) != expected:
                    raise TransactionError("Pending stable System runtime differs")
            else:
                required = sum(path.lstat().st_size for path in (source / "runtime").rglob("*")
                               if path.is_file())
                if shutil.disk_usage(root).free < required + _STABLE_SYSTEM_RUNTIME_RESERVE:
                    raise TransactionError("Insufficient independent stable System runtime storage")
                pending.mkdir(mode=0o700)
                fsync_directory(root)
                shutil.copytree(source / "runtime", pending / "runtime", symlinks=True)
                _verify_prepared_runtime_seal(pending, expected)
                atomic_write_json(pending / "generation.json", expected, mode=0o444)
                _make_immutable(pending)
                if _stable_system_runtime_receipt(pending) != expected:
                    raise TransactionError("Stable System runtime copy differs")
            os.replace(pending, destination)
            fsync_directory(root)
            if _stable_system_runtime_receipt(destination) != expected:
                raise TransactionError("Published stable System runtime differs")
        # Explicit interpreter path bypasses rewritten active-release shebangs.
        # Return review-only commands; no drop-in, restart or capability change.
        python = "/usr/lib/clientflow/system-runtime/" + release_id + "/runtime/bin/python"
        commands = {unit: [python, "-I", "-B", "-c",
                           "from " + module + " import main; raise SystemExit(main())"]
                    for unit, module in _STABLE_SYSTEM_ENTRYPOINTS.items()}
        return {"status": "stable_system_runtime_prepared", "generation": expected,
                "review_only_exec_start": commands, "service_switch_authorized": False,
                "recovery_channel_authorized": False, "deletion_authorized": False}


_STABLE_SYSTEM_DROPIN = "70-planiq-stable-system-runtime.conf"
_STABLE_SYSTEM_SOCKET = "clientflow-system-broker.socket"
_STABLE_SYSTEM_DISPATCH = (
    "import importlib,sys; raise SystemExit(importlib.import_module("
    "{'clientflow-system-agent.service':'clientflow_runtime.system_agent',"
    "'clientflow-system-broker.service':'clientflow_runtime.system_broker'}[sys.argv[1]]).main())"
)


def _stable_system_dropin_path(layout):
    return layout.unit_root / "clientflow-system-.service.d" / _STABLE_SYSTEM_DROPIN


def _stable_system_dropin_bytes(release_id):
    _validate_release_id(release_id)
    python = "/usr/lib/clientflow/system-runtime/" + release_id + "/runtime/bin/python"
    return ('[Service]\nExecStart=\nExecStart=' + python + ' -I -B -c "'
            + _STABLE_SYSTEM_DISPATCH + '" %n\n').encode("ascii")


def _read_stable_system_dropin(layout):
    path = _stable_system_dropin_path(layout)
    for folder in (layout.unit_root, path.parent):
        if folder.exists() or folder.is_symlink():
            _trusted_system_runtime_directory(folder)
    if not path.exists() and not path.is_symlink():
        return None, None
    meta = path.lstat()
    if (not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.geteuid()
            or meta.st_nlink != 1 or stat.S_IMODE(meta.st_mode) != 0o644 or meta.st_size > 4096):
        raise TransactionError("Stable System drop-in is not trusted")
    raw = path.read_bytes()
    match = re.search(rb"/usr/lib/clientflow/system-runtime/(clientflow-\d+\.\d+\.\d+-seq-[1-9]\d*)/runtime/bin/python ", raw)
    if match is None or raw != _stable_system_dropin_bytes(match.group(1).decode("ascii")):
        raise TransactionError("Unknown stable System drop-in; preserve it")
    return match.group(1).decode("ascii"), raw


def _assert_system_services_stopped(layout):
    if layout.root != Path("/"):
        return
    names = _run(["/usr/bin/systemctl", "list-unit-files", "clientflow-system-*.service",
                  "--no-legend", "--no-pager"], timeout=15).stdout.splitlines()
    if {line.split()[0] for line in names if line.strip()} != set(_STABLE_SYSTEM_ENTRYPOINTS):
        raise TransactionError("Stable System service prefix inventory differs")
    for unit in (*_STABLE_SYSTEM_ENTRYPOINTS, _STABLE_SYSTEM_SOCKET):
        result = _run(["/usr/bin/systemctl", "show", unit, "-p", "ActiveState", "--value"], timeout=10)
        if result.stdout.strip() != "inactive":
            raise TransactionError("Stable System services and socket must be inactive")


def _assert_system_journal_terminal(layout):
    path = layout.path("/var/lib/clientflow/system-broker/command-journal.json")
    if not path.exists() and not path.is_symlink():
        return
    meta = path.lstat()
    if (not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.geteuid()
            or meta.st_nlink != 1 or meta.st_mode & 0o077):
        raise TransactionError("System command journal is not trusted")
    journal = load_secure_json(path)
    if any(not isinstance(item, dict) or item.get("state") != "completed"
           for item in journal.values()):
        raise TransactionError("Unresolved System command blocks runtime switch")


def _reload_stable_system_dropin(layout, release_id):
    if layout.root != Path("/"):
        return
    _run(["/usr/bin/systemctl", "daemon-reload"], timeout=30)
    for unit in _STABLE_SYSTEM_ENTRYPOINTS:
        paths = _run(["/usr/bin/systemctl", "show", unit, "-p", "DropInPaths", "--value"],
                     timeout=10).stdout.split()
        command = _run(["/usr/bin/systemctl", "show", unit, "-p", "ExecStart", "--value"],
                       timeout=10).stdout
        expected = ("/usr/lib/clientflow/system-runtime/" + release_id + "/runtime/bin/python"
                    if release_id is not None else "/opt/clientflow/active/runtime/bin/" + unit.removesuffix(".service"))
        if ((str(_stable_system_dropin_path(layout)) in paths) != (release_id is not None)
                or ("path=" + expected + " ;") not in command):
            raise TransactionError("Effective System service configuration differs")
        if release_id is not None and ("argv[]=" + expected + " -I -B -c ") not in command:
            raise TransactionError("Effective System service arguments differ")


def configure_stable_system_runtime(*, release_id, expected_bundle_sha256, expected_previous,
                                    restore_legacy=False, layout: Layout = Layout()):
    """Atomic paired service wiring on an externally quiesced host.

    No service stop/start, release activation, or new recovery authority.
    Restore the exact previous file on reload failure. A crash leaves a
    single old or new selection, not two independently committed files.
    """
    if layout.root == Path("/") and os.geteuid() != 0:
        raise TransactionError("Stable System wiring requires root")
    _validate_release_id(release_id)
    if not isinstance(expected_bundle_sha256, str) or not _SHA256_RE.fullmatch(expected_bundle_sha256):
        raise TransactionError("Expected stable runtime bundle SHA-256 required")
    if expected_previous != "none":
        _validate_release_id(expected_previous)
    coordinator = layout.path("/var/lib/clientflow/install-coordinator")
    with TransactionLock(layout), install_coordinator._locked(coordinator):
        if install_coordinator._load(coordinator) is not None:
            raise TransactionError("Another installation is active or in doubt")
        state = load_state(layout)
        active = _read_active_release_id(layout)
        if (active != state.get("active_release_id") or active is None
                or state.get("activation_intent") is not None
                or state.get("retention_intent") is not None
                or state.get("staged_release_id") is not None):
            raise TransactionError("A committed quiescent release is required")
        _assert_stable_system_maintenance_idle(layout, state)
        _assert_system_services_stopped(layout)
        _assert_system_journal_terminal(layout)
        root = _system_runtime_root(layout, create=False)
        generation = _stable_system_runtime_receipt(root / release_id)
        if generation["bundle_sha256"] != expected_bundle_sha256:
            raise TransactionError("Stable System runtime bundle differs")
        old_id, old_raw = _read_stable_system_dropin(layout)
        if old_id is not None:
            _stable_system_runtime_receipt(root / old_id)
        desired_id = None if restore_legacy else release_id
        if restore_legacy:
            if active != release_id or expected_previous != release_id or old_id not in (release_id, None):
                raise TransactionError("Legacy restore does not match the committed source")
        else:
            record = state["installed"].get(release_id)
            if (active != release_id or not isinstance(record, dict)
                    or state.get("highest_release_sequence") != generation["release_sequence"]
                    or not record.get("activated_at")
                    or any(record.get(k) != generation[k] for k in
                           ("bundle_sha256", "manifest_sha256", "prepared_runtime_sha256", "release_sequence"))):
                raise TransactionError("Stable System selection source differs")
            if old_id is not None and old_id != release_id:
                if int(old_id.rsplit("-seq-", 1)[1]) >= generation["release_sequence"]:
                    raise TransactionError("Stable System downgrade refused")
        previous_id = None if expected_previous == "none" else expected_previous
        if old_id not in (previous_id, desired_id):
            raise TransactionError("Stable System selection compare-and-swap failed")
        path = _stable_system_dropin_path(layout)
        desired = None if restore_legacy else _stable_system_dropin_bytes(release_id)
        _assert_system_services_stopped(layout)
        try:
            if old_raw != desired:
                if desired is None:
                    path.unlink()
                    fsync_directory(path.parent)
                else:
                    atomic_write_bytes(path, desired, mode=0o644)
            _reload_stable_system_dropin(layout, desired_id)
        except Exception:
            _, observed_raw = _read_stable_system_dropin(layout)
            if observed_raw != old_raw:
                if observed_raw != desired:
                    raise TransactionError("Stable System configuration changed during switch")
                if old_raw is None:
                    path.unlink()
                    fsync_directory(path.parent)
                else:
                    atomic_write_bytes(path, old_raw, mode=0o644)
            _reload_stable_system_dropin(layout, old_id)
            raise
        return {"status": "stable_system_runtime_configured" if desired_id else "legacy_system_runtime_restored",
                "release_id": desired_id, "services_started": False,
                "physical_acceptance_required": True, "recovery_channel_authorized": False,
                "deletion_authorized": False}


def retire_redundant_stable_system_runtime(*, release_id, selected_release_id,
        expected_bundle_sha256, selected_bundle_sha256, acceptance_reference,
        layout: Layout = Layout(), checkpoint=lambda _: None):
    """Retire only a redundant copy; preserve its original sealed release.

    Explicit root maintenance operation, not a remote deletion endpoint.
    The acceptance reference is an operator attestation, NOT independently
    verified physical acceptance. Never switch services or delete releases.
    A detached quarantine is resumable using its exact inode and receipt.
    """
    from .local_retention import _identity, _tree, _no_mounts_below
    if layout.root == Path("/") and os.geteuid() != 0:
        raise TransactionError("Stable System retirement requires root")
    for rid in (release_id, selected_release_id):
        _validate_release_id(rid)
    if (int(release_id.rsplit("-seq-", 1)[1]) >= int(selected_release_id.rsplit("-seq-", 1)[1])
            or any(not isinstance(value, str) or not _SHA256_RE.fullmatch(value)
                   for value in (expected_bundle_sha256, selected_bundle_sha256))
            or not isinstance(acceptance_reference, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{2,127}", acceptance_reference)
            or not shutil.rmtree.avoids_symlink_attacks):
        raise TransactionError("Invalid reviewed stable System retirement")
    coordinator = layout.path("/var/lib/clientflow/install-coordinator")
    owner = os.geteuid()
    with TransactionLock(layout), install_coordinator._locked(coordinator):
        if install_coordinator._load(coordinator) is not None:
            raise TransactionError("Another installation is active or in doubt")
        state = load_state(layout)
        if (_read_active_release_id(layout) != selected_release_id
                or state.get("active_release_id") != selected_release_id
                or state.get("highest_release_sequence") != int(selected_release_id.rsplit("-seq-", 1)[1])
                or any(state.get(key) is not None for key in
                       ("activation_intent", "retention_intent", "staged_release_id"))
                or state.get("rollback_reports", {}) != {}):
            raise TransactionError("Current release not quiescent for runtime retirement")
        _assert_stable_system_maintenance_idle(layout, state)
        _assert_system_services_stopped(layout)
        _assert_system_journal_terminal(layout)
        root = _system_runtime_root(layout, create=False)
        if _read_stable_system_dropin(layout)[0] != selected_release_id:
            raise TransactionError("Selected System generation differs")
        selected = _stable_system_runtime_receipt(root / selected_release_id)
        if selected["bundle_sha256"] != selected_bundle_sha256:
            raise TransactionError("Selected System bundle differs")
        for key in ("manifest_sha256","bundle_sha256","prepared_runtime_sha256","release_sequence"):
            if state["installed"].get(selected_release_id, {}).get(key) != selected[key]:
                raise TransactionError("Selected System generation differs from committed release")
        _reload_stable_system_dropin(layout, selected_release_id)
        old = root / release_id
        quarantine = root / (".retire-" + release_id)
        journal = layout.state_root / ("system-runtime-retirement-" + release_id + ".json")
        binding = {"schema_version": 1, "retired_release_id": release_id,
                   "selected_release_id": selected_release_id,
                   "retired_bundle_sha256": expected_bundle_sha256,
                   "selected_bundle_sha256": selected_bundle_sha256,
                   "acceptance_reference": acceptance_reference}
        def present(path):
            return path.exists() or path.is_symlink()
        def verify_inventory(expected):
            if set(os.listdir(root)) != expected:
                raise TransactionError("Unexpected stable System generation inventory")
        def read_journal():
            if not present(journal):
                return None
            meta = journal.lstat()
            if (not stat.S_ISREG(meta.st_mode) or meta.st_uid != owner or meta.st_nlink != 1
                    or stat.S_IMODE(meta.st_mode) != 0o600):
                raise TransactionError("Stable System retirement journal is untrusted")
            value = load_secure_json(journal, max_bytes=4096)
            if (set(value) != {"binding", "phase", "inode"} or value["binding"] != binding
                    or value["phase"] not in {"prepared","detached","completed"}):
                raise TransactionError("Stable System retirement journal differs")
            return value
        def verify_original():
            record = state["installed"].get(release_id)
            source = layout.releases / release_id
            if (not isinstance(record,dict) or record.get("bundle_sha256") != expected_bundle_sha256
                    or not record.get("activated_at")):
                raise TransactionError("Independent original release missing")
            for folder in (layout.install_root,layout.releases,source):
                _trusted_system_runtime_directory(folder,sealed=folder==source)
            _no_mounts_below(source)
            manifest = load_secure_json(source/"release-manifest.json", forbidden_mode_bits=0o022)
            if (manifest.get("release_id") != release_id
                    or _manifest_digest(manifest) != record.get("manifest_sha256")):
                raise TransactionError("Original release manifest differs")
            _validate_prepared_release_tree(source,manifest)
            _verify_prepared_runtime_seal(source,record)
            return record
        def assert_still_safe():
            _assert_system_services_stopped(layout)
            if _read_stable_system_dropin(layout)[0] != selected_release_id:
                raise TransactionError("Selected System generation changed")
        intent = read_journal()
        result = {**binding, "status":"redundant_system_runtime_retired",
                  "original_release_preserved":True, "services_started":False,
                  "physical_acceptance_independently_verified":False,
                  "recovery_channel_authorized":False}
        if intent is not None and intent["phase"] == "completed":
            verify_inventory({selected_release_id})
            return result
        record = verify_original()
        if intent is None:
            verify_inventory({selected_release_id, release_id})
            receipt = _stable_system_runtime_receipt(old)
            if any(receipt[key] != record.get(key) for key in
                   ("manifest_sha256","bundle_sha256","prepared_runtime_sha256","release_sequence")):
                raise TransactionError("Retired copy differs from original release")
            meta = _tree(old, owner=owner, device=root.lstat().st_dev)
            intent = {"binding":binding, "phase":"prepared", "inode":_identity(meta)}
            atomic_write_json(journal,intent)
            checkpoint("runtime_retirement_intent_durable")
        if intent["phase"] == "prepared":
            if present(old) == present(quarantine):
                raise TransactionError("Ambiguous stable System quarantine")
            location = old if present(old) else quarantine
            verify_inventory({selected_release_id,location.name})
            # Verify the full seal again even if a crash happened after rename.
            # The receipt path accepts only the original name or .pending-name,
            # so use the existing sealed runtime verifier for the exact quarantine.
            if _identity(_tree(location,owner=owner,device=root.lstat().st_dev)) != intent["inode"]:
                raise TransactionError("Stable System retirement inode differs")
            _verify_prepared_runtime_seal(location,record)
            assert_still_safe()
            if location == old:
                os.rename(old,quarantine)
            fsync_directory(root)
            checkpoint("runtime_quarantine_durable")
            intent["phase"]="detached"
            atomic_write_json(journal,intent)
            checkpoint("runtime_retirement_detached")
        if present(old):
            raise TransactionError("Retired System generation reappeared")
        verify_inventory({selected_release_id} | ({quarantine.name} if present(quarantine) else set()))
        assert_still_safe()
        if present(quarantine):
            if _identity(_tree(quarantine,owner=owner,device=root.lstat().st_dev,allow_partial=True)) != intent["inode"]:
                raise TransactionError("Stable System quarantine replaced")
            # Only the detached private tree is writable during removal;
            # never chmod the selected generation or the original release.
            # This also permits the same descriptor-safe operation in tests.
            for parent, directories, _ in os.walk(quarantine,followlinks=False):
                os.chmod(parent,0o700)
            fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
            try:
                shutil.rmtree(quarantine.name,dir_fd=fd)
                os.fsync(fd)
            finally:
                os.close(fd)
        fsync_directory(root)
        checkpoint("runtime_quarantine_removed")
        verify_inventory({selected_release_id})
        verify_original()
        _stable_system_runtime_receipt(root/selected_release_id)
        intent["phase"]="completed"
        atomic_write_json(journal,intent)
        checkpoint("runtime_retirement_receipt_durable")
        return result


def promote_durable_rollback_host(*, layout: Layout = Layout()) -> dict[str, Any]:
    """Root-only, lock-free handoff invoked from the NEW active release unit.

    Older update controllers execute older transaction code: the staged 1242+
    release therefore owns this health-gated systemd activation step. It must
    NOT take TransactionLock (the old activation still holds that lock).
    """
    if layout.root == Path("/") and os.geteuid() != 0:
        raise TransactionError("Stable rollback reporter promotion kræver root")
    release_id = _read_active_release_id(layout)
    if release_id is None:
        raise TransactionError("Stable rollback handoff kræver aktivt release-symlink")
    seq = int(release_id.rsplit("-seq-", 1)[1])
    if seq < SIGNED_ROLLBACK_MIN_SOURCE_SEQUENCE:
        raise TransactionError("Stable rollback handoff kræver release 1242+")
    source_root = layout.releases / release_id
    manifest = load_secure_json(source_root / "release-manifest.json", forbidden_mode_bits=0o022)
    _validate_prepared_release_tree(source_root, manifest)
    # The target owns this step even when an older controller activates it.
    # Check before publishing any stable host binaries or promotion marker.
    if layout.root == Path("/"):
        _verify_live_runtime_seal(layout, release_id, manifest)
    source = source_root / "release/updater/clientflow-updater.pyz"
    metadata = source.lstat()
    if not stat.S_ISREG(metadata.st_mode) or not metadata.st_mode & stat.S_IXUSR:
        raise TransactionError("Stable updater i immutable release er ikke eksekverbar")
    unit_sources = [source_root / "release/stable-systemd" / name for name in _STABLE_ROLLBACK_UNITS]
    for unit in unit_sources:
        if not stat.S_ISREG(unit.lstat().st_mode):
            raise TransactionError("Immutable stable reporter unit mangler")
    ensure_real_directory(layout.stable_support_root, mode=0o755)
    ensure_real_directory(layout.stable_updater_root, mode=0o755)
    marker = layout.stable_updater_root / "rollback-promotion.json"
    if marker.exists() or marker.is_symlink():
        value = load_secure_json(marker, max_bytes=4096)
        if value.get("schema_version") != 1 or type(value.get("release_sequence")) is not int:
            raise TransactionError("Stable reporter promotion-journal er ugyldig")
        if value["release_sequence"] > seq:
            return {"status": "newer_stable_updater_preserved", "release_sequence": value["release_sequence"]}
    source_size, source_sha = sha256_file(source)
    _atomic_copy(source, layout.stable_updater_pyz, mode=0o555)
    if sha256_file(layout.stable_updater_pyz) != (source_size, source_sha):
        raise TransactionError("Stable updater promotion matcher ikke verificeret release")
    outbox_root = layout.path("/var/lib/planiq-rollback-outbox")
    if layout.root == Path("/"):
        from .rollback_outbox import _root_outbox_directory
        _root_outbox_directory(outbox_root, gid=pwd.getpwnam("clientflow-updater").pw_gid)
    else:
        outbox_root.mkdir(parents=True, exist_ok=True)
    ensure_real_directory(layout.unit_root, mode=0o755)
    for name, unit in zip(_STABLE_ROLLBACK_UNITS, unit_sources):
        atomic_write_bytes(layout.unit_root / name, unit.read_bytes(), mode=0o644)
    if layout.root == Path("/"):
        _run(["/usr/bin/systemctl", "daemon-reload"])
        _run(["/usr/bin/systemctl", "enable", "--now", _STABLE_ROLLBACK_UNITS[1]])
    # 61B-2E: independent kiosk-user screen survives clientflow.target
    # quiesce and active symlink replacement. This is best-effort display ONLY;
    # it must not obstruct canonical signed rollback promotion or health gates.
    try:
        screen_source = source_root / "client-runtime/libexec/update-maintenance-screen"
        stable_screen_root = layout.path("/usr/lib/clientflow/maintenance")
        stable_screen = stable_screen_root / "host-screen"
        unit_source = source_root / "release/stable-systemd/planiq-display-maintenance.service"
        if screen_source.is_file() and unit_source.is_file():
            ensure_real_directory(stable_screen_root, mode=0o755)
            _atomic_copy(screen_source, stable_screen, mode=0o555)
            if sha256_file(stable_screen) != sha256_file(screen_source):
                raise TransactionError("Stable maintenance screen hash matcher ikke signeret payload")
            raw = unit_source.read_bytes()
            raw = raw.replace(b"@CLIENTFLOW_KIOSK_USER@", _definition_kiosk_user(layout, None).encode("ascii"))
            raw = raw.replace(b"@CLIENTFLOW_KIOSK_UID@", str(_definition_kiosk_uid(layout, None)).encode("ascii"))
            maintenance_unit = "planiq-display-maintenance.service"
            atomic_write_bytes(layout.unit_root / maintenance_unit, raw, mode=0o644)
            if layout.root == Path("/"):
                _run(["/usr/bin/systemctl", "daemon-reload"])
                _run(["/usr/bin/systemctl", "enable", "--now", maintenance_unit])
    except Exception as exc:
        import sys
        print(f"clientflow-maintenance-screen: independent host promotion unavailable ({type(exc).__name__})", file=sys.stderr)
    # A stable dispatcher preserves the original controller after a managed
    # rollback swaps active to an older release. It uses the SAME controller
    # service/timer and credentials, not an extra root daemon.
    dispatcher = source_root / "client-runtime/libexec/managed-rollback-controller.py"
    if dispatcher.exists() or dispatcher.is_symlink():
        meta = dispatcher.lstat()
        if not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.geteuid() or meta.st_mode & 0o022:
            raise TransactionError("Stable rollback dispatcher is not trusted")
        stable_dispatcher = layout.stable_updater_root / "managed-rollback-controller.py"
        _atomic_copy(dispatcher, stable_dispatcher, mode=0o555)
        if sha256_file(dispatcher) != sha256_file(stable_dispatcher):
            raise TransactionError("Stable rollback dispatcher copy differs")
        dropin = layout.unit_root / "clientflow-update-controller.service.d"
        ensure_real_directory(dropin, mode=0o755)
        atomic_write_bytes(dropin / "70-planiq-managed-rollback.conf",
            b"[Service]\nExecStart=\nExecStart=/usr/bin/python3 -I /usr/lib/clientflow/updater/managed-rollback-controller.py\n",
            mode=0o644)
        if layout.root == Path("/"):
            _run(["/usr/bin/systemctl", "daemon-reload"])
    # Marker only after the complete handoff; partial failures retry next boot
    # or during activation recovery. Never downgrade to a previous version.
    atomic_write_json(marker, {"schema_version": 1, "release_sequence": seq,
                               "release_id": release_id, "updater_sha256": source_sha}, mode=0o600)
    return {"status": "stable_rollback_reporter_ready", "release_sequence": seq,
            "updater_sha256": source_sha}



def _record_durable_rollback_outcome(
    state: dict[str, Any], *, permit_id: str | None, target: str, outcome: str,
) -> None:
    if permit_id is None:
        return
    if outcome not in {"succeeded", "failed"}:
        raise TransactionError("Rollback outcome har ugyldig terminal status")
    import uuid
    reports = state.setdefault("rollback_reports", {})
    if not isinstance(reports, dict):
        raise TransactionError("Rollback rapportjournal er ugyldig")
    receipt = {
        "permit_id": permit_id,
        "event_id": str(uuid.uuid5(
            uuid.NAMESPACE_URL, f"planiq-clientflow-rollback-{outcome}:" + permit_id,
        )),
        "outcome": outcome,
        "occurred_at": _now(),
        "to_release_id": target,
    }
    if permit_id in reports and reports[permit_id] != receipt:
        raise TransactionError("Rollback tilladelsen har flere modstridende resultater")
    reports[permit_id] = receipt


def _activate_release(
    layout: Layout,
    state: dict[str, Any],
    release_id: str,
    release_approval_reference: str,
    manual_rollback_permit_id: str | None = None,
) -> dict[str, Any]:
    installed = state.get("installed") or {}
    if release_id not in installed:
        raise TransactionError("Releasen er ikke staged")
    current = _read_active_release_id(layout)
    if current == release_id and state.get("active_release_id") == release_id and state.get("activation_intent") is None:
        return {"status": "already_active", "release_id": release_id}

    # Reject temporary test layers before a durable activation intent or any
    # target/service mutation. The updater never executes local pilot scripts.
    _assert_no_temporary_media_override(layout)
    intent, _created = _activation_intent(
        layout,
        state,
        release_id=release_id,
        release_approval_reference=release_approval_reference,
        current_release_id=current,
        manual_rollback_permit_id=manual_rollback_permit_id,
    )
    previous = intent.get("previous_release_id")
    release_root = layout.releases / release_id

    # Once activation intent is durable, runtime boot must remain fail-closed
    # until the exact target definitions + active symlink are ready.  Stopping
    # the currently running units is not sufficient: an enabled target could
    # otherwise auto-start after a crash/power-loss in the middle of the swap.
    # The initial boot-disable is an absolute prerequisite. If it fails,
    # preserve the committed intent but do not stop services or swap files.
    _disable_target(layout)
    activation_step = "quiesce_runtime"
    try:
        _quiesce_runtime(layout)
        activation_step = "disable_power_reporters"
        _disable_power_lifecycle_reporters(layout)
        if previous is not None:
            activation_step = "retire_first_activation_gui"
            _retire_preserved_first_activation_gui_before_update(layout)
        activation_step = "apply_definitions"
        if previous is None:
            # Backend approval has been re-proved before _activate_release is entered.
            # The root-owned marker lets the already visible preactivation GUI move
            # to canonical active paths without closing/restarting its GTK window.
            _write_first_activation_gui_handoff(layout, release_id)
        # Re-applying the exact target definitions is deliberate: after a crash we
        # cannot know whether the previous process died before or after the unit
        # swap. The immutable staged release makes this operation idempotent.
        _apply_definitions(layout, release_root)
        activation_step = "switch_active"
        _switch_active(layout, release_id)
        activation_step = "systemd_prepare"
        _systemd_prepare(layout)
        activation_step = "start_target"
        _start_target(layout)
        activation_step = "health_check"
        manifest = json.loads((release_root / "release-manifest.json").read_text())
        _health_check(layout, release_id, timeout=int(manifest["activation"]["health_timeout_seconds"]))

        # A power-loss after systemctl enable but before activation commit must
        # never make an unverified target boot automatically.  Persist the
        # successful health boundary first while activation_intent still binds
        # the exact release/approval/previous state.  Only then may boot wiring
        # become persistent.
        activation_step = "commit_health_boundary"
        intent["health_verified_at"] = _now()
        _append_history(
            state,
            "activation_health_verified",
            release_id=release_id,
            previous_release_id=previous,
            release_approval_reference=release_approval_reference,
        )
        save_state(layout, state)
        activation_step = "enable_power_reporters"
        _enable_power_lifecycle_reporters(layout)
        activation_step = "enable_target"
        _enable_target(layout)
        if previous is None:
            # First activation is the lifecycle boundary that opens update auth.
            # Keep the stable updater stopped through backend approval proof,
            # release swap and runtime health; only a healthy first activation
            # may begin polling the canonical update control plane.
            _enable_stable_updater_timer(layout)
            _commit_first_activation_gui_handoff(layout, release_id)

        # Do not mutate the only in-memory recovery journal before the final
        # atomic write succeeds. A write/fsync error must not erase the intent
        # or staged identity used by the failure path.
        activation_step = "commit_activation_outcome"
        committed = deepcopy(state)
        committed["previous_release_id"] = previous
        committed["active_release_id"] = release_id
        _record_durable_rollback_outcome(
            committed, permit_id=manual_rollback_permit_id,
            target=release_id, outcome="succeeded",
        )
        committed["staged_release_id"] = None
        committed["activation_intent"] = None
        committed["installed"][release_id]["activated_at"] = _now()
        _append_history(
            committed,
            "activated",
            release_id=release_id,
            previous_release_id=previous,
            release_approval_reference=release_approval_reference,
        )
        save_state(layout, committed)
        state.clear()
        state.update(committed)
    except Exception as activation_error:
        activation_failure = _safe_failure_details(activation_error, activation_step)
        rollback_step = "disable_target"
        try:
            _disable_target(layout)
            if previous is None:
                # A failed first activation must revoke its GUI and updater
                # handoff before attempting any pending-state restoration.
                _remove_first_activation_gui_handoff(layout)
                _disable_stable_updater_timer(layout)
            rollback_step = "quiesce_runtime"
            _quiesce_runtime(layout)
            rollback_step = "disable_power_reporters"
            _disable_power_lifecycle_reporters(layout)
            # atomic_write_json can fail after os.replace but before directory
            # fsync. Re-establish the original intent durably before any
            # predecessor definitions or symlink are changed.
            rollback_step = "reassert_recovery_journal"
            save_state(layout, state)
            rollback_step = "apply_definitions"
            if previous:
                previous_root = layout.releases / previous
                _apply_definitions(layout, previous_root)
                rollback_step = "switch_active"
                _switch_active(layout, previous)
                rollback_step = "systemd_prepare"
                _systemd_prepare(layout)
                rollback_step = "start_target"
                _start_target(layout)
                rollback_step = "health_check"
                _health_check(layout, previous, timeout=120)
                _append_history(
                    state,
                    "rollback_health_verified",
                    failed_release_id=release_id,
                    restored_release_id=previous,
                )
                rollback_step = "commit_rollback_health_boundary"
                save_state(layout, state)
                rollback_step = "enable_power_reporters"
                _enable_power_lifecycle_reporters(layout)
                rollback_step = "enable_target"
                _enable_target(layout)
            else:
                _restore_pending_first_activation(layout, release_root)
        except Exception as rollback_error:
            # A failed rollback is not a boot authorization. Attempt each
            # containment action independently; retain the original journal.
            for action in (_disable_target, _quiesce_runtime, _disable_power_lifecycle_reporters):
                try:
                    action(layout)
                except Exception:
                    pass
            if previous is None:
                for action in (_remove_first_activation_gui_handoff, _disable_stable_updater_timer):
                    try:
                        action(layout)
                    except Exception:
                        pass
            _append_history(
                state,
                "automatic_rollback_failed",
                release_id=release_id,
                previous_release_id=previous,
                error=type(rollback_error).__name__,
                activation_failure=activation_failure,
                rollback_failure=_safe_failure_details(rollback_error, rollback_step),
            )
            _record_durable_rollback_outcome(
                state, permit_id=manual_rollback_permit_id,
                target=release_id, outcome="failed",
            )
            save_state(layout, state)
            raise TransactionError("Aktivering og automatisk rollback fejlede") from rollback_error
        restored = deepcopy(state)
        restored["active_release_id"] = previous
        restored["previous_release_id"] = None
        restored["activation_intent"] = None
        _append_history(
            restored,
            "automatic_rollback_completed",
            failed_release_id=release_id,
            restored_release_id=previous,
            error=type(activation_error).__name__,
            activation_failure=activation_failure,
        )
        _record_durable_rollback_outcome(
            restored, permit_id=manual_rollback_permit_id,
            target=release_id, outcome="failed",
        )
        try:
            save_state(layout, restored)
        except Exception as commit_error:
            for action in (_disable_target, _quiesce_runtime, _disable_power_lifecycle_reporters):
                try:
                    action(layout)
                except Exception:
                    pass
            _append_history(state, "automatic_rollback_failed", release_id=release_id,
                            previous_release_id=previous,
                            rollback_failure=_safe_failure_details(commit_error, "commit_rollback_outcome"))
            save_state(layout, state)
            raise TransactionError("Rollback journal kunne ikke committed; recovery intent er bevaret") from commit_error
        # Publish the terminal state in memory only after the durable write.
        state.clear()
        state.update(restored)
        raise TransactionError("Aktivering fejlede; tidligere release blev automatisk gendannet") from activation_error
    return {"status": "active", "release_id": release_id, "previous_release_id": previous}


def activate_release(
    release_id: str,
    *,
    expected_release_approval_reference: str,
    layout: Layout = Layout(),
    first_activation_authorizer: Callable[[Layout], None] | None = None,
    expected_update_deployment_id: str | None = None,
    forward_reinstall_permit_file: Path | None = None,
) -> dict[str, Any]:
    release_id = _validate_release_id(release_id)
    with TransactionLock(layout):
        state = load_state(layout)
        _require_no_retention(state)
        # ``activate`` is a first-install or forward-update entry point, not a
        # way to silently bypass the explicitly reasoned ``rollback`` path.
        # An already-installed older release may be restored with
        # rollback_release(), which retains the high-water mark and records
        # the operator's reason.  This also covers an activation-intent resume:
        # an in-flight downgrade must be resumed through ``rollback``.
        current_id = state.get("active_release_id")
        if current_id is not None and current_id != release_id:
            current_id = _validate_release_id(str(current_id))
            current_sequence = int(current_id.rsplit("-seq-", 1)[1])
            target_sequence = int(release_id.rsplit("-seq-", 1)[1])
            if target_sequence <= current_sequence:
                raise TransactionError(
                    "Activation af ældre eller ikke-stigende release kræver eksplicit rollback med begrundelse"
                )
        canonical_reference = _canonical_activation_approval(
            layout,
            state,
            release_id,
            expected_approval_reference=expected_release_approval_reference,
        )
        # Fresh first-activation authorization is a durable lifecycle property,
        # not a filesystem-symlink property.  During crash recovery the target
        # symlink may already point at the staged release while active_release_id
        # is still uncommitted.  Re-prove backend approval on every such resume
        # before any further local activation mutation.  In-place updates retain
        # their separate update authorization plane because they start with a
        # durably active previous release.
        # A fresh installation owns the cross-plane lock from its first
        # consuming claim until its first health-verified, durable activation.
        # Existing legacy clients may have no fresh-install coordinator (the
        # previously published release predates this protocol); do not invent
        # authorization from an absent lock, but always reject a conflicting or
        # corrupt journal before any activation mutation.
        fresh_coordination_root = (install_coordinator.DEFAULT_ROOT if layout.root == Path('/')
                                   else layout.path('/var/lib/clientflow/install-coordinator'))
        coordinator_state = install_coordinator.snapshot(root=fresh_coordination_root)
        fresh_install_id = None
        # The privileged update controller has already obtained backend
        # activation-start and claimed this *exact* deployment's durable mutex.
        # The transaction must accept that owner, never a generic update lock.
        # The optional ID is supplied only by the backend-bound controller;
        # it cannot authorize a first install or a downgrade.
        if expected_update_deployment_id is not None:
            try:
                update_id = str(uuid.UUID(expected_update_deployment_id))
            except (ValueError, TypeError, AttributeError) as exc:
                raise TransactionError('Update deployment-ID er ugyldigt') from exc
            if (update_id != expected_update_deployment_id
                    or coordinator_state != {
                        'schema_version': 1,
                        'owner': 'update_clientflow',
                        'operation_id': update_id,
                    }
                    or state.get('active_release_id') is None
                    or state.get('staged_release_id') != release_id
                    or first_activation_authorizer is not None):
                raise TransactionError('Update activation matcher ikke den autoriserede installationslås')
            if current_id not in {state['active_release_id'], release_id}:
                raise TransactionError('Update activation matcher ikke aktiv release')
        elif coordinator_state is not None:
            if coordinator_state.get('owner') != 'fresh_install':
                raise TransactionError('Aktivering blokeret af en anden aktiv installation')
            install_path = layout.path('/var/lib/clientflow/release/install-state.json')
            if install_path.is_symlink() or not install_path.is_file():
                raise TransactionError('Fresh installationslås mangler original install-state')
            install_state = load_secure_json(install_path)
            fresh_install_id = str(install_state.get('install_id') or '')
            if coordinator_state.get('operation_id') != fresh_install_id:
                raise TransactionError('Fresh installationslås matcher ikke install-state')
            if state.get('active_release_id') not in (None, release_id):
                raise TransactionError('Fresh installationslås er uafsluttet for en anden release')
        if state.get("active_release_id") is None:
            if first_activation_authorizer is None:
                raise TransactionError(
                    "Fresh first activation kræver et backend-approved client proof før lokal mutation"
                )
            try:
                first_activation_authorizer(layout)
            except Exception as exc:
                raise TransactionError(
                    "Fresh first activation kræver et backend-approved client proof før lokal mutation"
                ) from exc
        from .forward_reinstall_transaction import authorize_or_deny
        authorize_or_deny(layout,state,deployment_id=expected_update_deployment_id,
            release_id=release_id,approval=canonical_reference,permit_file=forward_reinstall_permit_file,
            coordinator=coordinator_state)
        result = _activate_release(layout, state, release_id, canonical_reference)
        if fresh_install_id is not None and result.get('status') in {'active', 'already_active'}:
            # An activation result is never itself proof: re-read the durable
            # transaction state + active symlink before releasing ownership.
            committed = load_state(layout)
            if (committed.get('active_release_id') != release_id
                    or committed.get('activation_intent') is not None
                    or _read_active_release_id(layout) != release_id):
                raise TransactionError('Fresh installationslås afventer health-verificeret commit')
            install_coordinator.release(
                owner='fresh_install', operation_id=fresh_install_id,
                root=fresh_coordination_root,
            )
        return result



def prepare_post_boot_recovery(
    *, expected_failed_release_id: str, expected_previous_release_id: str,
    expected_release_approval_reference: str, expected_bundle_sha256: str,
    deployment_id: str, requested_boot_id: str, failed_boot_id: str,
    layout: Layout = Layout(),
) -> None:
    """Durably authorize only recovery of the original in-place deployment.

    The first legacy-to-baseline transition is deliberately excluded. No
    service mutation occurs here; recover_failed_update performs the same
    independently verified predecessor restoration as activation recovery.
    """
    if layout.root == Path("/") and os.geteuid() != 0:
        raise TransactionError("Post-boot recovery kræver root")
    failed = _validate_release_id(expected_failed_release_id)
    previous = _validate_release_id(expected_previous_release_id)
    approval = _validate_approval(expected_release_approval_reference)
    previous_seq = int(previous.rsplit("-seq-", 1)[1])
    if not 1250 <= previous_seq < int(failed.rsplit("-seq-", 1)[1]):
        raise TransactionError("Post-boot recovery kræver en kompatibel tidligere release")
    try:
        if any(str(uuid.UUID(value)) != value for value in (deployment_id, requested_boot_id, failed_boot_id)):
            raise ValueError("noncanonical UUID")
    except (ValueError, TypeError, AttributeError) as exc:
        raise TransactionError("Post-boot recovery har ugyldig deployment- eller bootidentitet") from exc
    if requested_boot_id == failed_boot_id or not _SHA256_RE.fullmatch(expected_bundle_sha256):
        raise TransactionError("Post-boot recovery mangler boot- eller bundlebevis")

    with TransactionLock(layout):
        root = (install_coordinator.DEFAULT_ROOT if layout.root == Path("/")
                else layout.path("/var/lib/clientflow/install-coordinator"))
        binding = {"schema_version": 1, "owner": "update_clientflow", "operation_id": deployment_id}
        if install_coordinator.snapshot(root=root) != binding:
            raise TransactionError("Post-boot recovery matcher ikke installationslåsen")
        state = load_state(layout)
        record = state["installed"].get(failed)
        prior = state["installed"].get(previous)
        if (state.get("active_release_id") != failed or state.get("previous_release_id") != previous
                or state.get("staged_release_id") is not None
                or not isinstance(record, dict) or not isinstance(prior, dict)
                or record.get("bundle_sha256") != expected_bundle_sha256
                or record.get("release_approval_reference") != approval):
            raise TransactionError("Post-boot recovery matcher ikke lokal releasejournal")
        intent = state.get("activation_intent")
        if intent is not None:
            if (not isinstance(intent, dict)
                    or intent.get("release_id") != failed or intent.get("previous_release_id") != previous
                    or intent.get("release_approval_reference") != approval
                    or intent.get("post_boot_deployment_id") != deployment_id
                    or intent.get("post_boot_failed_id") != failed_boot_id
                    or intent.get("post_boot_requested_id") != requested_boot_id
                    or _read_active_release_id(layout) not in {failed, previous}):
                raise TransactionError("Post-boot recovery har en anden aktiv journal")
            return
        if (_read_active_release_id(layout) != failed
                or layout.path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip() != failed_boot_id):
            raise TransactionError("Post-boot recovery matcher ikke det fejlede boot")
        activated = next((event for event in reversed(state["history"])
                          if isinstance(event, dict) and event.get("event") == "activated"), None)
        if (not activated or activated.get("release_id") != failed
                or activated.get("previous_release_id") != previous
                or activated.get("release_approval_reference") != approval):
            raise TransactionError("Post-boot recovery mangler dokumenteret activation")
        _canonical_activation_approval(layout, state, previous,
                                       expected_approval_reference=prior.get("release_approval_reference") or "")
        manifest = load_secure_json(layout.releases / previous / "release-manifest.json",
                                    max_bytes=8 * 1024 * 1024, forbidden_mode_bits=0o022)
        _validate_prepared_release_tree(layout.releases / previous, manifest)
        state["activation_intent"] = {
            "release_id": failed, "previous_release_id": previous,
            "release_approval_reference": approval, "started_at": _now(),
            "post_boot_deployment_id": deployment_id, "post_boot_failed_id": failed_boot_id,
            "post_boot_requested_id": requested_boot_id,
        }
        _append_history(state, "post_boot_rollback_requested", release_id=failed,
                        previous_release_id=previous, release_approval_reference=approval,
                        deployment_id=deployment_id, failed_boot_id=failed_boot_id)
        save_state(layout, state)


def recover_failed_update(
    *,
    expected_failed_release_id: str,
    expected_release_approval_reference: str,
    expected_previous_release_id: str,
    layout: Layout = Layout(),
    managed_operation_id: str | None = None,
) -> dict[str, Any]:
    """Resume only an audited, failed in-place automatic rollback.

    The backend must separately retain its original deployment history. This
    local operation never authorizes a new update and never activates the
    failed target. It also supports explicit root-only repair after the
    backend has already recorded a terminal recovery_failed outcome.
    """
    failed = _validate_release_id(expected_failed_release_id)
    previous = _validate_release_id(expected_previous_release_id)
    approval = _validate_approval(expected_release_approval_reference)
    if failed == previous:
        raise TransactionError("Recovery kræver to forskellige release-ID'er")
    if layout.root == Path("/") and os.geteuid() != 0:
        raise TransactionError("Lokal update-recovery kræver root")

    with TransactionLock(layout):
        state = load_state(layout)
        intent = state.get("activation_intent")
        if not isinstance(intent, dict) or any((
            intent.get("release_id") != failed,
            intent.get("previous_release_id") != previous,
            intent.get("release_approval_reference") != approval,
        )):
            raise TransactionError("Recovery afvist: durable activation-state matcher ikke forventet fejl")
        post_boot = intent.get("post_boot_deployment_id")
        manual = intent.get("manual_rollback_permit_id")
        if manual is not None or managed_operation_id is not None:
            if (managed_operation_id is None or manual != managed_operation_id
                    or post_boot is not None or state.get("active_release_id") != previous
                    or state.get("previous_release_id") != failed or state.get("staged_release_id") is not None
                    or state.get("used_rollback_permits",{}).get(manual) != failed):
                raise TransactionError("Managed recovery mangler eksakt oprindelig rollbackbinding")
            from .managed_rollback_execution import verify_recovery_source
            verify_recovery_source(layout,state,managed_operation_id,failed,previous,approval)
        elif post_boot is not None:
            root = (install_coordinator.DEFAULT_ROOT if layout.root == Path("/")
                    else layout.path("/var/lib/clientflow/install-coordinator"))
            if (state.get("active_release_id") != failed or state.get("previous_release_id") != previous
                    or state.get("staged_release_id") is not None
                    or install_coordinator.snapshot(root=root) != {
                        "schema_version": 1, "owner": "update_clientflow", "operation_id": post_boot,
                    }):
                raise TransactionError("Post-boot recovery har mistet sin autoriserede installationslås")
        else:
            if (state.get("active_release_id") != previous
                    or state.get("staged_release_id") != failed):
                raise TransactionError("Recovery afvist: durable activation-state matcher ikke forventet fejl")
            # A second forward update can legitimately retain the older
            # predecessor from the last successful activation. It is not the
            # recovery target: only the current durable intent chooses that.
            historical = state.get("previous_release_id")
            if historical is not None:
                historical = _validate_release_id(historical)
                if (historical not in state["installed"]
                        or int(historical.rsplit("-seq-", 1)[1]) >= int(previous.rsplit("-seq-", 1)[1])):
                    raise TransactionError("Recovery afvist: ugyldig historisk predecessor")
        if not isinstance(state.get("installed"), dict) or not {previous, failed}.issubset(state["installed"]):
            raise TransactionError("Recovery kræver begge installerede releases")
        if _read_active_release_id(layout) not in {previous, failed}:
            raise TransactionError("Recovery afvist: active symlink matcher ikke activation-intent")

        history = state.get("history") or []
        anchors = [index for index, event in enumerate(history)
                   if isinstance(event, dict)
                   and event.get("event") == "activation_intent_committed"
                   and event.get("release_id") == failed
                   and event.get("previous_release_id") == previous
                   and event.get("release_approval_reference") == approval]
        if post_boot is not None:
            if not any(isinstance(event, dict) and event.get("event") == "post_boot_rollback_requested"
                       and event.get("deployment_id") == post_boot
                       and event.get("failed_boot_id") == intent.get("post_boot_failed_id")
                       and event.get("release_id") == failed and event.get("previous_release_id") == previous
                       and event.get("release_approval_reference") == approval for event in history):
                raise TransactionError("Post-boot recovery mangler dokumenteret fejl")
        elif not anchors or not any(
            isinstance(event, dict)
            and event.get("event") == "automatic_rollback_failed"
            and event.get("release_id") == failed
            and event.get("previous_release_id") == previous
            for event in history[anchors[-1] + 1:]
        ):
            raise TransactionError("Recovery kræver dokumenteret fejl efter præcis activation-intent")

        previous_root = layout.releases / previous
        manifest = load_secure_json(
            previous_root / "release-manifest.json", max_bytes=8 * 1024 * 1024,
            forbidden_mode_bits=0o022,
        )
        record = state["installed"][previous]
        if (not isinstance(record, dict)
                or manifest.get("release_id") != previous
                or record.get("manifest_sha256") != _manifest_digest(manifest)):
            raise TransactionError("Recovery afvist: tidligere release provenance matcher ikke")
        _validate_prepared_release_tree(previous_root, manifest)

        recovery_step = "disable_target"
        try:
            # Keep reboot fail-closed until the previous release is verified.
            _disable_target(layout)
            recovery_step = "quiesce_runtime"
            _quiesce_runtime(layout)
            recovery_step = "disable_power_reporters"
            _disable_power_lifecycle_reporters(layout)
            recovery_step = "apply_definitions"
            _apply_definitions(layout, previous_root)
            recovery_step = "switch_active"
            _switch_active(layout, previous)
            recovery_step = "systemd_prepare"
            _systemd_prepare(layout)
            recovery_step = "start_target"
            _start_target(layout)
            recovery_step = "health_check"
            _health_check(layout, previous, timeout=120)
            _append_history(
                state, "rollback_health_verified", failed_release_id=failed,
                restored_release_id=previous, resumed_after_recovery_failure=True,
            )
            recovery_step = "commit_health_boundary"
            save_state(layout, state)
            recovery_step = "enable_power_reporters"
            _enable_power_lifecycle_reporters(layout)
            recovery_step = "enable_target"
            _enable_target(layout)
        except Exception as exc:
            cleanup_failure = None
            # Even a partial recovery must not leave an unverified target
            # enabled across the next boot.
            try:
                _disable_target(layout)
                _quiesce_runtime(layout)
                _disable_power_lifecycle_reporters(layout)
            except Exception as cleanup_exc:
                cleanup_failure = _safe_failure_details(cleanup_exc, "fail_closed_cleanup")
            _append_history(
                state, "automatic_rollback_failed", release_id=failed,
                previous_release_id=previous, resumed_recovery=True,
                rollback_failure=_safe_failure_details(exc, recovery_step),
                **({"cleanup_failure": cleanup_failure} if cleanup_failure else {}),
            )
            save_state(layout, state)
            raise TransactionError("Genoptaget lokal rollback fejlede; activation-intent er bevaret") from exc

        # Prepare the durable commit on a distinct copy. If the atomic save
        # fails, the in-memory state must not be mistaken for a committed
        # recovery, and the original activation intent remains on disk.
        committed = deepcopy(state)
        committed["active_release_id"] = previous
        committed["previous_release_id"] = None
        committed["activation_intent"] = None
        if managed_operation_id is not None:
            receipt=committed.get("rollback_reports",{}).get(managed_operation_id)
            if receipt is None:
                _record_durable_rollback_outcome(committed,permit_id=managed_operation_id,target=failed,outcome="failed")
            elif receipt.get("outcome")!="failed" or receipt.get("to_release_id")!=failed:
                raise TransactionError("Managed recovery har modstridende rollbackkvittering")
        _append_history(
            committed, "automatic_rollback_completed", failed_release_id=failed,
            restored_release_id=previous, resumed_after_recovery_failure=True,
        )
        try:
            save_state(layout, committed)
        except Exception as exc:
            if managed_operation_id is not None:
                # A failed final commit is not a verified healthy installation.
                for action in (_disable_target,_quiesce_runtime,_disable_power_lifecycle_reporters):
                    try:
                        action(layout)
                    except Exception:
                        pass
                _append_history(state,"automatic_rollback_failed",release_id=failed,
                    previous_release_id=previous,resumed_recovery=True,
                    rollback_failure=_safe_failure_details(exc,"commit_recovery_outcome"))
                save_state(layout,state)
            raise
        return {"status": "rolled_back", "release_id": failed, "restored_release_id": previous}


def _validate_manual_rollback_target(
    state: dict[str, Any],
    *,
    current: str | None,
    target: str | None,
    selected_managed_target: bool = False,
) -> str:
    """Allow legacy rollback only to the immediately previous release.

    The local operation is *not* central authorization or revocation proof.
    It merely constrains a root-initiated emergency rollback to the durable,
    already-installed predecessor, with a consistent anti-rollback high-water
    mark. Automatic health-failure recovery has its own separate transaction.
    """
    # The symlink may already point at the requested rollback target after a
    # power loss. The durably committed active_release_id still identifies the
    # source release until health verification and activation commit succeed.
    active = state.get("active_release_id")
    if not isinstance(active, str) or current is None:
        raise TransactionError("Manuel rollback kræver en konsistent aktiv release")
    active = _validate_release_id(active)
    if not target or target == active:
        raise TransactionError("Der findes ingen anden installeret release at rulle tilbage til")
    target = _validate_release_id(str(target))
    if target != state.get("previous_release_id") and not selected_managed_target:
        raise TransactionError("Manuel rollback kræver præcis den umiddelbart forrige release")
    if target not in (state.get("installed") or {}):
        raise TransactionError("Rollbackmålet er ikke installeret")

    installed = state.get("installed")
    if not isinstance(installed, dict):
        raise TransactionError("Release state mangler installerede releases")
    for release_id in (active, target):
        record = installed.get(release_id)
        if not isinstance(record, dict):
            raise TransactionError("Manuel rollback kræver to installerede releases")
        sequence = int(release_id.rsplit("-seq-", 1)[1])
        if type(record.get("release_sequence")) is not int or record["release_sequence"] != sequence:
            raise TransactionError("Installeret release-sekvens matcher ikke release-identiteten")

    current_sequence = int(active.rsplit("-seq-", 1)[1])
    target_sequence = int(target.rsplit("-seq-", 1)[1])
    if target_sequence >= current_sequence:
        raise TransactionError("Manuel rollback må kun gå til en lavere release-sekvens")
    highest = state.get("highest_release_sequence")
    if type(highest) is not int or highest < current_sequence:
        raise TransactionError("Anti-rollback high-water mark er inkonsistent")

    intent = state.get("activation_intent")
    if intent is None:
        if current != active:
            raise TransactionError("Active-symlink matcher ikke den durable aktive release")
    else:
        if (not isinstance(intent, dict)
                or intent.get("release_id") != target
                or intent.get("previous_release_id") != active
                or current not in {active, target}):
            raise TransactionError("En anden activation er allerede committed lokalt")
    return target


def _manual_rollback_coordination_id(*, permit_id: str | None, active: str,
                                     target: str, approval: str, reason: str) -> str:
    """Stable recovery key; never depend on a random process-local identifier.

    A signed permit ID is scoped to the exact audited request. For older
    releases with no permit trust, include the immutable before/after release,
    approved reference and reason, so retry after power loss is the same owner.
    """
    scope = (f"permit:{permit_id}" if permit_id is not None else
             f"legacy:{active}|{target}|{approval}|{hashlib.sha256(reason.encode()).hexdigest()}")
    return str(uuid.uuid5(uuid.NAMESPACE_URL, 'planiq-display:manual-rollback:v1:' + scope))


def _manual_rollback_coordination_root(layout: Layout) -> Path:
    # As for the privileged controller, isolated test roots NEVER reach the host.
    return (install_coordinator.DEFAULT_ROOT if layout.root == Path('/')
            else layout.path('/var/lib/clientflow/install-coordinator'))


def _selected_managed_rollback(layout, state, *, target, operation_id, permit_file):
    """Recognize only a versioned, exact local-selection claim.

    This is not authorization. The caller must still verify the signed
    permit against the immutable source trust, target bytes and credential,
    then match the durable coordinator before changing any host state.
    """
    if operation_id is None or permit_file is None:
        return False
    from .managed_rollback_preparation import journal_path, _binding
    from .local_retention import _digest, _trusted
    path = journal_path(layout)
    if not path.exists() and not path.is_symlink():
        return False
    _trusted(path, owner=os.geteuid(), private=True)
    data = load_secure_json(path, max_bytes=1024*1024)
    operation = data["operation"]
    doc = operation["request"]
    if doc.get("schema_version") != 2:
        return False
    if (doc.get("installation_source") not in {"local", "server"}
            or doc.get("operation_id") != operation_id
            or operation.get("request_sha256") != _digest(doc)
            or doc.get("rollback_authorized") is not False
            or doc["source"]["target_release_id"] != state.get("active_release_id")
            or doc["target"]["target_release_id"] != target
            or doc.get("highest_release_sequence") != state.get("highest_release_sequence")
            or data.get("cancellation") is not None
            or install_coordinator.snapshot(root=_manual_rollback_coordination_root(layout)) != _binding(operation)):
        raise TransactionError("Managed valgt rollbackmål matcher ikke installationsreservation")
    if doc["installation_source"] == "server":
        if not all(isinstance(doc.get(key), str) and _SHA256_RE.fullmatch(doc[key])
                   for key in ("inventory_sha256", "target_manifest_sha256", "target_source_tree_sha256")):
            raise TransactionError("Server rollback archive binding differs")
        from .server_rollback_publication import verify_published
        verify_published(state, operation)
    return True


def rollback_release(
    *,
    expected_release_approval_reference: str,
    reason: str,
    release_id: str | None = None,
    permit_file: Path | None = None,
    layout: Layout = Layout(),
    managed_operation_id: str | None = None,
) -> dict[str, Any]:
    reason = reason.strip()
    if not 3 <= len(reason) <= 500 or any(ord(char) < 32 and char not in "\t" for char in reason):
        raise TransactionError("Rollback-begrundelsen er ugyldig")
    with TransactionLock(layout):
        state = load_state(layout)
        _require_no_retention(state)
        current = _read_active_release_id(layout)
        requested_target = release_id if release_id is not None else state.get("previous_release_id")
        selected = _selected_managed_rollback(layout, state, target=requested_target,
            operation_id=managed_operation_id, permit_file=permit_file)
        target = _validate_manual_rollback_target(
            state, current=current, target=requested_target,
            selected_managed_target=selected,
        )
        approval = _canonical_activation_approval(
            layout,
            state,
            target,
            expected_approval_reference=expected_release_approval_reference,
        )
        active = state["active_release_id"]
        try:
            permit_id = verify_for_transaction(
                layout, state, active=active, target=target,
                approval=approval, reason=reason, permit_file=permit_file,
            )
        except (RollbackPermitError, OSError, ValueError) as exc:
            raise TransactionError("Manuel rollback har ikke en gyldig central tilladelse") from exc
        if selected and (permit_id is None or permit_id != managed_operation_id):
            raise TransactionError("Valgt rollbackmål kræver den signerede managed tilladelse")
        used = state.setdefault("used_rollback_permits", {})
        if not isinstance(used, dict):
            raise TransactionError("Rollback-forbrugsjournal er ugyldig")
        intent = state.get("activation_intent")
        resume_uncommitted_request = False
        if permit_id and permit_id in used and intent is None:
            # A crash immediately after persisting the request (before intent)
            # may resume that EXACT request; a fully finished permit never can.
            last = state.get("history", [])[-1] if state.get("history") else None
            if not (isinstance(last, dict) and last.get("event") == "manual_rollback_requested"
                    and last.get("permit_id") == permit_id and last.get("reason") == reason
                    and last.get("from_release_id") == active
                    and last.get("to_release_id") == target):
                raise TransactionError("Rollback-tilladelsen er allerede brugt")
            resume_uncommitted_request = True
        if permit_id and permit_id in used and used[permit_id] != target:
            raise TransactionError("Rollback-tilladelsens forbrugsbinding er ændret")
        if intent is not None:
            # Resume only the same audited manual request. An unrelated
            # in-flight activation must never be relabeled as an operator
            # rollback by supplying the same release ID.
            if intent.get("release_approval_reference") != approval:
                raise TransactionError("Rollback-intent matcher ikke release-godkendelsen")
            history = state["history"]
            anchors = [index for index, event in enumerate(history)
                       if isinstance(event, dict)
                       and event.get("event") == "activation_intent_committed"
                       and event.get("release_id") == target
                       and event.get("previous_release_id") == active
                       and event.get("release_approval_reference") == approval]
            anchor = anchors[-1] if anchors else 0
            request = history[anchor - 1] if anchor else None
            if (not isinstance(request, dict)
                    or request.get("event") != "manual_rollback_requested"
                    or request.get("from_release_id") != active
                    or request.get("to_release_id") != target
                    or request.get("release_approval_reference") != approval
                    or request.get("reason") != reason
                    or request.get("permit_id") != permit_id):
                raise TransactionError("Genoptagelse kræver den oprindelige rollback-begrundelse og tilladelse")
        # 61B-2F: A manually approved emergency rollback must never race apt,
        # fwupd or a controller-driven release. Claim BEFORE writing the
        # consumed-permit/audit record or stopping the running kiosk. This
        # root-owned durable claim survives process death and reboot; an
        # uncertain rollback is NOT automatically unlocked.
        coordination_id = _manual_rollback_coordination_id(
            permit_id=permit_id, active=active, target=target,
            approval=approval, reason=reason,
        )
        coordination_root = _manual_rollback_coordination_root(layout)
        managed_journal = layout.state_root / "managed-rollback-preparation.json"
        if managed_journal.exists() or managed_journal.is_symlink() or managed_operation_id is not None:
            if (managed_operation_id is None or permit_id != managed_operation_id
                    or not managed_journal.is_file() or managed_journal.is_symlink()):
                raise TransactionError("Managed rollback kræver oprindelig installationsreservation")
            from .managed_rollback_preparation import _binding
            journal = load_secure_json(managed_journal,max_bytes=1024*1024)
            expected = _binding(journal["operation"])
            if (journal["operation"]["request"]["operation_id"] != permit_id
                    or expected["operation_id"] != coordination_id
                    or install_coordinator.snapshot(root=coordination_root) != expected):
                raise TransactionError("Managed rollback installationsreservation matcher ikke")
        try:
            install_coordinator.claim(
                owner='update_clientflow', operation_id=coordination_id,
                root=coordination_root,
            )
        except install_coordinator.InstallCoordinationError as exc:
            raise TransactionError('Manuel rollback blokeret af eksisterende eller usikker installation') from exc
        if intent is None and not resume_uncommitted_request:
            # Audit and durable consumption BEFORE disabling the running system.
            if permit_id is not None:
                used[permit_id] = target  # Never prune: a permit is one-shot.
            _append_history(
                state,
                "manual_rollback_requested",
                permit_id=permit_id,
                from_release_id=active,
                to_release_id=target,
                reason=reason,
                release_approval_reference=approval,
            )
            if managed_operation_id is not None:
                # The consumed ID and activation intent are one durable commit.
                # A crash cannot strand an expired consumed-but-unstarted permit.
                _assert_no_temporary_media_override(layout)
                _activation_intent(layout,state,release_id=target,
                    release_approval_reference=approval,current_release_id=current,
                    manual_rollback_permit_id=permit_id)
            else:
                save_state(layout, state)
        result = _activate_release(
            layout, state, target, approval, manual_rollback_permit_id=permit_id,
        )
        state = load_state(layout)
        _append_history(
            state,
            "manual_rollback",
            permit_id=permit_id,
            from_release_id=active,
            to_release_id=target,
            reason=reason,
            release_approval_reference=approval,
        )
        save_state(layout, state)
        result["rollback_reason"] = reason
        if permit_id is not None:
            result["rollback_permit_id"] = permit_id
        # Only a saved, healthy target and a matching manual rollback history
        # justify releasing cross-plane ownership. A raised exception leaves
        # the journal held for audited recovery (never lease expiration).
        committed = load_state(layout)
        history = committed.get('history') or []
        if (committed.get('active_release_id') != target
                or committed.get('activation_intent') is not None
                or _read_active_release_id(layout) != target
                or not history or history[-1].get('event') != 'manual_rollback'
                or history[-1].get('to_release_id') != target
                or history[-1].get('from_release_id') != active):
            raise TransactionError('Manuel rollback kræver efterkontrol af holdbart lokalt resultat')
        if managed_operation_id is None:
            install_coordinator.release(
                owner='update_clientflow', operation_id=coordination_id,
                root=coordination_root,
            )
        # Managed operation retains ownership even after local health commit.
        return result


def status(layout: Layout = Layout()) -> dict[str, Any]:
    with TransactionLock(layout):
        state = load_state(layout)
        state = dict(state)
        state["active_symlink_release_id"] = _read_active_release_id(layout)
        return state



def baseline_boot_evidence(*, expected_release_id: str, expected_bundle_sha256: str, previous_boot_id: str | None = None,
                           layout: Layout = Layout()) -> dict[str, Any]:
    """Read the exact installed baseline before/after an operator-observed reboot.

    This is supporting local evidence only, not a physical acceptance, a
    reboot request, a backend success event, or permission to delete releases.
    """
    if layout.root == Path("/") and os.geteuid() != 0:
        raise TransactionError("Bootkontrol kræver root")
    if not isinstance(expected_bundle_sha256, str) or not _SHA256_RE.fullmatch(expected_bundle_sha256):
        raise TransactionError("Forventet bundle-SHA256 er ugyldig")
    release_id = _validate_release_id(expected_release_id)
    expected_version, sequence_text = release_id.removeprefix("clientflow-").split("-seq-")
    expected_sequence = int(sequence_text)
    owner = 0 if layout.root == Path("/") else os.geteuid()
    for path in (layout.install_root, layout.releases, layout.state_root):
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != owner or info.st_mode & 0o022:
            raise TransactionError("Ubetroet releasekatalog")
    def boot_id():
        value = layout.path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
        try:
            if str(uuid.UUID(value)) != value:
                raise ValueError("noncanonical boot ID")
        except ValueError as exc:
            raise TransactionError("Kernel boot-ID er ugyldigt") from exc
        return value

    if previous_boot_id is not None:
        try:
            if str(uuid.UUID(previous_boot_id)) != previous_boot_id:
                raise ValueError("noncanonical previous boot ID")
        except (ValueError, TypeError, AttributeError) as exc:
            raise TransactionError("Tidligere boot-ID er ugyldigt") from exc
    fd = os.open(layout.lock_file, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != owner or info.st_mode & 0o077:
            raise TransactionError("Ubetroet transaktionslås")
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        current_lock = layout.lock_file.lstat()
        if (info.st_dev, info.st_ino) != (current_lock.st_dev, current_lock.st_ino):
            raise TransactionError("Transaktionslåsen er udskiftet")
        boot = boot_id()
        if previous_boot_id == boot:
            raise TransactionError("Genstart er endnu ikke observeret")
        state = load_state(layout)
        record = state["installed"].get(release_id)
        if (state.get("active_release_id") != release_id
                or _read_active_release_id(layout) != release_id
                or state.get("activation_intent") is not None
                or state.get("staged_release_id") is not None
                or not isinstance(record, dict)
                or record.get("bundle_sha256") != expected_bundle_sha256):
            raise TransactionError("Aktiv release matcher ikke verificeret bundle og journal")
        manifest = load_secure_json(layout.releases / release_id / "release-manifest.json",
                                    max_bytes=8 * 1024 * 1024, forbidden_mode_bits=0o022)
        if (manifest.get("release_id") != release_id
                or manifest.get("version") != expected_version
                or manifest.get("release_sequence") != expected_sequence
                or record.get("manifest_sha256") != _manifest_digest(manifest)):
            raise TransactionError("Release-manifest matcher ikke den lokale journal")
        provenance = _manifest_provenance(manifest, bundle_size=record.get("bundle_size"),
                                          bundle_sha256=expected_bundle_sha256)
        _assert_record_provenance(record, provenance)
        _assert_no_temporary_media_override(layout)
        _health_check(layout, release_id, timeout=120)
        if boot_id() != boot:
            raise TransactionError("Boot-ID ændret under releaseverifikation")
        return {"release_id": release_id, "version": expected_version, "release_sequence": expected_sequence,
                "bundle_sha256": expected_bundle_sha256, "source_commit": provenance["source_commit"],
                "boot_id": boot, "previous_boot_id": previous_boot_id,
                "boot_changed_from_operator_reference": previous_boot_id is not None,
                "release_health_verified": True, "temporary_media_overrides_absent": True,
                "physical_acceptance": False, "deletion_authorized": False}
    finally:
        os.close(fd)


def release_inventory(layout: Layout = Layout()) -> dict[str, Any]:
    """Advisory inspection under the existing transaction lock.

    No lock creation, chmod, state rewrite, service action or deletion. The
    snapshot cannot authorize pruning: the controller, backend, and recovery
    dependencies must independently be quiesced before any future mutation.
    """
    if layout.root == Path("/") and os.geteuid() != 0:
        raise TransactionError("Releaseinventar kræver root")
    owner = 0 if layout.root == Path("/") else os.geteuid()
    for directory in (layout.install_root, layout.releases, layout.state_root):
        meta = directory.lstat()
        if not stat.S_ISDIR(meta.st_mode) or meta.st_uid != owner or meta.st_mode & 0o022:
            raise TransactionError("Usikkert release- eller statekatalog")
    fd = os.open(layout.lock_file, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        meta = os.fstat(fd)
        if not stat.S_ISREG(meta.st_mode) or meta.st_uid != owner or meta.st_mode & 0o077:
            raise TransactionError("Usikker eksisterende transaktionslås")
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        current_lock = layout.lock_file.lstat()
        if (current_lock.st_dev, current_lock.st_ino) != (meta.st_dev, meta.st_ino):
            raise TransactionError("Transaktionslåsen er udskiftet")
        if not layout.state_file.is_file():
            raise TransactionError("Releasejournal mangler")
        state = load_state(layout)
        installed = state["installed"]
        if len(installed) > 128:
            raise TransactionError("Releasejournal overskrider inventargrænsen")
        for release_id, record in installed.items():
            _validate_release_id(release_id)
            if not isinstance(record, dict):
                raise TransactionError("Ugyldig releasejournalpost")
        active = _read_active_release_id(layout)
        protected = {}
        blockers = []
        if state.get("retention_intent") is not None:
            blockers.append("retention_transaction_pending")

        def protect(release_id, reason):
            if release_id is not None:
                _validate_release_id(release_id)
                protected.setdefault(release_id, []).append(reason)

        for key in ("active_release_id", "previous_release_id", "staged_release_id"):
            protect(state.get(key), key)
        protect(active, "active_symlink")
        # Use the same canonical source inventory as the destructive guard.
        # This is explicit operator evidence, not heartbeat work. Rehash each
        # of at most two sealed generations and measure its file allocations.
        from .local_retention import _system_runtime_sources
        system_runtime = {"selected_release_id": None, "generations": [],
                          "inventory_verified": False}
        try:
            selected, generations = _system_runtime_sources(layout)
            system_runtime["selected_release_id"] = selected
            for generation in generations:
                protect(generation.name, "independent_system_runtime_source")
            for generation in generations:
                receipt = _stable_system_runtime_receipt(generation)
                record = installed.get(generation.name)
                if (not isinstance(record, dict)
                        or any(record.get(key) != receipt[key] for key in
                               ("release_sequence", "manifest_sha256", "bundle_sha256",
                                "prepared_runtime_sha256"))):
                    raise TransactionError("Stable System source differs from release journal")
                logical_bytes = allocated_bytes = count = 0
                # The seal verification above rejects links/special files.
                # Measure the complete copy, including its receipt/directories.
                def walk_error(exc):
                    raise exc
                for parent, directories, files in os.walk(generation, followlinks=False,
                                                           onerror=walk_error):
                    for path in [Path(parent), *(Path(parent) / name for name in files)]:
                        meta = path.lstat()
                        if (not (stat.S_ISDIR(meta.st_mode) or stat.S_ISREG(meta.st_mode))
                                or meta.st_uid != owner or meta.st_mode & 0o222):
                            raise TransactionError("Stable System inventory changed")
                        allocated_bytes += meta.st_blocks * 512
                        if stat.S_ISREG(meta.st_mode):
                            logical_bytes += meta.st_size
                            count += 1
                            if count > 250001:
                                raise TransactionError("Stable System inventory exceeds bound")
                system_runtime["generations"].append({
                    "release_id": generation.name, "bundle_sha256": receipt["bundle_sha256"],
                    "logical_file_bytes": logical_bytes, "allocated_bytes": allocated_bytes,
                    "file_count": count, "seal_verified": True,
                })
            system_runtime["inventory_verified"] = True
        except (OSError, RuntimeError, ValueError, KeyError, TypeError):
            blockers.append("system_runtime_inventory_unverified")
            # An unknown dependency cannot become an apparent cleanup candidate.
            for release_id in installed:
                protect(release_id, "unverified_system_runtime_dependencies")
        if active is None or active != state.get("active_release_id"):
            blockers.append("active_state_not_confirmed")
        if state.get("staged_release_id") is not None:
            blockers.append("staged_release_present")
        intent = state.get("activation_intent")
        if intent is not None:
            if not isinstance(intent, dict):
                raise TransactionError("Ugyldigt activation-intent")
            protect(intent.get("release_id"), "activation_target")
            protect(intent.get("previous_release_id"), "activation_previous")
            blockers.append("activation_intent_present")
        receipts = state.get("rollback_reports", {})
        if not isinstance(receipts, dict):
            raise TransactionError("Ugyldig rollbackjournal")
        for receipt in receipts.values():
            if not isinstance(receipt, dict):
                raise TransactionError("Ugyldig rollbackjournalpost")
            protect(receipt.get("to_release_id"), "rollback_receipt")
        if receipts:
            blockers.append("rollback_receipts_require_review")

        controller_path = layout.path("/var/lib/clientflow/update-controller/state.json")
        try:
            controller = load_secure_json(controller_path, max_bytes=1024 * 1024)
        except (OSError, RuntimeError, ValueError):
            controller = None
        if not isinstance(controller, dict) or controller.get("schema_version") != 1:
            blockers.append("controller_state_not_verified")
        elif controller.get("phase") != "idle" or controller.get("deployment") is not None:
            blockers.append("controller_not_idle")
            protect(controller.get("previous_release_id"), "controller_previous")
            deployment = controller.get("deployment")
            if isinstance(deployment, dict):
                protect(deployment.get("target_release_id"), "controller_target")

        rows = []
        observed = set()
        with os.scandir(layout.releases) as entries:
            for entry in entries:
                if len(rows) >= 128:
                    raise TransactionError("Releasekatalog overskrider inventargrænsen")
                name = entry.name
                if not _RELEASE_ID_RE.fullmatch(name):
                    blockers.append("noncanonical_store_entry")
                    rows.append({"release_id": None, "classification": "unrecognized", "manifest_matches_journal": False})
                    continue
                observed.add(name)
                record = installed.get(name)
                info = entry.stat(follow_symlinks=False)
                matches = False
                if (stat.S_ISDIR(info.st_mode) and info.st_uid == owner
                        and not info.st_mode & 0o022 and isinstance(record, dict)):
                    try:
                        manifest = load_secure_json(Path(entry.path) / "release-manifest.json", forbidden_mode_bits=0o022)
                        matches = (
                            manifest.get("release_id") == name
                            and manifest.get("version") == record.get("version")
                            and manifest.get("release_sequence") == record.get("release_sequence")
                            and _manifest_digest(manifest) == record.get("manifest_sha256")
                        )
                    except (OSError, RuntimeError, ValueError):
                        matches = False
                if not matches:
                    blockers.append("unverified_release_directory")
                rows.append({
                    "release_id": name,
                    "classification": "protected" if name in protected else "review_only" if matches else "unverified",
                    "manifest_matches_journal": matches,
                    "protection_reasons": protected.get(name, []),
                })
        if set(installed) - observed or set(protected) - observed:
            blockers.append("journal_or_protected_release_missing")
        rows.sort(key=lambda row: row["release_id"] or "")
        return {
            "mode": "read_only_local_inventory",
            "active_release_id": active,
            "previous_release_id": state.get("previous_release_id"),
            "staged_release_id": state.get("staged_release_id"),
            "registered_count": len(installed),
            "directory_count": len(rows),
            "releases": rows,
            "system_runtime": system_runtime,
            "blockers": sorted(set(blockers)),
            "full_payload_integrity_verified": False,
            "backend_dependency_review_required": True,
            "physical_reboot_recovery_acceptance_required": True,
            "deletion_authorized": False,
            "automatic_cleanup_enabled": False,
        }
    finally:
        os.close(fd)


def install_stable_updater_host(
    release_id: str,
    *,
    layout: Layout = Layout(),
) -> dict[str, Any]:
    """Materialize the unprivileged updater bootstrap plane without starting it."""
    release_id = _validate_release_id(release_id)
    with TransactionLock(layout):
        state = load_state(layout)
        if release_id not in (state.get("installed") or {}):
            raise TransactionError("Stable updater kræver en staged release")
        release_root = layout.releases / release_id
        source = release_root / "release/updater/clientflow-updater.pyz"
        try:
            source_meta = source.lstat()
        except FileNotFoundError as exc:
            raise TransactionError("Staged release mangler stable updater-PYZ") from exc
        if stat.S_ISLNK(source_meta.st_mode) or not stat.S_ISREG(source_meta.st_mode):
            raise TransactionError("Stable updater-PYZ i staged release er ugyldig")
        if not source_meta.st_mode & stat.S_IXUSR:
            raise TransactionError("Stable updater-PYZ i staged release er ikke eksekverbar")

        ensure_real_directory(layout.stable_support_root, mode=0o755)
        ensure_real_directory(layout.stable_updater_root, mode=0o755)
        source_size, source_sha256 = sha256_file(source)
        _atomic_copy(source, layout.stable_updater_pyz, mode=0o555)
        installed_size, installed_sha256 = sha256_file(layout.stable_updater_pyz)
        if (installed_size, installed_sha256) != (source_size, source_sha256):
            raise TransactionError("Stable updater-PYZ matcher ikke den verificerede releasepayload")

        if layout.root == Path("/"):
            installed_meta = layout.stable_updater_pyz.lstat()
            if installed_meta.st_uid != 0 or installed_meta.st_gid != 0:
                raise TransactionError("Stable updater-PYZ skal være root-owned")
            _run(["/usr/bin/systemctl", "daemon-reload"])

        # A freshly claimed client is backend-pending.  Enforce the pending
        # lifecycle locally so the updater cannot poll with credentials that
        # backend auth must still reject.  The helper is a no-op for test roots.
        _disable_stable_updater_timer(layout)

        _append_history(
            state,
            "stable_updater_host_installed",
            release_id=release_id,
            updater_sha256=installed_sha256,
        )
        save_state(layout, state)
        return {
            "status": "stable_updater_host_installed",
            "release_id": release_id,
            "updater_sha256": installed_sha256,
            "updater_path": str(layout.stable_updater_pyz),
        }


def install_staged_definitions(
    release_id: str,
    *,
    layout: Layout = Layout(),
    kiosk_user: str | None = None,
    client_id: int | None = None,
) -> dict[str, Any]:
    release_id = _validate_release_id(release_id)
    with TransactionLock(layout):
        state = load_state(layout)
        if release_id not in (state.get("installed") or {}):
            raise TransactionError("Releasen er ikke staged")
        if _read_active_release_id(layout) is not None:
            raise TransactionError("Fresh install må ikke have en aktiv release før godkendelsesporten")
        release_root = layout.releases / release_id
        units = _apply_definitions(layout, release_root, kiosk_user=kiosk_user, client_id=client_id)
        if layout.root == Path("/"):
            _run(["/usr/bin/systemd-sysusers", str(layout.sysusers_file)])
            _run(["/usr/bin/systemd-tmpfiles", "--create", str(layout.tmpfiles_file)])
            _prepare_remote_desktop_home_access(layout, _definition_kiosk_user(layout, kiosk_user))
            _run(["/usr/bin/systemctl", "daemon-reload"])
            _quiesce_runtime(layout)
            _disable_target(layout)
        _append_history(state, "definitions_installed_inactive", release_id=release_id, unit_count=len(units))
        save_state(layout, state)
        return {"status": "installed_inactive", "release_id": release_id, "units": units}
