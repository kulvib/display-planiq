"""General approved archive audit scope, identity and authority boundaries."""
from pathlib import Path
import json

import pytest
import yaml

from scripts import verify_clientflow_general_approved_archive as gate

ROOT = Path(__file__).resolve().parents[2]
SHA = "a" * 40
RID = "clientflow-2.0.0-seq-1260"


def proof_and_record():
    proof = {"build_id": 7, "candidate": "b"*64, "installer": "c"*64,
             "reference": gate.continuation.reference(RID, 7, 8),
             "matrix": {"run_id": 8, "artifact_id": 9, "audit_commit": SHA, "report_sha256": "d"*64}}
    record = {"schema_version": 1, "source_commit": SHA, "release_build_run_id": 7,
              "candidate_sha256": "b"*64, "installer_sha256": "c"*64,
              "approval_reference": proof["reference"], "compatibility_matrix": dict(proof["matrix"]),
              "approved_bundle_sha256": "e"*64, "approved_bundle_size": 1024}
    return proof, record


def test_new_target_is_derived_not_hardcoded():
    proof, record = proof_and_record()
    row = gate.target_row(record, proof, sha=SHA, approval_id=10, version="2.0.0", sequence=1260)
    assert row["snapshot"]["target_release_id"] == RID
    assert row["approval"]["github_release_tag"] == "clientflow-2.0.0-1260-approved-transport"
    assert row["snapshot"]["bundle_sha256"] == "e"*64
    with pytest.raises(ValueError):
        gate.target_row(record, proof, sha=SHA, approval_id=10, version="2.0.1", sequence=1261)


@pytest.mark.parametrize("field,value", [("source_commit", "f"*40),
    ("approved_bundle_size", True), ("approval_reference", "other"), ("candidate_sha256", "f"*64)])
def test_wrong_approval_denied(field, value):
    proof, record = proof_and_record()
    record[field] = value
    with pytest.raises(ValueError):
        gate.target_row(record, proof, sha=SHA, approval_id=10, version="2.0.0", sequence=1260)


def test_scope_only_retained_plus_new_and_never_reuses_existing():
    registry = gate.general.document(ROOT, gate.general.REGISTRY)
    proof, record = proof_and_record()
    target = gate.target_row(record, proof, sha=SHA, approval_id=10, version="2.0.0", sequence=1260)
    assert {row["snapshot"]["target_release_id"] for row in gate.scope(registry, target)} == (
        set(registry["retained_release_ids"]) | {RID})
    with pytest.raises(ValueError):
        gate.scope(registry, registry["releases"][-1])


def test_approval_run_inventory_denies_ambiguity(monkeypatch):
    row = {"id": 10, "path": ".github/workflows/release-approve.yml",
           "head_branch": "main", "head_sha": SHA, "event": "workflow_dispatch",
           "head_repository": {"full_name": gate.continuation.REPO},
           "status": "completed", "conclusion": "success",
           "display_title": "ClientFlow approval " + SHA}
    monkeypatch.setattr(gate.continuation, "command", lambda *a: json.dumps(
        [{"total_count": 1, "workflow_runs": [row]}]))
    monkeypatch.setattr(gate.continuation, "api", lambda _: row)
    assert gate.successful_approval(SHA) == 10
    monkeypatch.setattr(gate.continuation, "command", lambda *a: json.dumps(
        [{"total_count": 2, "workflow_runs": [row, {**row, "id": 11}]}]))
    with pytest.raises(ValueError):
        gate.successful_approval(SHA)


def test_workflow_read_only_and_credentials_do_not_enter_reconstruction():
    workflow = yaml.safe_load((ROOT / ".github/workflows/release-general-archive-audit.yml").read_text())
    job = workflow["jobs"]["verify"]
    assert workflow["permissions"] == {}
    assert job["permissions"] == {"contents": "read", "actions": "read"}
    assert "github.event.workflow_run.head_sha == github.sha" in job["if"]
    assert job["steps"][0]["with"]["persist-credentials"] is False
    assert "GH_TOKEN" in job["steps"][1]["env"]
    assert "env" not in job["steps"][2]
    assert set(gate.AUTHORITY) >= {"deployment_authorized", "promotion_authorized", "registry_write_authorized"}


