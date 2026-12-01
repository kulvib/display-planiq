"""Synthetic real filesystem/lock proof; no physical client or live deletion."""
from copy import deepcopy
import uuid
import pytest

from test_clientflow_local_release_inventory_140 import setup, write, ACTIVE, PREVIOUS, OLDER
from clientflow_release import transaction as txn, install_coordinator
from clientflow_release.local_retention import (
    retire_local_release, verify_local_source_evidence, verify_local_retention_evidence,
    run_retention_preflight, reconstruct_runtime_reference, compare_reconstructed_runtimes,
    verify_reserved_retention_evidence,
)


def fixture(tmp_path, monkeypatch):
    layout, state = setup(tmp_path)
    for rid, record in state["installed"].items():
        manifest = {"release_id": rid, "version": record["version"],
                    "release_sequence": record["release_sequence"],
                    "release_approval": {"reference": "fixture-only", "candidate_sha256": "b"*64},
                    "source": {"commit": "c"*40}}
        path = layout.releases / rid / "release-manifest.json"
        path.unlink()
        write(path, manifest, 0o444)
        record.update(manifest_sha256=txn._manifest_digest(manifest),
                      bundle_size=100, bundle_sha256="a"*64, source_commit="c"*40,
                      release_approval_reference="fixture-only", release_candidate_sha256="b"*64)
    write(layout.state_file, state)
    # Prepared runtime verification is exercised by existing transaction
    # tests; these minimal trees are not Ubuntu runtime packages.
    monkeypatch.setattr(txn, "_validate_prepared_release_tree", lambda *args: None)
    plan = {"schema_version": 1, "operation_id": str(uuid.uuid4()),
            "active_release_id": ACTIVE, "previous_release_id": PREVIOUS,
            "highest_release_sequence": state["highest_release_sequence"],
            "release_id": OLDER, "record": deepcopy(state["installed"][OLDER])}
    root = layout.path("/var/lib/clientflow/install-coordinator")
    install_coordinator.claim(owner="update_clientflow", operation_id=plan["operation_id"], root=root)
    return layout, state, plan


@pytest.mark.parametrize("interrupt", [None, "intent_durable", "rename_durable",
                                      "journal_detached", "quarantine_removed", "receipt_durable"])
def test_retention_restarts_at_every_durable_boundary(tmp_path, monkeypatch, interrupt):
    layout, before, plan = fixture(tmp_path, monkeypatch)
    def checkpoint(stage):
        if stage == interrupt:
            raise InterruptedError(stage)
    if interrupt:
        with pytest.raises(InterruptedError):
            retire_local_release(plan, layout=layout, verify_authority=lambda p: p == plan,
                                 checkpoint=checkpoint)
    if interrupt and interrupt != "receipt_durable":
        with pytest.raises(txn.TransactionError, match="retention"):
            txn.activate_release(ACTIVE, layout=layout, expected_release_approval_reference="fixture-only")
    result = retire_local_release(plan, layout=layout, verify_authority=lambda p: p == plan)
    assert result["status"] == "retired"
    after = txn.load_state(layout)
    assert after["active_release_id"] == ACTIVE and after["previous_release_id"] == PREVIOUS
    assert after["highest_release_sequence"] == before["highest_release_sequence"]
    assert after["installed"] == {k:v for k,v in before["installed"].items() if k != OLDER}
    assert set(p.name for p in layout.releases.iterdir()) == {ACTIVE, PREVIOUS}
    assert after["retention_intent"] is None
    assert after["retention_last_completed"] == result
    assert txn._read_active_release_id(layout) == ACTIVE
    assert retire_local_release(plan, layout=layout, verify_authority=lambda p: False) == result


@pytest.mark.parametrize("change", ["active", "previous", "authority", "stage", "receipt",
                                    "unknown", "symlink", "hardlink", "claim", "highwater"])
