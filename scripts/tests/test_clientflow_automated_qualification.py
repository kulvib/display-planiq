from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import json

import pytest

from scripts import clientflow_automated_qualification as qualification


@pytest.fixture
def observed(monkeypatch):
    policy = replace(qualification.managed.current_policy(), enabled=False)
    snapshot = dict(policy.target)
    registry = {"retained_release_ids": [policy.source["target_release_id"], snapshot["target_release_id"]]}
    database = {"database_snapshot_complete": True, "blockers": [],
                "clients": {3: {"release_id": snapshot["target_release_id"],
                                "online": True, "evidence": "durable_installation"}}}
    monkeypatch.setattr(qualification.managed, "current_policy", lambda: policy)
    monkeypatch.setattr(qualification.managed, "load_registry", lambda: registry)
    monkeypatch.setattr(qualification, "collect_database", lambda *a, **k: database)
    for name in ("require_control_binding", "require_transition_security",
                 "require_quiescent_release_authority", "require_managed_interlocks",
                 "require_physical_target"):
        monkeypatch.setattr(qualification.managed, name, lambda *a, **k: None)
    monkeypatch.setattr(qualification, "load_reference", lambda _: {
        "workflow_run_id": 8, "verified": [{"snapshot": snapshot, "approval_run_id": 7,
            "manifest_sha256": "a" * 64, "source_tree_sha256": "b" * 64}]})
    monkeypatch.setattr(qualification, "observed_recoveries", lambda *a: [
        {"kind": "incoming_failed_update", "deployment_id": "test-only"}])
    return policy, database


def run(**kwargs):
    return qualification.observe_machine_qualification(None, 3,
        expected_runtime_commit="c" * 40, store_verified=kwargs.get("store", True),
        now=datetime(2026, 12, 3, tzinfo=timezone.utc))


def test_machine_observation_keeps_functional_and_human_evidence_distinct(observed):
    report = run()
    assert report["technical_checks_passed"] is True
    assert report["blockers"] == list(qualification.FUNCTIONAL_REQUIRED)
    assert report["all_required_checks_passed"] is False
    assert all(report[key] is False for key in ("human_attestation_created",
        "promotion_authorized", "deployment_authorized", "rotation_authorized", "deletion_authorized"))
    assert report["release"]["source_commit"] != report["runtime_commit"]
    assert run() == report
    copied = dict(report)
    digest = copied.pop("observation_sha256")
    assert hashlib.sha256(json.dumps(copied, sort_keys=True, separators=(",", ":"),
        ensure_ascii=True, allow_nan=False).encode("ascii")).hexdigest() == digest


def test_open_policy_store_and_incomplete_inventory_are_fail_closed(monkeypatch, observed):
    policy, database = observed
    monkeypatch.setattr(qualification.managed, "current_policy", lambda: replace(policy, enabled=True))
    database["clients"][3]["online"] = False
    report = run(store=False)
    assert report["technical_checks_passed"] is False
    assert {"closed_order_policy", "retained_store_exact", "client_inventory_complete"} <= set(report["blockers"])


def test_wrong_release_archive_and_missing_recovery_do_not_pass(monkeypatch, observed):
    monkeypatch.setattr(qualification, "load_reference", lambda _: {"verified": []})
    monkeypatch.setattr(qualification, "observed_recoveries", lambda *a: [])
    report = run()
    assert {"reviewed_archive_provenance", "authenticated_recovery"} <= set(report["blockers"])


def test_recovery_is_not_selected_rollback_or_reinstall(observed):
    report = run()
    assert next(row for row in report["checks"] if row["check"] == "authenticated_recovery")["state"] == "PASS"
    assert {"selected_server_rollback", "selected_local_rollback",
            "forward_reinstall_after_selected_rollback"} <= set(report["blockers"])


def test_untrusted_runtime_identity_rejected(observed):
    with pytest.raises(ValueError):
        qualification.observe_machine_qualification(None, 3,
            expected_runtime_commit="main", store_verified=True)
