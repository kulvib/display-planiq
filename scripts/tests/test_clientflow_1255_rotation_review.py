"""Operator-reviewed 1255 proposal; never grant live execution authority."""
from copy import deepcopy
import json

import pytest

from scripts import clientflow_rotation_startup as startup


def test_1255_review_only_proposal_preserves_exact_history_and_retry():
    raw = json.loads((startup.ROOT / "docs/CLIENTFLOW_1255_ROTATION_REVIEW.json").read_text())
    assert raw["activation_enabled"] is False
    live = startup.load_registry()
    assert live["releases"][:-1] == raw["new_registry"]["releases"]
    assert live["transitions"][:-1] == raw["new_registry"]["transitions"]
    _, plan, archive, installed = startup.reviewed_generalized_transition(raw)
    assert installed == {3: "clientflow-1.4.4-seq-1254"}
    assert raw["expected_high_water"] == {"3": 1255}
    assert len(archive) == 5
    assert plan["blockers"] == []
    assert plan["outgoing"] == "clientflow-1.4.1-seq-1251"
    assert plan["incoming"] == "clientflow-1.4.5-seq-1255"
    assert plan["before"] == sorted(raw["old_registry"]["retained_release_ids"])
    assert plan["after"] == sorted(raw["new_registry"]["retained_release_ids"])
    assert len(plan["before"]) == len(plan["after"]) == 3
    assert plan["qualified_retry_targets"] == {"3": archive[plan["incoming"]]}
    assert plan["inventory_protocol"] == "legacy_update_v1"
    assert not any(plan[k] for k in ("rotation_authorized", "deletion_authorized", "deployment_authorized"))
    assert startup.GENERAL_REVIEW_SHA256 == startup.RESTORE_1255_REVIEW_SHA256
    assert startup.GENERAL_REVIEW.read_bytes() == startup.RESTORE_1255_REVIEW.read_bytes()
    assert startup.require_activation_backup(raw) == raw["activation_backup_review"]
    # Pure in-memory validation only; no startup execution, no mutable gate.
    enabled = deepcopy(raw)
    enabled["activation_enabled"] = True
    assert startup.reviewed_generalized_transition(enabled)[1] == plan
    enabled["activation_backup_review"]["offsite_operator_confirmed"] = False
    with pytest.raises(RuntimeError, match="Fresh backup review"):
        startup.reviewed_generalized_transition(enabled)


def test_1255_review_rejects_missing_exact_equal_floor_recovery():
    raw = json.loads((startup.ROOT / "docs/CLIENTFLOW_1255_ROTATION_REVIEW.json").read_text())
    raw["production_preflight"]["machine_recovery"]["failed_bundle_sha256"] = "0" * 64
    with pytest.raises(RuntimeError, match="blockers"):
        startup.reviewed_generalized_transition(raw)


def test_generalized_1255_startup_preserves_predecessor_and_handles_pending(tmp_path, monkeypatch):
    raw = json.loads((startup.ROOT / "docs/CLIENTFLOW_1255_ROTATION_REVIEW.json").read_text())
    _, plan, _, _ = startup.reviewed_generalized_transition(raw)
    historical, prior, _, _ = startup.reviewed_historical_transition()
    assert startup.legacy_1255_historical_review(raw, plan) == (historical, prior)
    old, new = plan["current_registry_fingerprint"], plan["proposed_registry_fingerprint"]
    assert old == startup.ORDINARY_1255_REGISTRATION
    monkeypatch.setattr(startup, "verify_inherited_mount", lambda *a, **k: None)
    monkeypatch.setattr(startup, "verify_retirement_journals", lambda *a: None)
    state = {"prior": False, "pending": False, "completed": False}
    monkeypatch.setattr(startup, "completion_present",
        lambda fd, p: state["prior"] if p == prior else state["completed"])
    monkeypatch.setattr(startup, "present", lambda fd: state["pending"])
    calls = []
    monkeypatch.setattr(startup, "verify_completion_receipt",
        lambda fd, p, control, binding: calls.append(("receipt", p, binding)))
    monkeypatch.setattr(startup, "verify_completed_store",
        lambda fd, p, control, binding, **kw: calls.append(("store", p, binding)))
    monkeypatch.setattr(startup, "read_exact", lambda fd, expected: calls.append(("intent", expected)))
    with pytest.raises(RuntimeError, match="completed historical"):
        startup.startup_mode(tmp_path, 9, raw, plan, old, artifact_owner=0)
    state["prior"] = True
    assert startup.startup_mode(tmp_path, 9, raw, plan, old, artifact_owner=0) == "ordinary"
    assert calls[-1] == ("store", prior, startup.NEW)
    with pytest.raises(RuntimeError, match="explicit source activation"):
        startup.startup_mode(tmp_path, 9, raw, plan, new, artifact_owner=0)
    enabled = {**raw, "activation_enabled": True}
    assert startup.startup_mode(tmp_path, 9, enabled, plan, new, artifact_owner=0) == "rotation"
    state["pending"] = True
    with pytest.raises(RuntimeError, match="requires its active review"):
        startup.startup_mode(tmp_path, 9, raw, plan, old, artifact_owner=0)
    assert startup.startup_mode(tmp_path, 9, enabled, plan, old, artifact_owner=0) == "rotation"
    assert calls[-1][0] == "intent"
    state["pending"] = False
    state["completed"] = True
    assert startup.startup_mode(tmp_path, 9, enabled, plan, old, artifact_owner=0) == "ordinary"
    assert calls[-1] == ("store", plan, old)
    assert startup.startup_mode(tmp_path, 9, enabled, plan, new, artifact_owner=0) == "ordinary"
    assert calls[-1] == ("store", plan, new)
    opened = startup.enabled_successor_fingerprint(enabled)
    assert startup.startup_mode(tmp_path, 9, enabled, plan, opened, artifact_owner=0) == "ordinary"
    assert calls[-1] == ("store", plan, new)
    state["pending"] = True
    with pytest.raises(RuntimeError, match="completed rotation"):
        startup.startup_mode(tmp_path, 9, enabled, plan, opened, artifact_owner=0)
    state["pending"] = False
    state["completed"] = False
    with pytest.raises(RuntimeError, match="completed rotation"):
        startup.startup_mode(tmp_path, 9, enabled, plan, opened, artifact_owner=0)
    with pytest.raises(RuntimeError, match="Enabled successor requires completed rotation"):
        startup.startup_mode(tmp_path, 9, raw, plan, opened, artifact_owner=0)


