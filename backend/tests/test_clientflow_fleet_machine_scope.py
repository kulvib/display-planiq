"""General machine bindings use exact reviewed edges and arbitrary client IDs."""
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

import pytest

from service1 import clientflow_machine_install as install, clientflow_managed_rollout as managed
from service1 import clientflow_machine_rollback as rollback
from service1.clientflow_fleet_review_chain import reviewed_chain, historical_base_for, base_registry
from service1.clientflow_fleet_machine_scope import PROOF_ENV
from service1.clientflow_managed_release_registry import transition_record
from clientflow_release_format.rollback_permit import reason_hash
from service1.clientflow_managed_rollback_authority import APPROVAL_TTL


def policies(index=0):
    entry = reviewed_chain()[index]
    review = entry["review"]
    registry = review["registry_draft"]
    active = registry["active"]
    result = []
    for edge in review["provisional_closed_edges"]:
        source, target = transition_record(registry, source=edge["source_release_id"],
            target=edge["target_release_id"], revision=edge["revision"])
        result.append(managed.ReleasePolicy(source["snapshot"], target["snapshot"], target["release"],
            active["revision"], False))
    return entry, result


def binding(policy, cid):
    scope = install._scope(policy, cid)
    return {"authority": install.AUTHORITY, "registry_sha256": scope["registry"],
            "rotation_plan_sha256": scope["plan"], "client_id": cid, "organization_id": 1,
            "credential_id": str(uuid4()), "survey_id": str(uuid4()),
            "source_commit": policy.target["source_commit"], "ci_run_id": 1, "ci_run_attempt": 1}


def test_general_machine_history_100_clients_and_all_prepared_edges():
    entry, edges = policies()
    assert len(edges) == 7
    for offset in range(100):
        cid = 1000 + offset
        policy = edges[offset % len(edges)]
        exact = binding(policy, cid)
        dep = SimpleNamespace(client_id=cid, requested_by_user_id=None)
        assert install.validate_binding(exact, dep, policy) == exact
        for changes in ({"client_id": cid+1}, {"registry_sha256": "0"*64},
                        {"rotation_plan_sha256": "0"*64}):
            with pytest.raises(ValueError):
                install.validate_binding({**exact, **changes}, dep, policy)
    with pytest.raises(ValueError):
        install._scope(replace(edges[0], revision=999), 1000)
    with pytest.raises(ValueError):
        install._scope(replace(edges[0], enabled=True), 1000)
    with pytest.raises(ValueError):
        install._scope(edges[0], 0)


def test_current_fleet_proof_and_actual_registry_are_required(monkeypatch):
    entry, edges = policies()
    policy = edges[-1]
    registry = entry["review"]["registry_draft"]
    monkeypatch.setattr(managed, "load_registry", lambda: deepcopy(registry))
    monkeypatch.setattr(managed, "active_policies", lambda *args: edges)
    monkeypatch.setenv("DATABASE_URL", install.DB_URL)
    monkeypatch.delenv(PROOF_ENV, raising=False)
    with pytest.raises(ValueError):
        install.require_current_scope(policy)
    monkeypatch.setenv(PROOF_ENV, entry["review"]["draft_registry_fingerprint"])
    install.require_current_scope(policy)
    monkeypatch.setattr(managed, "load_registry", base_registry)
    with pytest.raises(ValueError):
        install.require_current_scope(policy)


def test_generic_rollback_history_binds_exact_client_and_archive(monkeypatch):
    entry, edges = policies()
    registry = entry["review"]["registry_draft"]
    monkeypatch.setattr(managed, "load_registry", lambda: deepcopy(registry))
    refs = {row["snapshot"]["target_release_id"]: row for row in entry["reference"]["verified"]}
    policy = next(p for p in edges if p.source["target_release_id"] in registry["retained_release_ids"])
    cid = 1042
    scope = install._scope(policy, cid)
    did, sid, opid, cred = (str(uuid4()) for _ in range(4))
    ref = refs[scope["source"]]
    doc = {"schema_version": 2, "operation_id": opid, "client_id": cid,
           "actor_user_id": None, "organization_id": 1, "deployment_id": did,
           "credential_id": cred, "source": policy.target, "target": policy.source,
           "control_revision": scope["revision"], "registry_sha256": scope["registry"],
           "security_policy_sha256": "a"*64, "inventory_sha256": "b"*64,
           "survey_id": sid, "installation_source": "server",
           "highest_release_sequence": policy.target["target_release_sequence"],
           "reason": rollback.REASON, "reason_sha256": reason_hash(rollback.REASON),
           "authorization_at": 100, "authorization_expires_at": 100+APPROVAL_TTL,
           "target_manifest_sha256": ref["manifest_sha256"],
           "target_source_tree_sha256": ref["source_tree_sha256"],
           rollback.FIELD: {"authority": rollback.AUTHORITY, "rotation_plan_sha256": scope["plan"],
                            "first_installation_id": did, "survey_id": sid}}
    assert rollback.validate_document(doc) == doc[rollback.FIELD]
    for changes in ({"client_id": 0}, {"control_revision": 999}, {"registry_sha256": "0"*64},
                    {"target_manifest_sha256": "0"*64}, {"installation_source": "local"}):
        with pytest.raises(ValueError):
            rollback.validate_document({**doc, **changes})
    assert rollback.historical_policy(doc) == policy