def test_retention_denies_unsafe_conditions_before_removal(tmp_path, monkeypatch, change):
    layout, state, plan = fixture(tmp_path, monkeypatch)
    if change in {"active", "previous"}:
        rid = ACTIVE if change == "active" else PREVIOUS
        plan.update(release_id=rid, record=state["installed"][rid])
    elif change == "stage":
        state["staged_release_id"] = OLDER
    elif change == "receipt":
        state["rollback_reports"] = {"unreviewed": {}}
    elif change == "unknown":
        (layout.releases / "unknown").mkdir()
    elif change == "symlink":
        (layout.releases / OLDER / "unexpected").symlink_to(layout.releases / ACTIVE)
    elif change == "hardlink":
        import os
        os.link(layout.releases / ACTIVE / "release-manifest.json",
                layout.releases / OLDER / "unexpected")
    elif change == "claim":
        install_coordinator.release(owner="update_clientflow", operation_id=plan["operation_id"],
                                    root=layout.path("/var/lib/clientflow/install-coordinator"))
    elif change == "highwater":
        plan["highest_release_sequence"] += 1
    write(layout.state_file, state)
    before = layout.state_file.read_bytes()
    with pytest.raises(txn.TransactionError):
        retire_local_release(plan, layout=layout, verify_authority=lambda p: change != "authority")
    assert layout.state_file.read_bytes() == before
    assert all((layout.releases / rid).is_dir() for rid in (ACTIVE, PREVIOUS, OLDER))


def test_interrupted_retirement_rejects_changed_plan_and_revoked_authority(tmp_path, monkeypatch):
    layout, _, plan = fixture(tmp_path, monkeypatch)
    def crash(stage):
        if stage == "rename_durable":
            raise InterruptedError()
    with pytest.raises(InterruptedError):
        retire_local_release(plan, layout=layout, verify_authority=lambda p: True, checkpoint=crash)
    before = layout.state_file.read_bytes()
    with pytest.raises(txn.TransactionError, match="authority"):
        retire_local_release(plan, layout=layout, verify_authority=lambda p: False)
    changed = deepcopy(plan)
    changed["record"]["bundle_sha256"] = "f"*64
    with pytest.raises(txn.TransactionError, match="intent"):
        retire_local_release(changed, layout=layout, verify_authority=lambda p: True)
    assert layout.state_file.read_bytes() == before
    assert (layout.releases / (".retire-" + plan["operation_id"])).is_dir()

def test_archive_source_digest_matches_extracted_tree_and_detects_changes(tmp_path):
    import io
    import tarfile
    from clientflow_release_format.archive import FileRegion, payload_source_tree_sha256
    from clientflow_release.archive import safe_extract_payload

    path = tmp_path / "source.tar"
    with tarfile.open(path, "w") as archive:
        root = tarfile.TarInfo("payload")
        root.type = tarfile.DIRTYPE
        root.mode = 0o755
        archive.addfile(root)
        for name, mode, content in (("sub/executable", 0o755, b"example"), ("plain", 0o644, b"data")):
            item = tarfile.TarInfo("payload/" + name)
            item.mode = mode
            item.size = len(content)
            archive.addfile(item, io.BytesIO(content))
    with path.open("rb") as stream:
        region = FileRegion(stream.fileno(), 0, path.stat().st_size)
        expected = payload_source_tree_sha256(region, expected_root="payload")
        extracted = safe_extract_payload(region, tmp_path / "extracted", expected_root="payload")
    assert txn._source_tree_digest(extracted) == expected
    (extracted / "sub/executable").chmod(0o644)
    assert txn._source_tree_digest(extracted) != expected
    (extracted / "sub/executable").chmod(0o755)
    assert txn._source_tree_digest(extracted) == expected
    (extracted / "plain").write_bytes(b"evil")
    assert txn._source_tree_digest(extracted) != expected


