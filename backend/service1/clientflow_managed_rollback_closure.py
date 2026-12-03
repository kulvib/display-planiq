"""Two-phase completion of an exactly recorded managed rollback.

The source deployment stays immutable. A new append-only installation
observation supersedes it only after authenticated local cleanup. No
credential replacement, permit expiry, or version string can close an operation.
"""
from __future__ import annotations

from pydantic import Field
from sqlmodel import select

from . import clientflow_managed_rollback_preparation as prep
from . import clientflow_managed_rollback_delivery as delivery
from .clientflow_deployments import append_event
from .clientflow_local_retention_review import digest
from .clientflow_retention_protocol import Strict, Hash, OperationID
from .clientflow_rollback_models import ClientFlowRollbackPermit, ClientFlowRollbackEvent
from .clientflow_update_models import ClientFlowDeploymentEvent, ClientFlowUpdateCredential
from .client_presence import load_client_presence
from .system_control import lock_system_client

CLOSE_GRANT = "managed_rollback_closure_granted"
CLOSED = prep.CLOSED


class ClosureRequest(Strict):
    operation_id: OperationID
    request_sha256: Hash
    result_sha256: Hash
    cleanup_state_sha256: Hash


class ClosureReceipt(ClosureRequest):
    grant_sha256: Hash
    local_claim_released: bool = Field()


def _context(session, client_id, credential_id, operation_id, request_sha256, result_sha256):
    lock_system_client(session, client_id)
    client, credential = prep._identity(session, client_id, credential_id)
    row, body = prep._get(session, client_id, operation_id)
    prep.require_reconciliation_identity(session,row,body,credential.id)
    prep.require(body["request"]["organization_id"] == client.organization_id
                 and body["request_sha256"] == request_sha256
                 and prep._marker(session,row,body,prep.CANCELLED) is None,
                 "Rollback closure identity differs")
    result = delivery._result(session,row,body)
    prep.require(result is not None and result.payload["result_sha256"] == result_sha256,
                 "Exact recorded rollback result required")
    report = result.payload["result"]
    permit = session.get(ClientFlowRollbackPermit,row.id)
    event = session.get(ClientFlowRollbackEvent,report["receipt"]["event_id"])
    prep.require(permit is not None and permit.client_id == client_id
                 and permit.credential_id == row.credential_id and permit.state == report["receipt"]["outcome"]
                 and event is not None and event.permit_id == row.id and event.credential_id == row.credential_id
                 and event.event_type == permit.state and event.details.get("result_sha256") == result_sha256,
                 "Rollback terminal audit differs")
    return client,row,body,report


def _grant_marker(session,row,body):
    marker=prep._marker(session,row,body,CLOSE_GRANT)
    if marker is not None:
        data=marker.payload
        prep.require(set(data)=={"operation_id","request_sha256","result_sha256","cleanup_state_sha256",
                                  "local_cleanup_authorized"} and data["local_cleanup_authorized"] is True,
                     "Rollback cleanup grant differs")
    return marker


def _closed_marker(session,row,body):
    marker=prep._marker(session,row,body,CLOSED)
    if marker is not None:
        data=marker.payload
        grant=_grant_marker(session,row,body)
        result=delivery._result(session,row,body)
        prep.require(grant is not None and result is not None
                     and set(data)=={"operation_id","request_sha256","result_sha256","cleanup_state_sha256",
                                     "grant_sha256","local_claim_released","installation","closure_authorized"}
                     and data["local_claim_released"] is True and data["closure_authorized"] is True
                     and data["grant_sha256"]==digest(grant.payload)
                     and data["result_sha256"]==grant.payload["result_sha256"]==result.payload["result_sha256"]
                     and data["cleanup_state_sha256"]==grant.payload["cleanup_state_sha256"]
                     and marker.received_at>=grant.received_at,
                     "Rollback closure marker differs")
        report=result.payload["result"]
        doc=body["request"]
        permit=session.get(ClientFlowRollbackPermit,row.id)
        event=session.get(ClientFlowRollbackEvent,report["receipt"]["event_id"])
        prep.require(permit is not None and permit.client_id==doc["client_id"]
                     and permit.credential_id==row.credential_id and permit.state==report["receipt"]["outcome"]
                     and event is not None and event.permit_id==row.id and event.client_id==doc["client_id"]
                     and event.credential_id==row.credential_id and event.event_type==permit.state
                     and event.details.get("managed") is True
                     and event.details.get("result_sha256")==data["result_sha256"],
                     "Rollback historical terminal audit differs")
        expected=doc["target"] if report["receipt"]["outcome"]=="succeeded" else doc["source"]
        prep.require(data["installation"]=={"snapshot":expected,
                     "highest_release_sequence":report["highest_release_sequence"],
                     "previous_release_id":report["previous_release_id"]},
                     "Rollback installation evidence differs")
    return marker


