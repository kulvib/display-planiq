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


def _classify_recovery(session, deployment, policy, mark_stage):
    mark_stage("completed_recovery")
    managed.require(deployment.state == "rolled_back" and deployment.completed_at is not None,
                    "No completed authenticated recovery")
    mark_stage("historical_policy_binding")
    historical = managed.historical_order_policy(session, deployment)
    mark_stage("release_edge_binding")
    if (historical.source == policy.source and historical.target == policy.target
            and historical.revision == policy.revision):
        kind = "incoming_failed_update"
    else:
        managed.require(historical.source == policy.target
            and historical.revision == policy.revision + 1
            and historical.target["target_release_sequence"] > policy.target["target_release_sequence"],
            "Recovery does not bind this release")
        mark_stage("qualification_authority")
        markers = managed._events(session, deployment.id, QUALIFICATION_EVENT)
        expected = qualification_order_payload(source=historical.source, target=historical.target,
            revision=historical.revision, client_id=deployment.client_id)
        managed.require(len(markers) == 1 and markers[0].credential_id is None
                        and markers[0].payload == expected,
                        "Separate qualification authorization missing")
        kind = "outgoing_qualification_restore"
    mark_stage("recovery_arm")
    from .clientflow_qualification_authority import require_recovery_arm
    if kind == "outgoing_qualification_restore" or managed._events(session, deployment.id, QUALIFICATION_EVENT):
        require_recovery_arm(session, deployment)
    # The existing verifier binds the immutable historic edge and the same
    # updater credential for rollback_started and rolled_back.
    mark_stage("authenticated_restoration_journal")
    managed.require_restored_source(session, deployment, historical)
    # A machine-owned recovery must also match its original immutable
    # Update credential, not merely two events bearing the same identity.
    if deployment.requested_by_user_id is None:
        mark_stage("machine_recovery_credential_binding")
        from . import clientflow_machine_install as machine
        binding = machine.bound_order(session, deployment)
        for event_type in ("rollback_started", "rolled_back"):
            event = managed._credential_event(session, deployment, event_type)
            managed.require(event.credential_id == binding["credential_id"],
                            "Machine recovery differs from original Update identity")
    return {"kind": kind, "deployment_id": deployment.id, "client_id": deployment.client_id,
            "failed_release_id": historical.target["target_release_id"],
            "failed_bundle_sha256": historical.target["bundle_sha256"],
            "restored_release_id": historical.source["target_release_id"],
            "restored_bundle_sha256": historical.source["bundle_sha256"],
            "policy_revision": historical.revision}


def classify_recovery(session, deployment, policy):
    return _classify_recovery(session, deployment, policy, lambda _: None)


def observe_recovery_inventory(session, client_id, policy):
    """Read-only bounded observation; rejection codes never contain journal data."""
    rows = session.exec(select(ClientFlowDeployment).where(
        ClientFlowDeployment.client_id == client_id,
        ClientFlowDeployment.state == "rolled_back",
    ).order_by(ClientFlowDeployment.requested_at.desc(),
               ClientFlowDeployment.id.desc()).limit(101)).all()
    managed.require(len(rows) <= 100, "Recovery inventory exceeds bound")
    proofs = []
    rejected = {}
    for row in rows:
        stage = "completed_recovery"

        def mark_stage(value):
            nonlocal stage
            stage = value

        try:
            proof = _classify_recovery(session, row, policy, mark_stage)
        except (ValueError, RuntimeError, OSError):
            rejected[stage] = rejected.get(stage, 0) + 1
            continue
        proofs.append(proof)
    return {"candidate_count": len(rows), "proofs": proofs,
            "rejected_by_stage": dict(sorted(rejected.items()))}


def observed_recoveries(session, client_id, policy):
    return observe_recovery_inventory(session, client_id, policy)["proofs"]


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


def require_selected_recovery(session, client_id, policy, deployment_id):
    """Select a concrete, authenticated recovery, not an operator string."""
    managed.require(isinstance(deployment_id, str) and 0 < len(deployment_id) <= 36,
                    "Vælg en verificeret recovery-deployment")
    deployment = session.get(ClientFlowDeployment, deployment_id)
    managed.require(deployment is not None and deployment.client_id == client_id,
                    "Recovery matcher ikke den valgte klient")
    return classify_recovery(session, deployment, policy)


def require_acceptance_recovery(session, acceptance, policy):
    evidence = acceptance.evidence
    managed.require(isinstance(evidence, dict) and isinstance(evidence.get("machine_recovery"), dict),
                    "Fysisk accept mangler bundet recoverybevis")
    recorded = evidence["machine_recovery"]
    actual = require_selected_recovery(session, acceptance.client_id, policy, recorded.get("deployment_id"))
    managed.require(actual == recorded, "Fysisk accept matcher ikke recoverybevis")
    deployment = session.get(ClientFlowDeployment, actual["deployment_id"])
    managed.require(deployment.completed_at <= acceptance.created_at,
                    "Recovery blev ikke afsluttet før accept")
    return actual
