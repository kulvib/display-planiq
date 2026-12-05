"""Stable dispatcher selects original sealed controller after active changes."""
from copy import deepcopy
import importlib.util
import json
from pathlib import Path
from uuid import uuid4,uuid5,NAMESPACE_URL

import pytest

ROOT=Path(__file__).resolve().parents[2]
spec=importlib.util.spec_from_file_location("rollback_dispatch",ROOT/"client/libexec/managed-rollback-controller.py")
dispatch=importlib.util.module_from_spec(spec)
spec.loader.exec_module(dispatch)
SRC="clientflow-1.4.5-seq-1255"
DST="clientflow-1.4.4-seq-1254"


def write(path,value,mode=0o600):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(value))
    path.chmod(mode)


def setup(root):
    operation_id=str(uuid4())
    source={"target_release_id":SRC,"target_version":"1.4.5","target_release_sequence":1255,
        "bundle_sha256":"a"*64,"bundle_size":100,"release_approval_reference":"fixture",
        "release_candidate_sha256":"b"*64,"source_commit":"c"*40}
    target={**source,"target_release_id":DST,"target_version":"1.4.4","target_release_sequence":1254}
    doc={"schema_version":1,"operation_id":operation_id,
         "coordination_id":str(uuid5(NAMESPACE_URL,"planiq-display:manual-rollback:v1:permit:"+operation_id)),
         "source":source,"target":target,"rollback_authorized":False}
    release=root/"opt/clientflow/releases"/SRC
    manifest={"release_id":SRC,"version":"1.4.5","release_sequence":1255}
    write(release/"release-manifest.json",manifest,0o444)
    python=release/"runtime/bin/python"
    python.parent.mkdir(parents=True)
    python.write_bytes(b"synthetic interpreter")
    python.chmod(0o555)
    for package in ("clientflow_release","clientflow_release_format"):
        path=release/"release/lib"/package
        path.mkdir(parents=True)
        (path/"__init__.py").write_bytes(b"")
        (path/"__init__.py").chmod(0o444)
    entry=release/"release/lib/clientflow_release/update_controller_entrypoint.py"
    entry.write_bytes(b"synthetic code")
    entry.chmod(0o444)
    for name in ("cli.py", "retention_credential_recovery.py", "rollback_credential_recovery.py"):
        helper = entry.parent / name
        helper.write_bytes(b"synthetic recovery code")
        helper.chmod(0o444)
    for folder in sorted([release,*[p for p in release.rglob("*") if p.is_dir()]],reverse=True):
        folder.chmod(0o555)
    active=root/"opt/clientflow/active"
    active.symlink_to("releases/"+SRC)
    record={"version":"1.4.5","release_sequence":1255,"manifest_sha256":dispatch.digest(manifest),
        **{k:source[k] for k in ("bundle_sha256","bundle_size","release_approval_reference","release_candidate_sha256","source_commit")}}
    state={"schema_version":2,"active_release_id":SRC,"highest_release_sequence":1255,
           "activation_intent":None,"installed":{SRC:record}}
    write(root/dispatch.STATE,state)
    journal={"operation":{"request":doc,"request_sha256":dispatch.digest(doc)},
        "inventory":{"active_release_id":SRC,"previous_release_id":DST,"highest_release_sequence":1255,
            "records":[{**source,"manifest_sha256":record["manifest_sha256"]}]},
        "state_sha256":"d"*64,"cancellation":None}
    write(root/dispatch.JOURNAL,journal)
    return state,journal,release,active,python


def test_normal_path_launches_sealed_controller_without_bytecode(tmp_path):
    with pytest.raises(FileNotFoundError):
        dispatch.controller_command(tmp_path)
    state, journal, release, active, python = setup(tmp_path)
    (tmp_path / dispatch.JOURNAL).unlink()
    expected = [str(python), "-I", "-B", "-c", dispatch.ENTRY, str(release / "release/lib")]
    assert dispatch.controller_command(tmp_path) == expected
    # The journal-free path may resume an exact committed activation intent.
    state["active_release_id"] = DST
    state["activation_intent"] = {"release_id": SRC, "previous_release_id": DST}
    write(tmp_path / dispatch.STATE, state)
    assert dispatch.controller_command(tmp_path) == expected
    state["activation_intent"] = None
    write(tmp_path / dispatch.STATE, state)
    with pytest.raises(dispatch.DispatchDenied):
        dispatch.controller_command(tmp_path)


def test_original_controller_survives_active_switch(tmp_path):
    state,journal,release,active,python=setup(tmp_path)
    before=dispatch.controller_command(tmp_path)
    assert before[0]==str(python) and before[-1]==str(release/"release/lib")
    active.unlink()
    active.symlink_to("releases/"+DST)
    state["activation_intent"]={"release_id":DST,"previous_release_id":SRC,
        "manual_rollback_permit_id":journal["operation"]["request"]["operation_id"]}
    write(tmp_path/dispatch.STATE,state)
    assert dispatch.controller_command(tmp_path)==before
    state.update(active_release_id=DST,activation_intent=None)
    write(tmp_path/dispatch.STATE,state)
    assert dispatch.controller_command(tmp_path)==before


