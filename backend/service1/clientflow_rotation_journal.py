"""Durable immutable rotation intent and non-authorizing reconciliation.

Journal data is not authority: match it against the separately reviewed plan
and snapshots, then re-observe actual files and runtime registry. No production
CLI, auto-start override, journal deletion, or live filesystem executor.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import stat

from .clientflow_rotation_planning import fingerprint, reconcile_rotation

JOURNAL_NAME = ".clientflow-rotation-pending.json"
MAX_JOURNAL = 128 * 1024
RID = re.compile(r"clientflow-\d+\.\d+\.\d+-seq-[1-9]\d*\Z")
SHA = re.compile(r"[0-9a-f]{64}\Z")


class JournalDenied(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise JournalDenied(reason)


def intent_document(plan, snapshots):
    before, after = set(plan["before"]), set(plan["after"])
    require(len(before) == len(after) == 3 and before - after == {plan["outgoing"]}
            and after - before == {plan["incoming"]}, "Invalid intent inventory")
    require(plan["stable_release_id"] in before & after
            and type(plan["control_revision"]) is int and plan["control_revision"] > 0,
            "Invalid stable control binding")
    require(not plan["blockers"] and plan["rotation_authorized"] is False
            and plan["deletion_authorized"] is False and plan["deployment_authorized"] is False,
            "Intent requires clean non-authorizing plan")
    require(set(snapshots) == before | after, "Intent requires all four exact snapshots")
    require(all(isinstance(rid, str) and RID.fullmatch(rid)
                and snap["target_release_id"] == rid
                and type(snap["bundle_size"]) is int and snap["bundle_size"] > 0
                and SHA.fullmatch(snap["bundle_sha256"]) for rid, snap in snapshots.items()),
            "Invalid intent snapshot")
    require(snapshots[plan["outgoing"]] == plan["outgoing_snapshot"]
            and snapshots[plan["incoming"]] == plan["incoming_snapshot"],
            "Intent snapshot differs from plan")
    old, new = (plan[k] for k in ("current_registry_fingerprint", "proposed_registry_fingerprint"))
    require(SHA.fullmatch(old) and SHA.fullmatch(new) and old != new, "Invalid registry binding")
    return {"schema": "clientflow-rotation-intent-v1", "plan_sha256": fingerprint(plan),
            "old_registry_sha256": old, "new_registry_sha256": new,
            "stable_release_id": plan["stable_release_id"], "control_revision": plan["control_revision"],
            "before": sorted(before), "after": sorted(after),
            "snapshots": snapshots, "rotation_authorized": False, "deletion_authorized": False}


def canonical(document):
    raw = (json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=True) + "\n").encode()
    require(len(raw) <= MAX_JOURNAL, "Journal exceeds size bound")
    return raw


def present(directory_fd):
    try:
        os.stat(JOURNAL_NAME, dir_fd=directory_fd, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return True


def read_exact(directory_fd, expected):
    """Reject malformed, substituted, oversized, noncanonical or linked inputs."""
    fd = os.open(JOURNAL_NAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
    try:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
                and stat.S_IMODE(info.st_mode) == 0o600 and 0 < info.st_size <= MAX_JOURNAL,
                "Unsafe journal")
        with os.fdopen(os.dup(fd), "rb") as stream:
            raw = stream.read(MAX_JOURNAL + 1)
        require(raw == canonical(expected), "Journal differs from reviewed intent")
        current = os.stat(JOURNAL_NAME, dir_fd=directory_fd, follow_symlinks=False)
        require((info.st_dev, info.st_ino) == (current.st_dev, current.st_ino), "Journal replaced")
        return {"journal_sha256": fingerprint(expected), "intent_verified": True,
                "execution_authorized": False}
    finally:
        os.close(fd)


def create_intent(directory_fd, expected):
    """Publish immutable bytes without replacement. Caller holds its locks.

    A crash before publishing leaves only a private temporary file, with
    no active changes permitted. A crash after linking leaves a valid intent.
    An existing different or malformed journal always stops.
    """
    raw = canonical(expected)
    if present(directory_fd):
        result = read_exact(directory_fd, expected)
        os.fsync(directory_fd)
        return result
    name = ".rotation-intent-" + secrets.token_hex(16) + ".tmp"
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                 0o600, dir_fd=directory_fd)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(name, JOURNAL_NAME, src_dir_fd=directory_fd, dst_dir_fd=directory_fd,
                    follow_symlinks=False)
        except FileExistsError:
            pass
        result = read_exact(directory_fd, expected)
        os.fsync(directory_fd)
        return result
    finally:
        os.unlink(name, dir_fd=directory_fd)
        os.fsync(directory_fd)


def reconcile_intent(directory_fd, plan, snapshots, *, active, staged, parked, registry_fingerprint):
    expected = intent_document(plan, snapshots)
    evidence = read_exact(directory_fd, expected)
    for observed in (active, staged, parked):
        require(isinstance(observed, dict) and all(rid in snapshots and snap == snapshots[rid]
                for rid, snap in observed.items()), "Observed artifact differs from intent")
    state = reconcile_rotation(plan, active=active, staged=staged, parked=parked,
                               registry_fingerprint=registry_fingerprint)
    return {**state, **evidence, "journal_preserved": True,
            "startup_clearance_authorized": False, "deletion_authorized": False}
