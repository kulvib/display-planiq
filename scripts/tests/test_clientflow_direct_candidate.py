"""Contract tests for the non-authorizing historical artifact preparation matrix."""
from pathlib import Path
from copy import deepcopy

import pytest
import yaml

from scripts import verify_clientflow_direct_candidate as matrix

ROOT = Path(__file__).resolve().parents[2]
SHA = "a" * 40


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
    assert matrix.load_registry()["active"]["target_release_id"] == "clientflow-1.4.7-seq-1257"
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
    assert 'seq in (1255, 1256, 1257)' in source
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


@pytest.mark.parametrize("sequence", [1250, 1251, 1252, 1254, 1255, 1256, 1257])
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

def test_cache_fixed_candidate_scope_includes_actual_registered_1257():
    registry, rows, refs = matrix.scope(ROOT)
    assert registry == matrix.load_registry()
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