def test_historical_audits_only_accept_exact_closed_chain():
    entry, _ = policies()
    registry = entry["review"]["registry_draft"]
    assert historical_base_for(registry) == base_registry()
    changed = deepcopy(registry)
    changed["active"]["enabled"] = True
    with pytest.raises(ValueError):
        historical_base_for(changed)


def test_actual_registered_fleet_scope_uses_reviewed_successor_and_no_open_authority(monkeypatch):
    from service1.clientflow_managed_release_registry import load_registry, require_closed_managed_binding
    from service1.clientflow_rollback_archive_reference import load_reference
    from service1.clientflow_rotation_planning import fingerprint
    entry, edges = policies(-1)
    review = entry["review"]
    registry = load_registry()
    assert registry == review["registry_draft"]
    assert fingerprint(registry) == review["draft_registry_fingerprint"]
    assert registry["active"]["revision"] == review["proposed_control"]["revision"]
    assert registry["active"]["enabled"] is False
    from service1.clientflow_managed_release_registry import closed_managed_catalog, closed_promotion_mode
    prior = closed_managed_catalog(registry, registry["active"]["source_release_id"])
    assert require_closed_managed_binding(registry, prior, review["proposed_control"])
    catalog = managed.load_catalog()
    if catalog == prior:
        assert catalog == review["catalog_unchanged"]
        stable = require_closed_managed_binding(registry, catalog, review["proposed_control"])
        assert stable["target_release_id"] == registry["active"]["source_release_id"]
        with pytest.raises(ValueError):
            closed_promotion_mode(registry, catalog, review["proposed_control"])
    else:
        assert closed_promotion_mode(registry, catalog, review["proposed_control"]) == "pending"
    assert load_reference(registry) == entry["reference"]
    assert all(policy in managed.active_policies() for policy in edges)
    for policy in edges:
        assert install.current_install_policy(policy.source["target_version"]) == policy
        assert install.execution_enabled(policy)
        assert install._scope(policy, 1000)["fleet"] is True
    monkeypatch.setenv("DATABASE_URL", install.DB_URL)
    monkeypatch.delenv(PROOF_ENV, raising=False)
    with pytest.raises(ValueError):
        install.require_current_scope(edges[-1])
    monkeypatch.setenv(PROOF_ENV, review["draft_registry_fingerprint"])
    install.require_current_scope(edges[-1])
    assert not any(review["proposed_control"][k] for k in (
        "fresh_install_open", "fleet_open", "cutover_enabled"))


@pytest.mark.parametrize("prepared,approved", [(False,False),(True,False),(True,True)])
def test_retry_expired_unissued_request_with_authenticated_cleanup(monkeypatch, prepared, approved):
    from service1 import clientflow_managed_rollback_preparation as prep
    from service1 import clientflow_managed_rollback_authority as authority
    from service1 import clientflow_managed_rollback_delivery as delivery
    from service1 import clientflow_managed_rollback_closure as closure
    row = SimpleNamespace(id="operation")
    doc = {"schema_version":2,"installation_source":"server","authorization_expires_at":100}
    body = {"request":doc,"request_sha256":"a"*64}
    cancel = SimpleNamespace(received_at=101,payload={"operation_id":row.id,
        "request_sha256":body["request_sha256"],"reason":"selected_authorization_expired",
        "authorization_expires_at":100})
    proof = SimpleNamespace(received_at=80,payload={"proof_sha256":"b"*64})
    approval = SimpleNamespace(received_at=90,payload={"proof_sha256":"b"*64})
    ack = SimpleNamespace(received_at=102)
    markers = {prep.CANCELLED:cancel,prep.PREPARED:proof if prepared else None,
               authority.APPROVED:approval if approved else None}
    session = SimpleNamespace(get=lambda *args:None)
    monkeypatch.setattr(rollback,"validate_document",lambda doc:None)
    monkeypatch.setattr(prep,"_marker",lambda *args:markers.get(args[-1]))
    monkeypatch.setattr(authority,"_marker",lambda *args:markers.get(args[-1]))
    monkeypatch.setattr(prep,"cancellation_ack",lambda *args:ack)
    monkeypatch.setattr(delivery,"_result",lambda *args:None)
    monkeypatch.setattr(closure,"_closed_marker",lambda *args:None)
    assert rollback.retry_ack(session,row,body) is ack
    # A missing authenticated acknowledgement is never a retry grant.
    monkeypatch.setattr(prep,"cancellation_ack",lambda *args:None)
    assert rollback.retry_ack(session,row,body) is None
    monkeypatch.setattr(prep,"cancellation_ack",lambda *args:ack)
    # Any fence, permit, result or closure prevents automatic retry.
    markers[authority.ISSUED] = SimpleNamespace()
    assert rollback.retry_ack(session,row,body) is None
    markers[authority.ISSUED] = None
    session.get = lambda *args:SimpleNamespace()
    assert rollback.retry_ack(session,row,body) is None
    session.get = lambda *args:None
    monkeypatch.setattr(delivery,"_result",lambda *args:SimpleNamespace())
    assert rollback.retry_ack(session,row,body) is None
    monkeypatch.setattr(delivery,"_result",lambda *args:None)
    monkeypatch.setattr(closure,"_closed_marker",lambda *args:SimpleNamespace())
    assert rollback.retry_ack(session,row,body) is None
    monkeypatch.setattr(closure,"_closed_marker",lambda *args:None)
    if prepared:
        proof.received_at = 103
        with pytest.raises(ValueError):
            rollback.retry_ack(session,row,body)
        proof.received_at = 80
    if approved:
        approval.payload["proof_sha256"] = "c"*64
        with pytest.raises(ValueError):
            rollback.retry_ack(session,row,body)
        approval.payload["proof_sha256"] = "b"*64
        markers[prep.PREPARED] = None
        with pytest.raises(ValueError):
            rollback.retry_ack(session,row,body)