@pytest.mark.parametrize("change", [None, "source", "mode", "extra", "manifest", "snapshot", "missing"])
def test_local_source_proof_is_read_only_and_exact(tmp_path, monkeypatch, change):
    layout, state, plan = fixture(tmp_path, monkeypatch)
    evidence = []
    for rid, record in state["installed"].items():
        source = layout.releases / rid / "source"
        source.write_bytes(b"expected")
        source.chmod(0o555)
        snapshot = {"target_release_id": rid, "target_version": record["version"],
                    "target_release_sequence": record["release_sequence"],
                    **{key: record[key] for key in (
                        "bundle_sha256", "bundle_size", "release_approval_reference",
                        "release_candidate_sha256", "source_commit")}}
        evidence.append({"snapshot": snapshot, "downloaded_bytes_verified": True,
                         "manifest_sha256": record["manifest_sha256"],
                         "source_tree_sha256": txn._source_tree_digest(source.parent)})
    source = layout.releases / PREVIOUS / "source"
    if change == "source":
        source.chmod(0o755)
        source.write_bytes(b"modified")
        source.chmod(0o555)
    elif change == "mode":
        source.chmod(0o444)
    elif change == "extra":
        (source.parent / "extra").write_bytes(b"unexpected")
    elif change == "manifest":
        evidence[0]["manifest_sha256"] = "f"*64
    elif change == "snapshot":
        evidence[0]["snapshot"]["bundle_size"] += 1
    elif change == "missing":
        evidence.pop()
    before = layout.state_file.read_bytes()
    if change:
        with pytest.raises(txn.TransactionError):
            verify_local_source_evidence(plan, evidence, layout=layout)
    else:
        result = verify_local_source_evidence(plan, evidence, layout=layout)
        assert result["source_payload_matches_archive"]
        assert len(result["verified"]) == 3
        assert not any(result[key] for key in ("archive_evidence_authenticated",
            "generated_runtime_bytes_verified", "deletion_authorized"))
    assert layout.state_file.read_bytes() == before
    assert set(p.name for p in layout.releases.iterdir()) == {ACTIVE, PREVIOUS, OLDER}

@pytest.mark.parametrize("change", [None, "legacy", "bytes", "mode", "extra", "symlink"])
def test_strict_local_evidence_requires_original_runtime_seal(tmp_path, monkeypatch, change):
    layout, state, plan = fixture(tmp_path, monkeypatch)
    evidence = []
    for rid, record in state["installed"].items():
        path = layout.releases / rid
        runtime = path / "runtime"
        runtime.mkdir()
        (runtime / "python").write_bytes(b"synthetic prepared runtime")
        (runtime / "python").chmod(0o555)
        runtime.chmod(0o555)
        record["prepared_runtime_sha256"] = txn._prepared_runtime_digest(path)
        snapshot = {"target_release_id": rid, "target_version": record["version"],
                    "target_release_sequence": record["release_sequence"],
                    **{key: record[key] for key in (
                        "bundle_sha256", "bundle_size", "release_approval_reference",
                        "release_candidate_sha256", "source_commit")}}
        evidence.append({"snapshot": snapshot, "downloaded_bytes_verified": True,
                         "manifest_sha256": record["manifest_sha256"],
                         "source_tree_sha256": txn._source_tree_digest(path)})
    runtime = layout.releases / PREVIOUS / "runtime"
    executable = runtime / "python"
    if change == "legacy":
        state["installed"][PREVIOUS].pop("prepared_runtime_sha256")
    elif change == "bytes":
        executable.chmod(0o755)
        executable.write_bytes(b"changed")
        executable.chmod(0o555)
    elif change == "mode":
        executable.chmod(0o444)
    elif change in {"extra", "symlink"}:
        runtime.chmod(0o755)
        if change == "extra":
            (runtime / "extra").write_bytes(b"unexpected")
            (runtime / "extra").chmod(0o444)
        else:
            (runtime / "extra").symlink_to(executable)
        runtime.chmod(0o555)
    plan["record"] = deepcopy(state["installed"][OLDER])
    write(layout.state_file, state)
    before = layout.state_file.read_bytes()
    if change:
        with pytest.raises(txn.TransactionError):
            verify_local_retention_evidence(plan, evidence, layout=layout)
    else:
        result = verify_local_retention_evidence(plan, evidence, layout=layout)
        assert result["generated_runtime_bytes_verified"]
        assert result["runtime_matches_original_preparation_seal"]
        assert not result["independent_runtime_reconstruction_verified"]
        assert not result["deletion_authorized"]
    assert layout.state_file.read_bytes() == before
    assert set(p.name for p in layout.releases.iterdir()) == {ACTIVE, PREVIOUS, OLDER}

@pytest.mark.parametrize("change", [None, "identity", "digest", "journal", "coordinator", "runtime",
                                    "reference_runtime", "reference_scope"])
