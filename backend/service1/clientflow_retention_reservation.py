"""Durable, append-only reservation for the local retention integration.

Not a mounted API and not a deletion permit. Use the existing successful
deployment journal as the immutable anchor. A reservation is never expired
by time. Closing it requires the exact original credential and an exact
reconciled post-operation inventory. A lost response is safe to retry.
The future execution protocol must independently prove archive bytes, local
payload integrity, local mutex ownership and the actual terminal receipt.
"""
from __future__ import annotations

from copy import deepcopy
import re
import uuid

from sqlalchemy import exists
from sqlalchemy.orm import aliased
from sqlmodel import select

from .clientflow_update_models import ClientFlowDeployment, ClientFlowDeploymentEvent, ClientFlowUpdateCredential

RESERVED = "managed_local_retention_reserved"
CLOSED = "managed_local_retention_reconciled"
SHA = re.compile(r"[a-f0-9]{64}\Z")
NAMESPACE = uuid.UUID("c7927770-a99c-499e-9fd5-d996c1d9e197")


class RetentionReservationDenied(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise RetentionReservationDenied(reason)


def operation_uuid(value):
    try:
        require(isinstance(value, str) and str(uuid.UUID(value)) == value,
                "Invalid retention operation ID")
    except (ValueError, TypeError, AttributeError) as exc:
        raise RetentionReservationDenied("Invalid retention operation ID") from exc
    return value


def closure_id(operation_id):
    return str(uuid.uuid5(NAMESPACE, operation_uuid(operation_id)))


def pending_reservation(session, *, client_id=None):
    """Bounded existence query, scoped by client where appropriate.

    A closure is not interchangeable with another operation or credential.
    The immutable event primary key handles retry identity. No age cutoff.
    """
    reservation = aliased(ClientFlowDeploymentEvent)
    closure = aliased(ClientFlowDeploymentEvent)
    done = exists(select(closure.id).where(
        closure.deployment_id == reservation.deployment_id,
        closure.event_type == CLOSED,
        closure.credential_id == reservation.credential_id,
        closure.payload["operation_id"].as_string() == reservation.id,
        closure.payload["reservation_sha256"].as_string() ==
            reservation.payload["reservation_sha256"].as_string(),
    ))
    query = select(reservation.id).join(ClientFlowDeployment,
        ClientFlowDeployment.id == reservation.deployment_id).where(
        reservation.event_type == RESERVED, ~done)
    if client_id is not None:
        query = query.where(ClientFlowDeployment.client_id == client_id)
    return session.exec(query.limit(1)).first()


def require_no_pending(session, *, client_id=None):
    require(pending_reservation(session, client_id=client_id) is None,
            "Uafsluttet lokal retentionreservation")


def _digest(value):
    from .clientflow_local_retention_review import digest
    return digest(value)


def _canonical_inventory(inventory):
    value = inventory.model_dump()
    value["records"] = sorted(value["records"], key=lambda row: row["target_release_id"])
    return value


def _require_client_scope(session, document):
    from .models import Client
    client = session.get(Client, document["client_id"])
    require(client is not None, "Retention client missing")
    session.refresh(client)
    require(client.status == "approved" and client.deleted_at is None
            and "organization_id" in document
            and client.organization_id == document["organization_id"],
            "Retention client scope changed")


def _credential(session, client_id, credential_id):
    credentials = session.exec(select(ClientFlowUpdateCredential.id).where(
        ClientFlowUpdateCredential.client_id == client_id,
        ClientFlowUpdateCredential.revoked_at.is_(None)).limit(2)).all()
    require(credentials == [credential_id], "Retention credential changed")


def _view(row):
    body = row.payload
    require(row.event_type == RESERVED and isinstance(body, dict)
            and set(body) == {"reservation", "reservation_sha256"}
            and isinstance(body["reservation"], dict)
            and body["reservation"].get("operation_id") == row.id
            and body["reservation"].get("deployment_id") == row.deployment_id
            and body["reservation"].get("credential_id") == row.credential_id
            and body["reservation_sha256"] == _digest(body["reservation"]),
            "Corrupt retention reservation")
    return deepcopy(body)


def _existing(session, operation_id, client_id, credential_id):
    row = session.get(ClientFlowDeploymentEvent, operation_id)
    if row is None:
        return None
    body = _view(row)
    require(body["reservation"]["client_id"] == client_id
            and row.credential_id == credential_id, "Retention operation belongs to another identity")
    return row, body


def reserve(session, *, client_id, credential_id, operation_id, inventory,
            expected_inventory_sha256):
    """Create an internal reservation after re-running the real locked review.

    Caller must commit before communicating a reservation. The lock order for
    a new operation is the promotion review's sorted client rows then control.
    This alone is NOT permission to remove any bytes.
    """
    from .clientflow_local_retention_review import review_local_retention
    from .clientflow_deployments import append_event
    from .system_control import lock_system_client
    operation_uuid(operation_id)
    require(isinstance(expected_inventory_sha256, str) and SHA.fullmatch(expected_inventory_sha256),
            "Invalid inventory digest")
    before = _canonical_inventory(inventory)
    require(_digest(before) == expected_inventory_sha256, "Inventory digest changed")
    existing = _existing(session, operation_id, client_id, credential_id)
    if existing is not None:
        lock_system_client(session, client_id)
        _credential(session, client_id, credential_id)
        row, body = _existing(session, operation_id, client_id, credential_id)
        _require_client_scope(session, body["reservation"])
        require(body["reservation"]["before"] == before, "Retention retry differs")
        return {**body, "state": "reconciled" if _closure(session, row, body) else "reserved",
                "deletion_authorized": False}
    review = review_local_retention(session, client_id=client_id,
        credential_id=credential_id, inventory=inventory)
    require(review["inventory_sha256"] == expected_inventory_sha256,
            "Locked retention review differs")
    require_no_pending(session)
    candidates = sorted(item["release_id"] for item in review["review_candidates"])
    require(bool(candidates) and len(candidates) == len(set(candidates)),
            "No exact registered retirement candidates")
    require(not set(candidates) & set(review["protected_release_ids"]), "Protected retirement candidate")
    after = deepcopy(before)
    after["records"] = [row for row in after["records"] if row["target_release_id"] not in candidates]
    document = {
        "schema_version": 1, "operation_id": operation_id,
        "client_id": client_id, "credential_id": credential_id,
        "organization_id": review["organization_id"],
        "deployment_id": review["deployment_id"],
        "physical_acceptance_id": review["physical_acceptance_id"],
        "control_revision": review["control_revision"], "registry_sha256": review["registry_sha256"],
        "before": before, "expected_after": after,
        "retire_release_ids": candidates,
        "deletion_authorized": False,
    }
    _require_client_scope(session, document)
    body = {"reservation": document, "reservation_sha256": _digest(document)}
    append_event(session, deployment_id=review["deployment_id"], event_type=RESERVED,
                 credential_id=credential_id, event_id=operation_id, payload=body)
    session.flush()
    return {**deepcopy(body), "state": "reserved", "deletion_authorized": False}


def _closure(session, row, body):
    closed = session.get(ClientFlowDeploymentEvent, closure_id(row.id))
    if closed is None:
        return None
    payload = closed.payload
    require(closed.deployment_id == row.deployment_id and closed.event_type == CLOSED
            and closed.credential_id == row.credential_id
            and isinstance(payload, dict) and set(payload) == {
                "operation_id", "reservation_sha256", "after_sha256", "local_receipt_sha256"}
            and payload["operation_id"] == row.id
            and payload["reservation_sha256"] == body["reservation_sha256"]
            and payload["after_sha256"] == _digest(body["reservation"]["expected_after"])
            and isinstance(payload["local_receipt_sha256"], str)
            and SHA.fullmatch(payload["local_receipt_sha256"])
            and row.received_at <= closed.received_at, "Invalid retention closure")
    return closed


def reconcile(session, *, client_id, credential_id, operation_id,
              reservation_sha256, inventory, local_receipt_sha256):
    """Internal exact terminal observation binding; not proof of actual deletion.

    No endpoint or controller calls this until the authenticated local receipt
    integration exists. Never release a reservation merely because it expired.
    """
    from . import clientflow_managed_rollout as managed
    from .clientflow_deployments import append_event
    from .clientflow_release_admin_models import ClientFlowReleaseControl
    from .system_control import lock_system_client
    operation_uuid(operation_id)
    require(isinstance(local_receipt_sha256, str) and SHA.fullmatch(local_receipt_sha256),
            "Invalid local receipt digest")
    lock_system_client(session, client_id)
    _credential(session, client_id, credential_id)
    existing = _existing(session, operation_id, client_id, credential_id)
    require(existing is not None, "Retention reservation missing")
    row, body = existing
    doc = body["reservation"]
    _require_client_scope(session, doc)
    require(reservation_sha256 == body["reservation_sha256"]
            and _canonical_inventory(inventory) == doc["expected_after"],
            "Retention terminal inventory differs")
    payload = {"operation_id": operation_id, "reservation_sha256": reservation_sha256,
               "after_sha256": _digest(doc["expected_after"]),
               "local_receipt_sha256": local_receipt_sha256}
    closed = _closure(session, row, body)
    if closed is not None:
        require(closed.payload == payload, "Retention terminal retry differs")
        return deepcopy(payload)
    control = session.exec(select(ClientFlowReleaseControl).where(
        ClientFlowReleaseControl.id == 1).with_for_update()).one_or_none()
    require(control is not None and control.revision == doc["control_revision"]
            and _digest(managed.load_registry()) == doc["registry_sha256"],
            "Retention release authority changed; reconciliation required")
    latest = managed.latest_order(session, client_id)
    require(latest is not None and latest.id == row.deployment_id
            and latest.state == "succeeded" and latest.completed_at is not None,
            "Retention installation anchor changed")
    append_event(session, deployment_id=row.deployment_id, event_type=CLOSED,
                 credential_id=credential_id, event_id=closure_id(operation_id), payload=payload)
    session.flush()
    return deepcopy(payload)
