"""Machine recovery exercise contracts; all review hashes are test fixtures."""
from datetime import datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest

from service1 import clientflow_deployments as deployments
from service1 import clientflow_machine_install as machine
from service1 import clientflow_machine_recovery_exercise as exercise
from service1 import clientflow_machine_recovery_retry as retry
from service1 import clientflow_managed_rollout as managed
from service1 import clientflow_qualification_authority as qualification
from service1.clientflow_qualification_planning import QUALIFICATION_EVENT, qualification_order_payload
from tests.test_clientflow_fleet_machine_scope import policies, binding


@pytest.fixture
def reviewed(monkeypatch):
    entry, edges = policies(-1)
    retained = entry["review"]["registry_draft"]["retained_release_ids"]
    policy = next(p for p in edges if p.source["target_release_id"] in retained)
    cid = 27
    scope = machine.fleet_scope(policy, cid)
    pin = {"registry_sha256":scope["registry"],
        "source_release_id":policy.source["target_release_id"],
        "target_release_id":policy.target["target_release_id"],
        "source_bundle_sha256":policy.source["bundle_sha256"],
        "target_bundle_sha256":policy.target["bundle_sha256"],
        "target_source_commit":policy.target["source_commit"],
        "guard_sha256":"a"*64, "unit_sha256":"b"*64}
    monkeypatch.setattr(exercise,"REVIEW_PINS",(pin,))
    row = SimpleNamespace(id=str(uuid4()),client_id=cid,requested_by_user_id=None,
        requested_at=datetime(2026,12,6,12),completed_at=None,state="authorized",
        bundle_sha256=policy.target["bundle_sha256"])
    exact = {**binding(policy,cid),exercise.FIELD:exercise.reviewed_for(policy,cid)}
    return policy,row,exact,pin


def test_default_closed_and_no_query_without_pin(monkeypatch):
    monkeypatch.setattr(exercise,"REVIEW_PINS",())
    _,edges=policies(-1)
    for policy in edges:
        assert exercise.available_binding(None,policy,27) is None
        assert exercise.expired_unarmed_id(None,policy.target["target_release_id"],
                                           now=datetime(2026,12,6)) is None


def test_review_key_is_the_exact_source_and_target_without_arming_another_client(reviewed, monkeypatch):
    policy, row, exact, pin = reviewed
    other = {**pin, "source_release_id": "unrelated-source", "source_bundle_sha256": "c" * 64}
    monkeypatch.setattr(exercise, "REVIEW_PINS", (pin, other))
    assert exercise.reviewed_for(policy, row.client_id) == exact[exercise.FIELD]
    session = SimpleNamespace(exec=lambda _: SimpleNamespace(first=lambda: "already-exercised"))
    assert exercise.available_binding(session, policy, row.client_id) is None


def test_exact_review_and_one_exercise_per_release(reviewed,monkeypatch):
    policy,row,exact,pin=reviewed
    assert machine.validate_binding(exact,row,policy)==exact
    assert exercise.reviewed_for(policy,101)==exact[exercise.FIELD]
    with pytest.raises(ValueError):
        machine.validate_binding({**exact,retry.FIELD:{}},row,policy)
    with pytest.raises(ValueError):
        machine.validate_binding(exact,row,policy,reinstall_binding={})
    prior=None
    session=SimpleNamespace(exec=lambda _:SimpleNamespace(first=lambda:prior))
    assert exercise.available_binding(session,policy,row.client_id)==exact[exercise.FIELD]
    prior="prior-marker"
    assert exercise.available_binding(session,policy,101) is None
    for changed in ({**pin,"registry_sha256":"0"*64},
                    {**pin,"target_bundle_sha256":"0"*64},
                    {**pin,"guard_sha256":"invalid"}):
        monkeypatch.setattr(exercise,"REVIEW_PINS",(changed,))
        with pytest.raises(ValueError):
            exercise.reviewed_for(policy,row.client_id)
    monkeypatch.setattr(exercise,"REVIEW_PINS",(pin,pin))
    with pytest.raises(ValueError):
        exercise.reviewed_for(policy,row.client_id)


