"""Root-owned fixed-function broker for privileged system operations."""
from __future__ import annotations

import base64
import fcntl
import hashlib
import hmac
import json
import os
from pathlib import Path
import pwd
import re
import stat
import time
import subprocess
import uuid
from typing import Any

from .atomic import atomic_write_json
from .config import ConfigurationError, load_secure_json
from .server import serve_forever
from .socket_activation import activated_socket
from .unix_rpc import call
from .power_lifecycle import clear_system_intent, record_system_intent
from . import update_maintenance, install_coordinator
from . import stable_system_runtime

_HOSTNAME_RE = re.compile(r"^(?=.{1,63}$)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_FIXED_BINARIES = {
    "systemctl": Path("/usr/bin/systemctl"),
    "hostnamectl": Path("/usr/bin/hostnamectl"),
    "chpasswd": Path("/usr/sbin/chpasswd"),
    "openssl": Path("/usr/bin/openssl"),
}
STATE_DIR = Path(os.getenv("CLIENTFLOW_SYSTEM_BROKER_STATE_DIR", "/var/lib/clientflow/system-broker"))
JOURNAL_PATH = STATE_DIR / "command-journal.json"
JOURNAL_LOCK_PATH = STATE_DIR / "command-journal.lock"
JOURNAL_RETENTION_SECONDS = 90 * 24 * 60 * 60
BOOT_ID_PATH = Path("/proc/sys/kernel/random/boot_id")
BOOT_BOUNDARY_ACTIONS = frozenset({"reboot", "shutdown"})
UPDATE_ACTIONS = frozenset({"update_os", "update_firmware"})
DISPLAY_RUNTIME_SOCKET = os.getenv("CLIENTFLOW_DISPLAY_RUNTIME_SOCKET", "/run/clientflow/display/runtime.sock")
POWER_PREPARE_DELAY_SECONDS = 5.0
POWER_FINAL_DELAY_SECONDS = 5.0

def _installation_lock_root() -> Path:
    # In the real broker, both privilege planes share the one host path.
    # Hermetic broker tests redirect STATE_DIR and must not touch the host.
    return (install_coordinator.DEFAULT_ROOT if STATE_DIR == Path('/var/lib/clientflow/system-broker')
            else STATE_DIR.parent / 'install-coordinator')


RETENTION_RECOVERY_ACTIONS = frozenset({"retention_recovery_prepare", "retention_recovery_install"})
ROLLBACK_RECOVERY_ACTIONS = frozenset({"rollback_recovery_prepare", "rollback_recovery_install"})
RECOVERY_ACTIONS = RETENTION_RECOVERY_ACTIONS | ROLLBACK_RECOVERY_ACTIONS
ROLLBACK_DISPATCHER = Path("/usr/lib/clientflow/updater/managed-rollback-controller.py")

ALLOWED_ACTIONS = frozenset({
    "update_os",
    "update_firmware",
    "reboot",
    "shutdown",
    "change_hostname",
    "change_password",
}) | RECOVERY_ACTIONS


def _credential_path(name: str) -> Path:
    directory = os.getenv("CREDENTIALS_DIRECTORY")
    if not directory:
        raise RuntimeError("CREDENTIALS_DIRECTORY mangler")
    return Path(directory) / name


def _helper_environment() -> dict[str, str]:
    # Do not inherit credentials, operator input or ambient Python options.
    # This must apply before the bundled interpreter imports encodings.
    return {"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
            "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1"}


def _run(command: list[str], *, timeout: float, input_bytes: bytes | None = None) -> dict[str, Any]:
    run_kwargs: dict[str, Any] = {
        "stdout": subprocess.PIPE,
        "stderr": subprocess.STDOUT,
        "timeout": timeout,
        "check": False,
        "env": _helper_environment(),
    }
    if input_bytes is None:
        run_kwargs["stdin"] = subprocess.DEVNULL
    else:
        run_kwargs["input"] = input_bytes
    completed = subprocess.run(command, **run_kwargs)
    output = completed.stdout.decode("utf-8", errors="replace")[:4000]
    if completed.returncode != 0:
        raise RuntimeError(f"Systemhelper fejlede med kode {completed.returncode}: {output}")
    return {"exit_code": completed.returncode, "output": output}


def _fixed_binary(name: str) -> str:
    path = _FIXED_BINARIES.get(name)
    if path is None or not path.is_file() or not os.access(path, os.X_OK):
        raise RuntimeError(f"Påkrævet fast systembinary blev ikke fundet: {name}")
    return str(path)


