"""Contract tests for the non-authorizing historical artifact preparation matrix."""
from pathlib import Path
from copy import deepcopy

import pytest
import yaml

from scripts import verify_clientflow_direct_candidate as matrix

ROOT = Path(__file__).resolve().parents[2]
SHA = "a" * 40


@pytest.fixture
def historical_candidate_source(tmp_path):
    from scripts.clientflow_69f_candidate_contract import CACHE_FIXED_PINS
    from scripts.tests.qualification_registry_fixture import historical_1258_source_bytes
    repo = tmp_path / "historical-candidate"
    for relative in (*CACHE_FIXED_PINS, "client/VERSION", "client/release/release-input.json"):
        target = repo / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(historical_1258_source_bytes(relative))
    return repo


def build_run():
    return {"id": 55, "head_sha": SHA, "path": ".github/workflows/release-build.yml",
            "event": "workflow_dispatch", "head_branch": "main", "status": "completed",
            "conclusion": "success", "head_repository": {"full_name": matrix.REPOSITORY}}


@pytest.mark.parametrize("key,value", [
    ("head_repository", {"full_name": "other/repo"}), ("head_sha", "b" * 40),
    ("path", ".github/workflows/ci.yml"), ("event", "pull_request"),
    ("head_branch", "feature"), ("status", "in_progress"), ("conclusion", "failure"),
])
def test_untrusted_candidate_run_denied(key, value):
    run = build_run()
    assert matrix.require_build_run(run, run_id=55, expected_sha=SHA) == SHA
    run[key] = value
    with pytest.raises(ValueError):
        matrix.require_build_run(run, run_id=55, expected_sha=SHA)


def test_registered_ordinary_scope_excludes_qualification_only_and_includes_archived_storage():
    registry, rows, refs = matrix.scope()
    from service1.clientflow_fleet_review_chain import reviewed_chain
    assert matrix.load_registry() == reviewed_chain()[-1]["review"]["registry_draft"]
    assert all(row["snapshot"]["target_release_id"] in refs for row in rows)
    # This historical matrix must not silently expand to the registered target.
    with pytest.raises(ValueError, match="scope changed"):
        matrix.source_rows(matrix.load_registry())
    assert {row["snapshot"]["target_release_sequence"] for row in rows} == matrix.SCOPE
    assert len(rows) == 6
    assert len(registry["retained_release_ids"]) == 3
    invalid = deepcopy(registry)
    invalid["archived_qualification_ids"] = []
    with pytest.raises(ValueError, match="scope changed"):
        matrix.source_rows(invalid)


def test_audit_has_no_write_authority_and_uses_actual_archived_code():
    source = (ROOT / ".github/workflows/release-candidate-compatibility.yml").read_text()
    workflow = yaml.safe_load(source)
    assert workflow["permissions"] == {}
    job = workflow["jobs"]["verify"]
    assert job["permissions"] == {"contents": "read", "actions": "read"}
    assert job["runs-on"] == "ubuntu-26.04"
    assert job["steps"][0]["with"]["ref"] == "${{ github.sha }}"
    assert "persist-credentials: false" in source
    execution = next(s for s in job["steps"] if s["name"].startswith("Exercise actual"))
    assert set(execution["env"]) == {"SOURCE_SHA", "BUILD_RUN"}
    assert "require_deployable=True" in matrix.OLD_CODE
    assert "require_deployable=False" in matrix.OLD_CODE
    assert "runtime_prepare.prepare_runtime" in matrix.OLD_CODE
    assert "historical_module_not_loaded_from_archive" in matrix.OLD_CODE
    assert '"direct_forward_certified": False' in matrix.OLD_CODE
    assert "stage_bundle(" not in matrix.OLD_CODE
    assert "activate_release(" not in matrix.OLD_CODE


