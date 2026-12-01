"""Post-completion retirement of exact redundant local release copies.

No API, command-line entrypoint, or automatic startup deletion. A future
operator-reviewed integration must supply independently verified fresh archive
bytes and post-rotation acceptance evidence, and hold the existing mount,
store and database authority context throughout. Never delete GitHub assets,
database records, history, active release names or unknown files.
"""
from __future__ import annotations

import os
import stat

from .clientflow_managed_release_registry import release_record, validate_successor_registry
from .clientflow_rotation_filesystem import _verify, _remove_active_link, require
from .clientflow_rotation_journal import (
    _entry_present, _publish_record, _read_record, present, receipt_name, terminal_receipt,
)
from .clientflow_rotation_planning import fingerprint
from .clientflow_rotation_transaction import DIR_FLAGS, RECEIPT_SCHEMA, checked_directory, inode


def retire_completed(rotation, previous, proposed, *, verified_archive, post_rotation,
                     checkpoint=lambda state: None):
    """Retire only after a forward completion and distinct reviewed approval.

    The caller must establish the actual independent evidence: these input
    values are not proof of network, backup or human verification by themselves.
    Preserve the immutable rotation and retirement receipts for audit. After
    interruption, only the exact prefix of already completed removals is valid.
    """
    plan = rotation.plan
    snapshots = rotation.snapshots
    validate_successor_registry(previous, proposed)
    require(fingerprint(previous) == plan["current_registry_fingerprint"]
            and fingerprint(proposed) == plan["proposed_registry_fingerprint"],
            "Retirement registry differs from reviewed rotation")
    archived = set(proposed.get("archived_qualification_ids", [])) - set(
        previous.get("archived_qualification_ids", []))
    generalized = plan.get("mode") == "review_only_generalized_rotation"
    require(plan.get("mode") in {"review_only_rotation", "review_only_generalized_rotation"},
            "Unknown retirement plan")
    require((len(archived) <= 1 if generalized else len(archived) == 1)
            and not archived & set(plan["after"]), "Unexpected archived qualification disposition")
    if generalized:
        require(plan.get("inventory_complete") is True
                and all(isinstance(plan.get(key), str) and len(plan[key]) == 64
                        and all(c in "0123456789abcdef" for c in plan[key])
                        for key in ("installation_inventory_sha256", "high_water_inventory_sha256")),
                "Reviewed complete generalized inventory required")
    qualifier = next(iter(archived), None)
    archived_snapshot = release_record(proposed, qualifier)["snapshot"] if qualifier else None
    new = plan["proposed_registry_fingerprint"]
    binding, control = rotation._assert_authority(new)
    expected_review = {"registry_fingerprint": new, "active_release_ids": sorted(plan["after"]),
        "stable_release_id": plan["stable_release_id"], "control_revision": plan["control_revision"],
        "backend_verified": True, "backup_restore_verified": True,
        "historical_recovery_verified": True, "operator_retirement_approved": True}
    require(post_rotation == expected_review and type(post_rotation["control_revision"]) is int
            and all(post_rotation[k] is True for k in ("backend_verified", "backup_restore_verified",
                "historical_recovery_verified", "operator_retirement_approved")),
            "Separate post-rotation review required")
    required_archive = set(plan["archive_preserve_ids"]) | archived
    require(isinstance(verified_archive, dict) and required_archive <= set(verified_archive)
            and all(release_record(proposed, rid)["snapshot"] == snap
                    for rid, snap in verified_archive.items()), "Fresh archive evidence differs")
    mount, active, staged, parked = (rotation.fds[k] for k in ("mount", "active", "staged", "parked"))
    require(not present(mount), "Rotation journal still pending")
    expected_active = {rid: snapshots[rid] for rid in plan["after"]}
    incoming, outgoing = plan["incoming"], plan["outgoing"]
    receipt = terminal_receipt(plan, snapshots, active=expected_active,
        staged={incoming: snapshots[incoming]}, parked={outgoing: snapshots[outgoing]},
        registry_fingerprint=binding, control=control, disposition="forward", schema=RECEIPT_SCHEMA)
    _read_record(mount, receipt_name(plan), receipt)
    qualification = None
    private_info = None
    try:
        names = [(staged, incoming + ".tar", snapshots[incoming]),
                 (parked, outgoing + ".tar", snapshots[outgoing])]
        if qualifier is not None:
            qualification = os.open(".managed-publication", DIR_FLAGS, dir_fd=active)
            private_info = checked_directory(qualification, owner=rotation.artifact_owner, private=True)
            require(private_info.st_dev == os.fstat(active).st_dev, "Qualification directory on different device")
            names.append((qualification, qualifier + ".ready", archived_snapshot))
        record = {"schema": "clientflow-rotation-retirement-intent-v1",
            "plan_sha256": fingerprint(plan), "rotation_receipt_sha256": fingerprint(receipt),
            "archive_snapshots_sha256": fingerprint(verified_archive),
            "archived_qualification": archived_snapshot, "review": expected_review}
        token = fingerprint(plan)
        intent_name = ".clientflow-rotation-retirement-intent-" + token + ".json"
        done_name = ".clientflow-rotation-retirement-completed-" + token + ".json"
        done = {"schema": "clientflow-rotation-retirement-completion-v1",
            "intent_sha256": fingerprint(record), "active_release_ids": sorted(plan["after"]),
            "local_retired_release_ids": sorted({outgoing} | archived),
            "staged_alias_removed": True, "github_archive_mutated": False,
            "database_mutated": False, "deployment_authorized": False}

        def observe():
            rotation._assert_authority(new)
            require(not present(mount), "Rotation journal reappeared")
            _read_record(mount, receipt_name(plan), receipt)
            require(rotation._observe("active") == expected_active, "Active inventory differs")
            if qualification is not None:
                current = os.stat(".managed-publication", dir_fd=active, follow_symlinks=False)
                require(stat.S_ISDIR(current.st_mode) and inode(current) == inode(private_info),
                        "Qualification directory replaced")
            # An ordinary successor has no archived qualification to retire.
            # Do not open, modify or infer authority over unrelated private artifacts.
            result = []
            for fd, name, snap in names:
                entries = set(os.listdir(fd))
                require(entries <= {name}, "Unknown private retirement entry")
                if name in entries:
                    identity = _verify(fd, name, snap, owners=rotation.owners)
                    if fd == staged:
                        require(identity == _verify(active, name, snap, owners=rotation.owners),
                                "Staged alias is not active inode")
                    else:
                        info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                        require(inode(info) == identity and info.st_nlink == 1,
                                "Retired artifact has an unexpected hard link")
                    result.append(True)
                else:
                    result.append(False)
            require(result == sorted(result), "Unrecognized partial retirement state")
            return result

        remaining = observe()
        if _entry_present(mount, done_name):
            _read_record(mount, intent_name, record)
            _read_record(mount, done_name, done)
            require(not any(remaining), "Completed retirement has remaining copies")
            return done
        if _entry_present(mount, intent_name):
            _read_record(mount, intent_name, record)
        else:
            require(all(remaining), "Private copies missing before retirement intent")
            _publish_record(mount, intent_name, record)
            checkpoint("retirement_intent_durable")
        for index, (fd, name, snap) in enumerate(names):
            remaining = observe()
            _read_record(mount, intent_name, record)
            if not remaining[index]:
                continue
            if index == 0:
                _remove_active_link(staged, name, active, name, snap, owners=rotation.owners)
            else:
                # The last local name is removable only because the exact
                # independently verified remote archive is bound to the intent.
                expected = _verify(fd, name, snap, owners=rotation.owners)
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                require(inode(info) == expected and info.st_nlink == 1,
                        "Retired artifact identity changed")
                os.unlink(name, dir_fd=fd)
                os.fsync(fd)
            checkpoint(("staged_alias_retired", "parked_release_retired",
                        "qualification_retired")[index])
        require(not any(observe()), "Private copies remain")
        _publish_record(mount, done_name, done)
        checkpoint("retirement_receipt_durable")
        return done
    finally:
        if qualification is not None:
            os.close(qualification)
