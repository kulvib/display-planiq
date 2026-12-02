"""Root-owned managed rollback executor, using the existing transaction engine.

The preparation journal remains the stable launcher's source of identity.
This separate private execution journal retains the exact signed envelope and
terminal receipt across process loss. Never release the coordinator here:
recording an outcome is not complete central installation-history closure.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import stat
import time
import uuid

from clientflow_release_format.rollback_permit import verify_envelope_structure, reason_hash
from . import managed_rollback_preparation as prep
from . import transaction as txn, install_coordinator
from .filesystem import atomic_write_bytes, atomic_write_json, load_secure_json
from .local_retention import require, _digest, _trusted, _exclusive_existing, _manifest, _tree, _bounded_source_tree

PATH="/api/clientflow-update/managed-rollback/execution"
SHA=re.compile(r"[a-f0-9]{64}")


def journal_path(layout):
    return layout.state_root/"managed-rollback-execution.json"


def has_pending(layout):
    path=journal_path(layout)
    return path.exists() or path.is_symlink()


def _save(layout,data):
    _trusted(layout.state_root,owner=os.geteuid(),directory=True,private=True)
    atomic_write_json(journal_path(layout),data,mode=0o600)


def _claim(layout,data):
    require(install_coordinator.snapshot(root=prep._root(layout))==prep._binding(data["operation"]),
            "Exact managed rollback installation claim required")


def _dispatcher_verified(layout,doc,owner):
    source=layout.releases/doc["source"]["target_release_id"]/"client-runtime/libexec/managed-rollback-controller.py"
    stable=layout.stable_updater_root/"managed-rollback-controller.py"
    dropin=layout.unit_root/"clientflow-update-controller.service.d/70-planiq-managed-rollback.conf"
    for path in (source,stable,dropin):
        meta=_trusted(path,owner=owner)
        require(meta.st_nlink==1 and 0<meta.st_size<=128*1024,"Unsafe managed rollback dispatcher")
    require(stat.S_IMODE(stable.lstat().st_mode)==0o555 and source.read_bytes()==stable.read_bytes()
            and dropin.read_bytes()==b"[Service]\nExecStart=\nExecStart=/usr/bin/python3 -I /usr/lib/clientflow/updater/managed-rollback-controller.py\n",
            "Stable managed rollback dispatcher differs")
    return True


def _pair(layout,data,owner):
    prep._check_local(layout,data,owner)
    doc=data["operation"]["request"]
    state=txn.load_state(layout)
    require(_dispatcher_verified(layout,doc,owner),"Stable rollback dispatcher missing")
    rows=[]
    for snap in (doc["source"],doc["target"]):
        rid=snap["target_release_id"]
        record=state["installed"][rid]
        path=layout.releases/rid
        _tree(path,owner=owner,device=layout.releases.lstat().st_dev)
        manifest=_manifest(path,record,rid,owner=owner)
        txn._validate_prepared_release_tree(path,manifest)
        require(not (path/".python-extract").exists() and not (path/"runtime-python").exists(),
                "Unexpected rollback runtime staging")
        rows.append({"release_id":rid,"manifest_sha256":record["manifest_sha256"],
            "source_tree_sha256":_bounded_source_tree(path),
            "prepared_runtime_sha256":txn._verify_prepared_runtime_seal(path,record)})
    return sorted(rows,key=lambda r:r["release_id"])


def _request(data,proof_sha256,approval_sha256,rows):
    op=data["operation"]
    require(isinstance(approval_sha256,str) and SHA.fullmatch(approval_sha256)
            and isinstance(proof_sha256,str) and SHA.fullmatch(proof_sha256),"Rollback approval digest differs")
    return {"operation_id":op["request"]["operation_id"],"request_sha256":op["request_sha256"],
            "proof_sha256":proof_sha256,"approval_sha256":approval_sha256,
            "verified_pair":rows,"stable_dispatcher_verified":True}


def _verify_grant(data,request,grant):
    require(isinstance(grant,dict) and set(grant)=={"mode","operation_id","request_sha256","proof_sha256",
        "approval_sha256","evidence_sha256","envelope_sha256","signed_envelope","reason","rollback_authorized"}
        and grant["mode"]=="managed_rollback_execution_grant" and grant["rollback_authorized"] is True
        and all(grant[k]==request[k] for k in ("operation_id","request_sha256","proof_sha256","approval_sha256"))
        and grant["evidence_sha256"]==_digest({"pair":request["verified_pair"],"stable_dispatcher_verified":True}),
        "Managed rollback grant binding differs")
    envelope=grant["signed_envelope"]
    require(isinstance(envelope,str) and 1<=len(envelope)<=8192
            and hashlib.sha256(envelope.encode("ascii")).hexdigest()==grant["envelope_sha256"],
            "Managed rollback envelope differs")
    payload,_=verify_envelope_structure(envelope.encode("ascii"))
    doc=data["operation"]["request"]
    src,dst=doc["source"],doc["target"]
    require(payload["permit_id"]==doc["operation_id"] and payload["client_id"]==doc["client_id"]
            and payload["update_credential_id"]==doc["credential_id"]
            and payload["from_release_id"]==src["target_release_id"] and payload["from_sequence"]==src["target_release_sequence"]
            and payload["to_release_id"]==dst["target_release_id"] and payload["to_sequence"]==dst["target_release_sequence"]
            and payload["release_approval_reference"]==dst["release_approval_reference"]
            and payload["bundle_sha256"]==dst["bundle_sha256"] and payload["reason_sha256"]==reason_hash(grant["reason"]),
            "Managed rollback permit identity differs")
    return grant


def _load(layout,data):
    _trusted(journal_path(layout),owner=os.geteuid(),private=True)
    value=load_secure_json(journal_path(layout),max_bytes=1024*1024)
    require(set(value)=={"request","grant","result","ack"},"Invalid managed rollback execution journal")
    request=value["request"]
    require(request["operation_id"]==data["operation"]["request"]["operation_id"]
            and request["request_sha256"]==data["operation"]["request_sha256"],"Rollback journal identity differs")
    _verify_grant(data,request,value["grant"])
    if value["ack"] is not None:
        _verify_ack(value["result"],value["ack"])
    return value


def _get_grant(transport,data,request):
    response=transport._json_request(method="POST",path=PATH+"/grant",
        access_token=transport.issue_access_token(),payload=request)
    return _verify_grant(data,request,response)


def _failed_recovery(state,opid):
    intent=state.get("activation_intent")
    if not isinstance(intent,dict) or intent.get("manual_rollback_permit_id")!=opid:
        return False
    history=state.get("history",[])
    anchors=[i for i,event in enumerate(history) if event.get("event")=="activation_intent_committed"
        and event.get("release_id")==intent["release_id"]
        and event.get("previous_release_id")==intent["previous_release_id"]
        and event.get("release_approval_reference")==intent["release_approval_reference"]]
    if not anchors:
        return False
    return any(event.get("event")=="automatic_rollback_failed" and
        event.get("release_id")==intent["release_id"] and
        event.get("previous_release_id")==intent["previous_release_id"] for event in history[anchors[-1]+1:])


def verify_recovery_source(layout,state,opid,failed,previous,approval):
    """Called under TransactionLock by the existing root recovery engine."""
    _trusted(prep.journal_path(layout),owner=os.geteuid(),private=True)
    data=load_secure_json(prep.journal_path(layout),max_bytes=1024*1024)
    execution=_load(layout,data)
    doc=data["operation"]["request"]
    require(doc["operation_id"]==opid and doc["source"]["target_release_id"]==previous
            and doc["target"]["target_release_id"]==failed
            and doc["target"]["release_approval_reference"]==approval
            and data["cancellation"] is None and execution["result"] is None and execution["ack"] is None
            and _failed_recovery(state,opid),"Exact failed managed rollback recovery required")
    _claim(layout,data)
    receipt=state.get("rollback_reports",{}).get(opid)
    require(receipt is None or (receipt["outcome"]=="failed" and receipt["permit_id"]==opid
            and receipt["to_release_id"]==failed and receipt["event_id"]==str(uuid.uuid5(
                uuid.NAMESPACE_URL,"planiq-clientflow-rollback-failed:"+opid))),
            "Managed rollback failed receipt differs")
    intent=state["activation_intent"]
    anchors=[i for i,event in enumerate(state["history"]) if event.get("event")=="activation_intent_committed"
        and event.get("release_id")==failed and event.get("previous_release_id")==previous
        and event.get("release_approval_reference")==approval]
    require(not any(event.get("event")=="automatic_rollback_failed" and event.get("resumed_recovery") is True
        and event.get("release_id")==intent["release_id"] and event.get("previous_release_id")==previous
        for event in state["history"][anchors[-1]+1:]),
        "Automatic managed rollback recovery exhausted; audited intervention required")
    source=layout.releases/previous
    owner=os.geteuid()
    record=state["installed"][previous]
    _tree(source,owner=owner,device=layout.releases.lstat().st_dev)
    manifest=_manifest(source,record,previous,owner=owner)
    txn._validate_prepared_release_tree(source,manifest)
    observed={"release_id":previous,"manifest_sha256":record["manifest_sha256"],
        "source_tree_sha256":_bounded_source_tree(source),
        "prepared_runtime_sha256":txn._verify_prepared_runtime_seal(source,record)}
    require(observed in execution["request"]["verified_pair"],"Managed rollback recovery source bytes differ")


def _terminal(layout,data,execution,state):
    doc=data["operation"]["request"]
    opid=doc["operation_id"]
    receipt=state.get("rollback_reports",{}).get(opid)
    if receipt is None:
        return None
    outcome=receipt.get("outcome")
    require(outcome in {"succeeded","failed"} and receipt.get("permit_id")==opid
            and receipt.get("event_id")==str(uuid.uuid5(uuid.NAMESPACE_URL,"planiq-clientflow-rollback-"+outcome+":"+opid))
            and receipt.get("to_release_id")==doc["target"]["target_release_id"]
            and state.get("used_rollback_permits",{}).get(opid)==receipt["to_release_id"],
            "Rollback receipt binding differs")
    if state.get("activation_intent") is not None:
        # A failed health restoration is not a terminal healthy outcome.
        # Keep the original journal and claim intact for audited recovery.
        require(False,"Rollback recovery is still unresolved")
    active=doc["target"]["target_release_id"] if outcome=="succeeded" else doc["source"]["target_release_id"]
    previous=doc["source"]["target_release_id"] if outcome=="succeeded" else None
    require(state.get("active_release_id")==active==txn._read_active_release_id(layout)
            and state.get("previous_release_id")==previous
            and state.get("highest_release_sequence")==(
                doc["highest_release_sequence"] if doc.get("schema_version")==2
                else doc["source"]["target_release_sequence"]),
            "Local rollback outcome differs")
    return {**{k:execution["request"][k] for k in ("operation_id","request_sha256","proof_sha256","approval_sha256")},
            "envelope_sha256":execution["grant"]["envelope_sha256"],"receipt":receipt,
            "active_release_id":active,"previous_release_id":previous,
            "highest_release_sequence":state["highest_release_sequence"],"state_sha256":_digest(state)}


def _verify_ack(result,ack):
    require(isinstance(result,dict) and isinstance(ack,dict)
            and set(ack)=={"state","result_sha256","closure_authorized"}
            and ack["state"]=="result_recorded" and ack["result_sha256"]==_digest(result)
            and ack["closure_authorized"] is False,"Managed rollback result acknowledgement differs")


def _expire_unstarted(transport,config,layout,data,envelope_sha256,checkpoint):
    op=data["operation"]
    doc=op["request"]
    require(isinstance(envelope_sha256,str) and SHA.fullmatch(envelope_sha256),
            "Rollback expiry envelope differs")
    with _exclusive_existing(layout) as owner:
        _claim(layout,data)
        prep._check_local(layout,data,owner)
        state=txn.load_state(layout)
        require(doc["operation_id"] not in state.get("used_rollback_permits",{})
                and state.get("activation_intent") is None
                and doc["operation_id"] not in state.get("rollback_reports",{}),
                "Started rollback cannot expire unstarted")
    request={"operation_id":doc["operation_id"],"request_sha256":op["request_sha256"],
        "proof_sha256":_digest(prep._proof(data)),"state_sha256":data["state_sha256"],
        "coordination_id":prep._binding(op)["operation_id"],"envelope_sha256":envelope_sha256}
    status=transport._json_request(method="POST",path=PATH+"/expire",
        access_token=transport.issue_access_token(),payload=request)
    require(prep._operation(status,config,layout=layout)==op and status["state"]=="cancelled"
            and status["cancellation"]=={**request,"reason":"expired_unstarted"},
            "Central rollback expiry not verified")
    data["cancellation"]=prep._validate_cancellation(op,status["cancellation"],data=data)
    prep._save(layout,data)
    checkpoint("expiry_cancellation_durable")
    return prep._finish(layout,data,transport,config,checkpoint)


def run_once(transport,config,*,layout,data,status=None,checkpoint=lambda _:None):
    # Caller holds the privileged ControllerLock. Preparation is never removed.
    require(layout.root!=Path("/") or os.geteuid()==0,"Managed rollback requires root")
    original=data["operation"]["request"]["credential_id"]
    successor=original!=config.credential_id
    if successor:
        from .rollback_credential_recovery import reconciliation_identity
        require(reconciliation_identity(layout,data["operation"],config),"Rollback successor identity differs")
    _claim(layout,data)
    require(data.get("cancellation") is None,"Cancelled rollback cannot execute")
    if not has_pending(layout):
        projected=(status or {}).get("execution")
        if isinstance(projected,dict) and projected.get("state")=="expired_unstarted_review":
            return _expire_unstarted(transport,config,layout,data,projected.get("envelope_sha256"),checkpoint)
        if successor:
            return {"status":"rollback_recovery_waiting_cancellation","operation_id":data["operation"]["request"]["operation_id"],
                    "rollback_authorized":False}
        if (not isinstance(projected,dict) or projected.get("state") not in {"approved","fenced"}
                or projected.get("delivery_enabled") is not True):
            return None
        with _exclusive_existing(layout) as owner:
            rows=_pair(layout,data,owner)
        request=_request(data,status["proof_sha256"],projected["approval_sha256"],rows)
        grant=_get_grant(transport,data,request)
        execution={"request":request,"grant":grant,"result":None,"ack":None}
        _save(layout,execution)
        checkpoint("grant_durable")
    else:
        execution=_load(layout,data)
    if execution["ack"] is not None:
        from . import managed_rollback_closure
        closed=managed_rollback_closure.maybe_start(transport,config,layout=layout,data=data,
            execution=execution,checkpoint=checkpoint)
        if closed is not None:
            return closed
        with _exclusive_existing(layout):
            result=_terminal(layout,data,execution,txn.load_state(layout))
        require(result==execution["result"],"Recorded rollback local result changed")
        return {"status":"rollback_result_recorded","operation_id":execution["request"]["operation_id"],
                "closure_authorized":False}
    opid=execution["request"]["operation_id"]
    with _exclusive_existing(layout):
        restore=_failed_recovery(txn.load_state(layout),opid)
    if restore:
        require(not successor,"Replacement identity cannot resume an activation")
        doc=data["operation"]["request"]
        txn.recover_failed_update(expected_failed_release_id=doc["target"]["target_release_id"],
            expected_previous_release_id=doc["source"]["target_release_id"],
            expected_release_approval_reference=doc["target"]["release_approval_reference"],
            layout=layout,managed_operation_id=opid)
        checkpoint("source_recovery_returned")
    with _exclusive_existing(layout) as owner:
        state=txn.load_state(layout)
        terminal=_terminal(layout,data,execution,state)
        intent=state.get("activation_intent")
        consumed=opid in state.get("used_rollback_permits",{})
        if terminal is None and intent is None and not consumed:
            require(_pair(layout,data,owner)==execution["request"]["verified_pair"],"Rollback pair changed")
        if intent is not None:
            require(intent.get("manual_rollback_permit_id")==opid,"Unrelated rollback activation intent")
    if terminal is None:
        if successor:
            require(intent is None and not consumed,"Replacement identity cannot activate rollback")
            projected=prep._status(transport,transport.issue_access_token(),opid)
            require(prep._operation(projected,config,layout=layout)==data["operation"],
                    "Rollback successor status differs")
            if projected["state"]=="cancelled":
                data["cancellation"]=prep._validate_cancellation(data["operation"],projected["cancellation"],data=data)
                prep._save(layout,data)
                return prep._finish(layout,data,transport,config,checkpoint)
            review=projected.get("execution",{})
            if review.get("state")=="expired_unstarted_review":
                require(review["envelope_sha256"]==execution["grant"]["envelope_sha256"],"Rollback expiry envelope differs")
                return _expire_unstarted(transport,config,layout,data,review["envelope_sha256"],checkpoint)
            return {"status":"rollback_recovery_waiting_expiry","operation_id":opid,"rollback_authorized":False}
        if intent is None:
            payload,_=verify_envelope_structure(execution["grant"]["signed_envelope"].encode("ascii"))
            if not consumed and int(time.time())>payload["expires_at"]:
                return _expire_unstarted(transport,config,layout,data,execution["grant"]["envelope_sha256"],checkpoint)
            # Fresh online permission even after a lost grant response; an
            # expired or revoked permit cannot start a new activation.
            require(_get_grant(transport,data,execution["request"])==execution["grant"],
                    "Managed rollback grant changed")
        envelope_path=layout.state_root/"managed-rollback-permit.json"
        atomic_write_bytes(envelope_path,execution["grant"]["signed_envelope"].encode("ascii"),mode=0o600)
        doc=data["operation"]["request"]
        checkpoint("before_activation")
        try:
            txn.rollback_release(release_id=doc["target"]["target_release_id"],
                expected_release_approval_reference=doc["target"]["release_approval_reference"],
                reason=execution["grant"]["reason"],permit_file=envelope_path,layout=layout,
                managed_operation_id=opid)
        except txn.TransactionError:
            with _exclusive_existing(layout):
                if _terminal(layout,data,execution,txn.load_state(layout)) is None:
                    raise
        checkpoint("activation_returned")
        with _exclusive_existing(layout):
            terminal=_terminal(layout,data,execution,txn.load_state(layout))
        require(terminal is not None,"Managed rollback lacks durable outcome")
    require(execution["result"] is None or execution["result"]==terminal,"Managed rollback result changed")
    execution["result"]=terminal
    _save(layout,execution)
    checkpoint("result_durable")
    ack=transport._json_request(method="POST",path=PATH+"/reconcile",
        access_token=transport.issue_access_token(),payload=terminal)
    _verify_ack(terminal,ack)
    execution["ack"]=ack
    _save(layout,execution)
    checkpoint("result_ack_durable")
    _claim(layout,data)
    from . import managed_rollback_closure
    closed=managed_rollback_closure.maybe_start(transport,config,layout=layout,data=data,
        execution=execution,checkpoint=checkpoint)
    if closed is not None:
        return closed
    return {"status":"rollback_result_recorded","operation_id":execution["request"]["operation_id"],
            "closure_authorized":False}
