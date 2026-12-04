"""Single-confirmation selected local rollback order, default closed.

A reviewed pair binds the *approved bundle identities*, not merely version
numbers or a client-reported capability. Never infer v2 compatibility from
an ordinary forward edge. No existing approved source contains v2 support.
Server-first selection is mandatory; Server staging must be implemented and
reviewed before any server-sourced selected order can be created.
"""
from __future__ import annotations

from clientflow_release_format.rollback_permit import reason_hash

from . import clientflow_managed_rollback_preparation as prep
from . import clientflow_managed_rollout as managed
from .clientflow_deployments import append_event
from .clientflow_local_retention_review import digest
from .clientflow_release_security_policy import read_release_security_policy, require_centrally_eligible_release
from .clientflow_rollback_archive_reference import load_reference
from .clientflow_update_models import ClientFlowDeploymentEvent
from .system_control import lock_system_client

from . import clientflow_rollback_pair_policy as pair_policy

SELECTED_LOCAL_PROTOCOL_RELEASED = False


def enabled():
    from .clientflow_managed_rollback_delivery import delivery_enabled
    return SELECTED_LOCAL_PROTOCOL_RELEASED is True and delivery_enabled()


def source_enabled(installation_source):
    if installation_source == "local":
        return enabled()
    if installation_source == "server":
        from .clientflow_server_rollback_artifact import enabled as server_enabled
        return server_enabled()
    return False


def select_pair(registry, *, source_id, target_id, ubuntu_version, installation_source="local"):
    from .clientflow_managed_release_registry import validate_registry, release_record
    validate_registry(registry)
    source, target = release_record(registry, source_id), release_record(registry, target_id)
    src, dst = source["snapshot"], target["snapshot"]
    prep.require(src["target_release_sequence"] > dst["target_release_sequence"]
                 and not {source_id, target_id} & set(registry.get("archived_qualification_ids", []))
                 and all(ubuntu_version in r["release"]["ubuntu_compatibility"]["certified_versions"]
                         for r in (source, target)),
                 "Selected rollback compatibility differs")
    for snap in (src, dst):
        require_centrally_eligible_release(release_id=snap["target_release_id"],
                                          release_sequence=snap["target_release_sequence"])
    prep.require(installation_source in {"local", "server"}, "Unknown rollback installation source")
    if installation_source == "server":
        reviewed = pair_policy.REVIEWED_SERVER_PAIRS
    else:
        reviewed = pair_policy.REVIEWED_LOCAL_PAIRS
    prep.require((src["bundle_sha256"], dst["bundle_sha256"]) in reviewed,
                 "Selected rollback pair is not reviewed")
    reference = {r["snapshot"]["target_release_id"]: r for r in load_reference(registry)["verified"]}
    prep.require(all(reference[snap["target_release_id"]]["snapshot"] == snap for snap in (src, dst)),
                 "Selected rollback archive identity differs")
    return source, target, reference


def require_local_source(registry, target):
    """Server is always preferred; corruption is not an implicit fallback."""
    from .clientflow_rollback_inventory import _server_status
    rid = target["snapshot"]["target_release_id"]
    status = _server_status(target) if rid in registry["retained_release_ids"] else "not_retained"
    prep.require(status in {"absent", "not_retained"},
                 "Selected rollback requires Server staging or Server verification")


def require_source(registry, target, installation_source):
    if installation_source == "local":
        require_local_source(registry, target)
    else:
        from .clientflow_rollback_inventory import _server_status
        prep.require(installation_source == "server"
            and target["snapshot"]["target_release_id"] in registry["retained_release_ids"]
            and _server_status(target) == "verified", "Verified Server rollback artifact required")


def require_anchor(session, deployment, doc, *, exclude_operation_id=None):
    """Validate the actual installation chain, not the global stable version."""
    from .clientflow_managed_rollback_closure import installation_after
    historical = managed.historical_order_policy(session, deployment)
    managed.require_success_evidence(session, deployment, historical)
    installation = installation_after(session, deployment, exclude_operation_id=exclude_operation_id)
    expected = installation or {"snapshot": historical.target,
        "highest_release_sequence": historical.target["target_release_sequence"]}
    prep.require(expected["snapshot"] == doc["source"]
                 and expected["highest_release_sequence"] == doc["highest_release_sequence"],
                 "Selected rollback installation history differs")


