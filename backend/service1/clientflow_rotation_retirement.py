"""Post-completion retirement of exact redundant local release copies.

No API or standalone deletion authority. The source-pinned startup coordinator
supplies independently verified fresh archive bytes, the completed rotation
and current authenticated inventory under the existing mount, store and DB
authority fences. Historical review contracts remain unchanged. Never delete
GitHub assets, database records, history, active release names or unknown files.
"""
from __future__ import annotations

from contextlib import ExitStack
import os
import stat

from .clientflow_managed_release_registry import release_record, validate_successor_registry
from .clientflow_rotation_filesystem import _verify, _remove_active_link, require
from .clientflow_rotation_journal import (
    _entry_present, _publish_record, _read_record, present, receipt_name, terminal_receipt,
)
from .clientflow_rotation_planning import fingerprint
from .clientflow_rotation_transaction import DIR_FLAGS, RECEIPT_SCHEMA, WORKSPACE, checked_directory, inode


def expected_post_rotation(plan):
    base = {"registry_fingerprint": plan["proposed_registry_fingerprint"],
            "active_release_ids": sorted(plan["after"]),
            "stable_release_id": plan["stable_release_id"], "control_revision": plan["control_revision"]}
    if plan.get("rotation_safety_mode") == "artifact_transaction_v1":
        # These fields describe the required machine contract; execution verifies
        # the actual completion, active bytes, archive and locked authority.
        return {**base, "completed_rotation_receipt_required": True,
                "fresh_archive_bytes_required": True,
                "locked_release_authority_required": True}
    return {**base, "backend_verified": True, "backup_restore_verified": True,
            "historical_recovery_verified": True, "operator_retirement_approved": True}


def prepared_alias_required(plan, qualifier):
    """The reviewed legacy retry stages by linking the original ready inode."""
    if plan.get("inventory_protocol") != "legacy_update_v1":
        return False
    require(plan.get("mode") == "review_only_generalized_rotation" and qualifier is None
            and bool(plan.get("qualified_retry_targets")),
            "Prepared retirement requires exact reviewed retry")
    return True


def retirement_records(plan, previous, proposed, *, verified_archive, post_rotation, control):
    """Compile the exact immutable retirement contract; never authorize execution."""
    snapshots = plan["rotation_snapshots"]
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
    expected_review = expected_post_rotation(plan)
    require(post_rotation == expected_review and type(post_rotation["control_revision"]) is int,
            "Separate post-rotation review required")
    expected_control = {"stable_release_id": plan["stable_release_id"],
        "stable_bundle_sha256": snapshots[plan["stable_release_id"]]["bundle_sha256"],
        "revision": plan["control_revision"], "cutover_enabled": False,
        "fleet_open": False, "fresh_install_open": False}
    require(control == expected_control and type(control["revision"]) is int
            and all(control[k] is False for k in ("cutover_enabled", "fleet_open", "fresh_install_open")),
            "Retirement closed control differs")
    required_archive = set(plan["archive_preserve_ids"]) | archived
    require(isinstance(verified_archive, dict) and required_archive <= set(verified_archive)
            and all(release_record(proposed, rid)["snapshot"] == snap
                    for rid, snap in verified_archive.items()), "Fresh archive evidence differs")
    expected_active = {rid: snapshots[rid] for rid in plan["after"]}
    incoming, outgoing = plan["incoming"], plan["outgoing"]
    receipt = terminal_receipt(plan, snapshots, active=expected_active,
        staged={incoming: snapshots[incoming]}, parked={outgoing: snapshots[outgoing]},
        registry_fingerprint=plan["proposed_registry_fingerprint"], control=control,
        disposition="forward", schema=RECEIPT_SCHEMA)
    record = {"schema": "clientflow-rotation-retirement-intent-v1",
        "plan_sha256": fingerprint(plan), "rotation_receipt_sha256": fingerprint(receipt),
        "archive_snapshots_sha256": fingerprint(verified_archive),
        "archived_qualification": archived_snapshot, "review": expected_review}
    prepared_alias = prepared_alias_required(plan, qualifier)
    if prepared_alias:
        # Preserve the schema/bytes of older receipts; bind this additional
        # retirement action only when the reviewed plan used prepared reuse.
        record["prepared_alias"] = snapshots[incoming]
    token = fingerprint(plan)
    intent_name = ".clientflow-rotation-retirement-intent-" + token + ".json"
    done_name = ".clientflow-rotation-retirement-completed-" + token + ".json"
    done = {"schema": "clientflow-rotation-retirement-completion-v1",
        "intent_sha256": fingerprint(record), "active_release_ids": sorted(plan["after"]),
        "local_retired_release_ids": sorted({outgoing} | archived),
        "staged_alias_removed": True, "github_archive_mutated": False,
        "database_mutated": False, "deployment_authorized": False}
    if prepared_alias:
        done["prepared_alias_removed"] = True
    return qualifier, archived_snapshot, receipt, intent_name, record, done_name, done


