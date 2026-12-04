"""Real source-pinned 1256 evidence; no synthetic activation or human attestation."""
from copy import deepcopy

import pytest

from scripts import clientflow_next_rotation_review as observer
from scripts import clientflow_rotation_startup as startup
from scripts import verify_clientflow_managed_archive as archive


def test_actual_draft_and_next_archive_reference_are_closed_and_complete():
    draft, reference = archive.load_next_rotation_draft()
    _, plan, _, installed = startup.reviewed_generalized_transition(draft)
    assert installed == {3: "clientflow-1.4.5-seq-1255"}
    assert plan["blockers"] == []
    assert plan["control_revision"] == 6
    assert plan["incoming"] == archive.NEXT_CANDIDATE_ID
    assert plan["outgoing"] == archive.STABLE
    assert len(plan["before"]) == len(plan["after"]) == 3
    assert draft["activation_enabled"] is False and draft["activation_backup_review"] is None
    assert startup.NEXT_REVIEW_SHA256 is None
    assert not any(plan[k] for k in ("rotation_authorized", "deletion_authorized", "deployment_authorized"))
    assert len(reference["verified"]) == len(draft["new_registry"]["releases"])
    with pytest.raises(RuntimeError, match="Fresh activation backup review missing"):
        startup.reviewed_generalized_transition({**draft, "activation_enabled": True})


def test_fresh_independent_archive_comparison_rejects_mismatched_manifest():
    draft, reference = archive.load_next_rotation_draft()
    ids = {row["snapshot"]["target_release_id"] for row in draft["archive_evidence"]["verified"]}
    result = {"repository": archive.REPOSITORY, "independent_github_bytes_observed": True,
        "rotation_authorized": False, "proposed_registry": draft["new_registry"],
        "verified": [deepcopy(row) for row in reference["verified"] if row["snapshot"]["target_release_id"] in ids]}
    assert archive.verify_next_rotation_draft_archive(result) == {"draft_verified": True,
        "archive_reference_verified": True, "activation_authorized": False}
    result["verified"][-1]["manifest_sha256"] = "0"*64
    with pytest.raises(archive.ArchiveDenied, match="Fresh next rotation archive bytes differ"):
        archive.verify_next_rotation_draft_archive(result)


def observed_inputs(draft):
    stable = draft["expected_control"]["stable_release_id"]
    installed = {int(cid): rid for cid, rid in draft["expected_installations"].items()}
    database = {"database_snapshot_complete": True, "blockers": [],
        "stable_release_id": stable, "control_revision": 6, "required_artifacts": [stable],
        "retained_contract": draft["old_registry"]["retained_release_ids"],
        "clients": {cid: {"release_id": rid, "online": True, "evidence": "durable_installation"}
                    for cid, rid in installed.items()}}
    promotion = {"mode": "bound", "database_dependencies_verified": True,
        "verified_artifact_store": True, "control": draft["expected_control"],
        "physical_acceptance_id": draft["production_preflight"]["acceptance_id"],
        "machine_recovery": draft["production_preflight"]["machine_recovery"]}
    return {"database": database, "promotion": promotion,
        "survey": {"installed": installed, "installed_high_water": {3: 1255}},
        "security": draft["security_policy"], "available_bytes": 1084977152,
        "deployed_source": "a"*40}


def test_automatic_live_observation_is_non_authorizing_and_refuses_changed_dependencies():
    draft, _ = archive.load_next_rotation_draft()
    values = observed_inputs(draft)
    report = observer.compile_observation(draft, **values)
    assert report["authenticated_inventory_verified"] is True
    assert report["required_staging_bytes"] == 291395584
    assert not any(report[k] for k in ("activation_authorized", "deployment_authorized",
        "independent_restore_verified", "fresh_archive_revalidated", "database_mutated", "artifact_store_mutated"))
    for field, update in (("database", {"blockers": ["busy"]}),
                          ("promotion", {"physical_acceptance_id": "wrong"}),
                          ("survey", {"installed_high_water": {3: 1256}}),
                          ("security", {"revision": 2})):
        modified = deepcopy(values)
        modified[field].update(update)
        with pytest.raises(RuntimeError):
            observer.compile_observation(draft, **modified)
    with pytest.raises(RuntimeError, match="Insufficient staging"):
        observer.compile_observation(draft, **{**values, "available_bytes": 0})
