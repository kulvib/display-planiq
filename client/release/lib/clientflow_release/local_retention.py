"""Crash-resumable local retirement primitive; not a public command or scheduler.

A future authenticated controller must establish central dependency/boot
evidence and own the exact durable installation claim before calling this.
The callback must revalidate that authority at every checkpoint, not merely
return an operator-supplied boolean. Never infer authorization from a version
number, empty deployment queue, or local inventory alone.
"""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import uuid

from . import install_coordinator, transaction as txn
from .filesystem import fsync_directory, load_secure_json
from clientflow_release_format.constants import MAX_MEMBER_BYTES, MAX_PAYLOAD_BYTES, MAX_PAYLOAD_FILES

SCHEMA = 1
PLAN_KEYS = {"schema_version", "operation_id", "active_release_id", "previous_release_id",
             "highest_release_sequence", "release_id", "record"}


def require(condition, message):
    if not condition:
        raise txn.TransactionError(message)


def validate_plan(plan):
    require(isinstance(plan, dict) and set(plan) == PLAN_KEYS
            and type(plan["schema_version"]) is int and plan["schema_version"] == SCHEMA,
            "Invalid retention plan")
    try:
        require(str(uuid.UUID(plan["operation_id"])) == plan["operation_id"],
                "Invalid retention operation")
    except (ValueError, TypeError, AttributeError) as exc:
        raise txn.TransactionError("Invalid retention operation") from exc
    for name in ("active_release_id", "previous_release_id", "release_id"):
        txn._validate_release_id(plan[name])
    require(len({plan[k] for k in ("active_release_id", "previous_release_id", "release_id")}) == 3,
            "Protected release cannot be retired")
    require(type(plan["highest_release_sequence"]) is int and
            plan["highest_release_sequence"] >= max(int(plan[k].rsplit("-seq-", 1)[1])
                for k in ("active_release_id", "previous_release_id", "release_id")),
            "Invalid retention high-water")
    record = plan["record"]
    require(isinstance(record, dict) and
            record.get("release_sequence") == int(plan["release_id"].rsplit("-seq-", 1)[1]) and
            record.get("version") == plan["release_id"].removeprefix("clientflow-").rsplit("-seq-", 1)[0] and
            isinstance(record.get("manifest_sha256"), str) and
            txn._SHA256_RE.fullmatch(record["manifest_sha256"]) and
            isinstance(record.get("bundle_sha256"), str) and
            txn._SHA256_RE.fullmatch(record["bundle_sha256"]),
            "Invalid retirement record")
    return deepcopy(plan)


def _trusted(path, *, owner, directory=False, private=False):
    meta = path.lstat()
    require((stat.S_ISDIR(meta.st_mode) if directory else stat.S_ISREG(meta.st_mode))
            and meta.st_uid == owner and not meta.st_mode & (0o077 if private else 0o022),
            "Untrusted retention filesystem entry")
    return meta


@contextmanager
def _exclusive_existing(layout):
    owner = os.geteuid()
    require(layout.root != Path("/") or owner == 0, "Retention requires root")
    for path in (layout.install_root, layout.releases, layout.state_root):
        _trusted(path, owner=owner, directory=True, private=path == layout.state_root)
    fd = os.open(layout.lock_file, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        meta = os.fstat(fd)
        require(stat.S_ISREG(meta.st_mode) and meta.st_uid == owner and not meta.st_mode & 0o077,
                "Untrusted transaction lock")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        current = layout.lock_file.lstat()
        require((meta.st_dev, meta.st_ino) == (current.st_dev, current.st_ino),
                "Transaction lock replaced")
        _trusted(layout.state_file, owner=owner, private=True)
        yield owner
    finally:
        os.close(fd)


def _identity(meta):
    return [meta.st_dev, meta.st_ino]


def _no_mounts_below(path):
    # st_dev alone cannot detect same-device bind mounts. Linux mountinfo
    # escapes whitespace and backslashes as octal sequences.
    path = path.resolve(strict=True)
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        fields = line.split()
        require(len(fields) >= 6, "Invalid mount table")
        mount = Path(re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), fields[4]))
        require(mount != path and path not in mount.parents, "Mounted release subtree")


def _tree(path, *, owner, device, allow_partial=False):
    root = _trusted(path, owner=owner, directory=True)
    require(root.st_dev == device, "Release crosses filesystem")
    _no_mounts_below(path)
    count = 0
    def walk_error(exc):
        raise txn.TransactionError("Release subtree could not be inspected") from exc
    for parent, directories, files in os.walk(path, followlinks=False, onerror=walk_error):
        for name in directories + files:
            meta = (Path(parent) / name).lstat()
            count += 1
            require(count <= 250000 and meta.st_uid == owner and meta.st_dev == device and
                    not meta.st_mode & 0o022 and
                    (stat.S_ISDIR(meta.st_mode) or stat.S_ISREG(meta.st_mode)) and
                    (not stat.S_ISREG(meta.st_mode) or meta.st_nlink == 1),
                    "Unsafe release subtree")
    require(allow_partial or count > 0, "Empty release tree")
    return root


def _manifest(path, record, rid, *, owner):
    _trusted(path / "release-manifest.json", owner=owner)
    manifest = load_secure_json(path / "release-manifest.json", forbidden_mode_bits=0o022)
    require(manifest.get("release_id") == rid and manifest.get("version") == record.get("version") and
            manifest.get("release_sequence") == record.get("release_sequence") and
            txn._manifest_digest(manifest) == record.get("manifest_sha256"),
            "Release manifest differs from journal")
    txn._assert_record_provenance(record, txn._manifest_provenance(
        manifest, bundle_size=record.get("bundle_size"), bundle_sha256=record.get("bundle_sha256")))
    return manifest


