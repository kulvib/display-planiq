from __future__ import annotations

import argparse
import ast
import io
import json
import os
from pathlib import Path, PurePosixPath
import stat
import subprocess
import tarfile
import zipfile

from clientflow_release_format.archive import FileRegion
from clientflow_release_format.rollback_permit import SIGNED_ROLLBACK_MIN_SOURCE_SEQUENCE

from .constants import (
    ARTIFACT_TYPE_RUNTIME_RELEASE,
    CHANNEL,
    DOMAIN_NAMES,
    INSTALL_MODE_FRESH,
    INSTALL_MODE_UPDATE,
    INTEGRITY_ALGORITHM,
    MANIFEST_SCHEMA,
    PRODUCT,
)
from .crypto import sha256_file
from .manifest import validate_manifest
from .rollback_trust_build import validate_release_rollback_trust

EXCLUDED_NAMES = {".git", "__pycache__", ".pytest_cache", ".ruff_cache", "node_modules", "dist", "build"}
REQUIRED_WHEELS = (
    "clientflow_runtime-{version}-",
    "PyJWT-2.15.1-",
    "websockets-12.0-",
    "evdev-1.9.3-",
    "pip-26.1.2-",
)

UPDATER_MODULES = (
    "__init__.py",
    "constants.py",
    "enrollment.py",
    "filesystem.py",
    "network_bootstrap.py",
    "repair_dispatch.py",
    "update_auth.py",
    "updater_client.py",
    "updater_config.py",
    "updater_entrypoint.py",
    "updater_state.py",
    "rollback_outbox.py",
    "updater_transport.py",
)


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    ).stdout.strip()


DIRECT_EXEC_PAYLOAD_SUFFIXES = frozenset({
    # The transaction wrapper is shipped with mode 100644 in Git/ZIP sources.
    # It must be directly executable in the immutable installed release.
    "release/bin/clientflow-release-transaction",
    "client-runtime/libexec/display-power",
    "client-runtime/libexec/update-os",
    "client-runtime/libexec/update-firmware",
    "client-runtime/libexec/clientflow-recovery",
    "client-runtime/libexec/clientflow-switch-user-admin",
    "client-runtime/libexec/local-gui",
    "client-runtime/libexec/update-maintenance-screen",
    "client-runtime/libexec/local-control-room-qualification",
})


def _source_mode(path: Path) -> int:
    mode = path.stat().st_mode
    return 0o755 if mode & stat.S_IXUSR else 0o644


def _payload_source_mode(source: Path, target: PurePosixPath) -> int:
    """Return deterministic installed mode for direct-exec payload helpers."""
    target_name = target.as_posix()
    if any(target_name.endswith("/" + suffix) for suffix in DIRECT_EXEC_PAYLOAD_SUFFIXES):
        return 0o755
    return _source_mode(source)


def _iter_files(root: Path):
    for path in sorted(root.rglob("*"), key=lambda item: item.as_posix()):
        if any(part in EXCLUDED_NAMES for part in path.parts):
            continue
        if path.is_symlink():
            raise ValueError(f"Symlinks må ikke indgå i releasepayload: {path}")
        if path.is_file():
            yield path


def _tar_add_bytes(archive: tarfile.TarFile, name: str, data: bytes, *, mode: int, epoch: int) -> None:
    info = tarfile.TarInfo(name=name)
    info.size = len(data)
    info.mode = mode
    info.uid = 0
    info.gid = 0
    info.uname = "root"
    info.gname = "root"
    info.mtime = epoch
    archive.addfile(info, io.BytesIO(data))


# Exactly these reviewed root helpers enter the canonical payload.
# Historical scripts remain unchanged for recovery evidence.
NATIVE_RDP_ROOT_SOURCE_DIR = Path("client/native-rdp-root")
NATIVE_RDP_ROOT_SOURCES = (
    "clientflow_63d29_persistent_rdp_guard.py",
    "clientflow_63d30_local_rdp_pilot.py",
    "clientflow_native_rdp_browser_pilot.py",
    "clientflow_63d49_autologin_broker.py",
    "clientflow_63d53_rdp_proof.py",
    "clientflow_63d53_rdp_lifecycle.py",
    "clientflow_63d53_rdp_ipc.py",
)


