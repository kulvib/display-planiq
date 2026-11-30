"""Canonical System command producer and compatibility projection.

System owns privileged one-shot host operations.  The legacy ``Client``
aggregate is not command authority; commands live only in ``client_command``
with ``domain='system'`` and are consumed by the dedicated System agent/broker.
"""
from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import json
import uuid
from typing import Any, Iterable

from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi import HTTPException
from sqlalchemy import case, func
from sqlmodel import Session, select

from .realtime_wakeup import queue_wakeup_after_commit
from .client_domain_models import ClientCommand, ClientDomainStatus
from .enrollment_models import ClientSystemEncryptionKey
from .models import Client

SYSTEM_DOMAIN = "system"
SYSTEM_COMMAND_TYPES = frozenset({"reboot", "shutdown", "update_os", "update_firmware", "change_hostname", "change_password"})
SYSTEM_ACTIVE_STATUSES = frozenset({"queued", "claimed"})
SYSTEM_TERMINAL_STATUSES = frozenset({"succeeded", "failed", "expired", "cancelled"})
LOCAL_MANAGEMENT_COMMANDS = frozenset({"change_hostname", "change_password"})


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def lock_system_client(session: Session, client_id: int) -> None:
    """Serialize System producers for a client."""
    row = session.exec(select(Client.id).where(Client.id == client_id).with_for_update()).first()
    if row is None:
        raise ValueError("System client findes ikke")


def latest_system_status(session: Session, client_id: int) -> ClientDomainStatus | None:
    return session.exec(
        select(ClientDomainStatus).where(
            ClientDomainStatus.client_id == client_id,
            ClientDomainStatus.domain == SYSTEM_DOMAIN,
        )
    ).first()


def system_status_has_broker(status: ClientDomainStatus | None) -> bool:
    if status is None or status.observed_state != "online":
        return False
    payload = status.status_payload if isinstance(status.status_payload, dict) else {}
    return payload.get("broker_socket") is True


def _commands(
    session: Session,
    client_id: int,
    *,
    command_types: Iterable[str] | None = None,
    active_only: bool = False,
    for_update: bool = False,
) -> list[ClientCommand]:
    query = select(ClientCommand).where(
        ClientCommand.client_id == client_id,
        ClientCommand.domain == SYSTEM_DOMAIN,
    )
    types = tuple(command_types or ())
    if types:
        query = query.where(ClientCommand.command_type.in_(types))
    if active_only:
        query = query.where(
            ClientCommand.status.in_(tuple(SYSTEM_ACTIVE_STATUSES)),
            ClientCommand.expires_at > utcnow(),
        )
    query = query.order_by(ClientCommand.requested_at.desc(), ClientCommand.id.desc())
    if for_update:
        query = query.with_for_update()
    return list(session.exec(query).all())


def active_system_command(session: Session, client_id: int, *, for_update: bool = False) -> ClientCommand | None:
    rows = _commands(session, client_id, active_only=True, for_update=for_update)
    return rows[0] if rows else None


def latest_system_command(
    session: Session,
    client_id: int,
    *,
    command_types: Iterable[str] | None = None,
) -> ClientCommand | None:
    rows = _commands(session, client_id, command_types=command_types)
    return rows[0] if rows else None


def queue_system_command(
    session: Session,
    *,
    client_id: int,
    command_type: str,
    payload: dict[str, Any] | None,
    requested_by_user_id: int | None,
    ttl_seconds: int,
    idempotency_prefix: str,
    command_id: str | None = None,
    payload_encryption_key_id: str | None = None,
    max_attempts: int = 3,
) -> ClientCommand:
    if command_type not in SYSTEM_COMMAND_TYPES:
        raise ValueError(f"Unsupported System command type: {command_type}")
    from .clientflow_retention_reservation import require_no_pending, RetentionReservationDenied
    lock_system_client(session, client_id)
    try:
        require_no_pending(session, client_id=client_id)
    except RetentionReservationDenied as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    now = utcnow()
    row = ClientCommand(
        id=command_id or str(uuid.uuid4()),
        client_id=client_id,
        domain=SYSTEM_DOMAIN,
        command_type=command_type,
        schema_version=1,
        payload=dict(payload or {}),
        payload_encryption_key_id=payload_encryption_key_id,
        idempotency_key=f"{idempotency_prefix}:{uuid.uuid4()}",
        requested_by_user_id=requested_by_user_id,
        requested_at=now,
        available_at=now,
        expires_at=now + timedelta(seconds=max(30, int(ttl_seconds))),
        status="queued",
        max_attempts=min(max(int(max_attempts), 1), 10),
    )
    session.add(row)
    queue_wakeup_after_commit(session, domain="system", client_id=client_id)
    return row


