"""Actual reviewed registry and permanent archive metadata; no live writes."""
import hashlib
import json
from pathlib import Path
from copy import deepcopy

import pytest

from scripts.tests.qualification_registry_fixture import baseline_registry, pre_rotation_registry
from service1.clientflow_managed_release_registry import load_registry, release_record, RegistryDenied
from service1.clientflow_qualification_planning import registered_qualification, qualification_pending, propose_qualification
from service1.clientflow_archive_retention_review import review_archive_retention

ROOT = Path(__file__).resolve().parents[2]


def test_registration_appends_exact_approved_candidate_only():
    old, registry = baseline_registry(), pre_rotation_registry()
    assert registry["active"] == old["active"]
    assert registry["retained_release_ids"] == old["retained_release_ids"]
    assert registry["releases"][:-1] == old["releases"]
    assert registry["transitions"][:-1] == old["transitions"]
    assert qualification_pending(registry)
    source, target, revision = registered_qualification(registry)
    assert source == old["releases"][-1]
    assert revision == 4
    lock = json.loads((ROOT / "backend/service1/clientflow_1253_qualification_approval.json").read_text())
    assert lock["github_asset_id"] == 805999789
    assert lock["archive_run_id"] == 46189671647
    assert lock["release_build_run_id"] == 46188835480
    assert target["snapshot"] == {
        "target_release_id": lock["release_id"], "target_version": lock["version"],
        "target_release_sequence": lock["release_sequence"], "bundle_sha256": lock["approved_bundle_sha256"],
        "bundle_size": lock["approved_bundle_size"], "release_approval_reference": lock["approval_reference"],
        "release_candidate_sha256": lock["candidate_sha256"], "source_commit": lock["source_commit"],
    }
    assert target["approval"] == {k: lock[k] for k in ("approval_run_id", "github_release_tag", "installer_sha256")}
    assert target["release"]["min_current_version"] == target["release"]["max_current_version"] == "1.4.2"
    assert target["release"]["installable"] is target["release"]["rollback_allowed"] is False


def test_pending_qualification_holds_all_four_archives_and_blocks_new_plan():
    registry = pre_rotation_registry()
    source, target, revision = registered_qualification(registry)
    archive = {row["snapshot"]["target_release_id"]: row["snapshot"] for row in registry["releases"]}
    render = {rid: archive[rid] for rid in registry["retained_release_ids"]}
    result = review_archive_retention(registry, installed={3: source["snapshot"]["target_release_id"]},
        verified_render=render, verified_archive=archive, required_artifacts=[], security_policy={
            "minimum_safe_release_sequence": 1239, "revoked_release_ids": []},
        inventory_complete=True, pending_recovery_ids=[], unclassified_archive_tags=[], database_blockers=[])
    assert set(result["protected_archive_ids"]) == set(archive)
    assert "qualification_pending_no_archive_deletion" in result["blockers"]
    assert not result["review_only_assets"] and not result["deletion_authorized"]
    with pytest.raises(RegistryDenied, match="Existing qualification"):
        propose_qualification(registry, control=None, candidate=None, client_id=3,
            database=None, verified_render=None, verified_archive=None, security_policy=None,
            free_bytes=0, reserve_bytes=0)


def test_current_registry_archives_1253_without_rewriting_history():
    from service1.clientflow_managed_release_registry import validate_successor_registry
    prior, current = pre_rotation_registry(), load_registry()
    assert current["active"]["enabled"] is True
    closed = {**current, "active": {**current["active"], "enabled": False}}
    assert validate_successor_registry(prior, closed) == closed
    assert current["archived_qualification_ids"] == ["clientflow-1.4.3-seq-1253"]
    assert current["retained_release_ids"] == [
        "clientflow-1.4.1-seq-1251", "clientflow-1.4.2-seq-1252", "clientflow-1.4.4-seq-1254"]
    assert not qualification_pending(current)
    assert release_record(current, current["archived_qualification_ids"][0]) == release_record(
        prior, current["archived_qualification_ids"][0])
