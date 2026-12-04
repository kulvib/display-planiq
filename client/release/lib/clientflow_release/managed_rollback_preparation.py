"""Root-only, restartable rollback preparation. Never executes rollback.

The durable local claim fences other installers until authenticated central
cancellation. No signed permit, private key or access token is stored here.
"""
from __future__ import annotations

import os
import re
from pathlib import Path
import uuid

from . import install_coordinator, transaction as txn
from .filesystem import atomic_write_json, fsync_directory, load_secure_json
from .local_retention import require, _digest, _trusted, _exclusive_existing, _quiescent_state, _inventory

AUTO_FLAG = "CLIENTFLOW_MANAGED_ROLLBACK_PREPARATION_AUTO_START"
PATH = "/api/clientflow-update/managed-rollback/preparation"


def journal_path(layout):
    return layout.state_root / "managed-rollback-preparation.json"


def has_pending(layout):
    path = journal_path(layout)
    from .server_rollback_publication import has_pending as server_pending
    return path.exists() or path.is_symlink() or server_pending(layout)


def _root(layout):
    return layout.path("/var/lib/clientflow/install-coordinator")


def _binding(operation):
    doc = operation["request"]
    expected = txn._manual_rollback_coordination_id(permit_id=doc["operation_id"],
        active=doc["source"]["target_release_id"], target=doc["target"]["target_release_id"],
        approval=doc["target"]["release_approval_reference"], reason="")
    require(doc.get("coordination_id") == expected, "Rollback coordinator identity differs")
    return {"schema_version": 1, "owner": "update_clientflow", "operation_id": expected}


def _operation(value, config, *, layout=None):
    require(isinstance(value, dict) and value.get("rollback_authorized") is False
            and value.get("state") in {"requested", "prepared", "cancelled"}
            and isinstance(value.get("request"), dict), "Invalid rollback preparation response")
    doc = value["request"]
    require(doc.get("schema_version") in (1, 2) and doc.get("client_id") == config.client_id
            and doc.get("rollback_authorized") is False
            and value.get("request_sha256") == _digest(doc)
            and str(uuid.UUID(doc["operation_id"])) == doc["operation_id"],
            "Rollback preparation identity differs")
    if doc["schema_version"] == 2:
        require(doc.get("installation_source") in {"local", "server"}
                and type(doc.get("highest_release_sequence")) is int
                and 0 < doc["target"]["target_release_sequence"] < doc["source"]["target_release_sequence"]
                <= doc["highest_release_sequence"] <= 2147483647,
                "Invalid selected rollback request")
        if doc["installation_source"] == "server":
            require(all(isinstance(doc.get(key), str) and re.fullmatch(r"[a-f0-9]{64}", doc[key])
                        for key in ("inventory_sha256", "target_manifest_sha256", "target_source_tree_sha256")),
                    "Invalid Server rollback archive binding")
    result = {"request": doc, "request_sha256": value["request_sha256"]}
    _binding(result)
    if doc.get("credential_id")!=config.credential_id:
        from .rollback_credential_recovery import reconciliation_identity
        require(layout is not None and reconciliation_identity(layout,result,config),
                "Rollback successor identity differs")
    return result


def _save(layout, data):
    _trusted(layout.state_root, owner=os.geteuid(), directory=True, private=True)
    atomic_write_json(journal_path(layout), data, mode=0o600)


def _load(layout, config):
    _trusted(journal_path(layout), owner=os.geteuid(), private=True)
    data = load_secure_json(journal_path(layout), max_bytes=1024*1024)
    require(set(data) == {"operation", "inventory", "state_sha256", "cancellation"},
            "Invalid rollback preparation journal")
    require(_operation({**data["operation"], "state":"requested", "rollback_authorized":False}, config,layout=layout)
            == data["operation"], "Rollback preparation journal differs")
    return data


def _observe(layout, operation, *, owner, cancelled=False):
    state = _quiescent_state(layout, owner=owner)
    inventory = _inventory(state, layout, owner=owner)
    doc = operation["request"]
    source, target = doc["source"], doc["target"]
    selected = doc.get("schema_version") == 2
    require(inventory["active_release_id"] == source["target_release_id"]
            and (selected or inventory["previous_release_id"] == target["target_release_id"])
            and inventory["highest_release_sequence"] == (
                doc["highest_release_sequence"] if selected else source["target_release_sequence"]),
            "Local rollback predecessor or high-water differs")
    records = {record["target_release_id"]: record for record in inventory["records"]}
    if selected and doc["installation_source"] == "server" and not cancelled:
        from .server_rollback_publication import verify_published
        verify_published(state, operation)
    snapshots = (source,) if cancelled and selected and doc["installation_source"] == "server" else (source,target)
    for snap in snapshots:
        record = records.get(snap["target_release_id"])
        require(record is not None and {k:v for k,v in record.items() if k!="manifest_sha256"} == snap,
                "Local rollback provenance differs")
    return inventory, _digest(state)