NATIVE_RDP_RUNTIME_MODULES = (
    "remote_desktop_agent.py",
    "native_rdp_forwarder.py",
    "native_rdp_autologin.py",
    "native_rdp_https_peer.py",
    "native_rdp_qualification_agent.py",
    "native_rdp_qualification_assets.py",
    "native_rdp_qualification_wire.py",
    "native_rdp_qualification_worker.py",
    "native_rdp_browser_exercise.py",
    "native_rdp_browser_observation.py",
    "native_rdp_input_challenge.py",
    "native_rdp_input_surface.py",
)


def validate_native_rdp_wheel(repo: Path, wheel: Path) -> None:
    """Compare the tested runtime modules without executing or extracting wheel code."""
    if wheel.is_symlink() or not wheel.is_file():
        raise ValueError("Native RDP runtime wheel missing or unsafe")
    try:
        with zipfile.ZipFile(wheel) as archive:
            for name in NATIVE_RDP_RUNTIME_MODULES:
                source = repo / "client/runtime/clientflow_runtime" / name
                if source.is_symlink() or not source.is_file():
                    raise ValueError("Native RDP runtime source missing")
                data = source.read_bytes()
                member = "clientflow_runtime/" + name
                matches = [info for info in archive.infolist() if info.filename == member]
                if len(matches) != 1 or matches[0].is_dir() or matches[0].file_size != len(data):
                    raise ValueError("Native RDP runtime wheel member mismatch: " + name)
                if stat.S_ISLNK(matches[0].external_attr >> 16) or archive.read(matches[0]) != data:
                    raise ValueError("Native RDP runtime wheel bytes mismatch: " + name)
    except zipfile.BadZipFile as exc:
        raise ValueError("Native RDP runtime wheel invalid") from exc


LIVESTREAM_RUNTIME_MODULES = (
    "livestream_agent.py",
    "livestream_broker.py",
    "livestream_paths.py",
    "livestream_producer.py",
    "livestream_uploader.py",
    "livestream_wayland_capture.py",
    "livestream_fmp4.py",
    "livestream_fmp4_capture.py",
    "livestream_wss_publisher.py",
)


def validate_livestream_wheel(repo: Path, wheel: Path) -> None:
    """Reject absent, duplicated, symlinked or noncanonical Livestream code."""
    if wheel.is_symlink() or not wheel.is_file():
        raise ValueError("Livestream runtime wheel missing or unsafe")
    try:
        with zipfile.ZipFile(wheel) as archive:
            for name in LIVESTREAM_RUNTIME_MODULES:
                source = repo / "client/runtime/clientflow_runtime" / name
                if source.is_symlink() or not source.is_file():
                    raise ValueError("Livestream runtime source missing: " + name)
                data = source.read_bytes()
                member = "clientflow_runtime/" + name
                matches = [info for info in archive.infolist() if info.filename == member]
                if (len(matches) != 1 or matches[0].is_dir()
                        or matches[0].file_size != len(data)
                        or stat.S_ISLNK(matches[0].external_attr >> 16)
                        or archive.read(matches[0]) != data):
                    raise ValueError("Livestream runtime wheel member mismatch: " + name)
    except zipfile.BadZipFile as exc:
        raise ValueError("Livestream runtime wheel invalid") from exc


def _validate_native_rdp_root_pins(repo: Path) -> None:
    """Reject mismatched privileged helpers before a candidate is packaged."""
    entrypoint = repo / "client/libexec/native-rdp/entrypoint.py"
    if entrypoint.is_symlink() or not entrypoint.is_file():
        raise ValueError("Canonical native RDP entrypoint missing")
    tree = ast.parse(entrypoint.read_text(encoding="utf-8"))
    assignments = [node.value for node in tree.body
                   if isinstance(node, ast.Assign) and any(
                       isinstance(target, ast.Name) and target.id == "PINS"
                       for target in node.targets)]
    if len(assignments) != 1:
        raise ValueError("Canonical native RDP pin declaration invalid")
    pins = ast.literal_eval(assignments[0])
    if type(pins) is not dict or set(pins) != set(NATIVE_RDP_ROOT_SOURCES) | {"__init__.py"}:
        raise ValueError("Canonical native RDP pin inventory mismatch")
    for name, expected in pins.items():
        source = (repo / "client/libexec/native-rdp/scripts" / name
                  if name == "__init__.py" else repo / NATIVE_RDP_ROOT_SOURCE_DIR / name)
        if source.is_symlink() or not source.is_file():
            raise ValueError("Canonical native RDP root helper missing")
        size, digest = sha256_file(source)
        if not 0 < size <= 128 * 1024 or digest != expected:
            raise ValueError("Canonical native RDP root helper pin mismatch: " + name)


