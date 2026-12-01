"""Dedicated, limited System-broker recovery transport.

No general System action bypasses the retention interlock. This producer
only accepts an exact recoverable reservation and an approved human actor.
The short-lived code never enters browser responses or plaintext queue rows.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import uuid
from datetime import timedelta

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from sqlmodel import select

from . import clientflow_retention_reservation as retention
from .client_domain_models import ClientCommand, ClientDomainCredential
from .clientflow_update_auth import create_provisioning_token
from .clientflow_update_models import ClientFlowUpdateCredential, ClientFlowDeploymentEvent
from .models import Client
from .system_control import (_active_system_encryption_key, active_system_command, latest_system_status,
                             lock_system_client, system_status_has_broker, utcnow)
from .realtime_wakeup import queue_wakeup_after_commit, queue_release_admin_wakeup

PREPARE = "retention_recovery_prepare"
INSTALL = "retention_recovery_install"
LABEL = b"clientflow-retention-recovery-v1"
ROLLBACK_LABEL = b"clientflow-rollback-recovery-v1"
ROLLBACK_PREPARE = "rollback_recovery_prepare"
ROLLBACK_INSTALL = "rollback_recovery_install"


def _channel(session, client_id, *, operation_kind="retention"):
    retention.require(operation_kind in {"retention", "rollback"}, "Unknown recovery channel kind")
    status = latest_system_status(session, client_id)
    credential = session.exec(select(ClientDomainCredential).where(
        ClientDomainCredential.client_id == client_id, ClientDomainCredential.domain == "system",
        ClientDomainCredential.revoked_at.is_(None))).one_or_none()
    return bool(credential is not None and system_status_has_broker(status)
                and status.credential_id == credential.id
                and (status.status_payload.get("retention_recovery_protocol") == 1 if operation_kind == "retention" else
                     type(status.status_payload.get("rollback_recovery_protocol")) is int
                     and status.status_payload["rollback_recovery_protocol"] == 1
                     and status.status_payload.get("stable_rollback_recovery") is True)
                and status.reported_at >= utcnow() - timedelta(minutes=10))


def _latest(session, client_id, operation_id, action):
    return session.exec(select(ClientCommand).where(
        ClientCommand.client_id == client_id, ClientCommand.domain == "system",
        ClientCommand.command_type == action,
        ClientCommand.payload["operation_id"].as_string() == operation_id)
        .order_by(ClientCommand.requested_at.desc(), ClientCommand.id.desc()).limit(1)).first()


def _phase(row):
    if row is None:
        return "not_requested"
    if row.status in {"queued", "claimed"} and row.expires_at <= utcnow():
        return "expired"
    return row.status


def _prepared(row, document, reservation_sha256, *, operation_kind="retention"):
    hash_field = "request_sha256" if operation_kind == "rollback" else "reservation_sha256"
    result = row.result if row is not None else None
    if (_phase(row) != "succeeded" or not isinstance(result, dict)
            or set(result) != {"status", "client_id", "operation_id", "key_id", "credential_installed"}
            or result["status"] != "recovery_key_prepared" or result["credential_installed"] is not False
            or result["client_id"] != document["client_id"] or result["operation_id"] != document["operation_id"]
            or not isinstance(row.payload, dict) or row.payload.get(hash_field) != reservation_sha256
            or not isinstance(result["key_id"], str) or not re.fullmatch(r"[a-f0-9]{32}", result["key_id"])):
        return None
    return result["key_id"]


def _active_bound(session, client_id, operation_id, key_id, *, operation_kind="retention"):
    row = session.get(ClientFlowDeploymentEvent, operation_id)
    if row is None or key_id is None:
        return None
    body = retention._recovery_view(row, operation_kind)
    if body["reservation"]["client_id"] != client_id:
        return None
    credential = session.exec(select(ClientFlowUpdateCredential).where(
        ClientFlowUpdateCredential.client_id == client_id,
        ClientFlowUpdateCredential.revoked_at.is_(None))).one_or_none()
    if credential is None or credential.key_id != key_id or not retention.recovery_binding_matches(session, row, body, credential.id):
        return None
    return credential


def status(session, operation):
    client_id, operation_id = operation["client_id"], operation["operation_id"]
    row = _latest(session, client_id, operation_id, PREPARE)
    install = _latest(session, client_id, operation_id, INSTALL)
    channel = _channel(session, client_id)
    idle = active_system_command(session, client_id) is None
    prepared = _prepared(row, operation, operation["reservation_sha256"])
    bound = _active_bound(session, client_id, operation_id, prepared)
    install_reported = bool(_phase(install) == "succeeded" and isinstance(install.result, dict)
                and install.result.get("status") == "recovery_credential_installed"
                and install.result.get("client_id") == client_id and install.result.get("operation_id") == operation_id
                and bound is not None and install.result.get("credential_id") == bound.id
                and install.result.get("key_id") == bound.key_id)
    return {"channel_available": channel, "prepare_state": _phase(row), "install_state": _phase(install),
            "can_prepare": bool(channel and idle and operation["can_recover_credential"] and not prepared),
            "can_authorize": bool(channel and idle and operation["can_recover_credential"] and prepared),
            "can_resume": bool(channel and idle and bound is not None and not install_reported),
            "credential_install_reported": install_reported,
            "deletion_authorized": False}


def _queue(session, *, client_id, operation_id, actor_user_id, action, payload, command_id, key_id=None, ttl=600):
    now = utcnow()
    command = ClientCommand(id=command_id, client_id=client_id, domain="system", command_type=action,
        schema_version=1, payload=payload, payload_encryption_key_id=key_id,
        idempotency_key=f"{action}:{operation_id}:{command_id}", requested_by_user_id=actor_user_id,
        requested_at=now, available_at=now, expires_at=now + timedelta(seconds=ttl), status="queued", max_attempts=3)
    session.add(command)
    session.flush()
    queue_wakeup_after_commit(session, domain="system", client_id=client_id)
    queue_release_admin_wakeup(session)
    return command


def _context(session, *, client_id, operation_id, reservation_sha256, actor_user_id):
    row, body, _ = retention.recovery_provision_context(session, client_id=client_id,
        operation_id=operation_id, reservation_sha256=reservation_sha256, actor_user_id=actor_user_id)
    retention.require(_channel(session, client_id), "Independent System recovery channel not verified")
    retention.require(active_system_command(session, client_id, for_update=True) is None,
                      "Another System command is pending")
    return row, body


def prepare(session, *, client_id, operation_id, reservation_sha256, actor_user_id):
    _, body = _context(session, client_id=client_id, operation_id=operation_id,
        reservation_sha256=reservation_sha256, actor_user_id=actor_user_id)
    prior = _latest(session, client_id, operation_id, PREPARE)
    if _prepared(prior, body["reservation"], reservation_sha256):
        return prior
    command_id = str(uuid.uuid4())
    return _queue(session, client_id=client_id, operation_id=operation_id, actor_user_id=actor_user_id,
        action=PREPARE, command_id=command_id,
        payload={"operation_id": operation_id, "reservation_sha256": reservation_sha256})


def _encrypt(session, *, client_id, binding, code, operation_kind="retention"):
    retention.require(operation_kind in {"retention", "rollback"}, "Unknown recovery envelope kind")
    if operation_kind == "rollback":
        retention.require(set(binding) == {"client_id", "command_id", "operation_id", "request_sha256", "key_id", "action"}
                          and binding["client_id"] == client_id and binding["action"] == "rollback_recovery_install",
                          "Rollback recovery envelope binding differs")
    else:
        retention.require(set(binding) == {"client_id", "command_id", "operation_id", "reservation_sha256", "key_id"}
                          and binding["client_id"] == client_id, "Retention recovery envelope binding differs")
    key = _active_system_encryption_key(session, client_id, for_update=True)
    public = serialization.load_pem_public_key(key.public_key_pem.encode("ascii"))
    retention.require(isinstance(public, rsa.RSAPublicKey) and public.key_size >= 2048,
                      "Independent encryption key invalid")
    digest = hashlib.sha256(json.dumps(binding, sort_keys=True, separators=(",", ":")).encode("ascii")).digest()
    ciphertext = public.encrypt(digest + code.encode("ascii"),
        padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=ROLLBACK_LABEL if operation_kind == "rollback" else LABEL))
    return {"algorithm": "RSA-OAEP-SHA256", "ciphertext_b64": base64.b64encode(ciphertext).decode("ascii")}, key.id


def authorize(session, *, client_id, operation_id, reservation_sha256, actor_user_id):
    lock_system_client(session, client_id)
    operation = retention.operator_status(session, client_id=client_id, operation_id=operation_id)["operation"]
    retention.require(operation["reservation_sha256"] == reservation_sha256, "Recovery reservation differs")
    current = status(session, operation)
    prior = _latest(session, client_id, operation_id, PREPARE)
    key_id = _prepared(prior, operation, reservation_sha256)
    retention.require(key_id is not None, "Verified local key preparation required")
    command_id = str(uuid.uuid4())
    if current["can_resume"]:
        # No new token or credential is minted. Only possession of the bound
        # replacement key permits the root helper to retrieve its receipt.
        from .models import User
        actor = session.get(User, actor_user_id)
        retention.require(actor is not None and actor.is_active is True and actor.is_superadmin is True,
                          "Active superadministrator required")
        return _queue(session, client_id=client_id, operation_id=operation_id, actor_user_id=actor_user_id,
            action=INSTALL, command_id=command_id,
            payload={"operation_id": operation_id, "reservation_sha256": reservation_sha256,
                     "key_id": key_id, "receipt_only": True})
    _, body = _context(session, client_id=client_id, operation_id=operation_id,
        reservation_sha256=reservation_sha256, actor_user_id=actor_user_id)
    token, code = create_provisioning_token(session, client=session.get(Client, client_id),
        created_by_user_id=actor_user_id, retention_operation_id=operation_id,
        reservation_sha256=reservation_sha256, expected_key_id=key_id)
    binding = {"client_id": client_id, "command_id": command_id, "operation_id": operation_id,
               "reservation_sha256": reservation_sha256, "key_id": key_id}
    encrypted, encryption_key_id = _encrypt(session, client_id=client_id, binding=binding, code=code)
    return _queue(session, client_id=client_id, operation_id=operation_id, actor_user_id=actor_user_id,
        action=INSTALL, command_id=command_id, key_id=encryption_key_id,
        payload={"operation_id": operation_id, "reservation_sha256": reservation_sha256,
                 "key_id": key_id, "encrypted_payload": encrypted}, ttl=540)


def _rollback_remote_context(session, *, client_id, operation_id, request_sha256, actor_user_id):
    """No route calls this until the stable System channel is physically proven.

    The capability is a transport prerequisite, never rollback or closure
    authority. All identity and reservation checks stay in the shared ledger.
    """
    from . import clientflow_managed_rollback_preparation as rollback
    lock_system_client(session, client_id)
    rollback._actor(session, actor_user_id)
    row, body = rollback._get(session, client_id, operation_id)
    retention._require_client_scope(session, body["request"])
    retention.require(body["request_sha256"] == request_sha256
                      and rollback.pending(session, client_id=client_id) == operation_id
                      and retention.pending_reservation(session, client_id=client_id) is None,
                      "Exact pending rollback recovery required")
    retention.require(_channel(session, client_id, operation_kind="rollback"),
                      "Independent stable rollback recovery channel not verified")
    retention.require(active_system_command(session, client_id, for_update=True) is None,
                      "Another System command is pending")
    return row, body


def prepare_rollback(session, *, client_id, operation_id, request_sha256, actor_user_id):
    _, body = _rollback_remote_context(session, client_id=client_id, operation_id=operation_id,
                                       request_sha256=request_sha256, actor_user_id=actor_user_id)
    retention.recovery_provision_context(session, client_id=client_id, operation_id=operation_id,
        reservation_sha256=request_sha256, actor_user_id=actor_user_id, operation_kind="rollback")
    prior = _latest(session, client_id, operation_id, ROLLBACK_PREPARE)
    if _prepared(prior, body["request"], request_sha256, operation_kind="rollback"):
        return prior
    return _queue(session, client_id=client_id, operation_id=operation_id, actor_user_id=actor_user_id,
        action=ROLLBACK_PREPARE, command_id=str(uuid.uuid4()),
        payload={"operation_id": operation_id, "request_sha256": request_sha256})


def authorize_rollback(session, *, client_id, operation_id, request_sha256, actor_user_id):
    _, body = _rollback_remote_context(session, client_id=client_id, operation_id=operation_id,
                                       request_sha256=request_sha256, actor_user_id=actor_user_id)
    prior = _latest(session, client_id, operation_id, ROLLBACK_PREPARE)
    key_id = _prepared(prior, body["request"], request_sha256, operation_kind="rollback")
    retention.require(key_id is not None, "Verified local rollback key preparation required")
    bound = _active_bound(session, client_id, operation_id, key_id, operation_kind="rollback")
    command_id = str(uuid.uuid4())
    payload = {"operation_id": operation_id, "request_sha256": request_sha256, "key_id": key_id}
    if bound is not None:
        previous = _latest(session, client_id, operation_id, ROLLBACK_INSTALL)
        expected = {"status": "recovery_credential_installed", "client_id": client_id,
                    "operation_id": operation_id, "key_id": key_id, "credential_id": bound.id,
                    "rollback_completed": False}
        if (_phase(previous) == "succeeded" and previous.result == expected
                and all(previous.payload.get(k) == v for k, v in payload.items())):
            return previous
        # Receipt-only recovery: never create another credential or permit.
        return _queue(session, client_id=client_id, operation_id=operation_id, actor_user_id=actor_user_id,
            action=ROLLBACK_INSTALL, command_id=command_id, payload={**payload, "receipt_only": True})
    retention.recovery_provision_context(session, client_id=client_id, operation_id=operation_id,
        reservation_sha256=request_sha256, actor_user_id=actor_user_id, operation_kind="rollback")
    _, code = create_provisioning_token(session, client=session.get(Client, client_id),
        created_by_user_id=actor_user_id, rollback_operation_id=operation_id,
        reservation_sha256=request_sha256, expected_key_id=key_id)
    binding = {**payload, "client_id": client_id, "command_id": command_id, "action": ROLLBACK_INSTALL}
    encrypted, encryption_key_id = _encrypt(session, client_id=client_id, binding=binding,
                                              code=code, operation_kind="rollback")
    return _queue(session, client_id=client_id, operation_id=operation_id, actor_user_id=actor_user_id,
        action=ROLLBACK_INSTALL, command_id=command_id, key_id=encryption_key_id,
        payload={**payload, "encrypted_payload": encrypted}, ttl=540)


def wake_after_result(session, *, client_id, command_id):
    row = session.get(ClientCommand, command_id)
    if row is not None and row.client_id == client_id and row.domain == "system" and row.command_type in {PREPARE, INSTALL, ROLLBACK_PREPARE, ROLLBACK_INSTALL}:
        queue_release_admin_wakeup(session)
