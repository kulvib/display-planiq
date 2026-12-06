"""Approval matrix identity and fail-closed coverage tests."""
import hashlib
import json

import pytest

from scripts import verify_clientflow_approval_matrix as gate

SOURCE = "a" * 40
AUDIT = "b" * 40
CANDIDATE = "c" * 64
RID = "clientflow-1.4.10-seq-1260"


@pytest.fixture
def fixture(tmp_path):
    def write(path, value):
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(value), encoding="utf-8")
    (tmp_path / "client").mkdir()
    (tmp_path / "client/VERSION").write_text("1.4.10\n")
    write("client/release/release-input.json", {"release_sequence": 1260})
    write(gate.POLICY, {"revision": 1})
    snapshots = [{"target_release_id": f"clientflow-1.4.{i}-seq-{1250+i}",
                  "source_commit": "d" * 40, "bundle_sha256": "e" * 64}
                 for i in (5, 9)]
    write(gate.REGISTRY, {"archived_qualification_ids": [],
                          "releases": [{"snapshot": row, "release": {"status": "supported"}}
                                       for row in snapshots]})
    report = {"schema_version": 1, "kind": "exact_archive_candidate_preparation",
              "candidate_source_commit": SOURCE, "candidate_release_id": RID,
              "candidate_sha256": CANDIDATE, "canonical_build_run_id": 25,
              "audit_source_commit": AUDIT,
              "security_policy_sha256": hashlib.sha256((tmp_path / gate.POLICY).read_bytes()).hexdigest(),
              **dict.fromkeys(gate.TRUE_REPORT, True), **dict.fromkeys(gate.FALSE_REPORT, False),
              "pairs": [{"source_release_id": row["target_release_id"], "source_commit": row["source_commit"],
                         "source_bundle_sha256": row["bundle_sha256"], "candidate_id": RID,
                         "candidate_sha256": CANDIDATE, "test_bundle_sha256": "f" * 64, "status": "PASS",
                         **dict.fromkeys(gate.TRUE_PAIR, True),
                         "activation_verified": False, "direct_forward_certified": False}
                        for row in snapshots]}
    return tmp_path, report


def check(fixture):
    repo, report = fixture
    return gate.verify(report, repo=repo, source=SOURCE, candidate=CANDIDATE, build_run_id=25, audit=AUDIT)


def test_exact_matrix_passes_as_prerequisite_only(fixture):
    assert check(fixture) is None


@pytest.mark.parametrize("case", ["missing", "duplicate", "wrong_hash", "wrong_source", "wrong_build",
                                 "wrong_audit", "wrong_policy", "partial", "false_claim", "bool_run", "envelope"])
def test_matrix_denies_inexact_or_incomplete_evidence(fixture, case):
    _, report = fixture
    pairs = report["pairs"]
    if case == "missing":
        pairs.pop()
    elif case == "duplicate":
        pairs[1] = pairs[0].copy()
    elif case == "wrong_hash":
        pairs[0]["source_bundle_sha256"] = "0" * 64
    elif case == "wrong_source":
        report["candidate_source_commit"] = "0" * 40
    elif case == "wrong_build":
        report["canonical_build_run_id"] = 26
    elif case == "wrong_audit":
        report["audit_source_commit"] = SOURCE
    elif case == "wrong_policy":
        report["security_policy_sha256"] = "0" * 64
    elif case == "partial":
        pairs[0]["historical_failure_journal_verified"] = False
    elif case == "false_claim":
        report["promotion_authorized"] = True
    elif case == "bool_run":
        report["canonical_build_run_id"] = True
    else:
        pairs[1]["test_bundle_sha256"] = "0" * 64
    with pytest.raises(ValueError):
        check(fixture)


def test_resolve_ignores_failed_runs_and_checks_trusted_source(monkeypatch, tmp_path):
    name = "clientflow-candidate-preparation-" + SOURCE
    def artifact(run, ident):
        return {"id": ident, "name": name, "expired": False, "workflow_run": {"id": run}}
    run = {"id": 8, "path": gate.WORKFLOW, "head_branch": "main", "event": "workflow_run",
           "status": "completed", "conclusion": "success", "head_sha": AUDIT,
           "head_repository": {"full_name": gate.REPOSITORY}}
    def get(path):
        if path.startswith("actions/artifacts?"):
            return {"total_count": 2, "artifacts": [artifact(8, 11), artifact(9, 12)]}
        return run if path.endswith("/8") else {**run, "id": 9, "conclusion": "failure"}
    calls = []
    monkeypatch.setattr(gate, "git", lambda repo, *args: calls.append(args) or "same")
    assert gate.resolve(SOURCE, tmp_path, get=get) == {
        "matrix_run_id": 8, "matrix_artifact_id": 11, "matrix_audit_commit": AUDIT}
    assert ("merge-base", "--is-ancestor", SOURCE, AUDIT) in calls
    assert ("merge-base", "--is-ancestor", AUDIT, "HEAD") in calls
    monkeypatch.setattr(gate, "git", lambda repo, *args: args[-1])
    with pytest.raises(ValueError, match="producer changed"):
        gate.resolve(SOURCE, tmp_path, get=get)


def test_approval_workflow_requires_matrix_before_approval():
    from pathlib import Path
    import yaml
    root = Path(__file__).resolve().parents[2]
    workflow = yaml.safe_load((root / ".github/workflows/release-approve.yml").read_text())
    steps = workflow["jobs"]["approve"]["steps"]
    names = [s["name"] for s in steps]
    assert names.index("Verify exact successful compatibility matrix") < names.index(
        "Approve exact candidate with canonical source approval gate")
    assert workflow["jobs"]["approve"]["permissions"] == {"actions": "read", "contents": "read"}
