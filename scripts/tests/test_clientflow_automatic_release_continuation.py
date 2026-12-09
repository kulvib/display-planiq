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
            "head_repository": {"full_name": gate.REPO}, "status": "completed", "conclusion": "success",
            "display_title": "ClientFlow approval " + SHA}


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
    monkeypatch.setattr(gate, "verify_remote_inventory", lambda *args: pytest.fail("new authority on prior attempt"))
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
    monkeypatch.setattr(gate, "verify_remote_inventory", lambda *args: None)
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
    assert "github.event.workflow_run.head_repository.full_name == github.repository" in job["if"]
    assert "github.ref == 'refs/heads/main'" in job["if"]
    assert workflow["on"]["workflow_dispatch"]["inputs"]["evidence_run_id"]["required"] is True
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
        assert 'test "$GITHUB_SHA" = "$EXPECTED_WORKFLOW_SHA"' in source
        assert "require_candidate_continuity" in source
    assert "automatic_approval_reference_mismatch" in approval
    assert "MATRIX_RUN_ID: ${{ steps.matrix.outputs.matrix_run_id }}" in approval


def test_prior_source_is_distinct_from_current_workflow_and_deduplicated(monkeypatch):
    monkeypatch.setattr(gate, "verify_remote_inventory", lambda *args: None)
    head = "b" * 40
    row = successful(gate.APPROVAL, "workflow_dispatch")
    row["head_sha"] = head
    row["conclusion"] = "failure"
    assert gate.existing_attempt([{"total_count": 1, "workflow_runs": [row]}], gate.APPROVAL, SHA)
    row["display_title"] = "ClientFlow approval " + "c" * 40
    assert not gate.existing_attempt([{"total_count": 1, "workflow_runs": [row]}], gate.APPROVAL, SHA)

    calls = []
    monkeypatch.setattr(gate, "command", lambda *args: calls.append(args) or json.dumps(
        [{"total_count": 0, "workflow_runs": []}]))
    monkeypatch.setattr(gate, "main_head", lambda: head)
    assert gate.dispatch(gate.APPROVAL, head, {"expected_source_sha": SHA}) == "CANONICAL_APPROVAL_DISPATCH_ACCEPTED"
    assert f"inputs[expected_source_sha]={SHA}" in calls[-1]
    assert f"inputs[expected_workflow_sha]={head}" in calls[-1]


def test_candidate_continuity_checks_ancestry_and_exact_inputs(monkeypatch):
    head = "b" * 40
    calls = []
    def git(repo, *args):
        calls.append(args)
        if args == ("rev-parse", "HEAD"):
            return head
        if args[0] == "merge-base":
            return ""
        return "c" * 40
    monkeypatch.setattr(gate.matrix, "git", git)
    gate.require_candidate_continuity(ROOT, SHA, head)
    assert ("merge-base", "--is-ancestor", SHA, head) in calls
    assert ("rev-parse", SHA + ":client") in calls
    assert ("rev-parse", head + ":" + gate.matrix.POLICY) in calls

    def changed(repo, *args):
        if args == ("rev-parse", head + ":client"):
            return "d" * 40
        return git(repo, *args)
    monkeypatch.setattr(gate.matrix, "git", changed)
    with pytest.raises(ValueError, match="Candidate inputs"):
        gate.require_candidate_continuity(ROOT, SHA, head)


def test_matrix_source_is_read_from_exact_bounded_run_artifact(monkeypatch):
    prefix = "clientflow-candidate-preparation-"
    item = {"id": 12, "name": prefix + SHA, "expired": False,
            "size_in_bytes": 100, "workflow_run": {"id": 8}}
    monkeypatch.setattr(gate, "api", lambda path: {"total_count": 1, "artifacts": [item]})
    assert gate.artifact_source(8, prefix) == SHA
    item["workflow_run"] = {"id": 9}
    with pytest.raises(ValueError):
        gate.artifact_source(8, prefix)
    item["workflow_run"] = {"id": 8}
    monkeypatch.setattr(gate, "api", lambda path: {"total_count": 2, "artifacts": [
        item, {**item, "id": 13, "name": prefix + "b" * 40}]})
    with pytest.raises(ValueError, match="ambiguous"):
        gate.artifact_source(8, prefix)


