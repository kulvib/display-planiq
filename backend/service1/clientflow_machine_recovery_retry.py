"""Exact one-shot retry of a deliberately armed, authenticated machine recovery.

Unexpected faults are not automatic retry grants. Bind the later order to
the immutable original edge, Update credential, armed recovery journal and
fresh authenticated idle root inventory. No new fault authority or local
mutation is provided by this module.
"""
from __future__ import annotations

from datetime import datetime, timezone
import re
import uuid

from . import clientflow_managed_rollout as managed
from .clientflow_rotation_planning import fingerprint
from .clientflow_update_models import ClientFlowDeployment

FIELD = "recovery_retry"
KEYS = {"schema_version", "failed_deployment_id", "recovery_journal_sha256",
        "highest_release_sequence"}


def _uuid(value):
    try:
        return isinstance(value, str) and str(uuid.UUID(value)) == value
    except (ValueError, TypeError, AttributeError):
        return False


def _utc(value):
    managed.require(isinstance(value, datetime), "Missing recovery chronology")
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def validate(document, deployment, policy, *, fleet):
    managed.require(fleet is True and isinstance(document, dict) and set(document) == KEYS
        and type(document["schema_version"]) is int and document["schema_version"] == 1
        and _uuid(document["failed_deployment_id"])
        and document["failed_deployment_id"] != deployment.id
        and isinstance(document["recovery_journal_sha256"], str)
        and re.fullmatch(r"[a-f0-9]{64}", document["recovery_journal_sha256"])
        and type(document["highest_release_sequence"]) is int
        and document["highest_release_sequence"] == policy.target["target_release_sequence"],
        "Invalid immutable machine recovery retry binding")
    return document


def parent_evidence(session, failed, policy):
    from . import clientflow_machine_install as machine
    from .clientflow_qualification_authority import require_recovery_arm
    from .clientflow_qualification_evidence import classify_recovery

    managed.require(failed is not None and failed.requested_by_user_id is None
        and failed.allow_downgrade is False and failed.state == "rolled_back"
        and failed.completed_at is not None and _uuid(failed.id)
        and machine.fleet_scope(policy, failed.client_id) is not None,
        "An exact completed fleet machine recovery is required")
    historical = managed.historical_order_policy(session, failed)
    managed.require(historical == policy, "Recovery retry edge differs")
    auth = managed._events(session, failed.id, "managed_forward_authorized")
    managed.require(len(auth) == 1 and isinstance(auth[0].payload, dict)
        and isinstance(auth[0].payload.get(machine.ORDER_FIELD), dict)
        and FIELD not in auth[0].payload[machine.ORDER_FIELD],
        "Recovery retry cannot chain another retry")
    original = machine.bound_order(session, failed)
    managed.require(original["authority"] == machine.AUTHORITY,
        "Only an original machine installation may anchor recovery retry")
    require_recovery_arm(session, failed)
    proof = classify_recovery(session, failed, policy)
    managed.require(proof["kind"] == "incoming_failed_update", "Recovery direction differs")
    events = []
    for kind in ("rollback_started", "rolled_back"):
        event = managed._credential_event(session, failed, kind)
        managed.require(event.credential_id == original["credential_id"]
            and event.deployment_id == failed.id and _uuid(event.id),
            "Recovery event identity differs")
        events.append({"id": event.id, "event_type": kind,
            "credential_id": event.credential_id, "payload": event.payload,
            "received_at": _utc(event.received_at).isoformat()})
    managed.require(_utc(failed.requested_at) <= datetime.fromisoformat(events[0]["received_at"])
        <= _utc(failed.completed_at) <= datetime.fromisoformat(events[1]["received_at"]),
        "Recovery event chronology differs")
    return {"schema_version": 1, "failed_deployment_id": failed.id,
            "recovery_journal_sha256": fingerprint({"proof": proof, "events": events}),
            "highest_release_sequence": policy.target["target_release_sequence"]}, original


