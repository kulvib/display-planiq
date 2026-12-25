from copy import deepcopy
from io import BytesIO
from pathlib import Path

import pytest

from scripts import verify_clientflow_managed_archive as audit


def fixture(*, release_id=None):
    """Use the current register, selecting an exact ID for historical tests."""
    registry = audit.load_registry()
    row = (registry["releases"][-1] if release_id is None
           else audit.release_record(registry, release_id))
    snap, approval = row["snapshot"], row["approval"]
    tag = approval["github_release_tag"]
    prefix = f"repos/{audit.REPOSITORY}"
    endpoints = {
        f"{prefix}/releases/tags/{tag}": {
            "id": 100, "tag_name": tag, "prerelease": True, "draft": False,
            "target_commitish": snap["source_commit"],
            "assets": [{"id": 101, "name": f"clientflow-approved-{snap['target_version']}-{snap['target_release_sequence']}.tar",
                        "state": "uploaded", "size": snap["bundle_size"],
                        "digest": "sha256:" + snap["bundle_sha256"]}]},
        f"{prefix}/git/ref/tags/{tag}": {
            "ref": f"refs/tags/{tag}",
            "object": {"type": "commit", "sha": snap["source_commit"]}},
        f"{prefix}/actions/runs/{approval['approval_run_id']}": {
            "id": approval["approval_run_id"], "head_sha": snap["source_commit"],
            "path": ".github/workflows/release-approve.yml", "event": "workflow_dispatch",
            "status": "completed", "conclusion": "success",
            "head_repository": {"full_name": audit.REPOSITORY}},
        f"{prefix}/releases?per_page=100&page=1": [
            {"tag_name": tag}, {"tag_name": "clientflow-1.3.47-1248-approved-transport"},
            {"tag_name": "runtime-inputs-1251-transport"}],
    }
    return registry, row, endpoints


def test_metadata_requires_actual_tag_and_approval():
    _, row, endpoints = fixture()
    assert audit.metadata(row, endpoints.__getitem__)["asset_id"] == 101
    for key, field, value in [
        ("releases/tags/", "target_commitish", "main"),
        ("git/ref/tags/", "object", {"type": "commit", "sha": "0"*40}),
        ("actions/runs/", "conclusion", "failure"),
        ("actions/runs/", "head_repository", {"full_name": "other/repo"}),
    ]:
        changed = deepcopy(endpoints)
        endpoint = next(k for k in changed if key in k)
        changed[endpoint][field] = value
        with pytest.raises(ValueError):
            audit.metadata(row, changed.__getitem__)


def test_verified_download_matches_all_locked_fields(monkeypatch):
    _, row, _ = fixture()
    snap, approval = row["snapshot"], row["approval"]
    manifest = dict(release_id=snap["target_release_id"], version=snap["target_version"],
        release_sequence=snap["target_release_sequence"],
        source={"commit": snap["source_commit"], "dirty": False},
        release_approval={"reference": snap["release_approval_reference"],
                          "candidate_sha256": snap["release_candidate_sha256"]},
        fresh_installer={"sha256": approval["installer_sha256"]},
        payload={"root": "fixture"})
    monkeypatch.setattr(audit, "open_verified_bundle_structure",
                        lambda *a, **k: (manifest, None, snap["bundle_size"], snap["bundle_sha256"], BytesIO()))
    monkeypatch.setattr(audit, "payload_source_tree_sha256", lambda *a, **k: "a"*64)
    proof = audit.verify_download(Path("unused"), row)
    assert proof["source_tree_sha256"] == "a"*64
    assert len(proof["manifest_sha256"]) == 64
    manifest["fresh_installer"]["sha256"] = "0"*64
    with pytest.raises(audit.ArchiveDenied):
        audit.verify_download(Path("unused"), row)


