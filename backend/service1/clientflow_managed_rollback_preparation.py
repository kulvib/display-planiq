"""Default-closed preparation of a managed rollback, NOT a signing authority.

An append-only operation anchors the exact approved predecessor and current
credential. A preparation may be cancelled because this protocol cannot
issue or deliver a permit. The local coordinator must be held before reporting
the observed installed pair; neither expiry nor network failure releases it.
"""
from __future__ import annotations

import os
import uuid
from copy import deepcopy

from sqlalchemy import exists, or_
from sqlalchemy.orm import aliased
from sqlmodel import select

from .clientflow_deployments import append_event
from .clientflow_local_retention_review import LocalRetentionReviewRequest, digest
from .clientflow_retention_protocol import Strict, Hash, OperationID
from .clientflow_update_models import ClientFlowDeployment, ClientFlowDeploymentEvent, ClientFlowUpdateCredential
from .clientflow_release_admin_models import ClientFlowReleaseControl
from .models import Client, User
from .system_control import lock_system_client

REQUESTED = "managed_rollback_preparation_requested"
PREPARED = "managed_rollback_preparation_observed"
CANCELLED = "managed_rollback_preparation_cancelled"
CANCEL_ACK = "managed_rollback_cancellation_acknowledged"
CLOSED = "managed_rollback_execution_closed"
NAMESPACE = uuid.UUID("da540145-9d99-4c25-98dc-e056bf0b1667")
FLAG = "CLIENTFLOW_MANAGED_ROLLBACK_PREPARATION_ENABLED"
CHECKS = frozenset({"approved_client", "operation_quiescence", "active_update_identity",
    "registered_predecessor", "fresh_source_status", "immutable_source_trust",
    "source_accepts_signed_rollback", "configured_signer", "pinned_signer_and_policy"})


class PreparationDenied(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise PreparationDenied(reason)


def enabled():
    return os.environ.get(FLAG, "false").strip().lower() == "true"


def event_id(kind, operation_id):
    require(isinstance(operation_id, str), "Invalid rollback operation")
    try:
        require(str(uuid.UUID(operation_id)) == operation_id, "Invalid rollback operation")
    except (ValueError, TypeError, AttributeError) as exc:
        raise PreparationDenied("Invalid rollback operation") from exc
    return str(uuid.uuid5(NAMESPACE, kind + ":" + operation_id))


def coordination_id(operation_id):
    # The future signed permit must use the exact operation ID. This is the
    # existing client's deterministic manual-rollback coordinator identity.
    event_id(PREPARED, operation_id)
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "planiq-display:manual-rollback:v1:permit:" + operation_id))


class LocalPreparation(Strict):
    operation_id: OperationID
    coordination_id: OperationID
    request_sha256: Hash
    inventory: LocalRetentionReviewRequest
    state_sha256: Hash


def _pending_query(*, client_id=None, inventory=False, fenced_only=False):
    row = aliased(ClientFlowDeploymentEvent)
    closure = aliased(ClientFlowDeploymentEvent)
    ack = aliased(ClientFlowDeploymentEvent)
    closed = exists(select(closure.id).join(ack, ack.id == row.payload["request"]["cancellation_ack_event_id"].as_string()).where(
        closure.id == row.payload["request"]["cancellation_event_id"].as_string(),
        closure.deployment_id == row.deployment_id,
        closure.credential_id == row.credential_id,
        closure.event_type == CANCELLED,
        closure.received_at >= row.received_at,
        closure.payload["operation_id"].as_string() == row.id,
        closure.payload["request_sha256"].as_string() == row.payload["request_sha256"].as_string(),
        ack.deployment_id == row.deployment_id,
        ack.credential_id == row.credential_id,
        ack.event_type == CANCEL_ACK,
        ack.received_at >= closure.received_at,
        ack.payload["operation_id"].as_string() == row.id,
        ack.payload["request_sha256"].as_string() == row.payload["request_sha256"].as_string(),
        ack.payload["cancellation_event_id"].as_string() == closure.id,
        ack.payload["local_claim_released"].as_boolean().is_(True),
    )).correlate(row)
    completed = aliased(ClientFlowDeploymentEvent)
    finished = exists(select(completed.id).where(
        completed.id == row.payload["request"]["closure_event_id"].as_string(),
        completed.deployment_id == row.deployment_id,
        completed.credential_id == row.credential_id,
        completed.event_type == CLOSED,
        completed.received_at >= row.received_at,
        completed.payload["operation_id"].as_string() == row.id,
        completed.payload["request_sha256"].as_string() == row.payload["request_sha256"].as_string(),
        completed.payload["closure_authorized"].as_boolean().is_(True),
        completed.payload["local_claim_released"].as_boolean().is_(True),
    )).correlate(row)
    query = (select(row, ClientFlowDeployment.client_id) if inventory else select(row.id))
    query = query.join(ClientFlowDeployment, ClientFlowDeployment.id == row.deployment_id).where(
        row.event_type == REQUESTED, ~closed, ~finished)
    if fenced_only:
        from .clientflow_rollback_models import ClientFlowRollbackPermit
        # A permit or its durable fence is sufficient to occupy capacity.
        # Neither expiry, reported result, nor revocation releases a slot.
        fence = aliased(ClientFlowDeploymentEvent)
        issued = exists(select(fence.id).where(
            fence.deployment_id == row.deployment_id,
            fence.event_type == "managed_rollback_execution_fenced",
            fence.payload["operation_id"].as_string() == row.id,
        )).correlate(row)
        permit = exists(select(ClientFlowRollbackPermit.id).where(
            ClientFlowRollbackPermit.id == row.id,
        )).correlate(row)
        query = query.where(or_(issued, permit))
    if client_id is not None:
        query = query.where(ClientFlowDeployment.client_id == client_id)
    if inventory:
        query = query.order_by(row.received_at, row.id)
    return query


