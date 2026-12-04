"""Authenticated delivery and result ledger for managed rollback.

The delivery API is deliberately gated in code as well as environment until
post-rollback installation evidence, recovery and local closure are complete.
A recorded result is NOT permission to release either installation fence.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import os
import uuid
from typing import Literal

from pydantic import Field
from clientflow_release_format.rollback_permit import verify_envelope_structure
from . import clientflow_managed_rollback_preparation as prep
from . import clientflow_managed_rollback_authority as authority
from . import clientflow_managed_rollout as managed
from . import clientflow_rollback_signing as signing
from .clientflow_deployments import append_event
from .clientflow_local_retention_review import digest
from .clientflow_rollback_archive_reference import load_reference
from .clientflow_retention_protocol import Strict, Hash, OperationID
from .clientflow_rollback_models import ClientFlowRollbackPermit, ClientFlowRollbackEvent
from .client_presence import load_client_presence
from .system_control import lock_system_client

DELIVERY_FLAG = "CLIENTFLOW_MANAGED_ROLLBACK_DELIVERY_ENABLED"
# Explicit source-reviewed release gate: do not activate from an environment
# change alone while central forward-history reconciliation is incomplete.
DELIVERY_PROTOCOL_RELEASED = False
RESULT = "managed_rollback_result_recorded"


class ExecutionBinding(Strict):
    operation_id: OperationID
    request_sha256: Hash
    proof_sha256: Hash
    approval_sha256: Hash


class PairEvidence(Strict):
    release_id: str = Field(min_length=1, max_length=160)
    source_tree_sha256: Hash
    manifest_sha256: Hash
    prepared_runtime_sha256: Hash


class GrantRequest(ExecutionBinding):
    verified_pair: list[PairEvidence] = Field(min_length=2, max_length=2)
    stable_dispatcher_verified: Literal[True]


class ResultReceipt(Strict):
    permit_id: OperationID
    event_id: OperationID
    outcome: Literal["succeeded", "failed"]
    occurred_at: str = Field(min_length=20, max_length=64)
    to_release_id: str = Field(min_length=1, max_length=160)


class ResultRequest(ExecutionBinding):
    envelope_sha256: Hash
    receipt: ResultReceipt
    active_release_id: str = Field(min_length=1, max_length=160)
    previous_release_id: str | None = Field(default=None, max_length=160)
    highest_release_sequence: int = Field(gt=0, le=2147483647)
    state_sha256: Hash


def delivery_enabled():
    return (DELIVERY_PROTOCOL_RELEASED is True
            and os.environ.get(DELIVERY_FLAG, "false").strip().lower() == "true"
            and prep.enabled() and signing.managed_signing_enabled())


def operation_delivery_enabled(doc):
    from . import clientflow_machine_rollback as machine
    return machine.operation_enabled(doc) if machine.is_machine(doc) else delivery_enabled()


def _binding(session, client_id, operation_id, credential_id=None, *, reconcile_only=False):
    lock_system_client(session, client_id)
    client, credential = prep._identity(session, client_id, credential_id)
    row, body = prep._get(session, client_id, operation_id)
    if reconcile_only:
        prep.require_reconciliation_identity(session,row,body,credential.id)
    else:
        prep.require(row.credential_id==credential.id,"Original rollback delivery identity required")
    prep.require(body["request"]["organization_id"] == client.organization_id
                 and prep.pending(session, client_id=client_id) == row.id
                 and prep._marker(session,row,body,prep.CANCELLED) is None,
                 "Rollback delivery identity differs")
    proof = prep._marker(session,row,body,prep.PREPARED)
    approval = authority._marker(session,row,body,authority.APPROVED)
    fence = authority._marker(session,row,body,authority.ISSUED)
    return client,row,body,proof,approval,fence


def _result(session,row,body):
    marker = prep._marker(session,row,body,RESULT)
    if marker is not None:
        data=marker.payload
        prep.require(set(data)=={"operation_id","request_sha256","result","result_sha256","closure_authorized"}
                     and data["closure_authorized"] is False
                     and digest(data["result"])==data["result_sha256"],"Rollback result marker differs")
    return marker


def projection(session,row,body):
    # Existing preparation status remains backward-compatible while closed.
    result=_result(session,row,body)
    if result is not None:
        from .clientflow_managed_rollback_closure import _closed_marker,_grant_marker
        closed=_closed_marker(session,row,body)
        if closed is not None:
            return {"state":"closed","result_sha256":result.payload["result_sha256"],
                    "closure_sha256":digest(closed.payload),"closure_authorized":True}
        cleanup=_grant_marker(session,row,body)
        if cleanup is not None:
            return {"state":"cleanup_granted","result_sha256":result.payload["result_sha256"],
                    "closure_authorized":False}
        return {"state":"result_recorded","result_sha256":result.payload["result_sha256"],
                "closure_authorized":False}
    proof=prep._marker(session,row,body,prep.PREPARED)
    approval=authority._marker(session,row,body,authority.APPROVED)
    fence=authority._marker(session,row,body,authority.ISSUED)
    if approval is None or proof is None:
        return None
    prep.require(approval.payload["proof_sha256"]==proof.payload["proof_sha256"],
                 "Rollback approval and proof differ")
    if fence is not None:
        permit=session.get(ClientFlowRollbackPermit,row.id)
        prep.require(permit is not None and permit.state=="issued","Rollback fence permit differs")
        if authority._stamp(authority._now())>permit.expires_at:
            return {"state":"expired_unstarted_review","envelope_sha256":fence.payload["envelope_sha256"],
                    "closure_authorized":False}
    return {"state":"fenced" if fence else "approved",
            "approval_sha256":digest(approval.payload),
            "expires_at":approval.payload["expires_at"],"delivery_enabled":operation_delivery_enabled(body["request"]),
            "closure_authorized":False}


def _verify_pair(doc, proof, rows):
    expected_ids={doc["source"]["target_release_id"],doc["target"]["target_release_id"]}
    reference=load_reference(managed.load_registry())
    archive={r["snapshot"]["target_release_id"]:r for r in reference["verified"]}
    inventory={r["target_release_id"]:r for r in proof["inventory"]["records"]}
    received={r.release_id:r for r in rows}
    prep.require(set(received)==expected_ids and len(rows)==len(expected_ids)
                 and expected_ids <= set(archive) and expected_ids <= set(inventory),
                 "Exact independently reviewed rollback pair required")
    for rid,snap in ((doc["source"]["target_release_id"],doc["source"]),
                     (doc["target"]["target_release_id"],doc["target"])):
        row=received[rid]
        prep.require(archive[rid]["snapshot"]==snap and archive[rid]["downloaded_bytes_verified"] is True
                     and row.manifest_sha256==archive[rid]["manifest_sha256"]==inventory[rid]["manifest_sha256"]
                     and row.source_tree_sha256==archive[rid]["source_tree_sha256"],
                     "Rollback source bytes differ from archive")
    return sorted([r.model_dump() for r in rows],key=lambda r:r["release_id"])


def grant(session, *, client_id, credential_id, report):
    from . import clientflow_machine_rollback as machine
    prep.require(delivery_enabled() or machine.client_protocol_enabled(client_id),
        "Managed rollback delivery disabled")
    _,row,body,proof,approval,fence=_binding(session,client_id,report.operation_id,credential_id)
    prep.require(operation_delivery_enabled(body["request"]), "Managed rollback delivery disabled")
    prep.require(proof is not None and approval is not None
                 and body["request_sha256"]==report.request_sha256
                 and proof.payload["proof_sha256"]==report.proof_sha256
                 and digest(approval.payload)==report.approval_sha256
                 and _result(session,row,body) is None, "Rollback delivery proof differs")
    # Cheap optimistic rejection while all slots are occupied; avoid
    # repeated archive verification and signing lock contention on retry.
    # The authoritative capacity check still occurs under release control.
    # Existing fenced operations must be allowed to reconcile/retry.
    if fence is None and session.get(ClientFlowRollbackPermit,row.id) is None:
        prep.require(approval.payload["approved_at"] <= authority._now() < approval.payload["expires_at"],
                     "Rollback approval expired")
        prep.require(prep.rollback_execution_has_capacity(session), "Rollback execution capacity exhausted")
    pair=_verify_pair(body["request"],proof.payload["proof"],report.verified_pair)
    verified={"pair":pair,"stable_dispatcher_verified":True}
    marker_kind="managed_rollback_delivery_evidence"
    previous=prep._marker(session,row,body,marker_kind)
    evidence={"operation_id":row.id,"request_sha256":report.request_sha256,
              "proof_sha256":report.proof_sha256,"evidence":verified,"evidence_sha256":digest(verified)}
    if previous is None:
        append_event(session,deployment_id=row.deployment_id,credential_id=credential_id,event_type=marker_kind,
                     event_id=prep.event_id(marker_kind,row.id),payload=evidence)
        session.flush()
    else:
        prep.require(previous.payload==evidence,"Rollback delivery evidence changed")
    metadata=authority.fence_and_sign(session,client_id=client_id,credential_id=credential_id,
        operation_id=row.id,request_sha256=report.request_sha256,proof_sha256=report.proof_sha256,
        approval_sha256=report.approval_sha256)
    permit=session.get(ClientFlowRollbackPermit,row.id)
    prep.require(permit is not None and metadata["envelope_sha256"]==
        hashlib.sha256(permit.signed_envelope.encode("ascii")).hexdigest(),"Rollback envelope differs")
    # Router MUST commit before any of this is serialized to the client.
    return {"mode":"managed_rollback_execution_grant","operation_id":row.id,
            "request_sha256":report.request_sha256,"proof_sha256":report.proof_sha256,
            "approval_sha256":report.approval_sha256,"evidence_sha256":evidence["evidence_sha256"],
            "envelope_sha256":metadata["envelope_sha256"],"signed_envelope":permit.signed_envelope,
            "reason":permit.reason,"rollback_authorized":True}


def reconcile(session, *, client_id, credential_id, report):
    # Reconciliation of a delivered permit never requires the signing key or
    # delivery flag. Only the exact original or operation-bound successor may report.
    client,row,body,proof,approval,fence=_binding(session,client_id,report.operation_id,credential_id,reconcile_only=True)
    doc=body["request"]
    prep.require(proof is not None and approval is not None and fence is not None
                 and report.request_sha256==body["request_sha256"]
                 and report.proof_sha256==proof.payload["proof_sha256"]==fence.payload["proof_sha256"]
                 and report.approval_sha256==digest(approval.payload)==fence.payload["approval_sha256"]
                 and report.envelope_sha256==fence.payload["envelope_sha256"],
                 "Rollback result binding differs")
    permit=session.get(ClientFlowRollbackPermit,row.id)
    prep.require(permit is not None and permit.client_id==client_id and permit.credential_id==row.credential_id
                 and hashlib.sha256(permit.signed_envelope.encode("ascii")).hexdigest()==report.envelope_sha256,
                 "Rollback result permit differs")
    payload,_=verify_envelope_structure(permit.signed_envelope.encode("ascii"))
    src,dst=doc["source"]["target_release_id"],doc["target"]["target_release_id"]
    receipt=report.receipt
    prep.require(payload["permit_id"]==row.id and payload["update_credential_id"]==row.credential_id
                 and payload["from_release_id"]==src and payload["to_release_id"]==dst
                 and receipt.permit_id==row.id and receipt.to_release_id==dst
                 and receipt.event_id==str(uuid.uuid5(uuid.NAMESPACE_URL,
                     "planiq-clientflow-rollback-"+receipt.outcome+":"+row.id))
                 and report.highest_release_sequence==(
                     doc["highest_release_sequence"] if doc.get("schema_version")==2
                     else doc["source"]["target_release_sequence"]),
                 "Rollback receipt identity differs")
    expected=dst if receipt.outcome=="succeeded" else src
    expected_previous=src if receipt.outcome=="succeeded" else None
    prep.require(report.active_release_id==expected and report.previous_release_id==expected_previous,
                 "Rollback result local installation differs")
    try:
        occurred=datetime.fromisoformat(receipt.occurred_at.replace("Z","+00:00"))
        prep.require(occurred.tzinfo is not None,"Rollback receipt requires timezone")
        occurred=occurred.astimezone(timezone.utc).replace(tzinfo=None)
    except (ValueError,TypeError) as exc:
        raise prep.PreparationDenied("Rollback receipt time differs") from exc
    now=authority._stamp(authority._now())
    prep.require(permit.issued_at <= occurred <= now, "Rollback receipt timestamp differs")
    result=report.model_dump()
    marker=_result(session,row,body)
    if marker is not None:
        prep.require(marker.payload["result"]==result and permit.state==receipt.outcome,
                     "Rollback result retry differs")
        return {"state":"result_recorded","result_sha256":marker.payload["result_sha256"],
                "closure_authorized":False}
    prep.require(permit.state=="issued" and permit.revoked_at is None,"Rollback permit not unresolved")
    status=load_client_presence(session,client).status
    expected_version=doc["target"]["target_version"] if receipt.outcome=="succeeded" else doc["source"]["target_version"]
    prep.require(status.is_online and status.agent_version==expected_version,
                 "Canonical Status does not confirm rollback outcome")
    prep.require(session.get(ClientFlowRollbackEvent,receipt.event_id) is None,
                 "Rollback result event already exists")
    permit.state=receipt.outcome
    permit.reported_at=now
    session.add(permit)
    session.add(ClientFlowRollbackEvent(id=receipt.event_id,permit_id=row.id,client_id=client_id,
        credential_id=row.credential_id,event_type=receipt.outcome,occurred_at=occurred,received_at=now,
        details={"managed":True,"result_sha256":digest(result),"closure_authorized":False,
                 **({"reporting_credential_id":credential_id} if credential_id!=row.credential_id else {})}))
    marker_data={"operation_id":row.id,"request_sha256":report.request_sha256,
                 "result":result,"result_sha256":digest(result),"closure_authorized":False}
    append_event(session,deployment_id=row.deployment_id,credential_id=row.credential_id,
                 event_type=RESULT,event_id=prep.event_id(RESULT,row.id),payload=marker_data)
    session.flush()
    # Do NOT clear pending preparation or re-label the historical forward
    # deployment as rollback. That requires an independent closure protocol.
    return {"state":"result_recorded","result_sha256":marker_data["result_sha256"],
            "closure_authorized":False}