def test_end_to_end_preflight_never_claims_or_retires(tmp_path, monkeypatch, change):
    from clientflow_release.local_retention import _digest
    layout, state, plan = fixture(tmp_path, monkeypatch)
    root = layout.path("/var/lib/clientflow/install-coordinator")
    install_coordinator.release(owner="update_clientflow", operation_id=plan["operation_id"], root=root)
    archive_rows = []
    runtime_rows = []
    for rid, record in state["installed"].items():
        path = layout.releases / rid
        source = path / "source"
        source.write_bytes(b"fixture")
        source.chmod(0o444)
        snapshot = {"target_release_id": rid, "target_version": record["version"],
                    "target_release_sequence": record["release_sequence"],
                    **{key: record[key] for key in ("bundle_sha256", "bundle_size",
                        "release_approval_reference", "release_candidate_sha256", "source_commit")}}
        archive_rows.append({"snapshot": snapshot, "downloaded_bytes_verified": True,
                             "manifest_sha256": record["manifest_sha256"],
                             "source_tree_sha256": txn._source_tree_digest(path)})
        runtime = path / "runtime"
        runtime.mkdir()
        (runtime / "python").write_bytes(b"prepared")
        (runtime / "python").chmod(0o555)
        runtime.chmod(0o555)
        if rid == ACTIVE:
            record["prepared_runtime_sha256"] = txn._prepared_runtime_digest(path)
        runtime_rows.append({"release_id": rid, "bundle_sha256": record["bundle_sha256"],
            "manifest_sha256": record["manifest_sha256"], "source_tree_sha256": archive_rows[-1]["source_tree_sha256"],
            "record_path": "fixture/RECORD", "normalized_script_rows": 31,
            "relocated_runtime_sha256": "f"*64 if change == "reference_runtime" else "d"*64,
            "pre_relocation_hashes_verified": True})
    from clientflow_release import runtime_record_evidence
    # The real RECORD and relocation implementation has independent dedicated
    # tests and CI archive measurements; this fixture tests orchestration.
    monkeypatch.setattr(runtime_record_evidence, "relocation_evidence", lambda root, manifest: {
        "schema": "clientflow-relocated-record-v1", "record_path": "fixture/RECORD",
        "normalized_script_rows": 31, "relocated_runtime_sha256": "d"*64,
        "original_runtime_sha256": txn._prepared_runtime_digest(root),
        "original_record_sha256": "e"*64, "pre_relocation_hashes_verified": False})
    write(layout.state_file, state)
    before = layout.state_file.read_bytes()
    if change == "runtime":
        python = layout.releases / ACTIVE / "runtime/python"
        python.chmod(0o755)
        python.write_bytes(b"changed")
        python.chmod(0o555)
    class Transport:
        def issue_access_token(self):
            return "test"
        def review_local_retention(self, token, inventory):
            assert token == "test"
            # Network is outside both filesystem locks.
            assert install_coordinator.snapshot(root=root) is None
            if change == "journal":
                txn._append_history(state, "fixture-change")
                write(layout.state_file, state)
            if change == "coordinator":
                install_coordinator.claim(owner="update_os", operation_id=plan["operation_id"], root=root)
            return {"mode": "read_only_local_retention_preflight", "reservation_created": False,
                    "deletion_authorized": False, "retire_release_id": OLDER,
                    "review": {"client_id": 4 if change == "identity" else 3,
                        "credential_id": "fixture-credential", "registry_sha256": "a"*64,
                        "inventory_sha256": "f"*64 if change == "digest" else _digest(inventory),
                        "central_dependencies_reviewed": True, "deletion_authorized": False,
                        "protected_release_ids": [ACTIVE, PREVIOUS],
                        "review_candidates": [{"release_id": OLDER}]},
                    "archive_reference": {"mode": "reviewed_archive_reference",
                        "repository": "kulvib/display-planiq", "registry_sha256": "a"*64,
                        "reference_sha256": "b"*64, "live_archive_availability_verified": False,
                        "deletion_authorized": False, "verified": archive_rows,
                        "runtime_reference": {"comparison_schema": "clientflow-relocated-record-v1",
                            "archive_reference_sha256": "f"*64 if change == "reference_scope" else "b"*64,
                            "registry_sha256": "a"*64, "reference_sha256": "c"*64,
                            "historical_client_runtime_verified": False, "deletion_authorized": False,
                            "verified": runtime_rows}}}
    if change:
        with pytest.raises(txn.TransactionError):
            run_retention_preflight(Transport(), client_id=3, credential_id="fixture-credential", layout=layout)
    else:
        result = run_retention_preflight(Transport(), client_id=3, credential_id="fixture-credential", layout=layout)
        assert result["source_payload_matches_archive"]
        assert result["missing_preparation_seal_release_ids"] == sorted([PREVIOUS, OLDER])
        assert not result["runtime_matches_original_preparation_seal"]
        assert result["relocated_runtime_matches_independent_reference"]
        assert not result["historical_pre_relocation_hashes_verified"]
        assert len(result["runtime_observations"]) == 3
        assert sum(row["original_preparation_seal_verified"] for row in result["runtime_observations"]) == 1
        assert not result["reservation_created"] and not result["deletion_authorized"]
    if change != "journal":
        assert layout.state_file.read_bytes() == before
    assert set(p.name for p in layout.releases.iterdir()) == {ACTIVE, PREVIOUS, OLDER}
    if change != "coordinator":
        assert install_coordinator.snapshot(root=root) is None

