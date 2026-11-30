"""Separate, append-only managed in-place repair evidence.

Never convert recovery_failed to rolled_back, mint an update authorization,
or use an operator repair to qualify a release. The machine's existing Update
identity reports a locally verified committed repair; a superadmin explicitly
attests; the same machine finalizes the exact released coordinator binding.
"""
from __future__ import annotations

import hashlib
import json
import re

from . import clientflow_managed_rollout as managed

REPORT = "managed_local_repair_reported"
ACK = "operator_recovery_acknowledged"
FINAL = "managed_local_repair_finalized"
SHA = re.compile(r"[a-f0-9]{64}\Z")
REQUIRE = managed.require


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
        ensure_ascii=True).encode("ascii")).hexdigest()


def context(session, deployment):
    """Prove the original terminal failure, not a new order or rollback."""
    from .clientflow_qualification_authority import marker, armed, credential_binding
    REQUIRE(deployment.state == "recovery_failed" and deployment.completed_at is not None
            and managed.is_managed(deployment), "Managed recovery failure required")
    policy = managed.historical_order_policy(session, deployment)
    start = managed._credential_event(session, deployment, "activation_started")
    failed = managed._credential_event(session, deployment, "recovery_failed")
    REQUIRE(start.credential_id == failed.credential_id
            and start.received_at <= failed.received_at
            and start.payload == {"previous_state": "staged"}
            and failed.payload.get("failure_code") == deployment.failure_code
            and deployment.failure_code == "local_activation_recovery_failed",
            "Original authenticated in-place failure required")
    qualification = marker(session, deployment)
    if qualification is not None:
        REQUIRE(qualification == policy and armed(session, deployment, policy)
                and credential_binding(session, deployment) == failed.credential_id,
                "Original qualification identity required")
    REQUIRE(not managed._events(session, deployment.id, "rolled_back")
            and not managed._events(session, deployment.id, "succeeded"),
            "Conflicting terminal deployment evidence")
    return policy, failed


def proof_document(deployment, policy, journal_sha256, highest_release_sequence):
    REQUIRE(isinstance(journal_sha256, str) and SHA.fullmatch(journal_sha256)
            and type(highest_release_sequence) is int
            and highest_release_sequence == policy.target["target_release_sequence"],
            "Repair journal or anti-rollback high-water mismatch")
    return {"schema_version": 1, "deployment_id": deployment.id,
            "client_id": deployment.client_id, "policy_revision": policy.revision,
            "source": dict(policy.source), "target": dict(policy.target),
            "journal_sha256": journal_sha256,
            "highest_release_sequence": highest_release_sequence,
            "healthy": True, "need_daemon_reload": False}


def inspect(session, deployment):
    policy, failed = context(session, deployment)
    groups = [managed._events(session, deployment.id, kind) for kind in (REPORT, ACK, FINAL)]
    REQUIRE(all(len(rows) <= 1 for rows in groups), "Ambiguous local repair evidence")
    report, ack, final = (rows[0] if rows else None for rows in groups)
    stage, proof_sha = "awaiting_client", None
    if report is None:
        REQUIRE(ack is None and final is None, "Repair acknowledgement lacks machine evidence")
    else:
        body = report.payload
        REQUIRE(isinstance(body, dict) and isinstance(body.get("proof"), dict),
                "Malformed repair evidence")
        document = proof_document(deployment, policy, body["proof"].get("journal_sha256"),
                                  body["proof"].get("highest_release_sequence"))
        proof_sha = digest(document)
        REQUIRE(body == {"proof": document, "proof_sha256": proof_sha}
                and report.credential_id == failed.credential_id
                and failed.received_at <= report.received_at,
                "Local repair report mismatch")
        stage = "awaiting_admin"
        if ack is None:
            REQUIRE(final is None, "Repair finalization lacks human acknowledgement")
        else:
            body = ack.payload
            REQUIRE(isinstance(body, dict) and set(body) == {
                    "restored_version", "verified_local_state", "actor_user_id", "reason",
                    "proof_sha256"}
                    and ack.credential_id is None and report.received_at <= ack.received_at
                    and body["restored_version"] == policy.source["target_version"]
                    and body["verified_local_state"] is True
                    and type(body["actor_user_id"]) is int and body["actor_user_id"] > 0
                    and isinstance(body["reason"], str) and 12 <= len(body["reason"]) <= 500
                    and body["proof_sha256"] == proof_sha,
                    "Local repair operator acknowledgement mismatch")
            stage = "awaiting_local_finalize"
            if final is not None:
                REQUIRE(final.credential_id == failed.credential_id
                        and ack.received_at <= final.received_at
                        and final.payload == {"proof_sha256": proof_sha,
                                              "coordinator_released": True},
                        "Local repair finalization mismatch")
                stage = "finalized"
    return {"deployment_id": deployment.id, "client_id": deployment.client_id,
            "source": dict(policy.source), "target": dict(policy.target),
            "policy_revision": policy.revision, "stage": stage, "proof_sha256": proof_sha,
            "automatic_recovery_passed": False, "deployment_authorized": False}


def require_completed(session, deployment):
    status = inspect(session, deployment)
    REQUIRE(status["stage"] == "finalized", "Lokal reparation er ikke afsluttet og verificeret")
    return status


