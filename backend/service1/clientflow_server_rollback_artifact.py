"""Default-closed operation-bound Server rollback artifact transport.

Download is not authorization to activate. A separate reviewed capability
and compatibility contract must be released before Server orders can exist.
"""
from . import clientflow_managed_rollback_preparation as prep
from . import clientflow_managed_rollout as managed
from . import clientflow_selected_rollback as selected
from .clientflow_local_retention_review import digest
from .clientflow_release_artifacts import open_published_release_artifact
from .clientflow_release_security_policy import read_release_security_policy
from .clientflow_rollback_archive_reference import load_reference
from .clientflow_rollback_models import ClientFlowRollbackPermit
from .clientflow_managed_rollback_authority import _now
from .system_control import lock_system_client

from . import clientflow_rollback_pair_policy as pair_policy

SERVER_ROLLBACK_PROTOCOL_RELEASED = False


def enabled():
    from .clientflow_managed_rollback_delivery import delivery_enabled
    return SERVER_ROLLBACK_PROTOCOL_RELEASED is True and delivery_enabled()


def artifact_snapshot(artifact):
    return {"target_release_id": artifact.release_id, "target_version": artifact.version,
        "target_release_sequence": artifact.release_sequence, "bundle_size": artifact.bundle_size,
        "bundle_sha256": artifact.bundle_sha256,
        "release_approval_reference": artifact.approval_reference,
        "release_candidate_sha256": artifact.candidate_sha256, "source_commit": artifact.source_commit}


def open_download(session, *, client_id, credential_id, operation_id, request_sha256):
    """Pin and verify the exact retained file; caller closes handle on error.

    No legacy deployment token or arbitrary release URL can enter this path.
    Authentication/replay consumption occurs separately in the updater router.
    """
    from . import clientflow_machine_rollback as machine
    prep.require(enabled() or machine.client_protocol_enabled(client_id),
        "Server rollback protocol not released")
    lock_system_client(session, client_id)
    client, credential = prep._identity(session, client_id, credential_id)
    row, body = prep._get(session, client_id, operation_id)
    doc = body["request"]
    machine_scope = machine.is_machine(doc)
    prep.require(machine.operation_enabled(doc) if machine_scope else enabled(),
        "Server rollback protocol not released")
    prep.require(doc.get("schema_version") == 2 and doc.get("installation_source") == "server"
        and body["request_sha256"] == request_sha256
        and row.credential_id == credential.id and doc["organization_id"] == client.organization_id
        and prep.pending(session, client_id=client_id) == row.id
        and prep._marker(session, row, body, prep.CANCELLED) is None
        and prep._marker(session, row, body, prep.PREPARED) is None
        and session.get(ClientFlowRollbackPermit, row.id) is None,
        "Server rollback download operation differs")
    prep.require(doc["authorization_at"] <= _now() < doc["authorization_expires_at"],
                 "Server rollback authorization expired")
    control, _stable = prep._control(session)
    registry = managed.load_registry()
    policy = read_release_security_policy()
    latest = managed.latest_order(session, client_id)
    prep.require(control.revision == doc["control_revision"] and digest(registry) == doc["registry_sha256"]
        and digest(policy) == doc["security_policy_sha256"] and latest is not None
        and latest.id == row.deployment_id and latest.state == "succeeded",
        "Server rollback authority changed")
    machine.require_actor(session, row, doc, doc["actor_user_id"])
    selected.require_anchor(session, latest, doc, exclude_operation_id=row.id)
    from .clientflow_managed_release_registry import release_record
    from .clientflow_release_security_policy import require_centrally_eligible_release
    from .client_presence import load_client_presence
    from .clientflow_deployments import active_deployment, unacknowledged_recovery_failure
    from .system_control import active_system_command
    src, dst = doc["source"], doc["target"]
    source, target = (release_record(registry, snap["target_release_id"]) for snap in (src, dst))
    prep.require(source["snapshot"] == src and target["snapshot"] == dst
        and src["target_release_sequence"] > dst["target_release_sequence"]
        and (machine_scope or (src["bundle_sha256"], dst["bundle_sha256"]) in pair_policy.REVIEWED_SERVER_PAIRS)
        and dst["target_release_id"] in registry["retained_release_ids"]
        and not {src["target_release_id"], dst["target_release_id"]} & set(registry.get("archived_qualification_ids", []))
        and all(client.ubuntu_version in r["release"]["ubuntu_compatibility"]["certified_versions"] for r in (source, target)),
        "Server rollback pair is not reviewed or retained")
    if machine_scope:
        machine.qualification_pair(registry,source_id=src["target_release_id"],
            target_id=dst["target_release_id"],ubuntu_version=client.ubuntu_version)
    for snap in (src, dst):
        require_centrally_eligible_release(release_id=snap["target_release_id"],
                                          release_sequence=snap["target_release_sequence"])
    status = load_client_presence(session, client).status
    prep.require(status.is_online and status.agent_version == src["target_version"]
        and active_system_command(session, client_id) is None
        and active_deployment(session, client_id=client_id, for_update=True) is None
        and unacknowledged_recovery_failure(session, client_id=client_id) is None,
        "Server rollback client not quiescent")
    reference = {r["snapshot"]["target_release_id"]: r for r in load_reference(registry)["verified"]}
    evidence = reference[dst["target_release_id"]]
    prep.require(evidence["snapshot"] == dst
        and doc["target_manifest_sha256"] == evidence["manifest_sha256"]
        and doc["target_source_tree_sha256"] == evidence["source_tree_sha256"],
        "Server rollback archive evidence differs")
    artifact, handle = open_published_release_artifact(target["release"])
    try:
        prep.require(artifact_snapshot(artifact) == dst
                     and digest(artifact.manifest) == evidence["manifest_sha256"],
                     "Server rollback published bytes differ")
        return artifact, handle
    except BaseException:
        handle.close()
        raise
