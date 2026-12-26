"""Restart-safe publication of a reconstructed Server rollback package.

The active symlink, previous release and high-water are never changed here.
No downgrade is authorized; the normal signed managed transaction remains
the only activation boundary. The original target is parked, not destroyed,
until the replacement and its exact provenance are durably recorded.
"""
from copy import deepcopy
import os
from pathlib import Path
import shutil
import stat
import uuid

from . import install_coordinator, transaction as txn
from .filesystem import atomic_write_json, fsync_directory, load_secure_json
from .local_retention import (_bounded_source_tree, _digest, _exclusive_existing,
    _inventory, _manifest, _quiescent_state, _tree, _trusted, require)


def journal_path(layout):
    return layout.state_root / "managed-rollback-server-stage.json"


def has_pending(layout):
    return journal_path(layout).exists() or journal_path(layout).is_symlink()


def workspace(layout, operation):
    opid = operation["request"]["operation_id"]
    require(str(uuid.UUID(opid)) == opid, "Invalid Server stage operation")
    return layout.install_root / (".server-rollback-" + opid)


def _identity(path, owner):
    if not path.exists() and not path.is_symlink():
        return None
    meta = _trusted(path, owner=owner, directory=True)
    return [meta.st_dev, meta.st_ino]


def _move_directory(layout, source, destination, expected, owner):
    """Move a verified inactive directory, preserving the sealed production path.

    Linux requires write permission on the moved directory to update '..'
    across parents. Unprivileged private layouts lack the host controller's
    DAC capability. Only the directory inode (never its contents) may need
    owner write for that move. Keep it open until it is sealed again.
    """
    active = txn._read_active_release_id(layout)
    require(expected is not None and _identity(source, owner) == expected
            and not os.path.lexists(destination) and active is not None
            and layout.releases / active not in (source, destination)
            and source.is_relative_to(layout.install_root)
            and destination.is_relative_to(layout.install_root)
            and source.resolve(strict=True) == source
            and destination.parent.resolve(strict=True) == destination.parent,
            "Unexpected Server move identity")
    if layout.root == Path("/") or owner == 0:
        os.replace(source, destination)
        return
    require(owner == os.geteuid(), "Unexpected non-host Server owner")
    fd = os.open(source, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        require([info.st_dev, info.st_ino] == expected and info.st_uid == owner
                and stat.S_IMODE(info.st_mode) in (0o555, 0o755),
                "Server directory changed before move")
        try:
            os.fchmod(fd, 0o755)
            require(_identity(source, owner) == expected, "Server directory replaced")
            os.replace(source, destination)
        finally:
            os.fchmod(fd, 0o555)
            os.fsync(fd)
        require(_identity(destination, owner) == expected, "Server directory changed after move")
    finally:
        os.close(fd)


def _snapshot(rid, record):
    return {"target_release_id": rid, "target_version": record["version"],
        "target_release_sequence": record["release_sequence"],
        **{k:record[k] for k in ("bundle_sha256", "bundle_size",
            "release_approval_reference", "release_candidate_sha256", "source_commit")}}


def _verify_candidate(path, record, doc, owner, device):
    rid = doc["target"]["target_release_id"]
    _tree(path, owner=owner, device=device)
    require(_snapshot(rid, record) == doc["target"]
            and record["manifest_sha256"] == doc["target_manifest_sha256"],
            "Server stage candidate provenance differs")
    manifest = _manifest(path, record, rid, owner=owner)
    txn._validate_prepared_release_tree(path, manifest)
    require(_bounded_source_tree(path) == doc["target_source_tree_sha256"],
            "Server stage candidate source tree differs")
    txn._verify_prepared_runtime_seal(path, record)


def _remove_private_tree(path, owner, device):
    if _identity(path, owner) is None:
        return
    _tree(path, owner=owner, device=device, allow_partial=True)
    # Private, checked trees only. Non-root synthetic tests and sealed runtime
    # directories need owner write access to finish an interrupted cleanup.
    for parent, directories, _files in os.walk(path, followlinks=False):
        os.chmod(parent, 0o700)
    shutil.rmtree(path)
    fsync_directory(path.parent)


def _save(layout, data):
    _trusted(layout.state_root, owner=os.geteuid(), directory=True, private=True)
    atomic_write_json(journal_path(layout), data, mode=0o600)


def _load(layout, config):
    from . import managed_rollback_preparation as prep
    _trusted(journal_path(layout), owner=os.geteuid(), private=True)
    data = load_secure_json(journal_path(layout), max_bytes=1024*1024)
    require(set(data) == {"operation", "before_sha256", "before_inventory", "intent"},
            "Invalid Server rollback journal")
    op = data["operation"]
    require(prep._operation({**op, "state":"requested", "rollback_authorized":False},
                            config, layout=layout) == op
            and op["request"]["installation_source"] == "server",
            "Server rollback journal identity differs")
    return data


def _after(state, intent, operation):
    doc = operation["request"]
    updated = deepcopy(state)
    updated["installed"][doc["target"]["target_release_id"]] = deepcopy(intent["record"])
    updated["history"] = (updated["history"] + [intent["history"]])[-200:]
    return updated


def verify_published(state, operation):
    doc = operation["request"]
    rid = doc["target"]["target_release_id"]
    record = state["installed"].get(rid)
    require(isinstance(record, dict)
            and all(key in record for key in ("version", "release_sequence", "manifest_sha256", "bundle_sha256",
                "bundle_size", "release_approval_reference", "release_candidate_sha256", "source_commit",
                "prepared_runtime_sha256"))
            and _snapshot(rid, record) == doc["target"]
            and record["manifest_sha256"] == doc.get("target_manifest_sha256")
            and any(event.get("event") == "server_rollback_prepared"
                and event.get("operation_id") == doc["operation_id"]
                and event.get("request_sha256") == operation["request_sha256"]
                and event.get("release_id") == rid
                and event.get("prepared_runtime_sha256") == record.get("prepared_runtime_sha256")
                for event in state["history"]), "Server rollback publication evidence missing")


def _finish_publication(layout, data, owner, checkpoint):
    operation, intent = data["operation"], data["intent"]
    doc = operation["request"]
    rid = doc["target"]["target_release_id"]
    work = workspace(layout, operation)
    final, candidate, parked = layout.releases/rid, work/"candidate", work/"parked"
    device = layout.releases.lstat().st_dev
    state = txn.load_state(layout)
    before = _digest(state) == data["before_sha256"]
    after = _digest(state) == intent["after_sha256"]
    require(before or after, "Server rollback release state changed")
    require(state.get("active_release_id") == doc["source"]["target_release_id"]
            and txn._read_active_release_id(layout) == state["active_release_id"]
            and state["highest_release_sequence"] == doc["highest_release_sequence"]
            and state.get("activation_intent") is None
            and state.get("staged_release_id") is None
            and state.get("retention_intent") is None, "Server rollback is not quiescent")
    new_id, old_id = intent["candidate_identity"], intent["old_identity"]
    if before:
        require(_identity(work, owner) is not None
                and work.lstat().st_dev == device, "Server rollback workspace missing")
        observed = _identity(final, owner)
        if observed != new_id:
            require(_identity(candidate, owner) == new_id,
                    "Server rollback candidate inode differs")
            _verify_candidate(candidate, intent["record"], doc, owner, device)
            if old_id is not None and observed == old_id:
                require(_identity(parked, owner) is None, "Server rollback parking occupied")
                _tree(final, owner=owner, device=device)
                _move_directory(layout, final, parked, old_id, owner)
                fsync_directory(layout.releases)
                fsync_directory(work)
                checkpoint("server_old_parked")
            require(_identity(final, owner) is None
                    and _identity(parked, owner) == old_id,
                    "Server rollback target or parked inode differs")
            _move_directory(layout, candidate, final, new_id, owner)
            fsync_directory(work)
            fsync_directory(layout.releases)
            checkpoint("server_candidate_published")
        require(_identity(final, owner) == new_id and _identity(candidate, owner) is None
                and _identity(parked, owner) == old_id, "Server rollback publication differs")
        # Recover an interrupted non-host rename before committing its receipt.
        if layout.root != Path("/") and owner != 0 and stat.S_IMODE(final.lstat().st_mode) == 0o755:
            txn._seal_published_release(final)
        require(stat.S_IMODE(final.lstat().st_mode) == 0o555, "Unsealed Server publication")
        _verify_candidate(final, intent["record"], doc, owner, device)
        updated = _after(state, intent, operation)
        require(_digest(updated) == intent["after_sha256"], "Server rollback journal state differs")
        txn.save_state(layout, updated)
        checkpoint("server_state_durable")
    else:
        require(_identity(final, owner) == new_id and _identity(candidate, owner) is None,
                "Committed Server rollback candidate differs")
        require(stat.S_IMODE(final.lstat().st_mode) == 0o555, "Committed Server publication unsealed")
        _verify_candidate(final, intent["record"], doc, owner, device)
    state = txn.load_state(layout)
    verify_published(state, operation)
    if _identity(work, owner) is not None:
        require(set(os.listdir(work)) <= {"parked"}
                and _identity(parked, owner) in (None, old_id),
                "Unknown Server rollback workspace entry")
        _remove_private_tree(work, owner, device)
    checkpoint("server_workspace_cleaned")
    return state


def prepare(transport, config, *, layout, operation=None, checkpoint=lambda _:None):
    """Continue through the journal-to-preparation handoff after interruption.

    Caller holds the stable controller lock. No network request can make an
    unverified candidate active. The shared claim remains held through the
    normal signed preparation/cancellation protocol.
    """
    from . import managed_rollback_preparation as prep
    from .server_rollback_stage import prepare_server_candidate
    root = prep._root(layout)
    with _exclusive_existing(layout) as owner, install_coordinator._locked(root):
        if has_pending(layout):
            data = _load(layout, config)
            require(operation is None or operation == data["operation"], "Another Server rollback is pending")
        else:
            require(operation is not None and operation["request"]["installation_source"] == "server",
                    "Server rollback operation required")
            state = _quiescent_state(layout, owner=owner)
            inventory = _inventory(state, layout, owner=owner)
            doc = operation["request"]
            source = doc["source"]["target_release_id"]
            require(inventory["active_release_id"] == source
                    and _snapshot(source, state["installed"][source]) == doc["source"]
                    and inventory["highest_release_sequence"] == doc["highest_release_sequence"]
                    and _digest(inventory) == doc["inventory_sha256"]
                    and not workspace(layout, operation).exists()
                    and not workspace(layout, operation).is_symlink()
                    and install_coordinator._load(root) is None,
                    "Server rollback initial inventory differs")
            data = {"operation":operation, "before_sha256":_digest(state),
                    "before_inventory":inventory, "intent":None}
            _save(layout, data)
            checkpoint("server_order_durable")
        operation = data["operation"]
        doc = operation["request"]
        binding = prep._binding(operation)
        current = install_coordinator._load(root)
        require(current is None or current == binding, "Server rollback installation claim differs")
        if current is None:
            install_coordinator._save(root, binding)
        checkpoint("server_claim_durable")
        status = prep._status(transport, transport.issue_access_token(), doc["operation_id"])
        require(prep._operation(status, config, layout=layout) == operation
                and status["state"] in {"requested", "cancelled"}
                and status.get("proof_sha256") is None
                and status.get("cancellation_ack") is None,
                "Server rollback stage status differs")
        work = workspace(layout, operation)
        device = layout.releases.lstat().st_dev
        if data["intent"] is None:
            state = _quiescent_state(layout, owner=owner)
            require(_digest(state) == data["before_sha256"]
                    and _inventory(state, layout, owner=owner) == data["before_inventory"],
                    "Server rollback pre-publication state differs")
            _remove_private_tree(work, owner, device)
            if status["state"] != "cancelled":
                work.mkdir(mode=0o700)
                fsync_directory(work.parent)
                require(work.lstat().st_dev == device, "Server rollback workspace crosses filesystem")
                with prepare_server_candidate(transport, operation, private_workspace=work) as (candidate, record):
                    _verify_candidate(candidate, record, doc, owner, device)
                    _move_directory(layout, candidate, work/"candidate", _identity(candidate, owner), owner)
                    fsync_directory(candidate.parent)
                    fsync_directory(work)
                rid = doc["target"]["target_release_id"]
                old_id = _identity(layout.releases/rid, owner)
                require((old_id is not None) == (rid in state["installed"]),
                        "Server rollback original target differs")
                if old_id is not None:
                    _tree(layout.releases/rid, owner=owner, device=device)
                intent = {"record":record, "candidate_identity":_identity(work/"candidate", owner),
                    "old_identity":old_id, "history":{"at":txn._now(), "event":"server_rollback_prepared",
                        "operation_id":doc["operation_id"], "request_sha256":operation["request_sha256"],
                        "release_id":rid, "prepared_runtime_sha256":record["prepared_runtime_sha256"]}}
                intent["after_sha256"] = _digest(_after(state, intent, operation))
                data["intent"] = intent
                _save(layout, data)
                checkpoint("server_candidate_durable")
        if data["intent"] is not None:
            state = _finish_publication(layout, data, owner, checkpoint)
        else:
            state = txn.load_state(layout)
            require(status["state"] == "cancelled" and _digest(state) == data["before_sha256"],
                    "Server rollback cancelled state differs")
        inventory = _inventory(state, layout, owner=owner)
        prepared = {"operation":operation, "inventory":inventory,
                    "state_sha256":_digest(state), "cancellation":None}
        if status["state"] == "cancelled":
            prepared["cancellation"] = prep._validate_cancellation(operation, status["cancellation"], data=prepared)
        if prep.journal_path(layout).exists() or prep.journal_path(layout).is_symlink():
            previous = prep._load(layout, config)
            require({**previous, "cancellation": None} == {**prepared, "cancellation": None}
                    and (previous["cancellation"] is None or previous["cancellation"] == prepared["cancellation"]),
                    "Server rollback preparation handoff differs")
            if previous != prepared:
                prep._save(layout, prepared)
        else:
            prep._save(layout, prepared)
        checkpoint("server_preparation_durable")
        journal_path(layout).unlink()
        fsync_directory(layout.state_root)
        return prepared
