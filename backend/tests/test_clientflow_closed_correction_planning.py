from copy import deepcopy

import pytest

from scripts import review_clientflow_1257_correction as review
from service1.clientflow_closed_correction_planning import (
    AUTHORITY_FLAGS, classify_binding, compile_closed_correction,
)
from service1.clientflow_managed_release_registry import load_registry, validate_successor_registry, RegistryDenied
from service1.clientflow_rotation_planning import plan_rotation
from service1.clientflow_rollback_archive_reference import load_reference


def inputs():
    doc = review.reviewed_inputs()
    obs = doc["preflight"]
    plan = review.compile_review()
    registry = review.pinned_1256_registry()
    db = deepcopy(obs["database"])
    db["clients"] = {int(cid): row for cid, row in db["clients"].items()}
    survey = deepcopy(obs["survey"])
    for key in ("installed", "installed_high_water"):
        survey[key] = {int(cid): row for cid, row in survey[key].items()}
    candidate = plan["registry_draft"]["releases"][-1]
    return registry, dict(catalog=plan["catalog_unchanged"], control=obs["control"],
        candidate=candidate, archive_rows=plan["archive_reference_draft"], database=db,
        verified_render=obs["verified_render"], survey=survey, security_policy=obs["security_policy"],
        available_bytes=obs["available_bytes"], designated_test_client=3)


def test_exact_review_preserves_history_stable_and_installed_source():
    old = load_registry()
    plan = review.compile_review()
    draft = plan["registry_draft"]
    validate_successor_registry(old, draft)
    assert draft["releases"][:-1] == old["releases"]
    assert draft["transitions"][:-2] == old["transitions"]
    assert draft["archived_qualification_ids"] == old["archived_qualification_ids"]
    assert plan["current_control"]["revision"] == 6 and plan["proposed_control"]["revision"] == 7
    assert plan["current_control"]["stable_release_id"] == plan["proposed_control"]["stable_release_id"] == review.STABLE
    assert plan["after"] == [review.STABLE, review.BASE, review.RID]
    assert plan["engineering_source"]["target_release_id"] == review.BASE
    assert plan["ordinary_certified_sources"] == []
    assert plan["live_preflight_is_historical"] is True
    assert plan["fresh_live_execution_observation"] is False
    assert plan["local_inventory_preserved_in_review"]["3"]["high_water"] == 1256
    assert len(plan["local_inventory_preserved_in_review"]["3"]["retained"]) == 11
    assert all(plan[key] is False for key in AUTHORITY_FLAGS)
    assert load_registry() == old
    assert plan["archive_reference_draft"][:-1] == load_reference(old)["verified"]


@pytest.mark.parametrize("change", ["open", "promoted", "stale", "blocked", "offline",
    "unknown_client", "wrong_source", "high_water", "store", "dependency", "capacity",
    "revoked", "archive_missing", "archive_digest", "wrong_candidate"])
def test_correction_denies_changed_observations(change):
    registry, kw = inputs()
    if change == "open":
        kw["control"]["fleet_open"] = True
    elif change == "promoted":
        kw["control"].update(stable_release_id=review.BASE, revision=7)
    elif change == "stale":
        kw["database"]["control_revision"] = 5
    elif change == "blocked":
        kw["database"]["blockers"] = ["outstanding_release_or_system_authority"]
    elif change == "offline":
        kw["database"]["clients"][3]["online"] = False
    elif change == "unknown_client":
        kw["database"]["clients"][4] = deepcopy(kw["database"]["clients"][3])
    elif change == "wrong_source":
        kw["survey"]["installed"][3] = review.STABLE
    elif change == "high_water":
        kw["survey"]["installed_high_water"][3] = 1257
    elif change == "store":
        kw["verified_render"].pop(review.BASE)
    elif change == "dependency":
        kw["database"]["required_artifacts"].append("clientflow-1.4.4-seq-1254")
    elif change == "capacity":
        kw["available_bytes"] = 291395583
    elif change == "revoked":
        kw["security_policy"]["revoked_release_ids"] = [review.BASE]
    elif change == "archive_missing":
        kw["archive_rows"].pop()
    elif change == "archive_digest":
        kw["archive_rows"][-1]["snapshot"]["bundle_sha256"] = "0"*64
    elif change == "wrong_candidate":
        kw["candidate"]["snapshot"]["target_release_sequence"] = 1256
    with pytest.raises(ValueError):
        compile_closed_correction(registry, **kw)


