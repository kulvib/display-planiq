"""Restart-safe cleanup of the exact acknowledged rollback receipt.

The central fence remains held until root reports the completed cleanup.
Used permit IDs and immutable installation history are never removed.
The operation-specific journal survives loss of any HTTP response.
"""
from __future__ import annotations

from copy import deepcopy
import os
import uuid

from . import managed_rollback_preparation as prep
from . import transaction as txn, install_coordinator
from .filesystem import atomic_write_json, fsync_directory, load_secure_json
from .local_retention import require, _digest, _trusted, _exclusive_existing

PATH="/api/clientflow-update/managed-rollback/execution"
AUTO_FLAG="CLIENTFLOW_MANAGED_ROLLBACK_CLOSURE_AUTO_START"


def journal_path(layout,data):
    opid=data["operation"]["request"]["operation_id"]
    require(str(uuid.UUID(opid))==opid,"Invalid rollback closure operation")
    return layout.state_root/("managed-rollback-closure-"+opid+".json")


def has_pending(layout,data):
    path=journal_path(layout,data)
    return path.exists() or path.is_symlink()


def _save(layout,data,value):
    _trusted(layout.state_root,owner=os.geteuid(),directory=True,private=True)
    atomic_write_json(journal_path(layout,data),value,mode=0o600)


def _grant(request,value):
    expected={**request,"local_cleanup_authorized":True}
    require(isinstance(value,dict) and set(value)=={"grant","grant_sha256"}
            and value["grant"]==expected and value["grant_sha256"]==_digest(expected),
            "Rollback cleanup grant differs")
    return value


def _closure(data,value,ack):
    result=value["result"]
    doc=data["operation"]["request"]
    expected=doc["target"] if result["receipt"]["outcome"]=="succeeded" else doc["source"]
    receipt={**value["request"],"grant_sha256":value["grant"]["grant_sha256"],"local_claim_released":True}
    expected_closure={**receipt,"installation":{"snapshot":expected,
        "highest_release_sequence":result["highest_release_sequence"],"previous_release_id":result["previous_release_id"]},
        "closure_authorized":True}
    require(isinstance(ack,dict) and set(ack)=={"closure","closure_sha256"}
            and ack["closure"]==expected_closure and ack["closure_sha256"]==_digest(expected_closure),
            "Rollback closure acknowledgement differs")
    return ack


def _load(layout,data):
    path=journal_path(layout,data)
    _trusted(path,owner=os.geteuid(),private=True)
    value=load_secure_json(path,max_bytes=1024*1024)
    require(set(value)=={"request","result","grant","ack"},"Invalid rollback closure journal")
    request=value["request"]
    require(request["operation_id"]==data["operation"]["request"]["operation_id"]
            and request["request_sha256"]==data["operation"]["request_sha256"]
            and request["result_sha256"]==_digest(value["result"])
            and value["result"]["operation_id"]==request["operation_id"],
            "Rollback closure journal identity differs")
    if value["grant"] is not None:
        _grant(request,value["grant"])
    if value["ack"] is not None:
        _closure(data,value,value["ack"])
    return value


def _clean_state(state,result):
    opid=result["operation_id"]
    require(state.get("activation_intent") is None
            and state.get("active_release_id")==result["active_release_id"]
            and state.get("previous_release_id")==result["previous_release_id"]
            and state.get("highest_release_sequence")==result["highest_release_sequence"]
            and state.get("used_rollback_permits",{}).get(opid)==result["receipt"]["to_release_id"],
            "Rollback cleanup installation differs")
    cleaned=deepcopy(state)
    require(cleaned.get("rollback_reports",{}).get(opid)==result["receipt"],
            "Rollback cleanup exact receipt required")
    del cleaned["rollback_reports"][opid]
    return cleaned


def _post(transport,path,body):
    return transport._json_request(method="POST",path=PATH+path,
        access_token=transport.issue_access_token(),payload=body)


