"""Exact machine retry boundary, including the actual reviewed fleet edge."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from service1 import clientflow_machine_install as machine
from service1 import clientflow_machine_recovery_retry as recovery
from service1 import clientflow_managed_rollout as managed
from service1 import clientflow_qualification_authority as authority
from service1 import clientflow_qualification_evidence as evidence
from service1.clientflow_rollback_archive_reference import load_reference
from tests.test_clientflow_fleet_machine_scope import policies, binding


@pytest.fixture
def exercise(monkeypatch):
    _, edges = policies(-1)
    policy = edges[-1]
    now = datetime.now(timezone.utc)
    cid = 27
    failed = SimpleNamespace(id=str(uuid4()), client_id=cid, requested_by_user_id=None,
        allow_downgrade=False, state="rolled_back", requested_at=now-timedelta(minutes=2),
        completed_at=now-timedelta(minutes=1))
    original = binding(policy, cid)
    events = {
        "managed_forward_authorized": [SimpleNamespace(payload={machine.ORDER_FIELD: original})],
        "rollback_started": [SimpleNamespace(id=str(uuid4()), deployment_id=failed.id,
            credential_id=original["credential_id"], received_at=now-timedelta(seconds=61),
            payload={"failed_release_id":policy.target["target_release_id"],
                "restored_release_id":policy.source["target_release_id"]})],
        "rolled_back": [SimpleNamespace(id=str(uuid4()), deployment_id=failed.id,
            credential_id=original["credential_id"], received_at=failed.completed_at+timedelta(microseconds=5),
            payload={"failed_release_id":policy.target["target_release_id"],
                "restored_release_id":policy.source["target_release_id"]})],
    }
    monkeypatch.setattr(managed, "historical_order_policy", lambda *a: policy)
    monkeypatch.setattr(managed, "latest_order", lambda *a: failed)
    monkeypatch.setattr(managed, "_events", lambda s, did, kind: events.get(kind, []))
    monkeypatch.setattr(managed, "_credential_event", lambda s, row, kind: events[kind][0])
    monkeypatch.setattr(machine, "bound_order", lambda *a: original)
    monkeypatch.setattr(authority, "require_recovery_arm", lambda *a: None)
    monkeypatch.setattr(evidence, "classify_recovery", lambda *a: {"kind":"incoming_failed_update"})
    session = SimpleNamespace(get=lambda model, key: failed if key == failed.id else None)
    return session, policy, failed, original, events, now


def test_exact_parent_and_new_distinct_binding(exercise):
    session, policy, failed, original, _, now = exercise
    proof, observed = recovery.parent_evidence(session, failed, policy)
    assert observed == original and proof["failed_deployment_id"] == failed.id
    assert proof["highest_release_sequence"] == policy.target["target_release_sequence"]
    retry = SimpleNamespace(id=str(uuid4()), client_id=failed.client_id, requested_by_user_id=None,
                            requested_at=now)
    exact = {**original, "survey_id":str(uuid4()), recovery.FIELD:proof}
    assert machine.validate_binding(exact, retry, policy) == exact
    assert recovery.require_parent(session, retry, policy, exact) is failed
    for changes in ({"survey_id":original["survey_id"]}, {"credential_id":str(uuid4())},
                    {"organization_id":99}, {"registry_sha256":"0"*64},
                    {recovery.FIELD:{**proof, "recovery_journal_sha256":"0"*64}}):
        with pytest.raises(ValueError):
            recovery.require_parent(session, retry, policy, {**exact, **changes})
    with pytest.raises(ValueError):
        machine.validate_binding(exact, retry, policy, reinstall_binding={})
    retry.requested_at = failed.completed_at
    with pytest.raises(ValueError):
        recovery.require_parent(session, retry, policy, exact)


@pytest.mark.parametrize("case", ["unarmed", "wrong_edge", "wrong_credential", "wrong_client",
                                  "recovery_failed", "second_attempt", "human", "future_event"])
def test_unarmed_ambiguous_or_repeated_failure_never_retries(exercise, monkeypatch, case):
    from dataclasses import replace
    session, policy, failed, original, events, _ = exercise
    if case == "unarmed":
        def deny(*a):
            raise ValueError("No armed receipt")
        monkeypatch.setattr(authority, "require_recovery_arm", deny)
    elif case == "wrong_edge":
        monkeypatch.setattr(managed, "historical_order_policy",
                            lambda *a: replace(policy, revision=policy.revision+1))
    elif case == "wrong_credential":
        events["rolled_back"][0].credential_id = str(uuid4())
    elif case == "wrong_client":
        events["rolled_back"][0].deployment_id = str(uuid4())
    elif case == "recovery_failed":
        failed.state = "recovery_failed"
    elif case == "second_attempt":
        original[recovery.FIELD] = {}
    elif case == "human":
        failed.requested_by_user_id = 1
    else:
        events["rolled_back"][0].received_at = failed.requested_at-timedelta(seconds=1)
    assert recovery.eligible_parent(session, [failed], policy) is None
    with pytest.raises(ValueError):
        recovery.parent_evidence(session, failed, policy)


def test_idle_inventory_exact_archive_and_highwater(exercise):
    _, policy, failed, _, _, now = exercise
    references = {r["snapshot"]["target_release_id"]:r
                  for r in load_reference(managed.load_registry())["verified"]}
    sid, tid = policy.source["target_release_id"], policy.target["target_release_id"]
    seq = policy.target["target_release_sequence"]
    report = {"client_id":failed.client_id, "observed_at":now.isoformat(),
        "inventory":{"active_release_id":sid,"previous_release_id":None,
            "highest_release_sequence":seq, "records":[
                {**snap,"manifest_sha256":references[snap["target_release_id"]]["manifest_sha256"]}
                for snap in (policy.source,policy.target)]}}
    reconciled = {"installed":{failed.client_id:sid}, "installed_high_water":{failed.client_id:seq}}
    recovery.require_idle_inventory(report, reconciled, failed=failed, policy=policy, references=references)
    for case in ("stale", "previous", "wrong_floor", "wrong_target", "duplicate", "missing"):
        broken = deepcopy(report)
        inv = broken["inventory"]
        if case == "stale":
            broken["observed_at"] = failed.requested_at.isoformat()
        elif case == "previous":
            inv["previous_release_id"] = tid
        elif case == "wrong_floor":
            inv["highest_release_sequence"] -= 1
        elif case == "wrong_target":
            inv["records"][-1]["bundle_sha256"] = "0"*64
        elif case == "duplicate":
            inv["records"].append(inv["records"][0])
        else:
            inv["records"].pop()
        with pytest.raises(ValueError):
            recovery.require_idle_inventory(broken, reconciled, failed=failed,
                                            policy=policy, references=references)


def test_logical_cycle_tail_preserves_raw_failed_row(exercise, monkeypatch):
    session, policy, failed, original, _, _ = exercise
    proof, _ = recovery.parent_evidence(session, failed, policy)
    second = SimpleNamespace(id=str(uuid4()), state="succeeded")
    third = SimpleNamespace(id=str(uuid4()), state="succeeded")
    fourth = SimpleNamespace(id=str(uuid4()), state="succeeded")
    exact = {**original,recovery.FIELD:proof}
    monkeypatch.setattr(machine, "bound_order", lambda s,r: exact if r is second else original)
    rows = [failed,second,third,fourth]
    assert recovery.cycle_rows(session, rows) == [second,third,fourth]
    assert rows[0] is failed and failed.state == "rolled_back"
    assert recovery.eligible_parent(session, rows, policy) is None
    with pytest.raises(ValueError):
        recovery.cycle_rows(session, rows+[SimpleNamespace(id=str(uuid4()))])
    monkeypatch.setattr(machine, "bound_order", lambda *a: exact)
    with pytest.raises(ValueError):
        recovery.cycle_rows(session, rows)
