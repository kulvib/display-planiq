from __future__ import annotations

import argparse
import base64
import json
import os
from pathlib import Path
import pwd
import grp
import re
import shutil
import stat
import secrets
import subprocess
import sys
import uuid

from .bundle import verify_bundle
from .accounts import (
    ADMIN_USER,
    KIOSK_USER,
    cleanup_bootstrap_user,
    detect_bootstrap_user,
    provision_human_accounts,
    validate_human_accounts,
)
from .constants import DOMAIN_NAMES, INSTALL_MODE_FRESH, MAX_BUNDLE_BYTES
from .crypto import sha256_file
from .host_bootstrap import ensure_preclaim_host_readiness
from .network_bootstrap import (
    cleanup_bootstrap_connection,
    ensure_preclaim_network_readiness,
    normalize_client_name,
    normalize_connection_uuid,
    normalize_locality,
)
from .enrollment import (
    EnrollmentHTTPError,
    claim,
    complete,
    generate_system_key,
    persist_enrollment,
    prove_client_approval,
    validate_backend_url,
    validate_fresh_install_binding,
)
from .update_auth import generate_update_key, public_material as update_public_material
from .filesystem import atomic_write_bytes, atomic_write_json, ensure_real_directory, load_secure_json
from .transaction import (
    Layout,
    activate_release,
    install_stable_updater_host,
    install_staged_definitions,
    rollback_release,
    recover_failed_update,
    baseline_boot_evidence,
    release_inventory,
    stage_bundle,
    status,
)
from .wipe import wipe
from .updater_client import StableUpdaterClient
from .updater_config import UpdaterConfig
from .update_controller import UpdateController
from . import install_coordinator

FIRST_CLAIM_REJECTED_EXIT = 20


class FirstClaimRejected(EnrollmentHTTPError):
    """Definite pre-commit fresh-install claim rejection after local cleanup."""


INSTALL_STATE_SCHEMA = 2
PUBLIC_CLIENT_METADATA_SCHEMA = 1


def _write_public_client_metadata(
    layout: Layout,
    *,
    client_id: int,
    client_name: str,
    locality: str | None,
) -> None:
    """Persist non-secret technician-facing identity for the local GUI.

    Enrollment credentials and keys remain under /etc/clientflow.  This file
    intentionally contains only display-safe facts and lives under the
    world-traversable /var/lib/clientflow root so the kiosk GUI can read it
    without gaining access to enrollment state.
    """
    atomic_write_json(
        layout.path("/var/lib/clientflow/client-public.json"),
        {
            "schema_version": PUBLIC_CLIENT_METADATA_SCHEMA,
            "client_id": int(client_id),
            "name": client_name,
            "locality": locality,
            "kiosk_user": KIOSK_USER,
        },
        mode=0o644,
    )


def _layout(value: str | None) -> Layout:
    return Layout(Path(value).resolve()) if value else Layout()


def _require_root(layout: Layout) -> None:
    if layout.root == Path("/") and os.geteuid() != 0:
        raise RuntimeError("ClientFlow-installation kræver root")


def _install_state_path(layout: Layout) -> Path:
    return layout.path("/var/lib/clientflow/release/install-state.json")


def _fresh_coordination_root(layout: Layout) -> Path:
    # Always use the same durable root as OS, firmware and the release controller.
    return (install_coordinator.DEFAULT_ROOT if layout.root == Path('/')
            else layout.path('/var/lib/clientflow/install-coordinator'))


def _only_idle_coordinator_remains(layout: Layout) -> bool:
    """A rejected initial claim may leave ONLY an idle coordination journal.

    Do not broadly ignore /var/lib/clientflow: extra files or a live/corrupt
    coordinator are conflicts. This also allows a different CF code after a
    definite backend 4xx, without deleting the global coordination lock.
    """
    base = layout.path('/var/lib/clientflow')
    coordinator = _fresh_coordination_root(layout)
    try:
        if base.is_symlink() or not base.is_dir() or coordinator.is_symlink() or not coordinator.is_dir():
            return False
        if {x.name for x in base.iterdir()} != {'install-coordinator'}:
            return False
        if coordinator.stat().st_uid != os.geteuid() or coordinator.stat().st_mode & 0o077:
            return False
        allowed = {'coordinate.lock', 'preclaim-run.lock'}
        for item in coordinator.iterdir():
            if item.name not in allowed or item.is_symlink():
                return False
            meta = item.lstat()
            if (not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.geteuid()
                    or meta.st_mode & 0o077 or meta.st_size > 4096):
                return False
        return install_coordinator.snapshot(root=coordinator) is None
    except (OSError, install_coordinator.InstallCoordinationError):
        return False


def _fresh_conflicts(layout: Layout, *, allow_factory_handoff: bool = False) -> list[str]:
    conflicts: list[str] = []
    for absolute in (
        "/opt/clientflow",
        "/etc/clientflow",
        "/var/lib/clientflow",
        "/usr/lib/clientflow",
        "/usr/lib/sysusers.d/clientflow.conf",
        "/usr/lib/tmpfiles.d/clientflow.conf",
    ):
        if layout.path(absolute).exists() or layout.path(absolute).is_symlink():
            if absolute == '/var/lib/clientflow' and _only_idle_coordinator_remains(layout):
                continue
            conflicts.append(absolute)
    unit_root = layout.path("/etc/systemd/system")
    if unit_root.is_dir() and not unit_root.is_symlink():
        for path in sorted(unit_root.glob("clientflow*")):
            conflicts.append(f"unit:{path.name}")
    sudoers_root = layout.path("/etc/sudoers.d")
    if sudoers_root.is_dir() and not sudoers_root.is_symlink():
        for path in sorted(sudoers_root.glob("clientflow*")):
            if allow_factory_handoff and path.name == "clientflow-factory-activation":
                continue
            conflicts.append(f"sudoers:{path.name}")
    if layout.root == Path("/"):
        accounts = (
            "clientflow",
            "clientflow-status",
            "clientflow-display-agent",
            "clientflow-display",
            "clientflow-livestream-agent",
            "clientflow-livestream-runtime",
            "clientflow-livestream-uploader",
            "clientflow-remote-desktop-agent",
            "clientflow-terminal-agent",
            "clientflow-terminal-session",
            "clientflow-system-agent",
            "clientflow-updater",
            "cfadmin",
            KIOSK_USER,
        )
        for user in accounts:
            try:
                pwd.getpwnam(user)
                if not (allow_factory_handoff and user in {ADMIN_USER, KIOSK_USER}):
                    conflicts.append(f"user:{user}")
            except KeyError:
                pass
        groups = (*accounts, "clientflow-display-control", "clientflow-livestream-control")
        for group in groups:
            try:
                grp.getgrnam(group)
                if not (allow_factory_handoff and group in {ADMIN_USER, KIOSK_USER}):
                    conflicts.append(f"group:{group}")
            except KeyError:
                pass
    return sorted(set(conflicts))


def _factory_handoff_state(path: Path | None, *, client_name: str, layout: Layout) -> dict[str, object] | None:
    if path is None:
        return None
    expected = Path("/var/lib/clientflow-bootstrap/factory-state.json")
    if layout.root == Path("/") and path != expected:
        raise RuntimeError("Factory-state skal komme fra den canonical root-owned bootstrap-path")
    try:
        meta = path.lstat()
    except FileNotFoundError as exc:
        raise RuntimeError("Factory-state mangler; kundeaktivering kan ikke stole på preprovisionerede konti") from exc
    if stat.S_ISLNK(meta.st_mode) or not stat.S_ISREG(meta.st_mode):
        raise RuntimeError("Factory-state er ikke en reel fil")
    # On the real appliance the canonical factory-state is security-sensitive
    # input and must be root-owned. Synthetic Layout roots are used by tests and
    # offline validation where the runner is intentionally unprivileged; keep
    # the permission contract there without making the test runner UID part of
    # the product contract.
    if (layout.root == Path("/") and meta.st_uid != 0) or (meta.st_mode & 0o077):
        raise RuntimeError("Factory-state har ugyldig ownership/permissions")
    raw = path.read_bytes()
    if len(raw) > 128 * 1024:
        raise RuntimeError("Factory-state er for stor")
    try:
        state = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("Factory-state er ugyldig JSON") from exc
    if not isinstance(state, dict) or state.get("schema_version") != 2:
        raise RuntimeError("Factory-state har ukendt schema")
    if state.get("handoff_ready") is not True:
        raise RuntimeError("Factory-state er ikke valideret som klar til kundeoverdragelse")
    if normalize_client_name(state.get("client_name")) != client_name:
        raise RuntimeError("Factory-state klientnavn matcher ikke fresh-install input")
    if state.get("kiosk_user") != KIOSK_USER or state.get("admin_user") != ADMIN_USER:
        raise RuntimeError("Factory-state matcher ikke canonical ClientFlow-konti")
    operator = str(state.get("operator_user") or "").strip()
    if not operator or operator in {"root", KIOSK_USER, ADMIN_USER}:
        raise RuntimeError("Factory-state mangler gyldig midlertidig Ubuntu-installationsbruger")
    if layout.root == Path("/"):
        try:
            account = pwd.getpwnam(operator)
        except KeyError as exc:
            raise RuntimeError("Factory-state operator-bruger findes ikke længere") from exc
        if account.pw_uid < 1000 or account.pw_uid >= 65000:
            raise RuntimeError("Factory-state operator er ikke en normal lokal Ubuntu-bruger")
        validate_human_accounts()
    return state


