"""Authenticated central dependency review for local release retention.

The result is a snapshot, NOT deletion authority. SQL row locks end with the
HTTP transaction. A future durable operation reservation and completion
protocol must independently bind these observations and exclude other writers.
Do not poll this expensive fleet-wide promotion review.
"""
from __future__ import annotations

import hashlib
import json

from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import select

from . import clientflow_managed_rollout as managed
from .clientflow_deployments import utcnow
from .clientflow_rollback_models import ClientFlowRollbackPermit
from .clientflow_update_models import ClientFlowUpdateCredential
from .clientflow_managed_release_registry import validate_registry
from .models import Client

ID = r"^clientflow-(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)-seq-[1-9][0-9]*$"
SHA = r"^[a-f0-9]{64}$"


class LocalReleaseObservation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    target_release_id: str = Field(pattern=ID, max_length=160)
    target_version: str = Field(pattern=r"^(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)$", max_length=40)
    target_release_sequence: int = Field(gt=0, le=2147483647)
    bundle_sha256: str = Field(pattern=SHA)
    bundle_size: int = Field(gt=0, le=2**63-1)
    release_approval_reference: str = Field(min_length=1, max_length=200)
    release_candidate_sha256: str = Field(pattern=SHA)
    source_commit: str = Field(pattern=r"^[a-f0-9]{40}$")
    manifest_sha256: str = Field(pattern=SHA)


class LocalRetentionReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    active_release_id: str = Field(pattern=ID, max_length=160)
    previous_release_id: str = Field(pattern=ID, max_length=160)
    highest_release_sequence: int = Field(gt=0, le=2147483647)
    records: list[LocalReleaseObservation] = Field(min_length=2, max_length=128)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=True, allow_nan=False).encode()).hexdigest()


def review_inventory(registry, inventory, *, source, target):
    """Match immutable snapshot fields; a reported local manifest is not attestation."""
    validate_registry(registry)
    data = inventory.model_dump()
    rows = {}
    seen_sequences = set()
    for row in data["records"]:
        rid = row["target_release_id"]
        seq = row["target_release_sequence"]
        managed.require(rid == f"clientflow-{row['target_version']}-seq-{seq}"
                        and rid not in rows and seq not in seen_sequences,
                        "Local release inventory is ambiguous")
        rows[rid] = row
        seen_sequences.add(seq)
    active, previous = target["target_release_id"], source["target_release_id"]
    managed.require(active != previous and data["active_release_id"] == active
                    and data["previous_release_id"] == previous
                    and data["highest_release_sequence"] == target["target_release_sequence"]
                    and max(seen_sequences) == target["target_release_sequence"]
                    and {active, previous} <= set(rows),
                    "Local active, predecessor or high-water differs")
    registered = {row["snapshot"]["target_release_id"]: row["snapshot"]
                  for row in registry["releases"]}
    managed.require(registered.get(active) == target and registered.get(previous) == source,
                    "Installed pair is not registered")
    protected, review, held = [], [], []
    for rid, row in sorted(rows.items(), key=lambda item: item[1]["target_release_sequence"]):
        expected = registered.get(rid)
        if expected is not None:
            reported = {key: value for key, value in row.items() if key != "manifest_sha256"}
            managed.require(reported == expected, "Reported release differs from registered bytes")
        if rid in {active, previous}:
            protected.append(rid)
        elif expected is None:
            held.append({"release_id": rid, "reason": "unregistered_historical_release"})
        else:
            review.append({"release_id": rid, "snapshot": expected,
                           "reported_manifest_sha256": row["manifest_sha256"]})
    # Deterministic identity independent of directory iteration order.
    data["records"] = [rows[rid] for rid in sorted(rows)]
    return {"inventory_sha256": digest(data), "protected_release_ids": protected,
            "review_candidates": review, "held_releases": held}


def review_local_retention(session, *, client_id, credential_id, inventory):
    # Existing promotion review establishes closed exact standard, machine
    # recovery, physical acceptance, archive/store binding and global
    # quiescence. Its locks follow client IDs then singleton release control.
    policy = managed.current_policy()
    result = managed.review_promotion(session, now=utcnow(), lock=True)
    managed.require(result["mode"] == "bound" and policy.enabled is False,
                    "Local retention requires promoted closed standard")
    # Expiry does not prove a delivered rollback was not consumed. Until
    # delivery/claim/receipt integration exists, even expired issued permits
    # for this client require reconciliation before a retention review.
    managed.require(session.exec(select(ClientFlowRollbackPermit.id).where(
        ClientFlowRollbackPermit.client_id == client_id,
        ClientFlowRollbackPermit.state == "issued").limit(1)).first() is None,
        "Unresolved rollback permit blocks retention")
    credentials = session.exec(select(ClientFlowUpdateCredential.id).where(
        ClientFlowUpdateCredential.client_id == client_id,
        ClientFlowUpdateCredential.revoked_at.is_(None)).limit(2)).all()
    managed.require(credentials == [credential_id], "Retention credential changed")
    client = session.get(Client, client_id)
    managed.require(client is not None, "Retention client missing")
    managed.require_physical_target(session, client_id, policy)
    latest = managed.latest_order(session, client_id)
    managed.require(latest is not None and latest.state == "succeeded"
                    and latest.completed_at is not None,
                    "Retention requires exact latest successful installation")
    historical = managed.historical_order_policy(session, latest)
    managed.require(historical.target == policy.target
                    and historical.source == policy.source,
                    "Installed predecessor differs from current certified edge")
    managed.require_success_evidence(session, latest, historical)
    registry = managed.load_registry()
    review = review_inventory(registry, inventory, source=historical.source,
                              target=historical.target)
    return {
        "mode": "read_only_local_retention_review",
        "client_id": client_id, "credential_id": credential_id,
        "organization_id": client.organization_id,
        "deployment_id": latest.id,
        "physical_acceptance_id": result["physical_acceptance_id"],
        "control_revision": result["control"]["revision"],
        "registry_sha256": digest(registry),
        **review,
        "central_dependencies_reviewed": True,
        "local_payload_integrity_verified": False,
        "independent_archive_bytes_verified": False,
        "durable_reservation_required": True,
        "deletion_authorized": False,
        "automatic_cleanup_enabled": False,
    }
