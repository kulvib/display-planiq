"""Independent rollback references do not derive trust from retention or clients."""
from copy import deepcopy

import pytest

from service1.clientflow_managed_release_registry import load_registry
from service1.clientflow_retention_archive_reference import ArchiveReferenceDenied
from service1.clientflow_rollback_archive_reference import load_reference, verify_audit_rows


def test_current_reference_covers_all_registered_immutable_releases():
    registry = load_registry()
    reference = load_reference(registry)
    assert {r["snapshot"]["target_release_id"] for r in reference["verified"]} == {
        r["snapshot"]["target_release_id"] for r in registry["releases"]}
    closed = deepcopy(registry)
    closed["active"]["enabled"] = False
    assert load_reference(closed) == reference
    assert any(r["snapshot"]["target_release_sequence"] == 1255 for r in reference["verified"])


def test_reference_rejects_modified_file(monkeypatch, tmp_path):
    from service1 import clientflow_rollback_archive_reference as archive
    path = tmp_path / "reference.json"
    path.write_bytes(archive.REFERENCE_PATH.read_bytes() + b"\n")
    monkeypatch.setattr(archive, "REFERENCE_PATH", path)
    with pytest.raises(ArchiveReferenceDenied, match="digest differs"):
        load_reference(load_registry())


def test_independent_audit_exact_pair_and_manifest_comparison():
    registry = load_registry()
    reference = load_reference(registry)
    rows = reference["verified"][-2:]
    ids = {r["snapshot"]["target_release_id"] for r in rows}
    audit = {"repository": reference["repository"], "independent_github_bytes_observed": True,
             "deletion_authorized": False, "verified": rows}
    verify_audit_rows(registry, audit, expected_ids=ids)
    for field in ("manifest_sha256", "source_tree_sha256", "asset_id"):
        altered = deepcopy(audit)
        altered["verified"][0][field] = "0"*64 if field != "asset_id" else 1
        with pytest.raises(ArchiveReferenceDenied, match="bytes differ"):
            verify_audit_rows(registry, altered, expected_ids=ids)
    with pytest.raises(ArchiveReferenceDenied):
        verify_audit_rows(registry, {**audit, "verified": rows[:1]}, expected_ids=ids)