def pending(session, *, client_id=None):
    return session.exec(_pending_query(client_id=client_id).limit(1)).first()


# Intentionally conservative initial capacity. Not a measured throughput limit.
MAX_CONCURRENT_ROLLBACKS = 4


def rollback_execution_has_capacity(session):
    """Call under the singleton release-control lock before issuing a permit."""
    occupied = session.exec(_pending_query(fenced_only=True).limit(MAX_CONCURRENT_ROLLBACKS)).all()
    return len(occupied) < MAX_CONCURRENT_ROLLBACKS


def rollback_execution_capacity(session):
    """Read-only advisory capacity; never a grant or an execution queue."""
    occupied = session.exec(_pending_query(fenced_only=True).limit(1001)).all()
    return {"limit": MAX_CONCURRENT_ROLLBACKS, "occupied": min(len(occupied), 1000),
            "complete": len(occupied) <= 1000, "rollback_authorized": False}


def pending_rollback_inventory(session, *, include_queue=False):
    """Bounded, non-authorizing view of the same durable reservation predicate.

    No per-client locks, signing, or inferred release state. A pending row
    includes cancellation or cleanup awaiting authenticated closure.
    """
    rows = session.exec(_pending_query(inventory=True).limit(1001)).all()
    result = []
    clients = set()
    try:
        for row, client_id in rows[:1000]:
            body = _view(row)
            doc = body["request"]
            require(type(client_id) is int and client_id > 0 and doc["client_id"] == client_id
                    and client_id not in clients, "Ambiguous pending rollback inventory")
            source, target = doc["source"], doc["target"]
            require(type(source["target_release_sequence"]) is int
                    and type(target["target_release_sequence"]) is int
                    and source["target_release_sequence"] > target["target_release_sequence"],
                    "Invalid pending rollback transition")
            # The digest-bound request is the only source of this display
            # field. Never infer it from retention, version or availability.
            installation_source = doc.get("installation_source")
            require((doc.get("schema_version") == 2 and installation_source in ("server", "local"))
                    or (doc.get("schema_version") in (None, 1) and installation_source is None),
                    "Invalid pending rollback installation source")
            clients.add(client_id)
            result.append({"client_id": client_id, "operation_id": row.id,
                "organization_id": doc["organization_id"],
                "source_release_id": source["target_release_id"],
                "target_release_id": target["target_release_id"],
                "installation_source": installation_source})
    except (ValueError, KeyError, TypeError, AttributeError):
        result = []
        complete = False
    else:
        complete = len(rows) <= 1000
    response = {"pending_rollbacks_complete": complete, "pending_rollbacks": result}
    if include_queue:
        response["rollback_queue"] = _queue_projection(session, rows, complete=complete)
    return response


