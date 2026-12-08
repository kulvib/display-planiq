"""Journaled retirement of completed closed rotation workspaces.

The original forward receipt is immutable. A distinct intent/completion pair
describes removal of only the reviewed private names. No ordinary store name,
client file, registry, database row or GitHub asset is ever removed here.
The startup coordinator owns the mount/store fences and authenticated authority.
"""
from __future__ import annotations

from contextlib import contextmanager, ExitStack
import json
import os
import re
import stat

from .clientflow_rotation_filesystem import _verify, require
from .clientflow_rotation_journal import (
    MAX_JOURNAL, _entry_present, _publish_record, _read_record,
    canonical, present, receipt_name, terminal_receipt,
)
from .clientflow_rotation_planning import fingerprint
from .clientflow_rotation_transaction import (
    DIR_FLAGS, RECEIPT_SCHEMA, WORKSPACE, checked_directory, inode,
)

PREFIX = ".clientflow-chain-retirement-"
SHA = re.compile(r"[0-9a-f]{64}\Z")


def compile_scope(plan, control, *, prepared_alias=False):
    """Derive exact names from the immutable reviewed rotation, never a scan."""
    snapshots = plan["rotation_snapshots"]
    incoming, outgoing = plan["incoming"], plan["outgoing"]
    receipt = terminal_receipt(plan, snapshots,
        active={rid: snapshots[rid] for rid in plan["after"]},
        staged={incoming: snapshots[incoming]}, parked={outgoing: snapshots[outgoing]},
        registry_fingerprint=plan["proposed_registry_fingerprint"], control=control,
        disposition="forward", schema=RECEIPT_SCHEMA)
    rows = [
        {"area": "staged", "name": incoming + ".tar", "snapshot": snapshots[incoming]},
        {"area": "parked", "name": outgoing + ".tar", "snapshot": snapshots[outgoing]},
    ]
    if prepared_alias:
        require(plan.get("inventory_protocol") == "legacy_update_v1"
                and plan.get("qualified_retry_targets"),
                "Prepared alias requires exact historical retry review")
        rows.append({"area": "prepared", "name": incoming + ".ready",
                     "snapshot": snapshots[incoming]})
    return {"plan": plan, "receipt": receipt, "rows": rows,
            "token": fingerprint(plan)}


def journal_names(scope):
    token = scope["token"]
    require(isinstance(token, str) and SHA.fullmatch(token), "Invalid retirement scope")
    return PREFIX + "intent-" + token + ".json", PREFIX + "completed-" + token + ".json"


def _intent(scope, authority):
    require(isinstance(authority, dict) and set(authority) == {
        "registry_sha256", "dependency_sha256", "survey_id"}
        and all(isinstance(authority[k], str) and SHA.fullmatch(authority[k])
                for k in ("registry_sha256", "dependency_sha256"))
        and isinstance(authority["survey_id"], str)
        and re.fullmatch(r"[a-f0-9-]{36}", authority["survey_id"]),
        "Invalid retirement authority binding")
    return {"schema": "clientflow-chain-retirement-intent-v1",
            "plan_sha256": scope["token"],
            "forward_receipt_sha256": fingerprint(scope["receipt"]),
            "rows": scope["rows"], "authority": authority}


def _completion(record):
    return {"schema": "clientflow-chain-retirement-completion-v1",
            "intent_sha256": fingerprint(record),
            "private_names_retired": True, "ordinary_store_mutated": False,
            "github_archive_mutated": False, "database_mutated": False,
            "deployment_authorized": False}


def _read_intent(mount, scope):
    name, _ = journal_names(scope)
    if not _entry_present(mount, name):
        return None
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=mount)
    try:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
                and stat.S_IMODE(info.st_mode) == 0o600
                and 0 < info.st_size <= MAX_JOURNAL, "Unsafe retirement intent")
        with os.fdopen(os.dup(fd), "rb") as stream:
            raw = stream.read(MAX_JOURNAL + 1)
        record = json.loads(raw)
        require(isinstance(record, dict), "Invalid retirement intent")
        expected = _intent(scope, record.get("authority"))
        require(raw == canonical(expected), "Retirement intent differs")
        require(_read_record(mount, name, expected) == inode(info),
                "Retirement intent replaced")
        return expected
    finally:
        os.close(fd)


