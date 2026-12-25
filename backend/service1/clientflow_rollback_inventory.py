"""Selected-client, authenticated release availability observation.

No execution, deletion, signing, or rotation authority. The existing v1
root inventory command is reused with a separate server-owned purpose.
A local observation identifies registered package metadata, not proof of
intact installed runtime bytes. Revalidate under execution authority later.
"""
from datetime import timedelta

from sqlmodel import select

from . import clientflow_managed_rollout as managed
from . import clientflow_rotation_inventory as survey
from .client_domain_models import ClientCommand
from .client_presence import load_client_presence
from .clientflow_deployments import active_deployment, unacknowledged_recovery_failure
from .clientflow_managed_release_registry import validate_registry
from .clientflow_release_artifacts import (
    _artifact_root, inspect_published_release_artifact,
)
from .clientflow_release_security_policy import require_centrally_eligible_release
from .clientflow_rollback_archive_reference import load_reference
from .clientflow_retention_reservation import require_no_pending
from .clientflow_rollback_models import ClientFlowRollbackPermit
from .clientflow_update_models import ClientFlowDeployment, ClientFlowDeploymentEvent
from .models import Client
from .system_control import active_system_command, lock_system_client


def _current_source(session, client):
    survey.require(client is not None and client.status == "approved"
                   and client.deleted_at is None, "Approved client required")
    require_no_pending(session, client_id=client.id)
    survey.require(active_deployment(session, client_id=client.id) is None
                   and unacknowledged_recovery_failure(session, client_id=client.id) is None,
                   "Unresolved release operation")
    survey.require(session.exec(select(ClientFlowRollbackPermit.id).where(
        ClientFlowRollbackPermit.client_id == client.id,
        ClientFlowRollbackPermit.state == "issued").limit(1)).first() is None,
        "Unresolved rollback permit")
    status = load_client_presence(session, client).status
    survey.require(status.is_online and bool(status.agent_version), "Current client status required")
    record = managed.registered_runtime_record(client, status.agent_version)
    managed.require_installed_evidence(session, client, record["snapshot"])
    return record["snapshot"]


def _scope(row, client, credential, registry, *, actor_user_id):
    return (row is not None and row.idempotency_key == survey.ROLLBACK_PREFIX + row.id
            and row.requested_by_user_id == actor_user_id
            and survey._request_matches(row, credential, client,
                                        registry_fingerprint=survey.fingerprint(registry)))


def queue_inventory(session, *, client_id, survey_id, actor_user_id):
    """One bounded read per selected client; duplicate request is idempotent."""
    from .clientflow_managed_rollback_preparation import _actor
    identifier = survey.command_id(survey_id, client_id)
    lock_system_client(session, client_id)
    _actor(session, actor_user_id)
    client = session.get(Client, client_id)
    registry = survey.load_registry()
    _current_source(session, client)
    credential = survey._credential_map(session, [client_id])[client_id]
    prior = session.get(ClientCommand, identifier)
    if prior is not None:
        survey.require(_scope(prior, client, credential, registry,
                              actor_user_id=actor_user_id), "Inventory request scope differs")
        return {"survey_id": survey_id, "client_id": client_id,
                "state": survey._public_batch(survey_id, {client_id: prior},
                                              now=survey.utcnow())["clients"][0]["state"],
                "rollback_authorized": False}
    survey.require(active_system_command(session, client_id) is None, "Client System operation pending")
    now = survey.utcnow()
    payload = survey._binding(client, credential, survey._statuses(session, [client_id]).get(client_id),
        survey_id=survey_id, registry_fingerprint=survey.fingerprint(registry), now=now)
    row = ClientCommand(id=identifier, client_id=client_id, domain="system",
        command_type=survey.ACTION, schema_version=1, payload=payload,
        idempotency_key=survey.ROLLBACK_PREFIX + identifier, requested_by_user_id=actor_user_id,
        requested_at=now, available_at=now, expires_at=now + timedelta(seconds=survey.TTL_SECONDS),
        status="queued", max_attempts=3)
    session.add(row)
    survey.queue_wakeup_after_commit(session, domain="system", client_id=client_id)
    session.flush()
    survey.queue_release_admin_wakeup(session)
    return {"survey_id": survey_id, "client_id": client_id, "state": "queued",
            "rollback_authorized": False}


def _server_status(record):
    """Only exact, policy-retained bytes qualify as Server availability.

    A corrupt or inaccessible server copy is not silently treated as missing.
    Never hash an unbounded historical archive on an operator read.
    """
    snapshot = record["snapshot"]
    try:
        path = _artifact_root() / (snapshot["target_release_id"] + ".tar")
        try:
            path.lstat()
        except FileNotFoundError:
            return "absent"
        actual = inspect_published_release_artifact(record["release"])
        if {
            "target_release_id": actual.release_id, "target_version": actual.version,
            "target_release_sequence": actual.release_sequence, "bundle_size": actual.bundle_size,
            "bundle_sha256": actual.bundle_sha256,
            "release_approval_reference": actual.approval_reference,
            "release_candidate_sha256": actual.candidate_sha256, "source_commit": actual.source_commit,
        } == snapshot:
            return "verified"
    except (ValueError, RuntimeError, OSError, KeyError, TypeError):
        pass
    return "unverified"


