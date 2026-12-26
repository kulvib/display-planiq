"""I683: archived approval references and the single reviewed matrix recovery."""
from datetime import datetime, timezone
import hashlib
import json
import subprocess

import pytest
import yaml

from scripts import clientflow_release_reconcile as reconcile
from scripts import verify_clientflow_managed_archive as archive
from scripts.tests.test_clientflow_managed_archive import fixture
from service1.clientflow_rollback_archive_reference import load_reference

gate = reconcile.gate
RID = "clientflow-1.4.0-seq-1250"
HEAD = "b" * 40


def historical():
    registry, row, endpoints = fixture(release_id=RID)
    receipt = next(p for p in load_reference(registry)["verified"] if p["snapshot"] == row["snapshot"])
    release = next(v for k, v in endpoints.items() if "/releases/tags/" in k)
    release["id"] = receipt["github_release_id"]
    release["assets"][0]["id"] = receipt["asset_id"]
    endpoints[f"repos/{archive.REPOSITORY}/actions/workflows/release-approve.yml"] = {
        "path": ".github/workflows/release-approve.yml", "state": "active",
        "name": "Canonical ClientFlow release approval"}

    def get(path):
        if "/actions/runs/" in path:
            raise archive.MissingRun(int(path.rsplit("/", 1)[1]))
        return endpoints[path]

    return row, receipt, endpoints, get


@pytest.mark.parametrize("status,code,body,exc", [
    (404, 1, {"status": "404", "message": "Not Found"}, archive.MissingRun),
    (404, 1, {"message": "Not Found"}, archive.ArchiveDenied),
    (403, 1, {"status": "404", "message": "Not Found"}, archive.ArchiveDenied),
    (429, 1, {}, archive.ArchiveDenied), (500, 1, {}, archive.ArchiveDenied),
    (200, 0, {"id": 13}, None),
])
def test_exact_http_status_only(monkeypatch, status, code, body, exc):
    def respond(args, **kwargs):
        assert "--include" in args
        data = f"HTTP/2.0 {status} test\r\nX-Test: value\r\n\r\n".encode() + json.dumps(body).encode()
        return subprocess.CompletedProcess(args, code, data)

    monkeypatch.setattr(archive.subprocess, "run", respond)
    path = f"repos/{archive.REPOSITORY}/actions/runs/13"
    if exc:
        with pytest.raises(exc) as error:
            archive.api(path)
        assert type(error.value) is exc
    else:
        assert archive.api(path) == body


def test_fresh_bytes_required_after_missing_run(tmp_path, monkeypatch):
    row, proof, _, get = historical()
    actual = {k: proof[k] for k in ("manifest_sha256", "source_tree_sha256")}
    downloads = []

    def fetch(asset, path, size):
        downloads.append((asset, size))
        path.touch()

    monkeypatch.setattr(archive, "verify_download", lambda *args: actual)
    assert archive.verify_one(row, tmp_path, get=get, fetch=fetch) == proof
    assert downloads == [(796966550, 223897600)]
    actual["manifest_sha256"] = "0"*64
    with pytest.raises(archive.ArchiveDenied, match="Fresh bytes"):
        archive.verify_one(row, tmp_path, get=get, fetch=fetch)
    assert not list(tmp_path.iterdir())
    with pytest.raises(archive.MissingRun):
        archive.metadata(row, get)


@pytest.mark.parametrize("field", ["approval_run_id", "installer_sha256", "asset", "release", "workflow", "tag"])
def test_missing_run_cannot_admit_changed_identity(field):
    row, _, endpoints, get = historical()
    release = next(v for k, v in endpoints.items() if "/releases/tags/" in k)
    if field == "asset":
        release["assets"][0]["id"] += 1
    elif field == "release":
        release["id"] += 1
    elif field == "tag":
        next(v for k,v in endpoints.items() if "/git/ref/" in k)["object"]["sha"] = HEAD
    elif field == "workflow":
        next(v for k,v in endpoints.items() if "/actions/workflows/" in k)["state"] = "disabled_manually"
    elif field == "approval_run_id":
        row["approval"][field] += 1
    else:
        row["approval"][field] = "f"*64
    with pytest.raises(ValueError):
        archive.registered_metadata(row, get)


def test_failed_live_approval_and_unavailable_transport_do_not_replay():
    row, _, endpoints, _ = historical()
    next(v for k,v in endpoints.items() if "/actions/runs/" in k)["conclusion"] = "failure"
    with pytest.raises(archive.ArchiveDenied, match="provenance"):
        archive.registered_metadata(row, endpoints.__getitem__)

    def outage(path):
        if "/actions/runs/" in path:
            raise TimeoutError
        return endpoints[path]

    with pytest.raises(TimeoutError):
        archive.registered_metadata(row, outage)