def _check_local(layout, data, owner):
    observed, sha = _observe(layout, data["operation"], owner=owner, cancelled=data["cancellation"] is not None)
    require(observed == data["inventory"] and sha == data["state_sha256"],
            "Local state changed during rollback preparation")


def _status(transport, token, operation_id=None):
    response = transport._json_request(method="POST", path=PATH + "/status", access_token=token,
                                       payload={"operation_id":operation_id})
    require(isinstance(response,dict) and response.get("rollback_authorized") is False,
            "Invalid rollback preparation status")
    return response.get("operation")


def _proof(data):
    return {"inventory":data["inventory"],"state_sha256":data["state_sha256"],
            "coordination_id":_binding(data["operation"])["operation_id"],
            "local_claim_reported":True,"rollback_authorized":False}


def _validate_cancellation(operation, closure, *, data=None):
    require(isinstance(closure,dict)
            and closure.get("operation_id")==operation["request"]["operation_id"]
            and closure.get("request_sha256")==operation["request_sha256"],
            "Invalid rollback cancellation")
    if closure.get("reason")=="expired_unstarted":
        require(data is not None and set(closure)=={"operation_id","request_sha256","reason",
                "proof_sha256","state_sha256","coordination_id","envelope_sha256"}
                and closure["proof_sha256"]==_digest(_proof(data))
                and closure["state_sha256"]==data["state_sha256"]
                and closure["coordination_id"]==_binding(operation)["operation_id"]
                and isinstance(closure["envelope_sha256"],str)
                and re.fullmatch(r"[a-f0-9]{64}",closure["envelope_sha256"]),
                "Invalid rollback expiry cancellation")
    elif closure.get("reason") == "selected_authorization_expired":
        doc = operation["request"]
        require(doc.get("schema_version") == 2 and doc.get("installation_source") in {"local", "server"}
                and set(closure) == {"operation_id", "request_sha256", "reason", "authorization_expires_at"}
                and type(closure["authorization_expires_at"]) is int
                and closure["authorization_expires_at"] == doc["authorization_expires_at"],
                "Invalid selected rollback expiry cancellation")
    else:
        require(set(closure)=={"operation_id","request_sha256","actor_user_id"}
                and type(closure["actor_user_id"]) is int and closure["actor_user_id"]>0,
                "Invalid rollback cancellation")
    return closure


def _finish(layout, data, transport, config, checkpoint):
    op=data["operation"]
    doc=op["request"]
    closure=_validate_cancellation(op,data["cancellation"],data=data)
    receipt={"operation_id":doc["operation_id"],"request_sha256":op["request_sha256"],
             "cancellation_sha256":_digest(closure),"state_sha256":data["state_sha256"],
             "coordination_id":doc["coordination_id"],"local_claim_released":True}
    status=_status(transport,transport.issue_access_token(),doc["operation_id"])
    require(_operation(status,config,layout=layout)==op and status["state"]=="cancelled"
            and status["cancellation"]==closure,"Central cancellation differs")
    from . import managed_rollback_execution as execution
    with _exclusive_existing(layout) as owner, install_coordinator._locked(_root(layout)):
        existing=status.get("cancellation_ack")
        if existing is not None:
            expected_id=doc.get("cancellation_event_id")
            require(existing=={**receipt,"cancellation_event_id":expected_id}
                    and install_coordinator._load(_root(layout))!=_binding(op)
                    and not execution.has_pending(layout),"Rollback cancellation acknowledgement differs")
            journal_path(layout).unlink()
            fsync_directory(layout.state_root)
            return {"status":"rollback_preparation_cancelled","rollback_authorized":False}
        _check_local(layout, data, owner)
        if closure.get("reason")=="expired_unstarted":
            state=txn.load_state(layout)
            require(closure["operation_id"] not in state.get("used_rollback_permits",{}),
                    "Consumed rollback cannot be cancelled by expiry")
            if execution.has_pending(layout):
                saved=execution._load(layout,data)
                require(saved["grant"]["envelope_sha256"]==closure["envelope_sha256"]
                        and saved["result"] is None and saved["ack"] is None,
                        "Expired rollback execution journal differs")
            for path in (execution.journal_path(layout),layout.state_root/"managed-rollback-permit.json"):
                if path.exists() or path.is_symlink():
                    _trusted(path,owner=owner,private=True)
                    path.unlink()
            fsync_directory(layout.state_root)
        else:
            require(not execution.has_pending(layout),"Signed rollback requires expiry or outcome proof")
        current = install_coordinator._load(_root(layout))
        if current == _binding(data["operation"]):
            install_coordinator._save(_root(layout), None)
        elif current is not None:
            require(False, "Another local operation owns installation coordination")
        checkpoint("cancellation_claim_released")
        reply=transport._json_request(method="POST",path=PATH+"/cancellation-receipt",
            access_token=transport.issue_access_token(),payload=receipt)
        expected={**receipt,"cancellation_event_id":doc.get("cancellation_event_id")}
        require(reply=={"ack":expected,"ack_sha256":_digest(expected)},"Rollback cancellation receipt differs")
        checkpoint("cancellation_ack_received")
        journal_path(layout).unlink()
        fsync_directory(layout.state_root)
    return {"status":"rollback_preparation_cancelled", "rollback_authorized":False}