def create(session, *, client_id, actor_user_id, request_id, survey_id, source_id,
           target_id, expected_organization_id, expected_revision, reason, reauthenticate):
    """Caller supplies freshly verified reauthentication, rechecked under lock.

    No password, token or password hash is written to the operation. The
    request ID is a durable idempotency key and the exact selected order is
    the authorization intent; local proof is still required before signing.
    """
    from .clientflow_managed_rollback_authority import _now, APPROVAL_TTL
    from .clientflow_rollback_inventory import read_inventory
    from .clientflow_retention_reservation import require_no_pending
    from .clientflow_rollback_readiness import approved_source_trust, require_matching_signer
    from .clientflow_rollback_signing import configured_public_identity
    prep.event_id(prep.REQUESTED, request_id)
    prep.event_id(prep.REQUESTED, survey_id)
    reason = reason.strip()
    reason_sha = reason_hash(reason)
    lock_system_client(session, client_id)
    client, credential = prep._identity(session, client_id)
    control, _stable = prep._control(session)
    prep.require(type(actor_user_id) is int and actor_user_id > 0,
                 "Human selected rollback requires a user")
    reauthenticate()
    prior = session.get(ClientFlowDeploymentEvent, request_id)
    if prior is not None:
        row, body = prep._get(session, client_id, request_id)
        doc = body["request"]
        prep.require(doc.get("schema_version") == 2 and doc["actor_user_id"] == actor_user_id
            and doc["organization_id"] == client.organization_id == expected_organization_id
            and doc["survey_id"] == survey_id and doc["source"]["target_release_id"] == source_id
            and doc["target"]["target_release_id"] == target_id
            and doc["control_revision"] == expected_revision
            and doc["reason_sha256"] == reason_sha,
            "Selected rollback request retry differs")
        return prep._status(session, row, body)
    prep.require(source_enabled("local") or source_enabled("server"), "Selected rollback protocol is not released")
    prep.require(client.organization_id == expected_organization_id and control.revision == expected_revision,
                 "Selected rollback scope changed")
    require_no_pending(session, client_id=client_id)
    inventory = read_inventory(session, client_id=client_id, survey_id=survey_id,
                               actor_user_id=actor_user_id)
    prep.require(inventory["state"] == "succeeded" and inventory["source"]["target_release_id"] == source_id,
                 "Fresh selected rollback inventory required")
    selected = [r for r in inventory["versions"] if r["release_id"] == target_id]
    prep.require(len(selected) == 1 and selected[0]["preferred_source"] in {"local", "server"},
                 "Selected rollback target unavailable")
    installation_source = selected[0]["preferred_source"]
    prep.require(source_enabled(installation_source)
        and (installation_source == "server" or selected[0]["local_reported"] is True),
        "Selected rollback installation source not released")
    registry = managed.load_registry()
    source, target, reference = select_pair(registry, source_id=source_id, target_id=target_id,
        ubuntu_version=client.ubuntu_version, installation_source=installation_source)
    require_source(registry, target, installation_source)
    policy = read_release_security_policy()
    trust = approved_source_trust(source, expected_manifest_sha256=reference[source_id]["manifest_sha256"])
    require_matching_signer(trust, **configured_public_identity(), policy_revision=policy["revision"],
        minimum_safe_release_sequence=policy["minimum_safe_release_sequence"],
        target_sequence=target["snapshot"]["target_release_sequence"])
    latest = managed.latest_order(session, client_id)
    prep.require(latest is not None and latest.state == "succeeded" and latest.completed_at is not None
                 and latest.allow_downgrade is False, "Selected rollback installation anchor missing")
    now = _now()
    doc = {"schema_version": 2, "operation_id": request_id, "client_id": client_id,
        "organization_id": client.organization_id, "credential_id": credential.id,
        "deployment_id": latest.id, "actor_user_id": actor_user_id,
        "source": source["snapshot"], "target": target["snapshot"], "control_revision": control.revision,
        "registry_sha256": digest(registry), "security_policy_sha256": digest(policy),
        "coordination_id": prep.coordination_id(request_id),
        "preparation_event_id": prep.event_id(prep.PREPARED, request_id),
        "cancellation_event_id": prep.event_id(prep.CANCELLED, request_id),
        "cancellation_ack_event_id": prep.event_id(prep.CANCEL_ACK, request_id),
        "closure_event_id": prep.event_id(prep.CLOSED, request_id), "rollback_authorized": False,
        "installation_source": installation_source, "survey_id": survey_id,
        "inventory_sha256": inventory["inventory_sha256"],
        "highest_release_sequence": inventory["highest_release_sequence"],
        "reason": reason, "reason_sha256": reason_sha, "authorization_at": now,
        "authorization_expires_at": now + APPROVAL_TTL}
    if installation_source == "server":
        doc.update(target_manifest_sha256=reference[target_id]["manifest_sha256"],
                   target_source_tree_sha256=reference[target_id]["source_tree_sha256"])
    require_anchor(session, latest, doc)
    body = {"request": doc, "request_sha256": digest(doc)}
    row = append_event(session, deployment_id=latest.id, credential_id=credential.id,
        event_type=prep.REQUESTED, event_id=request_id, payload=body)
    session.flush()
    return prep._status(session, row, body)