def require_parent(session, deployment, policy, binding):
    """Revalidate immutable historical linkage without requiring fresh startup."""
    from . import clientflow_machine_install as machine
    exact = validate(binding[FIELD], deployment, policy,
                     fleet=machine.fleet_scope(policy, deployment.client_id) is not None)
    failed = session.get(ClientFlowDeployment, exact["failed_deployment_id"])
    managed.require(failed is not None and failed.client_id == deployment.client_id
        and failed.completed_at is not None
        and _utc(failed.requested_at) < _utc(deployment.requested_at)
        and _utc(failed.completed_at) <= _utc(deployment.requested_at),
        "Recovery retry parent chronology or client differs")
    observed, original = parent_evidence(session, failed, policy)
    finish = managed._credential_event(session, failed, "rolled_back")
    managed.require(_utc(finish.received_at) <= _utc(deployment.requested_at),
                    "Recovery receipt must precede retry")
    managed.require(exact == observed
        and original["credential_id"] == binding["credential_id"]
        and original["organization_id"] == binding["organization_id"]
        and original["registry_sha256"] == binding["registry_sha256"]
        and original["rotation_plan_sha256"] == binding["rotation_plan_sha256"]
        and original["survey_id"] != binding["survey_id"], "Recovery retry binding differs")
    return failed


def eligible_parent(session, rows, policy):
    """Only a single original, explicitly armed, completed recovery may retry."""
    if len(rows) != 1 or rows[0].state != "rolled_back":
        return None
    failed = rows[0]
    try:
        latest = managed.latest_order(session, failed.client_id)
        managed.require(latest is not None and latest.id == failed.id,
                        "Another deployment follows recovery")
        parent_evidence(session, failed, policy)
        return failed
    except (ValueError, RuntimeError, OSError, TypeError, KeyError, AttributeError):
        return None


def require_idle_inventory(report, reconciled, *, failed, policy, references):
    """Require the post-recovery authenticated idle root survey and cached bytes."""
    cid = failed.client_id
    source, target = policy.source, policy.target
    managed.require(report["client_id"] == cid
        and datetime.fromisoformat(report["observed_at"]) >= _utc(failed.completed_at)
        and reconciled["installed"].get(cid) == source["target_release_id"]
        and reconciled["installed_high_water"].get(cid) == target["target_release_sequence"],
        "Recovery retry needs fresh restored source and preserved high-water")
    inventory = report["inventory"]
    managed.require(inventory["active_release_id"] == source["target_release_id"]
        and inventory["previous_release_id"] is None
        and inventory["highest_release_sequence"] == target["target_release_sequence"],
        "Idle restored installation inventory differs")
    records = {row["target_release_id"]: row for row in inventory["records"]}
    managed.require(len(records) == len(inventory["records"]), "Duplicate cached release")
    for snapshot in (source, target):
        rid = snapshot["target_release_id"]
        reference = references.get(rid)
        managed.require(reference is not None and reference["snapshot"] == snapshot
            and reference["downloaded_bytes_verified"] is True
            and records.get(rid) == {**snapshot, "manifest_sha256": reference["manifest_sha256"]},
            "Recovery retry cache or independent archive differs")


def cycle_rows(session, rows):
    """Retain raw history; return only the verified logical install/cycle tail."""
    from . import clientflow_machine_install as machine
    if len(rows) < 2 or rows[0].state != "rolled_back":
        return rows
    managed.require(len(rows) <= 4, "Machine recovery/cycle history exceeds bound")
    second = rows[1]
    binding = machine.bound_order(session, second)
    managed.require(FIELD in binding
        and binding[FIELD]["failed_deployment_id"] == rows[0].id,
        "Recovery retry does not bind first attempt")
    for row in rows[2:]:
        managed.require(FIELD not in machine.bound_order(session, row),
                        "Multiple recovery retries are forbidden")
    return rows[1:]