def test_archive_rechecks_identity_and_cleans_stage(tmp_path, monkeypatch):
    _, row, endpoints = fixture()
    monkeypatch.setattr(audit, "verify_download", lambda *a: {"source_tree_sha256": "a"*64, "manifest_sha256": "b"*64})
    def fetch(asset, path, size):
        assert asset == 101
        path.write_bytes(b"synthetic")
    result = audit.verify_one(row, tmp_path, get=endpoints.__getitem__, fetch=fetch)
    assert result["downloaded_bytes_verified"]
    assert result["source_tree_sha256"] == "a"*64 and result["manifest_sha256"] == "b"*64
    assert not list(tmp_path.iterdir())
    def change(asset, path, size):
        fetch(asset, path, size)
        endpoint = next(k for k in endpoints if "/releases/tags/" in k)
        endpoints[endpoint]["assets"][0]["id"] = 102
    with pytest.raises(audit.ArchiveDenied):
        audit.verify_one(row, tmp_path, get=endpoints.__getitem__, fetch=change)
    assert not list(tmp_path.iterdir())


def test_legacy_inventory_is_not_deletion_authority(monkeypatch):
    registry, row, endpoints = fixture()
    monkeypatch.setattr(audit, "verify_download", lambda *a: {"source_tree_sha256": "a"*64, "manifest_sha256": "b"*64})
    def fetch(asset, path, size):
        path.write_bytes(b"synthetic")
    result = audit.audit(registry, release_ids=[row["snapshot"]["target_release_id"]],
                         get=endpoints.__getitem__, fetch=fetch)
    assert result["unclassified_approved_archive_tags"] == ["clientflow-1.3.47-1248-approved-transport"]
    assert not any(result[k] for k in ("deletion_authorized", "publication_authorized",
                                       "promotion_authorized", "deployment_authorized"))
    with pytest.raises(audit.ArchiveDenied):
        audit.audit(registry, release_ids=["unknown"], get=endpoints.__getitem__, fetch=fetch)


def test_default_audit_verifies_pending_candidate_as_well_as_retained(monkeypatch):
    from service1.clientflow_qualification_planning import registered_qualification
    from scripts.tests.qualification_registry_fixture import pre_rotation_registry
    registry = pre_rotation_registry()
    _, candidate, _ = registered_qualification(registry)
    seen = []
    tags = [row["approval"]["github_release_tag"] for row in registry["releases"]]
    monkeypatch.setattr(audit, "inventory", lambda *a: {
        "registered_archive_tags": tags, "unclassified_approved_archive_tags": []})
    def verify(row, directory, **kwargs):
        seen.append(row["snapshot"]["target_release_id"])
        return {"downloaded_bytes_verified": True, "snapshot": row["snapshot"]}
    monkeypatch.setattr(audit, "verify_one", verify)
    result = audit.audit(registry)
    assert seen == registry["retained_release_ids"] + [candidate["snapshot"]["target_release_id"]]
    assert len(result["verified"]) == 4
    assert not result["deletion_authorized"]


def test_actual_1254_successor_review_uses_all_five_verified_snapshots(monkeypatch, tmp_path):
    import shutil
    # Match the historical registry fixture with its exact on-disk selector.
    source = tmp_path / "backend/service1"
    shutil.copytree(audit.ROOT / "backend/service1", source)
    (source / "clientflow_closed_selection.json").unlink()
    shutil.copyfile(source / "clientflow_release_catalog_1255_closed.stage.json",
                    source / "clientflow_release_catalog.json")
    from scripts.tests.qualification_registry_fixture import pre_rotation_registry
    registry = pre_rotation_registry()
    candidate = audit.pinned_json(audit.ROOT, audit.SUCCESSOR_FILE, audit.SUCCESSOR_SHA256)
    rows = registry["releases"] + [candidate]
    seen = []
    tags = [r["approval"]["github_release_tag"] for r in rows]
    monkeypatch.setattr(audit, "inventory", lambda *a: {
        "registered_archive_tags": tags, "unclassified_approved_archive_tags": []})
    def verify(row, directory, **kwargs):
        seen.append(row["snapshot"]["target_release_id"])
        return {"downloaded_bytes_verified": True, "snapshot": row["snapshot"]}
    monkeypatch.setattr(audit, "verify_one", verify)
    result = audit.review_successor(tmp_path)
    assert seen == [r["snapshot"]["target_release_id"] for r in rows]
    assert result["proposal"]["registry"]["retained_release_ids"] == [
        "clientflow-1.4.1-seq-1251", audit.STABLE, audit.INCOMING]
    assert result["proposal"]["archived_qualification_ids"] == [audit.QUALIFICATION]
    assert result["proposal"]["registry"]["active"]["enabled"] is False
    actual = audit.load_registry()
    assert actual["active"]["enabled"] is False
    from scripts.tests.qualification_registry_fixture import pre_1255_registration_registry
    assert pre_1255_registration_registry() == result["proposal"]["registry"]
    assert actual["releases"][:-2] == result["proposal"]["registry"]["releases"]
    assert actual["transitions"][:-2] == result["proposal"]["registry"]["transitions"]
    assert not any(result[k] for k in ("live_control_verified", "live_store_verified",
        "physical_successor_accepted", "rotation_authorized", "deletion_authorized", "deployment_authorized"))
    def missing(row, directory, **kwargs):
        return {"downloaded_bytes_verified": row["snapshot"]["target_release_id"] != audit.INCOMING,
                "snapshot": row["snapshot"]}
    monkeypatch.setattr(audit, "verify_one", missing)
    with pytest.raises(audit.ArchiveDenied, match="Incomplete independent archive"):
        audit.review_successor(tmp_path)


