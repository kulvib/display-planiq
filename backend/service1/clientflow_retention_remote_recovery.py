"""Dedicated, limited System-broker recovery transport.

No general System action bypasses the retention interlock. This producer
only accepts an exact recoverable reservation and an approved human actor.
The short-lived code never enters browser responses or plaintext queue rows.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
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
ROLLBACK_RECOVERY_ENABLED = "CLIENTFLOW_STABLE_ROLLBACK_RECOVERY_ENABLED"
ROLLBACK_RECOVERY_RELEASE = "CLIENTFLOW_STABLE_ROLLBACK_RECOVERY_RELEASE_ID"
ROLLBACK_RECOVERY_BUNDLE = "CLIENTFLOW_STABLE_ROLLBACK_RECOVERY_BUNDLE_SHA256"


def rollback_recovery_release():
    """Global, explicitly reviewed ordinary release pin. Default closed.

    The registry authenticates bundle identity; the separate operator gate
    must remain disabled until independent System runtime physical acceptance.
    This is not a client allowlist, rollback-signing gate or deletion permit.
    """
    if os.environ.get(ROLLBACK_RECOVERY_ENABLED, "false").strip().lower() != "true":
        return None
    release_id = os.environ.get(ROLLBACK_RECOVERY_RELEASE, "")
    bundle = os.environ.get(ROLLBACK_RECOVERY_BUNDLE, "")
    if not re.fullmatch(r"clientflow-\d+\.\d+\.\d+-seq-[1-9]\d*", release_id) or not re.fullmatch(r"[a-f0-9]{64}", bundle):
        return None
    from .clientflow_managed_release_registry import load_registry, release_record
    try:
        registry = load_registry()
        if release_id not in registry["retained_release_ids"]:
            return None
        snapshot = release_record(registry, release_id)["snapshot"]
        return snapshot if snapshot["bundle_sha256"] == bundle else None
    except (ValueError, RuntimeError, OSError, KeyError, TypeError):
        return None


def _rollback_generation_matches(payload, snapshot):
    if not isinstance(payload, dict) or not isinstance(snapshot, dict):
        return False
    observed = payload.get("stable_system_runtime_observation")
    if (not isinstance(observed, dict)
            or set(observed) != {"generation", "broker_matches", "recovery_channel_authorized"}
            or observed["broker_matches"] is not True
            or observed["recovery_channel_authorized"] is not False):
        return False
    generation = observed["generation"]
    return bool(isinstance(generation, dict)
        and set(generation) == {"schema_version", "release_id", "release_sequence", "manifest_sha256",
                                "bundle_sha256", "prepared_runtime_sha256"}
        and type(generation["schema_version"]) is int and generation["schema_version"] == 1
        and generation["release_id"] == snapshot["target_release_id"]
        and type(generation["release_sequence"]) is int
        and generation["release_sequence"] == snapshot["target_release_sequence"]
        and generation["bundle_sha256"] == snapshot["bundle_sha256"]
        and all(isinstance(generation[k], str) and re.fullmatch(r"[a-f0-9]{64}", generation[k])
                for k in ("manifest_sha256", "prepared_runtime_sha256")))


def _channel(session, client_id, *, operation_kind="retention"):
    retention.require(operation_kind in {"retention", "rollback"}, "Unknown recovery channel kind")
    approved = rollback_recovery_release() if operation_kind == "rollback" else None
    if operation_kind == "rollback" and approved is None:
        return False
    status = latest_system_status(session, client_id)
    credential = session.exec(select(ClientDomainCredential).where(
        ClientDomainCredential.client_id == client_id, ClientDomainCredential.domain == "system",
        ClientDomainCredential.revoked_at.is_(None))).one_or_none()
    return bool(credential is not None and system_status_has_broker(status)
                and status.credential_id == credential.id
                and (status.status_payload.get("retention_recovery_protocol") == 1 if operation_kind == "retention" else
                     _rollback_generation_matches(status.status_payload, approved))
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
    """Require the reviewed global release gate and exact pending operation.

    The observation is a transport prerequisite, never rollback or closure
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


def rollback_status(session, *, client_id, operation):
    """Credential recovery projection only. Never infer rollback completion."""
    from . import clientflow_managed_rollback_preparation as rollback
    from .clientflow_operation_recovery_identity import require_revoked_predecessor
    doc = operation["request"]
    operation_id, request_hash = doc["operation_id"], operation["request_sha256"]
    row, body = rollback._get(session, client_id, operation_id)
    retention._require_client_scope(session, doc)
    active = (rollback.pending(session, client_id=client_id) == operation_id
              and retention.pending_reservation(session, client_id=client_id) is None)
    channel = bool(active and _channel(session, client_id, operation_kind="rollback"))
    idle = bool(channel and active_system_command(session, client_id) is None)
    prior = _latest(session, client_id, operation_id, ROLLBACK_PREPARE)
    install = _latest(session, client_id, operation_id, ROLLBACK_INSTALL)
    prepared = _prepared(prior, doc, request_hash, operation_kind="rollback")
    bound = _active_bound(session, client_id, operation_id, prepared, operation_kind="rollback")
    can_recover = False
    if idle and bound is None:
        normalized = retention._recovery_view(row, "rollback")
        try:
            require_revoked_predecessor(session, client_id=client_id, original_id=row.credential_id,
                bound_successor=lambda cid: retention.recovery_binding_matches(session,row,normalized,cid),
                require=retention.require)
            can_recover = True
        except retention.RetentionReservationDenied:
            pass
    installed = bool(bound is not None and _phase(install) == "succeeded"
        and isinstance(install.payload, dict) and install.payload.get("request_sha256") == request_hash
        and install.payload.get("key_id") == bound.key_id
        and install.result == {"status":"recovery_credential_installed","client_id":client_id,
                               "operation_id":operation_id,"key_id":bound.key_id,
                               "credential_id":bound.id,"rollback_completed":False})
    return {"operation_id": operation_id, "request_sha256": request_hash, "channel_available": channel,
            "prepare_state": _phase(prior), "install_state": _phase(install),
            "can_prepare": bool(idle and can_recover and not prepared),
            "can_authorize": bool(idle and can_recover and prepared),
            "can_resume": bool(idle and bound is not None and not installed),
            "credential_install_reported": installed, "rollback_authorized": False}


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