def _coordinator(layout, plan):
    root = layout.path("/var/lib/clientflow/install-coordinator")
    require(install_coordinator.snapshot(root=root) == {
        "schema_version": 1, "owner": "update_clientflow", "operation_id": plan["operation_id"]},
        "Exact retention installation claim required")


def _state(layout, plan, *, owner):
    _coordinator(layout, plan)
    state = _quiescent_state(layout, owner=owner)
    require(all(state.get(key) == plan[key] for key in
                ("active_release_id", "previous_release_id", "highest_release_sequence")),
            "Retention plan differs from local release state")
    return state


def _quiescent_state(layout, *, owner):
    state = txn.load_state(layout)
    active, previous = state.get("active_release_id"), state.get("previous_release_id")
    require(isinstance(active, str) and isinstance(previous, str) and active != previous
            and active == txn._read_active_release_id(layout) and
            state.get("staged_release_id") is None and state.get("activation_intent") is None and
            state.get("rollback_reports", {}) == {}, "Release state is not quiescent")
    controller_path = layout.path("/var/lib/clientflow/update-controller/state.json")
    _trusted(controller_path, owner=owner, private=True)
    controller = load_secure_json(controller_path, max_bytes=1024 * 1024)
    require(controller.get("schema_version") == 1 and controller.get("phase") == "idle"
            and controller.get("deployment") is None and controller.get("previous_release_id") is None
            and controller.get("reboot_boundary") is None,
            "Update controller is not idle")
    installed = state["installed"]
    require(len(installed) <= 128 and all(isinstance(row, dict) for row in installed.values()),
            "Invalid installed inventory")
    for name in installed:
        txn._validate_release_id(name)
    for rid in (active, previous):
        require(rid in installed, "Protected release missing from journal")
        path = layout.releases / rid
        _trusted(path, owner=owner, directory=True)
        manifest = _manifest(path, installed[rid], rid, owner=owner)
        txn._validate_prepared_release_tree(path, manifest)
    return state


def _bounded_source_tree(path):
    # The existing transaction digest excludes generated runtime directories.
    # Bound its source reads independently of the size of prepared runtime.
    count = total = 0
    for parent, directories, files in os.walk(path, followlinks=False):
        relative = Path(parent).relative_to(path)
        if relative == Path("."):
            directories[:] = [name for name in directories
                              if name not in {"runtime", "runtime-python", ".python-extract"}]
            files = [name for name in files
                     if name not in {"release-ready.json", "release-manifest.json"}]
        count += len(directories) + len(files)
        require(count <= MAX_PAYLOAD_FILES, "Source tree exceeds entry limit")
        for name in files:
            meta = (Path(parent) / name).lstat()
            total += meta.st_size
            require(meta.st_size <= MAX_MEMBER_BYTES and total <= MAX_PAYLOAD_BYTES,
                    "Source tree exceeds byte limit")
    return txn._source_tree_digest(path)


def verify_local_source_evidence(plan, archive_rows, *, layout=txn.Layout()):
    return _verify_local_evidence(plan, archive_rows, layout=layout, require_runtime=False)


def verify_local_retention_evidence(plan, archive_rows, *, layout=txn.Layout()):
    """Strict preflight: source evidence and original preparation seals.

    No legacy seal backfill, no trust in observed runtime hashes alone.
    Authentication and execution are still separate protocol gates.
    """
    return _verify_local_evidence(plan, archive_rows, layout=layout, require_runtime=True)


def _verify_local_evidence(plan, archive_rows, *, layout, require_runtime):
    """Read-only comparison with independently obtained archive observations.

    The caller must authenticate archive evidence independently. This helper
    neither authenticates the evidence nor proves generated runtime bytes,
    grants execution authority, or changes the journal or release store.
    """
    plan = validate_plan(plan)
    with _exclusive_existing(layout) as owner:
        state = _state(layout, plan, owner=owner)
        return _verify_locked(plan, archive_rows, layout=layout, owner=owner, state=state,
                              require_runtime=require_runtime)


def _system_runtime_sources(layout):
    """Canonical generation paths, under the caller's release lock.

    No writes or service operations. A partial or unknown generation is a
    blocker, not evidence that any original release may be deleted.
    """
    selected, _ = txn._read_stable_system_dropin(layout)
    root = layout.stable_support_root / "system-runtime"
    parent = layout.root
    for component in root.relative_to(layout.root).parts:
        parent = parent / component
        try:
            txn._trusted_system_runtime_directory(parent)
        except FileNotFoundError:
            require(selected is None, "Selected System runtime is missing")
            return selected, []
    entries = []
    for entry in root.iterdir():
        require(len(entries) < txn._STABLE_SYSTEM_RUNTIME_LIMIT,
                "Unresolved System runtime inventory")
        entries.append(entry)
    names = {entry.name for entry in entries}
    require(selected is None or selected in names, "Selected System runtime is missing")
    for entry in entries:
        require(not entry.name.startswith("."), "Unresolved System runtime operation")
        txn._validate_release_id(entry.name)
        txn._trusted_system_runtime_directory(entry, sealed=True)
    return selected, sorted(entries, key=lambda entry: entry.name)