@contextmanager
def _directories(mount, store, scope, *, artifact_owner):
    """Open existing directories only, with checked parent/inode bindings."""
    device = os.fstat(mount).st_dev
    with ExitStack() as stack:
        links = []

        def opened(parent, name, owner):
            fd = os.open(name, DIR_FLAGS, dir_fd=parent)
            stack.callback(os.close, fd)
            info = checked_directory(fd, owner=owner, private=True)
            require(info.st_dev == device, "Cross-device retirement workspace")
            links.append((parent, name, fd, owner, inode(info)))
            return fd

        work = opened(mount, WORKSPACE, os.geteuid())
        operation = opened(work, scope["token"], os.geteuid())
        dirs = {area: opened(operation, area, os.geteuid())
                for area in ("staged", "parked")}
        if any(row["area"] == "prepared" for row in scope["rows"]):
            dirs["prepared"] = opened(store, ".managed-publication", artifact_owner)

        def check():
            require(len({inode(os.fstat(fd)) for fd in [mount, store, work,
                    operation, *dirs.values()]}) == 4 + len(dirs),
                    "Aliased retirement directories")
            require(inode(os.stat("store", dir_fd=mount, follow_symlinks=False))
                    == inode(checked_directory(store, owner=artifact_owner)),
                    "Retirement store replaced")
            for parent, name, fd, owner, expected in links:
                info = checked_directory(fd, owner=owner, private=True)
                require(inode(info) == expected
                        == inode(os.stat(name, dir_fd=parent, follow_symlinks=False))
                        and info.st_dev == device, "Retirement directory replaced")

        check()
        yield dirs, check


def _observe(mount, scope, dirs, check, *, artifact_owner):
    check()
    require(not present(mount), "Pending rotation forbids retirement")
    _read_record(mount, receipt_name(scope["plan"]), scope["receipt"])
    intent = _read_intent(mount, scope)
    _, done_name = journal_names(scope)
    completed = _entry_present(mount, done_name)
    remaining = []
    identities = []
    for row in scope["rows"]:
        fd, name = dirs[row["area"]], row["name"]
        names = set(os.listdir(fd))
        require(names <= {name}, "Unknown private retirement entry")
        remaining.append(name in names)
        if name in names:
            key = _verify(fd, name, row["snapshot"], owners={0, artifact_owner})
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            require(inode(info) == key and info.st_dev == os.fstat(mount).st_dev,
                    "Retirement artifact replaced")
            identities.append((row, key, info.st_nlink))
    require(remaining == sorted(remaining), "Retirement is not an exact removal prefix")
    if completed:
        require(intent is not None and not any(remaining),
                "Completed retirement has remaining names or missing intent")
        _read_record(mount, done_name, _completion(intent))
    elif intent is None:
        require(all(remaining), "Private names missing without retirement intent")
    return {"intent": intent, "completed": completed, "remaining": remaining,
            "identities": identities}


def observe_scope(mount, store, scope, *, artifact_owner):
    """Read-only exact receipt and actual private inventory verification."""
    with _directories(mount, store, scope, artifact_owner=artifact_owner) as (dirs, check):
        return _observe(mount, scope, dirs, check, artifact_owner=artifact_owner)


def verify_active(mount, store, snapshots, *, artifact_owner):
    require(inode(os.stat("store", dir_fd=mount, follow_symlinks=False))
            == inode(checked_directory(store, owner=artifact_owner)),
            "Active store replaced")
    names = set(os.listdir(store))
    if ".managed-publication" in names:
        fd = os.open(".managed-publication", DIR_FLAGS, dir_fd=store)
        try:
            require(checked_directory(fd, owner=artifact_owner, private=True).st_dev
                    == os.fstat(mount).st_dev, "Unsafe prepared directory")
        finally:
            os.close(fd)
        names.remove(".managed-publication")
    require(len(snapshots) == 3 and names == {rid + ".tar" for rid in snapshots},
            "Exact three-release store required")
    return {rid: _verify(store, rid + ".tar", snap, owners={0, artifact_owner})
            for rid, snap in snapshots.items()}


def verify_alias_graph(mount, store, scopes, snapshots, *, artifact_owner):
    """Count every reviewed name once; unknown hardlinks fail closed."""
    active = verify_active(mount, store, snapshots, artifact_owner=artifact_owner)
    counts, links = {}, {}
    for rid, key in active.items():
        counts[key] = counts.get(key, 0) + 1
        links[key] = os.stat(rid + ".tar", dir_fd=store, follow_symlinks=False).st_nlink
    observations = []
    for scope in scopes:
        state = observe_scope(mount, store, scope, artifact_owner=artifact_owner)
        observations.append(state)
        for row, key, nlink in state["identities"]:
            rid = row["snapshot"]["target_release_id"]
            if rid in active:
                require(key == active[rid], "Retained alias is not the active inode")
            counts[key] = counts.get(key, 0) + 1
            require(key not in links or links[key] == nlink, "Hardlink count changed")
            links[key] = nlink
    require(counts == links, "Unreviewed hardlink outside retirement scope")
    return observations


