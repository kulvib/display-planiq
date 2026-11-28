from copy import deepcopy

import pytest

from service1.clientflow_managed_release_registry import load_registry, RegistryDenied
from service1.clientflow_retention_planning import plan_retention


def fixture():
    from scripts.tests.qualification_registry_fixture import baseline_registry
    registry = baseline_registry()
    old = registry["releases"][0]
    source = registry["active"]["source_release_id"]
    target = registry["active"]["target_release_id"]
    # Synthetic future registration; no release approval or runtime authority.
    future = deepcopy(registry["releases"][-1])
    rid = "clientflow-1.4.3-seq-1253"
    future["snapshot"].update(target_release_id=rid, target_version="1.4.3",
        target_release_sequence=1253, bundle_sha256="a"*64)
    future["release"].update(release_id=rid, revision=rid, version="1.4.3",
        release_sequence=1253, min_current_version="1.4.0", max_current_version="1.4.2")
    registry["releases"].append(future)
    registry["transitions"].append(dict(source_release_id=target, target_release_id=rid, revision=4))
    registry["active"] = dict(source_release_id=target, target_release_id=rid, revision=4, enabled=False)
    registry["retained_release_ids"] = [source, target, rid]
    return registry, old["snapshot"]["target_release_id"], source, target, rid


def args(registry, installed):
    inventory = {r["snapshot"]["target_release_id"]: r["snapshot"] for r in registry["releases"]}
    return dict(installed=installed, verified_render=inventory, verified_archive=inventory,
                required_artifacts=[], security_policy={"minimum_safe_release_sequence": 1239,
                "revoked_release_ids": []}, inventory_complete=True)


def test_installed_source_is_not_itself_a_bundle_dependency():
    registry, old, source, stable, target = fixture()
    # Historical compatibility evidence can describe a direct old-to-new edge;
    # revision 3 does not grant revision 4 order authority.
    registry["transitions"].append(dict(source_release_id=old, target_release_id=target, revision=3))
    result = plan_retention(registry, **args(registry, {3: old, 4: stable}))
    assert not result["blockers"]
    assert result["client_paths"][3]["path"] == [old, target]
    assert old in result["render_removal_candidates"]
    assert old in result["archive_removal_candidates"]
    assert not any(result[k] for k in ("deletion_authorized", "deployment_authorized", "promotion_authorized"))


def test_unknown_or_missing_path_blocks_every_removal():
    registry, old, source, stable, target = fixture()
    for value in (old, None, "unknown"):
        result = plan_retention(registry, **args(registry, {3: value}))
        assert "client_without_verified_path:3" in result["blockers"]
        assert not result["render_removal_candidates"] and not result["archive_removal_candidates"]
    result = plan_retention(registry, **{**args(registry, {3: stable}), "inventory_complete": False})
    assert "client_inventory_incomplete" in result["blockers"]
    assert not result["archive_removal_candidates"]


def test_protected_artifact_and_revoked_source_block_removal():
    registry, old, source, stable, target = fixture()
    result = plan_retention(registry, **{**args(registry, {3: stable}), "required_artifacts": [old]})
    assert "protected_artifacts_outside_latest_three" in result["blockers"]
    assert not result["render_removal_candidates"]
    result = plan_retention(registry, **{**args(registry, {3: stable}), "security_policy": {
        "minimum_safe_release_sequence":1239,"revoked_release_ids":[stable]}})
    assert "client_without_verified_path:3" in result["blockers"]
    assert not result["archive_removal_candidates"]


def test_exact_verified_bytes_and_available_destination_are_required():
    registry, old, source, stable, target = fixture()
    options = args(registry, {3: stable})
    options["verified_render"] = {**options["verified_render"], target: {
        **options["verified_render"][target], "bundle_sha256":"0"*64}}
    with pytest.raises(RegistryDenied):
        plan_retention(registry, **options)
    options = args(registry, {3: stable})
    for key in ("verified_render", "verified_archive"):
        options[key] = {rid: snap for rid, snap in options[key].items() if rid != target}
    result = plan_retention(registry, **options)
    assert "unverified_destination_artifact" in result["blockers"]
    assert not result["archive_removal_candidates"]

def test_publication_plan_blocks_removal_until_both_destinations_verified():
    registry, old, source, stable, target = fixture()
    options = args(registry, {3: stable})
    options["verified_archive"] = {rid: snap for rid, snap in options["verified_archive"].items()
                                    if rid != stable}
    options["verified_render"] = {rid: snap for rid, snap in options["verified_render"].items()
                                   if rid != target}
    result = plan_retention(registry, **options)
    assert result["archive_copy_required"] == [stable]
    assert result["render_copy_required"] == [target]
    assert result["publication_plan"][0]["source"] == "verified_archive"
    assert result["publication_plan"][1]["source"] == "verified_render"
    assert not result["publication_authorized"]
    assert not result["render_removal_candidates"]
    assert not result["archive_removal_candidates"]
    assert "archive_copy_pending" in result["blockers"]
    assert "render_copy_pending" in result["blockers"]
