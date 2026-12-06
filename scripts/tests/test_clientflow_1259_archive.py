"""Read-only exact 1259 archive proof; never grant operational authority."""
from copy import deepcopy
from pathlib import Path

import pytest
import yaml

from scripts import verify_clientflow_1259_archive as review
from scripts import verify_clientflow_managed_archive as audit

ROOT = Path(__file__).resolve().parents[2]


def test_exact_scope_preserves_all_retained_releases():
    rows, refs = review.scope()
    assert [r["snapshot"]["target_release_sequence"] for r in rows] == [1255, 1257, 1258, 1259]
    assert rows[-1] == review.TARGET
    assert review.RID not in refs
    assert all(r["snapshot"]["target_release_id"] in refs for r in rows[:-1])


def test_archive_uses_exact_approval_dispatch_and_rechecks(tmp_path, monkeypatch):
    metadata = dict(review.EXPECTED_METADATA)
    calls = []

    def observe_metadata(row, get, *, approval_workflow_sha):
        assert row == review.TARGET and approval_workflow_sha == review.APPROVAL_SHA
        calls.append(approval_workflow_sha)
        return dict(metadata)

    monkeypatch.setattr(review, "metadata", observe_metadata)
    monkeypatch.setattr(review, "verify_download", lambda *args: {
        "manifest_sha256": "a" * 64, "source_tree_sha256": "b" * 64})

    def fetch(asset, destination, size):
        assert asset == 841008481 and size == 224296960
        destination.write_bytes(b"fixture")

    proof = review.observe(review.TARGET, tmp_path, {}, fetch=fetch)
    assert calls == [review.APPROVAL_SHA, review.APPROVAL_SHA]
    assert proof["downloaded_bytes_verified"] is True
    assert proof["snapshot"] == review.TARGET["snapshot"]
    altered = deepcopy(review.TARGET)
    altered["approval"]["approval_run_id"] += 1
    with pytest.raises(audit.ArchiveDenied, match="exact approval"):
        review.archive_metadata(altered)
    metadata["asset_id"] += 1
    with pytest.raises(audit.ArchiveDenied, match="metadata differs"):
        review.observe(review.TARGET, tmp_path, {}, fetch=fetch)


def test_archive_workflow_is_read_only_and_credential_free_for_reconstruction():
    workflow = yaml.safe_load((ROOT / ".github/workflows/release-archive-audit.yml").read_text())
    assert workflow["permissions"] == {"contents": "read", "actions": "read"}
    job = workflow["jobs"]["verify-approved-1259"]
    assert job["steps"][0]["with"]["fetch-depth"] == 0
    assert job["steps"][0]["with"]["persist-credentials"] is False
    assert "env" not in job["steps"][2]
    assert job["steps"][3]["with"]["path"] == "${{ runner.temp }}/APPROVED_1259_ARCHIVE_EVIDENCE.json"
    assert job["steps"][3]["with"]["if-no-files-found"] == "error"
    assert "rotation_authorized" in review.AUTHORITY
    assert "deployment_authorized" in review.AUTHORITY
    assert "direct_forward_certified" in review.AUTHORITY
    assert review.SOURCE == review.APPROVAL_SHA == review.ARCHIVE_SHA == review.MATRIX_SHA
