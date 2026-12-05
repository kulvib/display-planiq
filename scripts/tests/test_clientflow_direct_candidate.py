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
    registry = matrix.load_registry()
    rows = matrix.source_rows(registry)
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
    assert 'seq in (1255, 1256)' in source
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
