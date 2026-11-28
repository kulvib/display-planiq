from scripts.review_clientflow_rotation_readiness import summarize
from service1.clientflow_managed_release_registry import load_registry


def test_readiness_distinguishes_accepted_target_from_promoted_standard():
    registry = load_registry()
    active = registry["active"]
    # Model both states explicitly, independent of the deployed order flag.
    active["enabled"] = True
    store = dict(disk_available_bytes=123, disk_total_bytes=456,
                 max_new_bundle_bytes_with_reserve=100)
    db = dict(stable_release_id=active["source_release_id"], control_revision=active["revision"],
              blockers=[], clients={3: {"release_id": active["target_release_id"]}})
    report = summarize(registry, db, registry["retained_release_ids"], store)
    assert "close_current_order_policy_before_promotion" in report["blockers"]
    assert "promote_current_target_before_successor_rotation" in report["blockers"]
    assert not report["rotation_authorized"]
    registry["active"]["enabled"] = False
    db.update(stable_release_id=active["target_release_id"], control_revision=active["revision"]+1)
    report = summarize(registry, db, registry["retained_release_ids"], store)
    assert "promote_current_target_before_successor_rotation" not in report["blockers"]
    assert "independent_actual_backup_restore_review" in report["blockers"]
    assert not any(report[k] for k in ("rotation_authorized", "deletion_authorized",
                                       "promotion_authorized", "publication_authorized"))
    db["clients"][4] = {"release_id": None}
    assert "unclassified_client_dependencies" in summarize(registry, db, [], store)["blockers"]
