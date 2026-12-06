"""Tests for fail-closed technical continuation dispatch."""
import json
from pathlib import Path
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
try:
    import clientflow_automatic_release_continuation as gate
finally:
    sys.path.remove(str(ROOT / "scripts"))

SHA = "a" * 40
RID = "clientflow-1.4.10-seq-1260"
VERSION = "1.4.10"


def successful(workflow=gate.MATRIX, event="workflow_run"):
    return {"id": 8, "path": ".github/workflows/" + workflow,
            "head_branch": "main", "head_sha": SHA, "event": event,
            "head_repository": {"full_name": gate.REPO}, "status": "completed", "conclusion": "success"}


@pytest.mark.parametrize("key,value", [
    ("head_sha", "b"*40), ("head_branch", "feature"), ("conclusion", "failure"),
    ("event", "pull_request"), ("head_repository", {"full_name": "other/repo"}), ("id", True)])
def test_run_rejects_untrusted_provenance(key, value):
    row = successful()
    gate.require_run(row, run_id=8, workflow=gate.MATRIX, sha=SHA, events={"workflow_run"})
    row[key] = value
    with pytest.raises(ValueError):
        gate.require_run(row, run_id=8, workflow=gate.MATRIX, sha=SHA, events={"workflow_run"})


def test_event_only_allows_matrix_or_approval():
    event = {"action": "completed", "repository": {"full_name": gate.REPO}, "workflow_run": successful()}
    assert gate.event_identity(event, SHA) == (gate.MATRIX, 8)
    event["workflow_run"] = successful(gate.APPROVAL, "workflow_dispatch")
    assert gate.event_identity(event, SHA) == (gate.APPROVAL, 8)
    event["workflow_run"] = successful(gate.ARCHIVE, "workflow_dispatch")
    with pytest.raises(ValueError):
        gate.event_identity(event, SHA)


def test_reproducibility_metadata_exact_candidate_and_installer():
    record = {"schema_version": 1, "reproducible": True, "source_commit": SHA,
              "release_id": RID, "version": VERSION, "artifacts": {
                  RID+"-candidate.tar": {"size": 20, "sha256": "c"*64},
                  "clientflow-installer-"+VERSION+".pyz": {"size": 10, "sha256": "d"*64}}}
    assert gate.build_digests(record, sha=SHA, rid=RID, version=VERSION) == ("c"*64, "d"*64)
    record["artifacts"][RID+"-candidate.tar"]["sha256"] = "bad"
    with pytest.raises(ValueError):
        gate.build_digests(record, sha=SHA, rid=RID, version=VERSION)


def test_archive_requires_exact_build_matrix_and_approval():
    proof = {"build_id": 7, "candidate": "c"*64, "installer": "d"*64,
             "reference": gate.reference(RID, 7, 8),
             "matrix": {"run_id": 8, "artifact_id": 12, "audit_commit": SHA, "report_sha256": "e"*64}}
    record = {"schema_version": 1, "source_commit": SHA, "release_build_run_id": 7,
              "candidate_sha256": proof["candidate"], "installer_sha256": proof["installer"],
              "approval_reference": proof["reference"], "compatibility_matrix": dict(proof["matrix"]),
              "approved_bundle_size": 30, "approved_bundle_sha256": "f"*64}
    assert gate.archive_inputs(record, proof, sha=SHA, approval_id=9)["approval_run_id"] == 9
    record["compatibility_matrix"]["artifact_id"] = 13
    with pytest.raises(ValueError):
        gate.archive_inputs(record, proof, sha=SHA, approval_id=9)


def test_duplicate_or_failed_attempt_never_redispatched(monkeypatch):
    calls = []
    row = successful(gate.APPROVAL, "workflow_dispatch")
    row["conclusion"] = "failure"
    monkeypatch.setattr(gate, "command", lambda *args: calls.append(args) or json.dumps(
        [{"total_count": 1, "workflow_runs": [row]}]))
    assert gate.dispatch(gate.APPROVAL, SHA, {}) == "ALREADY_ATTEMPTED_NO_DISPATCH"
    assert len(calls) == 1
    assert "--method" not in calls[0]
    with pytest.raises(ValueError):
        gate.existing_attempt([{"total_count": 2, "workflow_runs": [row]}], gate.APPROVAL, SHA)


def test_dispatch_rechecks_main_and_only_canonical_destination(monkeypatch):
    calls = []
    monkeypatch.setattr(gate, "command", lambda *args: calls.append(args) or json.dumps(
        [{"total_count": 0, "workflow_runs": []}]))
    monkeypatch.setattr(gate, "main_head", lambda: "b"*40)
    assert gate.dispatch(gate.ARCHIVE, SHA, {}) == "STALE_MAIN_NO_DISPATCH"
    assert len(calls) == 1
    with pytest.raises(ValueError):
        gate.dispatch(gate.BUILD, SHA, {})
    monkeypatch.setattr(gate, "main_head", lambda: SHA)
    assert gate.dispatch(gate.ARCHIVE, SHA, {"confirm_archive": "true"}) == "CANONICAL_ARCHIVE_DISPATCH_ACCEPTED"
    assert "inputs[confirm_archive]=true" in calls[-1]


def test_metadata_is_bounded(monkeypatch):
    def item(size):
        return {"total_count": 1, "artifacts": [{"id": 12, "name": "meta", "expired": False,
                "size_in_bytes": size, "workflow_run": {"id": 8}}]}
    monkeypatch.setattr(gate, "api", lambda _: item(gate.MAX_METADATA+1))
    monkeypatch.setattr(gate, "command", lambda *a: pytest.fail("oversized download"))
    with pytest.raises(ValueError):
        gate.metadata(8, "meta", "REPRODUCIBILITY.json")
    monkeypatch.setattr(gate, "api", lambda _: item(100))
    def download(*args):
        (Path(args[-1]) / "REPRODUCIBILITY.json").write_text('{"schema_version":1}')
        return ""
    monkeypatch.setattr(gate, "command", download)
    data, digest, ident = gate.metadata(8, "meta", "REPRODUCIBILITY.json")
    assert data == {"schema_version": 1} and len(digest) == 64 and ident == 12


def test_workflow_permission_and_trigger_boundaries():
    source = (ROOT / ".github/workflows/release-continuation-automatic.yml").read_text()
    workflow = yaml.safe_load(source)
    assert workflow["permissions"] == {}
    job = workflow["jobs"]["dispatch"]
    assert job["permissions"] == {"contents": "read", "actions": "write"}
    assert "github.event.workflow_run.head_sha == github.sha" in job["if"]
    assert job["steps"][0]["with"]["persist-credentials"] is False
    assert workflow["concurrency"]["cancel-in-progress"] is False
    assert "secrets." not in source and "contents: write" not in source
    assert "clientflow-reproducible-metadata-" in (ROOT / ".github/workflows/release-build.yml").read_text()
    assert "clientflow-approved-metadata-" in (ROOT / ".github/workflows/release-approve.yml").read_text()


def test_downstream_automatic_dispatch_fences_concurrent_main_and_reference():
    approval = (ROOT / ".github/workflows/release-approve.yml").read_text()
    archive = (ROOT / ".github/workflows/release-archive-approved.yml").read_text()
    for source in (approval, archive):
        assert '== ClientFlow/clientflow-*' in source
        assert 'test "$GITHUB_SHA" = "$EXPECTED_SOURCE_SHA"' in source
    assert "automatic_approval_reference_mismatch" in approval
    assert "MATRIX_RUN_ID: ${{ steps.matrix.outputs.matrix_run_id }}" in approval