@pytest.mark.parametrize("change", [None, "bundle", "manifest", "source", "preparation"])
def test_runtime_reconstruction_uses_only_exact_approved_input(tmp_path, monkeypatch, change):
    from io import BytesIO
    layout, state, _plan = fixture(tmp_path, monkeypatch)
    record = state["installed"][OLDER]
    manifest = txn.load_secure_json(layout.releases / OLDER / "release-manifest.json",
                                    forbidden_mode_bits=0o022)
    manifest["payload"] = {"root": "fixture-payload"}
    snapshot = {"target_release_id": OLDER, "target_version": record["version"],
                "target_release_sequence": record["release_sequence"],
                **{key: record[key] for key in ("bundle_size", "bundle_sha256",
                    "release_approval_reference", "release_candidate_sha256", "source_commit")}}
    source = tmp_path / "source"
    source.mkdir()
    (source / "file").write_bytes(b"approved source")
    row = {"snapshot": snapshot, "downloaded_bytes_verified": True,
           "manifest_sha256": txn._manifest_digest(manifest),
           "source_tree_sha256": txn._source_tree_digest(source)}
    class Payload:
        def assert_unchanged(self):
            pass
    monkeypatch.setattr(txn, "open_verified_bundle", lambda *args, **kwargs: (
        manifest, Payload(), record["bundle_size"],
        "f"*64 if change == "bundle" else record["bundle_sha256"], BytesIO(b"bundle")))
    def extract(_payload, destination, *, expected_root):
        root = destination / expected_root
        root.mkdir(parents=True)
        (root / "file").write_bytes(b"wrong" if change == "source" else b"approved source")
        return root
    monkeypatch.setattr(txn, "extract_verified_payload", extract)
    monkeypatch.setattr(txn, "_validate_release_tree", lambda *args: None)
    prepared = []
    def prepare(root, _manifest):
        prepared.append(root)
        runtime = root / "runtime"
        runtime.mkdir()
        (runtime / "python").write_bytes(b"fresh prepared bytes")
        if change == "preparation":
            (root / "file").write_bytes(b"unexpected change")
    monkeypatch.setattr(txn, "prepare_runtime", prepare)
    if change == "manifest":
        row["manifest_sha256"] = "f"*64
    before = layout.state_file.read_bytes()
    if change:
        with pytest.raises(txn.TransactionError):
            reconstruct_runtime_reference(tmp_path / "bundle.tar", row)
        assert bool(prepared) == (change == "preparation")
    else:
        first = reconstruct_runtime_reference(tmp_path / "bundle.tar", row, include_file_inventory=True)
        second = reconstruct_runtime_reference(tmp_path / "bundle.tar", row, include_file_inventory=True)
        assert prepared[0] != prepared[1]
        comparison = compare_reconstructed_runtimes(first, second)
        assert comparison["byte_identical_in_two_preparations"]
        assert not comparison["deletion_authorized"]
    assert layout.state_file.read_bytes() == before
    assert set(p.name for p in layout.releases.iterdir()) == {ACTIVE, PREVIOUS, OLDER}
    assert all(not path.exists() for path in prepared)


def test_runtime_reconstruction_reports_exact_differences():
    first = {"release_id": OLDER, "bundle_sha256": "a"*64, "manifest_sha256": "b"*64,
             "source_tree_sha256": "c"*64, "reconstructed_runtime_sha256": "d"*64,
             "files": {"lib/site/RECORD": {"sha256": "e"*64}, "bin/python": {"sha256": "a"*64}}}
    second = deepcopy(first)
    second["reconstructed_runtime_sha256"] = "f"*64
    second["files"]["lib/site/RECORD"]["sha256"] = "f"*64
    result = compare_reconstructed_runtimes(first, second)
    assert not result["byte_identical_in_two_preparations"]
    assert result["different_entries"] == ["lib/site/RECORD"]
    assert result["different_entry_count"] == 1
    assert not result["deletion_authorized"]

