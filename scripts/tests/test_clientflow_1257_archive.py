"""Closed 1257 archive evidence never creates operational authority."""
from copy import deepcopy
from pathlib import Path

import pytest
import yaml

from scripts import verify_clientflow_1257_archive as review
from scripts import verify_clientflow_managed_archive as audit
from scripts.tests.test_clientflow_managed_archive import fixture

ROOT = Path(__file__).resolve().parents[2]


def test_distinct_approval_dispatch_must_be_explicit_and_main():
    _, row, endpoints = fixture()
    endpoint = next(k for k in endpoints if "/actions/runs/" in k)
    endpoints[endpoint]["head_sha"] = review.APPROVAL_SHA
    endpoints[endpoint]["head_branch"] = "main"
    with pytest.raises(audit.ArchiveDenied):
        audit.metadata(row, endpoints.__getitem__)
    assert audit.metadata(row, endpoints.__getitem__, approval_workflow_sha=review.APPROVAL_SHA)["asset_id"] == 101
    endpoints[endpoint]["head_branch"] = "feature"
    with pytest.raises(audit.ArchiveDenied):
        audit.metadata(row, endpoints.__getitem__, approval_workflow_sha=review.APPROVAL_SHA)


def test_closed_scope_keeps_existing_registry_unchanged():
    registry = review.load_registry()
    before = deepcopy(registry)
    rows, refs = review.scope()
    assert [row["snapshot"]["target_release_sequence"] for row in rows] == [1255, 1256, 1257]
    assert review.RID not in refs
    from service1.clientflow_fleet_review_chain import historical_base_for
    assert historical_base_for(registry)["active"]["target_release_id"] == review.RID
    assert review.load_registry() == before
    assert review.TARGET["snapshot"]["source_commit"] == review.SOURCE
    assert review.SOURCE != review.APPROVAL_SHA != review.ARCHIVE_SHA
    assert "release" not in review.TARGET


def test_new_archive_observation_requires_exact_asset_and_rechecks(tmp_path, monkeypatch):
    metadata = dict(review.EXPECTED_METADATA)
    monkeypatch.setattr(review, "metadata", lambda *args, **kwargs: dict(metadata))
    monkeypatch.setattr(review, "verify_download", lambda *args: {
        "manifest_sha256": "a" * 64, "source_tree_sha256": "b" * 64})
    calls = []
    def fetch(asset, destination, size):
        calls.append((asset, size))
        destination.write_bytes(b"fixture")
    result = review.observe(review.TARGET, tmp_path, {}, fetch=fetch)
    assert calls == [(836339001, 224286720)]
    assert result["downloaded_bytes_verified"] is True
    assert result["snapshot"] == review.TARGET["snapshot"]
    metadata["asset_id"] += 1
    with pytest.raises(audit.ArchiveDenied, match="identity differs"):
        review.observe(review.TARGET, tmp_path, {}, fetch=fetch)
    assert len(calls) == 1
    metadata.update(review.EXPECTED_METADATA)
    def change(asset, destination, size):
        fetch(asset, destination, size)
        metadata["asset_id"] += 1
    with pytest.raises(audit.ArchiveDenied, match="changed during download"):
        review.observe(review.TARGET, tmp_path, {}, fetch=change)


def test_audit_has_no_write_authority_and_only_uploads_json():
    workflow = yaml.safe_load((ROOT / ".github/workflows/release-archive-audit.yml").read_text())
    assert workflow["permissions"] == {"contents": "read", "actions": "read"}
    job = workflow["jobs"]["verify-corrected-1257"]
    assert job["steps"][0]["with"]["fetch-depth"] == 0
    assert job["steps"][0]["with"]["persist-credentials"] is False
    assert "env" not in job["steps"][2]
    assert job["steps"][3]["with"]["path"] == "${{ runner.temp }}/CORRECTED_1257_ARCHIVE_EVIDENCE.json"
    assert job["steps"][3]["with"]["if-no-files-found"] == "error"
    source = (ROOT / "scripts/verify_clientflow_1257_archive.py").read_text()
    assert "require_reviewed_ancestry()" in source
    assert "export_reviewed_runtime(source_root)" in source
    assert "historical_comparison(source_root, path, proof)" in source
    assert '"rotation_authorized": False' in source
    assert '"direct_forward_certified": False' in source
    assert '"actual_client_rollback_verified": False' in source
    assert "propose_successor(" not in source