def test_real_staging_uses_historical_transaction_without_activation():
    source = matrix.STAGING_CODE
    compile(source, "<historical-staging-proof>", "exec")
    assert "transaction.stage_bundle(" in source
    assert "transaction.Layout(Path(root))" in source
    assert 'os.geteuid() == 0' in source
    assert 'reject(candidate, tid, target["candidate_sha256"])' in source
    assert 'reject(test_bundle, tid, "0" * 64)' in source
    assert 'repeated["status"] == "already_staged"' in source
    assert 'state["installed"][sid] == predecessor' in source
    assert 'sealed == (seq >= 1255)' in source
    assert "transaction.activate_release(" in source
    assert "transaction._run = unexpected_command" in source
    assert "transaction._health_check = health" in source
    assert "automatic_rollback_completed" in source
    assert "enable_before_durable_target_health" in source
    assert "wrong_activation_authority_accepted" in source
    assert "systemctl" not in source
    assert '"activation_verified": False' in source
    assert '"direct_forward_certified": False' in source


def test_ephemeral_envelope_never_becomes_a_workflow_artifact():
    source = (ROOT / "scripts/verify_clientflow_direct_candidate.py").read_text()
    assert 'CI-TEST-ONLY/{run_id}/{rid}' in source
    assert "approve_bundle(candidate, test_bundle" in source
    assert 'require(not test_bundle.exists()' in source
    assert '"approval_authorized": False' in source
    workflow = yaml.safe_load((ROOT / ".github/workflows/release-candidate-compatibility.yml").read_text())
    uploads = [s for s in workflow["jobs"]["verify"]["steps"] if "upload-artifact" in s.get("uses", "")]
    assert len(uploads) == 1
    assert uploads[0]["with"]["path"] == "${{ runner.temp }}/CANDIDATE_PREPARATION_MATRIX.json"


@pytest.mark.parametrize("sequence", [1250, 1251, 1252, 1254, 1255, 1256, 1257, 1258, 1259, 1260, 1400])
def test_exact_historical_health_failure_contract(sequence):
    from types import SimpleNamespace

    class TransactionError(RuntimeError):
        pass

    class HealthCheckError(TransactionError):
        def __init__(self, units):
            self.failed_units = units
            super().__init__("structured health failure")

    namespace = {}
    exec(compile(matrix.HEALTH_FAILURE_CODE, "<historical-health-contract>", "exec"), namespace)
    make = namespace["historical_health_failure"]
    legacy = SimpleNamespace(TransactionError=TransactionError)
    structured = SimpleNamespace(TransactionError=TransactionError, HealthCheckError=HealthCheckError)
    if sequence in (1250, 1251, 1252):
        failure = make(legacy, sequence)
        assert type(failure) is TransactionError
        assert str(failure) == "Health checks fejlede for: clientflow-status-agent.service"
        with pytest.raises(RuntimeError, match="unexpected_legacy"):
            make(structured, sequence)
    else:
        failure = make(structured, sequence)
        assert type(failure) is HealthCheckError
        assert failure.failed_units == ["clientflow-status-agent.service"]
        with pytest.raises(RuntimeError, match="missing_structured"):
            make(legacy, sequence)
    with pytest.raises(RuntimeError, match="unreviewed"):
        make(legacy, 1253)
    assert "error.__cause__ is injected_failure" in matrix.STAGING_CODE
    assert "original_health(value, release_id, timeout=timeout)" in matrix.STAGING_CODE
    assert "historical_failure_journal_contract" in matrix.STAGING_CODE

def test_cache_fixed_candidate_scope_includes_actual_registered_1257(historical_candidate_source):
    from service1.clientflow_fleet_review_chain import base_registry
    registry, rows, refs = matrix.scope(historical_candidate_source)
    assert registry == base_registry()
    from scripts.clientflow_69f_candidate_contract import verify_cache_fixed_base
    with pytest.raises(ValueError):
        verify_cache_fixed_base(ROOT)
    assert {row["snapshot"]["target_release_sequence"] for row in rows} == matrix.CACHE_FIXED_SCOPE
    assert len(rows) == 7
    assert all(row["snapshot"]["target_release_id"] in refs for row in rows)
    assert rows[-1]["snapshot"]["target_release_id"] == "clientflow-1.4.7-seq-1257"
    assert "clientflow-1.4.3-seq-1253" not in {row["snapshot"]["target_release_id"] for row in rows}


