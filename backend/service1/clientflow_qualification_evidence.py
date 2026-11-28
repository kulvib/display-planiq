"""Read-only proof of two different managed recovery directions.

An incoming rollback proves a failed target restored its predecessor. An
outgoing qualification proves the current target was itself restored. The
second must have its own explicit server-owned qualification authorization.
Neither proves a human physical inspection, and neither creates authority.
"""
from __future__ import annotations

from sqlmodel import select

from . import clientflow_managed_rollout as managed
from .clientflow_qualification_planning import (
    QUALIFICATION_EVENT, qualification_order_payload,
)
from .clientflow_update_models import ClientFlowDeployment


def classify_recovery(session, deployment, policy):
    managed.require(deployment.state == "rolled_back" and deployment.completed_at is not None,
                    "No completed authenticated recovery")
    historical = managed.historical_order_policy(session, deployment)
    if (historical.source == policy.source and historical.target == policy.target
            and historical.revision == policy.revision):
        kind = "incoming_failed_update"
    else:
        managed.require(historical.source == policy.target
            and historical.revision == policy.revision + 1
            and historical.target["target_release_sequence"] > policy.target["target_release_sequence"],
            "Recovery does not bind this release")
        markers = managed._events(session, deployment.id, QUALIFICATION_EVENT)
        expected = qualification_order_payload(source=historical.source, target=historical.target,
            revision=historical.revision, client_id=deployment.client_id)
        managed.require(len(markers) == 1 and markers[0].credential_id is None
                        and markers[0].payload == expected,
                        "Separate qualification authorization missing")
        kind = "outgoing_qualification_restore"
    # The existing verifier binds the immutable historic edge and the same
    # updater credential for rollback_started and rolled_back.
    managed.require_restored_source(session, deployment, historical)
    return {"kind": kind, "deployment_id": deployment.id, "client_id": deployment.client_id,
            "failed_release_id": historical.target["target_release_id"],
            "failed_bundle_sha256": historical.target["bundle_sha256"],
            "restored_release_id": historical.source["target_release_id"],
            "restored_bundle_sha256": historical.source["bundle_sha256"],
            "policy_revision": historical.revision}


def observed_recoveries(session, client_id, policy):
    rows = session.exec(select(ClientFlowDeployment).where(
        ClientFlowDeployment.client_id == client_id,
        ClientFlowDeployment.state == "rolled_back",
    ).order_by(ClientFlowDeployment.requested_at.desc(),
               ClientFlowDeployment.id.desc()).limit(101)).all()
    managed.require(len(rows) <= 100, "Recovery inventory exceeds bound")
    proofs = []
    for row in rows:
        try:
            proof = classify_recovery(session, row, policy)
        except (ValueError, RuntimeError, OSError):
            continue
        proofs.append(proof)
    return proofs


def require_restored_target_tail(session, client, latest, policy):
    """Keep normal installation evidence valid after an outgoing exercise.

    Never convert a rollback row into success. Re-prove the original durable
    installation and all subsequent rows through the existing history gate.
    """
    proof = classify_recovery(session, latest, policy)
    managed.require(proof["kind"] == "outgoing_qualification_restore"
                    and proof["client_id"] == client.id,
                    "Latest deployment is not a qualified restoration")
    managed.require_installed_evidence(session, client, policy.target)
    return proof