def authorize_cleanup(session, *, client_id, credential_id, report):
    client,row,body,result=_context(session,client_id,credential_id,report.operation_id,
                                    report.request_sha256,report.result_sha256)
    data={**report.model_dump(),"local_cleanup_authorized":True}
    previous=_grant_marker(session,row,body)
    if previous is not None:
        prep.require(previous.payload==data,"Rollback cleanup retry differs")
        return {"grant":data,"grant_sha256":digest(data)}
    prep.require(prep.pending(session,client_id=client_id)==row.id
                 and _closed_marker(session,row,body) is None,"Rollback cleanup is not pending")
    prep.require(report.cleanup_state_sha256!=result["state_sha256"],"Rollback cleanup must remove exact pending receipt")
    status=load_client_presence(session,client).status
    expected=body["request"]["target"] if result["receipt"]["outcome"]=="succeeded" else body["request"]["source"]
    prep.require(status.is_online and status.agent_version==expected["target_version"],
                 "Fresh rollback installation Status required")
    append_event(session,deployment_id=row.deployment_id,credential_id=row.credential_id,
                 event_type=CLOSE_GRANT,event_id=prep.event_id(CLOSE_GRANT,row.id),payload=data)
    session.flush()
    return {"grant":data,"grant_sha256":digest(data)}


def finish(session, *, client_id, credential_id, report):
    client,row,body,result=_context(session,client_id,credential_id,report.operation_id,
                                    report.request_sha256,report.result_sha256)
    grant=_grant_marker(session,row,body)
    prep.require(grant is not None and report.local_claim_released is True
                 and report.grant_sha256==digest(grant.payload)
                 and report.cleanup_state_sha256==grant.payload["cleanup_state_sha256"]
                 and report.result_sha256==grant.payload["result_sha256"],
                 "Rollback cleanup receipt differs")
    doc=body["request"]
    expected=doc["target"] if result["receipt"]["outcome"]=="succeeded" else doc["source"]
    data={**report.model_dump(),"installation":{"snapshot":expected,
         "highest_release_sequence":result["highest_release_sequence"],"previous_release_id":result["previous_release_id"]},
         "closure_authorized":True}
    previous=_closed_marker(session,row,body)
    if previous is not None:
        prep.require(previous.payload==data,"Rollback closure retry differs")
    else:
        prep.require(prep.pending(session,client_id=client_id)==row.id,"Rollback closure is not pending")
        status=load_client_presence(session,client).status
        prep.require(status.is_online and status.agent_version==expected["target_version"],
                     "Fresh rollback closure Status required")
        append_event(session,deployment_id=row.deployment_id,credential_id=row.credential_id,
                     event_type=CLOSED,event_id=prep.event_id(CLOSED,row.id),payload=data)
        session.flush()
    return {"closure":data,"closure_sha256":digest(data)}


def installation_after(session,deployment,*,exclude_operation_id=None):
    """Reconcile the chronological chain, without skipping unresolved history.

    Exclusion is only for the already-bound operation at its own admission
    boundary. Ordinary installation readers never exclude an operation.
    """
    query=select(ClientFlowDeploymentEvent).where(
        ClientFlowDeploymentEvent.deployment_id==deployment.id,
        ClientFlowDeploymentEvent.event_type==prep.REQUESTED)
    if exclude_operation_id is not None:
        query=query.where(ClientFlowDeploymentEvent.id!=exclude_operation_id)
    requests=session.exec(query.order_by(
        ClientFlowDeploymentEvent.received_at.asc(),ClientFlowDeploymentEvent.id.asc()).limit(101)).all()
    prep.require(len(requests)<101,"Rollback history requires review")
    newest=None
    for row in requests:
        body=prep._view(row)
        doc=body["request"]
        credential=session.get(ClientFlowUpdateCredential,row.credential_id)
        prep.require(doc["client_id"]==deployment.client_id and credential is not None
                     and credential.client_id==deployment.client_id,"Rollback historical client differs")
        if prep._marker(session,row,body,prep.CANCELLED) is not None:
            continue
        closure=_closed_marker(session,row,body)
        prep.require(closure is not None,"Unresolved rollback installation history")
        from . import clientflow_managed_rollout as managed
        historical=managed.historical_order_policy(session,deployment)
        managed.require_success_evidence(session,deployment,historical)
        if doc.get("schema_version")==2:
            before=newest or {"snapshot":historical.target,
                "highest_release_sequence":historical.target["target_release_sequence"]}
            permit=session.get(ClientFlowRollbackPermit,row.id)
            installation=closure.payload["installation"]
            src,dst=doc["source"],doc["target"]
            prep.require(doc.get("installation_source") in {"local", "server"}
                         and src==before["snapshot"]
                         and doc["highest_release_sequence"]==before["highest_release_sequence"]
                         ==installation["highest_release_sequence"]
                         and 0<dst["target_release_sequence"]<src["target_release_sequence"]
                         and permit is not None and permit.from_release_id==src["target_release_id"]
                         and permit.from_sequence==src["target_release_sequence"]
                         and permit.to_release_id==dst["target_release_id"]
                         and permit.to_sequence==dst["target_release_sequence"]
                         and permit.bundle_sha256==dst["bundle_sha256"]
                         and permit.release_approval_reference==dst["release_approval_reference"],
                         "Selected rollback historical chain differs")
        else:
            prep.require(doc["source"]==historical.target and doc["target"]==historical.source
                         and (newest is None or newest["snapshot"]==doc["source"]),
                         "Rollback history edge differs")
        newest=closure.payload["installation"]
    return newest