def test_prior_source_approval_inventory_filters_unrelated_workflow_commits(monkeypatch):
    head = "b" * 40
    row = {"id": 10, "path": ".github/workflows/release-approve.yml",
           "head_branch": "main", "head_sha": head, "event": "workflow_dispatch",
           "head_repository": {"full_name": gate.continuation.REPO},
           "status": "completed", "conclusion": "success",
           "display_title": "ClientFlow approval " + SHA}
    other = {**row, "id": 11, "display_title": "ClientFlow approval " + "c"*40}
    calls = []
    def command(*args):
        calls.append(args)
        return json.dumps([{"total_count": 2, "workflow_runs": [row, other]}])
    monkeypatch.setattr(gate.continuation, "command", command)
    monkeypatch.setattr(gate.continuation, "api", lambda path: row)
    assert gate.successful_approval(SHA) == 10
    assert "head_sha=" not in calls[0][-1]
    git_calls = []
    monkeypatch.setattr(gate, "git", lambda *args: git_calls.append(args) or "d"*40)
    assert gate.approval_dispatch(10, SHA, head) == head
    assert ("merge-base", "--is-ancestor", SHA, head) in git_calls
    row["display_title"] = other["display_title"]
    with pytest.raises(ValueError, match="source differs"):
        gate.approval_dispatch(10, SHA, head)


def test_archive_provenance_keeps_candidate_separate_from_workflow(monkeypatch):
    head = "b" * 40
    row = {"id": 20, "path": ".github/workflows/release-archive-approved.yml",
           "head_branch": "main", "head_sha": head, "event": "workflow_dispatch",
           "head_repository": {"full_name": gate.continuation.REPO},
           "status": "completed", "conclusion": "success",
           "display_title": "ClientFlow archive " + SHA}
    monkeypatch.setenv("GITHUB_REPOSITORY", gate.continuation.REPO)
    monkeypatch.setenv("GITHUB_SHA", head)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    monkeypatch.setattr(gate, "git", lambda *args: head)
    monkeypatch.setattr(gate.continuation, "main_head", lambda: head)
    monkeypatch.setattr(gate.continuation, "api", lambda path: row)
    seen = []
    monkeypatch.setattr(gate.continuation, "require_candidate_continuity",
                        lambda repo, source, current: seen.append((source, current)))
    commands = []
    monkeypatch.setattr(gate.continuation, "command", lambda *args: commands.append(args))
    assert gate.archive_provenance(20, head) == SHA
    assert seen == [(SHA, head)]
    assert len(commands) == 2
    assert {args[args.index("--sha")+1] for args in commands} == {SHA, head}
    row["display_title"] = "ClientFlow archive invalid"
    with pytest.raises(ValueError, match="source identity"):
        gate.archive_provenance(20, head)


def test_successful_approval_allows_only_verified_earlier_preapproval_failure(monkeypatch):
    head = "b"*40
    selected = {"id": 11, "path": ".github/workflows/release-approve.yml",
                "head_branch": "main", "head_sha": head, "event": "workflow_dispatch",
                "head_repository": {"full_name": gate.continuation.REPO},
                "status": "completed", "conclusion": "success",
                "display_title": "ClientFlow approval " + SHA}
    prior = {**selected, "id": 10, "head_sha": SHA, "conclusion": "failure"}
    monkeypatch.setattr(gate.continuation, "attempt_inventory", lambda workflow:
                        [{"total_count": 2, "workflow_runs": [prior, selected]}])
    monkeypatch.setattr(gate.continuation, "api", lambda path: selected)
    proofs = []
    monkeypatch.setattr(gate.continuation, "require_preapproval_failure",
                        lambda *args: proofs.append(args))
    assert gate.successful_approval(SHA) == 11
    assert proofs == [(10, SHA, head)]
    prior["conclusion"] = "success"
    with pytest.raises(ValueError, match="Ambiguous"):
        gate.successful_approval(SHA)