def retire_scope(mount, store, scope, *, artifact_owner, active_snapshots,
                 verified_archive, authority, observe_authority, checkpoint=lambda _: None):
    """Execute only the exact private prefix under caller-held independent locks.

    New intents need a fresh authenticated authority observation from the caller.
    Resumption reuses only the exact durable intent and unchanged dependency
    digest; the coordinator revalidates the live database and remote bytes.
    """
    required = {row["snapshot"]["target_release_id"]: row["snapshot"]
                for row in scope["rows"]
                if row["snapshot"]["target_release_id"] not in active_snapshots}
    require(all(verified_archive.get(rid) == snap for rid, snap in required.items()),
            "Fresh independent archive bytes missing")
    intent_name, done_name = journal_names(scope)
    with _directories(mount, store, scope, artifact_owner=artifact_owner) as (dirs, check):
        # Hash the complete active store once on entry. The exclusive store
        # and runtime fences remain held; recheck name/inode/size/mtime for
        # every removal, then rehash the active bytes before completion.
        active = verify_active(mount, store, active_snapshots, artifact_owner=artifact_owner)
        metadata = {}
        for rid, key in active.items():
            info = os.stat(rid + ".tar", dir_fd=store, follow_symlinks=False)
            require(inode(info) == key, "Active release replaced")
            metadata[rid] = (key, info.st_size, info.st_mtime_ns)

        def observe():
            require(observe_authority() == authority, "Retirement authority changed")
            require(set(os.listdir(store)) - {".managed-publication"} ==
                    {rid + ".tar" for rid in active}, "Active inventory changed")
            for rid, expected in metadata.items():
                info = os.stat(rid + ".tar", dir_fd=store, follow_symlinks=False)
                require(stat.S_ISREG(info.st_mode) and info.st_uid in {0, artifact_owner}
                        and not info.st_mode & 0o022
                        and (inode(info), info.st_size, info.st_mtime_ns) == expected,
                        "Active release changed during retirement")
            return _observe(mount, scope, dirs, check, artifact_owner=artifact_owner)

        state = observe()
        if state["completed"]:
            return _completion(state["intent"])
        record = _intent(scope, authority)
        if state["intent"] is None:
            _publish_record(mount, intent_name, record)
            checkpoint("intent_durable")
        else:
            require(state["intent"] == record, "Pending retirement authority differs")
        for index, row in enumerate(scope["rows"]):
            state = observe()
            require(state["intent"] == record, "Retirement intent changed")
            if not state["remaining"][index]:
                continue
            fd, name, snap = dirs[row["area"]], row["name"], row["snapshot"]
            key = _verify(fd, name, snap, owners={0, artifact_owner})
            rid = snap["target_release_id"]
            if rid in active_snapshots:
                require(snap == active_snapshots[rid] and key == _verify(
                    store, rid + ".tar", snap, owners={0, artifact_owner}),
                    "Retained alias differs")
                os.fsync(store)
            check()
            require(observe_authority() == authority
                    and inode(os.stat(name, dir_fd=fd, follow_symlinks=False)) == key,
                    "Retirement name or authority changed")
            os.unlink(name, dir_fd=fd)
            os.fsync(fd)
            checkpoint("removed_" + str(index))
        require(not any(observe()["remaining"]), "Private names remain")
        require(verify_active(mount, store, active_snapshots, artifact_owner=artifact_owner) == active,
                "Active release identity changed")
        done = _completion(record)
        _publish_record(mount, done_name, done)
        checkpoint("completion_durable")
        return done


def journal_scope(mount, scopes):
    """Reject unknown journals; return the exact pending tokens."""
    tokens = {scope["token"] for scope in scopes}
    intents, completions = set(), set()
    for name in os.listdir(mount):
        if not name.startswith(PREFIX):
            continue
        match = re.fullmatch(re.escape(PREFIX) + r"(intent|completed)-([0-9a-f]{64})\.json", name)
        require(match is not None and match.group(2) in tokens,
                "Unknown chain retirement journal")
        (intents if match.group(1) == "intent" else completions).add(match.group(2))
    require(completions <= intents, "Retirement completion without intent")
    return intents - completions