def test_matrix_proof_accepts_reviewed_audit_commit_distinct_from_source(monkeypatch):
    audit = "b" * 40
    row = successful()
    row["head_sha"] = audit
    build = successful(gate.BUILD, "workflow_dispatch")
    build["id"] = 7
    monkeypatch.setattr(gate, "api", lambda path: row if path.endswith("/8") else build)
    monkeypatch.setattr(gate.matrix, "resolve", lambda source, repo: {
        "matrix_run_id": 8, "matrix_artifact_id": 12, "matrix_audit_commit": audit})
    record = {"schema_version": 1, "reproducible": True, "source_commit": SHA,
              "release_id": RID, "version": VERSION, "artifacts": {
                  RID+"-candidate.tar": {"size": 20, "sha256": "c"*64},
                  "clientflow-installer-"+VERSION+".pyz": {"size": 10, "sha256": "d"*64}}}
    monkeypatch.setattr(gate, "metadata", lambda run, name, filename:
        ({"canonical_build_run_id": 7}, "e"*64, 12) if run == 8 else (record, "f"*64, 13))
    seen = []
    monkeypatch.setattr(gate.matrix, "verify", lambda report, **kwargs: seen.append(kwargs))
    proof = gate.matrix_proof(SHA, RID, VERSION, 8)
    assert seen[0]["source"] == SHA and seen[0]["audit"] == audit
    assert proof["matrix"]["audit_commit"] == audit
    assert proof["reference"] == gate.reference(RID, 7, 8)


def test_explicit_recovery_uses_successful_ancestor_evidence(monkeypatch):
    head = "b" * 40
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("EVIDENCE_RUN_ID", "8")
    row = successful(gate.MATRIX, "workflow_dispatch")
    monkeypatch.setattr(gate, "api", lambda path: row)
    calls = []
    monkeypatch.setattr(gate.matrix, "git", lambda repo, *args: calls.append(args) or "")
    assert gate.evidence_identity(head) == (gate.MATRIX, 8, SHA)
    assert calls == [("merge-base", "--is-ancestor", SHA, head)]
    monkeypatch.setenv("GITHUB_REF", "refs/heads/feature")
    with pytest.raises(ValueError):
        gate.evidence_identity(head)


def test_exact_build_resolution_uses_only_bound_matrix_and_direct_run(monkeypatch):
    audit = "b" * 40
    candidate = "c" * 64
    row = successful(gate.MATRIX, "workflow_dispatch")
    row["head_sha"] = audit
    build = successful(gate.BUILD, "workflow_dispatch")
    build["id"] = 7
    calls = []

    def api(path):
        calls.append(path)
        return {"actions/runs/8": row, "actions/runs/7": build}[path]

    report = {"candidate_source_commit": SHA, "audit_source_commit": audit,
              "candidate_sha256": candidate, "canonical_build_run_id": 7}
    monkeypatch.setattr(gate, "api", api)
    monkeypatch.setattr(gate, "metadata", lambda *args: (report, "d"*64, 12))
    assert gate.resolve_build_from_matrix(SHA, 8, 12, audit, candidate) == 7
    assert calls == ["actions/runs/8", "actions/runs/7"]
    with pytest.raises(ValueError, match="Matrix build identity"):
        gate.resolve_build_from_matrix(SHA, 8, 13, audit, candidate)
    report["canonical_build_run_id"] = True
    with pytest.raises(ValueError, match="exact build run"):
        gate.resolve_build_from_matrix(SHA, 8, 12, audit, candidate)