def project_versions(registry, *, source, records, ubuntu_version):
    """Project earlier ordinary releases, independently of storage retention.

    A source preference is not compatibility/installation authorization:
    multi-version rollback requires its own signed execution contract.
    """
    validate_registry(registry)
    registered = {row["snapshot"]["target_release_id"]: row for row in registry["releases"]}
    source_id = source["target_release_id"]
    survey.require(source_id in registered and registered[source_id]["snapshot"] == source,
                   "Installed source differs from registry")
    reference = {row["snapshot"]["target_release_id"]: row
                 for row in load_reference(registry)["verified"]}
    local = {record["target_release_id"]: record for record in records}
    survey.require(len(local) == len(records), "Ambiguous observed releases")
    retained = set(registry["retained_release_ids"])
    archived = set(registry.get("archived_qualification_ids", []))
    versions = []
    for rid, row in registered.items():
        snap = row["snapshot"]
        if (rid in archived or snap["target_release_sequence"] >= source["target_release_sequence"]
                or ubuntu_version not in row["release"]["ubuntu_compatibility"]["certified_versions"]):
            continue
        try:
            require_centrally_eligible_release(release_id=rid,
                release_sequence=snap["target_release_sequence"])
        except (ValueError, RuntimeError):
            continue
        observed = local.get(rid)
        local_reported = (observed is not None and {
            k: v for k, v in observed.items() if k != "manifest_sha256"} == snap
            and observed.get("manifest_sha256") == reference[rid]["manifest_sha256"])
        server = _server_status(row) if rid in retained else "not_retained"
        if server not in {"verified", "unverified", "absent", "not_retained"}:
            raise ValueError("Invalid server observation")
        if not local_reported and server != "verified":
            continue
        preferred = ("server" if server == "verified" else "local"
                     if local_reported and rid not in retained and server == "not_retained" else None)
        # Advisory availability only: the order still rechecks every gate,
        # exact inventory, actor, locks, source trust and security policy.
        from . import clientflow_selected_rollback as selected
        order_available = False
        blockers = []
        if preferred is None:
            blockers.append("server_not_verified")
        elif not selected.source_enabled(preferred):
            blockers.append("source_protocol_closed")
            reviewed = (selected.pair_policy.REVIEWED_SERVER_PAIRS if preferred == "server"
                        else selected.pair_policy.REVIEWED_LOCAL_PAIRS)
            if (source["bundle_sha256"], snap["bundle_sha256"]) not in reviewed:
                blockers.append("exact_pair_not_reviewed")
        else:
            try:
                selected.select_pair(registry, source_id=source_id, target_id=rid,
                    ubuntu_version=ubuntu_version, installation_source=preferred)
            except (ValueError, RuntimeError, OSError):
                blockers.append("pair_not_verified")
            else:
                order_available = True
        versions.append({"order_available": order_available, "order_blockers": blockers,
            "release_id": rid, "version": snap["target_version"],
            "release_sequence": snap["target_release_sequence"], "server_status": server,
            "local_reported": local_reported, "local_payload_verified": False,
            "preferred_source": preferred, "rollback_authorized": False})
    return sorted(versions, key=lambda row: row["release_sequence"], reverse=True)


def read_inventory(session, *, client_id, survey_id, actor_user_id):
    identifier = survey.command_id(survey_id, client_id)
    row = session.get(ClientCommand, identifier)
    client = session.get(Client, client_id)
    registry = survey.load_registry()
    survey.require(client is not None, "Unknown inventory client")
    credential = survey._credential_map(session, [client_id])[client_id]
    survey.require(_scope(row, client, credential, registry, actor_user_id=actor_user_id),
                   "Inventory observation scope differs")
    now = survey.utcnow()
    state = survey._public_batch(survey_id, {client_id: row}, now=now)["clients"][0]["state"]
    response = {"survey_id": survey_id, "client_id": client_id, "state": state,
                "source": None, "versions": [], "rollback_authorized": False}
    if state != "succeeded":
        return response
    source = _current_source(session, client)
    survey.require(active_system_command(session, client_id) is None,
                   "Client System operation pending")
    result = row.result
    survey.require(row.completed_at is not None
        and row.requested_at <= row.completed_at <= row.expires_at
        and isinstance(result, dict) and set(result) == {
            "authenticated_credential_id", "authenticated_token_version", "survey"}
        and result["authenticated_credential_id"] == credential.id
        and type(result["authenticated_token_version"]) is int
        and result["authenticated_token_version"] == credential.token_version,
        "Authenticated inventory receipt differs")
    survey.require(session.exec(select(ClientFlowDeployment.id).where(
        ClientFlowDeployment.client_id == client_id,
        ClientFlowDeployment.requested_at >= row.requested_at).limit(1)).first() is None
        and session.exec(select(ClientFlowDeploymentEvent.id).join(ClientFlowDeployment,
            ClientFlowDeployment.id == ClientFlowDeploymentEvent.deployment_id).where(
            ClientFlowDeployment.client_id == client_id,
            ClientFlowDeploymentEvent.received_at >= row.requested_at).limit(1)).first() is None,
        "Release operation changed after inventory request")
    report = survey._validated_report(registry, row, result["survey"], now=now)
    inventory = report["inventory"]
    survey.require(inventory["active_release_id"] == source["target_release_id"],
                   "Inventory active release differs from durable installation")
    return {**response, "source": source, "observed_at": report["observed_at"],
            "inventory_sha256": report["inventory_sha256"],
            "highest_release_sequence": inventory["highest_release_sequence"],
            "versions": project_versions(registry, source=source, records=inventory["records"],
                                         ubuntu_version=client.ubuntu_version)}
