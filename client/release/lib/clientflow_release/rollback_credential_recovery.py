"""Exact root-owned rollback recovery adapter to the shared key installer.

A replacement key is reconciliation-only for an outstanding rollback.
Never replace the original identity while its activation intent is live.
"""
from __future__ import annotations

import os
from types import SimpleNamespace

from . import managed_rollback_preparation as prep
from . import managed_rollback_execution as execution
from . import managed_rollback_closure as closure
from . import transaction as txn, install_coordinator
from .filesystem import load_secure_json
from .local_retention import require,_trusted,_digest,_exclusive_existing


def journal(layout,client_id):
    _trusted(prep.journal_path(layout),owner=os.geteuid(),private=True)
    raw=load_secure_json(prep.journal_path(layout),max_bytes=1024*1024)
    doc=raw["operation"]["request"]
    data=prep._load(layout,SimpleNamespace(client_id=client_id,credential_id=doc["credential_id"]))
    op=data["operation"]
    opid=doc["operation_id"]
    with _exclusive_existing(layout) as owner:
        state=txn.load_state(layout)
        require(state.get("activation_intent") is None,"Original rollback activation must finish before identity replacement")
        claim=install_coordinator.snapshot(root=prep._root(layout))
        if closure.has_pending(layout,data):
            value=closure._load(layout,data)
            require(claim in (None,prep._binding(op))
                    and _digest(state) in (value["result"]["state_sha256"],value["request"]["cleanup_state_sha256"]),
                    "Rollback closure recovery state differs")
        elif execution.has_pending(layout):
            saved=execution._load(layout,data)
            if opid in state.get("used_rollback_permits",{}):
                require(execution._terminal(layout,data,saved,state) is not None
                        and claim==prep._binding(op),"Terminal rollback recovery proof required")
            else:
                prep._check_local(layout,data,owner)
                require(claim==prep._binding(op) or (claim is None and data["cancellation"] is not None),
                        "Rollback recovery claim differs")
        else:
            prep._check_local(layout,data,owner)
            require(claim==prep._binding(op) or (claim is None and data["cancellation"] is not None),
                    "Rollback recovery claim differs")
    # Shared key staging needs only these three binding fields. The original
    # preparation/execution/closure journals are never rewritten.
    return {"context":{"plan":{"operation_id":opid}},"credential_id":doc["credential_id"],
            "reservation":{"reservation_sha256":op["request_sha256"]},"operation":op}


def verify_binding(transport,data):
    op=data["operation"]
    reply=prep._status(transport,transport.issue_access_token(),op["request"]["operation_id"])
    require(isinstance(reply,dict) and reply.get("request")==op["request"]
            and reply.get("request_sha256")==op["request_sha256"]
            and reply.get("rollback_authorized") is False,
            "Replacement credential not bound to exact rollback")


def reconciliation_identity(layout,operation,config):
    doc=operation["request"]
    if doc["client_id"]!=config.client_id:
        return False
    if doc["credential_id"]==config.credential_id:
        return True
    from .retention_credential_recovery import _paths,_private_json
    root,outer,stage=_paths(layout,operation_kind="rollback")
    for path in (root,outer,stage):
        _trusted(path,owner=os.geteuid(),directory=True,private=True)
    saved=_private_json(stage/"stage.json")
    receipt=saved.get("receipt")
    return (saved.get("operation_id")==doc["operation_id"]
            and saved.get("original_credential_id")==doc["credential_id"]
            and saved.get("request_sha256")==operation["request_sha256"]
            and isinstance(receipt,dict) and receipt.get("client_id")==config.client_id
            and receipt.get("credential_id")==config.credential_id
            and receipt.get("key_id")==config.key_id
            and _private_json(root/"credential.json")==receipt)