def _historical_1255_runtime(tmp_path, monkeypatch):
    # Recreate the actual earlier image, which had neither later review pin.
    # This is test-only isolation, not a production fallback for unknown pins.
    monkeypatch.setattr(startup, "NEXT_REVIEW_SHA256", None)
    monkeypatch.setattr(startup, "NEXT_REVIEW", tmp_path / "absent-next.json")


def test_runtime_restore_review_is_pinned_and_matches_future_plan(tmp_path, monkeypatch):
    _historical_1255_runtime(tmp_path, monkeypatch)
    raw = json.loads((startup.ROOT / "docs/CLIENTFLOW_1255_ROTATION_REVIEW.json").read_text())
    monkeypatch.setattr(startup, "GENERAL_REVIEW_SHA256", None)
    monkeypatch.setattr(startup, "GENERAL_REVIEW", tmp_path / "absent-general.json")
    monkeypatch.setattr(startup, "load_registry", lambda: deepcopy(raw["old_registry"]))
    data, plan, archive, installed = startup.runtime_reviewed_transition()
    assert data == {**raw, "activation_enabled": True}
    assert (plan, archive, installed) == startup.reviewed_generalized_transition(raw)[1:]
    assert startup.GENERAL_REVIEW_SHA256 is None
    assert startup.fingerprint(startup.load_registry()) == plan["current_registry_fingerprint"]
    assert startup.reviewed_transition()[0]["schema_version"] == 1

    changed = tmp_path / "restore.json"
    changed.write_bytes(startup.RESTORE_1255_REVIEW.read_bytes() + b" ")
    monkeypatch.setattr(startup, "RESTORE_1255_REVIEW", changed)
    with pytest.raises(RuntimeError, match="restore review changed"):
        startup.runtime_reviewed_transition()


def test_restore_baseline_runtime_cannot_admit_new_registry(tmp_path, monkeypatch):
    _historical_1255_runtime(tmp_path, monkeypatch)
    raw = json.loads(startup.RESTORE_1255_REVIEW.read_bytes())
    monkeypatch.setattr(startup, "GENERAL_REVIEW_SHA256", None)
    monkeypatch.setattr(startup, "GENERAL_REVIEW", tmp_path / "absent-general.json")
    monkeypatch.setattr(startup, "load_registry", lambda: deepcopy(raw["old_registry"]))
    data, plan, _, _ = startup.runtime_reviewed_transition()
    monkeypatch.setattr(startup, "load_registry", lambda: data["new_registry"])
    historical, prior, _, _ = startup.runtime_reviewed_transition()
    assert historical["schema_version"] == 1
    monkeypatch.setattr(startup, "verify_inherited_mount", lambda *a, **k: None)
    with pytest.raises(RuntimeError, match="Unreviewed deployed registry"):
        startup.startup_mode(tmp_path, 9, historical, prior, plan["proposed_registry_fingerprint"],
                             artifact_owner=0)



def test_actual_1255_closed_orders_preserve_restore_plan_and_allow_pending_standard_binding():
    from service1.clientflow_managed_release_registry import require_closed_managed_binding, closed_promotion_mode
    from service1.clientflow_releases import load_catalog
    from service1.clientflow_qualification_planning import qualification_pending
    # This contract concerns the completed historical 1255 review, not the
    # currently selected 1256 interrupted-rotation recovery review.
    data, plan, archive, installed = startup.reviewed_transition()
    live = data["new_registry"]
    assert data["activation_enabled"] is True
    assert startup.load_registry()["releases"][:-1] == live["releases"]
    assert live["active"] == {"source_release_id": "clientflow-1.4.4-seq-1254",
        "target_release_id": "clientflow-1.4.5-seq-1255", "revision": 5, "enabled": False}
    assert startup.fingerprint(live) == plan["proposed_registry_fingerprint"]
    assert startup.fingerprint(live) != startup.enabled_successor_fingerprint(data)
    assert live["retained_release_ids"] == plan["after"]
    assert closed_promotion_mode(live, load_catalog(), data["expected_control"]) == "pending"
    target = archive["clientflow-1.4.5-seq-1255"]
    promoted = {**data["expected_control"], "stable_release_id": target["target_release_id"],
                "stable_bundle_sha256": target["bundle_sha256"], "revision": 6}
    assert closed_promotion_mode(live, load_catalog(), promoted) == "bound"
    assert require_closed_managed_binding(live, load_catalog(), promoted) == target
    assert not qualification_pending(live)
    assert installed == {3: "clientflow-1.4.4-seq-1254"}
    assert startup.reviewed_generalized_transition(
        json.loads(startup.RESTORE_1255_REVIEW.read_bytes())) == (data, plan, archive, installed)
    assert startup.RETIREMENT_REVIEW_SHA256 is None