def _create_payload(
    repo: Path,
    output: Path,
    *,
    version: str,
    epoch: int,
    runtime_inputs: Path | None,
    updater_pyz: Path,
) -> tuple[bool, list[dict]]:
    _validate_native_rdp_root_pins(repo)
    root = f"clientflow-{version}"
    sources: list[tuple[Path, PurePosixPath]] = []
    # The installed release contains only runtime definitions/helpers/configuration and
    # operational release documentation. Source trees, tests and repository history
    # stay in the source artifact, not on the client.
    source_mappings = (
        (Path("client/config-examples"), PurePosixPath(root) / "client-runtime/config-examples"),
        (Path("client/libexec"), PurePosixPath(root) / "client-runtime/libexec"),
        (Path("client/stable-systemd"), PurePosixPath(root) / "release/stable-systemd"),
        (
            Path("frontend/public/brand/planiq-display"),
            PurePosixPath(root) / "client-runtime/brand/planiq-display",
        ),
        (Path("client/systemd"), PurePosixPath(root) / "client-runtime/systemd"),
        (Path("client/sysusers.d"), PurePosixPath(root) / "client-runtime/sysusers.d"),
        (Path("client/tmpfiles.d"), PurePosixPath(root) / "client-runtime/tmpfiles.d"),
        (Path("client/release/docs"), PurePosixPath(root) / "release/docs"),
    )
    for relative_root, target_root in source_mappings:
        source_root = repo / relative_root
        if not source_root.exists():
            raise ValueError(f"Canonical release-source mangler: {relative_root}")
        for path in _iter_files(source_root):
            sources.append((path, target_root / path.relative_to(source_root).as_posix()))
    for name in NATIVE_RDP_ROOT_SOURCES:
        source = repo / NATIVE_RDP_ROOT_SOURCE_DIR / name
        if source.is_symlink() or not source.is_file():
            raise ValueError("Canonical native RDP root helper missing")
        sources.append((source, PurePosixPath(root) / "client-runtime/libexec/native-rdp/scripts" / name))
    package_root = repo / "client/release/lib/clientflow_release"
    for path in _iter_files(package_root):
        sources.append((path, PurePosixPath(root) / "release/lib/clientflow_release" / path.relative_to(package_root).as_posix()))
    format_root = repo / "backend/clientflow_release_format"
    for path in _iter_files(format_root):
        sources.append((path, PurePosixPath(root) / "release/lib/clientflow_release_format" / path.relative_to(format_root).as_posix()))
    wrapper = repo / "client/release/bin/clientflow-release-transaction"
    sources.append((wrapper, PurePosixPath(root) / "release/bin/clientflow-release-transaction"))
    sources.append((repo / "client/VERSION", PurePosixPath(root) / "VERSION"))
    sources.append((repo / "client/release/release-input.json", PurePosixPath(root) / "release/release-input.json"))
    sources.append((repo / "client/release/rollback-trust.json", PurePosixPath(root) / "release/rollback-trust.json"))
    sources.append((updater_pyz, PurePosixPath(root) / "release/updater/clientflow-updater.pyz"))

    runtime_files: list[dict] = []
    complete = False
    if runtime_inputs and runtime_inputs.is_dir():
        python_tar = runtime_inputs / "python-runtime-amd64.tar"
        wheelhouse = runtime_inputs / "wheelhouse"
        wheel_names = [item.name for item in wheelhouse.glob("*.whl")] if wheelhouse.is_dir() else []
        required = [prefix.format(version=version).replace("-", "_").lower() for prefix in REQUIRED_WHEELS]
        normalized = [name.replace("-", "_").lower() for name in wheel_names]
        wheels_complete = all(any(name.startswith(prefix) for name in normalized) for prefix in required)

        platform_lock_path = repo / "client/release/runtime-platform-inputs.lock.json"
        platform_lock = json.loads(platform_lock_path.read_text(encoding="utf-8"))
        if platform_lock.get("schema_version") != 1:
            raise ValueError("runtime-platform-input lock har ukendt schema")
        locked_platform = platform_lock.get("platform_artifacts")
        if not isinstance(locked_platform, list) or not locked_platform:
            raise ValueError("runtime-platform-input lock mangler platform_artifacts")
        platform_dir = runtime_inputs / "platform"
        declared_names: set[str] = set()
        platform_complete = platform_dir.is_dir()
        for raw in locked_platform:
            if not isinstance(raw, dict):
                raise ValueError("runtime-platform-input lock har ugyldig platform artifact")
            name = str(raw.get("file") or "")
            if not name or Path(name).name != name or name in declared_names:
                raise ValueError("runtime-platform-input lock har ugyldigt platform-filnavn")
            declared_names.add(name)
            path = platform_dir / name
            if not path.is_file() or path.is_symlink():
                platform_complete = False
                continue
            size, digest = sha256_file(path)
            if size != int(raw.get("size", -1)) or digest != str(raw.get("sha256") or ""):
                raise ValueError(f"Platform input matcher ikke repo-lock: {name}")
            sources.append((path, PurePosixPath(root) / "runtime-inputs/platform" / name))
        if platform_dir.is_dir():
            actual_platform = {item.name for item in platform_dir.iterdir() if item.is_file() and not item.is_symlink()}
            if actual_platform != declared_names:
                raise ValueError("Materialiserede platform inputs matcher ikke repo-lock")

        locked_bootstrap = platform_lock.get("preclaim_bootstrap_artifacts", [])
        if not isinstance(locked_bootstrap, list) or not locked_bootstrap:
            raise ValueError("runtime-platform-input lock mangler preclaim_bootstrap_artifacts")
        bootstrap_dir = runtime_inputs / "bootstrap"
        bootstrap_names: set[str] = set()
        bootstrap_complete = bootstrap_dir.is_dir()
        for raw in locked_bootstrap:
            if not isinstance(raw, dict):
                raise ValueError("runtime-platform-input lock har ugyldig preclaim bootstrap artifact")
            name = str(raw.get("file") or "")
            if not name or Path(name).name != name or name in bootstrap_names:
                raise ValueError("runtime-platform-input lock har ugyldigt bootstrap-filnavn")
            bootstrap_names.add(name)
            path = bootstrap_dir / name
            if not path.is_file() or path.is_symlink():
                bootstrap_complete = False
                continue
            size, digest = sha256_file(path)
            if size != int(raw.get("size", -1)) or digest != str(raw.get("sha256") or ""):
                raise ValueError(f"Bootstrap input matcher ikke repo-lock: {name}")
            sources.append((path, PurePosixPath(root) / "runtime-inputs/bootstrap" / name))
        if bootstrap_dir.is_dir():
            actual_bootstrap = {item.name for item in bootstrap_dir.iterdir() if item.is_file() and not item.is_symlink()}
            if actual_bootstrap != bootstrap_names:
                raise ValueError("Materialiserede bootstrap inputs matcher ikke repo-lock")
        sources.append((platform_lock_path, PurePosixPath(root) / "runtime-inputs/platform/runtime-platform-inputs.lock.json"))

        complete = python_tar.is_file() and wheels_complete and platform_complete and bootstrap_complete
        if python_tar.is_file():
            sources.append((python_tar, PurePosixPath(root) / "runtime-inputs/python-runtime-amd64.tar"))
            size, digest = sha256_file(python_tar)
            runtime_files.append({"file": "python-runtime-amd64.tar", "size": size, "sha256": digest})
        if wheelhouse.is_dir():
            for path in _iter_files(wheelhouse):
                sources.append((path, PurePosixPath(root) / "runtime-inputs/wheelhouse" / path.name))
                size, digest = sha256_file(path)
                runtime_files.append({"file": path.name, "size": size, "sha256": digest})

    targets = [target.as_posix() for _, target in sources]
    if len(targets) != len(set(targets)):
        raise ValueError("Releasepayloaden indeholder dublerede målfilnavne")

    with output.open("wb") as raw:
        with tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT) as archive:
            directories: set[str] = {root}
            for _, target in sources:
                current = target.parent
                while str(current) not in {".", ""}:
                    directories.add(current.as_posix())
                    current = current.parent
            for directory in sorted(directories):
                info = tarfile.TarInfo(directory)
                info.type = tarfile.DIRTYPE
                info.mode = 0o755
                info.uid = info.gid = 0
                info.uname = info.gname = "root"
                info.mtime = epoch
                archive.addfile(info)
            for source, target in sorted(sources, key=lambda item: item[1].as_posix()):
                _tar_add_file_source(
                    archive,
                    target.as_posix(),
                    source,
                    expected_size=source.stat().st_size,
                    mode=_payload_source_mode(source, target),
                    epoch=epoch,
                )
    return complete, sorted(runtime_files, key=lambda item: item["file"])


