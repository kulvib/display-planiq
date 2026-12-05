#!/usr/bin/env python3
"""Archive-bound isolated dispatch test, NOT forward-edge certification.

Capture only bounded manifest/controller files from already independently
verified bundle inodes. Run the exact pinned 1256 dispatcher without archive
credentials, using synthetic state and a non-executable-in-practice interpreter
fixture. Never invoke a client, systemd, a rollback permit or deployment.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import tarfile
import tempfile
from types import ModuleType
from uuid import NAMESPACE_URL, uuid4, uuid5

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT),str(ROOT / "backend")]

from service1.clientflow_managed_release_registry import load_registry  # noqa: E402
from service1.clientflow_rollback_archive_reference import load_reference  # noqa: E402
from scripts.verify_clientflow_managed_archive import require  # noqa: E402

SOURCE = "clientflow-1.4.6-seq-1256"
ORDINARY = frozenset({1250,1251,1252,1254,1255,1256})
DISPATCH = "client-runtime/libexec/managed-rollback-controller.py"
LIB = "release/lib/clientflow_release/"
FORMAT = "release/lib/clientflow_release_format/"
COMMON = ("client-runtime/libexec/update-controller",
          "client-runtime/systemd/clientflow-update-controller.service")
SOURCE_FILES = (DISPATCH,LIB+"update_controller_entrypoint.py",LIB+"__init__.py",
    FORMAT+"__init__.py",LIB+"forward_reinstall_transaction.py",LIB+"forward_reinstall.py",
    LIB+"forward_reinstall_closure.py",LIB+"managed_rollback_preparation.py",
    LIB+"managed_rollback_execution.py")
DISPATCH_SHA256 = "8554c02ed1bd02edd867a73b687a442fececf8488ba596e0e0c9eb31b1e80b8d"
PINNED = {DISPATCH:DISPATCH_SHA256,
    LIB+"forward_reinstall_transaction.py":"f3f70f10b67731f360ac394938b1be153cc82ab0d51ee1e86dcfd2e6720ae9ff",
    LIB+"forward_reinstall.py":"c7adcbaf7ead21a8a451833b71155d60305fef1eb02a023e9adc5a39eb66e117",
    LIB+"forward_reinstall_closure.py":"38ea46743e602ed35c40ef46c899e3136d8a2f708d71295613f38ae75b77c542",
    LIB+"managed_rollback_preparation.py":"b722b9803faca25120c31b95449c7e7eab5570a4701f5fcdf0cb23f78cabc4f8",
    LIB+"managed_rollback_execution.py":"f5392383cad3144dba0c0845c0fa30822e6a2cf16700b9c96d6287787af94345"}


def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(",",":"),
        ensure_ascii=True,allow_nan=False).encode()).hexdigest()


def ordinary_ids(registry):
    rows = [r["snapshot"] for r in registry["releases"]
            if r["snapshot"]["target_release_id"] not in registry.get("archived_qualification_ids",[])]
    require({r["target_release_sequence"] for r in rows} == ORDINARY and
            registry["active"]["target_release_id"] == SOURCE,
            "Exact ordinary 1256 review scope required")
    return [r["target_release_id"] for r in rows]


def write_json(path,value,mode=0o600):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(value,sort_keys=True,separators=(",",":")))
    path.chmod(mode)


def capture(directory,row,manifest,payload):
    """Called under the original pinned approved archive handle."""
    snap = row["snapshot"]
    rid = snap["target_release_id"]
    if snap["target_release_sequence"] not in ORDINARY:
        return
    target = directory/rid
    target.mkdir(mode=0o700,exist_ok=False)
    write_json(target/"manifest.json",manifest)
    wanted = COMMON + (SOURCE_FILES if rid == SOURCE else ())
    prefix = manifest["payload"]["root"]+"/"
    with payload.open() as stream,tarfile.open(fileobj=stream,mode="r:") as archive:
        members = {member.name:member for member in archive.getmembers()
                   if member.name in {prefix+name for name in wanted}}
        require(set(members) == {prefix+name for name in wanted},"Missing approved controller files")
        for relative in wanted:
            member = members[prefix+relative]
            require(member.isfile() and member.uid == member.gid == 0
                    and not member.mode & 0o022 and 0 <= member.size <= 262144,
                    "Untrusted approved controller member")
            with archive.extractfile(member) as handle:
                raw = handle.read(262145)
            require(len(raw) == member.size,"Truncated approved controller member")
            if relative in PINNED:
                require(hashlib.sha256(raw).hexdigest() == PINNED[relative],
                        "Approved source controller differs from exact reviewed commit")
            out = target/relative
            out.parent.mkdir(parents=True,exist_ok=True)
            out.write_bytes(raw)
    payload.assert_unchanged()


def read_inputs(directory,registry):
    refs = {r["snapshot"]["target_release_id"]:r for r in load_reference(registry)["verified"]}
    ids = ordinary_ids(registry)
    require(not directory.is_symlink() and directory.is_dir()
        and {p.name for p in directory.iterdir()} == set(ids),"Incomplete dispatch inputs")
    values = {}
    for rid in ids:
        base = directory/rid
        names = {"manifest.json",*COMMON,*(SOURCE_FILES if rid == SOURCE else ())}
        require(not base.is_symlink() and base.is_dir()
            and {str(p.relative_to(base)) for p in base.rglob("*") if not p.is_dir()} == names
            and not any(p.is_symlink() for p in base.rglob("*")),"Unexpected dispatch inputs")
        manifest = json.loads((base/"manifest.json").read_bytes())
        ref = refs[rid]
        require(digest(manifest) == ref["manifest_sha256"] and manifest["release_id"] == rid,
                "Dispatch manifest differs from approved archive reference")
        files = {path:(base/path).read_bytes() for path in names if path != "manifest.json"}
        require(all(len(raw)<=262144 for raw in files.values()),"Dispatch input too large")
        if rid == SOURCE:
            require(all(hashlib.sha256(files[path]).hexdigest() == sha for path,sha in PINNED.items()),
                "Pinned source controller differs")
        values[rid] = (ref,manifest,files)
    return values


def load_dispatch(raw):
    require(hashlib.sha256(raw).hexdigest()==DISPATCH_SHA256,"Unreviewed dispatcher code")
    module = ModuleType("approved_1256_dispatch")
    exec(compile(raw,"approved_1256_dispatch.py","exec"),module.__dict__)
    return module


def state_record(snap,manifest_sha):
    return {"version":snap["target_version"],"release_sequence":snap["target_release_sequence"],
        "manifest_sha256":manifest_sha,
        **{k:snap[k] for k in ("bundle_sha256","bundle_size","release_approval_reference",
                                "release_candidate_sha256","source_commit")}}


def exercise(dispatch,root,source,target,manifest,source_files,*,kind):
    """Use exact release identities; the journal and interpreter are fixtures."""
    src,dst=source["snapshot"],target["snapshot"]
    sid,tid=src["target_release_id"],dst["target_release_id"]
    seq=src["target_release_sequence"]
    release=root/"opt/clientflow/releases"/sid
    lower=release.parent/tid
    lower.mkdir(parents=True)
    write_json(release/"release-manifest.json",manifest,0o444)
    python=release/"runtime/bin/python"
    python.parent.mkdir(parents=True)
    python.write_bytes(b"synthetic interpreter path only; never executed")
    python.chmod(0o555)
    for path in SOURCE_FILES:
        if path.startswith((LIB,FORMAT)):
            file=release/path
            file.parent.mkdir(parents=True,exist_ok=True)
            file.write_bytes(source_files[path])
            file.chmod(0o444)
    dirs=[release,*[p for p in release.rglob("*") if p.is_dir()]]
    for path in reversed(dirs):
        path.chmod(0o555)
    try:
        active=root/"opt/clientflow/active"
        active.symlink_to("releases/"+sid)
        operation=str(uuid4())
        doc={"schema_version":2,"operation_id":operation,"installation_source":kind,
            "source":src,"target":dst,"highest_release_sequence":seq,"rollback_authorized":False,
            "coordination_id":str(uuid5(NAMESPACE_URL,"planiq-display:manual-rollback:v1:permit:"+operation))}
        state={"schema_version":2,"active_release_id":sid,"highest_release_sequence":seq,
            "activation_intent":None,"installed":{sid:state_record(src,source["manifest_sha256"]),
            tid:state_record(dst,target["manifest_sha256"])}}
        journal={"operation":{"request":doc,"request_sha256":digest(doc)},"inventory":{
            "active_release_id":sid,"previous_release_id":tid,"highest_release_sequence":seq,
            "records":[{**src,"manifest_sha256":source["manifest_sha256"]},
                       {**dst,"manifest_sha256":target["manifest_sha256"]}]},
            "state_sha256":"a"*64,"cancellation":None}
        write_json(root/dispatch.STATE,state)
        write_json(root/dispatch.JOURNAL,journal)
        command=[str(python),"-I","-B","-c",dispatch.ENTRY,str(release/"release/lib")]
        require(dispatch.controller_command(root)==command,"Original dispatch differs")
        active.unlink()
        active.symlink_to("releases/"+tid)
        state["activation_intent"]={"release_id":tid,"previous_release_id":sid,
            "manual_rollback_permit_id":operation}
        write_json(root/dispatch.STATE,state)
        require(dispatch.controller_command(root)==command,"Dispatch lost during rollback")
        state.update(active_release_id=tid,previous_release_id=sid,activation_intent=None,
                     used_rollback_permits={operation:tid})
        write_json(root/dispatch.STATE,state)
        require(dispatch.controller_command(root)==command,"Dispatch lost after rollback")
        closure={"operation_id":operation,"closure_authorized":True,"local_claim_released":True,
            "installation":{"snapshot":dst,"highest_release_sequence":seq,"previous_release_id":sid}}
        ack={"closure":closure,"closure_sha256":digest(closure)}
        write_json(root/dispatch.REINSTALL_CLOSURE,ack)
        (root/dispatch.JOURNAL).unlink()
        require(dispatch.controller_command(root)==command,"Newer controller lost after closure")
        state["activation_intent"]={"release_id":sid,"previous_release_id":tid}
        active.unlink()
        active.symlink_to("releases/"+sid)
        write_json(root/dispatch.STATE,state)
        require(dispatch.controller_command(root)==command,"Newer controller lost during reinstall resume")
        write_json(root/dispatch.REINSTALL_CLOSURE,{**ack,"closure_sha256":"0"*64})
        try:
            dispatch.controller_command(root)
        except dispatch.DispatchDenied:
            pass
        else:
            raise ValueError("Changed closure was accepted")
        return {"source_sequence":seq,"target_sequence":dst["target_release_sequence"],
                "installation_source":kind,"approved_dispatcher_sha256":DISPATCH_SHA256,
                "isolated_dispatch_contract_verified":True,
                "actual_activation_verified":False,"direct_forward_certified":False,
                "rollback_authorized":False}
    finally:
        for path in dirs:
            path.chmod(0o755)


def compare(directory):
    require(os.geteuid()!=0 and not os.environ.get("GH_TOKEN") and not os.environ.get("GITHUB_TOKEN"),
            "Dispatch proof must be unprivileged and credential free")
    from scripts.review_clientflow_1257_correction import reviewed_1256_registry
    registry=reviewed_1256_registry(load_registry())
    values=read_inputs(directory,registry)
    src,manifest,files=values[SOURCE]
    dispatch=load_dispatch(files[DISPATCH])
    result=[]
    for rid,(target,_,_) in sorted(values.items()):
        if rid==SOURCE:
            continue
        kind="server" if rid in registry["retained_release_ids"] else "local"
        with tempfile.TemporaryDirectory(prefix="clientflow-dispatch-proof-") as stage:
            result.append(exercise(dispatch,Path(stage),src,target,manifest,files,kind=kind))
    require(len(result)==5,"Incomplete older ordinary release coverage")
    return {"mode":"archive_bound_isolated_dispatch_review","pairs":result,
        "actual_client_rollback_verified":False,"direct_forward_certified":False,
        "registry_write_authorized":False,"rollback_authorized":False,
        "promotion_authorized":False}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory",type=Path,required=True)
    args=parser.parse_args()
    print(json.dumps(compare(args.directory),sort_keys=True))
    print("APPROVED_1256_CROSS_VERSION_DISPATCH=PASS_NOT_AUTHORIZED")


if __name__=="__main__":
    main()
