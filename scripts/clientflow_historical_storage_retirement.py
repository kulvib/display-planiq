"""Exact 1255 transitional storage retirement; never a live API or shell CLI.

69F-I34M/N: four obsolete local packages (894808064 allocated bytes) matched
their approved external archives. 1254 promotion, isolated restore and Dropbox
operator confirmation are bound by the caller's activation review. Revalidate
remote bytes before taking the existing mount/store/DB authority locks. Keep
the predecessor completion receipt and the prepared 1255 inode. No generic
directory sweeping or client-side deletion.
"""
from __future__ import annotations

from contextlib import ExitStack
import os
import stat

from service1.clientflow_rotation_filesystem import _verify, _remove_active_link, require
from service1.clientflow_rotation_journal import _entry_present, _publish_record, _read_record, present
from service1.clientflow_rotation_planning import fingerprint
from service1.clientflow_rotation_transaction import DIR_FLAGS, checked_directory, inode

OLD = "8a6430f5e4685e89476605ee5da3aeb6872d9c1d7587aeaa96c7a12da4f84c52"
NEW = "2aaca7d090904edb63f79545094d73cb3201334aa2aa4b7012f4e72c8ce6a341"
PRIOR = "c7349fafbd5ba797e4ae1520d90df3bfed2458086784360f50e63538c34d7992"
ROWS = (
    ("recovery", "clientflow-1.3.38-seq-1239.tar", "1.3.38", 1239, 223498240,
     "02c3d4261eabdac4b9967a3aad4419453f61ca483ef4eb34dacf284d3af16a11"),
    ("recovery", "clientflow-1.3.39-seq-1240.tar", "1.3.39", 1240, 223498240,
     "40fb64e3e8e38686f4b03ee8f66afc81fe7a03247ed723d8a6ce636aebbcb798"),
    ("parked", "clientflow-1.4.0-seq-1250.tar", "1.4.0", 1250, 223897600,
     "cf4a3077975b9740ef7d1e34a58731a83f2f4b1e43f4ab0f2fad54772e35b446"),
    ("private", "clientflow-1.4.3-seq-1253.ready", "1.4.3", 1253, 223907840,
     "d7d63a8dedba9ac36b86c4a39e1d2ab9641e862c413213dbabfc471ccce1c3bc"),
)
INTENT = ".clientflow-historical-storage-1255-intent.json"
DONE = ".clientflow-historical-storage-1255-completed.json"


def snapshots():
    return {f"clientflow-{version}-seq-{seq}": {"bundle_size": size, "bundle_sha256": sha}
            for _, _, version, seq, size, sha in ROWS}


def verify_historical_archives():
    from scripts.reconcile_clientflow_1251_store import verify_archive
    observed = {}
    for _, _, version, seq, size, sha in ROWS:
        rid = f"clientflow-{version}-seq-{seq}"
        tag = f"clientflow-{version}-{seq}-approved-transport"
        url = ("https://github.com/kulvib/display-planiq/releases/download/"
               + tag + f"/clientflow-approved-{version}-{seq}.tar")
        require(verify_archive({"archive_url": url, "size": size, "sha256": sha}) == size,
                "Historical archive length differs")
        observed[rid] = {"bundle_size": size, "bundle_sha256": sha}
    return observed


def _retire_rows(mount, rows, *, record, observe, checkpoint=lambda label: None):
    """Remove only exact reviewed names, resume only a durable removal prefix.

    rows: [(directory_fd, filename, snapshot, allowed_owners, survivor)].
    survivor is None for an independently archive-verified last local copy,
    or (fd, filename) for a redundant alias of the exact active inode.
    The caller owns all exclusion locks and the independently verified scope.
    """
    done = {"schema": "clientflow-historical-storage-completed-v1",
            "intent_sha256": fingerprint(record), "database_mutated": False,
            "github_archive_mutated": False, "deployment_authorized": False}
    def inspect():
        observe()
        remaining = []
        for fd, name, snap, owners, survivor in rows:
            if survivor is not None:
                saved = _verify(survivor[0], survivor[1], snap, owners=owners)
            if not _entry_present(fd, name):
                remaining.append(False)
                continue
            identity = _verify(fd, name, snap, owners=owners)
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            require(inode(info) == identity, "Historical artifact replaced")
            if survivor is None:
                require(info.st_nlink == 1, "Historical artifact has another link")
            else:
                require(identity == saved and info.st_nlink == 2,
                        "Historical staged alias differs from active inode")
            remaining.append(True)
        require(remaining == sorted(remaining), "Unexpected historical removal order")
        return remaining

    remaining = inspect()
    if _entry_present(mount, DONE):
        _read_record(mount, INTENT, record)
        _read_record(mount, DONE, done)
        require(not any(remaining), "Completed historical cleanup has remaining bytes")
        return done
    if _entry_present(mount, INTENT):
        _read_record(mount, INTENT, record)
    else:
        require(all(remaining), "Historical bytes missing without reviewed intent")
        _publish_record(mount, INTENT, record)
        checkpoint("intent_durable")
    for index, (fd, name, snap, owners, survivor) in enumerate(rows):
        if not inspect()[index]:
            continue
        _read_record(mount, INTENT, record)
        if survivor is not None:
            _remove_active_link(fd, name, survivor[0], survivor[1], snap, owners=owners)
        else:
            identity = _verify(fd, name, snap, owners=owners)
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            require(inode(info) == identity and info.st_nlink == 1,
                    "Historical artifact changed before removal")
            os.unlink(name, dir_fd=fd)
            os.fsync(fd)
        checkpoint(name)
    require(not any(inspect()), "Historical cleanup incomplete")
    _publish_record(mount, DONE, done)
    return done