def _cleanup_new_install_preclaim_state(layout: Layout, *, install_id: str) -> None:
    # _fresh_conflicts() proves these roots did not exist before a brand-new
    # transaction. Verify ownership of the still-uncommitted local transaction
    # before deleting anything, so concurrent or externally replaced state is
    # never mistaken for cleanup material.
    state_path = _install_state_path(layout)
    state = load_secure_json(state_path)
    if str(state.get("install_id") or "") != str(install_id):
        raise RuntimeError("Pre-claim cleanup afviste install-state fra en anden transaction")
    # Never delete the global coordinator inside /var/lib/clientflow. Other
    # update planes may be waiting for the same persistent lock; deleting it
    # would split the safety domain. Only the release state and exact new
    # installation credentials can exist before the first backend claim.
    root = layout.path('/var/lib/clientflow')
    if root.is_symlink() or not root.is_dir():
        raise RuntimeError('Pre-claim cleanup afviste usikker ClientFlow state-root')
    if {x.name for x in root.iterdir()} != {'release', 'install-coordinator'}:
        raise RuntimeError('Pre-claim cleanup afviste uventede state-filer')
    if install_coordinator.snapshot(root=_fresh_coordination_root(layout)) != {
        'schema_version': 1, 'owner': 'fresh_install', 'operation_id': install_id,
    }:
        raise RuntimeError('Pre-claim cleanup afviste fremmed eller manglende installationslås')
    release_root = layout.state_root
    if release_root.is_symlink() or not release_root.is_dir():
        raise RuntimeError('Pre-claim cleanup afviste usikker release-state')
    if {x.name for x in release_root.iterdir()} != {'install-state.json'}:
        raise RuntimeError('Pre-claim cleanup afviste uventede release-filer')
    etc = layout.path('/etc/clientflow')
    if etc.is_symlink():
        raise RuntimeError('Pre-claim cleanup afviste symlink i credentials')
    if etc.exists():
        shutil.rmtree(etc)
    shutil.rmtree(release_root)
    # The uncommitted local state is fully gone. Only now may the same owner
    # release the lock; leave the trusted empty coordinator directory intact.
    install_coordinator.release(
        owner='fresh_install', operation_id=install_id,
        root=_fresh_coordination_root(layout),
    )


def _prepare_claim_ca(layout: Layout, ca_file: Path | None, *, new_install: bool) -> str | None:
    target = layout.path("/etc/clientflow/tls/ca.pem")
    if ca_file is not None:
        source = ca_file.resolve()
        raw = _secure_regular_file(source, max_bytes=1024 * 1024, secret=False)
        if b"BEGIN CERTIFICATE" not in raw:
            raise RuntimeError("CA-filen indeholder ikke et PEM-certifikat")
        if target.exists() or target.is_symlink():
            existing = _secure_regular_file(target, max_bytes=1024 * 1024, secret=False)
            if new_install:
                raise RuntimeError("Fresh install CA-target opstod efter clean-state preflight")
            if existing != raw:
                raise RuntimeError("Resume kræver samme gemte CA-fil som den oprindelige installation")
        atomic_write_bytes(target, raw, mode=0o644)
        return "/etc/clientflow/tls/ca.pem"
    if not target.exists() and not target.is_symlink():
        return None
    raw = _secure_regular_file(target, max_bytes=1024 * 1024, secret=False)
    if b"BEGIN CERTIFICATE" not in raw:
        raise RuntimeError("Den gemte CA-fil indeholder ikke et PEM-certifikat")
    return "/etc/clientflow/tls/ca.pem"


def _secure_regular_file(path: Path, *, max_bytes: int = 1024 * 1024, secret: bool = True) -> bytes:
    try:
        metadata = path.lstat()
    except FileNotFoundError as exc:
        raise RuntimeError(f"Påkrævet installationsfil mangler: {path}") from exc
    if path.is_symlink() or not stat.S_ISREG(metadata.st_mode):
        raise RuntimeError(f"Installationsfil er ikke en almindelig fil: {path}")
    forbidden = 0o077 if secret else 0o022
    if metadata.st_mode & forbidden:
        raise RuntimeError(f"Installationsfil har for brede rettigheder: {path}")
    if metadata.st_size <= 0 or metadata.st_size > max_bytes:
        raise RuntimeError(f"Installationsfil har ugyldig størrelse: {path}")
    return path.read_bytes()


def _secure_json(path: Path, *, secret: bool = True) -> dict:
    raw = _secure_regular_file(path, secret=secret)
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Installationsfil er ikke gyldig JSON: {path}") from exc
    if not isinstance(value, dict):
        raise RuntimeError(f"Installationsfil skal være et JSON-objekt: {path}")
    return value


def _validate_kiosk_user(name: str, layout: Layout, *, require_existing: bool = True) -> str:
    if name != KIOSK_USER:
        raise RuntimeError(f"Fresh install kræver canonical kiosk-user {KIOSK_USER}")
    if layout.root == Path("/") and require_existing:
        try:
            account = pwd.getpwnam(name)
        except KeyError as exc:
            raise RuntimeError("Canonical kiosk-user findes ikke på systemet") from exc
        if account.pw_uid < 1000 or account.pw_uid == 0:
            raise RuntimeError("kiosk-user skal være en normal interaktiv ikke-systembruger")
    return name


def _all_credentials_present(layout: Layout) -> bool:
    etc = layout.path("/etc/clientflow")
    try:
        identity = _secure_json(etc / "identity.json")
        client_id = int(identity["client_id"])
        terminal_credential_id = str(uuid.UUID(str(identity["terminal_credential_id"])))
        kiosk_user = _validate_kiosk_user(str(identity["kiosk_user"]), layout)
        credential_ids: set[str] = set()
        for domain in DOMAIN_NAMES:
            row = _secure_json(etc / "credentials" / f"{domain}.json")
            if row.get("schema_version") != 1 or row.get("domain") != domain or int(row.get("client_id", 0)) != client_id:
                raise RuntimeError(f"Credentialkontrakten er ugyldig for {domain}")
            credential_id = str(uuid.UUID(str(row["credential_id"])))
            if credential_id in credential_ids:
                raise RuntimeError("Credential-ID'er skal være unikke")
            credential_ids.add(credential_id)
            secret = str(row.get("client_secret") or "")
            if not secret.startswith(f"cf_{domain}_") or len(secret) < 40:
                raise RuntimeError(f"Credential-secret er ugyldig for {domain}")
        terminal_row = _secure_json(etc / "credentials/terminal.json")
        if terminal_credential_id != str(terminal_row["credential_id"]):
            raise RuntimeError("Identity matcher ikke terminalcredential")
        root_grant = _secure_json(etc / "root-terminal/root-grant.json")
        if root_grant.get("schema_version") != 1 or not root_grant.get("verification_key_b64"):
            raise RuntimeError("Root-grant-konfiguration er ugyldig")
        _secure_regular_file(etc / "system-private-key.pem")
        _secure_regular_file(etc / "system-public-key.pem", secret=False)
        update_private_key = etc / "update/private-key.pem"
        _secure_regular_file(update_private_key)
        update_credential = _secure_json(etc / "update/credential.json")
        update_tls_ca = _secure_regular_file(etc / "update/tls-ca.pem")
        if (
            update_credential.get("schema_version") != 1
            or int(update_credential.get("client_id", 0)) != client_id
            or update_credential.get("algorithm") != "Ed25519"
            or not update_credential.get("credential_id")
            or not update_credential.get("key_id")
            or not update_credential.get("token_audience")
            or not update_credential.get("access_token_issuer")
            or not update_credential.get("access_token_audience")
        ):
            raise RuntimeError("Update-auth credentialkontrakten er ugyldig")
        _update_public_pem, local_update_key_id, _update_jwk, _update_jkt = update_public_material(update_private_key)
        if local_update_key_id != str(update_credential.get("key_id")):
            raise RuntimeError("Update-auth credential matcher ikke lokal private key")
        if update_credential.get("tls_ca_file") and b"BEGIN CERTIFICATE" not in update_tls_ca:
            raise RuntimeError("Update-auth custom CA credential er ugyldig")
        _secure_json(etc / "livestream.json")
        remote_desktop = _secure_json(etc / "remote-desktop.json")
        if remote_desktop != {
            "schema_version": 1,
            "capture_backend": "mutter-pipewire",
            "kiosk_user": kiosk_user,
        }:
            raise RuntimeError("Remote Desktop fresh-install konfiguration er ugyldig")
    except (KeyError, TypeError, ValueError, RuntimeError):
        return False
    return True