def retirement_completed(mount, plan, previous, proposed, *, reviewed_archive,
                         post_rotation, control, artifact_owner):
    """Read-only startup check, not a new archive verification or deletion grant.

    A finished retirement must not need a fresh survey on every normal boot.
    The caller holds the inherited runtime mount lock and separately verifies
    the exact active store. Missing or changed evidence cannot imply success.
    """
    qualifier, _, receipt, intent_name, record, done_name, done = retirement_records(
        plan, previous, proposed, verified_archive=reviewed_archive,
        post_rotation=post_rotation, control=control)
    require(not present(mount), "Rotation journal still pending")
    _read_record(mount, receipt_name(plan), receipt)
    if _entry_present(mount, intent_name):
        _read_record(mount, intent_name, record)
    if not _entry_present(mount, done_name):
        return False
    _read_record(mount, intent_name, record)
    _read_record(mount, done_name, done)
    with ExitStack() as stack:
        device = os.fstat(mount).st_dev

        def open_checked(parent, name, *, owner, private=True):
            fd = os.open(name, DIR_FLAGS, dir_fd=parent)
            stack.callback(os.close, fd)
            info = checked_directory(fd, owner=owner, private=private)
            require(info.st_dev == device, "Retirement directory on different device")
            current = os.stat(name, dir_fd=parent, follow_symlinks=False)
            require(inode(current) == inode(info), "Retirement directory replaced")
            return fd

        work = open_checked(mount, WORKSPACE, owner=os.geteuid())
        operation = open_checked(work, fingerprint(plan), owner=os.geteuid())
        for name in ("staged", "parked"):
            fd = open_checked(operation, name, owner=os.geteuid())
            require(not os.listdir(fd), "Completed retirement has remaining copies")
        if qualifier is not None or prepared_alias_required(plan, qualifier):
            active = open_checked(mount, "store", owner=artifact_owner, private=False)
            private = open_checked(active, ".managed-publication", owner=artifact_owner)
            if qualifier is not None:
                require(not os.listdir(private), "Completed qualification retirement has remaining copies")
            else:
                require(not _entry_present(private, plan["incoming"] + ".ready"),
                        "Completed prepared retirement has remaining alias")
    return True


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
    new = plan["proposed_registry_fingerprint"]
    _, control = rotation._assert_authority(new)
    qualifier, archived_snapshot, receipt, intent_name, record, done_name, done = retirement_records(
        plan, previous, proposed, verified_archive=verified_archive,
        post_rotation=post_rotation, control=control)
    mount, active, staged, parked = (rotation.fds[k] for k in ("mount", "active", "staged", "parked"))
    require(not present(mount), "Rotation journal still pending")
    expected_active = {rid: snapshots[rid] for rid in plan["after"]}
    incoming, outgoing = plan["incoming"], plan["outgoing"]
    _read_record(mount, receipt_name(plan), receipt)
    qualification = None
    private_info = None
    prepared_alias = prepared_alias_required(plan, qualifier)
    try:
        names = [(staged, incoming + ".tar", snapshots[incoming]),
                 (parked, outgoing + ".tar", snapshots[outgoing])]
        if qualifier is not None or prepared_alias:
            qualification = os.open(".managed-publication", DIR_FLAGS, dir_fd=active)
            private_info = checked_directory(qualification, owner=rotation.artifact_owner, private=True)
            require(private_info.st_dev == os.fstat(active).st_dev, "Qualification directory on different device")
            if prepared_alias:
                names.append((qualification, incoming + ".ready", snapshots[incoming]))
            else:
                names.append((qualification, qualifier + ".ready", archived_snapshot))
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
                    if fd == staged or (prepared_alias and fd == qualification):
                        require(identity == _verify(active, incoming + ".tar", snap, owners=rotation.owners),
                                "Retirement alias is not active inode")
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
            if index == 0 or (prepared_alias and fd == qualification):
                _remove_active_link(fd, name, active, incoming + ".tar", snap, owners=rotation.owners)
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
                        "prepared_alias_retired" if prepared_alias else "qualification_retired")[index])
        require(not any(observe()), "Private copies remain")
        _publish_record(mount, done_name, done)
        checkpoint("retirement_receipt_durable")
        return done
    finally:
        if qualification is not None:
            os.close(qualification)
