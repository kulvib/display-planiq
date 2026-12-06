from dataclasses import replace
from types import SimpleNamespace

import pytest

from service1 import clientflow_managed_rollout as managed
from service1.clientflow_qualification_evidence import classify_recovery, require_restored_target_tail
from service1.clientflow_qualification_planning import qualification_order_payload


def setup(monkeypatch, direction="outgoing"):
    policy = managed.current_policy()
    incoming = {**policy.target, "target_release_id": "test-successor",
                "target_release_sequence": policy.target["target_release_sequence"]+1,
                "bundle_sha256": "b"*64}
    historic = (replace(policy, source=policy.target, target=incoming, revision=policy.revision+1)
                if direction == "outgoing" else policy)
    row = SimpleNamespace(id="deployment-1", client_id=19, state="rolled_back", completed_at=object(),
                          requested_by_user_id=1)
    marker = SimpleNamespace(credential_id=None, payload=qualification_order_payload(
        source=historic.source, target=historic.target, revision=historic.revision, client_id=19))
    monkeypatch.setattr(managed, "historical_order_policy", lambda *a: historic)
    monkeypatch.setattr(managed, "_events", lambda *a: [marker] if direction == "outgoing" else [])
    from service1 import clientflow_qualification_authority as authority
    monkeypatch.setattr(authority, "require_recovery_arm", lambda *a: None)
    calls = []
    monkeypatch.setattr(managed, "require_restored_source", lambda *a: calls.append(a))
    return policy, row, marker, calls


def test_incoming_and_outgoing_have_distinct_release_bindings(monkeypatch):
    policy, row, marker, calls = setup(monkeypatch)
    proof = classify_recovery(None, row, policy)
    assert proof["kind"] == "outgoing_qualification_restore"
    assert proof["restored_release_id"] == policy.target["target_release_id"]
    assert len(calls) == 1
    policy, row, marker, calls = setup(monkeypatch, "incoming")
    proof = classify_recovery(None, row, policy)
    assert proof["kind"] == "incoming_failed_update"
    assert proof["failed_release_id"] == policy.target["target_release_id"]


@pytest.mark.parametrize("case", ["missing", "duplicate", "wrong_client", "wrong_hash",
                                 "client_marker", "nonterminal", "wrong_revision", "bad_recovery"])
def test_recovery_rejects_missing_or_mixed_authority(monkeypatch, case):
    policy, row, marker, calls = setup(monkeypatch)
    if case == "missing":
        monkeypatch.setattr(managed, "_events", lambda *a: [])
    elif case == "duplicate":
        monkeypatch.setattr(managed, "_events", lambda *a: [marker, marker])
    elif case == "wrong_client":
        marker.payload["client_id"] = 20
    elif case == "wrong_hash":
        marker.payload["target"]["bundle_sha256"] = "c"*64
    elif case == "client_marker":
        marker.credential_id = "client-credential"
    elif case == "nonterminal":
        row.state = "rolling_back"
    elif case == "wrong_revision":
        marker.payload["policy_revision"] += 1
    else:
        def deny(*args):
            raise managed.ManagedRolloutDenied("Missing same-credential proof")
        monkeypatch.setattr(managed, "require_restored_source", deny)
    with pytest.raises(managed.ManagedRolloutDenied):
        classify_recovery(None, row, policy)


def test_restored_target_reproves_original_installation_without_rewriting_history(monkeypatch):
    policy, row, marker, calls = setup(monkeypatch)
    client = SimpleNamespace(id=19)
    installed = []
    monkeypatch.setattr(managed, "require_installed_evidence", lambda *a: installed.append(a))
    proof = require_restored_target_tail(None, client, row, policy)
    assert proof["kind"] == "outgoing_qualification_restore"
    assert installed == [(None, client, policy.target)]
    assert row.state == "rolled_back"


