"""Operator-reviewed 1255 proposal; never grant live execution authority."""
from copy import deepcopy
import json

import pytest

from scripts import clientflow_rotation_startup as startup


def test_1255_review_only_proposal_preserves_exact_history_and_retry():
    raw = json.loads((startup.ROOT / "docs/CLIENTFLOW_1255_ROTATION_REVIEW.json").read_text())
    assert raw["activation_enabled"] is False
    assert raw["old_registry"] == startup.load_registry()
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
    assert startup.GENERAL_REVIEW_SHA256 is None
    assert not startup.GENERAL_REVIEW.exists()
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
    with pytest.raises(RuntimeError, match="pinned completed retirement"):
        startup.startup_mode(tmp_path, 9, enabled, plan,
                             startup.enabled_successor_fingerprint(enabled), artifact_owner=0)