def _assert_runtime_source_unpinned(layout, release_id):
    """Preserve every source of an independent System generation."""
    _, entries = _system_runtime_sources(layout)
    require(release_id not in {entry.name for entry in entries},
            "Release is an independent System runtime source")
    # Validate other generations as well; malformed receipts cannot silently
    # hide a dependency. This is bounded by the existing two-generation limit.
    for entry in entries:
        receipt = txn._stable_system_runtime_receipt(entry)
        require(receipt["release_id"] == entry.name, "System runtime identity differs")


def _verify_locked(plan, archive_rows, *, layout, owner, state, require_runtime):
    _assert_runtime_source_unpinned(layout, plan["release_id"])
    required = {plan["active_release_id"], plan["previous_release_id"], plan["release_id"]}
    require(isinstance(archive_rows, list) and len(archive_rows) == len(required),
            "Exact archive evidence required")
    evidence = {}
    for row in archive_rows:
        require(isinstance(row, dict) and isinstance(row.get("snapshot"), dict),
                "Invalid archive evidence")
        rid = row["snapshot"].get("target_release_id")
        require(isinstance(rid, str) and rid in required and rid not in evidence
                and row.get("downloaded_bytes_verified") is True
                and all(isinstance(row.get(key), str) and txn._SHA256_RE.fullmatch(row[key])
                        for key in ("manifest_sha256", "source_tree_sha256")),
                "Invalid archive evidence")
        evidence[rid] = row
    require(state.get("retention_intent") is None and
            state["installed"].get(plan["release_id"]) == plan["record"],
            "Local retirement state differs")
    require(set(os.listdir(layout.releases)) == set(state["installed"]),
            "Unrecognized release inventory")
    observed = []
    device = layout.releases.lstat().st_dev
    for rid in sorted(required):
        record = state["installed"][rid]
        row = evidence[rid]
        snapshot = {"target_release_id": rid, "target_version": record["version"],
                    "target_release_sequence": record["release_sequence"],
                    **{key: record.get(key) for key in (
                        "bundle_sha256", "bundle_size", "release_approval_reference",
                        "release_candidate_sha256", "source_commit")}}
        require(row["snapshot"] == snapshot and row["manifest_sha256"] == record["manifest_sha256"],
                "Archive evidence differs from release journal")
        path = layout.releases / rid
        _tree(path, owner=owner, device=device)
        manifest = _manifest(path, record, rid, owner=owner)
        txn._validate_prepared_release_tree(path, manifest)
        require(not (path / ".python-extract").exists() and not (path / "runtime-python").exists(),
                "Unexpected generated runtime staging directory")
        actual = _bounded_source_tree(path)
        require(actual == row["source_tree_sha256"], "Local source payload differs from archive")
        observation = {"release_id": rid, "manifest_sha256": row["manifest_sha256"],
                       "source_tree_sha256": actual, "bundle_sha256": record["bundle_sha256"]}
        if require_runtime:
            observation["prepared_runtime_sha256"] = txn._verify_prepared_runtime_seal(path, record)
        observed.append(observation)
    return {"schema_version": SCHEMA, "operation_id": plan["operation_id"],
            "verified": observed, "source_payload_matches_archive": True,
            "archive_evidence_authenticated": False,
            "generated_runtime_bytes_verified": require_runtime,
            "runtime_matches_original_preparation_seal": require_runtime,
            "independent_runtime_reconstruction_verified": False,
            "deletion_authorized": False}


def _inventory(state, layout, *, owner, minimum_records=2):
    require(state.get("retention_intent") is None, "Pending retention requires recovery")
    installed = state["installed"]
    require(minimum_records in (1,2) and minimum_records <= len(installed) <= 128 and set(os.listdir(layout.releases)) == set(installed),
            "Unrecognized release inventory")
    records = []
    sequences = set()
    for rid, record in sorted(installed.items()):
        path = layout.releases / rid
        _trusted(path, owner=owner, directory=True)
        _manifest(path, record, rid, owner=owner)
        seq = record.get("release_sequence")
        require(type(seq) is int and 0 < seq <= 2147483647 and seq not in sequences
                and rid == f"clientflow-{record.get('version')}-seq-{seq}",
                "Ambiguous local release inventory")
        sequences.add(seq)
        records.append({"target_release_id": rid, "target_version": record["version"],
                        "target_release_sequence": seq,
                        **{key: record[key] for key in ("bundle_sha256", "bundle_size",
                            "release_approval_reference", "release_candidate_sha256",
                            "source_commit", "manifest_sha256")}})
    require(type(state.get("highest_release_sequence")) is int
            and max(sequences) == state["highest_release_sequence"],
            "Local high-water differs from inventory")
    return {"active_release_id": state["active_release_id"],
            "previous_release_id": state["previous_release_id"],
            "highest_release_sequence": state["highest_release_sequence"], "records": records}


@contextmanager
def _survey_lock(path, owner):
    _trusted(path.parent,owner=owner,directory=True,private=True)
    fd=os.open(path,os.O_RDWR|os.O_NOFOLLOW|os.O_CLOEXEC)
    try:
        meta=os.fstat(fd)
        require(stat.S_ISREG(meta.st_mode) and meta.st_uid==owner and not meta.st_mode&0o077,
                "Untrusted survey lock")
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        current=path.lstat()
        require((meta.st_dev,meta.st_ino)==(current.st_dev,current.st_ino),"Survey lock replaced")
        yield
    finally:
        os.close(fd)