def test_historical_audits_survive_exact_closed_corrective_registry(monkeypatch):
    from scripts import review_clientflow_1257_correction as correction
    from service1.clientflow_rollback_archive_reference import load_reference
    old = correction.pinned_1256_registry()
    plan = correction.compile_review(registry=old)
    draft = plan["registry_draft"]
    monkeypatch.setattr(correction, "load_registry", lambda: deepcopy(draft))
    monkeypatch.setattr(review, "load_registry", lambda: deepcopy(draft))
    monkeypatch.setattr(audit, "load_registry", lambda: deepcopy(draft))
    assert correction.compile_review() == plan
    assert correction.reviewed_1256_registry(draft) == old
    assert audit.next_review_registry_pair()[1] == old
    assert audit.reviewed_1254_archive_registry()["active"]["revision"] == 4
    rows, refs = review.scope()
    assert [row["snapshot"]["target_release_sequence"] for row in rows] == [1255, 1256, 1257]
    assert refs == {row["snapshot"]["target_release_id"]: row for row in load_reference(old)["verified"]}
    assert load_reference(draft)["verified"][-1]["asset_id"] == 836339001
    for altered in ({**draft, "active": {**draft["active"], "enabled": True}},
                    {**draft, "retained_release_ids": old["retained_release_ids"]},
                    {**draft, "transitions": draft["transitions"][:-1]}):
        monkeypatch.setattr(audit, "load_registry", lambda: altered)
        with pytest.raises(ValueError):
            audit.next_review_registry_pair()
        with pytest.raises(ValueError):
            correction.reviewed_1256_registry(altered)


def test_historical_runtime_export_and_worker_use_pinned_commit(tmp_path, monkeypatch):
    import os
    import subprocess

    repo = tmp_path / "repo"
    repo.mkdir()
    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()
    git("init", "-q")
    git("config", "user.name", "Historical Fixture")
    git("config", "user.email", "historical@example.invalid")
    package = repo / "client/release/lib/clientflow_release"
    package.mkdir(parents=True)
    fmt = repo / "backend/clientflow_release_format"
    fmt.mkdir(parents=True)
    for path in (package / "__init__.py", package / "transaction.py",
                 package / "runtime_prepare.py", package / "runtime_record_evidence.py",
                 fmt / "__init__.py", fmt / "archive.py"):
        path.write_text("")
    worker_module = package / "local_retention.py"
    worker_module.write_text(
        "def reconstruct_runtime_reference(path, proof, **kwargs):\n"
        "    return proof['snapshot']\n"
        "def compare_reconstructed_runtimes(first, second):\n"
        "    assert first == second\n"
        "    return {'release_id': first['target_release_id'], "
        "'bundle_sha256': first['bundle_sha256'], "
        "'deletion_authorized': False, 'historical_fixture': True}\n")
    git("add", ".")
    git("commit", "-qm", "approved runtime")
    historical = git("rev-parse", "HEAD")
    worker_module.write_text("raise RuntimeError('current runtime must not execute')\n")
    git("add", ".")
    git("commit", "-qm", "later runtime")
    monkeypatch.setattr(review, "ROOT", repo)
    monkeypatch.setattr(review, "SOURCE", historical)
    monkeypatch.setattr(review, "ARCHIVE_SHA", historical)
    assert review.require_reviewed_ancestry() == git("rev-parse", "HEAD")
    exported = tmp_path / "exported"
    exported.mkdir()
    assert review.export_reviewed_runtime(exported) == 7
    assert (exported / worker_module.relative_to(repo)).read_bytes() == subprocess.check_output(
        ["git", "-C", str(repo), "show", historical + ":" + worker_module.relative_to(repo).as_posix()])
    bundle = tmp_path / "fixture.tar"
    bundle.touch()
    proof = {"snapshot": {"target_release_id": review.RID, "bundle_sha256": "a" * 64}}
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    if os.geteuid() != 0:
        assert review.historical_comparison(exported, bundle, proof)["historical_fixture"] is True
        assert not list(exported.rglob("__pycache__"))
    with pytest.raises(audit.ArchiveDenied, match="Private empty"):
        review.export_reviewed_runtime(exported)
    (fmt / "archive.py").write_text("changed format")
    with pytest.raises(audit.ArchiveDenied, match="ancestry or runtime code changed"):
        review.require_reviewed_ancestry()