def test_selected_recovery_binds_client_and_acceptance(monkeypatch):
    from datetime import datetime, timedelta
    from service1.clientflow_qualification_evidence import require_selected_recovery, require_acceptance_recovery
    policy, row, _, _ = setup(monkeypatch)
    row.completed_at = datetime(2026, 11, 28, 12, 0)
    session = SimpleNamespace(get=lambda model, key: row if key == row.id else None)
    proof = require_selected_recovery(session, 19, policy, row.id)
    acceptance = SimpleNamespace(client_id=19, evidence={"machine_recovery":proof},
                                 created_at=row.completed_at+timedelta(seconds=1))
    assert require_acceptance_recovery(session, acceptance, policy) == proof
    with pytest.raises(managed.ManagedRolloutDenied):
        require_selected_recovery(session, 20, policy, row.id)
    with pytest.raises(managed.ManagedRolloutDenied):
        require_selected_recovery(session, 19, policy, "other")
    acceptance.created_at = row.completed_at-timedelta(seconds=1)
    with pytest.raises(managed.ManagedRolloutDenied):
        require_acceptance_recovery(session, acceptance, policy)
    acceptance.created_at = row.completed_at+timedelta(seconds=1)
    acceptance.evidence = {"machine_recovery":{**proof, "restored_bundle_sha256":"a"*64}}
    with pytest.raises(managed.ManagedRolloutDenied):
        require_acceptance_recovery(session, acceptance, policy)


@pytest.mark.parametrize("case,stage", [
    ("historic", "historical_policy_binding"),
    ("edge", "release_edge_binding"),
    ("authority", "qualification_authority"),
    ("arm", "recovery_arm"),
    ("journal", "authenticated_restoration_journal"),
])
def test_recovery_inventory_rejection_stage_is_bounded_and_redacted(monkeypatch, case, stage):
    from service1.clientflow_qualification_evidence import observe_recovery_inventory
    from service1 import clientflow_qualification_authority as authority
    policy, row, marker, _ = setup(monkeypatch)
    session = SimpleNamespace(exec=lambda _: SimpleNamespace(all=lambda: [row]))

    def deny(*args):
        raise managed.ManagedRolloutDenied("private journal details")

    if case == "historic":
        monkeypatch.setattr(managed, "historical_order_policy", deny)
    elif case == "edge":
        monkeypatch.setattr(managed, "historical_order_policy",
                            lambda *a: replace(policy, revision=policy.revision+9))
    elif case == "authority":
        marker.payload["client_id"] = 20
    elif case == "arm":
        monkeypatch.setattr(authority, "require_recovery_arm", deny)
    else:
        monkeypatch.setattr(managed, "require_restored_source", deny)
    assert observe_recovery_inventory(session, 19, policy) == {
        "candidate_count": 1, "proofs": [], "rejected_by_stage": {stage: 1}}


def test_recovery_inventory_empty_and_valid_remain_distinct(monkeypatch):
    from service1.clientflow_qualification_evidence import observe_recovery_inventory, observed_recoveries
    policy, row, _, _ = setup(monkeypatch)
    rows = []
    session = SimpleNamespace(exec=lambda _: SimpleNamespace(all=lambda: rows))
    assert observe_recovery_inventory(session, 19, policy) == {
        "candidate_count": 0, "proofs": [], "rejected_by_stage": {}}
    rows.append(row)
    report = observe_recovery_inventory(session, 19, policy)
    assert report["candidate_count"] == 1
    assert report["rejected_by_stage"] == {}
    assert report["proofs"] == observed_recoveries(session, 19, policy)
    assert report["proofs"][0]["kind"] == "outgoing_qualification_restore"


def test_machine_recovery_must_bind_original_update_credential(monkeypatch):
    from service1 import clientflow_machine_install as machine
    from service1.clientflow_qualification_evidence import observe_recovery_inventory
    policy, row, _, _ = setup(monkeypatch, "incoming")
    row.requested_by_user_id = None
    monkeypatch.setattr(machine, "bound_order", lambda *a: {"credential_id": "original"})
    monkeypatch.setattr(managed, "_credential_event",
                        lambda *a: SimpleNamespace(credential_id="original"))
    assert classify_recovery(None, row, policy)["kind"] == "incoming_failed_update"
    # Two mutually matching events from another credential are not the
    # original machine order's authenticated restoration.
    monkeypatch.setattr(managed, "_credential_event",
                        lambda *a: SimpleNamespace(credential_id="different"))
    with pytest.raises(managed.ManagedRolloutDenied):
        classify_recovery(None, row, policy)
    session = SimpleNamespace(exec=lambda _: SimpleNamespace(all=lambda: [row]))
    assert observe_recovery_inventory(session, 19, policy) == {
        "candidate_count": 1, "proofs": [],
        "rejected_by_stage": {"machine_recovery_credential_binding": 1}}