def _copy_install_configuration(
    layout: Layout,
    release_id: str,
    *,
    ca_file: Path | None,
    kiosk_user: str,
) -> str | None:
    etc = layout.path("/etc/clientflow")
    release_root = layout.releases / release_id
    livestream_destination = etc / "livestream.json"
    if not livestream_destination.exists():
        livestream_source = release_root / "client-runtime/config-examples/livestream.json"
        _secure_regular_file(livestream_source, secret=False)
        atomic_write_bytes(livestream_destination, livestream_source.read_bytes(), mode=0o600)

    remote_source = release_root / "client-runtime/config-examples/remote-desktop.json"
    remote_template = _secure_json(remote_source, secret=False)
    expected_remote = {
        "schema_version": 1,
        "capture_backend": "mutter-pipewire",
        "kiosk_user": kiosk_user,
    }
    if remote_template != {"schema_version": 1, "capture_backend": "mutter-pipewire"}:
        raise RuntimeError("Releasepayloadens Remote Desktop template er ikke generic Wayland/Mutter")
    remote_destination = etc / "remote-desktop.json"
    if remote_destination.exists() or remote_destination.is_symlink():
        if _secure_json(remote_destination) != expected_remote:
            raise RuntimeError("Resume kræver samme materialiserede Remote Desktop-konfiguration")
    else:
        atomic_write_json(remote_destination, expected_remote, mode=0o600)
    target = etc / "tls/ca.pem"
    if ca_file is None:
        if not target.exists() and not target.is_symlink():
            return None
        raw = _secure_regular_file(target, max_bytes=1024 * 1024, secret=False)
        if b"BEGIN CERTIFICATE" not in raw:
            raise RuntimeError("Den gemte CA-fil indeholder ikke et PEM-certifikat")
        return "/etc/clientflow/tls/ca.pem"
    source = ca_file.resolve()
    raw = _secure_regular_file(source, max_bytes=1024 * 1024, secret=False)
    if b"BEGIN CERTIFICATE" not in raw:
        raise RuntimeError("CA-filen indeholder ikke et PEM-certifikat")
    atomic_write_bytes(target, raw, mode=0o644)
    return "/etc/clientflow/tls/ca.pem"


def _persist_updater_tls_ca(layout: Layout, stored_ca_path: str | None) -> None:
    destination = layout.path("/etc/clientflow/update/tls-ca.pem")
    if stored_ca_path:
        raw = _secure_regular_file(layout.path(stored_ca_path), max_bytes=1024 * 1024, secret=False)
        if b"BEGIN CERTIFICATE" not in raw:
            raise RuntimeError("Updaterens custom CA indeholder ikke et PEM-certifikat")
    else:
        raw = b"# ClientFlow updater uses the system trust store.\n"
    atomic_write_bytes(destination, raw, mode=0o600)


def _validate_stable_updater_install(layout: Layout, release_id: str) -> None:
    source = layout.releases / release_id / "release/updater/clientflow-updater.pyz"
    installed = layout.stable_updater_pyz
    try:
        source_meta = source.lstat()
        installed_meta = installed.lstat()
    except FileNotFoundError as exc:
        raise RuntimeError("Stable updater-host mangler efter installation") from exc
    if (
        source.is_symlink()
        or installed.is_symlink()
        or not stat.S_ISREG(source_meta.st_mode)
        or not stat.S_ISREG(installed_meta.st_mode)
    ):
        raise RuntimeError("Stable updater-host er ikke en almindelig fil")
    if stat.S_IMODE(installed_meta.st_mode) != 0o555:
        raise RuntimeError("Stable updater-host har forkert filmode")
    source_size, source_sha256 = sha256_file(source)
    installed_size, installed_sha256 = sha256_file(installed)
    if (source_size, source_sha256) != (installed_size, installed_sha256):
        raise RuntimeError("Stable updater-host matcher ikke staged release")
    if layout.root == Path("/"):
        if installed_meta.st_uid != 0 or installed_meta.st_gid != 0:
            raise RuntimeError("Stable updater-host er ikke root-owned")
        try:
            account = pwd.getpwnam("clientflow-updater")
        except KeyError as exc:
            raise RuntimeError("clientflow-updater systembruger mangler") from exc
        if account.pw_uid == 0:
            raise RuntimeError("clientflow-updater må ikke være root")
        _validate_pending_updater_timer_state()