@pytest.mark.parametrize("change",["digest","coordinate","source","journal_mode","manifest","runtime_mode","active","intent"])
def test_dispatch_fails_closed(tmp_path,change):
    state,journal,release,active,python=setup(tmp_path)
    if change=="digest":
        journal["operation"]["request_sha256"]="f"*64
        write(tmp_path/dispatch.JOURNAL,journal)
    elif change in {"coordinate","source"}:
        doc=deepcopy(journal["operation"]["request"])
        if change=="coordinate":
            doc["coordination_id"]=str(uuid4())
        else:
            doc["source"]["target_release_id"]="../../etc"
        journal["operation"]={"request":doc,"request_sha256":dispatch.digest(doc)}
        write(tmp_path/dispatch.JOURNAL,journal)
    elif change=="journal_mode":
        (tmp_path/dispatch.JOURNAL).chmod(0o644)
    elif change=="manifest":
        state["installed"][SRC]["manifest_sha256"]="f"*64
        write(tmp_path/dispatch.STATE,state)
    elif change=="runtime_mode":
        python.chmod(0o777)
    elif change=="active":
        active.unlink()
        active.symlink_to("/tmp")
    else:
        state["activation_intent"]={"release_id":DST,"previous_release_id":SRC,
            "manual_rollback_permit_id":str(uuid4())}
        write(tmp_path/dispatch.STATE,state)
    with pytest.raises(dispatch.DispatchDenied):
        dispatch.controller_command(tmp_path)

def test_rollback_recovery_dispatch_uses_original_sealed_release(tmp_path):
    state,journal,release,active,python=setup(tmp_path)
    before=dispatch.controller_command(tmp_path,rollback_recovery=True)
    assert before == [str(python), "-I", "-B", "-c", dispatch.RECOVERY_ENTRY, str(release/"release/lib")]
    active.unlink()
    active.symlink_to("releases/"+DST)
    state.update(active_release_id=DST,activation_intent=None)
    write(tmp_path/dispatch.STATE,state)
    assert dispatch.controller_command(tmp_path,rollback_recovery=True)==before


@pytest.mark.parametrize("change", ["missing_journal", "activation", "missing_helper", "writable_helper"])
def test_rollback_recovery_dispatch_denies_unsafe_source(tmp_path,change):
    state,journal,release,active,python=setup(tmp_path)
    if change == "missing_journal":
        (tmp_path/dispatch.JOURNAL).unlink()
    elif change == "activation":
        state["activation_intent"]={"release_id":DST,"previous_release_id":SRC,
            "manual_rollback_permit_id":journal["operation"]["request"]["operation_id"]}
        write(tmp_path/dispatch.STATE,state)
    else:
        helper=release/"release/lib/clientflow_release/rollback_credential_recovery.py"
        if change == "missing_helper":
            helper.parent.chmod(0o755)
            helper.unlink()
            helper.parent.chmod(0o555)
        else:
            helper.chmod(0o666)
    with pytest.raises((dispatch.DispatchDenied, FileNotFoundError)):
        dispatch.controller_command(tmp_path,rollback_recovery=True)



@pytest.mark.parametrize("kind", ["local", "server"])
def test_selected_dispatch_pins_source_through_non_predecessor_and_higher_water(tmp_path, kind):
    state,journal,release,active,python=setup(tmp_path)
    doc=journal["operation"]["request"]
    doc.update(schema_version=2,installation_source=kind,highest_release_sequence=1256)
    journal["operation"]["request_sha256"]=dispatch.digest(doc)
    journal["inventory"].update(previous_release_id="clientflow-1.4.3-seq-1253",
                                highest_release_sequence=1256)
    state["highest_release_sequence"]=1256
    write(tmp_path/dispatch.STATE,state)
    write(tmp_path/dispatch.JOURNAL,journal)
    before=dispatch.controller_command(tmp_path)
    active.unlink()
    active.symlink_to("releases/"+DST)
    state.update(active_release_id=DST,activation_intent=None)
    write(tmp_path/dispatch.STATE,state)
    assert dispatch.controller_command(tmp_path)==before
    state["highest_release_sequence"]=1255
    write(tmp_path/dispatch.STATE,state)
    with pytest.raises(dispatch.DispatchDenied):
        dispatch.controller_command(tmp_path)



@pytest.mark.parametrize("case",["closed","activation_resume","stale","unsafe"])
def test_forward_controller_after_selected_rollback(tmp_path,case):
    state,journal,release,active,python=setup(tmp_path)
    doc=journal["operation"]["request"]
    target=doc["target"]
    rid=doc["operation_id"]
    state["installed"][DST]={"version":target["target_version"],"release_sequence":1254,
        **{key:target[key] for key in ("bundle_sha256","bundle_size","release_approval_reference",
                                       "release_candidate_sha256","source_commit")}}
    state.update(active_release_id=DST,previous_release_id=SRC,used_rollback_permits={rid:DST})
    closure={"operation_id":rid,"closure_authorized":True,"local_claim_released":True,
        "installation":{"snapshot":target,"highest_release_sequence":1255,"previous_release_id":SRC}}
    write(tmp_path/dispatch.REINSTALL_CLOSURE,{"closure":closure,"closure_sha256":dispatch.digest(closure)})
    (tmp_path/dispatch.JOURNAL).unlink()
    helper=release/"release/lib/clientflow_release/forward_reinstall_transaction.py"
    helper.parent.chmod(0o755)
    helper.write_bytes(b"synthetic new controller")
    helper.chmod(0o444)
    helper.parent.chmod(0o555)
    active.unlink()
    active.symlink_to("releases/"+(SRC if case in {"activation_resume","stale"} else DST))
    if case=="activation_resume":
        state["activation_intent"]={"release_id":SRC,"previous_release_id":DST}
    if case=="stale":
        state["active_release_id"]=SRC
    if case=="unsafe":
        helper.chmod(0o666)
    write(tmp_path/dispatch.STATE,state)
    if case=="unsafe":
        with pytest.raises(dispatch.DispatchDenied):
            dispatch.controller_command(tmp_path)
    elif case=="stale":
        assert dispatch.controller_command(tmp_path)==[str(python), "-I", "-B", "-c",
            dispatch.ENTRY, str(release / "release/lib")]
    else:
        assert dispatch.controller_command(tmp_path)[0]==str(python)