def rotation_inventory(*,layout=txn.Layout()):
    """Bounded local evidence, without creating locks, rewriting or deleting.

    A root report must still be collected by a trusted operator and reconciled
    with server history. It proves neither archive integrity nor deletion authority.
    """
    owner=os.geteuid()
    require(layout.root!=Path("/") or owner==0,"Rotation inventory requires root")
    controller_root=layout.path("/var/lib/clientflow/update-controller")
    coord=layout.path("/var/lib/clientflow/install-coordinator")
    with _survey_lock(controller_root/"controller.lock",owner), _survey_lock(coord/"coordinate.lock",owner), _exclusive_existing(layout):
        require(install_coordinator._load(coord) is None,"Installation coordination is not idle")
        from .managed_rollback_preparation import has_pending
        require(not has_pending(layout),"Rollback preparation blocks rotation survey")
        state=txn.load_state(layout)
        active,previous=state.get("active_release_id"),state.get("previous_release_id")
        require(isinstance(active,str) and active==txn._read_active_release_id(layout)
                and active in state["installed"]
                and (previous is None or (isinstance(previous,str) and previous!=active and previous in state["installed"]))
                and state.get("staged_release_id") is None and state.get("activation_intent") is None
                and state.get("retention_intent") is None and state.get("rollback_reports",{})=={},
                "Release state is not quiescent")
        controller_path=controller_root/"state.json"
        _trusted(controller_path,owner=owner,private=True)
        controller=load_secure_json(controller_path,max_bytes=1024*1024)
        require(controller.get("schema_version")==1 and controller.get("phase")=="idle"
                and controller.get("deployment") is None and controller.get("previous_release_id") is None
                and controller.get("reboot_boundary") is None,"Update controller is not idle")
        identity_path=layout.path("/etc/clientflow/identity.json")
        _trusted(identity_path,owner=owner,private=True)
        client_id=txn._definition_client_id(layout,None)
        for rid in (active,previous):
            if rid is not None:
                root=layout.releases/rid
                manifest=_manifest(root,state["installed"][rid],rid,owner=owner)
                txn._validate_prepared_release_tree(root,manifest)
        inventory=_inventory(state,layout,owner=owner,minimum_records=1)
        return {"schema_version":1,"client_id":client_id,"observed_at":datetime.now(timezone.utc).isoformat(),
                "inventory":inventory,"inventory_sha256":_digest(inventory),"deletion_authorized":False}


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=True, allow_nan=False).encode()).hexdigest()


@contextmanager
def _idle_preflight(layout):
    # Same lock order as privileged release operations. Do not claim a
    # durable installation operation merely to perform an advisory review.
    with _exclusive_existing(layout) as owner:
        root = layout.path("/var/lib/clientflow/install-coordinator")
        with install_coordinator._locked(root):
            require(install_coordinator._load(root) is None,
                    "Installation coordinator is occupied")
            state = _quiescent_state(layout, owner=owner)
            yield owner, state


def reconstruct_runtime_reference(bundle, archive_row, *, include_file_inventory=False,
                                  include_relocation_evidence=False, workspace_parent=None):
    """Prepare a separate runtime from exact independently approved bytes.

    The caller must obtain archive_row from authenticated central authority
    or a pinned, independently verified CI reference. Never run installed
    runtime binaries to prove their own integrity. No host release mutation.
    """
    require(isinstance(archive_row, dict) and isinstance(archive_row.get("snapshot"), dict)
            and archive_row.get("downloaded_bytes_verified") is True
            and all(isinstance(archive_row.get(key), str) and txn._SHA256_RE.fullmatch(archive_row[key])
                    for key in ("manifest_sha256", "source_tree_sha256")),
            "Missing independent reconstruction reference")
    snap = archive_row["snapshot"]
    rid = snap.get("target_release_id")
    require(isinstance(rid, str), "Invalid reconstruction release identity")
    txn._validate_release_id(rid)
    manifest, payload, size, bundle_sha256, handle = txn.open_verified_bundle(
        Path(bundle), require_deployable=True, required_install_mode=txn.INSTALL_MODE_UPDATE)
    with handle:
        require(size == snap.get("bundle_size") and bundle_sha256 == snap.get("bundle_sha256")
                and manifest.get("release_id") == rid
                and manifest.get("version") == snap.get("target_version")
                and manifest.get("release_sequence") == snap.get("target_release_sequence")
                and txn._manifest_digest(manifest) == archive_row["manifest_sha256"]
                and txn._manifest_provenance(manifest, bundle_size=size, bundle_sha256=bundle_sha256) ==
                    {key: snap.get(key) for key in ("bundle_size", "bundle_sha256",
                        "release_approval_reference", "release_candidate_sha256", "source_commit")},
                "Reconstruction bundle differs from approved archive")
        with tempfile.TemporaryDirectory(prefix="cfr-", dir=workspace_parent) as work:
            root = txn.extract_verified_payload(payload, Path(work) / "payload",
                                                expected_root=manifest["payload"]["root"])
            payload.assert_unchanged()
            _tree(root, owner=os.geteuid(), device=root.lstat().st_dev)
            require(_bounded_source_tree(root) == archive_row["source_tree_sha256"],
                    "Reconstruction source differs from approved archive")
            txn._validate_release_tree(root, manifest)
            txn.prepare_runtime(root, manifest)
            txn._validate_prepared_release_tree(root, manifest)
            require(_bounded_source_tree(root) == archive_row["source_tree_sha256"],
                    "Runtime preparation modified source payload")
            txn._make_immutable(root)
            digest = txn._prepared_runtime_digest(root)
            result = {"release_id": rid, "bundle_sha256": bundle_sha256,
                      "manifest_sha256": archive_row["manifest_sha256"],
                      "source_tree_sha256": archive_row["source_tree_sha256"],
                      "reconstructed_runtime_sha256": digest}
            if include_relocation_evidence:
                from .runtime_record_evidence import relocation_evidence
                result["relocation"] = relocation_evidence(root, manifest,
                    original_python=root / "runtime/bin/python")
            if include_file_inventory:
                # For isolated CI diagnostics only; never transmit this list
                # from the ordinary updater or relax an exact hash comparison.
                runtime = root / "runtime"
                files = {}
                for path in sorted(runtime.rglob("*")):
                    info = path.lstat()
                    relative = path.relative_to(runtime).as_posix()
                    files[relative] = {"mode": stat.S_IMODE(info.st_mode),
                        "type": "directory" if stat.S_ISDIR(info.st_mode) else "file"}
                    if stat.S_ISREG(info.st_mode):
                        file_size, file_hash = txn.sha256_file(path)
                        files[relative].update(size=file_size, sha256=file_hash)
                result["files"] = files
            return result