def test_archive_download_is_bound_to_candidate_source():
    workflow = yaml.safe_load((ROOT / ".github/workflows/release-candidate-compatibility.yml").read_text())
    step = next(s for s in workflow["jobs"]["verify"]["steps"] if s["name"].startswith("Download and independently"))
    assert step["env"]["SOURCE_SHA"] == "${{ steps.build.outputs.sha }}"
    assert '--candidate-repo "$GITHUB_WORKSPACE/candidate-source"' in step["run"]
    assert '--source-sha "$SOURCE_SHA"' in step["run"]

def test_matrix_download_reuses_exact_registered_dispatch_before_and_after(tmp_path, monkeypatch, historical_candidate_source):
    from scripts import verify_clientflow_managed_archive as audit
    from scripts import verify_clientflow_1257_archive as review
    from scripts.tests.test_clientflow_managed_archive import fixture

    registry, rows, refs = matrix.scope(historical_candidate_source)
    row = rows[-1]
    rid = row["snapshot"]["target_release_id"]
    assert rid == review.RID
    # Compare the historical build input against the same immutable identity
    # in the current register, not whichever release was registered last.
    _, fixture_row, endpoints = fixture(release_id=review.RID)
    assert row == fixture_row
    assert row["snapshot"] == review.TARGET["snapshot"]
    assert row["approval"] == review.TARGET["approval"]
    endpoint = next(k for k in endpoints if "/actions/runs/" in k)
    endpoints[endpoint]["head_sha"] = review.APPROVAL_SHA
    endpoints[endpoint]["head_branch"] = "main"
    calls = []

    def get(path):
        if path == endpoint:
            calls.append(endpoints[path]["head_sha"])
        return endpoints[path]

    # The low-level verifier must still deny a source/dispatch mismatch.
    with pytest.raises(audit.ArchiveDenied, match="provenance mismatch"):
        audit.metadata(row, endpoints.__getitem__)
    monkeypatch.setattr(matrix, "scope", lambda repo: (registry, [row], {
        rid: {**refs[rid], "github_release_id": 100, "asset_id": 101}}))
    monkeypatch.setattr(matrix, "check_source", lambda *args: None)
    monkeypatch.setattr(matrix, "registered_metadata", lambda row: audit.registered_metadata(row, get))
    monkeypatch.setattr(matrix, "verify_download", lambda *args: {
        "source_tree_sha256": refs[rid]["source_tree_sha256"],
        "manifest_sha256": refs[rid]["manifest_sha256"]})

    def fetch(asset, destination, size):
        assert asset == 101 and size == row["snapshot"]["bundle_size"]
        destination.write_bytes(b"synthetic archive")

    monkeypatch.setattr(matrix, "download", fetch)
    matrix.download_inputs(tmp_path / "verified", ROOT, SHA)
    assert calls == [review.APPROVAL_SHA, review.APPROVAL_SHA]

    def change_after_download(asset, destination, size):
        fetch(asset, destination, size)
        endpoints[endpoint]["head_sha"] = "f" * 40

    monkeypatch.setattr(matrix, "download", change_after_download)
    with pytest.raises(audit.ArchiveDenied, match="provenance mismatch"):
        matrix.download_inputs(tmp_path / "changed", ROOT, SHA)
    endpoints[endpoint]["head_sha"] = review.APPROVAL_SHA
    endpoints[endpoint]["head_branch"] = "feature"
    with pytest.raises(audit.ArchiveDenied, match="provenance mismatch"):
        audit.registered_metadata(row, endpoints.__getitem__)
    altered = deepcopy(row)
    altered["approval"]["approval_run_id"] += 1
    with pytest.raises(audit.ArchiveDenied, match="Corrected archive approval differs"):
        audit.registered_metadata(altered, endpoints.__getitem__)