@pytest.mark.parametrize("state", [None,"approved","fenced"])
def test_expired_machine_cycle_distinguishes_unissued_from_fenced(monkeypatch,state):
    from service1 import clientflow_managed_rollback_preparation as prep
    from service1 import clientflow_managed_rollback_authority as authority
    from scripts.clientflow_machine_rollback_cycle import pending_phase
    row = SimpleNamespace(id="operation")
    body = {"request":{"authorization_expires_at":100}}
    session = SimpleNamespace(get=lambda *args:None)
    monkeypatch.setattr(authority,"_now",lambda:101)
    monkeypatch.setattr(authority,"_marker",lambda *args:None)
    monkeypatch.setattr(prep,"_status",lambda *args:{"state":"prepared",
        "execution":{"state":state} if state else None})
    assert pending_phase(session,row,body) == (
        "rollback_fenced" if state == "fenced" else "rollback_wait_expired_client")
    monkeypatch.setattr(authority,"_now",lambda:99)
    assert pending_phase(session,row,body) == {
        None:"rollback_prepared","approved":"rollback_approved","fenced":"rollback_fenced"}[state]

def test_immutable_scope_plan_compiles_once_and_revalidates_every_caller(monkeypatch):
    from service1 import clientflow_fleet_machine_scope as scope
    from service1.clientflow_rotation_planning import fingerprint
    entry, edges = policies(-1)
    original_compile = scope.filesystem_plan
    original_chain = scope.reviewed_chain
    expected = fingerprint(original_compile(entry["predecessor"], entry["review"]))
    calls = {"compile": 0, "chain": 0}

    def compile_plan(*args):
        calls["compile"] += 1
        return original_compile(*args)

    def read_chain():
        calls["chain"] += 1
        return original_chain()

    scope._reviewed_plan_digest.cache_clear()
    scope._reviewed_targets.cache_clear()
    monkeypatch.setattr(scope, "filesystem_plan", compile_plan)
    monkeypatch.setattr(scope, "reviewed_chain", read_chain)
    try:
        for index in range(100):
            policy = edges[index % len(edges)]
            actual = scope.scope_for(policy, index + 1)
            assert actual == {"source": policy.source["target_release_id"],
                "target": policy.target["target_release_id"],
                "stable": entry["review"]["current_control"]["stable_release_id"],
                "revision": policy.revision,
                "registry": entry["review"]["draft_registry_fingerprint"],
                "plan": expected, "correction": True, "fleet": True}
            actual["plan"] = "0" * 64
            assert scope.scope_for(policy, index + 1)["plan"] == expected
        policy = edges[0]
        for changed in (
            replace(policy, source={**policy.source, "bundle_sha256": "0"*64}),
            replace(policy, target={**policy.target, "bundle_sha256": "0"*64}),
            replace(policy, release={**policy.release, "update_allowed": False}),
            replace(policy, revision=policy.revision + 1),
            replace(policy, revision=True),
            replace(policy, enabled=True),
        ):
            with pytest.raises(ValueError):
                scope.scope_for(changed, 1)
        for invalid in (False, 0, -1, "1"):
            with pytest.raises(ValueError):
                scope.scope_for(policy, invalid)
        unknown = replace(policy, target={**policy.target,
            "target_release_id": "unregistered"})
        assert scope.scope_for(unknown, 1) is None
        assert calls == {"compile": 1, "chain": 1}
        assert scope._reviewed_plan_digest.cache_info().currsize == 1
    finally:
        scope._reviewed_plan_digest.cache_clear()
        scope._reviewed_targets.cache_clear()


def test_cached_scope_preserves_all_historical_plan_fingerprints():
    from service1 import clientflow_fleet_machine_scope as scope
    from service1.clientflow_rotation_planning import fingerprint
    for index, entry in enumerate(reviewed_chain()):
        _, edges = policies(index)
        expected = fingerprint(scope.filesystem_plan(entry["predecessor"], entry["review"]))
        for policy in edges:
            assert scope.scope_for(policy, 1)["plan"] == expected
            assert scope.scope_for(policy, 100)["plan"] == expected