def compare_reconstructed_runtimes(first, second):
    require(all(first.get(key) == second.get(key) for key in (
        "release_id", "bundle_sha256", "manifest_sha256", "source_tree_sha256")),
        "Reconstruction input identity differs")
    left, right = first["files"], second["files"]
    changed = sorted(name for name in set(left) | set(right) if left.get(name) != right.get(name))
    equal = first["reconstructed_runtime_sha256"] == second["reconstructed_runtime_sha256"]
    require(equal == (not changed), "Runtime digest and file inventory disagree")
    result = {"release_id": first["release_id"], "bundle_sha256": first["bundle_sha256"],
            "first_runtime_sha256": first["reconstructed_runtime_sha256"],
            "second_runtime_sha256": second["reconstructed_runtime_sha256"],
            "byte_identical_in_two_preparations": equal,
            "different_entry_count": len(changed), "different_entries": changed[:100],
            "deletion_authorized": False}
    if "relocation" in first or "relocation" in second:
        left_proof, right_proof = first.get("relocation"), second.get("relocation")
        require(isinstance(left_proof, dict) and isinstance(right_proof, dict)
                and left_proof["pre_relocation_hashes_verified"] is True
                and right_proof["pre_relocation_hashes_verified"] is True
                and left_proof["schema"] == right_proof["schema"]
                and left_proof["record_path"] == right_proof["record_path"],
                "Fresh reconstruction relocation evidence incomplete")
        result["relocation_equivalent"] = (
            left_proof["relocated_runtime_sha256"] == right_proof["relocated_runtime_sha256"]
            and set(changed) <= {left_proof["record_path"]})
        result["relocated_runtime_sha256"] = left_proof["relocated_runtime_sha256"]
        result["pre_relocation_hashes_verified"] = True
        result["normalized_script_rows"] = left_proof["normalized_script_rows"]
    return result


