from copy import deepcopy

import pytest

from service1.clientflow_managed_release_registry import load_registry, RegistryDenied
from service1.clientflow_rotation_planning import plan_rotation, reconcile_rotation, review_generalized_rotation


def fixture():
    from scripts.tests.qualification_registry_fixture import baseline_registry
    current = baseline_registry()
    current["active"]["enabled"] = False
    proposed = deepcopy(current)
    old = current["retained_release_ids"][0]
    stable = current["active"]["target_release_id"]
    incoming = "clientflow-1.4.3-seq-1253"
    row = deepcopy(proposed["releases"][-1])
    row["snapshot"].update(target_release_id=incoming, target_version="1.4.3",
        target_release_sequence=1253, bundle_sha256="a"*64)
    row["release"].update(release_id=incoming, revision=incoming, version="1.4.3",
        release_sequence=1253, min_current_version="1.4.0", max_current_version="1.4.2")
    proposed["releases"].append(row)
    proposed["transitions"].append(dict(source_release_id=stable,
        target_release_id=incoming, revision=4))
    proposed["active"] = dict(source_release_id=stable, target_release_id=incoming,
                              revision=4, enabled=False)
    proposed["retained_release_ids"] = current["retained_release_ids"][1:] + [incoming]
    snapshots = {r["snapshot"]["target_release_id"]: r["snapshot"]
                 for r in proposed["releases"]}
    opts = dict(stable_release_id=stable, control_revision=4,
        installed={i: stable for i in range(1, 121)},
        verified_render={rid: snapshots[rid] for rid in current["retained_release_ids"]},
        verified_archive=snapshots, verified_staged={incoming: snapshots[incoming]},
        required_artifacts=[stable], security_policy={
            "minimum_safe_release_sequence": 1239, "revoked_release_ids": []},
        database_blockers=[], unclassified_archive_tags=["legacy-approved"])
    return current, proposed, old, incoming, opts


def test_rotation_preserves_old_archive_and_every_unknown_legacy_tag():
    current, proposed, old, incoming, opts = fixture()
    plan = plan_rotation(current, proposed, **opts)
    assert not plan["blockers"]
    assert plan["outgoing"] == old and plan["incoming"] == incoming
    assert old in plan["archive_preserve_ids"]
    assert plan["unclassified_archive_tags_preserved"] == ["legacy-approved"]
    assert plan["execution_gates_outstanding"]
    assert not plan["rotation_authorized"] and not plan["deletion_authorized"]


def test_rotation_blocks_unknown_client_active_authority_and_missing_archive():
    current, proposed, old, incoming, opts = fixture()
    opts["installed"][120] = None
    opts["database_blockers"] = ["active_order"]
    opts["verified_archive"] = {rid: snap for rid, snap in opts["verified_archive"].items()
                                if rid != old}
    opts["required_artifacts"].append(old)
    current["active"]["enabled"] = True
    result = plan_rotation(current, proposed, **opts)
    assert {"active_order", "client_without_verified_path:120", "outgoing_artifact_required",
            "rotation_archive_copies_unverified", "current_policy_not_closed"} <= set(result["blockers"])
    assert not result["archive_review_only_ids"]


def test_rotation_rejects_stale_control_or_corrupt_bytes():
    current, proposed, _, incoming, opts = fixture()
    with pytest.raises(RegistryDenied):
        plan_rotation(current, proposed, **{**opts, "control_revision": 3})
    opts["verified_staged"] = {incoming: {**opts["verified_staged"][incoming], "bundle_sha256":"0"*64}}
    with pytest.raises(RegistryDenied):
        plan_rotation(current, proposed, **opts)


def test_crash_reconciliation_never_authorizes_mutation():
    current, proposed, old, incoming, opts = fixture()
    plan = plan_rotation(current, proposed, **opts)
    before, after = set(plan["before"]), set(plan["after"])
    staged = opts["verified_staged"]
    parked = {old: plan["outgoing_snapshot"]}
    old_binding = plan["current_registry_fingerprint"]
    new_binding = plan["proposed_registry_fingerprint"]
    cases = [
        (before, {}, {}, old_binding, "not_staged"),
        (before, staged, {}, old_binding, "ready"),
        (before, staged, parked, old_binding, "outgoing_parked"),
        (before & after, staged, parked, old_binding, "active_slot_empty"),
        (after, staged, parked, old_binding, "published_pending_registry"),
        (after, staged, parked, new_binding, "registry_switched"),
        (before & after, staged, {}, old_binding, "unrecognized"),
        (after, staged, {}, new_binding, "unrecognized"),
    ]
    for active, stage, park, binding, expected in cases:
        result = reconcile_rotation(plan, active=active, staged=stage, parked=park,
                                    registry_fingerprint=binding)
        assert result["state"] == expected
        assert not result["execution_authorized"]
    with pytest.raises(RegistryDenied):
        reconcile_rotation(plan, active=after, staged=staged, parked=parked,
                           registry_fingerprint="unknown")