def _queue_projection(session, rows, *, complete):
    """Bounded advisory view of the existing demand-driven operation journal.

    Not an admission decision. No strict FIFO ordering: offline clients must
    not block other clients. Every actual grant still rechecks the full proof,
    actor, client, expiry, artifact and locked capacity.
    """
    from . import clientflow_managed_rollback_authority as authority
    from .clientflow_rollback_models import ClientFlowRollbackPermit
    from .clientflow_managed_rollback_delivery import delivery_enabled
    now = authority._now()
    response = {"complete": False, "observed_at": now, "delivery_enabled": delivery_enabled(),
                "rollback_authorized": False, "entries": []}
    if not complete:
        return response
    entries = []
    kinds = (PREPARED, CANCELLED, authority.APPROVED, authority.ISSUED)
    try:
        # Primary-key batch lookups, no per-client polling. Keep bound
        # parameters below conservative SQLite as well as PostgreSQL limits.
        for start in range(0, len(rows), 100):
            chunk = rows[start:start+100]
            ids = [event_id(kind, row.id) for row, _ in chunk for kind in kinds]
            markers = {event.id: event for event in session.exec(select(ClientFlowDeploymentEvent)
                        .where(ClientFlowDeploymentEvent.id.in_(ids))).all()}
            permits = set(session.exec(select(ClientFlowRollbackPermit.id).where(
                ClientFlowRollbackPermit.id.in_([row.id for row, _ in chunk]))).all())
            for row, client_id in chunk:
                body = _view(row)
                found = {}
                for kind in kinds:
                    marker = markers.get(event_id(kind, row.id))
                    if marker is not None:
                        _validate_marker(session, row, body, kind, marker)
                        if kind in (authority.APPROVED, authority.ISSUED):
                            authority._validate_authority_marker(marker, kind, body["request"])
                    found[kind] = marker
                proof, approval = found[PREPARED], found[authority.APPROVED]
                fence, cancellation = found[authority.ISSUED], found[CANCELLED]
                require(approval is None or (proof is not None
                    and approval.payload["proof_sha256"] == proof.payload["proof_sha256"]),
                    "Rollback queue approval differs")
                if fence is not None:
                    require(approval is not None and row.id in permits
                        and fence.payload["proof_sha256"] == proof.payload["proof_sha256"]
                        and fence.payload["approval_sha256"] == digest(approval.payload),
                        "Rollback queue fence differs")
                if row.id in permits:
                    # Do not present an unbound permit as an available slot.
                    require(fence is not None, "Rollback queue permit lacks fence")
                expires = approval.payload["expires_at"] if approval is not None else None
                if cancellation is not None:
                    state = "cancellation_pending"
                elif fence is not None:
                    state = "fenced"
                elif approval is not None:
                    state = "approval_expired" if expires <= now else "approved_waiting"
                else:
                    state = "awaiting_approval" if proof is not None else "awaiting_client"
                entries.append({"client_id": client_id, "operation_id": row.id,
                                "state": state, "approval_expires_at": expires})
    except (ValueError, KeyError, TypeError, AttributeError):
        return response
    return {**response, "complete": True, "entries": entries}


def _actor(session, actor_user_id):
    actor = session.exec(select(User).where(User.id == actor_user_id)
        .execution_options(populate_existing=True).with_for_update()).one_or_none()
    require(actor is not None and actor.is_active is True and actor.is_superadmin is True,
            "Active superadministrator required")
    return actor


def _identity(session, client_id, credential_id=None):
    client = session.get(Client, client_id)
    require(client is not None, "Rollback client missing")
    session.refresh(client)
    require(client.status == "approved" and client.deleted_at is None, "Rollback client not approved")
    credentials = session.exec(select(ClientFlowUpdateCredential).where(
        ClientFlowUpdateCredential.client_id == client_id,
        ClientFlowUpdateCredential.revoked_at.is_(None)).limit(2)).all()
    require(len(credentials) == 1 and (credential_id is None or credentials[0].id == credential_id),
            "Rollback Update identity differs")
    return client, credentials[0]