def test_continuity_is_one_exact_blob_transition(monkeypatch):
    content = (gate.ROOT / gate.VERIFIER_PATH).read_bytes()
    from scripts import clientflow_release_reconcile as coordinator
    reader = hashlib.sha1(b"blob %d\0" % len(content) + content).hexdigest()
    assert reader == coordinator.REGISTRATION_READER
    assert gate.REVIEWED_VERIFIER == "6ed60661fe36b14a8c9f22c65385c494afe90fc5"
    objects = {gate.RECOVERY_SOURCE + ":" + gate.VERIFIER_PATH: gate.PREVIOUS_VERIFIER,
               HEAD + ":" + gate.VERIFIER_PATH: gate.REVIEWED_VERIFIER, "HEAD": HEAD}
    monkeypatch.setattr(gate.matrix, "git", lambda repo, *args: objects.get(args[-1], "f"*40))
    gate.require_candidate_continuity(gate.ROOT, gate.RECOVERY_SOURCE, HEAD)
    objects[HEAD + ":" + gate.VERIFIER_PATH] = reader
    with pytest.raises(ValueError, match="Candidate inputs"):
        gate.require_candidate_continuity(gate.ROOT, gate.RECOVERY_SOURCE, HEAD)
    objects[HEAD + ":" + gate.VERIFIER_PATH] = gate.REVIEWED_VERIFIER
    with pytest.raises(ValueError):
        gate.require_candidate_continuity(gate.ROOT, "a"*40, HEAD)
    for path in gate.CONTINUITY_PATHS:
        key = HEAD + ":" + path
        original = objects.get(key, "f"*40)
        objects[key] = "0"*40
        with pytest.raises(ValueError, match="Candidate inputs"):
            gate.require_candidate_continuity(gate.ROOT, gate.RECOVERY_SOURCE, HEAD)
        objects[key] = original


def failed_run():
    prefix = f"actions/runs/{gate.FAILED_MATRIX}"
    steps = [{"name": "setup", "conclusion": "success"} for _ in range(11)]
    for i, name in enumerate(("Download exact reproducible unapproved handoff",
                              "Download and independently verify approved source archives",
                              "Exercise actual historical updater code without credentials",
                              "Preserve non-authorizing preparation evidence"), start=4):
        steps[i]["name"] = name
    steps[5]["conclusion"], steps[6]["conclusion"] = "failure", "skipped"
    return {prefix: {"id": gate.FAILED_MATRIX, "head_sha": gate.RECOVERY_SOURCE,
                     "event": "workflow_dispatch", "head_branch": "main", "run_attempt": 1,
                     "head_repository": {"full_name": gate.REPO}, "status": "completed",
                     "conclusion": "failure", "path": ".github/workflows/" + gate.MATRIX,
                     "updated_at": "2026-12-26T18:43:09Z"},
            prefix + "/jobs?filter=all&per_page=100": {"total_count": 1, "jobs": [{
                "id": 160751045396, "name": "verify", "run_id": gate.FAILED_MATRIX, "steps": steps,
                "status": "completed", "conclusion": "failure"}]},
            prefix + "/artifacts?per_page=100": {"total_count": 0, "artifacts": []}}


def test_failure_must_precede_comparison_and_produce_nothing(monkeypatch):
    data = failed_run()
    monkeypatch.setattr(gate, "api", data.__getitem__)
    gate.require_failed_matrix()
    run, jobs, artifacts = data.values()
    for item, key, wrong in [(run, "run_attempt", 2), (run, "head_sha", HEAD),
                             (jobs["jobs"][0]["steps"][6], "conclusion", "failure"),
                             (artifacts, "artifacts", [{"id": 7}])]:
        old = item[key]
        item[key] = wrong
        with pytest.raises(ValueError):
            gate.require_failed_matrix()
        item[key] = old


def test_explicit_recovery_uses_failed_matrix_journal_only_once(monkeypatch):
    data = failed_run()
    monkeypatch.setattr(gate, "api", data.__getitem__)
    monkeypatch.setattr(gate, "require_recovery_build", lambda: None)
    monkeypatch.setattr(gate, "main_head", lambda: HEAD)
    monkeypatch.setattr(gate.matrix, "git", lambda *args: gate.REVIEWED_VERIFIER)
    monkeypatch.setattr(gate, "attempt_inventory", lambda wf: [{"total_count": 0, "workflow_runs": []}])
    build = {"id": gate.RECOVERY_BUILD, "head_sha": gate.RECOVERY_SOURCE}
    failed = next(iter(data.values()))
    now = datetime(2026, 12, 26, 19, 0, tzinfo=timezone.utc)

    def plan(rows):
        return reconcile.recovery_matrix(build, rows, HEAD, now)

    monkeypatch.setenv("GITHUB_EVENT_NAME", "schedule")
    assert plan([failed]) == "WAIT_EXPLICIT_1274_RECOVERY"
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    intent = plan([failed])
    assert intent["intent_name"].endswith("-51991646552")
    assert intent["inputs"] == {"build_run_id": gate.RECOVERY_BUILD}
    later = dict(failed, id=gate.FAILED_MATRIX+1, head_sha=HEAD, status="in_progress")
    assert plan([failed, later]) is False
    for rows in ([], [failed, later, later], [failed, dict(later, status="completed")],
                 [failed, dict(later, run_attempt=2)]):
        with pytest.raises(ValueError):
            plan(rows)
    monkeypatch.setattr(gate, "existing_attempt", lambda *args: True)
    with pytest.raises(ValueError, match="Downstream"):
        plan([failed])