def _active_system_encryption_key(
    session: Session,
    client_id: int,
    *,
    for_update: bool = False,
) -> ClientSystemEncryptionKey:
    query = select(ClientSystemEncryptionKey).where(
        ClientSystemEncryptionKey.client_id == client_id,
        ClientSystemEncryptionKey.revoked_at.is_(None),
    )
    if for_update:
        query = query.with_for_update()
    row = session.exec(query).one_or_none()
    if row is None or row.algorithm != "RSA-OAEP-SHA256":
        raise HTTPException(status_code=409, detail="Klienten mangler en aktiv System encryption key")
    return row


def build_encrypted_password_payload(
    session: Session,
    *,
    client_id: int,
    command_id: str,
    new_password: str,
    target_user: str = "cfadmin",
) -> tuple[dict[str, Any], str]:
    """Encrypt a command-bound password envelope before it enters persistence."""
    key_row = _active_system_encryption_key(session, client_id, for_update=True)
    try:
        public_key = serialization.load_pem_public_key(key_row.public_key_pem.encode("ascii"))
    except (ValueError, TypeError, UnicodeEncodeError, UnsupportedAlgorithm) as exc:
        raise HTTPException(status_code=409, detail="Klientens System encryption key er ugyldig") from exc
    if not isinstance(public_key, rsa.RSAPublicKey) or public_key.key_size < 2048:
        raise HTTPException(status_code=409, detail="Klientens System encryption key er ikke en gyldig RSA key")

    plaintext = json.dumps(
        {
            "target_user": target_user,
            "client_id": int(client_id),
            "command_id": command_id,
            "new_password": new_password,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    digest_size = hashes.SHA256().digest_size
    max_plaintext = public_key.key_size // 8 - (2 * digest_size) - 2
    if len(plaintext) > max_plaintext:
        raise HTTPException(status_code=400, detail="Adgangskoden er for lang til klientens System encryption key")
    ciphertext = public_key.encrypt(
        plaintext,
        padding.OAEP(
            mgf=padding.MGF1(algorithm=hashes.SHA256()),
            algorithm=hashes.SHA256(),
            label=None,
        ),
    )
    return (
        {
            "target_user": target_user,
            "encrypted_payload": {
                "algorithm": "RSA-OAEP-SHA256",
                "ciphertext_b64": base64.b64encode(ciphertext).decode("ascii"),
            },
        },
        key_row.id,
    )



def apply_system_command_completion(session: Session, *, client_id: int, command_id: str) -> None:
    """Apply only control-plane metadata that is justified by broker success.

    Hostname execution remains owned by the System broker.  The human-facing
    Client.name is updated only after the authenticated System command has
    completed successfully; queuing the desired hostname does not claim that
    the host changed.
    """
    row = session.exec(
        select(ClientCommand).where(
            ClientCommand.id == command_id,
            ClientCommand.client_id == client_id,
            ClientCommand.domain == SYSTEM_DOMAIN,
            ClientCommand.status == "succeeded",
        )
    ).first()
    if row is None or row.command_type != "change_hostname":
        return
    payload = row.payload if isinstance(row.payload, dict) else {}
    client_name = str(payload.get("client_name") or "").strip()
    if not client_name or len(client_name) > 120 or any(ch in client_name for ch in ("\n", "\r", "\x00")):
        return
    client = session.exec(select(Client).where(Client.id == client_id).with_for_update()).first()
    if client is None:
        return
    client.name = client_name
    session.add(client)

def _command_status(row: ClientCommand | None) -> str:
    return str(row.status if row is not None else "").strip().lower()


def local_management_projection_from_command(row: ClientCommand | None) -> dict[str, Any]:
    if row is None:
        return {
            "action": None,
            "request_id": None,
            "desired_hostname": None,
            "desired_client_name": None,
            "status": "ready",
            "message": "Ingen lokal klienthandling i gang",
            "requested_at": None,
            "started_at": None,
            "finished_at": None,
            "error": None,
        }
    status = _command_status(row)
    action = "hostname" if row.command_type == "change_hostname" else "cfadmin_password"
    public_status = {
        "queued": "pending",
        "claimed": "running",
        "succeeded": "success",
        "failed": "error",
        "expired": "error",
        "cancelled": "error",
    }.get(status, "error")
    payload = row.payload if isinstance(row.payload, dict) else {}
    if action == "hostname":
        base_message = "Lokalt hostname"
    else:
        base_message = "cfadmin-adgangskode"
    if public_status == "pending":
        message = f"Afventer System-agent: {base_message} ændres"
    elif public_status == "running":
        message = f"System-agent udfører: {base_message} ændres"
    elif public_status == "success":
        message = f"Gennemført: {base_message} er ændret"
    else:
        message = f"Fejl: {row.error_message or row.error_code or 'System-kommandoen fejlede'}"
    return {
        "action": action if public_status in {"pending", "running"} else action,
        "request_id": row.id,
        "desired_hostname": payload.get("hostname") if action == "hostname" else None,
        "desired_client_name": payload.get("client_name") if action == "hostname" else None,
        "status": public_status,
        "message": message[:500],
        "requested_at": row.requested_at,
        "started_at": row.claimed_at,
        "finished_at": row.completed_at,
        "error": (row.error_message or row.error_code) if public_status == "error" else None,
    }



def local_management_projection(session: Session, client_id: int) -> dict[str, Any]:
    return local_management_projection_from_command(
        latest_system_command(session, client_id, command_types=LOCAL_MANAGEMENT_COMMANDS)
    )

def os_update_projection_from_command(row: ClientCommand | None) -> dict[str, Any]:
    if row is None:
        return {
            "pending_os_update": False,
            "ubuntu_update_command_id": None,
            "ubuntu_update_status": "ready",
            "ubuntu_update_step": None,
            "ubuntu_update_message": None,
            "ubuntu_update_error": None,
            "ubuntu_update_started_at": None,
            "ubuntu_update_updated_at": None,
            "ubuntu_update_finished_at": None,
            "ubuntu_update_progress": None,
            "ubuntu_update_package_count": None,
            "ubuntu_update_reboot_required": None,
        }
    status = _command_status(row)
    mapping = {
        "queued": ("requested", "os_update_requested", "Ubuntu-opdatering afventer System-agent", None),
        "claimed": ("installing", "os_update_installing", "Ubuntu-opdatering kører", None),
        "succeeded": ("success", "os_update_complete", "Ubuntu-opdatering gennemført", 100),
        "failed": ("error", "os_update_failed", "Ubuntu-opdatering fejlede", None),
        "expired": ("error", "os_update_failed", "Ubuntu-opdateringskommando udløb", None),
        "cancelled": ("error", "os_update_failed", "Ubuntu-opdateringskommando blev annulleret", None),
    }
    public_status, step, message, progress = mapping.get(status, ("error", "os_update_failed", "Ubuntu-opdateringsstatus er ukendt", None))
    error = (row.error_message or row.error_code) if public_status == "error" else None
    reboot_required: bool | None = None
    result = row.result if isinstance(row.result, dict) else {}
    output = str(result.get("output") or "")
    if "CLIENTFLOW_REBOOT_REQUIRED=1" in output:
        reboot_required = True
    elif "CLIENTFLOW_REBOOT_REQUIRED=0" in output:
        reboot_required = False
    if public_status == "success" and reboot_required is True:
        message = "Ubuntu-opdatering gennemført; genstart er påkrævet"
    return {
        "pending_os_update": status in SYSTEM_ACTIVE_STATUSES,
        "ubuntu_update_command_id": row.id,
        "ubuntu_update_status": public_status,
        "ubuntu_update_step": step,
        "ubuntu_update_message": message,
        "ubuntu_update_error": error,
        "ubuntu_update_started_at": row.claimed_at,
        "ubuntu_update_updated_at": row.completed_at or row.claimed_at or row.requested_at,
        "ubuntu_update_finished_at": row.completed_at,
        "ubuntu_update_progress": progress,
        "ubuntu_update_package_count": None,
        "ubuntu_update_reboot_required": reboot_required,
    }



def os_update_projection(session: Session, client_id: int) -> dict[str, Any]:
    return os_update_projection_from_command(
        latest_system_command(session, client_id, command_types={"update_os"})
    )


def firmware_update_projection_from_command(row: ClientCommand | None) -> dict[str, Any]:
    if row is None:
        return {
            "pending_firmware_update": False,
            "firmware_update_status": "ready",
            "firmware_update_message": None,
            "firmware_update_error": None,
            "firmware_update_started_at": None,
            "firmware_update_updated_at": None,
            "firmware_update_finished_at": None,
            "firmware_update_reboot_required": None,
        }
    status = _command_status(row)
    mapping = {
        "queued": ("requested", "Firmware-opdatering afventer System-agent"),
        "claimed": ("installing", "Firmware-opdatering kører"),
        "succeeded": ("success", "Firmware-opdatering gennemført"),
        "failed": ("error", "Firmware-opdatering fejlede"),
        "expired": ("error", "Firmware-opdateringskommando udløb"),
        "cancelled": ("error", "Firmware-opdateringskommando blev annulleret"),
    }
    public_status, message = mapping.get(status, ("error", "Firmware-opdateringsstatus er ukendt"))
    error = (row.error_message or row.error_code) if public_status == "error" else None
    result = row.result if isinstance(row.result, dict) else {}
    output = str(result.get("output") or "")
    reboot_required: bool | None = None
    if "CLIENTFLOW_REBOOT_REQUIRED=1" in output:
        reboot_required = True
    elif "CLIENTFLOW_REBOOT_REQUIRED=0" in output:
        reboot_required = False
    if public_status == "success" and reboot_required:
        message = "Firmware-opdatering gennemført; genstart er gennemført"
    return {
        "pending_firmware_update": status in SYSTEM_ACTIVE_STATUSES,
        "firmware_update_status": public_status,
        "firmware_update_message": message,
        "firmware_update_error": error,
        "firmware_update_started_at": row.claimed_at,
        "firmware_update_updated_at": row.completed_at or row.claimed_at or row.requested_at,
        "firmware_update_finished_at": row.completed_at,
        "firmware_update_reboot_required": reboot_required,
    }


def firmware_update_projection(session: Session, client_id: int) -> dict[str, Any]:
    return firmware_update_projection_from_command(
        latest_system_command(session, client_id, command_types={"update_firmware"})
    )

def power_projection_from_command(
    row: ClientCommand | None,
    *,
    current_boot_id: str | None,
    status_online: bool,
) -> dict[str, Any]:
    result = {
        "pending_reboot": False,
        "pending_shutdown": False,
        "state": None,
        "last_power_event": None,
        "last_power_event_at": None,
        "last_power_event_source": None,
        "last_reboot_started_at": None,
        "last_shutdown_started_at": None,
    }
    if row is None:
        return result
    status = _command_status(row)
    payload = row.payload if isinstance(row.payload, dict) else {}
    action = row.command_type
    if action == "reboot":
        requested_boot_id = str(payload.get("requested_boot_id") or "") or None
        observed_new_boot = bool(
            status == "succeeded"
            and requested_boot_id
            and current_boot_id
            and current_boot_id != requested_boot_id
        )
        # A terminally failed System command must remain failed in the immutable
        # command history. It must not, however, override the *current* client
        # state after Status has observed a different boot and the client is
        # online again. This also covers an unclaimed Control Room command that
        # expired while the machine independently performed a local reboot.
        # Do not attribute that reboot to the failed Control Room command:
        # leave its power-event fields empty so the read projection can retain
        # the separately verified local power observation, when available.
        # A fresh authenticated Status heartbeat proves the *current* boot
        # has recovered, even while a broker receipt is still pending. Do not
        # present a running host as rebooting for five minutes. Do not label
        # the command successful until the broker confirms its journal entry.
        boot_recovered_without_receipt = bool(
            status in SYSTEM_ACTIVE_STATUSES
            and status_online
            and requested_boot_id
            and current_boot_id
            and current_boot_id != requested_boot_id
        )
        if boot_recovered_without_receipt:
            result["state"] = "normal"
            return result
        recovered_after_failed_command = bool(
            status in {"failed", "expired", "cancelled"}
            and status_online
            and requested_boot_id
            and current_boot_id
            and current_boot_id != requested_boot_id
        )
        if recovered_after_failed_command:
            result["state"] = "normal"
            return result
        pending = status in SYSTEM_ACTIVE_STATUSES or (status == "succeeded" and not observed_new_boot)
        result["pending_reboot"] = pending
        result["state"] = "rebooting" if pending else ("error" if status in {"failed", "expired", "cancelled"} else "normal")
        result["last_power_event"] = "reboot_requested" if status == "queued" else "reboot_started"
        if observed_new_boot:
            result["last_power_event"] = "boot_completed"
        result["last_reboot_started_at"] = row.claimed_at or row.requested_at
    else:
        # systemctl --no-block poweroff returning successfully proves only that
        # systemd accepted the request. Canonical Status liveness must observe
        # either the host offline or, after a later physical power-on, a new
        # boot-id. The latter prevents an old successful shutdown from becoming
        # "pending" again when the machine comes back online.
        requested_boot_id = str(payload.get("requested_boot_id") or "") or None
        observed_offline = status == "succeeded" and not status_online
        observed_boot_after_shutdown = bool(
            status == "succeeded"
            and requested_boot_id
            and current_boot_id
            and current_boot_id != requested_boot_id
        )
        shutdown_complete = observed_offline or observed_boot_after_shutdown
        pending = status in SYSTEM_ACTIVE_STATUSES or (status == "succeeded" and not shutdown_complete)
        result["pending_shutdown"] = pending
        if status in {"failed", "expired", "cancelled"}:
            result["state"] = "error"
        elif observed_boot_after_shutdown:
            result["state"] = "normal"
        elif status in SYSTEM_ACTIVE_STATUSES | {"succeeded"}:
            result["state"] = "shutdown"
        result["last_power_event"] = "shutdown_requested" if status == "queued" else "shutdown_started"
        if observed_offline:
            result["last_power_event"] = "shutdown_completed"
        if observed_boot_after_shutdown:
            result["last_power_event"] = "boot_after_shutdown"
        result["last_shutdown_started_at"] = row.claimed_at or row.requested_at
    result["last_power_event_at"] = row.completed_at or row.claimed_at or row.requested_at
    result["last_power_event_source"] = str(payload.get("source") or "system_command")[:80]
    return result


def power_projection(
    session: Session,
    client_id: int,
    *,
    current_boot_id: str | None,
    status_online: bool,
) -> dict[str, Any]:
    return power_projection_from_command(
        latest_system_command(session, client_id, command_types={"reboot", "shutdown"}),
        current_boot_id=current_boot_id,
        status_online=status_online,
    )


def load_latest_system_projection_commands(
    session: Session,
    client_ids: list[int],
) -> dict[int, dict[str, ClientCommand | None]]:
    """Load the latest power/update/local command per client in one query.

    ``row_number()`` keeps the result bounded to at most four rows per client
    while preserving the exact existing ordering: newest ``requested_at`` and
    then newest command id. The four projection command groups are disjoint.
    """
    ids = sorted({int(client_id) for client_id in client_ids})
    if not ids:
        return {}

    projection_kind = case(
        (ClientCommand.command_type.in_(("reboot", "shutdown")), "power"),
        (ClientCommand.command_type == "update_os", "os_update"),
        (ClientCommand.command_type == "update_firmware", "firmware_update"),
        (ClientCommand.command_type.in_(tuple(LOCAL_MANAGEMENT_COMMANDS)), "local_management"),
        else_="other",
    )
    ranked = (
        select(
            ClientCommand.id.label("command_id"),
            func.row_number()
            .over(
                partition_by=(ClientCommand.client_id, projection_kind),
                order_by=(ClientCommand.requested_at.desc(), ClientCommand.id.desc()),
            )
            .label("projection_rank"),
        )
        .where(
            ClientCommand.client_id.in_(ids),
            ClientCommand.domain == SYSTEM_DOMAIN,
            ClientCommand.command_type.in_(tuple(SYSTEM_COMMAND_TYPES)),
        )
        .subquery()
    )
    latest_ids = select(ranked.c.command_id).where(ranked.c.projection_rank == 1)
    rows = session.exec(select(ClientCommand).where(ClientCommand.id.in_(latest_ids))).all()

    result: dict[int, dict[str, ClientCommand | None]] = {
        client_id: {"power": None, "os_update": None, "firmware_update": None, "local_management": None}
        for client_id in ids
    }
    for row in rows:
        if row.command_type in {"reboot", "shutdown"}:
            kind = "power"
        elif row.command_type == "update_os":
            kind = "os_update"
        elif row.command_type == "update_firmware":
            kind = "firmware_update"
        elif row.command_type in LOCAL_MANAGEMENT_COMMANDS:
            kind = "local_management"
        else:
            continue
        result[int(row.client_id)][kind] = row
    return result

def apply_status_power_observation(
    session: Session,
    *,
    client_id: int,
    status_payload: dict[str, Any] | None,
    boot_id: str | None,
    client: Client | None = None,
) -> None:
    """Persist canonical Status boot evidence and bounded local power attribution.

    Status is the only liveness/boot authority.  The optional local_power_event
    is accepted solely as provenance for a transition that happened outside the
    canonical System command queue.  It can never create/complete a System
    command or change pending System state.
    """
    if client is None:
        client = session.get(Client, client_id)
    if client is None or int(getattr(client, "id", 0) or 0) != int(client_id):
        return
    current_boot = str(boot_id or "")
    if not current_boot or len(current_boot) > 128:
        return

    now = utcnow()
    if str(getattr(client, "last_boot_id", "") or "") != current_boot:
        client.last_boot_id = current_boot
        client.last_boot_at = now

    payload = status_payload if isinstance(status_payload, dict) else {}
    event = payload.get("local_power_event")
    if not isinstance(event, dict):
        session.add(client)
        return

    try:
        schema_version = int(event.get("schema_version", 0) or 0)
    except (TypeError, ValueError):
        schema_version = 0
    if (
        schema_version != 1
        or str(event.get("source") or "") != "local"
        or str(event.get("event") or "") not in {"reboot_completed", "boot_after_shutdown"}
        or str(event.get("action") or "") not in {"reboot", "shutdown"}
    ):
        session.add(client)
        return
    expected_event = "reboot_completed" if event.get("action") == "reboot" else "boot_after_shutdown"
    if event.get("event") != expected_event:
        session.add(client)
        return
    try:
        uuid.UUID(str(event.get("event_id") or ""))
    except ValueError:
        session.add(client)
        return
    previous_boot = str(event.get("previous_boot_id") or "")
    observed_boot = str(event.get("observed_boot_id") or "")
    if (
        not previous_boot
        or not observed_boot
        or len(previous_boot) > 128
        or len(observed_boot) > 128
        or previous_boot == current_boot
        or observed_boot != current_boot
    ):
        session.add(client)
        return
    try:
        started = datetime.fromisoformat(str(event.get("started_at") or "").replace("Z", "+00:00"))
    except ValueError:
        session.add(client)
        return
    if started.tzinfo is not None:
        started = started.astimezone(timezone.utc).replace(tzinfo=None)

    # Reject nonsensical/future evidence and ancient stale markers. A local
    # shutdown can legitimately remain powered off for weeks, so retain a
    # generous 180-day bound.
    if started > now + timedelta(minutes=5) or started < now - timedelta(days=180):
        session.add(client)
        return

    client.last_power_event = expected_event
    client.last_power_event_source = "local"
    client.last_power_event_at = now
    if expected_event == "reboot_completed":
        client.last_reboot_started_at = started
    else:
        client.last_shutdown_started_at = started
    session.add(client)