def test_sealed_successor_matrix_includes_1258_and_preserves_exact_registry(tmp_path):
    from scripts.clientflow_69f_candidate_contract import SEALED_SUCCESSOR_PINS
    from scripts.tests.qualification_registry_fixture import historical_1259_source_bytes
    from service1.clientflow_fleet_review_chain import reviewed_chain
    repo = tmp_path / "historical-sealed"
    for relative in (*SEALED_SUCCESSOR_PINS, "client/VERSION", "client/release/release-input.json"):
        target = repo / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(historical_1259_source_bytes(relative))
    registry, rows, refs = matrix.scope(repo)
    assert registry == reviewed_chain()[0]["review"]["registry_draft"]
    from scripts.tests.qualification_registry_fixture import reviewed_source_identity, registered_source_identity
    if reviewed_source_identity(ROOT) == registered_source_identity(ROOT):
        with pytest.raises(ValueError):
            matrix.scope(ROOT)
    else:
        from scripts.clientflow_general_candidate_contract import general_candidate
        assert matrix.scope(ROOT) == general_candidate(ROOT)
    assert {row["snapshot"]["target_release_sequence"] for row in rows} == matrix.SEALED_SUCCESSOR_SCOPE
    assert len(rows) == 8
    assert rows[-1]["snapshot"]["target_release_id"] == "clientflow-1.4.8-seq-1258"
    assert all(row["snapshot"]["target_release_id"] in refs for row in rows)
    assert "clientflow-1.4.3-seq-1253" not in {row["snapshot"]["target_release_id"] for row in rows}


@pytest.mark.parametrize("release_id,old_bytes,short_bytes", [
    ("clientflow-1.4.9-seq-1259", 126, 121),
    ("clientflow-1.4.10-seq-1260", 128, 123),
    ("clientflow-1.4.100-seq-1350", 130, 125),
])
def test_ordinary_staging_counts_full_distlib_header(release_id, old_bytes, short_bytes):
    old_root = Path("/tmp/cf-abcdefgh/r")
    isolated = Path("/tmp/abcdefgh")
    assert matrix.ordinary_stage_shebang_length(old_root, release_id) == old_bytes
    assert matrix.ordinary_stage_shebang_length(isolated, release_id) == short_bytes
    assert matrix.ordinary_stage_shebang_length(Path("/"), release_id) < short_bytes
    with pytest.raises(ValueError):
        matrix.ordinary_stage_shebang_length(Path("/tmp/has space"), release_id)


def test_pinned_linux_pip_distlib_boundary_matches_ordinary_stage(monkeypatch, tmp_path):
    import os
    import sys
    from pip._vendor.distlib.scripts import ScriptMaker

    # Exercise the actual pip generator used by CI, not a second homemade
    # shebang implementation. The fixture models the Linux client.
    monkeypatch.setattr(sys, "platform", "linux")
    maker = ScriptMaker(None, str(tmp_path))
    def header(root, rid):
        path = root / "opt/clientflow/releases" / f".{rid}.abcdefgh" / rid / "runtime/bin/python"
        return maker._build_shebang(os.fsencode(path), b"")
    old_root = Path("/tmp/cf-abcdefgh/r")
    short_root = Path("/tmp/abcdefgh")
    legacy = "clientflow-1.4.9-seq-1259"
    successor = "clientflow-1.4.10-seq-1260"
    assert header(old_root, legacy).startswith(b"#!/tmp/")
    assert header(old_root, successor).startswith(b"#!/bin/sh\n")
    assert header(short_root, successor).startswith(b"#!/tmp/")
    assert len(header(short_root, successor)) == matrix.ordinary_stage_shebang_length(short_root, successor)


def test_staging_failure_diagnostics_never_export_raw_message():
    error = "clientflow_release.runtime_prepare.RuntimePreparationError"
    assert matrix.historical_staging_failure(
        "traceback\n" + error + ": Installeret runtime-entrypoint peger på uventet Python: private-path"
    ) == (error, "entrypoint_interpreter_rejected")
    assert matrix.historical_staging_failure(error + ": private data") == (error, "unclassified")
    assert matrix.historical_staging_failure("arbitrary secret with spaces") == (
        "HistoricalStagingFailed", "unclassified")