def early_failure_fixture():
    run = successful(gate.APPROVAL, "workflow_dispatch")
    run.update(conclusion="failure", run_attempt=1,
               display_title="ClientFlow approval " + SHA)
    steps = [{"name": "Require explicit immutable approval inputs",
              "status": "completed", "conclusion": "success"},
             {"name": "Resolve successful exact-source release-build run",
              "status": "completed", "conclusion": "failure"}]
    for name in ("Approve exact candidate with canonical source approval gate",
                 "Write immutable approval record", "Upload approved immutable handoff",
                 "Upload exact approval metadata for automatic continuation"):
        steps.append({"name": name, "status": "completed", "conclusion": "skipped"})
    steps.append({"name": "Complete job", "status": "completed", "conclusion": "success"})
    job = {"name": "Approve exact reproducible candidate on Ubuntu 26.04", "run_id": 8,
           "status": "completed", "conclusion": "failure", "steps": steps}
    return run, {"total_count": 1, "jobs": [job]}, {"total_count": 0, "artifacts": []}


def test_preapproval_failure_recovery_requires_no_authority_or_artifacts(monkeypatch):
    run, jobs, artifacts = early_failure_fixture()
    monkeypatch.setattr(gate, "api", lambda path: {
        "actions/runs/8": run,
        "actions/runs/8/jobs?filter=all&per_page=100": jobs,
        "actions/runs/8/artifacts?per_page=100": artifacts}[path])
    monkeypatch.setattr(gate.matrix, "git", lambda *args: "")
    gate.require_preapproval_failure(8, SHA, "b"*40)
    jobs["jobs"][0]["steps"][2]["conclusion"] = "success"
    with pytest.raises(ValueError, match="acquired approval authority"):
        gate.require_preapproval_failure(8, SHA, "b"*40)
    jobs["jobs"][0]["steps"][2]["conclusion"] = "skipped"
    artifacts.update(total_count=1, artifacts=[{"id": 9}])
    with pytest.raises(ValueError, match="produced artifacts"):
        gate.require_preapproval_failure(8, SHA, "b"*40)
    artifacts.update(total_count=0, artifacts=[])
    run["run_attempt"] = 2
    with pytest.raises(ValueError, match="failed first attempt"):
        gate.require_preapproval_failure(8, SHA, "b"*40)


def test_only_explicit_reviewed_recovery_dispatches_once(monkeypatch):
    head = "b"*40
    run, _, _ = early_failure_fixture()
    pages = [{"total_count": 1, "workflow_runs": [run]}]
    monkeypatch.setattr(gate, "attempt_inventory", lambda workflow: pages)
    monkeypatch.setattr(gate, "main_head", lambda: head)
    monkeypatch.setattr(gate, "verify_remote_inventory", lambda *args: None)
    writes, proofs = [], []
    monkeypatch.setattr(gate, "command", lambda *args: writes.append(args) or "")
    monkeypatch.setattr(gate, "require_preapproval_failure", lambda *args: proofs.append(args))
    inputs = {"expected_source_sha": SHA}
    assert gate.dispatch(gate.APPROVAL, head, inputs) == "ALREADY_ATTEMPTED_NO_DISPATCH"
    assert not writes and not proofs
    with pytest.raises(ValueError):
        gate.dispatch(gate.APPROVAL, head, inputs, recovery_id=9)
    assert gate.dispatch(gate.APPROVAL, head, inputs, recovery_id=8) == "CANONICAL_APPROVAL_DISPATCH_ACCEPTED"
    assert proofs == [(8, SHA, head)]
    assert "inputs[superseded_approval_run_id]=8" in writes[0]
    current = {**run, "id": 9, "head_sha": head, "status": "in_progress", "conclusion": None}
    pages[0].update(total_count=2, workflow_runs=[run, current])
    gate.require_current_approval_attempt(SHA, head, 9, 8)
    with pytest.raises(ValueError):
        gate.require_current_approval_attempt(SHA, head, 9)
    with pytest.raises(ValueError):
        gate.dispatch(gate.APPROVAL, head, inputs, recovery_id=8)
    assert len(writes) == 1
