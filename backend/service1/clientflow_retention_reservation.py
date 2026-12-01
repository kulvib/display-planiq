"""Durable, append-only reservation for the local retention integration.

The ledger itself is not a deletion permit. Use the existing successful
deployment journal as the immutable anchor. A reservation is never expired
by time. A durable execution fence prevents cancellation after any possible
handoff. Before that fence a server-authorized operator can abandon an unused
reservation, including after credential revocation. After the fence, only
exact reconciliation can close it. The future execution protocol must
independently prove archive bytes, local payload integrity, local mutex
ownership and the actual terminal receipt.
"""
from __future__ import annotations

from copy import deepcopy
import re
import uuid

from sqlalchemy import and_, exists, or_
from sqlalchemy.orm import aliased
from sqlmodel import select

from .clientflow_update_models import ClientFlowDeployment, ClientFlowDeploymentEvent, ClientFlowUpdateCredential

RESERVED = "managed_local_retention_reserved"
CLOSED = "managed_local_retention_reconciled"
FENCED = "managed_local_retention_execution_fenced"
ABANDONED = "managed_local_retention_abandoned"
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


def fence_id(operation_id):
    return str(uuid.uuid5(NAMESPACE, "execution:" + operation_uuid(operation_id)))


def pending_reservation(session, *, client_id=None):
    """Bounded existence query, scoped by client where appropriate.

    A closure is not interchangeable with another operation or credential.
    The immutable event primary key handles retry identity. No age cutoff.
    """
    reservation = aliased(ClientFlowDeploymentEvent)
    closure = aliased(ClientFlowDeploymentEvent)
    marker = aliased(ClientFlowDeploymentEvent)
    has_fence = exists(select(marker.id).where(
        marker.id == reservation.payload["reservation"]["fence_event_id"].as_string(),
    )).correlate(reservation)
    valid_fence = exists(select(marker.id).where(
        marker.id == reservation.payload["reservation"]["fence_event_id"].as_string(),
        marker.deployment_id == reservation.deployment_id,
        marker.credential_id == reservation.credential_id,
        marker.event_type == FENCED,
        marker.payload["operation_id"].as_string() == reservation.id,
        marker.payload["reservation_sha256"].as_string() == reservation.payload["reservation_sha256"].as_string(),
        marker.received_at >= reservation.received_at,
        marker.received_at <= closure.received_at,
    )).correlate(reservation, closure)
    done = exists(select(closure.id).where(
        closure.deployment_id == reservation.deployment_id,
        closure.id == reservation.payload["reservation"]["closure_event_id"].as_string(),
        or_(
            and_(closure.event_type == CLOSED, valid_fence,
                 closure.payload["after_sha256"].as_string() ==
                 reservation.payload["reservation"]["after_sha256"].as_string()),
            and_(closure.event_type == ABANDONED, ~has_fence,
                 closure.payload["before_sha256"].as_string() ==
                 reservation.payload["reservation"]["before_sha256"].as_string()),
        ),
        closure.credential_id == reservation.credential_id,
        closure.received_at >= reservation.received_at,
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
    from .clientflow_managed_rollback_preparation import pending as pending_rollback
    require(pending_rollback(session, client_id=client_id) is None,
            "Uafsluttet rollbackforberedelse")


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
            and body["reservation"].get("closure_event_id") == closure_id(row.id)
            and body["reservation"].get("fence_event_id") == fence_id(row.id)
            and body["reservation"].get("before_sha256") == _digest(body["reservation"].get("before"))
            and body["reservation"].get("after_sha256") == _digest(body["reservation"].get("expected_after"))
            and body["reservation_sha256"] == _digest(body["reservation"]),
            "Corrupt retention reservation")
    return deepcopy(body)


def _existing(session, operation_id, client_id, credential_id):
    row = session.get(ClientFlowDeploymentEvent, operation_id)
    if row is None:
        return None
    body = _view(row)
    require(body["reservation"]["client_id"] == client_id
            and (row.credential_id == credential_id or recovery_binding_matches(session, row, body, credential_id)),
            "Retention operation belongs to another identity")
    return row, body


def select_retirement_candidate(review):
    candidates = sorted(item["release_id"] for item in review["review_candidates"])
    require(bool(candidates) and len(candidates) == len(set(candidates)),
            "No exact registered retirement candidates")
    require(not set(candidates) & set(review["protected_release_ids"]), "Protected retirement candidate")
    return min(candidates, key=lambda rid: int(rid.rsplit("-seq-", 1)[1]))


def reserve(session, *, client_id, credential_id, operation_id, inventory,
            expected_inventory_sha256, allow_new=True):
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
        closed = _closure(session, row, body)
        state = ("abandoned" if closed.event_type == ABANDONED else "reconciled") if closed else (
            "execution_fenced" if _fence(session, row, body) else "reserved")
        return {**body, "state": state, "deletion_authorized": False}
    require(allow_new is True, "New retention reservations disabled")
    review = review_local_retention(session, client_id=client_id,
        credential_id=credential_id, inventory=inventory)
    require(review["inventory_sha256"] == expected_inventory_sha256,
            "Locked retention review differs")
    require_no_pending(session)
    # Match the local engine's single durable intent and receipt.
    candidates = [select_retirement_candidate(review)]
    from . import clientflow_managed_rollout as managed
    from .clientflow_retention_archive_reference import preflight_reference
    reference = preflight_reference(managed.load_registry(), inventory,
        [before["active_release_id"], before["previous_release_id"], *candidates])
    require(reference["registry_sha256"] == review["registry_sha256"],
            "Retention reference registry changed")
    after = deepcopy(before)
    after["records"] = [row for row in after["records"] if row["target_release_id"] not in candidates]
    document = {
        "schema_version": 1, "operation_id": operation_id,
        "client_id": client_id, "credential_id": credential_id,
        "organization_id": review["organization_id"],
        "deployment_id": review["deployment_id"],
        "physical_acceptance_id": review["physical_acceptance_id"],
        "control_revision": review["control_revision"], "registry_sha256": review["registry_sha256"],
        "archive_reference_sha256": reference["reference_sha256"],
        "runtime_reference_sha256": reference["runtime_reference"]["reference_sha256"],
        "before": before, "expected_after": after,
        "before_sha256": _digest(before), "after_sha256": _digest(after),
        "closure_event_id": closure_id(operation_id), "fence_event_id": fence_id(operation_id),
        "retire_release_ids": candidates,
        "deletion_authorized": False,
    }
    _require_client_scope(session, document)
    body = {"reservation": document, "reservation_sha256": _digest(document)}
    append_event(session, deployment_id=review["deployment_id"], event_type=RESERVED,
                 credential_id=credential_id, event_id=operation_id, payload=body)
    session.flush()
    return {**deepcopy(body), "state": "reserved", "deletion_authorized": False}


def _sha(value):
    return isinstance(value, str) and SHA.fullmatch(value) is not None


def _required_records(doc):
    before = doc["before"]
    require(len(doc["retire_release_ids"]) == 1, "Exactly one retirement candidate required")
    required = {before["active_release_id"], before["previous_release_id"], *doc["retire_release_ids"]}
    records = {row["target_release_id"]: row for row in before["records"]
               if row["target_release_id"] in required}
    require(len(required) == 3 and set(records) == required, "Retention proof inventory differs")
    return records


def _integrity_binding(doc, *, registry, archive_report, local_report):
    """Compare server-sourced archive observation and authenticated local report.

    This function validates content and scope, not transport provenance. The
    archive argument must come from the trusted server verifier, never from
    an updater request. The local argument must come from the exact DPoP
    principal. The HTTP execution path only accepts server-created observations.
    """
    required = _required_records(doc)
    require(isinstance(archive_report, dict) and
            archive_report.get("mode") == "read_only_github_archive_verification" and
            archive_report.get("repository") == "kulvib/display-planiq" and
            archive_report.get("registry_fingerprint") == doc["registry_sha256"] == _digest(registry)
            and archive_report.get("independent_github_bytes_observed") is True
            and archive_report.get("deletion_authorized") is False,
            "Independent archive report differs")
    rows = archive_report.get("verified")
    require(isinstance(rows, list) and len(rows) == len(required), "Exact archive proof required")
    registered = {row["snapshot"]["target_release_id"]: row for row in registry["releases"]}
    archive = {}
    for row in rows:
        require(isinstance(row, dict) and isinstance(row.get("snapshot"), dict),
                "Malformed archive proof")
        rid = row["snapshot"].get("target_release_id")
        require(isinstance(rid, str) and rid in required and rid not in archive
                and rid in registered, "Archive proof release differs")
        registered_row = registered[rid]
        approval = registered_row["approval"]
        expected = required[rid]
        require(row["snapshot"] == registered_row["snapshot"] ==
                {key: value for key, value in expected.items() if key != "manifest_sha256"}
                and row.get("manifest_sha256") == expected["manifest_sha256"]
                and _sha(row.get("source_tree_sha256"))
                and row.get("downloaded_bytes_verified") is True
                and row.get("tag") == approval["github_release_tag"]
                and row.get("approval_run_id") == approval["approval_run_id"]
                and type(row.get("github_release_id")) is int and row["github_release_id"] > 0
                and type(row.get("asset_id")) is int and row["asset_id"] > 0,
                "Archive proof does not match registered artifact")
        archive[rid] = {key: row[key] for key in ("github_release_id", "asset_id", "tag",
            "approval_run_id", "manifest_sha256", "source_tree_sha256")}
    require(len({row["asset_id"] for row in archive.values()}) == len(required),
            "Duplicate archive asset identity")
    from .clientflow_retention_archive_reference import (
        load_reference, REFERENCE_SHA256, RUNTIME_REFERENCE_SHA256,
    )
    pinned_archive = {item["snapshot"]["target_release_id"]: item
                      for item in load_reference(registry)["verified"]}
    require(doc.get("archive_reference_sha256") == REFERENCE_SHA256
            and doc.get("runtime_reference_sha256") == RUNTIME_REFERENCE_SHA256
            and all(archive[rid] == {key: pinned_archive[rid][key] for key in archive[rid]}
                    for rid in required), "Fresh archive differs from reviewed reference")
    local = _local_integrity_binding(doc, registry=registry, local_report=local_report)
    require(all(local[rid]["manifest_sha256"] == archive[rid]["manifest_sha256"]
                and local[rid]["source_tree_sha256"] == archive[rid]["source_tree_sha256"]
                for rid in required), "Local integrity proof differs from live archive")
    return {"schema_version": 2, "archive": archive, "local": local,
            "archive_reference_sha256": REFERENCE_SHA256,
            "runtime_reference_sha256": RUNTIME_REFERENCE_SHA256,
            "registry_sha256": doc["registry_sha256"], "operation_id": doc["operation_id"]}


def _local_integrity_binding(doc, *, registry, local_report):
    """Validate local report against reviewed inputs, NOT live availability."""
    from .clientflow_retention_archive_reference import (
        load_runtime_reference, REFERENCE_SHA256, RUNTIME_REFERENCE_SHA256,
        RUNTIME_COMPARISON_SCHEMA,
    )
    required = _required_records(doc)
    pinned_runtime = {item["release_id"]: item for item in load_runtime_reference(registry)["verified"]}
    require(doc.get("archive_reference_sha256") == REFERENCE_SHA256
            and doc.get("runtime_reference_sha256") == RUNTIME_REFERENCE_SHA256
            and doc.get("registry_sha256") == _digest(registry), "Retention reference changed")
    require(isinstance(local_report, dict)
            and set(local_report) == {"schema_version", "operation_id", "reservation_sha256",
                "inventory_sha256", "archive_reference_sha256", "runtime_reference_sha256",
                "comparison_schema", "verified", "source_payload_matches_archive",
                "relocated_runtime_matches_independent_reference", "historical_pre_relocation_hashes_verified",
                "deletion_authorized"}
            and type(local_report["schema_version"]) is int and local_report["schema_version"] == 2
            and local_report["operation_id"] == doc["operation_id"]
            and local_report["reservation_sha256"] == _digest(doc)
            and local_report["inventory_sha256"] == doc["before_sha256"]
            and local_report["archive_reference_sha256"] == REFERENCE_SHA256
            and local_report["runtime_reference_sha256"] == RUNTIME_REFERENCE_SHA256
            and local_report["comparison_schema"] == RUNTIME_COMPARISON_SCHEMA
            and local_report["source_payload_matches_archive"] is True
            and local_report["relocated_runtime_matches_independent_reference"] is True
            and local_report["historical_pre_relocation_hashes_verified"] is False
            and local_report["deletion_authorized"] is False,
            "Local retention integrity evidence incomplete")
    rows = local_report["verified"]
    require(isinstance(rows, list) and len(rows) == len(required), "Exact local proof required")
    local = {}
    for row in rows:
        require(isinstance(row, dict) and set(row) == {"release_id", "manifest_sha256",
                "source_tree_sha256", "bundle_sha256", "record_path", "relocated_runtime_sha256",
                "normalized_script_rows", "observed_runtime_sha256", "observed_record_sha256",
                "original_preparation_seal_verified", "historical_pre_relocation_hashes_verified",
                "journal_record_sha256"}, "Malformed local integrity proof")
        rid = row["release_id"]
        require(isinstance(rid, str) and rid in required and rid not in local
                and all(row[key] == pinned_runtime[rid][key] for key in (
                    "manifest_sha256", "source_tree_sha256", "bundle_sha256", "record_path",
                    "relocated_runtime_sha256", "normalized_script_rows"))
                and row["manifest_sha256"] == required[rid]["manifest_sha256"]
                and row["bundle_sha256"] == required[rid]["bundle_sha256"]
                and type(row["normalized_script_rows"]) is int
                and all(_sha(row[key]) for key in ("observed_runtime_sha256", "observed_record_sha256",
                                                   "journal_record_sha256"))
                and type(row["original_preparation_seal_verified"]) is bool
                and row["historical_pre_relocation_hashes_verified"] is False,
                "Local integrity proof differs")
        local[rid] = deepcopy(row)
    return local


def _fence(session, row, body):
    marker = session.get(ClientFlowDeploymentEvent, fence_id(row.id))
    if marker is not None:
        require(marker.deployment_id == row.deployment_id and marker.event_type == FENCED
                and marker.credential_id == row.credential_id
                and isinstance(marker.payload, dict)
                and set(marker.payload) == {"operation_id", "reservation_sha256", "integrity",
                                             "integrity_sha256", "deletion_authorized"}
                and marker.payload["operation_id"] == row.id
                and marker.payload["reservation_sha256"] == body["reservation_sha256"]
                and marker.payload["integrity_sha256"] == _digest(marker.payload["integrity"])
                and marker.payload["deletion_authorized"] is False
                and row.received_at <= marker.received_at, "Invalid retention execution fence")
    return marker


def _closure(session, row, body):
    closed = session.get(ClientFlowDeploymentEvent, closure_id(row.id))
    if closed is None:
        return None
    payload = closed.payload
    require(closed.deployment_id == row.deployment_id
            and closed.credential_id == row.credential_id
            and isinstance(payload, dict)
            and payload.get("operation_id") == row.id
            and payload.get("reservation_sha256") == body["reservation_sha256"]
            and row.received_at <= closed.received_at, "Invalid retention closure")
    if closed.event_type == ABANDONED:
        require(set(payload) == {"operation_id", "reservation_sha256", "before_sha256", "actor_user_id"}
                and payload["before_sha256"] == body["reservation"]["before_sha256"]
                and type(payload["actor_user_id"]) is int and payload["actor_user_id"] > 0
                and _fence(session, row, body) is None, "Invalid retention abandonment")
    else:
        marker = _fence(session, row, body)
        require(closed.event_type == CLOSED and marker is not None
                and marker.received_at <= closed.received_at
                and set(payload) == {"operation_id", "reservation_sha256", "after_sha256", "local_receipt_sha256"}
                and payload["after_sha256"] == body["reservation"]["after_sha256"]
                and isinstance(payload["local_receipt_sha256"], str)
                and SHA.fullmatch(payload["local_receipt_sha256"]), "Invalid retention closure")
    return closed


def _require_current_authority(session, row, doc):
    from . import clientflow_managed_rollout as managed
    from .clientflow_release_admin_models import ClientFlowReleaseControl
    control = session.exec(select(ClientFlowReleaseControl).where(
        ClientFlowReleaseControl.id == 1).with_for_update()).one_or_none()
    require(control is not None and control.revision == doc["control_revision"]
            and _digest(managed.load_registry()) == doc["registry_sha256"],
            "Retention release authority changed; reconciliation required")
    latest = managed.latest_order(session, doc["client_id"])
    require(latest is not None and latest.id == row.deployment_id
            and latest.state == "succeeded" and latest.completed_at is not None,
            "Retention installation anchor changed")


def _locked_operation(session, *, client_id, credential_id, operation_id, reservation_sha256):
    from .system_control import lock_system_client
    operation_uuid(operation_id)
    lock_system_client(session, client_id)
    _credential(session, client_id, credential_id)
    existing = _existing(session, operation_id, client_id, credential_id)
    require(existing is not None, "Retention reservation missing")
    row, body = existing
    _require_client_scope(session, body["reservation"])
    require(body["reservation_sha256"] == reservation_sha256, "Retention reservation differs")
    return row, body


def operation_status(session, *, client_id, credential_id, operation_id, reservation_sha256):
    """Status is never a grant, including when a prior handoff was possible."""
    row, body = _locked_operation(session, client_id=client_id, credential_id=credential_id,
                                  operation_id=operation_id, reservation_sha256=reservation_sha256)
    closed = _closure(session, row, body)
    marker = _fence(session, row, body)
    state = ("abandoned" if closed.event_type == ABANDONED else "reconciled") if closed else (
        "execution_fenced" if marker else "reserved")
    return {**body, "state": state, "fence": deepcopy(marker.payload) if marker else None,
            "closure": deepcopy(closed.payload) if closed else None, "deletion_authorized": False}


def execution_context(session, *, client_id, credential_id, operation_id, reservation_sha256, local_report):
    """Prevalidate before network I/O; caller must release all DB locks."""
    from . import clientflow_managed_rollout as managed
    row, body = _locked_operation(session, client_id=client_id, credential_id=credential_id,
                                  operation_id=operation_id, reservation_sha256=reservation_sha256)
    doc = body["reservation"]
    require(_closure(session, row, body) is None, "Retention operation already closed")
    _require_current_authority(session, row, doc)
    registry = managed.load_registry()
    local = _local_integrity_binding(doc, registry=registry, local_report=local_report)
    marker = _fence(session, row, body)
    if marker is not None:
        require(marker.payload["integrity"]["local"] == local, "Retention execution proof retry differs")
    return {"registry": registry, "registry_sha256": doc["registry_sha256"],
            "required_ids": sorted(_required_records(doc)), "reservation_credential_id": row.credential_id}


def fence_execution(session, *, client_id, credential_id, operation_id, reservation_sha256,
                    archive_report=None, local_report, archive_observation=None):
    """Internal pre-handoff fence; never itself a grant.

    The mounted execution path supplies a server-created live observation,
    whose freshness is checked AFTER acquiring DB locks. The internal report
    argument is not exposed as an API field. Commit before any execution grant.
    """
    from . import clientflow_managed_rollout as managed
    from .clientflow_deployments import append_event
    from .system_control import lock_system_client
    operation_uuid(operation_id)
    lock_system_client(session, client_id)
    _credential(session, client_id, credential_id)
    existing = _existing(session, operation_id, client_id, credential_id)
    require(existing is not None, "Retention reservation missing")
    row, body = existing
    _require_client_scope(session, body["reservation"])
    require(body["reservation_sha256"] == reservation_sha256, "Retention reservation differs")
    require(_closure(session, row, body) is None, "Retention operation already closed")
    _require_current_authority(session, row, body["reservation"])
    marker = _fence(session, row, body)
    registry = managed.load_registry()
    if archive_observation is not None:
        from .clientflow_retention_live_archive import LiveArchiveObservation
        require(archive_report is None and isinstance(archive_observation, LiveArchiveObservation),
                "Server-created live archive observation required")
        archive_report = archive_observation.current_report(
            registry_sha256=body["reservation"]["registry_sha256"],
            required_ids=sorted(_required_records(body["reservation"])))
    integrity = _integrity_binding(body["reservation"], registry=registry,
                                  archive_report=archive_report, local_report=local_report)
    payload = {"operation_id": operation_id, "reservation_sha256": reservation_sha256,
               "integrity": integrity, "integrity_sha256": _digest(integrity),
               "deletion_authorized": False}
    if marker is not None:
        require(marker.payload == payload, "Retention execution proof retry differs")
    else:
        append_event(session, deployment_id=row.deployment_id, event_type=FENCED,
                     credential_id=row.credential_id, event_id=fence_id(operation_id), payload=payload)
        session.flush()
    return deepcopy(payload)


def abandon_unissued(session, *, client_id, operation_id, reservation_sha256, actor_user_id):
    """Server-only cancellation of a reservation which never crossed the fence.

    The absence of a fence is authoritative ONLY because every future grant
    must commit the fence before delivery. No timeout or client assertion of
    non-execution suffices. Revoked credentials must remain revoked.
    """
    from .clientflow_deployments import append_event
    from .models import User
    from .system_control import lock_system_client
    operation_uuid(operation_id)
    lock_system_client(session, client_id)
    require(type(actor_user_id) is int and actor_user_id > 0, "Invalid retention operator")
    actor = session.exec(select(User).where(User.id == actor_user_id)
        .execution_options(populate_existing=True).with_for_update()).one_or_none()
    require(actor is not None and actor.is_active is True and actor.is_superadmin is True,
            "Active superadministrator required")
    row = session.get(ClientFlowDeploymentEvent, operation_id)
    require(row is not None, "Retention reservation missing")
    body = _view(row)
    require(body["reservation"]["client_id"] == client_id
            and body["reservation_sha256"] == reservation_sha256, "Retention reservation differs")
    require(_fence(session, row, body) is None, "Retention execution fenced; recovery required")
    payload = {"operation_id": operation_id, "reservation_sha256": reservation_sha256,
               "before_sha256": body["reservation"]["before_sha256"], "actor_user_id": actor_user_id}
    closed = _closure(session, row, body)
    if closed is not None:
        require(closed.event_type == ABANDONED and closed.payload == payload,
                "Retention abandonment retry differs")
        return deepcopy(payload)
    append_event(session, deployment_id=row.deployment_id, event_type=ABANDONED,
                 credential_id=row.credential_id, event_id=closure_id(operation_id), payload=payload)
    session.flush()
    return deepcopy(payload)


def _validate_local_receipt(doc, marker, receipt):
    """Match the actual local engine receipt, not a caller-chosen digest."""
    require(isinstance(receipt, dict) and set(receipt) == {"schema_version", "plan", "status"}
            and type(receipt["schema_version"]) is int and receipt["schema_version"] == 1
            and receipt["status"] == "retired" and isinstance(receipt["plan"], dict),
            "Malformed local retention receipt")
    plan = receipt["plan"]
    before = doc["before"]
    rid = doc["retire_release_ids"][0]
    require(set(plan) == {"schema_version", "operation_id", "active_release_id", "previous_release_id",
                           "highest_release_sequence", "release_id", "record"}
            and type(plan["schema_version"]) is int and plan["schema_version"] == 1
            and plan["operation_id"] == doc["operation_id"] and plan["release_id"] == rid
            and all(plan[key] == before[key] for key in ("active_release_id", "previous_release_id",
                                                        "highest_release_sequence"))
            and isinstance(plan["record"], dict), "Local retention receipt plan differs")
    expected = _required_records(doc)[rid]
    record = plan["record"]
    proof = marker.payload["integrity"]["local"][rid]
    require(marker.payload["integrity"]["schema_version"] == 2
            and _digest(record) == proof["journal_record_sha256"]
            and ((proof["original_preparation_seal_verified"] is True
                  and record.get("prepared_runtime_sha256") == proof["observed_runtime_sha256"])
                 or (proof["original_preparation_seal_verified"] is False
                     and "prepared_runtime_sha256" not in record)),
            "Local retention receipt record differs")
    require(record.get("version") == expected["target_version"]
            and record.get("release_sequence") == expected["target_release_sequence"]
            and all(record.get(key) == expected[key] for key in (
                "bundle_sha256", "bundle_size", "release_approval_reference",
                "release_candidate_sha256", "source_commit", "manifest_sha256")),
            "Local retention receipt record differs")
    return _digest(receipt)


def reconcile(session, *, client_id, credential_id, operation_id,
              reservation_sha256, inventory, local_receipt):
    """Internal exact terminal observation binding; not proof of actual deletion.

    The receipt is supplied by the authenticated updater, not hardware
    attestation. Never release a reservation merely because it expired.
    """
    from .clientflow_deployments import append_event
    from .system_control import lock_system_client
    operation_uuid(operation_id)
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
    marker = _fence(session, row, body)
    require(marker is not None, "Retention execution fence missing")
    local_receipt_sha256 = _validate_local_receipt(doc, marker, local_receipt)
    payload = {"operation_id": operation_id, "reservation_sha256": reservation_sha256,
               "after_sha256": _digest(doc["expected_after"]),
               "local_receipt_sha256": local_receipt_sha256}
    closed = _closure(session, row, body)
    if closed is not None:
        require(closed.event_type == CLOSED and closed.payload == payload, "Retention terminal retry differs")
        return deepcopy(payload)
    _require_current_authority(session, row, doc)
    append_event(session, deployment_id=row.deployment_id, event_type=CLOSED,
                 credential_id=row.credential_id, event_id=closure_id(operation_id), payload=payload)
    session.flush()
    return deepcopy(payload)



def operator_status(session, *, client_id, operation_id=None):
    """Read the exact ledger state even after emergency credential revocation.

    The caller must enforce human superadmin authorization. Never return a
    client grant or infer local completion from central ledger closure.
    """
    from .system_control import lock_system_client
    lock_system_client(session, client_id)
    if operation_id is None:
        operation_id = pending_reservation(session, client_id=client_id)
        if operation_id is None:
            return {"operation": None, "deletion_authorized": False}
    operation_uuid(operation_id)
    row = session.get(ClientFlowDeploymentEvent, operation_id)
    require(row is not None, "Retention reservation missing")
    body = _view(row)
    doc = body["reservation"]
    require(doc["client_id"] == client_id, "Retention reservation differs")
    _require_client_scope(session, doc)
    marker = _fence(session, row, body)
    closed = _closure(session, row, body)
    credential = session.get(ClientFlowUpdateCredential, row.credential_id)
    require(credential is not None and credential.client_id == client_id,
            "Retention credential missing")
    state = ("abandoned" if closed.event_type == ABANDONED else "reconciled") if closed else (
        "execution_fenced" if marker else "reserved")
    try:
        _recovery_predecessor(session, row, body)
        can_recover = True
    except RetentionReservationDenied:
        can_recover = False
    return {"operation": {
        "operation_id": operation_id, "client_id": client_id,
        "reservation_sha256": body["reservation_sha256"],
        "state": state, "credential_revoked": credential.revoked_at is not None,
        "retire_release_ids": doc["retire_release_ids"],
        "can_abandon": state == "reserved", "can_recover_credential": can_recover,
        "closure": deepcopy(closed.payload) if closed else None,
    }, "deletion_authorized": False}



RECOVERY_PROVISION = "managed_local_retention_recovery_provision"
RECOVERY_BOUND = "managed_local_retention_recovery_bound"


def recovery_event_id(kind, identifier):
    return str(uuid.uuid5(NAMESPACE, kind + ":" + operation_uuid(identifier)))


def _recovery_view(row, kind):
    """Normalize only the credential binding, never the operation authority."""
    if kind == "retention":
        return _view(row)
    require(kind == "rollback", "Unknown operation recovery kind")
    from . import clientflow_managed_rollback_preparation as rollback
    try:
        body=rollback._view(row)
    except rollback.PreparationDenied as exc:
        raise RetentionReservationDenied(str(exc)) from exc
    return {"reservation":body["request"],"reservation_sha256":body["request_sha256"],
            "operation_kind":"rollback"}


def _recovery_kind(body):
    return body.get("operation_kind","retention")


def recovery_binding_matches(session, row, body, credential_id):
    """Only a durably bound successor of this exact reservation may resume it."""
    original = session.get(ClientFlowUpdateCredential, row.credential_id)
    if original is None or original.revoked_at is None:
        return False
    try:
        event_id = recovery_event_id(RECOVERY_BOUND, credential_id)
    except RetentionReservationDenied:
        return False
    marker = session.get(ClientFlowDeploymentEvent, event_id)
    return bool(marker is not None and marker.event_type == RECOVERY_BOUND
                and marker.deployment_id == row.deployment_id and marker.credential_id == credential_id
                and isinstance(marker.payload, dict)
                and marker.payload.get("operation_id") == row.id
                and marker.payload.get("reservation_sha256") == body["reservation_sha256"]
                and marker.payload.get("original_credential_id") == row.credential_id
                and marker.payload.get("client_id") == body["reservation"]["client_id"]
                and marker.payload.get("operation_kind","retention")==_recovery_kind(body))


def recovery_provision_context(session, *, client_id, operation_id, reservation_sha256, actor_user_id,
                               operation_kind="retention"):
    """Exact operation only; require emergency revocation before replacement.

    Called under the same client lock as all credential writers. Never reopen
    an abandoned operation or bypass a different pending reservation.
    """
    from .models import User
    from .system_control import lock_system_client
    lock_system_client(session, client_id)
    operation_uuid(operation_id)
    actor = session.exec(select(User).where(User.id == actor_user_id)
        .execution_options(populate_existing=True).with_for_update()).one_or_none()
    require(actor is not None and actor.is_active is True and actor.is_superadmin is True,
            "Active superadministrator required")
    row = session.get(ClientFlowDeploymentEvent, operation_id)
    require(row is not None, "Retention reservation missing")
    body = _recovery_view(row,operation_kind)
    doc = body["reservation"]
    require(doc["client_id"] == client_id and body["reservation_sha256"] == reservation_sha256,
            "Operation recovery reservation differs")
    _require_client_scope(session, doc)
    if operation_kind=="rollback":
        from . import clientflow_managed_rollback_preparation as rollback
        from .clientflow_operation_recovery_identity import require_revoked_predecessor
        require(rollback.pending(session,client_id=client_id)==row.id
                and pending_reservation(session,client_id=client_id) is None,
                "Exact pending rollback recovery required")
        predecessor=require_revoked_predecessor(session,client_id=client_id,original_id=row.credential_id,
            bound_successor=lambda cid: recovery_binding_matches(session,row,body,cid),require=require)
        return row,body,predecessor
    return row, body, _recovery_predecessor(session, row, body)


def _recovery_predecessor(session, row, body):
    client_id = body["reservation"]["client_id"]
    operation_id = row.id
    marker = _fence(session, row, body)
    closed = _closure(session, row, body)
    require(marker is not None or closed is not None,
            "Unissued reservation must be abandoned before credential recovery")
    pending = pending_reservation(session, client_id=client_id)
    require(pending in (None, operation_id), "Another retention operation is pending")
    from .clientflow_managed_rollback_preparation import pending as pending_rollback
    require(pending_rollback(session,client_id=client_id) is None,
            "Another rollback operation is pending")
    from .clientflow_operation_recovery_identity import require_revoked_predecessor
    return require_revoked_predecessor(session,client_id=client_id,original_id=row.credential_id,
        bound_successor=lambda credential_id: recovery_binding_matches(session,row,body,credential_id),
        require=require)


def record_recovery_provision(session, *, row, body, predecessor, token, expected_key_id):
    require(isinstance(expected_key_id, str) and re.fullmatch(r"[a-f0-9]{32}", expected_key_id),
            "Recovery key fingerprint required")
    from .clientflow_deployments import append_event
    append_event(session, deployment_id=row.deployment_id, event_type=RECOVERY_PROVISION,
                 event_id=recovery_event_id(RECOVERY_PROVISION, token.id), credential_id=row.credential_id,
                 payload={"operation_id": row.id, "client_id": token.client_id,
                          "reservation_sha256": body["reservation_sha256"],
                          "predecessor_id": predecessor.id, "token_id": token.id,
                          "expected_key_id": expected_key_id, "actor_user_id": token.created_by_user_id,
                          **({"operation_kind":"rollback"} if _recovery_kind(body)=="rollback" else {})})
    session.flush()


def recovery_token_marker(session, token):
    marker = session.get(ClientFlowDeploymentEvent, recovery_event_id(RECOVERY_PROVISION, token.id))
    if marker is None:
        return None
    payload = marker.payload
    require(marker.event_type == RECOVERY_PROVISION and isinstance(payload, dict)
            and payload.get("token_id") == token.id and payload.get("client_id") == token.client_id
            and payload.get("actor_user_id") == token.created_by_user_id and token.purpose == "recovery"
            and payload.get("operation_kind","retention") in {"retention","rollback"},
            "Retention recovery provisioning binding differs")
    require(isinstance(payload.get("expected_key_id"), str) and re.fullmatch(r"[a-f0-9]{32}", payload["expected_key_id"]),
            "Retention recovery key fingerprint missing")
    return marker


def recovery_token_context(session, token, *, key_id):
    marker = recovery_token_marker(session, token)
    if marker is None:
        return None
    payload = marker.payload
    require(payload["expected_key_id"] == key_id, "Retention recovery key fingerprint differs")
    row, body, predecessor = recovery_provision_context(session, client_id=token.client_id,
        operation_id=payload["operation_id"], reservation_sha256=payload["reservation_sha256"],
        actor_user_id=token.created_by_user_id,operation_kind=payload.get("operation_kind","retention"))
    require(marker.deployment_id == row.deployment_id and marker.credential_id == row.credential_id
            and payload.get("predecessor_id") == predecessor.id, "Retention recovery predecessor changed")
    return row, body, predecessor


def record_recovery_binding(session, *, row, body, predecessor, credential, token):
    from .clientflow_deployments import append_event
    require(credential.client_id == token.client_id and credential.rotated_from_credential_id == predecessor.id,
            "Retention recovery credential lineage differs")
    append_event(session, deployment_id=row.deployment_id, event_type=RECOVERY_BOUND,
                 event_id=recovery_event_id(RECOVERY_BOUND, credential.id), credential_id=credential.id,
                 payload={"operation_id": row.id, "client_id": token.client_id,
                          "reservation_sha256": body["reservation_sha256"],
                          "original_credential_id": row.credential_id, "predecessor_id": predecessor.id,
                          "token_id": token.id, "actor_user_id": token.created_by_user_id,
                          **({"operation_kind":"rollback"} if _recovery_kind(body)=="rollback" else {})})
    session.flush()



def recovery_receipt_binding(session, *, token, credential):
    """Return only the already committed identity for the exact used code/key."""
    marker = recovery_token_marker(session, token)
    require(marker is not None and marker.payload["expected_key_id"] == credential.key_id,
            "Retention recovery key differs")
    row = session.get(ClientFlowDeploymentEvent, marker.payload["operation_id"])
    require(row is not None, "Retention recovery reservation missing")
    body = _recovery_view(row,marker.payload.get("operation_kind","retention"))
    _require_client_scope(session, body["reservation"])
    binding = session.get(ClientFlowDeploymentEvent, recovery_event_id(RECOVERY_BOUND, credential.id))
    require(recovery_binding_matches(session, row, body, credential.id) and binding is not None
            and binding.payload.get("token_id") == token.id
            and marker.deployment_id == row.deployment_id and marker.credential_id == row.credential_id
            and marker.payload["reservation_sha256"] == body["reservation_sha256"]
            and credential.client_id == token.client_id and credential.revoked_at is None,
            "Retention recovery receipt differs")



def recovery_key_receipt(session, *, operation_id, public_key_pem, operation_kind="retention"):
    """Possession of the already bound replacement key permits receipt recovery
    even after the provisioning code expires. Never create or reactivate keys."""
    from .clientflow_update_auth import canonical_update_public_key
    from .system_control import lock_system_client
    operation_uuid(operation_id)
    row = session.get(ClientFlowDeploymentEvent, operation_id)
    require(row is not None, "Retention reservation missing")
    body = _recovery_view(row,operation_kind)
    client_id = body["reservation"]["client_id"]
    lock_system_client(session, client_id)
    _require_client_scope(session, body["reservation"])
    canonical, key_id, _, _ = canonical_update_public_key(public_key_pem)
    credential = session.exec(select(ClientFlowUpdateCredential).where(
        ClientFlowUpdateCredential.client_id == client_id, ClientFlowUpdateCredential.key_id == key_id,
        ClientFlowUpdateCredential.revoked_at.is_(None)).with_for_update()).one_or_none()
    require(credential is not None and credential.public_key_pem == canonical
            and recovery_binding_matches(session, row, body, credential.id),
            "Recovery receipt not bound to active key")
    return credential



def rollback_recovery_binding_matches(session,row,body,credential_id):
    """A successor can reconcile the old operation, but cannot sign or deliver."""
    if credential_id==row.credential_id:
        return False
    normalized=_recovery_view(row,"rollback")
    return (normalized["reservation"]==body["request"]
            and normalized["reservation_sha256"]==body["request_sha256"]
            and recovery_binding_matches(session,row,normalized,credential_id))