def test_successor_record_is_pinned_and_matches_closed_active_registry(tmp_path):
    import shutil
    candidate = audit.ROOT / audit.SUCCESSOR_FILE
    target = tmp_path / audit.SUCCESSOR_FILE
    target.parent.mkdir(parents=True)
    shutil.copy2(candidate, target)
    row = audit.pinned_json(tmp_path, audit.SUCCESSOR_FILE, audit.SUCCESSOR_SHA256)
    assert row["snapshot"]["target_release_id"] == audit.INCOMING
    assert audit.release_record(audit.load_registry(), audit.INCOMING) == row
    assert audit.load_registry()["active"]["enabled"] is False
    target.write_bytes(target.read_bytes() + b"\n")
    with pytest.raises(audit.ArchiveDenied):
        audit.pinned_json(tmp_path, audit.SUCCESSOR_FILE, audit.SUCCESSOR_SHA256)

def test_ordinary_candidate_archive_does_not_change_runtime_registry(monkeypatch):
    from scripts.tests.qualification_registry_fixture import pre_1255_registration_registry
    actual = pre_1255_registration_registry()
    original = deepcopy(actual)
    candidate = audit.pinned_json(audit.ROOT, audit.ORDINARY_CANDIDATE_FILE,
                                  audit.ORDINARY_CANDIDATE_SHA256)
    monkeypatch.setattr(audit, "load_registry", lambda: actual)
    def verify(registry, *, release_ids, **kwargs):
        assert registry["active"] == original["active"]
        assert registry["retained_release_ids"] == original["retained_release_ids"]
        assert registry["transitions"] == original["transitions"]
        assert release_ids == [audit.ORDINARY_CANDIDATE_ID]
        assert audit.release_record(registry, release_ids[0]) == candidate
        return {"verified": [{"snapshot": candidate["snapshot"],
                              "downloaded_bytes_verified": True}],
                "deletion_authorized": False, "publication_authorized": False,
                "promotion_authorized": False, "deployment_authorized": False}
    monkeypatch.setattr(audit, "audit", verify)
    result = audit.review_ordinary_candidate()
    assert result["candidate_registered"] is False
    assert actual == original
    assert not any(result[k] for k in ("registry_write_authorized", "recovery_authorized",
                                      "rotation_authorized", "deployment_authorized",
                                      "publication_authorized", "deletion_authorized",
                                      "promotion_authorized"))


def test_ordinary_candidate_rejects_unverified_archive(monkeypatch):
    monkeypatch.setattr(audit, "audit", lambda *a, **k: {"verified": []})
    with pytest.raises(audit.ArchiveDenied, match="Incomplete ordinary archive"):
        audit.review_ordinary_candidate()


def test_ordinary_candidate_record_is_exactly_pinned(tmp_path):
    source = audit.ROOT / audit.ORDINARY_CANDIDATE_FILE
    target = tmp_path / audit.ORDINARY_CANDIDATE_FILE
    target.parent.mkdir(parents=True)
    target.write_bytes(source.read_bytes() + b"\n")
    with pytest.raises(audit.ArchiveDenied, match="Reviewed input digest changed"):
        audit.review_ordinary_candidate(tmp_path)


