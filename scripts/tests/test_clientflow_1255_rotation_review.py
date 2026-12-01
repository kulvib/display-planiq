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