def _validate_pending_updater_timer_state() -> None:
    enabled = subprocess.run(
        ["/usr/bin/systemctl", "is-enabled", "clientflow-updater.timer"],
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    active = subprocess.run(
        ["/usr/bin/systemctl", "is-active", "clientflow-updater.timer"],
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    enabled_state = enabled.stdout.strip()
    active_state = active.stdout.strip()
    if enabled_state != "disabled" or active_state != "inactive":
        raise RuntimeError(
            "Stable updater-timer skal være disabled og inactive før backend-godkendt first activation"
        )


def _prove_backend_client_approved(layout: Layout) -> None:
    credential = _secure_json(layout.path("/etc/clientflow/credentials/status.json"))
    if credential.get("schema_version") != 1 or credential.get("domain") != "status":
        raise RuntimeError("Status credential kan ikke bruges som backend approval-proof")
    ca_file = None
    stored_ca = str(credential.get("tls_ca_file") or "").strip()
    if stored_ca:
        if not stored_ca.startswith("/"):
            raise RuntimeError("Status credential har ugyldig CA-path")
        ca_file = layout.path(stored_ca)
        raw = _secure_regular_file(ca_file, max_bytes=1024 * 1024, secret=False)
        if b"BEGIN CERTIFICATE" not in raw:
            raise RuntimeError("Status credential CA er ugyldig")
    prove_client_approval(
        backend_url=str(credential.get("backend_url") or ""),
        client_id=int(credential.get("client_id") or 0),
        credential_id=str(credential.get("credential_id") or ""),
        client_secret=str(credential.get("client_secret") or ""),
        token_issuer=str(credential.get("token_issuer") or ""),
        ca_file=ca_file,
    )


def _repair_updater_config(layout: Layout) -> UpdaterConfig:
    credential_path = layout.path("/etc/clientflow/update/credential.json")
    private_key_path = layout.path("/etc/clientflow/update/private-key.pem")
    credential = _secure_json(credential_path)
    ca_override = None
    raw_ca = str(credential.get("tls_ca_file") or "").strip()
    if raw_ca:
        if not raw_ca.startswith("/"):
            raise RuntimeError("Update credential har ugyldig CA-path")
        ca_override = layout.path(raw_ca)
    return UpdaterConfig.from_paths(
        credential_file=credential_path,
        private_key=private_key_path,
        state_root=layout.path("/var/lib/clientflow/updater"),
        ca_file_override=ca_override,
    )


def _pre_first_activation_repair_baseline(layout: Layout) -> dict[str, object]:
    state_path = _install_state_path(layout)
    install_state = load_secure_json(state_path)
    if install_state.get("schema_version") != INSTALL_STATE_SCHEMA:
        raise RuntimeError("Install-state schema er ugyldig for pre-first-activation repair")
    if install_state.get("status") != "pending_manual_activation":
        raise RuntimeError("Pre-first-activation repair kræver pending_manual_activation")
    binding = _state_fresh_install_binding(install_state)
    release_state = status(layout)
    if release_state.get("active_release_id") is not None or release_state.get("active_symlink_release_id") is not None:
        raise RuntimeError("Pre-first-activation repair kræver en klient uden aktiv release")
    if release_state.get("activation_intent") is not None:
        raise RuntimeError("Pre-first-activation repair er blokeret af en uafsluttet activation-intent")
    original_release_id = str(binding.get("release_id") or "")
    if release_state.get("staged_release_id") != original_release_id:
        raise RuntimeError("Pending staged release matcher ikke den oprindelige fresh-install claim-binding")
    record = (release_state.get("installed") or {}).get(original_release_id)
    if not isinstance(record, dict):
        raise RuntimeError("Oprindelig fresh-install release mangler fra local release-state")
    expected = {
        "release_sequence": int(binding["release_sequence"]),
        "bundle_sha256": str(binding["bundle_sha256"]),
        "bundle_size": int(binding["bundle_size"]),
        "release_approval_reference": str(binding["release_approval_reference"]),
        "release_candidate_sha256": str(binding["release_candidate_sha256"]),
        "source_commit": str(binding["source_commit"]),
    }
    for key, value in expected.items():
        if record.get(key) != value:
            raise RuntimeError(f"Local staged baseline matcher ikke fresh-install binding: {key}")
    return {"install_state": install_state, "binding": binding}


def _repair_activate(
    release_id: str,
    *,
    expected_release_approval_reference: str,
    layout: Layout,
) -> dict:
    return activate_release(
        release_id,
        expected_release_approval_reference=expected_release_approval_reference,
        layout=layout,
        first_activation_authorizer=_prove_backend_client_approved,
    )


def _run_pre_first_activation_repair(layout: Layout) -> dict[str, object]:
    baseline = _pre_first_activation_repair_baseline(layout)
    binding = baseline["binding"]
    config = _repair_updater_config(layout)
    updater = StableUpdaterClient(config)
    updater_result = updater.run_once()
    snapshot = updater.state.snapshot
    if snapshot is None:
        raise RuntimeError("Backend har ingen aktiv pre-first-activation repair deployment")
    if snapshot.target_release_sequence <= int(binding["release_sequence"]):
        raise RuntimeError("Repair deployment er ikke strengt nyere end fresh-install baseline")
    if snapshot.target_release_id == str(binding["release_id"]):
        raise RuntimeError("Repair deployment må ikke genbruge den oprindelige fresh-install release")
    if str(updater_result.get("status") or "") not in {"verified", "staged"}:
        raise RuntimeError("Repair artifact nåede ikke verified/staged boundary")

    controller = UpdateController(
        config,
        source_state_root=config.state_root,
        controller_state_root=layout.path("/var/lib/clientflow/update-controller"),
        layout=layout,
        activate_func=_repair_activate,
    )
    result = controller.run_once()
    if str(result.get("status") or "") != "succeeded":
        raise RuntimeError("Pre-first-activation repair nåede ikke healthy succeeded state")
    _finalize_install_state_after_activation(layout, snapshot.target_release_id)
    return {
        "status": "repaired_and_activated",
        "from_release_id": binding["release_id"],
        "release_id": snapshot.target_release_id,
        "deployment_id": snapshot.deployment_id,
    }


def _validate_inactive_install(layout: Layout, release_id: str) -> None:
    state = status(layout)
    if release_id not in state.get("installed", {}):
        raise RuntimeError("Staged release mangler efter installation")
    if layout.active.exists() or layout.active.is_symlink():
        raise RuntimeError("Fresh install må ikke have active-symlink før manuel aktivering")
    if not _all_credentials_present(layout):
        raise RuntimeError("Fresh install mangler credentials eller identity")
    _validate_stable_updater_install(layout, release_id)
    if layout.root == Path("/"):
        active = subprocess.run(
            ["/usr/bin/systemctl", "is-active", "--quiet", "clientflow.target"],
            check=False,
        )
        if active.returncode == 0:
            raise RuntimeError("clientflow.target må ikke være aktiv før manuel godkendelse")


def _verify_expected_bundle_identity(bundle: Path, expected_sha256: str) -> tuple[int, str]:
    expected = str(expected_sha256 or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise RuntimeError("expected_bundle_sha256 skal være præcis SHA-256")
    try:
        size, actual = sha256_file(bundle, max_bytes=MAX_BUNDLE_BYTES)
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"Releasebundlen kunne ikke hashes sikkert: {exc}") from exc
    if actual != expected:
        raise RuntimeError("Releasebundlens SHA-256 matcher ikke den eksplicit forventede hash")
    return size, actual


def _verify_expected_bundle_hash(bundle: Path, expected_sha256: str) -> str:
    return _verify_expected_bundle_identity(bundle, expected_sha256)[1]


def _fresh_install_binding(manifest: dict, *, bundle_size: int, bundle_sha256: str) -> dict:
    approval = manifest.get("release_approval") or {}
    source = manifest.get("source") or {}
    return validate_fresh_install_binding(
        {
            "release_id": manifest.get("release_id"),
            "version": manifest.get("version"),
            "release_sequence": manifest.get("release_sequence"),
            "bundle_sha256": bundle_sha256,
            "bundle_size": bundle_size,
            "release_approval_reference": approval.get("reference"),
            "release_candidate_sha256": approval.get("candidate_sha256"),
            "source_commit": source.get("commit"),
        }
    )


def _state_fresh_install_binding(install_state: dict) -> dict:
    try:
        binding = install_state["fresh_install_binding"]
    except KeyError as exc:
        raise RuntimeError(
            "Uafsluttet installation mangler canonical fresh-install release-binding"
        ) from exc
    try:
        return validate_fresh_install_binding(binding)
    except Exception as exc:
        raise RuntimeError("Uafsluttet installation har ugyldig fresh-install release-binding") from exc


MAX_FRESH_INSTALL_AUTHORITY_STDIN_BYTES = 64 * 1024


def _fresh_install_authorities(args: argparse.Namespace) -> tuple[str | None, str | None]:
    """Read one-time fresh-install authorities without putting secrets in argv.

    A brand-new install uses exactly two newline-delimited values on stdin:
    enrollment code, then signed fresh-install authorization. Receipt resume
    omits the flag and therefore consumes no stdin and requires no one-time
    authority.
    """
    if not bool(getattr(args, "fresh_install_authority_stdin", False)):
        # Programmatic callers may provide authorities directly; the canonical
        # CLI parser deliberately exposes no secret-bearing argv options.
        return (
            getattr(args, "enrollment_code", None),
            getattr(args, "fresh_install_authorization", None),
        )
    raw = sys.stdin.buffer.read(MAX_FRESH_INSTALL_AUTHORITY_STDIN_BYTES + 1)
    if len(raw) > MAX_FRESH_INSTALL_AUTHORITY_STDIN_BYTES:
        raise RuntimeError("Fresh-install authority input er for stor")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise RuntimeError("Fresh-install authority input er ikke UTF-8") from exc
    lines = text.splitlines()
    if len(lines) != 2:
        raise RuntimeError("Fresh-install authority input skal indeholde præcis to linjer")
    enrollment_code, fresh_install_authorization = (line.strip() for line in lines)
    if not enrollment_code:
        raise RuntimeError("Ny fresh install kræver en one-time enrollment code")
    if not fresh_install_authorization:
        raise RuntimeError("Ny fresh install kræver fresh-install authorization")
    return enrollment_code, fresh_install_authorization


def _pending_manual_activation_state(
    install_state: dict,
    *,
    binding: dict,
    install_id: str,
    backend_url: str,
    kiosk_user: str,
    client_name: str,
    locality: str | None,
    bootstrap_network_connection: dict[str, object] | None,
) -> dict:
    """Build durable pre-activation state without losing bootstrap identity/network ownership."""
    return {
        "schema_version": INSTALL_STATE_SCHEMA,
        "fresh_install_binding": binding,
        "install_id": install_id,
        "backend_url": backend_url,
        "kiosk_user": kiosk_user,
        "client_name": client_name,
        "locality": locality,
        # Preserve the exact pre-ClientFlow Ubuntu identity through the pending
        # activation boundary. Healthy first activation is the only point where
        # cleanup_bootstrap_user() is allowed to consume and clear this marker.
        "bootstrap_user": install_state.get("bootstrap_user"),
        # Only an explicitly marked, active NetworkManager profile is owned by
        # ClientFlow bootstrap cleanup. Unmarked host/customer profiles are
        # never enumerated or deleted.
        "bootstrap_network_connection": bootstrap_network_connection,
        # Preserve only the non-secret host-readiness evidence needed by the
        # post-reboot approval-readiness publisher.  Dropping these fields at
        # the durable pending boundary makes a correctly rebooted client
        # permanently unable to prove that it crossed the preclaim boot and
        # completed the conservative Ubuntu package-health gate.
        "preclaim_boot_id": install_state.get("preclaim_boot_id"),
        "preclaim_host_readiness": install_state.get("preclaim_host_readiness"),
        "status": "pending_manual_activation",
    }


def install_fresh(args: argparse.Namespace) -> dict:
    layout = _layout(args.root)
    _require_root(layout)
    kiosk_user = _validate_kiosk_user(args.kiosk_user, layout, require_existing=False)
    backend_url = validate_backend_url(args.backend_url)
    bundle_size, approved_bundle_sha256 = _verify_expected_bundle_identity(
        args.bundle, args.expected_bundle_sha256
    )
    manifest, _bundle_size, _bundle_sha256 = verify_bundle(
        args.bundle, require_deployable=True, required_install_mode=INSTALL_MODE_FRESH
    )
    binding = _fresh_install_binding(
        manifest,
        bundle_size=bundle_size,
        bundle_sha256=approved_bundle_sha256,
    )
    release_id = str(binding["release_id"])
    state_path = _install_state_path(layout)
    new_install = not state_path.exists()
    install_state: dict | None = None
    stored_bootstrap_network = None

    # Name/locality are explicit fresh-install lifecycle data. They are
    # validated before enrollment authorities are read and become immutable
    # across crash/resume for the same consuming transaction.
    if new_install:
        client_name = normalize_client_name(getattr(args, "name", None))
        locality = normalize_locality(getattr(args, "locality", None))
        requested_bootstrap_uuid = normalize_connection_uuid(
            getattr(args, "bootstrap_network_connection_uuid", None)
        )
    else:
        install_state = load_secure_json(state_path)
        if install_state.get("schema_version") != INSTALL_STATE_SCHEMA:
            raise RuntimeError(
                "Uafsluttet ClientFlow-installation bruger et ældre ubundet install-state schema; "
                "den kan ikke resumes sikkert af denne installer"
            )
        state_binding = _state_fresh_install_binding(install_state)
        if state_binding != binding:
            raise RuntimeError("Resume kræver præcis samme godkendte fresh-install release-binding")
        if install_state.get("backend_url") != backend_url or install_state.get("kiosk_user") != kiosk_user:
            raise RuntimeError("Resume kræver samme backend_url og kiosk-user som den oprindelige installation")
        client_name = normalize_client_name(install_state.get("client_name"))
        supplied_name = getattr(args, "name", None)
        if supplied_name is not None and normalize_client_name(supplied_name) != client_name:
            raise RuntimeError("Resume kræver samme eksplicitte klientnavn som den oprindelige installation")
        locality = normalize_locality(install_state.get("locality"))
        supplied_locality = getattr(args, "locality", None)
        if supplied_locality is not None and normalize_locality(supplied_locality) != locality:
            raise RuntimeError("Resume kræver samme lokation som den oprindelige installation")
        stored_bootstrap_network = install_state.get("bootstrap_network_connection")
        stored_uuid = None
        if isinstance(stored_bootstrap_network, dict):
            stored_uuid = normalize_connection_uuid(str(stored_bootstrap_network.get("uuid") or ""))
        supplied_uuid = normalize_connection_uuid(
            getattr(args, "bootstrap_network_connection_uuid", None)
        )
        if supplied_uuid is not None and supplied_uuid != stored_uuid:
            raise RuntimeError(
                "Resume kræver samme markerede bootstrap NetworkManager-forbindelse"
            )
        requested_bootstrap_uuid = stored_uuid

    factory_handoff = _factory_handoff_state(
        getattr(args, "factory_state", None),
        client_name=client_name,
        layout=layout,
    )
    if not new_install:
        # Reject post-activation resumes BEFORE the preclaim apt upgrade.
        # A second check below still protects the later updater mutation.
        # The read-only status does not change another operation's lock.
        assert install_state is not None
        early_release_state = status(layout)
        if (early_release_state.get('active_release_id') is not None
                or early_release_state.get('active_symlink_release_id') is not None
                or early_release_state.get('activation_intent') is not None):
            raise RuntimeError(
                'Fresh install resume afviste en allerede aktiveret eller igangværende activation; '
                'brug den canonical activation/update-recovery i stedet'
            )
        # Resume must re-claim the SAME install-id before touching host state.
        # A missing old journal can be reconstituted from the durable exact
        # install-state; a different update owner or corrupt journal is STOP.
        install_coordinator.claim(
            owner='fresh_install', operation_id=str(install_state.get('install_id') or ''),
            root=_fresh_coordination_root(layout),
        )

    # Host prerequisites and network/backend reachability are proven before
    # one-time enrollment authorities are read. The network preflight is
    # read-only except for the separately completed host prerequisite repair.
    bootstrap_network_connection = stored_bootstrap_network
    preclaim_host_readiness: dict[str, object] | None = None
    preclaim_boot_id: str | None = None
    if layout.root == Path("/"):
        print("[INSTALL] Preclaim host-readiness...", flush=True)
        # Preclaim may reinstall apt and upgrade Ubuntu BEFORE CF authorities
        # are consumed. It therefore needs the SAME root-owned cross-plane
        # coordination as release/OS/firmware updates. A rejected or crashed
        # apt transaction retains the lock until an exact-bundle retry proves
        # healthy host readiness; no implicit age-based unlock is possible.
        with install_coordinator.preclaim_host_guard(
            expected_bundle_sha256=approved_bundle_sha256,
            root=_fresh_coordination_root(layout),
            existing_install_id=(str(install_state['install_id']) if not new_install else None),
        ):
            preclaim_host_readiness = ensure_preclaim_host_readiness(
                args.bundle,
                expected_bundle_sha256=approved_bundle_sha256,
            )
        try:
            preclaim_boot_id = Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
        except OSError as exc:
            raise RuntimeError("Fresh install kan ikke læse kernel boot-id før reboot") from exc
        if not re.fullmatch(r"[0-9a-f-]{36}", preclaim_boot_id):
            raise RuntimeError("Fresh install modtog ugyldigt kernel boot-id før reboot")
        print("[INSTALL] Kontrollerer netværk og ClientFlow-backend...", flush=True)
        network_preflight = ensure_preclaim_network_readiness(
            backend_url,
            ca_file=getattr(args, "ca_file", None),
            bootstrap_connection_uuid=requested_bootstrap_uuid,
        )
        current_marker = network_preflight.get("bootstrap_connection")
        if stored_bootstrap_network is not None and current_marker != stored_bootstrap_network:
            raise RuntimeError(
                "Resume bootstrap NetworkManager-profil matcher ikke den oprindeligt markerede profil"
            )
        bootstrap_network_connection = current_marker
        print("[OK] Netværk og backend-readiness er verificeret.", flush=True)

    enrollment_code, fresh_install_authorization = _fresh_install_authorities(args)

    if not new_install:
        assert install_state is not None
        if layout.root == Path("/") and preclaim_host_readiness is not None and preclaim_boot_id is not None:
            install_state["preclaim_host_readiness"] = preclaim_host_readiness
            install_state.setdefault("preclaim_boot_id", preclaim_boot_id)
            atomic_write_json(state_path, install_state, mode=0o600)
        # Fresh-install resume owns only the pre-activation lifecycle.  The
        # durable release transaction + active symlink become authoritative as
        # soon as local activation starts.  Reject that state before
        # install_stable_updater_host() can touch the updater timer or any other
        # managed host state.
        release_state = status(layout)
        if (
            release_state.get("active_release_id") is not None
            or release_state.get("active_symlink_release_id") is not None
            or release_state.get("activation_intent") is not None
        ):
            raise RuntimeError(
                "Fresh install resume afviste en allerede aktiveret eller igangværende activation; "
                "brug den canonical activation/update-recovery i stedet"
            )

        if install_state.get("status") == "pending_manual_activation":
            install_stable_updater_host(release_id, layout=layout)
            _validate_inactive_install(layout, release_id)
            return {
                "status": "pending_manual_activation",
                "release_id": release_id,
                "next_command": f"clientflow-installer activate --release-id {release_id} --expected-release-approval-reference <release-approval-reference>",
                "automatic_reboot": False,
                "pre_activation_reboot_required": True,
                "reboot_reason": "establish_kiosk_wayland_session_before_manual_activation",
            }
    else:
        # A brand-new consuming transaction must have both one-time authorities
        # before any ClientFlow filesystem state is created. They are never
        # persisted locally; only the non-secret verified release binding and
        # explicit bootstrap identity/network ownership are retained.
        if not enrollment_code:
            raise RuntimeError("Ny fresh install kræver en one-time enrollment code via stdin")
        if not fresh_install_authorization:
            raise RuntimeError("Ny fresh install kræver fresh-install authorization via stdin")
        conflicts = _fresh_conflicts(layout, allow_factory_handoff=factory_handoff is not None)
        if conflicts:
            raise RuntimeError(
                "Fresh install afviste eksisterende ClientFlow-spor: " + ", ".join(conflicts)
                + ". Brug den separate eksplicitte wipe-procedure."
            )
        # After the clean-machine conflict check, acquire cross-plane ownership
        # BEFORE creating the local durable install state. Do not release on
        # ambiguous exceptions; recovery must re-prove the same operation-id.
        first_install_id = str(uuid.uuid4())
        install_coordinator.claim(
            owner='fresh_install', operation_id=first_install_id,
            root=_fresh_coordination_root(layout),
        )
        ensure_real_directory(layout.state_root, mode=0o700)
        seed = secrets.token_bytes(32)
        install_state = {
            "schema_version": INSTALL_STATE_SCHEMA,
            "fresh_install_binding": binding,
            "install_id": first_install_id,
            "credential_seed_b64": base64.urlsafe_b64encode(seed).rstrip(b"=").decode("ascii"),
            "backend_url": backend_url,
            "kiosk_user": kiosk_user,
            "client_name": client_name,
            "locality": locality,
            "bootstrap_network_connection": bootstrap_network_connection,
            "preclaim_boot_id": preclaim_boot_id,
            "preclaim_host_readiness": preclaim_host_readiness,
            # Exact pre-ClientFlow Ubuntu user.  This is lifecycle metadata, not
            # a credential, and is removed only after healthy first activation.
            "bootstrap_user": (
                str(factory_handoff.get("operator_user"))
                if factory_handoff is not None
                else (detect_bootstrap_user() if layout.root == Path("/") else None)
            ),
            "status": "initialized",
        }
        atomic_write_json(state_path, install_state, mode=0o600)

    seed_text = str(install_state["credential_seed_b64"])
    seed = base64.urlsafe_b64decode(seed_text + "=" * (-len(seed_text) % 4))
    install_id = str(install_state["install_id"])
    etc_root = layout.path("/etc/clientflow")

    # Only minimal crash-resume material may exist before the consuming claim:
    # install-id/seed, optional pinned CA, and the exact system/update key pair
    # whose public material is committed by the receipt. Staged release files,
    # managed definitions, sysusers and tmpfiles are deliberately deferred until
    # after the backend trust gate succeeds.
    try:
        ensure_real_directory(etc_root, mode=0o750)
        stored_ca_path = _prepare_claim_ca(layout, args.ca_file, new_install=new_install)
        request_ca_file = layout.path(stored_ca_path) if stored_ca_path else None

        private_key = etc_root / "system-private-key.pem"
        if not private_key.exists():
            public_key_pem, _key_id = generate_system_key(private_key)
            atomic_write_bytes(etc_root / "system-public-key.pem", public_key_pem.encode("ascii"), mode=0o644)
        else:
            public_key_pem = (etc_root / "system-public-key.pem").read_text(encoding="ascii")

        update_private_key = etc_root / "update/private-key.pem"
        if not update_private_key.exists():
            update_public_key_pem, _update_key_id, _update_jwk, _update_jkt = generate_update_key(update_private_key)
        else:
            update_public_key_pem, _update_key_id, _update_jwk, _update_jkt = update_public_material(update_private_key)
    except Exception:
        if new_install:
            _cleanup_new_install_preclaim_state(layout, install_id=install_id)
        raise

    if not _all_credentials_present(layout):
        print("[INSTALL] Sender consuming backend claim for exact approved release...", flush=True)
        try:
            response = claim(
                backend_url=backend_url,
                enrollment_code=enrollment_code,
                fresh_install_authorization=fresh_install_authorization,
                fresh_install_binding=binding,
                install_id=install_id,
                seed=seed,
                public_key_pem=public_key_pem,
                update_auth_public_key_pem=update_public_key_pem,
                name=client_name,
                locality=locality,
                ca_file=request_ca_file,
            )
        except EnrollmentHTTPError as exc:
            # A definite 4xx response from the first claim is a fail-closed,
            # pre-commit rejection. Restore the original clean-machine state so
            # an authorization/release mismatch cannot strand partial local state.
            # 5xx/transport/invalid-response failures remain resumable because
            # the backend may already have committed the receipt.
            if new_install and 400 <= exc.status_code < 500:
                _cleanup_new_install_preclaim_state(layout, install_id=install_id)
                raise FirstClaimRejected(exc.status_code, exc.detail) from exc
            raise

        print("[OK] Backend claim er accepteret.", flush=True)
        print(f"[INSTALL] Stager exact release {release_id}...", flush=True)
        stage_bundle(
            args.bundle,
            release_id=release_id,
            expected_bundle_sha256=approved_bundle_sha256,
            install_mode=INSTALL_MODE_FRESH,
            layout=layout,
        )
        print("[OK] Exact release er verificeret og staged inaktivt.", flush=True)
        # Human accounts may already be factory-provisioned before customer handoff.
        # In that canonical V2 path the root-owned factory-state plus the exact
        # account contract is revalidated fail-closed; the customer is never
        # prompted to define cfadmin. Direct non-factory installs retain the
        # existing post-claim provisioning path for compatibility.
        if layout.root == Path("/"):
            if factory_handoff is not None:
                validate_human_accounts()
            else:
                provision_human_accounts(prompt_admin_password=True)
        kiosk_user = _validate_kiosk_user(KIOSK_USER, layout)
        print("[INSTALL] Installerer systemd-/runtime-definitioner uden at starte runtime...", flush=True)
        install_staged_definitions(release_id, layout=layout, kiosk_user=kiosk_user, client_id=int(response["client_id"]))
        stored_ca_path = _copy_install_configuration(layout, release_id, ca_file=None, kiosk_user=kiosk_user)
        request_ca_file = layout.path(stored_ca_path) if stored_ca_path else None
        _persist_updater_tls_ca(layout, stored_ca_path)
        install_state["status"] = "staged_inactive"
        atomic_write_json(state_path, install_state, mode=0o600)

        print("[INSTALL] Gemmer backend-udstedte credentials sikkert lokalt...", flush=True)
        persist_enrollment(
            response,
            seed=seed,
            backend_url=backend_url,
            kiosk_user=kiosk_user,
            etc_root=etc_root,
            private_key=private_key,
            update_private_key=update_private_key,
            tls_ca_file=stored_ca_path,
        )
        install_state["status"] = "credentials_persisted"
        atomic_write_json(state_path, install_state, mode=0o600)
    else:
        # A resumed transaction with already-persisted credentials must already
        # have its exact release staged and definitions materialized. Validation
        # below fails closed if that durable post-claim state is incomplete.
        stored_ca_path = _copy_install_configuration(layout, release_id, ca_file=None, kiosk_user=kiosk_user)
        request_ca_file = layout.path(stored_ca_path) if stored_ca_path else None
        _persist_updater_tls_ca(layout, stored_ca_path)

    # A retry after persisting credentials has no in-memory claim response.
    # Bind the durable identity to the idempotent backend completion receipt
    # before publishing metadata, including resumes from older journals.
    client_id = _secure_json(etc_root / "identity.json").get("client_id")
    if type(client_id) is not int or client_id <= 0:
        raise RuntimeError("Fresh install mangler gyldig klientidentitet")
    if install_state.get("status") != "enrollment_completed" or "completed_client_id" not in install_state:
        print("[INSTALL] Afslutter consuming fresh-install transaction hos backend...", flush=True)
        receipt = complete(
            backend_url=backend_url,
            install_id=install_id,
            seed=seed,
            fresh_install_binding=binding,
            ca_file=request_ca_file,
        )
        if (
            receipt.get("ok") is not True
            or receipt.get("install_id") != install_id
            or type(receipt.get("client_id")) is not int
            or receipt["client_id"] != client_id
        ):
            raise RuntimeError("Enrollment-kvittering matcher ikke installationen")
        install_state["completed_client_id"] = client_id
        install_state["status"] = "enrollment_completed"
        atomic_write_json(state_path, install_state, mode=0o600)

    if type(install_state["completed_client_id"]) is not int or install_state["completed_client_id"] != client_id:
        raise RuntimeError("Gemt enrollment-kvittering matcher ikke installationen")
    install_stable_updater_host(release_id, layout=layout)
    _validate_inactive_install(layout, release_id)
    _write_public_client_metadata(
        layout,
        client_id=client_id,
        client_name=client_name,
        locality=locality,
    )
    final_state = _pending_manual_activation_state(
        install_state,
        binding=binding,
        install_id=install_id,
        backend_url=backend_url,
        kiosk_user=kiosk_user,
        client_name=client_name,
        locality=locality,
        bootstrap_network_connection=bootstrap_network_connection,
    )
    atomic_write_json(state_path, final_state, mode=0o600)
    print("[OK] Fresh install er staged som pending_manual_activation; ClientFlow-runtime er stadig inaktiv.", flush=True)
    return {
        "status": "pending_manual_activation",
        "release_id": release_id,
        "next_command": f"clientflow-installer activate --release-id {release_id} --expected-release-approval-reference <release-approval-reference>",
        "automatic_reboot": False,
        "pre_activation_reboot_required": True,
        "reboot_reason": "establish_kiosk_wayland_session_before_manual_activation",
    }

def _common_transaction_parser(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--root", help=argparse.SUPPRESS)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="ClientFlow trusted runtime-release installer")
    sub = parser.add_subparsers(dest="operation", required=True)
    verify = sub.add_parser("verify")
    verify.add_argument("--bundle", type=Path, required=True)
    verify.add_argument("--expected-bundle-sha256", required=True)
    install = sub.add_parser("install")
    install.add_argument("--bundle", type=Path, required=True)
    install.add_argument("--expected-bundle-sha256", required=True)
    install.add_argument("--backend-url", required=True)
    # A new consuming claim reads the two one-time authorities from stdin so
    # sudo/audit process argv never persists them. Receipt resume omits this
    # flag and therefore requires no consumed/expired one-time authority.
    install.add_argument("--fresh-install-authority-stdin", action="store_true")
    install.add_argument("--kiosk-user", default=KIOSK_USER, choices=[KIOSK_USER])
    install.add_argument("--name")
    install.add_argument("--locality")
    install.add_argument("--factory-state", type=Path, help=argparse.SUPPRESS)
    install.add_argument("--suppress-result-json", action="store_true", help=argparse.SUPPRESS)
    install.add_argument(
        "--bootstrap-network-connection-uuid",
        help="Explicit active NetworkManager WiFi/Ethernet profile owned by temporary ClientFlow bootstrap cleanup",
    )
    install.add_argument("--ca-file", type=Path)
    _common_transaction_parser(install)
    activate = sub.add_parser("activate")
    activate.add_argument("--release-id", required=True)
    activate.add_argument("--expected-release-approval-reference", required=True)
    _common_transaction_parser(activate)
    repair = sub.add_parser("repair-first-activation")
    _common_transaction_parser(repair)
    rollback = sub.add_parser("rollback")
    rollback.add_argument("--release-id")
    rollback.add_argument("--expected-release-approval-reference", required=True)
    rollback.add_argument("--reason", required=True)
    rollback.add_argument("--permit-file", type=Path)
    _common_transaction_parser(rollback)
    status_parser = sub.add_parser("status")
    _common_transaction_parser(status_parser)
    wipe_parser = sub.add_parser("wipe")
    wipe_parser.add_argument("--reason", required=True)
    wipe_parser.add_argument("--confirm", required=True)
    _common_transaction_parser(wipe_parser)
    return parser



def _finalize_install_state_after_activation(layout: Layout, release_id: str) -> None:
    state_path = _install_state_path(layout)
    if not state_path.exists():
        return
    install_state = load_secure_json(state_path)
    if install_state.get("schema_version") != INSTALL_STATE_SCHEMA:
        raise RuntimeError("Install-state kan ikke finaliseres efter activation")
    binding = _state_fresh_install_binding(install_state)
    original_release_id = str(binding.get("release_id") or "")
    release_state = status(layout)
    if release_state.get("active_release_id") != release_id or release_state.get("active_symlink_release_id") != release_id:
        raise RuntimeError("Install-state kan kun finaliseres efter durable healthy activation")
    if original_release_id != release_id:
        # A newer release may be the *first* active release only through the
        # explicit pre-first-activation repair flow. Preserve the immutable
        # original claim binding and allow a cleanup retry after that repaired
        # first activation has already been recorded locally.
        state_status = str(install_state.get("status") or "")
        repair_from = str(install_state.get("first_activation_repair_from_release_id") or "")
        if state_status == "pending_manual_activation":
            if release_state.get("previous_release_id") is not None:
                return
            record = (release_state.get("installed") or {}).get(release_id)
            if not isinstance(record, dict):
                raise RuntimeError("Repair target mangler i local release-state")
            if int(record.get("release_sequence") or 0) <= int(binding["release_sequence"]):
                raise RuntimeError("Repair first activation kræver en strengt nyere release sequence")
            install_state["first_activation_repair_from_release_id"] = original_release_id
        elif not (state_status == "activated" and repair_from == original_release_id):
            return

    bootstrap_user = install_state.get("bootstrap_user")
    if layout.root == Path("/"):
        cleanup_bootstrap_user(str(bootstrap_user) if bootstrap_user else None)

    bootstrap_network = install_state.get("bootstrap_network_connection")
    if bootstrap_network is not None and not isinstance(bootstrap_network, dict):
        raise RuntimeError("Install-state har ugyldig bootstrap NetworkManager marker")
    install_state["status"] = "activated"
    install_state["activated_release_id"] = release_id
    install_state["bootstrap_user"] = None
    install_state["bootstrap_network_cleanup_pending"] = bool(bootstrap_network)
    # credential_seed is needed only for enrollment crash/resume. Once first
    # activation is healthy, retaining it creates unnecessary long-lived state.
    install_state.pop("credential_seed_b64", None)
    # Persist truthful lifecycle state before optional network cleanup. If
    # deleting a deliberately temporary active profile drops connectivity, the
    # durable state still records that activation itself succeeded.
    atomic_write_json(state_path, install_state, mode=0o600)

    if layout.root == Path("/") and bootstrap_network:
        try:
            cleanup_bootstrap_connection(
                bootstrap_network if isinstance(bootstrap_network, dict) else None
            )
        except Exception:
            # Keep the exact marker for a same-release activation retry before
            # the controlled reboot. Never broaden cleanup to other profiles.
            install_state["bootstrap_network_cleanup_pending"] = True
            atomic_write_json(state_path, install_state, mode=0o600)
            raise
        install_state["bootstrap_network_connection"] = None
        install_state["bootstrap_network_cleanup_pending"] = False
        atomic_write_json(state_path, install_state, mode=0o600)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.operation == "verify":
        bundle_sha256 = _verify_expected_bundle_hash(args.bundle, args.expected_bundle_sha256)
        manifest, _bundle_size, _bundle_sha256 = verify_bundle(
            args.bundle, require_deployable=True, required_install_mode=INSTALL_MODE_FRESH
        )
        result = {
            "status": "verified",
            "release_id": manifest["release_id"],
            "bundle_sha256": bundle_sha256,
        }
    elif args.operation == "install":
        try:
            result = install_fresh(args)
        except FirstClaimRejected as exc:
            print(
                json.dumps(
                    {
                        "status": "first_claim_rejected",
                        "http_status": exc.status_code,
                        "detail": exc.detail,
                    },
                    ensure_ascii=False,
                    sort_keys=True,
                ),
                file=sys.stderr,
            )
            return FIRST_CLAIM_REJECTED_EXIT
    elif args.operation == "activate":
        layout = _layout(args.root)
        result = activate_release(
            args.release_id,
            expected_release_approval_reference=args.expected_release_approval_reference,
            layout=layout,
            first_activation_authorizer=_prove_backend_client_approved,
        )
        if result.get("status") in {"active", "already_active"}:
            _finalize_install_state_after_activation(layout, args.release_id)
    elif args.operation == "repair-first-activation":
        layout = _layout(args.root)
        _require_root(layout)
        result = _run_pre_first_activation_repair(layout)
    elif args.operation == "rollback":
        result = rollback_release(
            release_id=args.release_id,
            expected_release_approval_reference=args.expected_release_approval_reference,
            reason=args.reason,
            permit_file=args.permit_file,
            layout=_layout(args.root),
        )
    elif args.operation == "status":
        result = status(_layout(args.root))
    elif args.operation == "wipe":
        wipe(reason=args.reason, confirm=args.confirm, layout=_layout(args.root))
        result = {"status": "wiped"}
    else:  # pragma: no cover
        raise RuntimeError("Ukendt operation")
    if not (args.operation == "install" and getattr(args, "suppress_result_json", False)):
        print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def transaction_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ClientFlow root-owned release transaction")
    sub = parser.add_subparsers(dest="operation", required=True)
    stage = sub.add_parser("stage")
    stage.add_argument("--release-id", required=True)
    stage.add_argument("--bundle", type=Path, required=True)
    stage.add_argument("--expected-bundle-sha256", required=True)
    activate = sub.add_parser("activate")
    activate.add_argument("--release-id", required=True)
    activate.add_argument("--expected-release-approval-reference", required=True)
    sub.add_parser("repair-first-activation")
    rollback = sub.add_parser("rollback")
    rollback.add_argument("--release-id")
    rollback.add_argument("--expected-release-approval-reference", required=True)
    rollback.add_argument("--reason", required=True)
    rollback.add_argument("--permit-file", type=Path)
    report = sub.add_parser("report-rollback")
    report.add_argument("--permit-id", required=True)
    recover = sub.add_parser("recover-failed-update")
    recover.add_argument("--expected-failed-release-id", required=True)
    recover.add_argument("--expected-previous-release-id", required=True)
    recover.add_argument("--expected-release-approval-reference", required=True)
    sub.add_parser("promote-rollback-host")
    sub.add_parser("prepare-stable-system-runtime")
    stable_wire = sub.add_parser("configure-stable-system-runtime")
    stable_wire.add_argument("--release-id", required=True)
    stable_wire.add_argument("--expected-bundle-sha256", required=True)
    stable_wire.add_argument("--expected-previous", required=True)
    stable_wire.add_argument("--restore-legacy", action="store_true")
    stable_retire = sub.add_parser("retire-redundant-stable-system-runtime")
    stable_retire.add_argument("--release-id", required=True)
    stable_retire.add_argument("--selected-release-id", required=True)
    stable_retire.add_argument("--expected-bundle-sha256", required=True)
    stable_retire.add_argument("--selected-bundle-sha256", required=True)
    stable_retire.add_argument("--acceptance-reference", required=True)
    sub.add_parser("release-inventory")
    sub.add_parser("rotation-inventory")
    sub.add_parser("retention-run")
    sub.add_parser("retention-credential-prepare")
    sub.add_parser("retention-credential-install")
    sub.add_parser("retention-credential-remote")
    sub.add_parser("rollback-credential-remote")
    retention_preflight = sub.add_parser("retention-preflight")
    retention_preflight.add_argument("--legacy-bundle", action="append", default=[],
                                     metavar="RELEASE_ID=PATH")
    boot = sub.add_parser("baseline-boot-evidence")
    boot.add_argument("--expected-release-id", required=True)
    boot.add_argument("--expected-bundle-sha256", required=True)
    boot.add_argument("--previous-boot-id")
    sub.add_parser("status")
    args = parser.parse_args(argv)
    if args.operation == "stage":
        result = stage_bundle(
            args.bundle,
            release_id=args.release_id,
            expected_bundle_sha256=args.expected_bundle_sha256,
        )
    elif args.operation == "activate":
        result = activate_release(
            args.release_id,
            expected_release_approval_reference=args.expected_release_approval_reference,
        )
    elif args.operation == "repair-first-activation":
        layout = Layout()
        _require_root(layout)
        result = _run_pre_first_activation_repair(layout)
    elif args.operation == "rollback":
        result = rollback_release(
            release_id=args.release_id,
            expected_release_approval_reference=args.expected_release_approval_reference,
            reason=args.reason,
            permit_file=args.permit_file,
        )
    elif args.operation == "baseline-boot-evidence":
        _require_root(Layout())
        result = baseline_boot_evidence(expected_release_id=args.expected_release_id,
                                        expected_bundle_sha256=args.expected_bundle_sha256,
                                        previous_boot_id=args.previous_boot_id)
    elif args.operation == "rotation-inventory":
        _require_root(Layout())
        from .local_retention import rotation_inventory
        result = rotation_inventory()
    elif args.operation == "release-inventory":
        _require_root(Layout())
        result = release_inventory()
    elif args.operation == "retention-run":
        layout = Layout()
        _require_root(layout)
        from .retention_controller import run_once
        from .update_controller import ControllerLock
        from .updater_transport import UpdaterTransport
        config = UpdaterConfig.from_environment()
        with ControllerLock(layout.path("/var/lib/clientflow/update-controller")):
            result = run_once(UpdaterTransport(config), config, layout=layout, start=True)
    elif args.operation in {"retention-credential-remote", "rollback-credential-remote"}:
        layout = Layout()
        _require_root(layout)
        from . import retention_credential_recovery
        from .update_controller import ControllerLock
        raw = sys.stdin.buffer.read(8193)
        if len(raw) > 8192:
            raise RuntimeError("Remote retention recovery request too large")
        with ControllerLock(layout.path("/var/lib/clientflow/update-controller")):
            operation_kind = "rollback" if args.operation == "rollback-credential-remote" else "retention"
            result = retention_credential_recovery.remote(json.loads(raw), layout=layout, operation_kind=operation_kind)
    elif args.operation in {"retention-credential-prepare", "retention-credential-install"}:
        layout = Layout()
        _require_root(layout)
        from . import retention_credential_recovery
        from .update_controller import ControllerLock
        with ControllerLock(layout.path("/var/lib/clientflow/update-controller")):
            result = (retention_credential_recovery.prepare(layout=layout)
                      if args.operation == "retention-credential-prepare"
                      else retention_credential_recovery.install(layout=layout))
    elif args.operation == "retention-preflight":
        _require_root(Layout())
        from .local_retention import run_retention_preflight
        from .updater_config import UpdaterConfig
        from .updater_transport import UpdaterTransport
        config = UpdaterConfig.from_environment()
        legacy_bundles = {}
        for entry in args.legacy_bundle:
            release_id, separator, path = entry.partition("=")
            if not separator or not release_id or not path or release_id in legacy_bundles:
                parser.error("--legacy-bundle requires unique RELEASE_ID=PATH")
            legacy_bundles[release_id] = Path(path)
        result = run_retention_preflight(UpdaterTransport(config), client_id=config.client_id,
                                         credential_id=config.credential_id, legacy_bundles=legacy_bundles)
    elif args.operation == "retire-redundant-stable-system-runtime":
        _require_root(Layout())
        from .transaction import retire_redundant_stable_system_runtime
        result = retire_redundant_stable_system_runtime(release_id=args.release_id,
            selected_release_id=args.selected_release_id, expected_bundle_sha256=args.expected_bundle_sha256,
            selected_bundle_sha256=args.selected_bundle_sha256, acceptance_reference=args.acceptance_reference)
    elif args.operation == "configure-stable-system-runtime":
        _require_root(Layout())
        from .transaction import configure_stable_system_runtime
        result = configure_stable_system_runtime(release_id=args.release_id,
            expected_bundle_sha256=args.expected_bundle_sha256, expected_previous=args.expected_previous,
            restore_legacy=args.restore_legacy)
    elif args.operation == "prepare-stable-system-runtime":
        _require_root(Layout())
        from .transaction import prepare_stable_system_runtime
        result = prepare_stable_system_runtime()
    elif args.operation == "promote-rollback-host":
        _require_root(Layout())
        from .transaction import promote_durable_rollback_host
        result = promote_durable_rollback_host()
    elif args.operation == "report-rollback":
        _require_root(Layout())
        from .rollback_reporter import report_completed_rollback
        result = report_completed_rollback(args.permit_id)
    elif args.operation == "recover-failed-update":
        result = recover_failed_update(
            expected_failed_release_id=args.expected_failed_release_id,
            expected_previous_release_id=args.expected_previous_release_id,
            expected_release_approval_reference=args.expected_release_approval_reference,
        )
    else:
        result = status()
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    return 0