def live(session, deployment, *, credential_id=None, lock=False):
    """Only the current failed operation can be repaired through this path."""
    from .clientflow_deployments import active_deployment, deployment_for_update
    if lock:
        managed.lock_system_client(session, deployment.client_id)
        deployment = deployment_for_update(session, deployment.id)
        session.refresh(deployment)
    policy, failed = context(session, deployment)
    if credential_id is not None:
        managed.require_credential(session, deployment, credential_id)
        REQUIRE(credential_id == failed.credential_id, "Original Update identity required")
    client = session.get(managed.Client, deployment.client_id)
    managed.require_scope_binding(session, deployment, client)
    latest = managed.latest_order(session, client.id)
    REQUIRE(latest is not None and latest.id == deployment.id
            and active_deployment(session, client_id=client.id, for_update=lock) is None
            and managed.active_system_command(session, client.id) is None,
            "Another deployment or system command exists")
    presence = managed.load_client_presence(session, client).status
    REQUIRE(presence.is_online and presence.agent_version == policy.source["target_version"],
            "Fresh restored source presence required")
    managed.registered_runtime_record(client, presence.agent_version, expected=policy.source)
    # Exclude only the exact current failed row; every earlier row must prove
    # installation of the original source through the canonical history gate.
    managed.require_source_evidence(session, client, policy, exclude_deployment_id=deployment.id)
    return deployment, policy, inspect(session, deployment)


def report(session, deployment, credential_id, journal_sha256, highest_release_sequence, proof_sha256):
    from .clientflow_deployments import append_event
    deployment, policy, state = live(session, deployment, credential_id=credential_id, lock=True)
    document = proof_document(deployment, policy, journal_sha256, highest_release_sequence)
    REQUIRE(digest(document) == proof_sha256, "Repair report digest mismatch")
    if state["stage"] != "awaiting_client":
        REQUIRE(state["proof_sha256"] == proof_sha256, "Repair report replay mismatch")
        return state
    append_event(session, deployment_id=deployment.id, event_type=REPORT,
        credential_id=credential_id, payload={"proof": document, "proof_sha256": proof_sha256})
    session.flush()
    return inspect(session, deployment)


def acknowledge(session, deployment, actor, proof_sha256, reason):
    from .clientflow_deployments import append_event
    deployment, policy, state = live(session, deployment, lock=True)
    REQUIRE(actor.is_superadmin is True and actor.is_active is True
            and type(actor.id) is int and actor.id > 0
            and isinstance(reason, str) and 12 <= len(reason.strip()) <= 500,
            "Active superadministrator and explicit repair reason required")
    REQUIRE(state["stage"] == "awaiting_admin" and state["proof_sha256"] == proof_sha256,
            "Repair acknowledgement requires the exact machine proof")
    append_event(session, deployment_id=deployment.id, event_type=ACK, payload={
        "restored_version": policy.source["target_version"], "verified_local_state": True,
        "actor_user_id": actor.id, "reason": reason.strip(), "proof_sha256": proof_sha256})
    session.flush()
    return inspect(session, deployment)


def finalize(session, deployment, credential_id, proof_sha256):
    from .clientflow_deployments import append_event
    deployment, _, state = live(session, deployment, credential_id=credential_id, lock=True)
    REQUIRE(state["stage"] in {"awaiting_local_finalize", "finalized"}
            and state["proof_sha256"] == proof_sha256,
            "Coordinator finalization requires exact acknowledged repair")
    if state["stage"] == "finalized":
        return state
    append_event(session, deployment_id=deployment.id, event_type=FINAL,
        credential_id=credential_id, payload={"proof_sha256": proof_sha256,
                                              "coordinator_released": True})
    session.flush()
    return require_completed(session, deployment)



def pending_repair_inventory(session):
    """Use the same recovery gate as deployment admission, not terminal history.

    Completed repairs are never offered again. Unverifiable or non-current
    failures remain visible as a warning, not as selectable repair authority.
    Query only approved clients with historical recovery failures; bounded by
    the existing fleet limit, not the last twenty deployments.
    """
    from sqlmodel import select
    from .models import Client
    from .clientflow_update_models import ClientFlowDeployment
    from .clientflow_deployments import unacknowledged_recovery_failure

    candidates = session.exec(select(Client.id, Client.name)
        .join(ClientFlowDeployment, ClientFlowDeployment.client_id == Client.id)
        .where(Client.status == "approved", Client.deleted_at.is_(None),
               ClientFlowDeployment.state == "recovery_failed")
        .distinct().order_by(Client.id).limit(1001)).all()
    rows = []
    for client_id, name in candidates[:1000]:
        failure = unacknowledged_recovery_failure(session, client_id=client_id)
        if failure is None:
            continue
        stage = "review_required"
        if managed.is_managed(failure):
            latest = managed.latest_order(session, client_id)
            if latest is not None and latest.id == failure.id:
                try:
                    proof = inspect(session, failure)
                    if proof["stage"] != "finalized":
                        stage = proof["stage"]
                except (ValueError, RuntimeError, OSError):
                    pass
        rows.append({"id": failure.id, "client_id": client_id, "client_name": name,
                     "target_version": failure.target_version, "state": "recovery_failed",
                     "repair_stage": stage})
    return {"pending_recoveries": rows, "pending_recoveries_complete": len(candidates) <= 1000}