@pytest.mark.parametrize("change", [None, "operation", "inventory", "runtime", "reference"])
def test_reserved_retention_evidence_binds_exact_claim_and_legacy_record(tmp_path, monkeypatch, change):
    from clientflow_release.local_retention import _digest, _inventory
    from clientflow_release import runtime_record_evidence
    layout, state, plan = fixture(tmp_path, monkeypatch)
    archive_rows, runtime_rows = [], []
    for rid, record in state["installed"].items():
        root = layout.releases / rid
        runtime = root / "runtime"
        runtime.mkdir()
        (runtime / "python").write_bytes(b"fixture runtime")
        (runtime / "python").chmod(0o555)
        runtime.chmod(0o555)
        snapshot = {"target_release_id": rid, "target_version": record["version"],
                    "target_release_sequence": record["release_sequence"],
                    **{key: record[key] for key in ("bundle_sha256", "bundle_size",
                        "release_approval_reference", "release_candidate_sha256", "source_commit")}}
        source = txn._source_tree_digest(root)
        archive_rows.append({"snapshot": snapshot, "downloaded_bytes_verified": True,
                             "manifest_sha256": record["manifest_sha256"], "source_tree_sha256": source})
        runtime_rows.append({"release_id": rid, "bundle_sha256": record["bundle_sha256"],
            "manifest_sha256": record["manifest_sha256"], "source_tree_sha256": source,
            "record_path": "fixture/RECORD", "normalized_script_rows": 31,
            "relocated_runtime_sha256": "f"*64 if change == "runtime" else "d"*64,
            "pre_relocation_hashes_verified": True})
    import os
    before = _inventory(state, layout, owner=os.geteuid())
    archive = {"mode": "reviewed_archive_reference", "repository": "kulvib/display-planiq",
        "registry_sha256": "a"*64, "reference_sha256": "b"*64,
        "deletion_authorized": False, "verified": archive_rows,
        "runtime_reference": {"comparison_schema": "clientflow-relocated-record-v1",
            "archive_reference_sha256": "f"*64 if change == "reference" else "b"*64,
            "registry_sha256": "a"*64, "reference_sha256": "c"*64,
            "historical_client_runtime_verified": False, "deletion_authorized": False,
            "verified": runtime_rows}}
    doc = {"operation_id": str(uuid.uuid4()) if change == "operation" else plan["operation_id"],
        "retire_release_ids": [OLDER], "deletion_authorized": False, "registry_sha256": "a"*64,
        "archive_reference_sha256": "b"*64, "runtime_reference_sha256": "c"*64,
        "before": before, "before_sha256": "f"*64 if change == "inventory" else _digest(before)}
    reservation = {"reservation": doc, "reservation_sha256": _digest(doc),
                   "state": "reserved", "deletion_authorized": False}
    monkeypatch.setattr(runtime_record_evidence, "relocation_evidence", lambda root, manifest: {
        "schema": "clientflow-relocated-record-v1", "record_path": "fixture/RECORD",
        "normalized_script_rows": 31, "relocated_runtime_sha256": "d"*64,
        "original_runtime_sha256": txn._prepared_runtime_digest(root),
        "original_record_sha256": "e"*64, "pre_relocation_hashes_verified": False})
    original = layout.state_file.read_bytes()
    if change:
        with pytest.raises(txn.TransactionError):
            verify_reserved_retention_evidence(plan, archive, reservation, layout=layout)
    else:
        result = verify_reserved_retention_evidence(plan, archive, reservation, layout=layout)
        assert result["schema_version"] == 2 and result["operation_id"] == plan["operation_id"]
        assert result["reservation_sha256"] == reservation["reservation_sha256"]
        assert not result["deletion_authorized"]
        assert all(not row["original_preparation_seal_verified"] for row in result["verified"])
        assert all(row["journal_record_sha256"] == _digest(state["installed"][row["release_id"]])
                   for row in result["verified"])
    assert layout.state_file.read_bytes() == original
    assert set(p.name for p in layout.releases.iterdir()) == {ACTIVE, PREVIOUS, OLDER}


