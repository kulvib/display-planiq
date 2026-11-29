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
    require(snapshots == plan["rotation_snapshots"],
            "Common and changed snapshots must match the reviewed plan")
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


def _read_record(directory_fd, name, expected):
    """Return identity of an exact canonical regular record; reject symlinks."""
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
    try:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
                and stat.S_IMODE(info.st_mode) == 0o600 and 0 < info.st_size <= MAX_JOURNAL,
                "Unsafe journal")
        with os.fdopen(os.dup(fd), "rb") as stream:
            raw = stream.read(MAX_JOURNAL + 1)
        require(raw == canonical(expected), "Journal differs from reviewed intent")
        current = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
        require((info.st_dev, info.st_ino) == (current.st_dev, current.st_ino), "Journal replaced")
        return (info.st_dev, info.st_ino)
    finally:
        os.close(fd)


def read_exact(directory_fd, expected):
    _read_record(directory_fd, JOURNAL_NAME, expected)
    return {"journal_sha256": fingerprint(expected), "intent_verified": True,
            "execution_authorized": False}


def _entry_present(directory_fd, name):
    try:
        os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return True


def _publish_record(directory_fd, name, expected):
    """Publish immutable bytes without replacement. Caller holds its locks.

    A crash before publishing leaves only a private temporary file, with
    no active changes permitted. A crash after linking leaves a valid intent.
    An existing different or malformed journal always stops.
    """
    raw = canonical(expected)
    if _entry_present(directory_fd, name):
        result = _read_record(directory_fd, name, expected)
        os.fsync(directory_fd)
        return result
    temporary = ".rotation-record-" + secrets.token_hex(16) + ".tmp"
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                 0o600, dir_fd=directory_fd)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(temporary, name, src_dir_fd=directory_fd, dst_dir_fd=directory_fd,
                    follow_symlinks=False)
        except FileExistsError:
            pass
        result = _read_record(directory_fd, name, expected)
        os.fsync(directory_fd)
        return result
    finally:
        os.unlink(temporary, dir_fd=directory_fd)
        os.fsync(directory_fd)


def create_intent(directory_fd, expected):
    _publish_record(directory_fd, JOURNAL_NAME, expected)
    return read_exact(directory_fd, expected)


def receipt_name(plan):
    return ".clientflow-rotation-completed-" + fingerprint(plan) + ".json"


def completion_present(directory_fd, plan):
    return _entry_present(directory_fd, receipt_name(plan))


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

def terminal_receipt(plan, snapshots, *, active, staged, parked,
                     registry_fingerprint, control, disposition,
                     schema="clientflow-rotation-rehearsal-completion-v1"):
    """Exact terminal-state contract, not production authority or an approval.

    Control must come from the locked database observer in a real integration.
    The isolated executor supplies synthetic control only; never infer control
    from the release names. Retain the staged/parked bytes.
    """
    intent = intent_document(plan, snapshots)
    require(disposition in ("forward", "restore"), "Invalid terminal disposition")
    for observed in (active, staged, parked):
        require(isinstance(observed, dict) and all(rid in snapshots and snap == snapshots[rid]
                for rid, snap in observed.items()), "Observed artifact differs from intent")
    state = reconcile_rotation(plan, active=active, staged=staged, parked=parked,
                               registry_fingerprint=registry_fingerprint)["state"]
    if disposition == "forward":
        require(state == "registry_switched", "Forward completion requires new registry and all recovery bytes")
    else:
        require(state in ("ready", "outgoing_parked")
                and registry_fingerprint == plan["current_registry_fingerprint"],
                "Restore completion requires old registry and exact old inventory")
    stable = plan["stable_release_id"]
    expected_control = {"stable_release_id": stable,
        "stable_bundle_sha256": snapshots[stable]["bundle_sha256"],
        "revision": plan["control_revision"], "cutover_enabled": False,
        "fleet_open": False, "fresh_install_open": False}
    require(isinstance(control, dict) and canonical(control) == canonical(expected_control),
            "Terminal stable control differs or gates open")
    require(schema in ("clientflow-rotation-rehearsal-completion-v1",
                       "clientflow-rotation-filesystem-completion-v1"), "Invalid receipt schema")
    return {"schema": schema,
            "intent_sha256": fingerprint(intent), "plan_sha256": fingerprint(plan),
            "disposition": disposition, "registry_sha256": registry_fingerprint,
            "active_release_ids": sorted(active), "staged_release_ids": sorted(staged),
            "parked_release_ids": sorted(parked), "stable_control": expected_control,
            "production_authorized": False, "deletion_authorized": False}


def finish_rehearsal(directory_fd, plan, snapshots, *, active, staged, parked,
                     registry_fingerprint, control, disposition, checkpoint=lambda state: None,
                     schema="clientflow-rotation-rehearsal-completion-v1"):
    """Isolated terminal closure: persist receipt before removing pending name.

    Caller owns the private rehearsal and both exclusion locks. This is not a
    production entrypoint or a mechanism to clear a live startup fence.
    After interruption, the receipt is checked against freshly observed
    terminal state. An existing inconsistent receipt is never overwritten.
    """
    expected = intent_document(plan, snapshots)
    receipt = terminal_receipt(plan, snapshots, active=active, staged=staged, parked=parked,
        registry_fingerprint=registry_fingerprint, control=control, disposition=disposition,
        schema=schema)
    name = receipt_name(plan)
    if present(directory_fd):
        pending_inode = _read_record(directory_fd, JOURNAL_NAME, expected)
        _publish_record(directory_fd, name, receipt)
        checkpoint("completion_receipt_durable")
        require(_read_record(directory_fd, JOURNAL_NAME, expected) == pending_inode,
                "Pending intent changed before completion")
        _read_record(directory_fd, name, receipt)
        os.unlink(JOURNAL_NAME, dir_fd=directory_fd)
        os.fsync(directory_fd)
        checkpoint("pending_intent_cleared")
    else:
        # Idempotent restart after clearing the pending name. Never synthesize
        # a completion receipt if neither pending intent nor receipt exists.
        require(completion_present(directory_fd, plan), "Missing intent and completion receipt")
    _read_record(directory_fd, name, receipt)
    require(not present(directory_fd), "Pending intent still present")
    return {**receipt, "completion_receipt_sha256": fingerprint(receipt),
            "pending_intent_cleared": True}