def _view(row):
    require(row is not None and row.event_type == REQUESTED and isinstance(row.payload, dict)
            and set(row.payload) == {"request", "request_sha256"}, "Rollback operation missing")
    body = row.payload
    doc = body["request"]
    require(isinstance(doc, dict) and doc.get("operation_id") == row.id
            and doc.get("deployment_id") == row.deployment_id
            and doc.get("credential_id") == row.credential_id
            and doc.get("cancellation_event_id") == event_id(CANCELLED, row.id)
            and doc.get("cancellation_ack_event_id") == event_id(CANCEL_ACK, row.id)
            and doc.get("closure_event_id") == event_id(CLOSED, row.id)
            and doc.get("preparation_event_id") == event_id(PREPARED, row.id)
            and doc.get("coordination_id") == coordination_id(row.id)
            and doc.get("rollback_authorized") is False
            and body["request_sha256"] == digest(doc), "Rollback request binding differs")
    from . import clientflow_machine_rollback as machine
    if machine.is_machine(doc):
        machine.validate_document(doc)
    elif "actor_user_id" in doc:
        require(type(doc["actor_user_id"]) is int and doc["actor_user_id"] > 0,
                "Rollback request actor differs")
    return deepcopy(body)


def _marker(session, row, body, kind):
    marker = session.get(ClientFlowDeploymentEvent, event_id(kind, row.id))
    if marker is not None:
        _validate_marker(session, row, body, kind, marker)
    return marker


def _validate_marker(session, row, body, kind, marker):
    if marker is not None:
        require(marker.event_type == kind and marker.deployment_id == row.deployment_id
                and marker.credential_id == row.credential_id and marker.received_at >= row.received_at
                and isinstance(marker.payload, dict)
                and marker.payload.get("operation_id") == row.id
                and marker.payload.get("request_sha256") == body["request_sha256"],
                "Rollback preparation marker differs")
        if kind == PREPARED:
            require(set(marker.payload) == {"operation_id", "request_sha256", "proof", "proof_sha256"}
                    and marker.payload["proof_sha256"] == digest(marker.payload["proof"]),
                    "Rollback preparation proof differs")
        elif kind == CANCELLED:
            if marker.payload.get("reason")=="expired_unstarted":
                from .clientflow_managed_rollback_expiry import expiry_marker_valid
                require(expiry_marker_valid(session,row,body,marker),"Rollback expiry cancellation differs")
            elif marker.payload.get("reason") == "selected_authorization_expired":
                from .clientflow_selected_rollback import valid_expiry_cancellation
                from .clientflow_rollback_models import ClientFlowRollbackPermit
                require(valid_expiry_cancellation(body["request"], marker.payload)
                        and session.get(ClientFlowRollbackPermit, row.id) is None,
                        "Selected expiry cancellation differs")
            else:
                require(set(marker.payload) == {"operation_id", "request_sha256", "actor_user_id"}
                        and type(marker.payload["actor_user_id"]) is int and marker.payload["actor_user_id"] > 0,
                        "Rollback cancellation differs")
    return marker


def _status(session, row, body):
    proof = _marker(session, row, body, PREPARED)
    closure = _marker(session, row, body, CANCELLED)
    result = {**body, "state": "cancelled" if closure else "prepared" if proof else "requested",
            "proof_sha256": proof.payload["proof_sha256"] if proof else None,
            "cancellation": deepcopy(closure.payload) if closure else None,
            "rollback_authorized": False}
    if closure is not None:
        ack = cancellation_ack(session,row,body,closure)
        if ack is not None:
            result["cancellation_ack"]=deepcopy(ack.payload)
    if closure is None and proof is not None:
        from .clientflow_managed_rollback_delivery import projection
        execution = projection(session,row,body)
        if execution is not None:
            result["execution"] = execution
    return result


def _get(session, client_id, operation_id):
    row = session.get(ClientFlowDeploymentEvent, operation_id)
    body = _view(row)
    require(body["request"]["client_id"] == client_id, "Rollback belongs to another client")
    return row, body


def _control(session):
    from . import clientflow_managed_rollout as managed
    row = session.exec(select(ClientFlowReleaseControl).where(
        ClientFlowReleaseControl.id == 1).execution_options(populate_existing=True).with_for_update()).one_or_none()
    require(row is not None, "Release control missing")
    stable = managed.require_managed_binding(managed.load_catalog(), row)
    return row, stable