def test_rotation_inventory_requires_existing_locks_and_idle_controller(tmp_path,monkeypatch):
    from clientflow_release.local_retention import rotation_inventory,_digest
    layout,state,plan=fixture(tmp_path,monkeypatch)
    coord=layout.path("/var/lib/clientflow/install-coordinator")
    controller=layout.path("/var/lib/clientflow/update-controller")
    controller.chmod(0o700)
    write(layout.path("/etc/clientflow/identity.json"),{"client_id":3})
    (controller/"controller.lock").touch(mode=0o600)
    with pytest.raises(txn.TransactionError,match="coordination"):
        rotation_inventory(layout=layout)
    install_coordinator.release(owner="update_clientflow",operation_id=plan["operation_id"],root=coord)
    before=layout.state_file.read_bytes()
    report=rotation_inventory(layout=layout)
    assert report["client_id"]==3 and report["inventory"]["active_release_id"]==ACTIVE
    assert report["inventory"]["highest_release_sequence"]==state["highest_release_sequence"]
    assert report["inventory_sha256"]==_digest(report["inventory"])
    assert report["deletion_authorized"] is False
    assert layout.state_file.read_bytes()==before
    (controller/"controller.lock").unlink()
    with pytest.raises(OSError):
        rotation_inventory(layout=layout)
    assert not (controller/"controller.lock").exists()

@pytest.mark.parametrize("condition", ["source", "selected", "pending", "quarantine",
                                       "unknown", "symlink", "selected_missing", "bad_receipt"])
def test_system_runtime_dependencies_block_release_retirement(tmp_path, monkeypatch, condition):
    layout, _, plan = fixture(tmp_path, monkeypatch)
    root = layout.stable_support_root / "system-runtime"
    root.mkdir(parents=True)
    generation = root / OLDER
    if condition in {"source", "selected"}:
        generation.mkdir(mode=0o555)
    elif condition in {"pending", "quarantine"}:
        prefix = ".pending-" if condition == "pending" else ".retire-"
        (root / (prefix + OLDER)).mkdir()
    elif condition == "unknown":
        (root / "unexpected").mkdir()
    elif condition == "symlink":
        generation.symlink_to(layout.releases / OLDER)
    elif condition == "bad_receipt":
        (root / ACTIVE).mkdir(mode=0o555)
    if condition in {"selected", "selected_missing"}:
        dropin = txn._stable_system_dropin_path(layout)
        dropin.parent.mkdir(parents=True, exist_ok=True)
        dropin.write_bytes(txn._stable_system_dropin_bytes(OLDER))
        dropin.chmod(0o644)
    before = layout.state_file.read_bytes()
    with pytest.raises((txn.TransactionError, FileNotFoundError)):
        verify_local_source_evidence(plan, [], layout=layout)
    with pytest.raises((txn.TransactionError, FileNotFoundError)):
        retire_local_release(plan, layout=layout, verify_authority=lambda p: True)
    assert layout.state_file.read_bytes() == before
    assert (layout.releases / OLDER).is_dir()


def test_runtime_dependency_rechecked_when_retirement_resumes(tmp_path, monkeypatch):
    layout, _, plan = fixture(tmp_path, monkeypatch)
    def crash(stage):
        if stage == "intent_durable":
            raise InterruptedError(stage)
    with pytest.raises(InterruptedError):
        retire_local_release(plan, layout=layout, verify_authority=lambda p: True,
                             checkpoint=crash)
    root = layout.stable_support_root / "system-runtime"
    root.mkdir(parents=True)
    (root / OLDER).mkdir(mode=0o555)
    before = layout.state_file.read_bytes()
    with pytest.raises(txn.TransactionError, match="System runtime source"):
        retire_local_release(plan, layout=layout, verify_authority=lambda p: True)
    assert layout.state_file.read_bytes() == before
    assert (layout.releases / OLDER).is_dir()


def test_unrelated_verified_runtime_does_not_block_retirement(tmp_path, monkeypatch):
    layout, _, plan = fixture(tmp_path, monkeypatch)
    root = layout.stable_support_root / "system-runtime"
    root.mkdir(parents=True)
    (root / ACTIVE).mkdir(mode=0o555)
    # Runtime-byte verification has its own tests; here exercise the dependency
    # guard and real filesystem retirement, not an Ubuntu runtime build.
    monkeypatch.setattr(txn, "_stable_system_runtime_receipt",
                        lambda entry: {"release_id": entry.name})
    result = retire_local_release(plan, layout=layout, verify_authority=lambda p: True)
    assert result["status"] == "retired"
    assert (root / ACTIVE).is_dir()
    assert (layout.releases / ACTIVE).is_dir()

