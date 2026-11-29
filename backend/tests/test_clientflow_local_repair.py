from datetime import datetime, timedelta
from types import SimpleNamespace
from dataclasses import replace
from uuid import uuid4

import pytest

from service1 import clientflow_local_repair as repair
from service1 import clientflow_managed_rollout as managed
from service1 import clientflow_qualification_authority as qualification


@pytest.fixture
def incident(monkeypatch):
    from scripts.tests.qualification_registry_fixture import pre_rotation_registry
    monkeypatch.setattr(managed, "load_registry", pre_rotation_registry)
    primary = managed.current_policy()
    source, target, revision = qualification.current_qualification()[1].source, qualification.current_qualification()[1].target, primary.revision + 1
    policy = replace(primary, source=source, target=target, revision=revision)
    now = datetime(2026, 11, 29, 11, 3, 38)
    row = SimpleNamespace(id=str(uuid4()), client_id=3, state="recovery_failed",
        completed_at=now, failure_code="local_activation_recovery_failed")
    events = {
        "activation_started": [SimpleNamespace(credential_id="cred", received_at=now-timedelta(minutes=4),
                                               payload={"previous_state":"staged"})],
        "recovery_failed": [SimpleNamespace(credential_id="cred", received_at=now,
                                            payload={"failure_code":row.failure_code})],
    }
    monkeypatch.setattr(managed, "is_managed", lambda *a: True)
    monkeypatch.setattr(managed, "historical_order_policy", lambda *a: policy)
    monkeypatch.setattr(managed, "_events", lambda _, ident, kind: events.get(kind, []))
    def event(_, __, kind):
        rows = events[kind]
        managed.require(len(rows)==1 and rows[0].credential_id is not None, "Missing credential event")
        return rows[0]
    monkeypatch.setattr(managed, "_credential_event", event)
    monkeypatch.setattr(qualification, "marker", lambda *a: policy)
    monkeypatch.setattr(qualification, "armed", lambda *a: True)
    monkeypatch.setattr(qualification, "credential_binding", lambda *a: "cred")
    return row, policy, events, now


def machine(incident):
    row, policy, events, now = incident
    proof = repair.proof_document(row, policy, "b"*64, policy.target["target_release_sequence"])
    sha = repair.digest(proof)
    events[repair.REPORT] = [SimpleNamespace(credential_id="cred", received_at=now+timedelta(seconds=1),
                                            payload={"proof":proof,"proof_sha256":sha})]
    return sha


def operator(incident):
    row, policy, events, now = incident
    sha = machine(incident)
    events[repair.ACK] = [SimpleNamespace(credential_id=None, received_at=now+timedelta(seconds=2),
        payload={"restored_version":policy.source["target_version"],"verified_local_state":True,
                 "actor_user_id":1,"reason":"Verified physically","proof_sha256":sha})]
    return sha


def test_repair_keeps_original_failure_and_requires_all_three_stages(incident):
    row, policy, events, now = incident
    assert repair.inspect(None,row)["stage"] == "awaiting_client"
    sha = machine(incident)
    assert repair.inspect(None,row)["stage"] == "awaiting_admin"
    with pytest.raises(managed.ManagedRolloutDenied):
        repair.require_completed(None,row)
    assert operator(incident) == sha
    assert repair.inspect(None,row)["stage"] == "awaiting_local_finalize"
    with pytest.raises(managed.ManagedRolloutDenied):
        repair.require_completed(None,row)
    events[repair.FINAL] = [SimpleNamespace(credential_id="cred",received_at=now+timedelta(seconds=3),
        payload={"proof_sha256":sha,"coordinator_released":True})]
    result = repair.require_completed(None,row)
    assert result["stage"] == "finalized" and result["automatic_recovery_passed"] is False
    assert row.state == "recovery_failed"
    assert result["deployment_authorized"] is False


@pytest.mark.parametrize("kind", ["wrong_credential","wrong_digest","wrong_release","wrong_high_water",
                                 "wrong_actor","no_report","duplicate_final","early_final","wrong_scope"])
def test_tampered_repair_never_grants_installation_proof(incident, kind):
    row, policy, events, now = incident
    sha = operator(incident)
    events[repair.FINAL] = [SimpleNamespace(credential_id="cred",received_at=now+timedelta(seconds=3),
        payload={"proof_sha256":sha,"coordinator_released":True})]
    if kind == "wrong_credential": events[repair.FINAL][0].credential_id="other"
    elif kind == "wrong_digest": events[repair.FINAL][0].payload["proof_sha256"]="a"*64
    elif kind == "wrong_release": events[repair.REPORT][0].payload["proof"]["source"]["target_release_id"]="other"
    elif kind == "wrong_high_water": events[repair.REPORT][0].payload["proof"]["highest_release_sequence"]-=1
    elif kind == "wrong_actor": events[repair.ACK][0].payload["actor_user_id"]=True
    elif kind == "no_report": events.pop(repair.REPORT)
    elif kind == "duplicate_final": events[repair.FINAL].append(events[repair.FINAL][0])
    elif kind == "early_final": events[repair.FINAL][0].received_at=now
    else: events["recovery_failed"][0].credential_id="other"
    with pytest.raises(managed.ManagedRolloutDenied):
        repair.require_completed(None,row)


def test_repair_never_becomes_automatic_recovery_proof(incident):
    from service1.clientflow_qualification_evidence import classify_recovery
    row, policy, events, now = incident
    sha=operator(incident)
    events[repair.FINAL] = [SimpleNamespace(credential_id="cred",received_at=now+timedelta(seconds=3),
        payload={"proof_sha256":sha,"coordinator_released":True})]
    assert repair.require_completed(None,row)
    with pytest.raises(managed.ManagedRolloutDenied):
        classify_recovery(None,row,policy)