def _tar_add_file_source(
    archive: tarfile.TarFile,
    name: str,
    source: Path | FileRegion,
    *,
    expected_size: int,
    mode: int,
    epoch: int,
) -> None:
    actual_size = source.size if isinstance(source, FileRegion) else source.stat().st_size
    if actual_size != expected_size:
        raise ValueError(f"Bundle-medlemmet {name} matcher ikke manifestets størrelse")
    info = tarfile.TarInfo(name=name)
    info.size = expected_size
    info.mode = mode
    info.uid = 0
    info.gid = 0
    info.uname = "root"
    info.gname = "root"
    info.mtime = epoch
    if isinstance(source, FileRegion):
        with source.open() as stream:
            archive.addfile(info, stream)
    else:
        with source.open("rb") as stream:
            archive.addfile(info, stream)


def _create_bundle(
    output: Path,
    manifest: dict,
    payload: Path | FileRegion,
    installer: Path | FileRegion,
    *,
    epoch: int,
) -> None:
    manifest_bytes = (json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
    with output.open("wb") as raw:
        with tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT) as archive:
            _tar_add_bytes(archive, "manifest.json", manifest_bytes, mode=0o644, epoch=epoch)
            _tar_add_file_source(
                archive,
                "clientflow-payload.tar",
                payload,
                expected_size=int(manifest["payload"]["size"]),
                mode=0o644,
                epoch=epoch,
            )
            _tar_add_file_source(
                archive,
                str(manifest["fresh_installer"]["file"]),
                installer,
                expected_size=int(manifest["fresh_installer"]["size"]),
                mode=0o555,
                epoch=epoch,
            )


