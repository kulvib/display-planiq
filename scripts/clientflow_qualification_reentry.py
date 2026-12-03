"""Read-only exact selected rollback plus forward-reinstall evidence.

Only server-owned orders and authenticated, fully closed client journals
count. Successful incoming automatic recovery is not this exercise.
No operation is ordered or authorized by this observer.
"""
from __future__ import annotations

from sqlmodel import select

from service1 import clientflow_managed_rollout as managed
from service1 import clientflow_managed_rollback_preparation as prep
from service1 import clientflow_managed_rollback_closure as closure
from service1 import clientflow_managed_rollback_delivery as delivery
from service1 import clientflow_forward_reinstall as reinstall
from service1.clientflow_local_retention_review import digest
from service1.clientflow_update_models import ClientFlowDeployment
from service1.models import Client


def verify_cycle(session, client, deployment, policy, archive):
    historical = managed.historical_order_policy(session, deployment)
    binding = reinstall.order_binding(session, deployment, historical)
    if binding is None:
        return None
    managed.require(deployment.client_id == client.id and deployment.state == "succeeded"
                    and deployment.completed_at is not None
                    and historical.target == policy.target
                    and historical.revision == policy.revision,
                    "Reinstall release or client differs")
    original = session.get(ClientFlowDeployment, binding["original_deployment_id"])
    managed.require(original is not None and original.id != deployment.id
                    and original.client_id == client.id and original.state == "succeeded"
                    and original.completed_at is not None,
                    "Original successful installation missing")
    prior = managed.historical_order_policy(session, original)
    managed.require(prior.target == policy.target and prior.revision == policy.revision,
                    "Original installation release differs")
    managed.require_success_evidence(session, original, prior)
    row, body = prep._get(session, client.id, binding["rollback_operation_id"])
    doc = body["request"]
    marker = closure._closed_marker(session, row, body)
    managed.require(marker is not None and row.deployment_id == original.id
                    and doc.get("schema_version") == 2
                    and doc["organization_id"] == client.organization_id
                    and doc["source"] == policy.target and doc["target"] == historical.source
                    and doc.get("installation_source") in {"server", "local"}
                    and prep._marker(session, row, body, prep.CANCELLED) is None
                    and digest(marker.payload) == binding["rollback_closure_sha256"],
                    "Exact selected rollback closure differs")
    result = delivery._result(session, row, body)
    installation = marker.payload["installation"]
    managed.require(result is not None and result.payload["result"]["receipt"]["outcome"] == "succeeded"
                    and installation == closure.installation_after(session, original)
                    and installation["snapshot"] == historical.source
                    and installation["highest_release_sequence"] == binding["highest_release_sequence"]
                    == policy.target["target_release_sequence"]
                    and installation["previous_release_id"] == policy.target["target_release_id"]
                    and original.completed_at <= row.received_at <= marker.received_at
                    <= deployment.requested_at <= deployment.completed_at,
                    "Rollback outcome or chronological chain differs")
    managed.require(archive["snapshot"] == policy.target
                    and binding["manifest_sha256"] == archive["manifest_sha256"]
                    and binding["source_tree_sha256"] == archive["source_tree_sha256"],
                    "Reinstall archive identity differs")
    managed.require_success_evidence(session, deployment, historical)
    success = managed._credential_event(session, deployment, "succeeded")
    reinstall.require_issued(session, deployment, success.credential_id)
    return {"installation_source": doc["installation_source"],
            "rollback_operation_id": row.id, "reinstall_deployment_id": deployment.id,
            "original_deployment_id": original.id, "rollback_closure_sha256": binding["rollback_closure_sha256"]}


def observe_cycles(session, client_id, policy, archive):
    client = session.get(Client, client_id)
    managed.require(client is not None and client.deleted_at is None and client.status == "approved",
                    "Approved test client missing")
    rows = session.exec(select(ClientFlowDeployment).where(
        ClientFlowDeployment.client_id == client_id,
        ClientFlowDeployment.target_release_id == policy.target["target_release_id"],
        ClientFlowDeployment.state == "succeeded",
    ).order_by(ClientFlowDeployment.requested_at.desc(), ClientFlowDeployment.id.desc()).limit(101)).all()
    managed.require(len(rows) <= 100, "Reinstall evidence inventory exceeds bound")
    cycles = []
    for row in rows:
        # Legacy or ordinary installations are not selected-reinstall cycles.
        if reinstall.order_binding(session, row) is None:
            continue
        evidence = verify_cycle(session, client, row, policy, archive)
        if evidence is not None:
            cycles.append(evidence)
    managed.require(len({row["rollback_operation_id"] for row in cycles}) == len(cycles),
                    "Rollback cycle reused")
    return cycles