def run_retention_preflight(transport, *, client_id, credential_id, layout=txn.Layout(),
                            legacy_bundles=None, _include_context=False):
    """On-demand end-to-end observation, not an execution protocol.

    Never hold local locks across HTTPS. Recheck the complete inventory and
    original journal after the response. A missing original preparation
    seal is reported, not manufactured or repaired. No reservation, claim,
    release mutation, or automatic scheduler is created by this function.
    """
    with _idle_preflight(layout) as (owner, state):
        inventory = _inventory(state, layout, owner=owner)
        journal_sha256 = _digest(state)
    token = transport.issue_access_token()
    response = transport.review_local_retention(token, deepcopy(inventory))
    require(isinstance(response, dict) and response.get("mode") == "read_only_local_retention_preflight"
            and response.get("reservation_created") is False
            and response.get("deletion_authorized") is False,
            "Retention response is not read-only")
    review, archive = response.get("review"), response.get("archive_reference")
    require(isinstance(review, dict) and isinstance(archive, dict)
            and review.get("client_id") == client_id and review.get("credential_id") == credential_id
            and review.get("inventory_sha256") == _digest(inventory)
            and review.get("central_dependencies_reviewed") is True
            and review.get("deletion_authorized") is False
            and archive.get("mode") == "reviewed_archive_reference"
            and archive.get("repository") == "kulvib/display-planiq"
            and archive.get("registry_sha256") == review.get("registry_sha256")
            and isinstance(archive.get("reference_sha256"), str)
            and txn._SHA256_RE.fullmatch(archive["reference_sha256"])
            and archive.get("live_archive_availability_verified") is False
            and archive.get("deletion_authorized") is False,
            "Retention preflight identity or evidence differs")
    rid = response.get("retire_release_id")
    protected = {inventory["active_release_id"], inventory["previous_release_id"]}
    candidates = review.get("review_candidates")
    require(isinstance(rid, str) and isinstance(candidates, list)
            and bool(candidates) and all(isinstance(row, dict) and
                isinstance(row.get("release_id"), str) for row in candidates)
            and rid in {row["release_id"] for row in candidates}
            and isinstance(review.get("protected_release_ids"), list)
            and set(review["protected_release_ids"]) == protected and rid not in protected,
            "Retention candidate or protected releases differ")
    runtime_reference = archive.get("runtime_reference")
    require(isinstance(runtime_reference, dict)
            and runtime_reference.get("comparison_schema") == "clientflow-relocated-record-v1"
            and runtime_reference.get("archive_reference_sha256") == archive["reference_sha256"]
            and runtime_reference.get("registry_sha256") == archive["registry_sha256"]
            and isinstance(runtime_reference.get("reference_sha256"), str)
            and txn._SHA256_RE.fullmatch(runtime_reference["reference_sha256"])
            and runtime_reference.get("historical_client_runtime_verified") is False
            and runtime_reference.get("deletion_authorized") is False,
            "Runtime reference identity differs")
    runtime_rows = runtime_reference.get("verified")
    require(isinstance(runtime_rows, list) and len(runtime_rows) == 3, "Exact runtime reference required")
    runtime_by_id = {}
    for row in runtime_rows:
        require(isinstance(row, dict) and isinstance(row.get("release_id"), str)
                and row["release_id"] in protected | {rid} and row["release_id"] not in runtime_by_id
                and isinstance(row.get("relocated_runtime_sha256"), str)
                and txn._SHA256_RE.fullmatch(row["relocated_runtime_sha256"])
                and row.get("pre_relocation_hashes_verified") is True,
                "Malformed runtime reference")
        runtime_by_id[row["release_id"]] = row
    reconstructed = {}
    if legacy_bundles:
        require(isinstance(legacy_bundles, dict) and set(legacy_bundles) <= protected | {rid},
                "Reconstruction bundle is outside the reviewed release set")
        rows = archive.get("verified")
        require(isinstance(rows, list) and len(rows) == 3, "Exact archive reference required")
        observed = {row["target_release_id"]: row for row in inventory["records"]}
        references = {}
        for row in rows:
            require(isinstance(row, dict) and isinstance(row.get("snapshot"), dict),
                    "Malformed reconstruction reference")
            release_id = row["snapshot"].get("target_release_id")
            require(isinstance(release_id, str) and release_id in protected | {rid}
                    and release_id not in references
                    and row["snapshot"] == {key: value for key, value in observed[release_id].items()
                                            if key != "manifest_sha256"}
                    and row.get("manifest_sha256") == observed[release_id]["manifest_sha256"],
                    "Reconstruction reference differs from observed inventory")
            references[release_id] = row
        # The approved executable is only run from newly extracted verified
        # bytes, outside both local locks, and never installed on the host.
        for release_id, bundle in sorted(legacy_bundles.items()):
            reconstructed[release_id] = reconstruct_runtime_reference(bundle, references[release_id],
                                                                       include_relocation_evidence=True)
    with _idle_preflight(layout) as (owner, state):
        require(_digest(state) == journal_sha256 and _inventory(state, layout, owner=owner) == inventory,
                "Local release state changed during retention preflight")
        require(rid in state["installed"], "Retention candidate missing")
        plan = validate_plan({"schema_version": SCHEMA, "operation_id": str(uuid.uuid4()),
            "release_id": rid, "record": deepcopy(state["installed"][rid]),
            **{key: inventory[key] for key in ("active_release_id", "previous_release_id",
                                              "highest_release_sequence")}})
        # Verify source bytes first; then verify every available original seal
        # and explicitly distinguish a missing seal from a failed comparison.
        proof = _verify_locked(plan, archive.get("verified"), layout=layout, owner=owner,
                               state=state, require_runtime=False)
        missing = []
        comparisons = []
        observations = []
        from .runtime_record_evidence import relocation_evidence
        for row in proof["verified"]:
            release_id = row["release_id"]
            record = state["installed"][release_id]
            if "prepared_runtime_sha256" not in record:
                missing.append(release_id)
            else:
                row["prepared_runtime_sha256"] = txn._verify_prepared_runtime_seal(
                    layout.releases / release_id, record)
            manifest = _manifest(layout.releases / release_id, record, release_id, owner=owner)
            observed = relocation_evidence(layout.releases / release_id, manifest)
            expected = runtime_by_id[release_id]
            require(all(row[key] == expected.get(key) for key in ("bundle_sha256", "manifest_sha256",
                    "source_tree_sha256"))
                    and all(observed[key] == expected.get(key) for key in ("record_path",
                        "relocated_runtime_sha256", "normalized_script_rows"))
                    and observed["schema"] == runtime_reference["comparison_schema"]
                    and observed["pre_relocation_hashes_verified"] is False,
                    "Installed runtime differs from independent runtime reference")
            if release_id not in missing:
                require(row["prepared_runtime_sha256"] == observed["original_runtime_sha256"],
                        "Original preparation seal differs from observed runtime")
            observations.append({"release_id": release_id,
                **{key: row[key] for key in ("bundle_sha256", "manifest_sha256", "source_tree_sha256")},
                **{key: observed[key] for key in ("record_path", "relocated_runtime_sha256",
                                                   "normalized_script_rows")},
                "observed_runtime_sha256": observed["original_runtime_sha256"],
                "observed_record_sha256": observed["original_record_sha256"],
                "original_preparation_seal_verified": release_id not in missing,
                "historical_pre_relocation_hashes_verified": False})
            if release_id in reconstructed:
                reference = reconstructed[release_id]
                actual = observed["original_runtime_sha256"]
                require(reference["relocation"]["relocated_runtime_sha256"] == expected["relocated_runtime_sha256"],
                        "Local independent reconstruction differs from reviewed reference")
                comparisons.append({**reference, "observed_runtime_sha256": actual,
                    "byte_identical_to_reconstruction": actual == reference["reconstructed_runtime_sha256"],
                    "observed_relocation": observed,
                    "relocation_equivalent_to_reconstruction": (
                        observed["relocated_runtime_sha256"] ==
                        reference["relocation"]["relocated_runtime_sha256"]),
                    "historical_pre_relocation_hashes_verified": False})
        proof["generated_runtime_bytes_verified"] = not missing
        proof["runtime_matches_original_preparation_seal"] = not missing
        result = {"mode": "read_only_local_retention_preflight_result",
                "client_id": client_id, "inventory_sha256": _digest(inventory),
                "reference_sha256": archive["reference_sha256"], "retire_release_id": rid,
                "protected_release_ids": sorted(protected), "verified": proof["verified"],
                "source_payload_matches_archive": True,
                "runtime_matches_original_preparation_seal": not missing,
                "missing_preparation_seal_release_ids": sorted(missing),
                "reconstruction_comparisons": comparisons,
                "runtime_reference_sha256": runtime_reference["reference_sha256"],
                "runtime_observations": observations,
                "relocated_runtime_matches_independent_reference": True,
                "historical_pre_relocation_hashes_verified": False,
                "original_seal_backfilled": False,
                "live_archive_availability_verified": False,
                "reservation_created": False, "deletion_authorized": False}
        if _include_context:
            # Internal root-only orchestration input, never a grant.
            result["operation_context"] = {"inventory": inventory, "plan": plan,
                "archive": deepcopy(archive), "journal_sha256": journal_sha256,
                "execution_enabled": response.get("execution_enabled") is True}
        return result