def _write_zipapp(output: Path, entries: list[tuple[str, bytes, int]], *, epoch: int) -> None:
    timestamp = __import__("datetime").datetime.fromtimestamp(
        max(epoch, 315532800),
        tz=__import__("datetime").timezone.utc,
    )
    date_time = (timestamp.year, timestamp.month, timestamp.day, timestamp.hour, timestamp.minute, timestamp.second)
    with output.open("wb") as raw:
        raw.write(b"#!/usr/bin/env python3\n")
        with zipfile.ZipFile(raw, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
            for name, data, mode in sorted(entries):
                info = zipfile.ZipInfo(name, date_time=date_time)
                info.create_system = 3
                info.external_attr = (mode & 0xFFFF) << 16
                info.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(info, data)
        raw.flush()
        os.fsync(raw.fileno())
    output.chmod(0o755)


def _create_updater_pyz(repo: Path, output: Path, *, epoch: int) -> None:
    package_root = repo / "client/release/lib/clientflow_release"
    entries: list[tuple[str, bytes, int]] = []
    for name in UPDATER_MODULES:
        path = package_root / name
        if not path.is_file() or path.is_symlink():
            raise ValueError(f"Canonical updater-source mangler: {path.relative_to(repo)}")
        entries.append((f"clientflow_release/{name}", path.read_bytes(), _source_mode(path)))
    format_root = repo / "backend/clientflow_release_format"
    for path in _iter_files(format_root):
        entries.append((
            f"clientflow_release_format/{path.relative_to(format_root).as_posix()}",
            path.read_bytes(),
            _source_mode(path),
        ))
    entries.append((
        "__main__.py",
        b"from clientflow_release.updater_entrypoint import main\nraise SystemExit(main())\n",
        0o644,
    ))
    _write_zipapp(output, entries, epoch=epoch)


def _create_installer_pyz(repo: Path, output: Path, *, epoch: int) -> None:
    package_root = repo / "client/release/lib/clientflow_release"
    entries: list[tuple[str, bytes, int]] = []
    for path in _iter_files(package_root):
        entries.append((f"clientflow_release/{path.relative_to(package_root).as_posix()}", path.read_bytes(), _source_mode(path)))
    format_root = repo / "backend/clientflow_release_format"
    for path in _iter_files(format_root):
        entries.append((f"clientflow_release_format/{path.relative_to(format_root).as_posix()}", path.read_bytes(), _source_mode(path)))
    entries.append(("__main__.py", b"from clientflow_release.cli import main\nraise SystemExit(main())\n", 0o644))
    _write_zipapp(output, entries, epoch=epoch)


def build(repo: Path, output_dir: Path, *, runtime_inputs: Path | None, allow_dirty: bool) -> dict:
    version = (repo / "client/VERSION").read_text(encoding="utf-8").strip()
    release_input = json.loads((repo / "client/release/release-input.json").read_text(encoding="utf-8"))
    sequence = int(release_input["release_sequence"])
    release_id = f"clientflow-{version}-seq-{sequence}"
    # Reusing the historical sequence with a new version must never bypass
    # the signed-rollback transition boundary.
    version_tuple = tuple(int(part) for part in version.split("."))
    if version_tuple >= (1, 3, 41) and sequence < SIGNED_ROLLBACK_MIN_SOURCE_SEQUENCE:
        raise ValueError("Ny ClientFlow-version må ikke omgå signed rollback-sekvensgrænsen")
    validate_release_rollback_trust(repo, sequence)
    commit = _git(repo, "rev-parse", "HEAD")
    dirty = bool(_git(repo, "status", "--porcelain"))
    if dirty and not allow_dirty:
        raise ValueError("Reproducerbart releasebuild kræver et rent Git-worktree")
    epoch = int(os.getenv("SOURCE_DATE_EPOCH") or _git(repo, "show", "-s", "--format=%ct", "HEAD"))
    if not 1 <= epoch <= 4_354_819_199:
        raise ValueError("SOURCE_DATE_EPOCH er uden for det understøttede interval")
    output_dir.mkdir(parents=True, exist_ok=True)
    payload = output_dir / "clientflow-payload.tar"
    updater_pyz = output_dir / ".clientflow-updater.pyz"
    try:
        _create_updater_pyz(repo, updater_pyz, epoch=epoch)
        complete, runtime_files = _create_payload(
            repo,
            payload,
            version=version,
            epoch=epoch,
            runtime_inputs=runtime_inputs,
            updater_pyz=updater_pyz,
        )
    finally:
        updater_pyz.unlink(missing_ok=True)
    payload_size, payload_sha = sha256_file(payload)
    installer = output_dir / f"clientflow-installer-{version}.pyz"
    _create_installer_pyz(repo, installer, epoch=epoch)
    installer_size, installer_sha = sha256_file(installer)
    manifest = {
        "manifest_schema": MANIFEST_SCHEMA,
        "product": PRODUCT,
        "channel": CHANNEL,
        "version": version,
        "release_id": release_id,
        "release_sequence": sequence,
        "source_date_epoch": epoch,
        "artifact_type": ARTIFACT_TYPE_RUNTIME_RELEASE,
        "install_modes": [INSTALL_MODE_FRESH, INSTALL_MODE_UPDATE],
        "deployable": False,
        "integrity_algorithm": INTEGRITY_ALGORITHM,
        "release_approval": {"reference": None, "candidate_sha256": None},
        "source": {"commit": commit, "dirty": dirty},
        "payload": {
            "file": "clientflow-payload.tar",
            "format": "tar",
            "root": f"clientflow-{version}",
            "size": payload_size,
            "sha256": payload_sha,
        },
        "fresh_installer": {
            "file": installer.name,
            "format": "python-zipapp",
            "size": installer_size,
            "sha256": installer_sha,
        },
        "runtime": {
            "python": str(release_input["runtime_python"]),
            "architecture": str(release_input["architecture"]),
            "offline_wheelhouse_complete": complete,
            "artifacts": runtime_files,
        },
        "platform": {
            "os": "ubuntu-desktop-lts",
            "minimum_lts": str(release_input["minimum_ubuntu_lts"]),
            "architecture": str(release_input["architecture"]),
            "requires_preflight": True,
        },
        "credential_domains": list(DOMAIN_NAMES),
        "activation": {
            "automatic": False,
            "requires_manual_approval": True,
            "automatic_reboot": False,
            "health_timeout_seconds": 120,
        },
    }
    validate_manifest(manifest, require_deployable=False)
    bundle = output_dir / f"{release_id}-candidate.tar"
    _create_bundle(bundle, manifest, payload, installer, epoch=epoch)
    manifest_path = output_dir / "manifest.candidate.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    checksums = []
    for path in (bundle, installer, manifest_path, payload):
        size, digest = sha256_file(path)
        checksums.append(f"{digest}  {path.name}\n")
    (output_dir / "SHA256SUMS").write_text("".join(checksums), encoding="utf-8")
    return {"manifest": manifest, "bundle": bundle, "installer": installer}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build a deterministic unapproved ClientFlow release candidate")
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--runtime-inputs", type=Path)
    parser.add_argument("--allow-dirty", action="store_true")
    args = parser.parse_args(argv)
    result = build(args.repo.resolve(), args.output_dir.resolve(), runtime_inputs=args.runtime_inputs, allow_dirty=args.allow_dirty)
    print(result["bundle"])
    print(result["installer"])
    return 0