def test_generalized_rotation_requires_verified_high_water_for_every_client():
    current,proposed,old,incoming,opts=fixture()
    stable=opts["stable_release_id"]
    seq=opts["verified_archive"][stable]["target_release_sequence"]
    high_water={cid:seq for cid in opts["installed"]}
    plan=review_generalized_rotation(current,proposed,inventory_complete=True,installed_high_water=high_water,**opts)
    assert not plan["blockers"] and not plan["rotation_authorized"] and not plan["deletion_authorized"]
    assert plan["outgoing"]==old and plan["incoming"]==incoming
    high_water[120]=None
    blocked=review_generalized_rotation(current,proposed,inventory_complete=True,installed_high_water=high_water,**opts)
    assert "client_high_water_unverified:120" in blocked["blockers"]
    assert not blocked["archive_review_only_ids"]
    high_water[120]=opts["verified_archive"][incoming]["target_release_sequence"]
    blocked=review_generalized_rotation(current,proposed,inventory_complete=False,installed_high_water=high_water,**opts)
    assert {"client_without_verified_path:120","client_inventory_incomplete"}<=set(blocked["blockers"])
    assert not blocked["archive_review_only_ids"]
    del high_water[120]
    with pytest.raises(RegistryDenied):
        review_generalized_rotation(current,proposed,inventory_complete=True,installed_high_water=high_water,**opts)

def exact_retry_fixture():
    current, proposed, _, incoming, opts = fixture()
    # Register the same future candidate privately on the original closed edge.
    row = next(r for r in proposed["releases"] if r["snapshot"]["target_release_id"] == incoming)
    current["releases"].append(deepcopy(row))
    current["transitions"].append(deepcopy(proposed["transitions"][-1]))
    stable = opts["stable_release_id"]
    opts["installed"] = {3: stable, 4: stable}
    source = opts["verified_archive"][stable]
    target = row["snapshot"]
    floor = {3: target["target_release_sequence"], 4: source["target_release_sequence"]}
    proof = {"kind": "outgoing_qualification_restore", "deployment_id": "qualified-deployment",
             "client_id": 3, "restored_release_id": stable,
             "restored_bundle_sha256": source["bundle_sha256"], "failed_release_id": incoming,
             "failed_bundle_sha256": target["bundle_sha256"], "policy_revision": 4}
    return current, proposed, opts, floor, proof


def test_exact_outgoing_retry_preserves_actual_monotonic_floor():
    current, proposed, opts, floor, proof = exact_retry_fixture()
    blocked = review_generalized_rotation(current, proposed, inventory_complete=True,
                                          installed_high_water=floor, **opts)
    assert "client_without_verified_path:3" in blocked["blockers"]
    allowed = review_generalized_rotation(current, proposed, inventory_complete=True,
        installed_high_water=floor, qualification_recovery=proof, **opts)
    assert not allowed["blockers"]
    assert allowed["qualified_retry_targets"] == {"3": opts["verified_archive"][proof["failed_release_id"]]}
    assert allowed["high_water_inventory_sha256"] == blocked["high_water_inventory_sha256"]
    assert not allowed["deployment_authorized"] and not allowed["deletion_authorized"]


@pytest.mark.parametrize("change", ["kind", "client", "source", "target", "digest", "revision", "floor", "unregistered"])
def test_equal_floor_retry_rejects_nonmatching_qualification(change):
    current, proposed, opts, floor, proof = exact_retry_fixture()
    if change == "kind":
        proof["kind"] = "incoming_failed_update"
    elif change == "client":
        proof["client_id"] = 4
    elif change == "source":
        proof["restored_release_id"] = "different"
    elif change == "target":
        proof["failed_release_id"] = "different"
    elif change == "digest":
        proof["failed_bundle_sha256"] = "0"*64
    elif change == "revision":
        proof["policy_revision"] += 1
    elif change == "floor":
        floor[3] += 1
    elif change == "unregistered":
        current["releases"].pop()
        current["transitions"].pop()
    result = review_generalized_rotation(current, proposed, inventory_complete=True,
        installed_high_water=floor, qualification_recovery=proof, **opts)
    assert "client_without_verified_path:3" in result["blockers"]
    assert "qualified_retry_targets" not in result


def test_locked_rotation_requires_reproved_exact_qualification_retry():
    from scripts.clientflow_rotation_lock_review import validate_locked_dependencies
    current, proposed, opts, floor, proof = exact_retry_fixture()
    plan = review_generalized_rotation(current, proposed, inventory_complete=True,
        installed_high_water=floor, qualification_recovery=proof, **opts)
    db = {"database_snapshot_complete": True, "blockers": [],
          "stable_release_id": opts["stable_release_id"], "control_revision": opts["control_revision"],
          "required_artifacts": opts["required_artifacts"],
          "clients": {cid: {"release_id": rid, "evidence": "durable_installation"}
                      for cid, rid in opts["installed"].items()}}
    args = (current, proposed, plan, db, opts["verified_archive"], opts["security_policy"], opts["installed"])
    with pytest.raises(RuntimeError, match="retry evidence differs"):
        validate_locked_dependencies(*args, external_high_water=floor)
    result = validate_locked_dependencies(*args, external_high_water=floor, verified_recovery=proof)
    assert not result["blockers"]
    assert result["client_paths"][3]["same_approved_target_retry"] is True
    assert "same_approved_target_retry" not in result["client_paths"][4]