def verify_authorization(doc, *, actor_user_id, reason, now):
    from .clientflow_managed_rollback_authority import APPROVAL_TTL
    from . import clientflow_machine_rollback as machine
    if machine.is_machine(doc):
        machine.validate_document(doc)
        prep.require(actor_user_id is None, "Machine rollback cannot impersonate a user")
    else:
        prep.require(type(actor_user_id) is int and actor_user_id > 0,
                     "Selected rollback requires a human actor")
    prep.require(doc.get("schema_version") == 2 and doc.get("installation_source") in {"local", "server"}
                 and type(doc.get("authorization_at")) is int
                 and type(doc.get("authorization_expires_at")) is int
                 and doc["authorization_expires_at"] == doc["authorization_at"] + APPROVAL_TTL
                 and doc["authorization_at"] <= now < doc["authorization_expires_at"]
                 and doc["actor_user_id"] == actor_user_id
                 and doc["reason"] == reason and doc["reason_sha256"] == reason_hash(reason),
                 "Selected rollback authorization differs or expired")


def approve_observation(session, row, body, proof_sha256):
    from . import clientflow_managed_rollback_authority as authority
    doc = body["request"]
    if doc.get("schema_version") != 2:
        return
    if authority._marker(session, row, body, authority.APPROVED) is not None:
        return
    # The original operator's confirmation is the only approval. No later
    # operator password or replacement reason is accepted by the issuer.
    from . import clientflow_machine_rollback as machine
    released = (machine.operation_enabled(doc) if machine.is_machine(doc)
                else source_enabled(doc.get("installation_source", "local")))
    if not released or authority._now() >= doc["authorization_expires_at"]:
        return
    authority.approve(session, client_id=doc["client_id"], operation_id=row.id,
        request_sha256=body["request_sha256"], proof_sha256=proof_sha256,
        actor_user_id=doc["actor_user_id"], reason=doc["reason"])



def expire_unissued_order(session, row, body):
    """Called under the client lock, including on an authenticated retry.

    Expiry may request cancellation, never clear a reservation. The original
    client must still return its durable cleanup acknowledgement. A signed
    permit or fence is handled exclusively by the existing signed expiry path.
    """
    from . import clientflow_managed_rollback_authority as authority
    from .clientflow_rollback_models import ClientFlowRollbackPermit
    doc = body["request"]
    if doc.get("schema_version") != 2 or doc.get("installation_source") not in {"local", "server"}:
        return False
    if authority._now() < doc["authorization_expires_at"]:
        return False
    if (prep._marker(session, row, body, prep.CANCELLED) is not None
            or session.get(ClientFlowRollbackPermit, row.id) is not None
            or authority._marker(session, row, body, authority.ISSUED) is not None):
        return False
    prep.require(prep.pending(session, client_id=doc["client_id"]) == row.id,
                 "Expired selected rollback operation is not pending")
    append_event(session, deployment_id=row.deployment_id, credential_id=row.credential_id,
        event_type=prep.CANCELLED, event_id=prep.event_id(prep.CANCELLED, row.id),
        payload={"operation_id":row.id, "request_sha256":body["request_sha256"],
                 "reason":"selected_authorization_expired",
                 "authorization_expires_at":doc["authorization_expires_at"]})
    session.flush()
    return True


def valid_expiry_cancellation(doc, data):
    return (doc.get("schema_version") == 2 and doc.get("installation_source") in {"local", "server"}
            and set(data) == {"operation_id", "request_sha256", "reason", "authorization_expires_at"}
            and data["reason"] == "selected_authorization_expired"
            and type(data["authorization_expires_at"]) is int
            and data["authorization_expires_at"] == doc["authorization_expires_at"])