@pytest.fixture
def arming(reviewed,monkeypatch):
    policy,row,exact,_=reviewed
    credential=exact["credential_id"]
    events={
        "managed_forward_authorized":[SimpleNamespace(credential_id=None,
            payload={machine.ORDER_FIELD:exact})],
        QUALIFICATION_EVENT:[SimpleNamespace(credential_id=None,
            payload=qualification_order_payload(source=policy.source,target=policy.target,
                revision=policy.revision,client_id=row.client_id))],
        qualification.WINDOW_EVENT:[SimpleNamespace(credential_id=None,
            payload=qualification._window_payload(row,credential))],
    }
    monkeypatch.setattr(managed,"is_managed",lambda *a:True)
    monkeypatch.setattr(managed,"historical_order_policy",lambda *a:policy)
    monkeypatch.setattr(managed,"_events",lambda s,d,k:events.get(k,[]))
    monkeypatch.setattr(managed,"has_slot",lambda *a:bool(events.get(managed.SLOT_EVENT)))
    monkeypatch.setattr(machine,"bound_order",lambda *a:exact)
    monkeypatch.setattr(machine,"require_current_scope",lambda *a:None)
    monkeypatch.setenv(qualification.ENABLE_FLAG,"0")
    for name in ("lock_system_client","require_control_binding","require_managed_interlocks",
                 "require_transition_security","require_scope_binding","require_source_evidence"):
        monkeypatch.setattr(managed,name,lambda *a,**k:None)
    def require_credential(s,d,c):
        assert d is row
        managed.require(c==credential,"wrong credential")
    monkeypatch.setattr(managed,"require_credential",require_credential)
    monkeypatch.setattr(managed,"load_client_presence",lambda *a:
        SimpleNamespace(status=SimpleNamespace(is_online=True,agent_version=policy.source["target_version"])))
    monkeypatch.setattr(managed,"queue_has_capacity",lambda *a:True)
    monkeypatch.setattr(deployments,"deployment_for_update",lambda *a:row)
    monkeypatch.setattr(deployments,"utcnow",lambda:row.requested_at+timedelta(seconds=30))
    monkeypatch.setattr(qualification,"require_enabled_control",
                        lambda *a,**k:pytest.fail("legacy qualification authority used"))
    def append(s,**kw):
        assert kw["deployment_id"]==row.id
        events.setdefault(kw["event_type"],[]).append(
            SimpleNamespace(credential_id=kw.get("credential_id"),payload=kw["payload"]))
    monkeypatch.setattr(deployments,"append_event",append)
    session=SimpleNamespace(refresh=lambda *a:None,get=lambda *a:object(),flush=lambda:None)
    return session,policy,row,exact,events


def test_machine_arm_and_visibility_without_legacy_flag(arming,monkeypatch):
    session,policy,row,exact,events=arming
    credential=exact["credential_id"]
    assert qualification.marker(session,row)==policy
    assert not qualification.armed(session,row,policy)
    monkeypatch.setattr(machine,"require_access",lambda *a:None)
    assert not machine.visible_to_updater(session,row,credential)
    receipt=qualification.preview_arm(session,row,credential)
    with pytest.raises(ValueError):
        qualification.preview_arm(session,row,str(uuid4()))
    with pytest.raises(ValueError):
        qualification.arm(session,row,credential,"0"*64)
    digest=qualification.receipt_digest(receipt)
    assert qualification.arm(session,row,credential,digest) is row
    assert qualification.armed(session,row,policy)
    assert machine.visible_to_updater(session,row,credential)
    assert qualification.arm(session,row,credential,digest) is row
    assert len(events[qualification.ARM_EVENT])==len(events[managed.SLOT_EVENT])==1
    monkeypatch.setenv(qualification.ENABLE_FLAG,"1")
    with pytest.raises(ValueError):
        qualification.preview_arm(session,row,credential)