def _decrypt_password(
    payload: dict[str, Any],
    *,
    client_id: int,
    command_id: str,
) -> tuple[str, str]:
    target_user = str(payload.get("target_user") or "")
    try:
        pwd.getpwnam(target_user)
    except KeyError as exc:
        raise ValueError("Målbrugeren findes ikke") from exc
    envelope = payload.get("encrypted_payload")
    if not isinstance(envelope, dict) or envelope.get("algorithm") != "RSA-OAEP-SHA256":
        raise ValueError("Passwordpayload bruger ikke RSA-OAEP-SHA256")
    try:
        ciphertext = base64.b64decode(str(envelope["ciphertext_b64"]), validate=True)
    except (KeyError, ValueError) as exc:
        raise ValueError("Passwordciphertext er ugyldig") from exc
    if not 64 <= len(ciphertext) <= 8192:
        raise ValueError("Passwordciphertext har ugyldig størrelse")
    private_key = _credential_path("system-private-key.pem")
    openssl = _fixed_binary("openssl")
    completed = subprocess.run(
        [
            openssl,
            "pkeyutl",
            "-decrypt",
            "-inkey",
            str(private_key),
            "-pkeyopt",
            "rsa_padding_mode:oaep",
            "-pkeyopt",
            "rsa_oaep_md:sha256",
            "-pkeyopt",
            "rsa_mgf1_md:sha256",
        ],
        input=ciphertext,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=10,
        check=False,
        env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
    )
    if completed.returncode != 0:
        raise RuntimeError("Passwordpayload kunne ikke dekrypteres")
    try:
        decrypted = json.loads(completed.stdout.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("Dekrypteret passwordpayload er ugyldig") from exc
    if (
        not isinstance(decrypted, dict)
        or decrypted.get("target_user") != target_user
        or int(decrypted.get("client_id", 0)) != client_id
        or str(decrypted.get("command_id") or "") != command_id
    ):
        raise RuntimeError("Passwordpayload er bundet til en anden klient, kommando eller bruger")
    password = str(decrypted.get("new_password") or "")
    if not 12 <= len(password) <= 256 or "\n" in password or "\x00" in password:
        raise ValueError("Den nye adgangskode opfylder ikke længdekravet")
    return target_user, password


class SystemCommandInDoubt(RuntimeError):
    pass


def _load_journal() -> dict[str, dict[str, Any]]:
    try:
        metadata = JOURNAL_PATH.lstat()
    except FileNotFoundError:
        return {}
    if (
        stat.S_ISLNK(metadata.st_mode)
        or not stat.S_ISREG(metadata.st_mode)
        or metadata.st_mode & 0o077
    ):
        raise SystemCommandInDoubt("system_command_journal_permissions_invalid")
    try:
        value = load_secure_json(
            JOURNAL_PATH,
            max_bytes=8 * 1024 * 1024,
            forbidden_mode_bits=0o077,
        )
    except ConfigurationError as exc:
        raise SystemCommandInDoubt("system_command_journal_corrupt") from exc
    if any(not isinstance(item, dict) for item in value.values()):
        raise SystemCommandInDoubt("system_command_journal_corrupt")
    return value


def _journal_key(client_id: int, command_id: str) -> str:
    return f"{client_id}:{command_id}"


def _journal_timestamp(value: dict[str, Any], *, default: float) -> float:
    try:
        timestamp = float(value.get("updated_at", default))
    except (TypeError, ValueError) as exc:
        raise SystemCommandInDoubt("system_command_journal_corrupt") from exc
    if timestamp < 0:
        raise SystemCommandInDoubt("system_command_journal_corrupt")
    return timestamp


def _prune_journal(journal: dict[str, dict[str, Any]], now: float) -> dict[str, dict[str, Any]]:
    retained = {
        key: value
        for key, value in journal.items()
        if value.get("state") != "completed"
        or now - _journal_timestamp(value, default=now) <= JOURNAL_RETENTION_SECONDS
    }
    if len(retained) <= 5000:
        return retained
    completed = sorted(
        ((key, value) for key, value in retained.items() if value.get("state") == "completed"),
        key=lambda item: _journal_timestamp(item[1], default=0),
    )
    for key, _ in completed[: max(0, len(retained) - 5000)]:
        retained.pop(key, None)
    return retained


def _ensure_state_dir() -> None:
    STATE_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    metadata = STATE_DIR.lstat()
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
        raise SystemCommandInDoubt("system_command_state_directory_invalid")
    os.chmod(STATE_DIR, 0o700)


def _current_boot_id() -> str:
    try:
        raw = BOOT_ID_PATH.read_text(encoding="ascii").strip()
        return str(uuid.UUID(raw))
    except (OSError, UnicodeError, ValueError) as exc:
        raise SystemCommandInDoubt("system_boot_id_unavailable") from exc


def _journal_begin(client_id: int, command_id: str, action: str, *, recovery_only: bool = False,
                   request_sha256: str | None = None) -> tuple[int, dict[str, Any] | None]:
    if action in ROLLBACK_RECOVERY_ACTIONS and (not isinstance(request_sha256, str) or not re.fullmatch(r"[a-f0-9]{64}", request_sha256)):
        raise SystemCommandInDoubt("system_command_binding_missing")
    _ensure_state_dir()
    lock_fd = os.open(JOURNAL_LOCK_PATH, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    fcntl.flock(lock_fd, fcntl.LOCK_EX)
    try:
        now = time.time()
        journal = _prune_journal(_load_journal(), now)
        key = _journal_key(client_id, command_id)
        existing = journal.get(key)
        if existing is not None:
            if (existing.get("action") != action or
                    (action in ROLLBACK_RECOVERY_ACTIONS and existing.get("request_sha256") != request_sha256)):
                raise SystemCommandInDoubt("system_command_binding_mismatch")
            if existing.get("state") == "completed" and isinstance(existing.get("result"), dict):
                return lock_fd, dict(existing["result"])
            if existing.get("state") in {"started", "in_doubt"} and action in RECOVERY_ACTIONS:
                # Dedicated helper is exact-operation bound and restartable.
                return lock_fd, None
            if existing.get("state") == "reboot_requested" and action in UPDATE_ACTIONS:
                previous_boot_id = str(existing.get("boot_id") or "")
                current_boot_id = _current_boot_id()
                pending_result = existing.get("pending_result")
                if previous_boot_id and previous_boot_id != current_boot_id and isinstance(pending_result, dict):
                    result = {
                        **dict(pending_result),
                        "recovered_after_boot_change": True,
                        "previous_boot_id": previous_boot_id,
                        "observed_boot_id": current_boot_id,
                    }
                    existing.update({"state": "completed", "result": result, "updated_at": now})
                    existing.pop("pending_result", None)
                    journal[key] = existing
                    atomic_write_json(JOURNAL_PATH, journal, mode=0o600)
                    return lock_fd, dict(result)
                raise SystemCommandInDoubt("system_command_in_doubt")
            if existing.get("state") == "started" and action in BOOT_BOUNDARY_ACTIONS:
                previous_boot_id = str(existing.get("boot_id") or "")
                current_boot_id = _current_boot_id()
                if previous_boot_id and previous_boot_id != current_boot_id:
                    result = {
                        "exit_code": 0,
                        "recovered_after_boot_change": True,
                        "previous_boot_id": previous_boot_id,
                        "observed_boot_id": current_boot_id,
                    }
                    existing.update(
                        {
                            "state": "completed",
                            "result": result,
                            "updated_at": now,
                        }
                    )
                    journal[key] = existing
                    atomic_write_json(JOURNAL_PATH, journal, mode=0o600)
                    return lock_fd, dict(result)
            raise SystemCommandInDoubt("system_command_in_doubt")
        if recovery_only:
            # A post-boot claim cannot create a new privileged reboot. Only
            # replay a result from this exact client's durable command journal.
            raise SystemCommandInDoubt("system_command_recovery_journal_missing")
        journal[key] = {
            "client_id": client_id,
            "command_id": command_id,
            "action": action,
            "state": "started",
            "updated_at": now,
            **({"boot_id": _current_boot_id()} if action in BOOT_BOUNDARY_ACTIONS else {}),
            **({"request_sha256": request_sha256} if action in ROLLBACK_RECOVERY_ACTIONS else {}),
        }
        atomic_write_json(JOURNAL_PATH, journal, mode=0o600)
        return lock_fd, None
    except Exception:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        os.close(lock_fd)
        raise


def _journal_finish(
    lock_fd: int,
    *,
    client_id: int,
    command_id: str,
    action: str,
    result: dict[str, Any] | None,
    error: Exception | None,
) -> None:
    try:
        now = time.time()
        journal = _prune_journal(_load_journal(), now)
        key = _journal_key(client_id, command_id)
        entry = journal.get(key)
        if entry is None or entry.get("action") != action:
            raise SystemCommandInDoubt("system_command_journal_binding_lost")
        if error is None and result is not None:
            entry.update({"state": "completed", "result": result, "updated_at": now})
        else:
            entry.update({"state": "in_doubt", "error_type": type(error).__name__, "updated_at": now})
        journal[key] = entry
        atomic_write_json(JOURNAL_PATH, journal, mode=0o600)
    finally:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        os.close(lock_fd)


def _journal_mark_reboot_requested(
    lock_fd: int,
    *,
    client_id: int,
    command_id: str,
    result: dict[str, Any],
) -> None:
    now = time.time()
    journal = _prune_journal(_load_journal(), now)
    key = _journal_key(client_id, command_id)
    entry = journal.get(key)
    if entry is None or entry.get("action") not in UPDATE_ACTIONS:
        raise SystemCommandInDoubt("system_command_journal_binding_lost")
    entry.update({
        "state": "reboot_requested",
        "boot_id": _current_boot_id(),
        "pending_result": dict(result),
        "updated_at": now,
    })
    journal[key] = entry
    atomic_write_json(JOURNAL_PATH, journal, mode=0o600)


def _display_transition(action: str) -> None:
    final_step = "system_rebooting" if action == "reboot" else "system_shutting_down"
    try:
        transition_source = "pending_reboot" if action == "reboot" else "pending_shutdown"
        call(
            DISPLAY_RUNTIME_SOCKET,
            {"action": "stop_browser", "payload": {"source": transition_source}},
            timeout=15.0,
        )
        call(
            DISPLAY_RUNTIME_SOCKET,
            {
                "action": "record_system_transition",
                "payload": {"step": "shutdown_chrome", "source": transition_source},
            },
            timeout=5.0,
        )
    except Exception:
        # Power authority remains System; a restarting Display runtime must not
        # turn a canonical reboot/shutdown into a deadlock.
        pass
    time.sleep(POWER_PREPARE_DELAY_SECONDS)
    try:
        call(
            DISPLAY_RUNTIME_SOCKET,
            {
                "action": "record_system_transition",
                "payload": {"step": final_step, "source": transition_source},
            },
            timeout=5.0,
        )
    except Exception:
        pass
    time.sleep(POWER_FINAL_DELAY_SECONDS)


def _enter_update_maintenance(*, action: str, client_id: int, command_id: str) -> None:
    """Latch Chrome shut BEFORE apt/dpkg or fwupd mutate the system.

    The Display control socket is a separate privilege domain. An unreachable
    or unverified browser is a STOP, never permission to run the helper.
    """
    update_maintenance.begin(
        action=action, client_id=client_id, command_id=command_id,
        boot_id=_current_boot_id(),
    )
    stopped = call(
        DISPLAY_RUNTIME_SOCKET,
        {"action": "stop_browser", "payload": {"source": "update_maintenance"}},
        timeout=25.0,
    )
    if not isinstance(stopped, dict) or stopped.get("stopped") is not True:
        raise SystemCommandInDoubt("maintenance_browser_stop_unconfirmed")
    observed = call(DISPLAY_RUNTIME_SOCKET, {"action": "status"}, timeout=10.0)
    if (not isinstance(observed, dict) or observed.get("pid") is not None
            or observed.get("state") not in {"stopped", "waiting_internet"}):
        raise SystemCommandInDoubt("maintenance_browser_state_unconfirmed")
    update_maintenance.advance(
        action=action, client_id=client_id, command_id=command_id, phase="installing",
    )


def _complete_update_maintenance_after_boot(*, client_id: int,
                                             command_id: str, action: str,
                                             recovered: dict[str, Any]) -> None:
    """Release maintenance ONLY with matching command and proven boot change.

    An active System agent has contacted this broker after boot, and the
    Display/Status/Browser-Guard services must also be active. The Display
    runtime separately guards Chrome on verified internet access.
    """
    previous = str(recovered.get("previous_boot_id") or "")
    observed = str(recovered.get("observed_boot_id") or "")
    if not previous or not observed or previous == observed or observed != _current_boot_id():
        raise SystemCommandInDoubt("maintenance_boot_boundary_unverified")
    current = update_maintenance.read_state()
    if (current is not None and current.get("phase") == "completed"
            and current.get("action") == action
            and current.get("client_id") == client_id
            and current.get("command_id") == command_id
            and current.get("observed_boot_id") == observed):
        # Replaying the same recovered command is explicitly idempotent.
        return
    update_maintenance.advance(
        action=action, client_id=client_id, command_id=command_id,
        phase="post_boot_check", reboot_required=True, observed_boot_id=observed,
    )
    try:
        services = _run([
            _fixed_binary("systemctl"), "is-active",
            "clientflow-display-runtime.service", "clientflow-status-agent.service",
            "clientflow-system-agent.service", "clientflow-browser-guard.service",
        ], timeout=20)
        states = str(services.get("output") or "").splitlines()
        if len(states) != 4 or any(state.strip() != "active" for state in states):
            raise SystemCommandInDoubt("maintenance_post_boot_services_unhealthy")
    except (RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
        update_maintenance.advance(
            action=action, client_id=client_id, command_id=command_id,
            phase="recovery_required", reboot_required=True, observed_boot_id=observed,
        )
        raise SystemCommandInDoubt("maintenance_post_boot_services_unhealthy") from exc
    update_maintenance.advance(
        action=action, client_id=client_id, command_id=command_id,
        phase="completed", reboot_required=True, observed_boot_id=observed,
    )


def _output_requests_reboot(result: dict[str, Any]) -> bool:
    return "CLIENTFLOW_REBOOT_REQUIRED=1" in str(result.get("output") or "")


def _cross_update_reboot_boundary() -> None:
    """Request a reboot without permitting pre-boot command success.

    A successful reboot normally terminates this broker before systemctl can
    return. If it does return while this process is still alive, the physical
    boot boundary was not proven and the command must remain fail-closed.
    """
    _run(
        [_fixed_binary("systemctl"), "--check-inhibitors=no", "reboot"],
        timeout=7200,
    )
    raise SystemCommandInDoubt("system_reboot_returned_without_boot_boundary")


def _retention_recovery_input(action, payload, *, client_id, command_id):
    if action not in RECOVERY_ACTIONS:
        raise ValueError("Invalid recovery action")
    rollback = action in ROLLBACK_RECOVERY_ACTIONS
    kind = "rollback" if rollback else "retention"
    hash_field = "request_sha256" if rollback else "reservation_sha256"
    installing = action == kind + "_recovery_install"
    expected = {"operation_id", hash_field}
    if installing:
        expected |= {"key_id", "receipt_only"} if payload.get("receipt_only") is True else {"key_id", "encrypted_payload"}
    if set(payload) != expected or str(uuid.UUID(payload["operation_id"])) != payload["operation_id"] or not re.fullmatch(r"[a-f0-9]{64}", payload[hash_field]):
        raise ValueError("Invalid retention recovery binding")
    value = {"action": action, "client_id": client_id, "operation_id": payload["operation_id"],
             hash_field: payload[hash_field]}
    if installing:
        key_id = payload["key_id"]
        if payload.get("receipt_only") is True:
            if not isinstance(key_id, str) or not re.fullmatch(r"[a-f0-9]{32}", key_id):
                raise ValueError("Invalid receipt-only recovery key")
            value.update(key_id=key_id, receipt_only=True)
            return json.dumps(value, separators=(",", ":")).encode("ascii")
        envelope = payload["encrypted_payload"]
        if not re.fullmatch(r"[a-f0-9]{32}", key_id) or not isinstance(envelope, dict) or set(envelope) != {"algorithm", "ciphertext_b64"} or envelope["algorithm"] != "RSA-OAEP-SHA256":
            raise ValueError("Invalid retention recovery envelope")
        ciphertext = base64.b64decode(envelope["ciphertext_b64"], validate=True)
        if not 64 <= len(ciphertext) <= 8192:
            raise ValueError("Invalid recovery ciphertext length")
        completed = subprocess.run([_fixed_binary("openssl"), "pkeyutl", "-decrypt", "-inkey",
            str(_credential_path("system-private-key.pem")), "-pkeyopt", "rsa_padding_mode:oaep",
            "-pkeyopt", "rsa_oaep_md:sha256", "-pkeyopt", "rsa_mgf1_md:sha256",
            "-pkeyopt", "rsa_oaep_label:" + ("clientflow-" + kind + "-recovery-v1").encode("ascii").hex()],
            input=ciphertext, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10, check=False)
        binding = {"client_id": client_id, "command_id": command_id, "operation_id": payload["operation_id"],
                   hash_field: payload[hash_field], "key_id": key_id}
        if rollback:
            binding["action"] = action
        digest = hashlib.sha256(json.dumps(binding, sort_keys=True, separators=(",", ":")).encode("ascii")).digest()
        raw = completed.stdout
        if completed.returncode != 0 or len(raw) != 80 or not hmac.compare_digest(raw[:32], digest):
            raise ValueError("Recovery envelope binding differs")
        code = raw[32:].decode("ascii")
        if not re.fullmatch(r"cfup_[A-Za-z0-9_-]{43}", code):
            raise ValueError("Recovery code invalid")
        value.update(key_id=key_id, code=code)
    return json.dumps(value, separators=(",", ":")).encode("ascii")


def _rollback_dispatcher_trusted() -> bool:
    try:
        for path in reversed(ROLLBACK_DISPATCHER.parents):
            meta = path.lstat()
            if not stat.S_ISDIR(meta.st_mode) or meta.st_uid != 0 or meta.st_mode & 0o022:
                return False
        meta = ROLLBACK_DISPATCHER.lstat()
        return bool(stat.S_ISREG(meta.st_mode) and meta.st_uid == 0 and meta.st_nlink == 1
                    and stat.S_IMODE(meta.st_mode) == 0o555)
    except OSError:
        return False


def _prepare(action: str, payload: dict[str, Any], *, client_id: int, command_id: str) -> dict[str, Any]:
    if action in ROLLBACK_RECOVERY_ACTIONS:
        # No active-release fallback.
        if not _rollback_dispatcher_trusted():
            raise RuntimeError("Rollback recovery helper is not trusted")
        return {"command": ["/usr/bin/python3", "-I", "-B", str(ROLLBACK_DISPATCHER), "--rollback-credential-remote"],
                "timeout": 180, "input_bytes": _retention_recovery_input(action, payload, client_id=client_id, command_id=command_id),
                "rollback_recovery": True, "recovery_binding": {"client_id": client_id, "operation_id": payload["operation_id"],
                    **({"key_id": payload["key_id"]} if action == "rollback_recovery_install" else {})}}
    if action in RETENTION_RECOVERY_ACTIONS:
        helper = Path("/opt/clientflow/active/release/bin/clientflow-release-transaction")
        meta = helper.lstat()
        if not stat.S_ISREG(meta.st_mode) or meta.st_uid != 0 or meta.st_mode & 0o022 or not os.access(helper, os.X_OK):
            raise RuntimeError("Retention recovery helper is not trusted")
        return {"command": [str(helper), "retention-credential-remote"], "timeout": 180,
                "input_bytes": _retention_recovery_input(action, payload, client_id=client_id, command_id=command_id),
                "retention_recovery": True}
    if action == "reboot":
        return {"command": [_fixed_binary("systemctl"), "--no-block", "--check-inhibitors=no", "reboot"], "timeout": 10}
    if action == "shutdown":
        return {"command": [_fixed_binary("systemctl"), "--no-block", "poweroff"], "timeout": 10}
    if action == "change_hostname":
        hostname = str(payload.get("hostname") or "").strip().lower()
        if not _HOSTNAME_RE.fullmatch(hostname):
            raise ValueError("Hostname er ugyldigt")
        return {"command": [_fixed_binary("hostnamectl"), "set-hostname", hostname], "timeout": 30}
    if action == "change_password":
        target_user, password = _decrypt_password(payload, client_id=client_id, command_id=command_id)
        return {
            "command": [_fixed_binary("chpasswd")],
            "timeout": 15,
            "input_bytes": f"{target_user}:{password}\n".encode("utf-8"),
            "target_user": target_user,
        }
    if action == "update_os":
        helper = Path("/opt/clientflow/active/client-runtime/libexec/update-os")
        if not helper.is_file() or helper.is_symlink():
            raise RuntimeError("OS-updatehelper er ikke installeret")
        return {"command": [str(helper)], "timeout": 7200}
    if action == "update_firmware":
        helper = Path("/opt/clientflow/active/client-runtime/libexec/update-firmware")
        if not helper.is_file() or helper.is_symlink():
            raise RuntimeError("Firmware-updatehelper er ikke installeret")
        return {"command": [str(helper)], "timeout": 7200}
    raise ValueError("Systemhandlingen er ikke implementeret")


def _execute(prepared: dict[str, Any]) -> dict[str, Any]:
    if prepared.get("retention_recovery") or prepared.get("rollback_recovery"):
        # Never pass helper output or exception text into the System command log.
        try:
            result = _run(list(prepared["command"]), timeout=float(prepared["timeout"]), input_bytes=prepared["input_bytes"])
            value = json.loads(result["output"])
            rollback = prepared.get("rollback_recovery") is True
            completed_field = "rollback_completed" if rollback else "retention_completed"
            if not isinstance(value, dict) or set(value) not in (
                {"status", "client_id", "operation_id", "key_id", "credential_installed"},
                {"status", "client_id", "operation_id", "key_id", "credential_id", completed_field}):
                raise ValueError("Invalid helper receipt")
            if rollback:
                binding = prepared["recovery_binding"]
                if (any(value.get(k) != v for k, v in binding.items())
                        or not isinstance(value.get("key_id"), str) or not re.fullmatch(r"[a-f0-9]{32}", value["key_id"])):
                    raise ValueError("Rollback helper receipt binding differs")
                if "key_id" in binding:
                    if (value.get("status") != "recovery_credential_installed" or value.get(completed_field) is not False
                            or str(uuid.UUID(value["credential_id"])) != value["credential_id"]):
                        raise ValueError("Invalid rollback install receipt")
                elif (value.get("status"), value.get("credential_installed")) not in (("recovery_key_prepared", False), ("recovery_credential_already_installed", True)):
                    raise ValueError("Invalid rollback prepare receipt")
            return value
        except Exception:
            raise RuntimeError("rollback_recovery_helper_failed" if prepared.get("rollback_recovery") else "retention_recovery_helper_failed") from None
    result = _run(
        list(prepared["command"]),
        timeout=float(prepared["timeout"]),
        input_bytes=prepared.get("input_bytes"),
    )
    target_user = prepared.get("target_user")
    if target_user:
        return {"exit_code": result["exit_code"], "target_user": str(target_user)}
    return result


ROTATION_INVENTORY_ACTION = "rotation_inventory"


def _rotation_inventory_helper():
    active = Path("/opt/clientflow/active")
    releases = Path("/opt/clientflow/releases")
    meta = active.lstat()
    if not stat.S_ISLNK(meta.st_mode) or meta.st_uid != 0:
        raise RuntimeError("Untrusted active release link")
    root = active.resolve(strict=True)
    if root.parent != releases or not re.fullmatch(r"clientflow-\d+\.\d+\.\d+-seq-[1-9]\d*", root.name):
        raise RuntimeError("Unexpected active release path")
    helper = root / "release/bin/clientflow-release-transaction"
    for parent in reversed(helper.parents):
        meta = parent.lstat()
        if not stat.S_ISDIR(meta.st_mode) or meta.st_uid != 0 or meta.st_mode & 0o022:
            raise RuntimeError("Untrusted rotation inventory helper directory")
    meta = helper.lstat()
    if (not stat.S_ISREG(meta.st_mode) or meta.st_uid != 0 or meta.st_nlink != 1
            or stat.S_IMODE(meta.st_mode) != 0o555):
        raise RuntimeError("Untrusted rotation inventory helper")
    return helper


def _rotation_inventory(request):
    """Read-only action outside the mutating System journal.

    Exact fixed helper, no operator path, command text, input or environment.
    Repeating a read is safe; an interrupted survey must never create a
    permanent unresolved mutating System journal entry.
    """
    if (set(request) != {"action", "client_id", "command_id", "schema_version", "payload"}
            or type(request["schema_version"]) is not int or request["schema_version"] != 1
            or type(request["client_id"]) is not int or request["client_id"] <= 0):
        raise ValueError("Invalid rotation inventory request")
    payload = request["payload"]
    if (not isinstance(payload, dict) or set(payload) != {"survey_id", "registry_fingerprint",
            "credential_id", "credential_token_version", "organization_id", "boot_id"}
            or type(payload["credential_token_version"]) is not int
            or payload["credential_token_version"] < 0
            or (payload["organization_id"] is not None and type(payload["organization_id"]) is not int)
            or not isinstance(payload["registry_fingerprint"], str)
            or not re.fullmatch(r"[a-f0-9]{64}", payload["registry_fingerprint"])):
        raise ValueError("Invalid rotation inventory binding")
    for value in (request["command_id"], payload["survey_id"], payload["credential_id"], payload["boot_id"]):
        if not isinstance(value, str) or str(uuid.UUID(value)) != value:
            raise ValueError("Invalid rotation inventory identity")
    boot = _current_boot_id()
    if boot != payload["boot_id"]:
        raise ValueError("Rotation inventory boot changed")
    try:
        helper = _rotation_inventory_helper()
        # The helper's shebang uses the sealed release interpreter. Python
        # imports encodings before executing its script, so setting
        # sys.dont_write_bytecode inside the helper is already too late.
        completed = subprocess.run([str(helper), "rotation-inventory"], stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=90,
            env=_helper_environment())
        if len(completed.stdout) > 256 * 1024:
            raise ValueError("Oversized inventory")
        report = json.loads(completed.stdout)
        if (not isinstance(report, dict)
                or set(report) != {"schema_version","client_id","observed_at","inventory","inventory_sha256","deletion_authorized"}
                or report["client_id"] != request["client_id"] or report["deletion_authorized"] is not False
                or _current_boot_id() != boot):
            raise ValueError("Inventory receipt differs")
    except Exception:
        raise RuntimeError("rotation_inventory_helper_failed") from None
    return {"survey_id":payload["survey_id"], "command_id":request["command_id"],
            "registry_fingerprint":payload["registry_fingerprint"], "boot_id":boot, "report":report}


def handle(request: dict[str, Any]) -> dict[str, Any]:
    if request.get("action") == ROTATION_INVENTORY_ACTION:
        return _rotation_inventory(request)
    if request.get("action") == stable_system_runtime.PROBE:
        return stable_system_runtime.broker_observation(request, dispatcher_trusted=_rollback_dispatcher_trusted)
    action = str(request.get("action") or "")
    payload = request.get("payload") or {}
    client_id = int(request.get("client_id") or 0)
    command_id = str(request.get("command_id") or "")
    schema_version = int(request.get("schema_version") or 0)
    try:
        uuid.UUID(command_id)
    except ValueError as exc:
        raise ValueError("Systembroker modtog ugyldigt command_id") from exc
    if action not in ALLOWED_ACTIONS or not isinstance(payload, dict) or client_id <= 0 or schema_version != 1:
        raise ValueError("Systembroker afviste handlingen")

    if action in ROLLBACK_RECOVERY_ACTIONS and stable_system_runtime.observe_generation() is None:
        raise ValueError("Independent stable System runtime is not running")
    prepared = _prepare(action, payload, client_id=client_id, command_id=command_id)
    recovery_only = action == "reboot" and payload.get("recovery_only") is True
    if recovery_only and str(payload.get("recovery_boot_id") or "") != _current_boot_id():
        raise SystemCommandInDoubt("system_command_recovery_boot_mismatch")
    request_sha256 = (hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")).hexdigest()
                      if action in ROLLBACK_RECOVERY_ACTIONS else None)
    lock_fd, completed = _journal_begin(client_id, command_id, action, recovery_only=recovery_only, request_sha256=request_sha256)
    if completed is not None:
        try:
            if action in UPDATE_ACTIONS and completed.get("recovered_after_boot_change"):
                _complete_update_maintenance_after_boot(
                    client_id=client_id, command_id=command_id,
                    action=action, recovered=completed,
                )
            if action in UPDATE_ACTIONS:
                # The boot-ID + service health check above is authoritative.
                # Replaying the completed command also closes a crash window
                # between completed maintenance and releasing the shared lock.
                install_coordinator.release(owner=action, operation_id=command_id, root=_installation_lock_root())
        except Exception:
            # Completed journal evidence survives; keep the host in maintenance
            # if the post-boot health boundary has not been established.
            raise
        finally:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
            os.close(lock_fd)
        return completed
    if action in BOOT_BOUNDARY_ACTIONS:
        record_system_intent(
            action=action,
            command_id=command_id,
            source=str(payload.get("source") or "system_command"),
            requested_boot_id=(str(payload.get("requested_boot_id")) if payload.get("requested_boot_id") else None),
        )
    try:
        if action in BOOT_BOUNDARY_ACTIONS:
            _display_transition(action)
        if action in UPDATE_ACTIONS:
            # Reserve durable cross-plane ownership BEFORE any browser stop,
            # apt/dpkg or fwupd mutation. A different or ambiguous owner STOPs.
            install_coordinator.claim(owner=action, operation_id=command_id, root=_installation_lock_root())
            _enter_update_maintenance(
                action=action, client_id=client_id, command_id=command_id,
            )
        result = _execute(prepared)
        if action in UPDATE_ACTIONS:
            reboot_required = _output_requests_reboot(result)
            result = {**result, "reboot_required": reboot_required}
            if reboot_required:
                requested_boot_id = _current_boot_id()
                pending = {
                    **result,
                    "reboot_requested": True,
                    "requested_boot_id": requested_boot_id,
                }
                _journal_mark_reboot_requested(
                    lock_fd, client_id=client_id, command_id=command_id, result=pending
                )
                record_system_intent(
                    action="reboot",
                    command_id=command_id,
                    source=action,
                    requested_boot_id=requested_boot_id,
                )
                update_maintenance.advance(
                    action=action, client_id=client_id, command_id=command_id,
                    phase="rebooting", reboot_required=True,
                )
                _display_transition("reboot")
                # A successful update+reboot is completed only after a later
                # boot-id change reclaims this exact command from the durable
                # reboot_requested journal. This call must not return success.
                _cross_update_reboot_boundary()
            # The helper has already verified package transaction consistency.
            # Returning Chrome to its previous desired state is delegated to
            # Display's existing internet and calendar guard.
            update_maintenance.advance(
                action=action, client_id=client_id, command_id=command_id,
                phase="completed", reboot_required=False,
            )
    except Exception as exc:
        if action in UPDATE_ACTIONS:
            try:
                if update_maintenance.is_active():
                    update_maintenance.advance(
                        action=action, client_id=client_id, command_id=command_id,
                        phase="recovery_required",
                    )
            except update_maintenance.MaintenanceStateError:
                pass  # An unknown marker remains fail-closed to Display.
        if action in BOOT_BOUNDARY_ACTIONS or action in UPDATE_ACTIONS:
            clear_system_intent()
        _journal_finish(
            lock_fd, client_id=client_id, command_id=command_id, action=action, result=None, error=exc
        )
        raise SystemCommandInDoubt("system_command_in_doubt") from exc
    _journal_finish(
        lock_fd, client_id=client_id, command_id=command_id, action=action, result=result, error=None
    )
    if action in UPDATE_ACTIONS:
        # Release only after durable completion; NEVER on exception, pending
        # reboot, missing boot proof, or a failed journal commit.
        install_coordinator.release(owner=action, operation_id=command_id, root=_installation_lock_root())
    return result


def main() -> int:
    serve_forever(activated_socket(), handle, name="clientflow.system.broker", connection_timeout=7300)
    return 0
