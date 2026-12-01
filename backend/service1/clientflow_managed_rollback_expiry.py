"""Authenticated reconciliation of an expired permit that never activated.

Expiry alone is never closure. Require the exact prepared inventory/state
observation from the original DPoP identity and an unchanged central source.
A lost grant response is treated like any other potentially delivered permit.
"""
from __future__ import annotations

import hashlib

from . import clientflow_managed_rollback_preparation as prep
from . import clientflow_managed_rollback_authority as authority
from . import clientflow_managed_rollback_delivery as delivery
from .clientflow_deployments import append_event
from .clientflow_retention_protocol import Strict, Hash, OperationID
from .clientflow_rollback_models import ClientFlowRollbackPermit, ClientFlowRollbackEvent
from .clientflow_local_retention_review import digest
from .client_presence import load_client_presence
from .system_control import lock_system_client


class ExpiryRequest(Strict):
    operation_id: OperationID
    request_sha256: Hash
    proof_sha256: Hash
    state_sha256: Hash
    coordination_id: OperationID
    envelope_sha256: Hash


def expiry_marker_valid(session,row,body,marker):
    data=marker.payload
    if set(data)!={"operation_id","request_sha256","reason","proof_sha256",
                   "state_sha256","coordination_id","envelope_sha256"}:
        return False
    if data["reason"]!="expired_unstarted":
        return False
    proof=prep._marker(session,row,body,prep.PREPARED)
    fence=authority._marker(session,row,body,authority.ISSUED)
    permit=session.get(ClientFlowRollbackPermit,row.id)
    event=session.get(ClientFlowRollbackEvent,prep.event_id("expired_unstarted",row.id))
    return (proof is not None and fence is not None and permit is not None and event is not None
            and data["proof_sha256"]==proof.payload["proof_sha256"]==fence.payload["proof_sha256"]
            and data["state_sha256"]==proof.payload["proof"]["state_sha256"]
            and data["coordination_id"]==body["request"]["coordination_id"]
            and data["envelope_sha256"]==fence.payload["envelope_sha256"]
            and data["envelope_sha256"]==hashlib.sha256(permit.signed_envelope.encode("ascii")).hexdigest()
            and permit.state=="revoked" and permit.revoked_at is not None
            and permit.revoked_at>permit.expires_at and permit.credential_id==row.credential_id
            and permit.client_id==body["request"]["client_id"]
            and event.permit_id==row.id and event.credential_id==row.credential_id
            and event.client_id==permit.client_id and event.event_type=="revoked"
            and event.details=={"managed":True,"reason":"expired_unstarted","cancellation_sha256":digest(data)}
            and delivery._result(session,row,body) is None)


def reconcile_expired(session,*,client_id,credential_id,report):
    lock_system_client(session,client_id)
    client,credential=prep._identity(session,client_id,credential_id)
    row,body=prep._get(session,client_id,report.operation_id)
    doc=body["request"]
    prep.require_reconciliation_identity(session,row,body,credential.id)
    prep.require(doc["organization_id"]==client.organization_id
                 and report.request_sha256==body["request_sha256"],"Rollback expiry identity differs")
    data={**report.model_dump(),"reason":"expired_unstarted"}
    cancelled=prep._marker(session,row,body,prep.CANCELLED)
    if cancelled is not None:
        prep.require(cancelled.payload==data,"Rollback expiry retry differs")
        return prep._status(session,row,body)
    prep.require(prep.pending(session,client_id=client_id)==row.id,"Rollback expiry not pending")
    proof=prep._marker(session,row,body,prep.PREPARED)
    fence=authority._marker(session,row,body,authority.ISSUED)
    approval=authority._marker(session,row,body,authority.APPROVED)
    permit=session.get(ClientFlowRollbackPermit,row.id)
    prep.require(proof is not None and fence is not None and approval is not None and permit is not None
                 and report.proof_sha256==proof.payload["proof_sha256"]==fence.payload["proof_sha256"]
                 and fence.payload["approval_sha256"]==digest(approval.payload)
                 and report.state_sha256==proof.payload["proof"]["state_sha256"]
                 and report.coordination_id==doc["coordination_id"]==proof.payload["proof"]["coordination_id"]
                 and report.envelope_sha256==fence.payload["envelope_sha256"]
                 and report.envelope_sha256==hashlib.sha256(permit.signed_envelope.encode("ascii")).hexdigest()
                 and permit.state=="issued" and permit.revoked_at is None and permit.reported_at is None
                 and permit.client_id==client_id and permit.credential_id==row.credential_id
                 and permit.from_release_id==doc["source"]["target_release_id"]
                 and permit.to_release_id==doc["target"]["target_release_id"]
                 and delivery._result(session,row,body) is None,"Rollback expiry proof differs")
    now=authority._stamp(authority._now())
    prep.require(now>permit.expires_at,"Rollback permit not expired")
    status=load_client_presence(session,client).status
    prep.require(status.is_online and status.agent_version==doc["source"]["target_version"],
                 "Rollback expiry requires current source Status")
    event_id=prep.event_id("expired_unstarted",row.id)
    prep.require(session.get(ClientFlowRollbackEvent,event_id) is None,"Rollback expiry event already exists")
    permit.state="revoked"
    permit.revoked_at=now
    session.add(permit)
    session.add(ClientFlowRollbackEvent(id=event_id,permit_id=row.id,client_id=client_id,
        credential_id=row.credential_id,event_type="revoked",received_at=now,
        details={"managed":True,"reason":"expired_unstarted","cancellation_sha256":digest(data)}))
    append_event(session,deployment_id=row.deployment_id,credential_id=row.credential_id,
        event_type=prep.CANCELLED,event_id=prep.event_id(prep.CANCELLED,row.id),payload=data)
    session.flush()
    return prep._status(session,row,body)