def retire_historical_storage(rotation, prior_plan, verified, *, checkpoint=lambda label: None):
    """Use only the existing 1255 forward rotation's exclusive authority."""
    plan = rotation.plan
    require(plan["current_registry_fingerprint"] == OLD and plan["proposed_registry_fingerprint"] == NEW
            and fingerprint(prior_plan) == PRIOR and plan.get("inventory_protocol") == "legacy_update_v1"
            and plan.get("qualified_retry_targets") and verified == snapshots(),
            "Historical storage review scope differs")
    mount, active = rotation.fds["mount"], rotation.fds["active"]
    rotation._assert_authority(NEW)
    require(not present(mount), "Rotation already pending")
    stable = plan["stable_release_id"]
    stable_name = stable + ".tar"
    ready = plan["incoming"] + ".ready"
    expected_active = {rid: plan["rotation_snapshots"][rid] for rid in plan["before"]}
    require(stable == "clientflow-1.4.4-seq-1254" and plan["incoming"] == "clientflow-1.4.5-seq-1255"
            and prior_plan["incoming"] == stable and prior_plan["outgoing"] == "clientflow-1.4.0-seq-1250",
            "Unexpected historical rotation identity")
    with ExitStack() as stack:
        links = []
        def open_dir(parent, name, owner, private=False):
            fd = os.open(name, DIR_FLAGS, dir_fd=parent)
            stack.callback(os.close, fd)
            info = checked_directory(fd, owner=owner, private=private)
            require(info.st_dev == os.fstat(mount).st_dev, "Historical directory on different device")
            links.append((parent, name, fd, inode(info), owner, private))
            return fd
        recovery = open_dir(mount, "recovery-archive", rotation.artifact_owner)
        private = open_dir(active, ".managed-publication", rotation.artifact_owner, True)
        work = open_dir(mount, ".clientflow-rotation-work", os.geteuid(), True)
        operation = open_dir(work, PRIOR, os.geteuid(), True)
        parked = open_dir(operation, "parked", os.geteuid(), True)
        staged = open_dir(operation, "staged", os.geteuid(), True)
        areas = {"recovery": recovery, "private": private, "parked": parked}
        candidates = [(areas[area], name, verified[f"clientflow-{v}-seq-{seq}"],
                       rotation.owners, None) for area, name, v, seq, _, _ in ROWS]
        candidates.append((staged, stable_name, expected_active[stable], rotation.owners,
                           (active, stable_name)))
        record = {"schema": "clientflow-historical-storage-intent-v1",
                  "rotation_plan_sha256": fingerprint(plan), "prior_plan_sha256": PRIOR,
                  "archives": verified, "staged_alias": expected_active[stable],
                  "database_mutated": False, "deployment_authorized": False}
        allowed = {recovery: {ROWS[0][1], ROWS[1][1]}, parked: {ROWS[2][1]},
                   private: {ROWS[3][1], ready}, staged: {stable_name}}
        def observe():
            rotation._assert_authority(NEW)
            require(not present(mount) and rotation._observe("active") == expected_active,
                    "Historical cleanup active inventory changed")
            for parent, name, fd, expected, owner, private_mode in links:
                require(inode(checked_directory(fd, owner=owner, private=private_mode)) == expected
                        and inode(os.stat(name, dir_fd=parent, follow_symlinks=False)) == expected,
                        "Historical directory replaced")
            require(all(set(os.listdir(fd)) <= names for fd, names in allowed.items()),
                    "Unexpected historical storage entry")
            _verify(private, ready, plan["incoming_snapshot"], owners={rotation.artifact_owner})
        result = _retire_rows(mount, candidates, record=record, observe=observe, checkpoint=checkpoint)
        print("DISPLAY_HISTORICAL_STORAGE_RETIREMENT=COMPLETE", flush=True)
        return result
