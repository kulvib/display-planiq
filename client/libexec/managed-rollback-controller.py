"""Stable host dispatcher for a durable managed rollback preparation.

Installed outside the active release via the health-gated host promotion.
The existing controller service keeps its credentials, permissions and timer.
No grant issuance or execution authority is provided by this dispatcher.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import uuid

RELEASE_ID = re.compile(r"clientflow-(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)-seq-[1-9][0-9]*")
SHA = re.compile(r"[a-f0-9]{64}")
JOURNAL = "var/lib/clientflow/release/managed-rollback-preparation.json"
STATE = "var/lib/clientflow/release/state.json"
REINSTALL_CLOSURE = "var/lib/clientflow/release/last-selected-rollback-closure.json"
ENTRY = "import sys; sys.path.insert(0, sys.argv[1]); from clientflow_release.update_controller_entrypoint import main; raise SystemExit(main())"
RECOVERY_ENTRY = "import sys; sys.path.insert(0, sys.argv[1]); from clientflow_release.cli import transaction_main; raise SystemExit(transaction_main([\"rollback-credential-remote\"]))"


class DispatchDenied(RuntimeError):
    pass


def require(condition):
    if not condition:
        raise DispatchDenied("Managed rollback dispatcher refused an inconsistent local identity")


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=True, allow_nan=False).encode()).hexdigest()


def trusted(path, *, owner, directory=False, private=False, sealed=False):
    meta = path.lstat()
    require(meta.st_uid == owner and (stat.S_ISDIR(meta.st_mode) if directory else stat.S_ISREG(meta.st_mode))
            and not meta.st_mode & (0o077 if private else 0o022))
    if sealed:
        require(stat.S_IMODE(meta.st_mode) == 0o555 if directory
                else stat.S_IMODE(meta.st_mode) in (0o444, 0o555))
    if not directory:
        require(meta.st_nlink == 1)
    return meta


def trusted_parents(root, path, *, owner):
    relative = path.relative_to(root)
    current = root
    for part in relative.parts[:-1]:
        current = current / part
        trusted(current, owner=owner, directory=True)


def read_json(root, path, *, owner, limit, private=False):
    trusted_parents(root, path, owner=owner)
    before = trusted(path, owner=owner, private=private)
    require(1 <= before.st_size <= limit)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        actual = os.fstat(fd)
        require((actual.st_dev, actual.st_ino, actual.st_size) == (before.st_dev, before.st_ino, before.st_size))
        raw = bytearray()
        while len(raw) <= limit:
            chunk = os.read(fd, min(65536, limit + 1 - len(raw)))
            if not chunk:
                break
            raw.extend(chunk)
        require(len(raw) == before.st_size)
    finally:
        os.close(fd)
    def unique(pairs):
        value = {}
        for key, item in pairs:
            require(key not in value)
            value[key] = item
        return value
    value = json.loads(raw, object_pairs_hook=unique)
    require(isinstance(value, dict))
    return value


def sealed_path(root, path, *, owner, executable=False):
    current = root
    for part in path.relative_to(root).parts[:-1]:
        current = current / part
        trusted(current, owner=owner, directory=True, sealed=True)
    metadata = trusted(path, owner=owner, sealed=True)
    if executable:
        require(stat.S_IMODE(metadata.st_mode) == 0o555)


def snapshot_matches(record, snapshot):
    return (isinstance(record, dict) and isinstance(snapshot, dict)
            and record.get("version") == snapshot.get("target_version")
            and record.get("release_sequence") == snapshot.get("target_release_sequence")
            and all(record.get(key) == snapshot.get(key) for key in
                ("bundle_sha256","bundle_size","release_approval_reference","release_candidate_sha256","source_commit")))


def controller_command(root=Path("/"), *, owner=None, rollback_recovery=False):
    """Select the original sealed controller, never an arbitrary path or command."""
    if owner is None:
        owner = os.geteuid()
    require(type(rollback_recovery) is bool)
    journal = root / JOURNAL
    if not journal.exists() and not journal.is_symlink():
        require(not rollback_recovery)
        pinned = forward_controller(root,owner=owner)
        if pinned is not None:
            return pinned
        return idle_controller(root, owner=owner)
    data = read_json(root,journal,owner=owner,limit=1024*1024,private=True)
    require(set(data) == {"operation","inventory","state_sha256","cancellation"})
    operation = data["operation"]
    require(isinstance(operation,dict) and set(operation)=={"request","request_sha256"})
    doc = operation["request"]
    require(isinstance(doc,dict) and doc.get("schema_version") in (1,2) and doc.get("rollback_authorized") is False
            and operation["request_sha256"]==digest(doc))
    operation_id = doc["operation_id"]
    require(str(uuid.UUID(operation_id))==operation_id and
        doc["coordination_id"]==str(uuid.uuid5(uuid.NAMESPACE_URL,"planiq-display:manual-rollback:v1:permit:"+operation_id)))
    source, target = doc["source"], doc["target"]
    src, dst = source["target_release_id"], target["target_release_id"]
    require(isinstance(src,str) and isinstance(dst,str) and RELEASE_ID.fullmatch(src) and RELEASE_ID.fullmatch(dst)
            and int(src.rsplit("-seq-",1)[1]) == source["target_release_sequence"]
            and int(dst.rsplit("-seq-",1)[1]) == target["target_release_sequence"]
            and source["target_release_sequence"] > target["target_release_sequence"])
    selected = doc["schema_version"] == 2
    highest = doc.get("highest_release_sequence") if selected else source["target_release_sequence"]
    require(type(highest) is int and source["target_release_sequence"] <= highest <= 2147483647
            and (not selected or doc.get("installation_source") in {"local","server"}))
    state = read_json(root,root/STATE,owner=owner,limit=4*1024*1024,private=True)
    require(state.get("schema_version")==2 and state.get("active_release_id") in {src,dst}
            and state.get("highest_release_sequence")==highest)
    intent = state.get("activation_intent")
    # The recovery adapter also rechecks the exact journal under ControllerLock.
    # Never replace the identity while the original activation is unfinished.
    if rollback_recovery:
        require(intent is None)
    if intent is not None:
        require(isinstance(intent,dict) and intent.get("release_id")==dst
                and intent.get("previous_release_id")==src and intent.get("manual_rollback_permit_id")==operation_id)
    active = root / "opt/clientflow/active"
    trusted_parents(root,active,owner=owner)
    require(stat.S_ISLNK(active.lstat().st_mode) and active.lstat().st_uid==owner)
    require(os.readlink(active) in {"releases/"+src,"releases/"+dst,
            str(root/"opt/clientflow/releases"/src),str(root/"opt/clientflow/releases"/dst)})
    record = state["installed"].get(src)
    require(snapshot_matches(record,source))
    inventory = data["inventory"]
    require(isinstance(inventory,dict) and inventory.get("active_release_id")==src
            and (selected or inventory.get("previous_release_id")==dst)
            and inventory.get("highest_release_sequence")==highest)
    rows = [r for r in inventory["records"] if r.get("target_release_id")==src]
    require(len(rows)==1 and rows[0].get("manifest_sha256")==record.get("manifest_sha256")
            and isinstance(record.get("manifest_sha256"),str) and SHA.fullmatch(record["manifest_sha256"]))
    return sealed_controller(root,src,record,source,owner=owner,rollback_recovery=rollback_recovery)


def idle_controller(root, *, owner):
    """Launch a sealed active controller directly, also for historical payloads.

    The historical shell launcher used -I without -B. Do not execute it or
    infer authority from a version string. Keep activation-resume semantics:
    active can refer to the committed release or the exact durable intent.
    """
    state = read_json(root, root / STATE, owner=owner, limit=4*1024*1024, private=True)
    require(state.get("schema_version") == 2)
    active = root / "opt/clientflow/active"
    trusted_parents(root, active, owner=owner)
    metadata = active.lstat()
    require(stat.S_ISLNK(metadata.st_mode) and metadata.st_uid == owner)
    link = os.readlink(active)
    allowed = {state.get("active_release_id")}
    intent = state.get("activation_intent")
    if intent is not None:
        require(isinstance(intent, dict) and intent.get("previous_release_id") == state.get("active_release_id"))
        allowed.add(intent.get("release_id"))
    ids = [rid for rid in allowed if isinstance(rid, str) and RELEASE_ID.fullmatch(rid)
           and link in {"releases/" + rid, str(root / "opt/clientflow/releases" / rid)}]
    require(len(ids) == 1)
    rid = ids[0]
    record = state["installed"].get(rid)
    require(isinstance(record, dict) and record.get("version") == rid.split("-seq-")[0][len("clientflow-"):]
            and record.get("release_sequence") == int(rid.rsplit("-seq-", 1)[1])
            and isinstance(record.get("manifest_sha256"), str) and SHA.fullmatch(record["manifest_sha256"]))
    source = {"target_release_id": rid, "target_version": record["version"],
              "target_release_sequence": record["release_sequence"]}
    return sealed_controller(root, rid, record, source, owner=owner, rollback_recovery=False)


def forward_controller(root,*,owner):
    """Keep the original newer controller after a selected rollback closes.

    This chooses code only. The controller must still prove all update
    authority. Do not select any caller-supplied path or execute a grant.
    """
    path = root/REINSTALL_CLOSURE
    if not path.exists() and not path.is_symlink():
        return None
    ack = read_json(root,path,owner=owner,limit=65536,private=True)
    closure = ack["closure"]
    require(set(ack)=={"closure","closure_sha256"} and digest(closure)==ack["closure_sha256"]
            and closure["closure_authorized"] is True and closure["local_claim_released"] is True)
    installation = closure["installation"]
    snapshot = installation["snapshot"]
    active_id = snapshot["target_release_id"]
    state = read_json(root,root/STATE,owner=owner,limit=4*1024*1024,private=True)
    require(state.get("schema_version")==2)
    if state.get("active_release_id") != active_id:
        return None
    src = installation["previous_release_id"]
    if src is None:  # unsuccessful rollback closure, not reentry authority
        return None
    require(isinstance(src,str) and RELEASE_ID.fullmatch(src)
            and isinstance(active_id,str) and RELEASE_ID.fullmatch(active_id)
            and int(src.rsplit("-seq-",1)[1]) > int(active_id.rsplit("-seq-",1)[1])
            and int(src.rsplit("-seq-",1)[1]) <= installation["highest_release_sequence"] <= state["highest_release_sequence"]
            and state.get("used_rollback_permits",{}).get(closure["operation_id"])==active_id
            and snapshot_matches(state["installed"].get(active_id),snapshot))
    intent = state.get("activation_intent")
    links = {active_id}
    if intent is not None:
        require(isinstance(intent,dict) and intent.get("previous_release_id")==active_id
                and isinstance(intent.get("release_id"),str) and RELEASE_ID.fullmatch(intent["release_id"]))
        links.add(intent["release_id"])
    active = root/"opt/clientflow/active"
    trusted_parents(root,active,owner=owner)
    require(stat.S_ISLNK(active.lstat().st_mode) and active.lstat().st_uid==owner)
    require(os.readlink(active) in {link for rid in links for link in
        ("releases/"+rid,str(root/"opt/clientflow/releases"/rid))})
    record = state["installed"].get(src)
    require(isinstance(record,dict) and record.get("release_sequence")==int(src.rsplit("-seq-",1)[1])
            and isinstance(record.get("manifest_sha256"),str) and SHA.fullmatch(record["manifest_sha256"]))
    source = {"target_release_id":src,"target_version":record["version"],
              "target_release_sequence":record["release_sequence"]}
    command = sealed_controller(root,src,record,source,owner=owner,rollback_recovery=False)
    sealed_path(root/"opt/clientflow/releases"/src,
        root/"opt/clientflow/releases"/src/"release/lib/clientflow_release/forward_reinstall_transaction.py",owner=owner)
    return command


def sealed_controller(root,src,record,source,*,owner,rollback_recovery):
    release = root/"opt/clientflow/releases"/src
    trusted_parents(root,release,owner=owner)
    trusted(release,owner=owner,directory=True,sealed=True)
    manifest = read_json(root,release/"release-manifest.json",owner=owner,limit=8*1024*1024)
    require(digest(manifest)==record["manifest_sha256"] and manifest.get("release_id")==src
            and manifest.get("version")==source["target_version"]
            and manifest.get("release_sequence")==source["target_release_sequence"])
    python = release/"runtime/bin/python"
    lib = release/"release/lib"
    sealed_path(release,python,owner=owner,executable=True)
    # The privileged import path is confined to the sealed original release.
    for package in ("clientflow_release","clientflow_release_format"):
        base = lib/package
        trusted(base,owner=owner,directory=True,sealed=True)
        for parent, directories, files in os.walk(base,followlinks=False,onerror=lambda exc: (_ for _ in ()).throw(exc)):
            trusted(Path(parent),owner=owner,directory=True,sealed=True)
            for name in directories:
                trusted(Path(parent)/name,owner=owner,directory=True,sealed=True)
            for name in files:
                trusted(Path(parent)/name,owner=owner,sealed=True)
    sealed_path(release,lib/"clientflow_release/update_controller_entrypoint.py",owner=owner)
    if rollback_recovery:
        for name in ("cli.py", "retention_credential_recovery.py", "rollback_credential_recovery.py"):
            sealed_path(release,lib/"clientflow_release"/name,owner=owner)
    return [str(python),"-I","-B","-c",RECOVERY_ENTRY if rollback_recovery else ENTRY,str(lib)]


def main():
    if os.geteuid()!=0:
        return 1
    try:
        args=sys.argv[1:]
        require(args in ([], ["--rollback-credential-remote"]))
        command=controller_command(rollback_recovery=bool(args))
        os.execv(command[0],command)
    except Exception:
        print("clientflow-managed-rollback-dispatch: trusted controller unavailable",file=sys.stderr)
        return 1


if __name__=="__main__":
    raise SystemExit(main())