def historical_summary(session,client):
    from .clientflow_update_models import ClientFlowDeployment
    marker=session.exec(select(ClientFlowDeploymentEvent).join(ClientFlowDeployment,
        ClientFlowDeployment.id==ClientFlowDeploymentEvent.deployment_id).where(
        ClientFlowDeployment.client_id==client.id,ClientFlowDeploymentEvent.event_type==CLOSED
        ).order_by(ClientFlowDeploymentEvent.received_at.desc(),ClientFlowDeploymentEvent.id.desc()).limit(1)).first()
    if marker is None:
        return None
    row,body=prep._get(session,client.id,marker.payload["operation_id"])
    if body["request"]["organization_id"]!=client.organization_id:
        return None
    closure=_closed_marker(session,row,body)
    prep.require(closure is not None and closure.id==marker.id,"Rollback historical closure differs")
    result=delivery._result(session,row,body).payload["result"]
    return {"operation_id":row.id,"outcome":result["receipt"]["outcome"],
            "installation":closure.payload["installation"],"closure_sha256":digest(closure.payload)}


def recent_rollback_history(session):
    """Bounded, read-only terminal history; result alone is not closure.

    Expose display fields only, never raw event payloads, signatures or actor
    credentials. An invalid receipt makes the entire rollback sample unknown.
    """
    from .clientflow_update_models import ClientFlowDeployment
    from .models import Client

    markers = session.exec(select(ClientFlowDeploymentEvent, Client.id, Client.name)
        .join(ClientFlowDeployment, ClientFlowDeployment.id == ClientFlowDeploymentEvent.deployment_id)
        .join(Client, Client.id == ClientFlowDeployment.client_id)
        .where(ClientFlowDeploymentEvent.event_type.in_((CLOSED, prep.CANCEL_ACK)))
        .order_by(ClientFlowDeploymentEvent.received_at.desc(), ClientFlowDeploymentEvent.id.desc())
        .limit(20)).all()
    rows = []
    seen = set()
    try:
        for marker, client_id, name in markers:
            row, body = prep._get(session, client_id, marker.payload["operation_id"])
            doc = body["request"]
            prep.require(row.id not in seen, "Ambiguous rollback history")
            seen.add(row.id)
            if marker.event_type == CLOSED:
                checked = _closed_marker(session, row, body)
                prep.require(checked is not None and checked.id == marker.id
                             and prep._marker(session, row, body, prep.CANCELLED) is None,
                             "Rollback history closure differs")
                receipt = delivery._result(session, row, body).payload["result"]["receipt"]
                outcome = receipt["outcome"]
                prep.require(outcome in {"succeeded", "failed"}, "Unknown rollback outcome")
                observed = checked.payload["installation"]["snapshot"]["target_release_id"]
            else:
                cancellation = prep._marker(session, row, body, prep.CANCELLED)
                checked = prep.cancellation_ack(session, row, body, cancellation)
                prep.require(checked is not None and checked.id == marker.id
                             and _closed_marker(session, row, body) is None,
                             "Rollback cancellation history differs")
                outcome, observed = "cancelled", None
            source, target = doc["source"], doc["target"]
            install_source = doc.get("installation_source")
            prep.require(install_source in (None, "server", "local")
                         and source["target_release_sequence"] > target["target_release_sequence"] > 0,
                         "Rollback history transition differs")
            rows.append({"operation_id": row.id, "client_id": client_id, "client_name": name,
                "source_release_id": source["target_release_id"],
                "target_release_id": target["target_release_id"],
                "installation_source": install_source, "state": outcome,
                "observed_release_id": observed, "completed_at": marker.received_at})
    except (ValueError, KeyError, TypeError, AttributeError):
        return {"recent_rollbacks_verified": False, "recent_rollbacks": []}
    return {"recent_rollbacks_verified": True, "recent_rollbacks": rows}