def create(session, *, client_id, actor_user_id, source_id, target_id):
    from . import clientflow_managed_rollout as managed
    from .clientflow_rollback_readiness import review_managed_rollback
    from .clientflow_retention_reservation import require_no_pending
    from .clientflow_release_security_policy import read_release_security_policy
    require(enabled(), "Rollback preparation is disabled")
    lock_system_client(session, client_id)
    client, credential = _identity(session, client_id)
    prior = pending(session, client_id=client_id)
    if prior is not None:
        _actor(session, actor_user_id)
        row, body = _get(session, client_id, prior)
        doc = body["request"]
        require(row.credential_id == credential.id and doc["organization_id"] == client.organization_id
                and doc["source"]["target_release_id"] == source_id
                and doc["target"]["target_release_id"] == target_id, "Another rollback preparation is pending")
        return _status(session, row, body)
    require_no_pending(session, client_id=client_id)
    control, stable = _control(session)
    # Same lock order as approve/fence: client, release control, actor.
    _actor(session, actor_user_id)
    review = review_managed_rollback(session, client_id=client_id)
    require({item["id"] for item in review["checks"] if item["verified"] is True} == CHECKS
            and all(item["verified"] is True for item in review["checks"]), "Rollback readiness not verified")
    source, target = review["source"], review["target"]
    require(source["target_release_id"] == source_id and target["target_release_id"] == target_id
            and stable == source, "Rollback source or target changed")
    latest = managed.latest_order(session, client_id)
    require(latest is not None and latest.state == "succeeded", "Rollback installation anchor missing")
    operation_id = str(uuid.uuid4())
    doc = {"schema_version": 1, "operation_id": operation_id, "client_id": client_id,
           "organization_id": client.organization_id, "credential_id": credential.id,
           "deployment_id": latest.id, "actor_user_id": actor_user_id,
           "source": source, "target": target, "control_revision": control.revision,
           "registry_sha256": digest(managed.load_registry()),
           "security_policy_sha256": digest(read_release_security_policy()),
           "coordination_id": coordination_id(operation_id),
           "preparation_event_id": event_id(PREPARED, operation_id),
           "cancellation_event_id": event_id(CANCELLED, operation_id),
           "cancellation_ack_event_id": event_id(CANCEL_ACK, operation_id),
           "closure_event_id": event_id(CLOSED, operation_id), "rollback_authorized": False}
    body = {"request": doc, "request_sha256": digest(doc)}
    row = append_event(session, deployment_id=latest.id, credential_id=credential.id,
        event_type=REQUESTED, event_id=operation_id, payload=body)
    session.flush()
    return _status(session, row, body)


def require_reconciliation_identity(session,row,body,credential_id):
    from .clientflow_retention_reservation import rollback_recovery_binding_matches
    require(row.credential_id==credential_id or rollback_recovery_binding_matches(session,row,body,credential_id),
            "Rollback reconciliation identity differs")


def client_status(session, *, client_id, credential_id, operation_id=None, expire_selected=False):
    lock_system_client(session, client_id)
    client, _ = _identity(session, client_id, credential_id)
    if operation_id is None:
        operation_id = pending(session, client_id=client_id)
        if operation_id is not None and not enabled():
            pending_row,pending_body=_get(session,client_id,operation_id)
            from . import clientflow_machine_rollback as machine
            if (not machine.operation_enabled(pending_body["request"])
                    and _marker(session,pending_row,pending_body,CANCELLED) is None):
                operation_id=None
        if operation_id is None:
            return {"operation": None, "rollback_authorized": False}
    row, body = _get(session, client_id, operation_id)
    require_reconciliation_identity(session,row,body,credential_id)
    require(body["request"]["organization_id"] == client.organization_id,
            "Rollback credential or organization differs")
    if expire_selected:
        from .clientflow_selected_rollback import expire_unissued_order
        expire_unissued_order(session, row, body)
    return {"operation": _status(session, row, body), "rollback_authorized": False}


def operator_status(session, *, client_id, operation_id=None):
    lock_system_client(session, client_id)
    if operation_id is None:
        operation_id = pending(session, client_id=client_id)
    if operation_id is None:
        from .clientflow_managed_rollback_closure import historical_summary
        client=session.get(Client,client_id)
        require(client is not None,"Rollback client missing")
        return {"operation":None,"rollback_authorized":False,"last_completed":historical_summary(session,client)}
    row, body = _get(session, client_id, operation_id)
    client = session.get(Client, client_id)
    require(client is not None and client.organization_id == body["request"]["organization_id"],
            "Rollback organization differs")
    operation=_status(session,row,body)
    original=session.get(ClientFlowUpdateCredential,row.credential_id)
    active=session.exec(select(ClientFlowUpdateCredential.id).where(
        ClientFlowUpdateCredential.client_id==client_id,
        ClientFlowUpdateCredential.revoked_at.is_(None)).limit(2)).all()
    if original is not None and original.client_id==client_id and original.revoked_at is None and active==[row.credential_id]:
        state="original_active"
    elif original is not None and original.client_id==client_id and original.revoked_at is not None:
        state="original_revoked"
    else:
        state="identity_mismatch"
    return {"operation":operation,"rollback_authorized":False,
            "recovery":{"operation_id":row.id,"credential_state":state,
                "requires_recovery":state!="original_active" and operation.get("cancellation_ack") is None
                    and operation.get("execution",{}).get("state")!="closed",
                "automatic_recovery_available":False,"local_claim_verified":False}}