def run_once(transport, config, *, layout=txn.Layout(), start=False, checkpoint=lambda _:None):
    require(layout.root != Path("/") or os.geteuid()==0, "Rollback preparation requires root")
    from . import server_rollback_publication as publication
    if publication.has_pending(layout):
        data = publication.prepare(transport, config, layout=layout, checkpoint=checkpoint)
    elif not has_pending(layout):
        if not start:
            return None
        status = _status(transport, transport.issue_access_token())
        if status is None:
            return None
        operation = _operation(status, config)
        require(status["state"]=="requested" or (status["state"]=="cancelled"
                and status.get("proof_sha256") is None and status.get("cancellation_ack") is None),
                "Missing original local rollback preparation journal")
        if operation["request"].get("installation_source") == "server":
            data = publication.prepare(transport, config, layout=layout, operation=operation, checkpoint=checkpoint)
        else:
            with _exclusive_existing(layout) as owner, install_coordinator._locked(_root(layout)):
                require(install_coordinator._load(_root(layout)) is None, "Installation coordinator occupied")
                inventory, sha = _observe(layout, operation, owner=owner)
                data = {"operation":operation, "inventory":inventory, "state_sha256":sha, "cancellation":None}
                _save(layout,data)
                checkpoint("journal_durable")
                install_coordinator._save(_root(layout),_binding(operation))
                checkpoint("claim_durable")
    else:
        data = _load(layout,config)
    from . import managed_rollback_execution, managed_rollback_closure
    if managed_rollback_closure.has_pending(layout,data):
        return managed_rollback_closure.run_once(transport,config,layout=layout,data=data,checkpoint=checkpoint)
    if data["cancellation"] is not None:
        _validate_cancellation(data["operation"],data["cancellation"],data=data)
        return _finish(layout,data,transport,config,checkpoint)
    if managed_rollback_execution.has_pending(layout):
        return managed_rollback_execution.run_once(transport,config,layout=layout,data=data,checkpoint=checkpoint)
    with _exclusive_existing(layout) as owner, install_coordinator._locked(_root(layout)):
        _check_local(layout,data,owner)
        current = install_coordinator._load(_root(layout))
        if current is None:
            install_coordinator._save(_root(layout),_binding(data["operation"]))
        else:
            require(current == _binding(data["operation"]), "Rollback preparation coordinator differs")
    op = data["operation"]
    operation_id = op["request"]["operation_id"]
    status = _status(transport,transport.issue_access_token(),operation_id)
    require(_operation(status,config,layout=layout)==op, "Central rollback preparation differs")
    successor=op["request"]["credential_id"]!=config.credential_id
    if successor and status["state"]=="requested":
        return {"status":"rollback_recovery_waiting_cancellation","operation_id":operation_id,"rollback_authorized":False}
    if status["state"] == "requested":
        report = {"operation_id":operation_id, "request_sha256":op["request_sha256"],
                  "coordination_id":_binding(op)["operation_id"],
                  "inventory":data["inventory"], "state_sha256":data["state_sha256"]}
        status = transport._json_request(method="POST",path=PATH+"/observe", access_token=transport.issue_access_token(),
                                         payload=report)
        require(_operation(status,config,layout=layout)==op and status["state"] in {"prepared","cancelled"},
                "Central rollback preparation not verified")
        checkpoint("observation_response")
    if status["state"]=="cancelled":
        data["cancellation"]=_validate_cancellation(op,status.get("cancellation"),data=data)
        _save(layout,data)
        checkpoint("cancellation_durable")
        return _finish(layout,data,transport,config,checkpoint)
    proof = _proof(data)
    require(status.get("proof_sha256")==_digest(proof), "Rollback observation digest differs")
    execution = managed_rollback_execution.run_once(transport,config,layout=layout,data=data,status=status,checkpoint=checkpoint)
    if execution is not None:
        return execution
    return {"status":"rollback_prepared", "operation_id":operation_id,"rollback_authorized":False}


def maybe_start(transport,config,*,layout):
    # Poll the authenticated, centrally gated status endpoint by default.
    # An explicit host override can pause new discovery; existing journals
    # always resume independently. Polling grants no local execution authority.
    if os.environ.get(AUTO_FLAG,"true").strip().lower()!="true":
        return None
    if not layout.state_file.is_file() or install_coordinator.snapshot(root=_root(layout)) is not None:
        return None
    return run_once(transport,config,layout=layout,start=True)