def verify_reserved_retention_evidence(plan, archive, reservation, *, layout=txn.Layout()):
    """Build the exact operation-bound v2 report under the durable claim.

    The caller must authenticate the reservation and central reference.
    Nothing here grants deletion, writes a seal, or changes the journal.
    """
    plan = validate_plan(plan)
    with _exclusive_existing(layout) as owner:
        state = _state(layout, plan, owner=owner)
        return _reserved_evidence_locked(plan, archive, reservation, layout=layout, owner=owner, state=state)


def _reserved_evidence_locked(plan, archive, reservation, *, layout, owner, state):
    _assert_runtime_source_unpinned(layout, plan["release_id"])
    require(isinstance(reservation, dict) and set(reservation) ==
            {"reservation", "reservation_sha256", "state", "deletion_authorized"}
            and reservation["state"] == "reserved" and reservation["deletion_authorized"] is False
            and isinstance(reservation["reservation"], dict)
            and reservation["reservation_sha256"] == _digest(reservation["reservation"]),
            "Retention reservation binding differs")
    doc = reservation["reservation"]
    require(doc.get("operation_id") == plan["operation_id"]
            and doc.get("retire_release_ids") == [plan["release_id"]]
            and doc.get("deletion_authorized") is False
            and isinstance(archive, dict)
            and archive.get("mode") == "reviewed_archive_reference"
            and archive.get("repository") == "kulvib/display-planiq"
            and archive.get("registry_sha256") == doc.get("registry_sha256")
            and archive.get("reference_sha256") == doc.get("archive_reference_sha256")
            and archive.get("deletion_authorized") is False,
            "Reserved archive reference differs")
    runtime = archive.get("runtime_reference")
    require(isinstance(runtime, dict) and runtime.get("comparison_schema") == "clientflow-relocated-record-v1"
            and runtime.get("reference_sha256") == doc.get("runtime_reference_sha256")
            and runtime.get("archive_reference_sha256") == archive["reference_sha256"]
            and runtime.get("registry_sha256") == archive["registry_sha256"]
            and runtime.get("historical_client_runtime_verified") is False
            and runtime.get("deletion_authorized") is False,
            "Reserved runtime reference differs")
    required = {plan["active_release_id"], plan["previous_release_id"], plan["release_id"]}
    rows = runtime.get("verified")
    require(isinstance(rows, list) and len(rows) == len(required), "Exact reserved runtime reference required")
    by_id = {}
    for row in rows:
        require(isinstance(row, dict) and isinstance(row.get("release_id"), str)
                and row["release_id"] in required and row["release_id"] not in by_id
                and row.get("pre_relocation_hashes_verified") is True,
                "Malformed reserved runtime reference")
        by_id[row["release_id"]] = row
    intent = state.get("retention_intent")
    if intent is not None:
        # A crash before rename may leave a prepared intent. Exact plan and
        # source inode are required; never pretend a quarantined tree is live.
        source = layout.releases / plan["release_id"]
        require(isinstance(intent, dict) and intent.get("phase") == "prepared"
                and intent.get("plan") == plan and source.is_dir()
                and not (layout.releases / (".retire-" + plan["operation_id"])).exists()
                and _identity(source.lstat()) == intent.get("inode"),
                "Retention already crossed local rename boundary")
        state = deepcopy(state)
        state["retention_intent"] = None
    inventory = _inventory(state, layout, owner=owner)
    require(inventory == doc.get("before") and _digest(inventory) == doc.get("before_sha256"),
            "Reserved local inventory differs")
    proof = _verify_locked(plan, archive.get("verified"), layout=layout, owner=owner,
                           state=state, require_runtime=False)
    from .runtime_record_evidence import relocation_evidence
    observations = []
    for row in proof["verified"]:
        rid = row["release_id"]
        record = state["installed"][rid]
        root = layout.releases / rid
        expected = by_id[rid]
        manifest = _manifest(root, record, rid, owner=owner)
        observed = relocation_evidence(root, manifest)
        require(all(row[key] == expected.get(key) for key in (
            "bundle_sha256", "manifest_sha256", "source_tree_sha256"))
            and all(observed[key] == expected.get(key) for key in (
                "record_path", "relocated_runtime_sha256", "normalized_script_rows"))
            and observed["schema"] == runtime["comparison_schema"]
            and observed["pre_relocation_hashes_verified"] is False,
            "Reserved runtime differs from independent reference")
        sealed = "prepared_runtime_sha256" in record
        if sealed:
            require(txn._verify_prepared_runtime_seal(root, record) == observed["original_runtime_sha256"],
                    "Reserved original preparation seal differs")
        observations.append({**row, **{key: observed[key] for key in (
            "record_path", "relocated_runtime_sha256", "normalized_script_rows")},
            "observed_runtime_sha256": observed["original_runtime_sha256"],
            "observed_record_sha256": observed["original_record_sha256"],
            "journal_record_sha256": _digest(record),
            "original_preparation_seal_verified": sealed,
            "historical_pre_relocation_hashes_verified": False})
    return {"schema_version": 2, "operation_id": plan["operation_id"],
            "reservation_sha256": reservation["reservation_sha256"],
            "inventory_sha256": doc["before_sha256"],
            "archive_reference_sha256": archive["reference_sha256"],
            "runtime_reference_sha256": runtime["reference_sha256"],
            "comparison_schema": runtime["comparison_schema"], "verified": observations,
            "source_payload_matches_archive": True,
            "relocated_runtime_matches_independent_reference": True,
            "historical_pre_relocation_hashes_verified": False, "deletion_authorized": False}