def _validate_inventory(doc, inventory):
    data = inventory.model_dump()
    records = {record["target_release_id"]: record for record in data["records"]}
    require(len(records) == len(data["records"])
            and len({r["target_release_sequence"] for r in records.values()}) == len(records),
            "Ambiguous local rollback inventory")
    for record in records.values():
        require(record["target_release_id"] ==
                f"clientflow-{record['target_version']}-seq-{record['target_release_sequence']}",
                "Rollback inventory identity differs")
    source, target = doc["source"], doc["target"]
    selected = doc.get("schema_version") == 2
    if selected:
        require(doc.get("installation_source") in {"local", "server"}
                and type(doc.get("highest_release_sequence")) is int
                and 0 < target["target_release_sequence"] < source["target_release_sequence"]
                <= doc["highest_release_sequence"] <= 2147483647,
                "Invalid selected rollback inventory contract")
    require(data["active_release_id"] == source["target_release_id"]
            and (selected or data["previous_release_id"] == target["target_release_id"])
            and data["previous_release_id"] in records
            and data["previous_release_id"] != source["target_release_id"]
            and data["highest_release_sequence"] == (
                doc["highest_release_sequence"] if selected else source["target_release_sequence"])
            and max(r["target_release_sequence"] for r in records.values()) == data["highest_release_sequence"],
            "Local rollback predecessor or high-water differs")
    for snap in (source, target):
        record = records.get(snap["target_release_id"])
        require(record is not None and {k:v for k,v in record.items() if k != "manifest_sha256"} == snap,
                "Local rollback provenance differs")
    data["records"] = [records[rid] for rid in sorted(records)]
    return data


def observe(session, *, client_id, credential_id, report):
    from . import clientflow_managed_rollout as managed
    from .clientflow_release_security_policy import read_release_security_policy
    lock_system_client(session, client_id)
    client, _ = _identity(session, client_id, credential_id)
    row, body = _get(session, client_id, report.operation_id)
    doc = body["request"]
    require(row.credential_id == credential_id and doc["organization_id"] == client.organization_id
            and report.request_sha256 == body["request_sha256"]
            and report.coordination_id == doc["coordination_id"], "Rollback preparation identity differs")
    if _marker(session, row, body, CANCELLED):
        return _status(session, row, body)
    from .clientflow_selected_rollback import expire_unissued_order
    if expire_unissued_order(session, row, body):
        return _status(session, row, body)
    from . import clientflow_machine_rollback as machine
    require(machine.operation_enabled(doc) if machine.is_machine(doc) else enabled(),
            "New rollback preparation observations disabled")
    control, stable = _control(session)
    latest = managed.latest_order(session, client_id)
    require(control.revision == doc["control_revision"]
            and (doc.get("schema_version") == 2 or stable == doc["source"])
            and latest is not None and latest.id == row.deployment_id and latest.state == "succeeded"
            and digest(managed.load_registry()) == doc["registry_sha256"]
            and digest(read_release_security_policy()) == doc["security_policy_sha256"],
            "Rollback authority changed")
    if doc.get("schema_version") == 2:
        from .clientflow_selected_rollback import require_anchor
        require_anchor(session, latest, doc, exclude_operation_id=row.id)
    proof = {"inventory": _validate_inventory(doc, report.inventory), "state_sha256": report.state_sha256,
             "coordination_id": report.coordination_id, "local_claim_reported": True, "rollback_authorized": False}
    payload = {"operation_id": row.id, "request_sha256": body["request_sha256"],
               "proof": proof, "proof_sha256": digest(proof)}
    existing = _marker(session, row, body, PREPARED)
    if existing is None:
        append_event(session, deployment_id=row.deployment_id, credential_id=row.credential_id,
                     event_type=PREPARED, event_id=event_id(PREPARED, row.id), payload=payload)
        session.flush()
    else:
        require(existing.payload == payload, "Rollback preparation retry differs")
    if doc.get("schema_version") == 2:
        from .clientflow_selected_rollback import approve_observation
        approve_observation(session, row, body, payload["proof_sha256"])
    return _status(session, row, body)