def test_rehearsal_is_read_only_and_separate_from_canonical_proof():
    w = yaml.safe_load((gate.ROOT / ".github/workflows/release-archive-audit.yml").read_text())
    assert w["permissions"] == {"actions": "read", "contents": "read"}
    job = w["jobs"]["rehearse-1274"]
    assert "pull_request" in job["if"] and gate.RECOVERY_SOURCE in job["if"]
    assert "permissions" not in job
    assert not any("upload-artifact" in s.get("uses", "") for s in job["steps"])
    assert all(not step["with"]["persist-credentials"] for step in job["steps"]
               if "checkout@" in step.get("uses", ""))
    last = job["steps"][-1]
    assert "env" not in last and "token" not in last["run"].lower()
    assert gate.RECOVERY_CANDIDATE in last["run"]


def test_original_build_and_only_one_successful_matrix(monkeypatch):
    data = failed_run()
    failed = next(iter(data.values()))
    retry = dict(failed, id=gate.FAILED_MATRIX+7, head_sha=HEAD, conclusion="success")
    build = dict(retry, id=gate.RECOVERY_BUILD, head_sha=gate.RECOVERY_SOURCE,
                 path=".github/workflows/" + gate.BUILD, display_title="ClientFlow build " + gate.RECOVERY_RID)
    item = {"id": 17928776054, "workflow_run": {"id": gate.RECOVERY_BUILD},
            "name": "clientflow-reproducible-unapproved-" + gate.RECOVERY_SOURCE, "expired": False,
            "digest": "sha256:273e35b2188dbeaebeaef1b77571cb9f80046be878f3d5a96701f88d986a3a90"}
    data[f"actions/runs/{gate.RECOVERY_BUILD}"] = build
    data[f"actions/runs/{gate.RECOVERY_BUILD}/artifacts?per_page=100"] = {"total_count": 1, "artifacts": [item]}
    runs = {"total_count": 2, "workflow_runs": [failed, retry]}
    data[f"actions/workflows/{gate.MATRIX}/runs?branch=main&per_page=100"] = runs
    record = {"schema_version": 1, "reproducible": True, "source_commit": gate.RECOVERY_SOURCE,
              "release_id": gate.RECOVERY_RID, "version": "1.4.24", "artifacts": {
                  gate.RECOVERY_RID + "-candidate.tar": {"size": 1, "sha256": gate.RECOVERY_CANDIDATE},
                  "clientflow-installer-1.4.24.pyz": {"size": 2, "sha256": gate.RECOVERY_INSTALLER}}}
    monkeypatch.setattr(gate, "api", data.__getitem__)
    monkeypatch.setattr(gate, "metadata", lambda *args: (record, None, 17927913479))
    monkeypatch.setattr(gate.matrix, "git", lambda *args: gate.REVIEWED_VERIFIER)

    def verify():
        gate.require_recovered_matrix(gate.RECOVERY_SOURCE, HEAD, retry["id"],
                                      gate.RECOVERY_BUILD, gate.RECOVERY_CANDIDATE)

    verify()
    for obj, key, wrong in [(item, "expired", True), (item, "digest", "sha256:" + "0"*64),
                            (retry, "run_attempt", 2), (build, "id", 1), (record, "reproducible", False)]:
        old = obj[key]
        obj[key] = wrong
        with pytest.raises(ValueError):
            verify()
        obj[key] = old
    runs["workflow_runs"].append(dict(retry, id=retry["id"]+1))
    runs["total_count"] += 1
    with pytest.raises(ValueError, match="inventory"):
        verify()


@pytest.mark.parametrize("sequence", [1257, 1258, 1259])
def test_independent_historical_audits_survive_missing_runs_only(monkeypatch, sequence):
    from importlib import import_module

    audit = import_module(f"scripts.verify_clientflow_{sequence}_archive")
    proof = audit.historical.receipt(audit.TARGET)
    assert proof["target"]["asset_id"] == audit.EXPECTED_METADATA["asset_id"]
    monkeypatch.setattr(audit, "require_reviewed_ancestry" if sequence == 1257 else "require_ancestry",
                        lambda: HEAD)
    monkeypatch.setattr(audit, "git", lambda *args: "75ff53313cbe13dd6d9b18c3cc95f1edd642b34a")
    seen = []

    def get(path):
        if "/actions/runs/" in path:
            run_id = int(path.rsplit("/", 1)[1])
            seen.append(run_id)
            raise archive.MissingRun(run_id)
        return {"path": ".github/workflows/" + path.split("/")[-1], "state": "active"}

    assert audit.verify_provenance(get) == HEAD
    assert set(seen) == {n for k,n in proof.items() if k.endswith("_run_id")}
    with pytest.raises(ValueError):
        audit.verify_provenance(lambda path: {"conclusion": "failure"})
    monkeypatch.setattr(audit, "BUILD_RUN", 123)
    with pytest.raises(ValueError, match="producer identities"):
        audit.verify_provenance(get)