def retire_local_release(plan, *, layout=txn.Layout(), verify_authority, checkpoint=lambda _: None,
                         before_rename=None):
    """Retire exactly one reviewed record with a durable intent and receipt.

    Caller owns and later releases the coordinator. On failure it must retain
    ownership until reconciled. The function does not grant central authority,
    change active/previous, prune rollback receipts, or lower high-water.
    """
    plan = validate_plan(plan)
    require(callable(verify_authority), "Authenticated retention review required")
    require(shutil.rmtree.avoids_symlink_attacks, "Safe directory removal unavailable")
    rid = plan["release_id"]
    quarantine_name = ".retire-" + plan["operation_id"]
    with _exclusive_existing(layout) as owner:
        state = _state(layout, plan, owner=owner)
        source = layout.releases / rid
        quarantine = layout.releases / quarantine_name
        device = layout.releases.lstat().st_dev
        intent = state.get("retention_intent")
        receipt = {"schema_version": SCHEMA, "plan": plan, "status": "retired"}
        def authorize():
            _coordinator(layout, plan)
            require(verify_authority(deepcopy(plan)) is True, "Retention authority not verified")

        def present(path):
            return path.exists() or path.is_symlink()

        def inventory(expected):
            require(set(os.listdir(layout.releases)) == expected, "Unrecognized release inventory")

        if intent is None and state.get("retention_last_completed") == receipt:
            require(rid not in state["installed"] and not present(source) and not present(quarantine),
                    "Completed retirement differs from disk")
            inventory(set(state["installed"]))
            return receipt
        _assert_runtime_source_unpinned(layout, rid)
        authorize()
        if intent is None:
            require(state["installed"].get(rid) == plan["record"], "Retirement record changed")
            inventory(set(state["installed"]))
            _manifest(source, plan["record"], rid, owner=owner)
            root = _tree(source, owner=owner, device=device)
            intent = {"schema_version": SCHEMA, "plan": plan, "inode": _identity(root), "phase": "prepared"}
            state["retention_intent"] = intent
            txn._append_history(state, "retention_prepared", release_id=rid, operation_id=plan["operation_id"])
            txn.save_state(layout, state)
            checkpoint("intent_durable")
        require(isinstance(intent, dict) and set(intent) == {"schema_version", "plan", "inode", "phase"}
                and intent["schema_version"] == SCHEMA and intent["plan"] == plan and
                intent["phase"] in {"prepared", "detached"},
                "Retention intent differs from requested plan")
        if intent["phase"] == "prepared":
            require(state["installed"].get(rid) == plan["record"], "Retirement journal record changed")
            require(present(source) != present(quarantine), "Ambiguous retirement location")
            location = source if present(source) else quarantine
            inventory((set(state["installed"]) - {rid}) | {location.name})
            require(_identity(_tree(location, owner=owner, device=device)) == intent["inode"],
                    "Retirement inode changed")
            _manifest(location, plan["record"], rid, owner=owner)
            authorize()
            if location == source:
                if before_rename is not None:
                    # Caller must compare fresh proof with the committed
                    # fence under this same exclusive transaction lock.
                    require(before_rename(state, owner) is True,
                            "Retention final integrity check denied")
                os.rename(source, quarantine)
            fsync_directory(layout.releases)
            checkpoint("rename_durable")
            require(not present(source) and _identity(quarantine.lstat()) == intent["inode"],
                    "Retirement rename differs")
            del state["installed"][rid]
            intent["phase"] = "detached"
            txn.save_state(layout, state)
            checkpoint("journal_detached")
        require(rid not in state["installed"] and not present(source), "Retirement source reappeared")
        inventory(set(state["installed"]) | ({quarantine_name} if present(quarantine) else set()))
        authorize()
        if present(quarantine):
            require(_identity(_tree(quarantine, owner=owner, device=device, allow_partial=True)) == intent["inode"],
                    "Retirement quarantine replaced")
            # Root on Ubuntu can unlink immutable-mode files. No chmod of
            # protected releases, no following symlinks, no crossing mounts.
            fd = os.open(layout.releases, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                shutil.rmtree(quarantine_name, dir_fd=fd)
                os.fsync(fd)
            finally:
                os.close(fd)
        fsync_directory(layout.releases)
        checkpoint("quarantine_removed")
        inventory(set(state["installed"]))
        state["retention_intent"] = None
        state["retention_last_completed"] = receipt
        txn._append_history(state, "retention_completed", release_id=rid, operation_id=plan["operation_id"])
        txn.save_state(layout, state)
        checkpoint("receipt_durable")
        return receipt