@pytest.mark.parametrize("operation", ["prepare", "configure", "retire"])
@pytest.mark.parametrize("journal", ["retention-operation.json", "managed-rollback-preparation.json"])
def test_stable_runtime_operations_refuse_unclaimed_operation_journal(tmp_path, monkeypatch, operation, journal):
    layout, state, plan = fixture(tmp_path, monkeypatch)
    install_coordinator.release(owner="update_clientflow", operation_id=plan["operation_id"],
                                root=layout.path("/var/lib/clientflow/install-coordinator"))
    state["highest_release_sequence"] = int(ACTIVE.rsplit("-seq-", 1)[1])
    write(layout.state_file, state)
    write(layout.state_root / journal, {})
    before = layout.state_file.read_bytes()
    with pytest.raises(txn.TransactionError, match="Pending release operation"):
        if operation == "prepare":
            txn.prepare_stable_system_runtime(layout=layout)
        elif operation == "configure":
            txn.configure_stable_system_runtime(release_id=ACTIVE, expected_bundle_sha256="a"*64,
                                                expected_previous="none", layout=layout)
        else:
            txn.retire_redundant_stable_system_runtime(release_id=OLDER, selected_release_id=ACTIVE,
                expected_bundle_sha256="a"*64, selected_bundle_sha256="a"*64,
                acceptance_reference="fixture-only", layout=layout)
    assert layout.state_file.read_bytes() == before
    assert not (layout.stable_support_root / "system-runtime").exists()


def test_runtime_preparation_refuses_other_installation_claim(tmp_path, monkeypatch):
    layout, _, _ = fixture(tmp_path, monkeypatch)
    with pytest.raises(txn.TransactionError, match="Another installation"):
        txn.prepare_stable_system_runtime(layout=layout)
    assert not (layout.stable_support_root / "system-runtime").exists()


def test_auto_runtime_prepare_is_disabled_and_never_uses_unsealed_source(tmp_path, monkeypatch):
    layout, _, plan = fixture(tmp_path, monkeypatch)
    install_coordinator.release(owner="update_clientflow", operation_id=plan["operation_id"],
                                root=layout.path("/var/lib/clientflow/install-coordinator"))
    monkeypatch.delenv(txn._STABLE_SYSTEM_RUNTIME_AUTO_PREPARE, raising=False)
    assert txn.maybe_prepare_stable_system_runtime(layout=layout) is None
    monkeypatch.setenv(txn._STABLE_SYSTEM_RUNTIME_AUTO_PREPARE, "true")
    state = txn.load_state(layout)
    state["installed"][ACTIVE].pop("prepared_runtime_sha256", None)
    write(layout.state_file, state)
    assert txn.maybe_prepare_stable_system_runtime(layout=layout) is None
    assert not (layout.stable_support_root / "system-runtime").exists()


def test_auto_runtime_prepare_is_release_bound_and_skips_existing_copy(tmp_path, monkeypatch):
    layout, state, plan = fixture(tmp_path, monkeypatch)
    install_coordinator.release(owner="update_clientflow", operation_id=plan["operation_id"],
                                root=layout.path("/var/lib/clientflow/install-coordinator"))
    state["installed"][ACTIVE]["prepared_runtime_sha256"] = "b"*64
    write(layout.state_file, state)
    monkeypatch.setenv(txn._STABLE_SYSTEM_RUNTIME_AUTO_PREPARE, "true")
    calls = []
    def prepare(**kwargs):
        calls.append(kwargs)
        return {"status": "stable_system_runtime_prepared"}
    monkeypatch.setattr(txn, "prepare_stable_system_runtime", prepare)
    assert txn.maybe_prepare_stable_system_runtime(layout=layout)["status"] == "stable_system_runtime_prepared"
    assert calls == [{"layout": layout, "expected_active_release_id": ACTIVE, "automatic": True}]
    (layout.stable_support_root / "system-runtime" / ACTIVE).mkdir(parents=True)
    assert txn.maybe_prepare_stable_system_runtime(layout=layout) is None
    assert len(calls) == 1