def test_control_rebind_intermediate_is_not_authority():
    plan = review.compile_review()
    old, new = plan["old_registry_fingerprint"], plan["draft_registry_fingerprint"]
    prior, next_ = plan["current_control"], plan["proposed_control"]
    for binding, control, expected in (
        (old, prior, "original_closed"), (new, prior, "new_registry_control_rebind_pending"),
        (new, next_, "new_registry_closed"),
    ):
        result = classify_binding(plan, binding, control)
        assert result["state"] == expected
        assert result["execution_authorized"] is result["rebind_authorized"] is False
    for binding, control in ((old, next_), (new, {**next_, "cutover_enabled": True}), ("0"*64, prior)):
        with pytest.raises(ValueError):
            classify_binding(plan, binding, control)


def test_old_rotation_executor_cannot_consume_corrective_draft():
    registry, kw = inputs()
    plan = compile_closed_correction(registry, **kw)
    with pytest.raises(RegistryDenied, match="Previous target must be"):
        plan_rotation(registry, plan["registry_draft"], stable_release_id=review.STABLE,
            control_revision=7, installed=kw["survey"]["installed"],
            verified_render=kw["verified_render"],
            verified_archive={row["snapshot"]["target_release_id"]: row["snapshot"] for row in kw["archive_rows"]},
            verified_staged={review.RID: kw["candidate"]["snapshot"]},
            required_artifacts=[review.STABLE], security_policy=kw["security_policy"],
            database_blockers=[], unclassified_archive_tags=[])


def test_fresh_independent_report_must_match_reviewed_archive_and_runtime():
    evidence = review.reviewed_inputs()["archive_report"]
    assert review.compile_review(fresh_report=evidence)["incoming"]["target_release_id"] == review.RID
    for key in ("verified", "runtime_comparisons"):
        changed = deepcopy(evidence)
        changed[key].pop()
        with pytest.raises(ValueError):
            review.compile_review(fresh_report=changed)
    changed = deepcopy(evidence)
    changed["rotation_authorized"] = True
    with pytest.raises(ValueError):
        review.compile_review(fresh_report=changed)

def test_second_closed_correction_preserves_standard_and_installed_source():
    # Synthetic planning fixture only, never current Render observations.
    from scripts.verify_clientflow_1258_archive import TARGET, RID
    from service1.clientflow_managed_release_registry import release_record
    from service1.clientflow_closed_correction_transaction import filesystem_plan
    from service1.clientflow_rotation_planning import fingerprint
    # This module intentionally runs with the autouse historical revision-6
    # registry. Derive revision 7 from the exact reviewed predecessor, rather
    # than treating the historical fixture as the current revision-7 registry.
    previous = review.compile_review()
    registry = deepcopy(previous["registry_draft"])
    assert fingerprint(registry) == "08feda652ea665a5ab50cbe4b4709e3aba674b57210e63aaca2434ecf7be2b2b"
    assert registry["active"]["revision"] == 7
    _, kw = inputs()
    source = registry["active"]["target_release_id"]
    stable = registry["active"]["source_release_id"]
    candidate = deepcopy(TARGET)
    candidate["release"] = {**release_record(registry, source)["release"],
        "release_id": RID, "revision": RID, "version": "1.4.8",
        "release_sequence": 1258, "min_current_version": "1.4.5",
        "max_current_version": "1.4.7"}
    kw.update(control=previous["proposed_control"], candidate=candidate,
        archive_rows=load_reference(registry)["verified"] + [{
            "snapshot": TARGET["snapshot"], "github_release_id": 470576195,
            "asset_id": 837833025, "tag": TARGET["approval"]["github_release_tag"],
            "approval_run_id": TARGET["approval"]["approval_run_id"],
            "manifest_sha256": "a" * 64, "source_tree_sha256": "b" * 64,
            "downloaded_bytes_verified": True}],
        verified_render={rid: release_record(registry, rid)["snapshot"]
                         for rid in registry["retained_release_ids"]},
        available_bytes=1024 * 1024 * 1024)
    kw["database"].update(control_revision=7,
        retained_contract=registry["retained_release_ids"],
        clients={3: {"evidence": "durable_installation", "online": True, "release_id": source}})
    kw["survey"].update(installed={3: source}, installed_high_water={3: 1257})
    plan = compile_closed_correction(registry, **kw)
    assert plan["outgoing"] == "clientflow-1.4.6-seq-1256"
    assert plan["after"] == [stable, source, RID]
    assert plan["proposed_control"]["revision"] == 8
    assert plan["projected_retention"]["blockers"] == []
    assert plan["projected_retention"]["client_paths"][3]["path"] == [source, RID]
    assert all(plan[key] is False for key in AUTHORITY_FLAGS)
    assert filesystem_plan(registry, plan)["outgoing"] == plan["outgoing"]
    kw["database"]["required_artifacts"].append(plan["outgoing"])
    with pytest.raises(ValueError, match="Protected artifact"):
        compile_closed_correction(registry, **kw)