def _cleanup(layout,data,value,checkpoint):
    with _exclusive_existing(layout), install_coordinator._locked(prep._root(layout)):
        state=txn.load_state(layout)
        expected=prep._binding(data["operation"])
        current=install_coordinator._load(prep._root(layout))
        result=value["result"]
        require(txn._read_active_release_id(layout)==result["active_release_id"],
                "Rollback cleanup active link differs")
        if _digest(state)==result["state_sha256"]:
            require(current==expected,"Rollback cleanup must retain exact installation claim")
            cleaned=_clean_state(state,result)
            require(_digest(cleaned)==value["request"]["cleanup_state_sha256"],"Rollback cleanup state differs")
            txn.save_state(layout,cleaned)
            checkpoint("cleanup_state_durable")
        else:
            require(_digest(state)==value["request"]["cleanup_state_sha256"],
                    "Rollback cleanup state changed")
        if current==expected:
            install_coordinator._save(prep._root(layout),None)
            checkpoint("cleanup_claim_released")
        else:
            require(current is None,"Another local operation owns installation coordination")


def _finish(layout,data,value,checkpoint):
    from . import managed_rollback_execution as execution
    _closure(data,value,value["ack"])
    # The acknowledged cleanup state is immutable until the controller
    # returns. Delete auxiliary files first, preparation last (launcher pin).
    with _exclusive_existing(layout), install_coordinator._locked(prep._root(layout)):
        require(_digest(txn.load_state(layout))==value["request"]["cleanup_state_sha256"]
                and install_coordinator._load(prep._root(layout)) is None,
                "Rollback cleanup completion differs")
        from .forward_reinstall_closure import preserve_receipt
        preserve_receipt(layout, operation=data["operation"], ack=value["ack"])
        checkpoint("reinstall_closure_receipt_durable")
        for path in (execution.journal_path(layout),layout.state_root/"managed-rollback-permit.json"):
            if path.exists() or path.is_symlink():
                _trusted(path,owner=os.geteuid(),private=True)
                path.unlink()
        fsync_directory(layout.state_root)
        checkpoint("cleanup_auxiliary_removed")
        prep.journal_path(layout).unlink()
        fsync_directory(layout.state_root)
        # A crash after preparation removal leaves only an inert, per-operation
        # acknowledged closure file, never a new executable authority.
        journal_path(layout,data).unlink()
        fsync_directory(layout.state_root)
    return {"status":"rollback_closed","operation_id":value["request"]["operation_id"],"closure_authorized":True}


def run_once(transport,config,*,layout,data,execution=None,checkpoint=lambda _:None):
    from .rollback_credential_recovery import reconciliation_identity
    require(reconciliation_identity(layout,data["operation"],config)
            and data.get("cancellation") is None,"Rollback cleanup identity differs")
    if has_pending(layout,data):
        value=_load(layout,data)
    else:
        require(execution is not None,"Original execution journal required")
        from .managed_rollback_execution import _verify_ack
        result=execution["result"]
        _verify_ack(result,execution["ack"])
        with _exclusive_existing(layout):
            require(install_coordinator.snapshot(root=prep._root(layout))==prep._binding(data["operation"]),
                    "Rollback cleanup claim differs")
            state=txn.load_state(layout)
            require(_digest(state)==result["state_sha256"],"Rollback cleanup state differs")
            cleaned=_clean_state(state,result)
        request={"operation_id":result["operation_id"],"request_sha256":result["request_sha256"],
                 "result_sha256":_digest(result),"cleanup_state_sha256":_digest(cleaned)}
        value={"request":request,"result":result,"grant":None,"ack":None}
        _save(layout,data,value)
        checkpoint("cleanup_journal_durable")
    if value["ack"] is not None:
        return _finish(layout,data,value,checkpoint)
    if value["grant"] is None:
        value["grant"]=_grant(value["request"],_post(transport,"/cleanup",value["request"]))
        _save(layout,data,value)
        checkpoint("cleanup_grant_durable")
    _cleanup(layout,data,value,checkpoint)
    receipt={**value["request"],"grant_sha256":value["grant"]["grant_sha256"],"local_claim_released":True}
    value["ack"]=_closure(data,value,_post(transport,"/close",receipt))
    _save(layout,data,value)
    checkpoint("cleanup_ack_durable")
    return _finish(layout,data,value,checkpoint)


def maybe_start(transport,config,*,layout,data,execution,checkpoint):
    # A recorded result must always be reconciled, including failed outcomes.
    # This never creates execution authority: run_once verifies the original
    # authenticated acknowledgement, local claim and state, then requests the
    # exact cleanup grant. The historical opt-in flag is no longer required.
    return run_once(transport,config,layout=layout,data=data,execution=execution,checkpoint=checkpoint)
