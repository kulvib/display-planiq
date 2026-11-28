import importlib.util
import json
from pathlib import Path
from uuid import uuid4

import pytest

PATH = Path(__file__).resolve().parents[2] / "client/libexec/qualification-health-guard.py"
spec = importlib.util.spec_from_file_location("qualification_health_guard", PATH)
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)


def put(root, path, value):
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(value))
    target.chmod(0o600)
    return target


def fixture(root):
    operation = str(uuid4())
    source = "clientflow-1.4.2-seq-1252"
    target = "clientflow-1.4.3-seq-1253"
    document = {"schema_version":1,"mode":"fail_before_stable_promotion",
        "deployment_id":operation,"client_id":19,"source_release_id":source,
        "source_bundle_sha256":"a"*64,"target_release_id":target,"target_bundle_sha256":"b"*64}
    for rid in (source,target):
        (root / "opt/clientflow/releases" / rid).mkdir(parents=True)
    active = root / "opt/clientflow/active"
    active.symlink_to("releases/"+target)
    put(root,"etc/clientflow/identity.json",{"CLIENT_ID":19})
    coordinator = put(root,"var/lib/clientflow/install-coordinator/state.json",
        {"schema_version":1,"owner":"update_clientflow","operation_id":operation})
    state = {"active_release_id":source,"staged_release_id":target,
        "activation_intent":{"release_id":target,"previous_release_id":source},
        "installed":{source:{"bundle_sha256":"a"*64},target:{"bundle_sha256":"b"*64}}}
    put(root,"var/lib/clientflow/release/state.json",state)
    return document,active,coordinator,state


def test_exact_operation_fails_and_source_restore_or_new_operation_is_inert(tmp_path):
    doc,active,coordinator,state = fixture(tmp_path)
    assert not guard.should_fail(tmp_path)
    digest = guard.persist_receipt(tmp_path,doc)
    assert guard.persist_receipt(tmp_path,doc) == digest
    assert guard.should_fail(tmp_path)
    active.unlink()
    active.symlink_to("releases/"+doc["source_release_id"])
    assert not guard.should_fail(tmp_path)
    active.unlink()
    active.symlink_to("releases/"+doc["target_release_id"])
    put(tmp_path,"var/lib/clientflow/install-coordinator/state.json",
        {"schema_version":1,"owner":"update_clientflow","operation_id":str(uuid4())})
    assert not guard.should_fail(tmp_path)
    coordinator.unlink()
    assert not guard.should_fail(tmp_path)


def test_receipt_requires_verified_bytes_and_cannot_be_overwritten(tmp_path):
    doc,active,coordinator,state = fixture(tmp_path)
    guard.persist_receipt(tmp_path,doc)
    with pytest.raises(RuntimeError):
        guard.persist_receipt(tmp_path,{**doc,"target_bundle_sha256":"c"*64})
    state["installed"][doc["target_release_id"]]["bundle_sha256"]="c"*64
    put(tmp_path,"var/lib/clientflow/release/state.json",state)
    with pytest.raises(RuntimeError, match="installed bytes"):
        guard.should_fail(tmp_path)