def cancel(session, *, client_id, operation_id, actor_user_id, request_sha256):
    lock_system_client(session, client_id)
    _actor(session, actor_user_id)
    row, body = _get(session, client_id, operation_id)
    require(body["request_sha256"] == request_sha256, "Rollback cancellation identity differs")
    client = session.get(Client, client_id)
    require(client is not None and client.organization_id == body["request"]["organization_id"],
            "Rollback organization differs")
    if not _marker(session, row, body, CANCELLED):
        from .clientflow_rollback_models import ClientFlowRollbackPermit
        require(session.get(ClientFlowRollbackPermit, operation_id) is None
                and session.exec(select(ClientFlowRollbackPermit.id).where(
                    ClientFlowRollbackPermit.client_id == client_id,
                    ClientFlowRollbackPermit.state == "issued").limit(1)).first() is None,
                "A signed permit exists; preparation cancellation is not permitted")
        # Otherwise a revoked original identity could never receive the
        # cancellation, stranding the root journal while clearing its central
        # fence. Recovery must preserve the operation until a bound successor
        # is implemented; no forced unlock.
        _,active=_identity(session,client_id)
        require_reconciliation_identity(session,row,body,active.id)
        append_event(session, deployment_id=row.deployment_id, credential_id=row.credential_id,
            event_type=CANCELLED, event_id=event_id(CANCELLED, row.id),
            payload={"operation_id": row.id, "request_sha256": request_sha256, "actor_user_id": actor_user_id})
        session.flush()
    return _status(session, row, body)



class CancellationReceipt(Strict):
    operation_id: OperationID
    request_sha256: Hash
    cancellation_sha256: Hash
    state_sha256: Hash
    coordination_id: OperationID
    local_claim_released: bool


def cancellation_ack(session,row,body,cancellation):
    ack=_marker(session,row,body,CANCEL_ACK)
    if ack is not None:
        data=ack.payload
        proof=_marker(session,row,body,PREPARED)
        require(cancellation is not None and ack.received_at>=cancellation.received_at
                and set(data)=={"operation_id","request_sha256","cancellation_sha256","state_sha256",
                                "coordination_id","local_claim_released","cancellation_event_id"}
                and data["cancellation_event_id"]==cancellation.id
                and data["cancellation_sha256"]==digest(cancellation.payload)
                and data["coordination_id"]==body["request"]["coordination_id"]
                and data["local_claim_released"] is True
                and (proof is None or data["state_sha256"]==proof.payload["proof"]["state_sha256"]),
                "Rollback cancellation acknowledgement differs")
    return ack


def acknowledge_cancellation(session,*,client_id,credential_id,report):
    lock_system_client(session,client_id)
    client,credential=_identity(session,client_id,credential_id)
    row,body=_get(session,client_id,report.operation_id)
    doc=body["request"]
    require_reconciliation_identity(session,row,body,credential.id)
    require(doc["organization_id"]==client.organization_id
            and report.request_sha256==body["request_sha256"] and report.coordination_id==doc["coordination_id"]
            and report.local_claim_released is True,"Rollback cancellation receipt identity differs")
    cancellation=_marker(session,row,body,CANCELLED)
    require(cancellation is not None and report.cancellation_sha256==digest(cancellation.payload),
            "Exact central cancellation required")
    proof=_marker(session,row,body,PREPARED)
    require(proof is None or report.state_sha256==proof.payload["proof"]["state_sha256"],
            "Rollback cancellation receipt state differs")
    data={**report.model_dump(),"cancellation_event_id":cancellation.id}
    existing=cancellation_ack(session,row,body,cancellation)
    if existing is None:
        require(pending(session,client_id=client_id)==row.id,"Rollback cancellation not pending")
        append_event(session,deployment_id=row.deployment_id,credential_id=row.credential_id,
                     event_type=CANCEL_ACK,event_id=event_id(CANCEL_ACK,row.id),payload=data)
        session.flush()
    else:
        require(existing.payload==data,"Rollback cancellation receipt retry differs")
    return {"ack":data,"ack_sha256":digest(data)}