def test_ordinary_candidate_archive_denies_conflicting_registration(monkeypatch):
    from scripts.tests.qualification_registry_fixture import pre_1255_registration_registry
    registry = pre_1255_registration_registry()
    candidate = audit.pinned_json(audit.ROOT, audit.ORDINARY_CANDIDATE_FILE,
                                  audit.ORDINARY_CANDIDATE_SHA256)
    changed = deepcopy(candidate)
    changed["snapshot"]["bundle_sha256"] = "0" * 64
    registry["releases"].append(changed)
    monkeypatch.setattr(audit, "load_registry", lambda: registry)
    with pytest.raises(audit.ArchiveDenied, match="Registered ordinary approval differs"):
        audit.review_ordinary_candidate()

def test_historical_inventory_archive_requires_exact_manifest(monkeypatch):
    from service1.clientflow_historical_inventory import load_historical_inventory
    rows = load_historical_inventory()
    seen = []
    def verify(row, directory, **kwargs):
        seen.append(row["snapshot"]["target_release_id"])
        return {"downloaded_bytes_verified": True, "snapshot": row["snapshot"],
                "manifest_sha256": row["manifest_sha256"]}
    monkeypatch.setattr(audit, "verify_one", verify)
    result = audit.review_historical_inventory()
    assert seen == list(rows)
    assert len(result["verified"]) == 4
    assert not any(result[k] for k in ("registry_write_authorized", "publication_authorized",
                         "deployment_authorized", "rotation_authorized", "deletion_authorized"))
    def mismatch(row, directory, **kwargs):
        return {**verify(row, directory, **kwargs), "manifest_sha256": "0"*64}
    monkeypatch.setattr(audit, "verify_one", mismatch)
    with pytest.raises(audit.ArchiveDenied, match="Historical local manifest differs"):
        audit.review_historical_inventory()


def test_registered_ordinary_candidate_archive_is_observation_only(monkeypatch):
    actual = audit.load_registry()
    before = deepcopy(actual)
    candidate = audit.pinned_json(audit.ROOT, audit.ORDINARY_CANDIDATE_FILE,
                                  audit.ORDINARY_CANDIDATE_SHA256)
    monkeypatch.setattr(audit, "load_registry", lambda: actual)
    def verify(registry, *, release_ids, **kwargs):
        assert registry == before and release_ids == [audit.ORDINARY_CANDIDATE_ID]
        return {"verified": [{"snapshot": candidate["snapshot"], "downloaded_bytes_verified": True}],
                "deletion_authorized": False, "publication_authorized": False,
                "promotion_authorized": False, "deployment_authorized": False}
    monkeypatch.setattr(audit, "audit", verify)
    result = audit.review_ordinary_candidate()
    assert result["candidate_registered"] is True and actual == before
    assert not any(v for k, v in result.items() if k.endswith("_authorized"))


def test_historical_archive_scope_requires_exact_live_append(monkeypatch):
    from scripts.tests.qualification_registry_fixture import pre_1255_registration_registry

    historical = pre_1255_registration_registry()
    assert audit.reviewed_1254_archive_registry() == historical
    actual = audit.load_registry()
    from scripts.tests.qualification_registry_fixture import reviewed_1255_transition
    _, live = reviewed_1255_transition()
    assert actual == audit.propose_next_registry(registry=live)
    assert live["active"]["enabled"] is False
    opened = {**live, "active": {**live["active"], "enabled": True}}
    monkeypatch.setattr(audit, "load_registry", lambda: opened)
    assert audit.reviewed_1254_archive_registry() == historical
    for changed in (historical, {**live, "active": {**live["active"], "revision": live["active"]["revision"] + 1}},
                    {**live, "transitions": live["transitions"][:-1]}):
        monkeypatch.setattr(audit, "load_registry", lambda: changed)
        with pytest.raises(audit.ArchiveDenied, match="changed historical successor"):
            audit.reviewed_1254_archive_registry()