def test_expiry_never_cancels_armed_or_staged_order(arming,monkeypatch):
    session,_,row,_,events=arming
    now=row.requested_at+timedelta(seconds=qualification.WINDOW_SECONDS+1)
    calls=[]
    session.get=lambda *a:row
    session.exec=lambda *a:SimpleNamespace(first=lambda:None)
    monkeypatch.setattr(deployments,"cancel_deployment",lambda *a,**k:calls.append(k))
    events[qualification.ARM_EVENT]=[object()]
    assert not exercise.reconcile_expired_unarmed(session,row.id,now=now)
    events[qualification.ARM_EVENT]=[]
    events[managed.SLOT_EVENT]=[object()]
    assert not exercise.reconcile_expired_unarmed(session,row.id,now=now)
    events[managed.SLOT_EVENT]=[]
    row.state="staged"
    assert not exercise.reconcile_expired_unarmed(session,row.id,now=now)
    assert not calls
    row.state="authorized"
    assert exercise.reconcile_expired_unarmed(session,row.id,now=now)
    assert len(calls)==1 and calls[0]["deployment_id"]==row.id


def test_historical_arm_activation_and_recovery_chronology(arming,monkeypatch):
    session,policy,row,exact,events=arming
    credential=exact["credential_id"]
    qualification.arm(session,row,credential,
                      qualification.receipt_digest(qualification.receipt(row,policy)))
    base=row.requested_at
    events[qualification.WINDOW_EVENT][0].received_at=base+timedelta(seconds=1)
    events[qualification.ARM_EVENT][0].received_at=base+timedelta(seconds=2)
    row.completed_at=base+timedelta(seconds=6)
    row.state="rolled_back"
    journal={k:SimpleNamespace(credential_id=credential,
        received_at=base+timedelta(seconds=t))
        for k,t in (("activation_started",3),("rollback_started",5),("rolled_back",7))}
    monkeypatch.setattr(managed,"_credential_event",lambda s,r,k:journal[k])
    monkeypatch.setattr(machine,"require_current_scope",lambda *a:pytest.fail("historic proof requires live startup"))
    qualification.require_recovery_arm(session,row)
    journal["activation_started"].received_at=base+timedelta(seconds=1)
    with pytest.raises(ValueError):
        qualification.require_recovery_arm(session,row)


def test_pending_discovery_is_machine_only_and_does_not_create_or_arm(arming, monkeypatch):
    session, policy, row, exact, events = arming
    credential = exact["credential_id"]
    assert exercise.pending_arm(session, None, credential) is None
    row.requested_by_user_id = 4
    assert exercise.pending_arm(session, row, credential) is None
    row.requested_by_user_id = None
    assert exercise.pending_arm(session, row, credential) == qualification.receipt(row, policy)
    assert not events.get(qualification.ARM_EVENT)
    assert not events.get(managed.SLOT_EVENT)
    with pytest.raises(ValueError):
        exercise.pending_arm(session, row, str(uuid4()))
    qualification.arm(session, row, credential,
        qualification.receipt_digest(qualification.receipt(row, policy)))
    assert exercise.pending_arm(session, row, credential) is None


def test_new_release_scope_uses_only_actual_reviewed_exercise_not_all_100_clients(arming, monkeypatch):
    session, policy, row, exact, events = arming
    monkeypatch.setattr(exercise, "FIRST_SCOPED_SEQUENCE", policy.target["target_release_sequence"])
    monkeypatch.setattr(managed, "active_policies", lambda: (policy,))
    approved = set(range(1, 101))
    rows = []
    session.exec = lambda _: SimpleNamespace(all=lambda: rows)
    assert exercise.qualification_clients(session, policy, approved) == set()
    rows.append(row)
    assert exercise.qualification_clients(session, policy, approved) == {row.client_id}
    with pytest.raises(ValueError):
        exercise.qualification_clients(session, policy, approved - {row.client_id})
    rows.append(row)
    with pytest.raises(ValueError):
        exercise.qualification_clients(session, policy, approved)
    monkeypatch.setattr(exercise, "FIRST_SCOPED_SEQUENCE", policy.target["target_release_sequence"] + 1)
    assert exercise.qualification_clients(session, policy, approved) == approved


