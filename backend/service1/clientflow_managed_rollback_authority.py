"""Managed rollback authorization and one-shot signing core.

Intentionally no HTTP delivery route. A future stable privileged executor
must prove restart-safe operation across an active-release change before
the delivery boundary is mounted. No historical issuer is reopened.
All writers hold the client lock, then the release-control lock. No expiry,
revocation or failed report implicitly clears a preparation reservation.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import time

from sqlmodel import select

from clientflow_release_format.rollback_permit import PURPOSE, reason_hash, verify_envelope_structure

from . import clientflow_managed_rollback_preparation as prep
from . import clientflow_managed_rollout as managed
from . import clientflow_rollback_readiness as readiness
from . import clientflow_rollback_signing as signing
from .client_presence import load_client_presence
from .clientflow_deployments import append_event, active_deployment, unacknowledged_recovery_failure
from .clientflow_local_retention_review import LocalRetentionReviewRequest, digest
from .clientflow_release_artifacts import inspect_published_release_artifact
from .clientflow_release_security_policy import read_release_security_policy
from .clientflow_retention_reservation import pending_reservation
from .clientflow_rollback_models import ClientFlowRollbackPermit, ClientFlowRollbackEvent
from .clientflow_update_models import ClientFlowDeploymentEvent
from .system_control import active_system_command, lock_system_client

APPROVED = "managed_rollback_execution_approved"
ISSUED = "managed_rollback_execution_fenced"
APPROVAL_TTL = 600
PERMIT_TTL = 300


def _now():
    return int(time.time())


def _stamp(value):
    return datetime.fromtimestamp(value, timezone.utc).replace(tzinfo=None)


def _verified_artifact(record, manifest_sha256):
    snap = record["snapshot"]
    artifact = inspect_published_release_artifact(record["release"])
    actual = {"target_release_id": artifact.release_id, "target_version": artifact.version,
        "target_release_sequence": artifact.release_sequence, "bundle_size": artifact.bundle_size,
        "bundle_sha256": artifact.bundle_sha256, "release_approval_reference": artifact.approval_reference,
        "release_candidate_sha256": artifact.candidate_sha256, "source_commit": artifact.source_commit}
    prep.require(actual == snap and digest(artifact.manifest) == manifest_sha256,
                 "Rollback artifact or reported manifest differs")


def _marker(session, row, body, kind):
    event = prep._marker(session, row, body, kind)
    if event is None:
        return None
    return _validate_authority_marker(event, kind, body["request"])


def _validate_authority_marker(event, kind, doc=None):
    data = event.payload
    if kind == APPROVED:
        from . import clientflow_machine_rollback as machine
        fields = {"operation_id", "request_sha256", "proof_sha256", "actor_user_id",
                  "reason", "reason_sha256", "approved_at", "expires_at", "rollback_authorized"}
        if doc is not None and machine.is_machine(doc):
            fields.add(machine.FIELD)
        prep.require(set(data) == fields
                     and data["rollback_authorized"] is False
                     and type(data["approved_at"]) is int and type(data["expires_at"]) is int
                     and data["expires_at"] == data["approved_at"] + APPROVAL_TTL
                     and reason_hash(data["reason"]) == data["reason_sha256"], "Rollback approval differs")
        machine.require_approval_identity(doc or {}, data)
    elif kind == ISSUED:
        prep.require(set(data) == {"operation_id", "request_sha256", "proof_sha256",
                                  "approval_sha256", "envelope_sha256", "rollback_authorized"}
                     and data["rollback_authorized"] is False, "Rollback execution fence differs")
    return event


def _context(session, *, client_id, operation_id, request_sha256, proof_sha256, credential_id=None):
    from . import clientflow_machine_rollback as machine
    prep.require(machine.client_protocol_enabled(client_id) or
        (prep.enabled() and signing.managed_signing_enabled()), "Managed rollback signing disabled")
    lock_system_client(session, client_id)
    client, credential = prep._identity(session, client_id, credential_id)
    row, body = prep._get(session, client_id, operation_id)
    doc = body["request"]
    machine_scope = machine.is_machine(doc)
    prep.require(machine.operation_enabled(doc) if machine_scope else
        (prep.enabled() and signing.managed_signing_enabled()), "Managed rollback signing disabled")
    prep.require(row.credential_id == credential.id and doc["organization_id"] == client.organization_id
                 and body["request_sha256"] == request_sha256
                 and prep.pending(session, client_id=client_id) == row.id
                 and prep._marker(session, row, body, prep.CANCELLED) is None
                 and pending_reservation(session, client_id=client_id) is None,
                 "Rollback operation binding differs")
    observed = prep._marker(session, row, body, prep.PREPARED)
    prep.require(observed is not None and observed.payload["proof_sha256"] == proof_sha256,
                 "Exact local preparation proof required")
    proof = observed.payload["proof"]
    prep.require(set(proof) == {"inventory","state_sha256","coordination_id","local_claim_reported","rollback_authorized"}
                 and proof["local_claim_reported"] is True and proof["rollback_authorized"] is False
                 and proof["coordination_id"] == doc["coordination_id"], "Local preparation claim differs")
    inventory = prep._validate_inventory(doc, LocalRetentionReviewRequest.model_validate(proof["inventory"]))
    prep.require(inventory == proof["inventory"], "Local preparation inventory differs")
    control, stable = prep._control(session)
    registry = managed.load_registry()
    policy = read_release_security_policy()
    latest = managed.latest_order(session, client_id)
    selected = doc.get("schema_version") == 2
    prep.require(control.revision == doc["control_revision"] and (selected or stable == doc["source"])
                 and digest(registry) == doc["registry_sha256"] and digest(policy) == doc["security_policy_sha256"]
                 and latest is not None and latest.id == row.deployment_id and latest.state == "succeeded"
                 and latest.completed_at is not None and latest.allow_downgrade is False,
                 "Rollback release authority changed")
    historical = managed.historical_order_policy(session, latest)
    managed.require_success_evidence(session, latest, historical)
    if selected:
        from . import clientflow_selected_rollback as selected_rollback
        selected_rollback.require_anchor(session, latest, doc, exclude_operation_id=row.id)
        pair_args = {"source_id":doc["source"]["target_release_id"],
            "target_id":doc["target"]["target_release_id"],"ubuntu_version":client.ubuntu_version}
        if machine_scope:
            source, target, reference = machine.qualification_pair(registry, **pair_args,
                **({"installation_source": "local"} if doc["installation_source"] == "local" else {}))
        else:
            prep.require(selected_rollback.source_enabled(doc["installation_source"]),
                "Selected rollback protocol is not released")
            source, target, reference = selected_rollback.select_pair(registry,
                **pair_args, installation_source=doc["installation_source"])
        prep.require(source["snapshot"] == doc["source"] and target["snapshot"] == doc["target"],
                     "Selected rollback edge differs")
        selected_rollback.require_source(registry, target, doc["installation_source"])
    else:
        source, target = readiness.registered_reverse_edge(registry,
            source_id=doc["source"]["target_release_id"], target_id=doc["target"]["target_release_id"])
        prep.require(source["snapshot"] == historical.target == doc["source"]
                     and target["snapshot"] == historical.source == doc["target"]
                     and all(client.ubuntu_version in r["release"]["ubuntu_compatibility"]["certified_versions"]
                             for r in (source, target)), "Rollback edge differs")
    status = load_client_presence(session, client).status
    prep.require(status.is_online and status.agent_version == doc["source"]["target_version"]
                 and active_system_command(session, client_id) is None
                 and active_deployment(session, client_id=client_id, for_update=True) is None
                 and unacknowledged_recovery_failure(session, client_id=client_id) is None,
                 "Rollback client not quiescent at source")
    other = session.exec(select(ClientFlowRollbackPermit.id).where(
        ClientFlowRollbackPermit.client_id == client_id, ClientFlowRollbackPermit.id != operation_id,
        ClientFlowRollbackPermit.state == "issued").limit(1)).first()
    prep.require(other is None, "Another unresolved rollback permit exists")
    manifests = {r["target_release_id"]: r["manifest_sha256"] for r in inventory["records"]}
    # The source trust reader already verifies the full immutable snapshot.
    # Bind the reported manifest during that same pinned-file verification.
    if selected:
        prep.require(all(manifests[snap["target_release_id"]] ==
                         reference[snap["target_release_id"]]["manifest_sha256"]
                         for snap in (doc["source"], doc["target"])),
                     "Selected rollback manifests differ from independent archive")
        if doc["installation_source"] == "server":
            evidence = reference[doc["target"]["target_release_id"]]
            prep.require(doc["target_manifest_sha256"] == evidence["manifest_sha256"]
                         and doc["target_source_tree_sha256"] == evidence["source_tree_sha256"],
                         "Server rollback archive binding differs")
            _verified_artifact(target, evidence["manifest_sha256"])
    else:
        _verified_artifact(target, manifests[target["snapshot"]["target_release_id"]])
    trust = readiness.approved_source_trust(source,
        expected_manifest_sha256=manifests[source["snapshot"]["target_release_id"]])
    readiness.require_matching_signer(trust, **signing.configured_public_identity(),
        policy_revision=policy["revision"], minimum_safe_release_sequence=policy["minimum_safe_release_sequence"],
        target_sequence=doc["target"]["target_release_sequence"])
    return row, body, trust, policy


def approve(session, *, client_id, operation_id, request_sha256, proof_sha256, actor_user_id, reason):
    row, body, _, _ = _context(session, client_id=client_id, operation_id=operation_id,
                               request_sha256=request_sha256, proof_sha256=proof_sha256)
    from . import clientflow_machine_rollback as machine
    machine.require_actor(session, row, body["request"], actor_user_id)
    reason = reason.strip()
    reason_digest = reason_hash(reason)
    if body["request"].get("schema_version") == 2:
        from .clientflow_selected_rollback import verify_authorization
        verify_authorization(body["request"], actor_user_id=actor_user_id, reason=reason, now=_now())
    previous = _marker(session, row, body, APPROVED)
    if previous is not None:
        data = previous.payload
        prep.require(data["actor_user_id"] == actor_user_id and data["reason_sha256"] == reason_digest
                     and data["proof_sha256"] == proof_sha256 and _now() < data["expires_at"],
                     "Rollback approval retry differs or expired")
        return {"operation_id": row.id, "approval_sha256": digest(data), "rollback_authorized": False}
    prep.require(session.get(ClientFlowRollbackPermit, row.id) is None, "Rollback permit already exists")
    now = _now()
    data = {"operation_id": row.id, "request_sha256": request_sha256, "proof_sha256": proof_sha256,
            "actor_user_id": actor_user_id, "reason": reason, "reason_sha256": reason_digest,
            "approved_at": now, "expires_at": now + APPROVAL_TTL, "rollback_authorized": False}
    if machine.is_machine(body["request"]):
        data[machine.FIELD] = body["request"][machine.FIELD]
    machine.require_approval_identity(body["request"], data)
    append_event(session, deployment_id=row.deployment_id, credential_id=row.credential_id,
                 event_type=APPROVED, event_id=prep.event_id(APPROVED, row.id), payload=data)
    session.flush()
    return {"operation_id": row.id, "approval_sha256": digest(data), "rollback_authorized": False}


def _validate_permit(permit, doc, approval, policy):
    payload, signature = verify_envelope_structure(permit.signed_envelope.encode("ascii"))
    src, dst = doc["source"], doc["target"]
    prep.require(payload == {"schema_version":1,"purpose":PURPOSE,"algorithm":"Ed25519",
        "issuer_key_id":permit.signing_key_id,"permit_id":doc["operation_id"],"client_id":doc["client_id"],
        "update_credential_id":doc["credential_id"],"from_release_id":src["target_release_id"],
        "from_sequence":src["target_release_sequence"],"to_release_id":dst["target_release_id"],
        "to_sequence":dst["target_release_sequence"],"release_approval_reference":dst["release_approval_reference"],
        "bundle_sha256":dst["bundle_sha256"],"reason_sha256":approval["reason_sha256"],
        "policy_revision":policy["revision"],"minimum_safe_release_sequence":policy["minimum_safe_release_sequence"],
        "issued_at":int(permit.issued_at.replace(tzinfo=timezone.utc).timestamp()),
        "not_before":int(permit.issued_at.replace(tzinfo=timezone.utc).timestamp()),
        "expires_at":int(permit.expires_at.replace(tzinfo=timezone.utc).timestamp())}
        and permit.id == doc["operation_id"] and permit.client_id == doc["client_id"]
        and permit.credential_id == doc["credential_id"] and permit.admin_id == approval["actor_user_id"]
        and permit.from_release_id == src["target_release_id"] and permit.from_sequence == src["target_release_sequence"]
        and permit.to_release_id == dst["target_release_id"] and permit.to_sequence == dst["target_release_sequence"]
        and permit.release_approval_reference == dst["release_approval_reference"]
        and permit.bundle_sha256 == dst["bundle_sha256"] and permit.reason == approval["reason"]
        and permit.reason_sha256 == approval["reason_sha256"] and permit.policy_revision == policy["revision"],
        "Persisted rollback permit differs")
    from . import clientflow_machine_rollback as machine
    if machine.is_machine(doc):
        prep.require(machine.operation_enabled(doc), "Machine rollback protocol closed")
        signing.verify_managed_signature(payload, signature, machine_scope=True)
    else:
        signing.verify_managed_signature(payload, signature)


def fence_and_sign(session, *, client_id, credential_id, operation_id, request_sha256,
                   proof_sha256, approval_sha256):
    """Prepare a durable signed permit, returning metadata only.

    Caller must commit. There is deliberately no function returning an
    envelope to a requester until the stable execution path is implemented.
    """
    row, body, trust, policy = _context(session, client_id=client_id, operation_id=operation_id,
        request_sha256=request_sha256, proof_sha256=proof_sha256, credential_id=credential_id)
    doc = body["request"]
    approval = _marker(session, row, body, APPROVED)
    prep.require(approval is not None and digest(approval.payload) == approval_sha256
                 and approval.payload["proof_sha256"] == proof_sha256, "Rollback approval differs")
    data = approval.payload
    from . import clientflow_machine_rollback as machine
    machine.require_actor(session, row, doc, data["actor_user_id"])
    now = _now()
    prep.require(data["approved_at"] <= now < data["expires_at"], "Rollback approval expired")
    if doc.get("schema_version") == 2:
        from .clientflow_selected_rollback import verify_authorization
        verify_authorization(doc, actor_user_id=data["actor_user_id"], reason=data["reason"], now=now)
    existing = session.get(ClientFlowRollbackPermit, row.id)
    fence = _marker(session, row, body, ISSUED)
    if existing is None:
        prep.require(fence is None, "Rollback execution fence without permit")
        # _context already holds the singleton release-control lock. Count
        # outstanding durable permits/fences, not connected clients or TTLs.
        # Retries of an existing permit do not consume another slot.
        prep.require(prep.rollback_execution_has_capacity(session),
                     "Rollback execution capacity exhausted")
        src, dst = doc["source"], doc["target"]
        expires = min(now + PERMIT_TTL, data["expires_at"])
        if doc.get("schema_version") == 2:
            expires = min(expires, doc["authorization_expires_at"])
        payload = {"schema_version":1,"purpose":PURPOSE,"algorithm":"Ed25519",
            "permit_id":row.id,"client_id":client_id,"update_credential_id":credential_id,
            "from_release_id":src["target_release_id"],"from_sequence":src["target_release_sequence"],
            "to_release_id":dst["target_release_id"],"to_sequence":dst["target_release_sequence"],
            "release_approval_reference":dst["release_approval_reference"],"bundle_sha256":dst["bundle_sha256"],
            "reason_sha256":data["reason_sha256"],"policy_revision":policy["revision"],
            "minimum_safe_release_sequence":policy["minimum_safe_release_sequence"],
            "issued_at":now,"not_before":now,"expires_at":expires}
        if machine.is_machine(doc):
            envelope, key_id = signing.sign_managed_permit(payload, trust=trust, machine_scope=True)
        else:
            envelope, key_id = signing.sign_managed_permit(payload, trust=trust)
        existing = ClientFlowRollbackPermit(id=row.id,client_id=client_id,credential_id=credential_id,
            admin_id=data["actor_user_id"],from_release_id=src["target_release_id"],from_sequence=src["target_release_sequence"],
            to_release_id=dst["target_release_id"],to_sequence=dst["target_release_sequence"],
            release_approval_reference=dst["release_approval_reference"],bundle_sha256=dst["bundle_sha256"],
            reason_sha256=data["reason_sha256"],reason=data["reason"],policy_revision=policy["revision"],
            signing_key_id=key_id,signed_envelope=envelope,issued_at=_stamp(now),expires_at=_stamp(expires),state="issued")
        session.add(existing)
        session.flush()
        session.add(ClientFlowRollbackEvent(id=prep.event_id("permit_issued",row.id),permit_id=row.id,
            client_id=client_id,event_type="issued",actor_user_id=data["actor_user_id"],credential_id=credential_id,
            received_at=_stamp(now),details={"managed":True,"approval_sha256":approval_sha256}))
        marker = {"operation_id":row.id,"request_sha256":request_sha256,"proof_sha256":proof_sha256,
                  "approval_sha256":approval_sha256,"envelope_sha256":hashlib.sha256(envelope.encode("ascii")).hexdigest(),
                  "rollback_authorized":False}
        fence = append_event(session,deployment_id=row.deployment_id,credential_id=credential_id,
            event_type=ISSUED,event_id=prep.event_id(ISSUED,row.id),payload=marker)
        session.flush()
    _validate_permit(existing,doc,data,policy)
    prep.require(existing.state == "issued" and existing.revoked_at is None and existing.expires_at > _stamp(now)
                 and fence is not None and fence.payload["proof_sha256"] == proof_sha256
                 and fence.payload["approval_sha256"] == approval_sha256
                 and fence.payload["envelope_sha256"] == hashlib.sha256(existing.signed_envelope.encode("ascii")).hexdigest(),
                 "Rollback execution fence or permit expired or changed")
    return {"operation_id":row.id,"envelope_sha256":fence.payload["envelope_sha256"],
            "expires_at":existing.expires_at,"rollback_authorized":False,"delivery_enabled":False}


def is_managed_permit(session, permit_id):
    row = session.get(ClientFlowDeploymentEvent, permit_id)
    return row is not None and row.event_type == prep.REQUESTED