def test_promoted_catalog_preserves_exact_historical_archive_input():
    from service1.clientflow_managed_release_registry import closed_managed_catalog
    from service1.clientflow_releases import load_catalog
    historical = audit.pinned_json(audit.ROOT, audit.CLOSED_CATALOG_FILE,
                                   audit.CLOSED_CATALOG_SHA256)
    registry = audit.load_registry()
    assert historical == closed_managed_catalog(audit.reviewed_1254_archive_registry(), audit.STABLE)
    assert load_catalog() == closed_managed_catalog(registry, audit.ORDINARY_CANDIDATE_ID)
    assert load_catalog()["releases"][0]["installable"] is False
    assert load_catalog()["releases"][0]["update_allowed"] is False


def test_next_candidate_rotation_proposal_preserves_closed_standard_and_history():
    from scripts.tests.qualification_registry_fixture import reviewed_1255_transition
    _, current = reviewed_1255_transition()
    before = deepcopy(current)
    proposed = audit.propose_next_registry(registry=current)
    assert current == before
    assert audit.load_registry() == proposed
    assert proposed["active"] == {"source_release_id": audit.ORDINARY_CANDIDATE_ID,
        "target_release_id": audit.NEXT_CANDIDATE_ID, "revision": 6, "enabled": False}
    assert proposed["retained_release_ids"] == [audit.INCOMING, audit.ORDINARY_CANDIDATE_ID,
        audit.NEXT_CANDIDATE_ID]
    assert proposed["releases"][:-1] == before["releases"]
    assert proposed["transitions"][:-1] == before["transitions"]
    assert audit.closed_managed_catalog(proposed, audit.ORDINARY_CANDIDATE_ID) == (
        audit.closed_managed_catalog(before, audit.ORDINARY_CANDIDATE_ID))
    candidate = audit.release_record(proposed, audit.NEXT_CANDIDATE_ID)
    assert candidate["snapshot"]["source_commit"] == "56f9a530db506ad7186373cd81df1ec99e8253e3"
    assert candidate["release"]["min_current_version"] == candidate["release"]["max_current_version"] == "1.4.5"


def test_next_candidate_review_verifies_all_required_archives_without_authority(monkeypatch):
    from scripts.tests.qualification_registry_fixture import reviewed_1255_transition
    _, current = reviewed_1255_transition()
    before = deepcopy(current)
    monkeypatch.setattr(audit, "load_registry", lambda: current)
    def verify(registry, *, release_ids, **kwargs):
        assert len(release_ids) == 5
        assert set(release_ids) == {audit.STABLE, audit.INCOMING, audit.ORDINARY_CANDIDATE_ID,
                                   audit.NEXT_CANDIDATE_ID, audit.QUALIFICATION}
        return {"verified": [{"snapshot": audit.release_record(registry, rid)["snapshot"],
                               "downloaded_bytes_verified": True} for rid in release_ids]}
    monkeypatch.setattr(audit, "audit", verify)
    result = audit.review_next_candidate()
    assert current == before
    assert result["candidate_registered"] is False
    assert not any(v for k, v in result.items() if k.endswith("_authorized"))
    successor = audit.propose_next_registry(registry=current)
    monkeypatch.setattr(audit, "load_registry", lambda: successor)
    assert audit.review_next_candidate()["candidate_registered"] is True
    monkeypatch.setattr(audit, "audit", lambda *a, **k: {"verified": []})
    with pytest.raises(audit.ArchiveDenied, match="Incomplete next rotation"):
        audit.review_next_candidate()


def test_next_candidate_rejects_open_or_changed_predecessor_and_modified_record(tmp_path):
    from scripts.tests.qualification_registry_fixture import reviewed_1255_transition
    _, current = reviewed_1255_transition()
    current["active"]["enabled"] = True
    with pytest.raises(audit.ArchiveDenied, match="Exact closed 1255"):
        audit.propose_next_registry(registry=current)
    for path in (audit.ORDINARY_CANDIDATE_FILE, audit.NEXT_CANDIDATE_FILE):
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((audit.ROOT / path).read_bytes() +
                           (b"\n" if path == audit.NEXT_CANDIDATE_FILE else b""))
    with pytest.raises(audit.ArchiveDenied, match="Reviewed input digest changed"):
        audit.propose_next_registry(tmp_path)