@pytest.mark.parametrize("sequence,revision,predecessor", [(1260, 10, 1259), (1261, 11, 1260), (1262, 12, 1261), (1263, 13, 1262), (1264, 14, 1263), (1265, 15, 1264), (1266, 16, 1265), (1267, 17, 1266), (1268, 18, 1267), (1269, 19, 1268), (1270, 20, 1269), (1271, 21, 1270), (1272, 22, 1271), (1273, 23, 1272)])
def test_registered_recovery_reviews_are_exact_and_never_ordinary_authority(sequence, revision, predecessor):
    from service1.clientflow_fleet_review_chain import reviewed_chain
    from service1.clientflow_managed_release_registry import transition_record
    entry = next(item for item in reviewed_chain()
                 if item["review"]["incoming"]["target_release_sequence"] == sequence)
    registry = entry["review"]["registry_draft"]
    active = registry["active"]
    assert active["enabled"] is False
    assert active["revision"] == revision
    reviewed = []
    for edge in registry["transitions"]:
        if edge["target_release_id"] != active["target_release_id"] or edge["revision"] != active["revision"]:
            continue
        source, target = transition_record(registry, source=edge["source_release_id"],
            target=edge["target_release_id"], revision=edge["revision"])
        policy = managed.ReleasePolicy(source["snapshot"], target["snapshot"],
            target["release"], active["revision"], False)
        result = exercise.reviewed_for(policy, 3)
        if source["snapshot"]["target_release_sequence"] == predecessor:
            assert result is not None
            assert exercise.reviewed_for(policy, 100) == result
            reviewed.append(result)
        else:
            assert result is None
    assert len(reviewed) == 1
    pin = next(pin for pin in exercise.REVIEW_PINS
               if pin["target_release_id"] == active["target_release_id"])
    assert pin["registry_sha256"] == entry["review"]["draft_registry_fingerprint"]
    assert pin["guard_sha256"] == "9472be3c453004a5995293dfed27cc7d9d17d9aaf4058ed4888ab5e695f02156"
    assert pin["unit_sha256"] == "76fdbccad29ef1a0a4daf478b6377caf3e2451b58acffc544e072c3537bc1ec8"

def test_recovery_review_does_not_copy_entire_chain_on_hot_path(reviewed, monkeypatch):
    from service1 import clientflow_fleet_review_chain as chain
    from service1 import clientflow_fleet_machine_scope as scope

    policy, row, exact, pin = reviewed
    # Scope is already verified and warm. The recovery pin must never copy the
    # full historical chain for each nested credential-bound event validation.
    scope.scope_for(policy, row.client_id)
    monkeypatch.setattr(chain, "reviewed_chain",
        lambda: pytest.fail("hot path copied entire review history"))
    for cid in range(1, 101):
        assert exercise.reviewed_for(policy, cid) == exact[exercise.FIELD]
    retained = chain.reviewed_retained_release_ids(pin["registry_sha256"])
    assert isinstance(retained, frozenset)
    assert {pin["source_release_id"], pin["target_release_id"]} <= retained
    copy = chain.reviewed_entry_for(pin["registry_sha256"])
    copy["review"]["registry_draft"]["retained_release_ids"].clear()
    assert chain.reviewed_retained_release_ids(pin["registry_sha256"]) == retained
    with pytest.raises(ValueError):
        chain.reviewed_retained_release_ids("0" * 64)
