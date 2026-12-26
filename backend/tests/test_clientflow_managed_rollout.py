from dataclasses import replace
from types import SimpleNamespace

import pytest
from sqlmodel import SQLModel, Session, create_engine, select

from service1.clientflow_update_models import (
    ClientFlowDeployment, ClientFlowDeploymentEvent, ClientFlowUpdateCredential,
)
from service1.models import Client, Organization, User

from service1 import clientflow_managed_rollout as managed
from service1.clientflow_deployments import create_authorized_deployment, ClientFlowDeploymentConflict


@pytest.fixture()
def creation_session():
    """Exercise the real client lock lookup and retention query in isolation."""
    engine = create_engine("sqlite://")
    try:
        SQLModel.metadata.create_all(engine, tables=[
            User.__table__, Organization.__table__, Client.__table__,
            ClientFlowUpdateCredential.__table__, ClientFlowDeployment.__table__,
            ClientFlowDeploymentEvent.__table__,
        ])
        with Session(engine) as session:
            session.add(Client(id=7, name="managed-test", status="approved", ubuntu_version="26.04"))
            session.commit()
            yield session
    finally:
        engine.dispose()


def target(client_id, version=None):
    if version is None:
        version = managed.current_policy().source["target_version"]
    return SimpleNamespace(client_id=client_id, expected_source_version=version)


def test_current_registration_is_exact_and_reviewed():
    policy = managed.current_policy()
    assert policy.enabled is False
    assert policy.target["target_release_sequence"] == 1256
    assert policy.source["target_release_sequence"] == 1255
    assert policy.revision == 6
    assert policy.source["bundle_sha256"] == "2b00fdeae09e28fd216f114a6dba53ec02607c63c8af9040e06124b7b2baa57a"
    assert policy.target["bundle_sha256"] == "0b80f61cff95e27f656db86dbcf843340747c0ec3589f61f62abdcfbde593046"
    assert managed.source_versions(policy) == ["1.4.5"]
    with pytest.raises(managed.ManagedRolloutDenied):
        managed.require_control(None, replace(policy, enabled=False))


def test_selection_accepts_arbitrary_compatible_client_ids():
    policy = managed.current_policy()
    assert [row.client_id for row in managed.select_targets(policy, [target(80), target(7)])] == [7,80]
    assert len(managed.select_targets(policy, [target(i) for i in range(1,201)])) == 200
    for invalid in ([], [target(7),target(7)], [target(True)], [target(0)], [target(7,"1.4.0")], [target(7,"1.4.2")],
                    [target(i) for i in range(1,202)]):
        with pytest.raises(managed.ManagedRolloutDenied):
            managed.select_targets(policy, invalid)


def test_managed_target_cannot_use_ordinary_creation_or_mixed_identity(creation_session):
    policy = managed.current_policy()
    for change in ({}, {"target_release_id":policy.source["target_release_id"]},
                   {"target_version":policy.source["target_version"]}):
        with pytest.raises(ClientFlowDeploymentConflict, match="Særskilt managed bestilling kræves"):
            create_authorized_deployment(creation_session, client_id=7, requested_by_user_id=1,
                **{**policy.target, **change}, allow_downgrade=False, reason="fixture")
    assert creation_session.exec(select(ClientFlowDeployment)).all() == []
    assert creation_session.exec(select(ClientFlowDeploymentEvent)).all() == []


def test_exact_order_evidence_rejects_missing_or_mixed_snapshot():
    policy = replace(managed.current_policy(), enabled=True)
    row = SimpleNamespace(**policy.target, id="fixture", requested_by_user_id=1, allow_downgrade=False)
    event = SimpleNamespace(credential_id=None, payload=managed.authorization_payload(policy))
    events = [event]
    session = SimpleNamespace(exec=lambda query: SimpleNamespace(all=lambda:events))
    managed.require_order_evidence(session, row, policy)
    events.append(event)
    with pytest.raises(managed.ManagedRolloutDenied):
        managed.require_order_evidence(session, row, policy)
    events.pop()
    event.payload = {"authority":managed.MANAGED_AUTHORITY}
    with pytest.raises(managed.ManagedRolloutDenied):
        managed.require_order_evidence(session, row, policy)


def test_registry_cross_checks_bootstrap_and_preserves_history():
    from copy import deepcopy
    from service1.clientflow_managed_release_registry import (
        load_registry, release_record, transition_record, validate_registry,
        validate_successor_registry, RegistryDenied,
    )
    registry = load_registry()
    active = registry["active"]
    policy = managed.current_policy()
    source, target = transition_record(registry, source=active["source_release_id"],
        target=active["target_release_id"], revision=active["revision"])
    assert source["snapshot"] == policy.source and target["snapshot"] == policy.target
    assert len(registry["retained_release_ids"]) == 3
    assert active["enabled"] is False
    for mutate in (
        lambda d: d["releases"][0]["snapshot"].update(bundle_size=True),
        lambda d: d["releases"][0]["release"].update(installable=True),
        lambda d: d["transitions"][0].update(source_release_id=active["target_release_id"]),
        lambda d: d["retained_release_ids"].append(active["target_release_id"]),
        lambda d: d["active"].update(enabled="true"),
    ):
        invalid = deepcopy(registry)
        mutate(invalid)
        with pytest.raises(RegistryDenied):
            validate_registry(invalid)
    # A future registration can be reviewed without new client-specific code.
    from scripts.tests.qualification_registry_fixture import baseline_registry
    registry = baseline_registry()
    active = registry["active"]
    source, target = transition_record(registry, source=active["source_release_id"],
        target=active["target_release_id"], revision=active["revision"])
    proposed = deepcopy(registry)
    new = deepcopy(target)
    rid = "clientflow-1.4.3-seq-1253"
    new["snapshot"].update(target_release_id=rid, target_version="1.4.3",
        target_release_sequence=1253, bundle_sha256="a"*64)
    new["release"].update(release_id=rid, revision=rid, version="1.4.3",
        release_sequence=1253, min_current_version="1.4.1", max_current_version="1.4.2")
    proposed["releases"].append(new)
    for predecessor in (active["source_release_id"], active["target_release_id"]):
        proposed["transitions"].append(dict(source_release_id=predecessor,
            target_release_id=rid, revision=4))
    proposed["active"] = dict(source_release_id=active["target_release_id"],
        target_release_id=rid, revision=4, enabled=False)
    proposed["retained_release_ids"] = [active["source_release_id"], active["target_release_id"], rid]
    assert validate_successor_registry(registry, proposed) == proposed
    assert release_record(proposed, active["source_release_id"]) == source
    proposed["releases"][0]["snapshot"]["bundle_sha256"] = "b"*64
    with pytest.raises(RegistryDenied):
        validate_successor_registry(registry, proposed)


def test_historical_order_policy_is_independent_of_active_revision(monkeypatch, creation_session):
    from copy import deepcopy
    from scripts.tests.qualification_registry_fixture import baseline_registry
    monkeypatch.setattr(managed, "load_registry", baseline_registry)
    policy = managed.current_policy()
    registry = baseline_registry()
    new = deepcopy(registry["releases"][-1])
    rid = "clientflow-1.4.3-seq-1253"
    new["snapshot"].update(target_release_id=rid, target_version="1.4.3",
        target_release_sequence=1253, bundle_sha256="a"*64)
    new["release"].update(release_id=rid, revision=rid, version="1.4.3",
        release_sequence=1253, min_current_version="1.4.1", max_current_version="1.4.2")
    registry["releases"].append(new)
    for predecessor in (policy.source["target_release_id"], policy.target["target_release_id"]):
        registry["transitions"].append(dict(source_release_id=predecessor,
            target_release_id=rid, revision=4))
    registry["active"] = dict(source_release_id=policy.target["target_release_id"],
        target_release_id=rid, revision=4, enabled=False)
    registry["retained_release_ids"] = [policy.source["target_release_id"], policy.target["target_release_id"], rid]
    monkeypatch.setattr(managed, "load_registry", lambda: registry)
    current = managed.current_policy()
    assert managed.source_versions(current) == ["1.4.1", "1.4.2"]
    assert managed.policy_for_source("1.4.1", current).source == policy.source
    assert len(managed.select_targets(current, [target(3, "1.4.1"), target(4, "1.4.2")])) == 2
    row = SimpleNamespace(**policy.target, id="historical", requested_by_user_id=1, allow_downgrade=False)
    event = SimpleNamespace(credential_id=None, payload=managed.authorization_payload(policy))
    events = [event]
    session = SimpleNamespace(exec=lambda query: SimpleNamespace(all=lambda:events))
    assert managed.is_managed(row)
    historical = managed.historical_order_policy(session, row)
    assert historical.source == policy.source and historical.revision == policy.revision
    managed.require_observation(session, row, "succeeded", {
        "observed_release_id":policy.target["target_release_id"],
        "observed_release_sequence":policy.target["target_release_sequence"],
        "observed_previous_release_id":policy.source["target_release_id"]})
    with pytest.raises(managed.ManagedRolloutDenied):
        managed.require_observation(session, row, "rolled_back", {
            "failed_release_id":policy.target["target_release_id"], "restored_release_id":rid})
    with pytest.raises(ClientFlowDeploymentConflict, match="Særskilt managed bestilling kræves"):
        create_authorized_deployment(creation_session, client_id=7, requested_by_user_id=1,
            **policy.target, allow_downgrade=False, reason="historical bypass")
    assert creation_session.exec(select(ClientFlowDeployment)).all() == []
    assert creation_session.exec(select(ClientFlowDeploymentEvent)).all() == []


def test_closed_promotion_contract_never_grants_new_installation_or_order():
    from datetime import datetime, timezone
    from copy import deepcopy
    from service1.clientflow_managed_release_registry import (
        load_registry, plan_closed_promotion, require_closed_managed_binding, closed_promotion_mode, RegistryDenied,
    )
    from service1.clientflow_release_governance_policy import physical_evidence_payload, GovernanceDenied
    registry = load_registry()
    registry["active"]["enabled"] = False
    policy = replace(managed.current_policy(), enabled=False)
    control = {"stable_release_id": policy.source["target_release_id"],
        "stable_bundle_sha256": policy.source["bundle_sha256"], "revision": policy.revision,
        "cutover_enabled": False, "fleet_open": False, "fresh_install_open": False}
    now = datetime.now(timezone.utc)
    evidence = physical_evidence_payload(client_id=7, release_id=policy.target["target_release_id"],
        bundle_sha256=policy.target["bundle_sha256"], tested_by_user_id=1, reviewer_user_id=2,
        observed_version=policy.target["target_version"], pilot_reference="ci-physical-test-001",
        recovery_reference="ci-recovery-test-001")
    acceptance = dict(id="synthetic", decision="accepted", client_id=7, actor_user_id=2,
        release_id=policy.target["target_release_id"], bundle_sha256=policy.target["bundle_sha256"],
        created_at=now, evidence=evidence)
    proposal = plan_closed_promotion(registry, control, acceptance, now=now)
    assert proposal["control"]["revision"] == policy.revision + 1
    assert proposal["catalog"]["default_install_version"] is None
    assert proposal["catalog"]["releases"][0]["installable"] is False
    assert proposal["catalog"]["releases"][0]["update_allowed"] is False
    assert all(proposal[key] is False for key in ("mutation_authorized", "deployment_authorized", "fresh_install_authorized"))
    assert require_closed_managed_binding(registry, proposal["catalog"], proposal["control"]) == policy.target
    assert closed_promotion_mode(registry, proposal["catalog"], control) == "pending"
    assert closed_promotion_mode(registry, proposal["catalog"], proposal["control"]) == "bound"
    with pytest.raises(RegistryDenied):
        closed_promotion_mode(registry, proposal["catalog"], {**control, "fleet_open": True})
    for changes in ({"fresh_install_open": True}, {"revision": 99}, {"stable_bundle_sha256": "0"*64}):
        with pytest.raises(RegistryDenied):
            require_closed_managed_binding(registry, proposal["catalog"], {**proposal["control"], **changes})
    bad = deepcopy(proposal["catalog"])
    bad["releases"][0]["installable"] = True
    with pytest.raises(RegistryDenied):
        require_closed_managed_binding(registry, bad, proposal["control"])
    with pytest.raises(GovernanceDenied):
        plan_closed_promotion(registry, control, {**acceptance, "actor_user_id":1}, now=now)
    with pytest.raises(GovernanceDenied):
        plan_closed_promotion(registry, control, {**acceptance, "bundle_sha256":"0"*64}, now=now)


def test_creation_cannot_substitute_a_different_reviewed_source_or_scope(monkeypatch):
    policy = replace(managed.current_policy(), enabled=True)
    monkeypatch.setattr(managed, "current_policy", lambda: policy)
    monkeypatch.setattr(managed, "lock_system_client", lambda *_: None)
    monkeypatch.setattr(managed, "require_control", lambda *a, **k: None)
    monkeypatch.setattr(managed, "require_client", lambda *a, **k: SimpleNamespace(organization_id=70))
    args = dict(snapshot=policy.target, client_id=7, requested_by_user_id=1,
        allow_downgrade=False, authority=managed.MANAGED_AUTHORITY)
    for version, organization in ((None,70), ("1.4.0",70), ("1.4.2",70), ("1.4.5",80), ("1.4.5",True)):
        with pytest.raises(managed.ManagedRolloutDenied):
            managed.authorize_creation(None, **args, expected_source_version=version,
                                       expected_organization_id=organization)
    assert managed.authorize_creation(None, **args, expected_source_version=policy.source["target_version"],
        expected_organization_id=70) == managed.authorization_payload(policy)


def test_activation_review_never_enables_or_orders(monkeypatch):
    live = managed.current_policy()
    # Exercise the open-state denial independently of the deployed policy.
    monkeypatch.setattr(managed, "current_policy", lambda: replace(live, enabled=True))
    with pytest.raises(managed.ManagedRolloutDenied):
        managed.review_activation(None)
    policy = replace(live, enabled=False)
    monkeypatch.setattr(managed, "current_policy", lambda: policy)
    monkeypatch.setattr(managed, "require_control_binding", lambda *a: SimpleNamespace(
        revision=policy.revision, stable_release_id=policy.source["target_release_id"]))
    monkeypatch.setattr(managed, "require_store", lambda p: p.target)
    monkeypatch.setattr(managed, "policy_for_client", lambda *a: policy)
    def require_client(session, cid, p, *, lock):
        assert lock is False
        if cid == 8:
            raise managed.ManagedRolloutDenied("offline")
    monkeypatch.setattr(managed, "require_client", require_client)
    from service1 import clientflow_deployments
    monkeypatch.setattr(clientflow_deployments, "unacknowledged_recovery_failure", lambda *a, **k: None)
    session = SimpleNamespace(exec=lambda query: SimpleNamespace(first=lambda:None,
        all=lambda:[SimpleNamespace(id=7), SimpleNamespace(id=8)]))
    result = managed.review_activation(session)
    assert result["eligible_client_ids"] == [7] and result["blocked_client_ids"] == [8]
    assert result["store_verified"] is True
    assert result["policy_enabled"] is result["deployment_authorized"] is False
    monkeypatch.setattr(clientflow_deployments, "unacknowledged_recovery_failure", lambda *a, **k: object())
    with pytest.raises(managed.ManagedRolloutDenied):
        managed.review_activation(session)


def test_apply_requires_live_git_catalog_and_exact_acceptance(monkeypatch):
    from datetime import datetime, timezone
    from service1.clientflow_release_admin_models import ClientFlowReleaseControl
    from service1.clientflow_managed_release_registry import closed_managed_catalog
    from service1 import audit
    policy = managed.current_policy()
    catalog = closed_managed_catalog(managed.load_registry(), policy.target["target_release_id"])
    control = ClientFlowReleaseControl(id=1, stable_release_id=policy.source["target_release_id"],
        stable_bundle_sha256=policy.source["bundle_sha256"], revision=policy.revision,
        updated_at=datetime.now(timezone.utc).replace(tzinfo=None))
    proposal = {"mode": "source", "physical_acceptance_id": "test-acceptance", "catalog": catalog,
        "control": {"stable_release_id": policy.target["target_release_id"],
            "stable_bundle_sha256": policy.target["bundle_sha256"], "revision": policy.revision + 1,
            "fleet_open": False, "fresh_install_open": False, "cutover_enabled": False}}
    monkeypatch.setattr(managed, "review_promotion", lambda *a, **k: dict(proposal))
    monkeypatch.setattr(managed, "load_catalog", lambda: catalog)
    monkeypatch.setattr(managed, "require_managed_binding", lambda *a: None)
    writes = []
    session = SimpleNamespace(get=lambda *a: control, add=lambda row: writes.append(row),
                              flush=lambda: None)
    monkeypatch.setattr(audit, "add_audit_log", lambda *a, **k: writes.append(k))
    args = dict(now=datetime.now(timezone.utc), expected_acceptance_id="test-acceptance",
                expected_revision=policy.revision + 1)
    with pytest.raises(managed.ManagedRolloutDenied):
        managed.apply_closed_promotion(session, **args)
    proposal["mode"] = "pending"
    with pytest.raises(managed.ManagedRolloutDenied):
        managed.apply_closed_promotion(session, **{**args, "expected_acceptance_id":"different"})
    assert not writes and control.revision == policy.revision
    result = managed.apply_closed_promotion(session, **args)
    assert result["control_changed"] is True and control.revision == policy.revision + 1
    assert control.stable_release_id == policy.target["target_release_id"]
    assert not any((control.fleet_open, control.fresh_install_open, control.cutover_enabled))
    assert len(writes) == 2 and writes[-1]["details"]["deployment_authorized"] is False
    proposal["mode"] = "bound"
    assert managed.apply_closed_promotion(session, **args)["control_changed"] is False
    assert len(writes) == 2


def test_active_secondary_source_need_not_be_retained(monkeypatch):
    from copy import deepcopy
    from service1.clientflow_managed_release_registry import validate_registry
    from scripts.tests.qualification_registry_fixture import baseline_registry
    registry = baseline_registry()
    old = registry["releases"][0]
    primary = registry["active"]["target_release_id"]
    future = deepcopy(registry["releases"][-1])
    rid = "clientflow-1.4.3-seq-1253"
    future["snapshot"].update(target_release_id=rid, target_version="1.4.3",
        target_release_sequence=1253, bundle_sha256="a"*64)
    future["release"].update(release_id=rid, revision=rid, version="1.4.3",
        release_sequence=1253, min_current_version="1.4.0", max_current_version="1.4.2")
    registry["releases"].append(future)
    for source in (old["snapshot"]["target_release_id"], primary):
        registry["transitions"].append(dict(source_release_id=source, target_release_id=rid, revision=4))
    registry["active"] = dict(source_release_id=primary, target_release_id=rid, revision=4, enabled=True)
    registry["retained_release_ids"] = ["clientflow-1.4.1-seq-1251", primary, rid]
    validate_registry(registry)
    monkeypatch.setattr(managed, "load_registry", lambda: registry)
    policy = managed.policy_for_source("1.4.0")
    assert policy.source == old["snapshot"]
    assert managed.source_versions() == ["1.4.0", "1.4.2"]
    assert managed.select_targets(managed.current_policy(), [target(80,"1.4.0")])[0].client_id == 80
    checked = []
    monkeypatch.setattr(managed, "require_centrally_eligible_release", lambda **kw: checked.append(kw))
    managed.require_transition_security(policy)
    assert [row["release_id"] for row in checked] == [old["snapshot"]["target_release_id"], rid]


def test_compatibility_projection_is_direct_and_never_grants_authority(monkeypatch):
    policy = managed.current_policy()
    registry = managed.load_registry()
    retained = set(registry["retained_release_ids"])
    projection = managed.compatibility_projection(policy)
    assert projection == {
        "target_release_id": policy.target["target_release_id"],
        "revision": policy.revision,
        "deployment_authorized": False,
        "requires_reboot": True,
        "sources": [{"release_id": policy.source["target_release_id"],
                     "version": policy.source["target_version"],
                     "retained_in_registry": True}],
    }
    assert managed.compatibility_projection(replace(policy, enabled=True)) == projection
    # Synthetic extra sources exercise the projection, not release certification.
    older = [row["snapshot"] for row in registry["releases"]
             if row["snapshot"]["target_release_sequence"] < policy.source["target_release_sequence"]
             and row["snapshot"]["target_release_id"] not in retained]
    assert older
    monkeypatch.setattr(managed, "active_policies",
                        lambda primary: [primary, *(replace(primary, source=s) for s in older)])
    rows = managed.compatibility_projection(policy)["sources"]
    assert len(rows) == len(older) + 1
    assert {row["release_id"] for row in rows if not row["retained_in_registry"]} == {
        s["target_release_id"] for s in older
    }
    assert managed.compatibility_projection(policy)["deployment_authorized"] is False


def test_managed_order_receipt_binding_and_durable_read(creation_session):
    from uuid import uuid4
    from fastapi import HTTPException
    from service1.clientflow_deployments import append_event, utcnow
    from service1.routers.clientflow_standard_deployments import (
        ManagedOrder, MANAGED_ORDER_RECEIPT, _managed_order_digest, _managed_order_receipt,
    )
    policy = managed.current_policy()
    request_id = uuid4()
    body = ManagedOrder(target_release_id=policy.target["target_release_id"],
        expected_bundle_sha256=policy.target["bundle_sha256"], expected_revision=policy.revision,
        targets=[{"client_id": 7, "expected_source_version": policy.source["target_version"],
                  "expected_organization_id": None}], organization_scope={"kind": "all"},
        confirmed=True, password="synthetic-test-password", request_id=request_id)
    identity = _managed_order_digest(body)
    assert identity != _managed_order_digest(body.model_copy(update={"queue_offline": True}))
    assert identity == _managed_order_digest(body.model_copy(update={"queue_offline": False}))
    assert identity == _managed_order_digest(body.model_copy(update={"password": "other"}))
    assert identity != _managed_order_digest(body.model_copy(update={"expected_revision": 999}))
    assert _managed_order_receipt(creation_session, request_id, 1) is None
    deployment_id = str(uuid4())
    now = utcnow()
    row = ClientFlowDeployment(id=deployment_id, client_id=7, **policy.target,
                               state="authorized", requested_at=now, state_updated_at=now)
    creation_session.add(row)
    creation_session.flush()
    result = {"target_release_id": policy.target["target_release_id"],
              "deployments": [{"client_id": 7, "deployment_id": deployment_id, "state": "authorized"}]}
    append_event(creation_session, deployment_id=deployment_id, event_id=str(request_id),
                 event_type=MANAGED_ORDER_RECEIPT,
                 payload={"actor_user_id": 1, "request_sha256": identity, "result": result})
    creation_session.commit()
    creation_session.expire_all()
    assert _managed_order_receipt(creation_session, request_id, 1, expected_digest=identity) == {
        **result, "request_id": str(request_id)}
    with pytest.raises(HTTPException) as wrong_actor:
        _managed_order_receipt(creation_session, request_id, 2)
    assert wrong_actor.value.status_code == 404
    with pytest.raises(HTTPException) as wrong_order:
        _managed_order_receipt(creation_session, request_id, 1, expected_digest="0" * 64)
    assert wrong_order.value.status_code == 409
    assert "synthetic-test-password" not in str(creation_session.get(ClientFlowDeploymentEvent, str(request_id)).payload)
    assert len(creation_session.exec(select(ClientFlowDeployment)).all()) == 1


def test_pending_rollback_inventory_uses_durable_request_and_fails_closed(creation_session):
    from uuid import uuid4
    from service1.clientflow_deployments import append_event, utcnow
    from service1 import clientflow_managed_rollback_preparation as prep
    from service1.clientflow_local_retention_review import digest
    policy = managed.current_policy()
    now = utcnow()
    deployment_id = str(uuid4())
    creation_session.add(ClientFlowDeployment(id=deployment_id, client_id=7, **policy.target,
        state="succeeded", requested_at=now, state_updated_at=now, completed_at=now))
    creation_session.flush()
    assert prep.pending_rollback_inventory(creation_session) == {
        "pending_rollbacks_complete": True, "pending_rollbacks": []}
    operation_id = str(uuid4())
    doc = {"operation_id": operation_id, "client_id": 7, "organization_id": None,
        "deployment_id": deployment_id, "credential_id": None,
        "source": policy.target, "target": policy.source, "rollback_authorized": False,
        "coordination_id": prep.coordination_id(operation_id),
        "preparation_event_id": prep.event_id(prep.PREPARED, operation_id),
        "cancellation_event_id": prep.event_id(prep.CANCELLED, operation_id),
        "cancellation_ack_event_id": prep.event_id(prep.CANCEL_ACK, operation_id),
        "closure_event_id": prep.event_id(prep.CLOSED, operation_id)}
    row = append_event(creation_session, deployment_id=deployment_id, event_id=operation_id,
        event_type=prep.REQUESTED, payload={"request": doc, "request_sha256": digest(doc)})
    creation_session.commit()
    assert prep.pending(creation_session, client_id=7) == operation_id
    assert prep.pending_rollback_inventory(creation_session) == {
        "pending_rollbacks_complete": True, "pending_rollbacks": [{
            "client_id": 7, "operation_id": operation_id, "organization_id": None,
            "source_release_id": policy.target["target_release_id"],
            "target_release_id": policy.source["target_release_id"],
            "installation_source": None}]}
    row.payload = {"request": doc, "request_sha256": "0"*64}
    creation_session.add(row)
    creation_session.commit()
    assert prep.pending_rollback_inventory(creation_session) == {
        "pending_rollbacks_complete": False, "pending_rollbacks": []}


def test_rollback_batch_identity_is_order_independent_and_exact(creation_session):
    from uuid import uuid4
    from fastapi import HTTPException
    from pydantic import ValidationError
    from service1.clientflow_deployments import append_event, utcnow
    from service1.routers.clientflow_release_administration import (
        RollbackBatchCreate, ROLLBACK_BATCH_RECEIPT, _rollback_batch_digest, _rollback_batch_receipt,
    )
    policy = managed.current_policy()
    request_id = uuid4()
    target = {"client_id": 7, "expected_organization_id": None,
              "source_id": policy.target["target_release_id"], "target_id": policy.source["target_release_id"]}
    body = RollbackBatchCreate(request_id=request_id, expected_revision=policy.revision,
        organization_scope={"kind": "all"}, targets=[target, {**target, "client_id": 8}],
        password="fixture-secret", confirmed=True)
    identity = _rollback_batch_digest(body)
    assert identity == _rollback_batch_digest(body.model_copy(update={"targets": list(reversed(body.targets)),
                                                                     "password": "other"}))
    assert identity != _rollback_batch_digest(body.model_copy(update={"expected_revision": 999}))
    with pytest.raises(ValueError):
        _rollback_batch_digest(body.model_copy(update={"targets": [body.targets[0], body.targets[0]]}))
    with pytest.raises(ValidationError):
        RollbackBatchCreate.model_validate({**body.model_dump(), "targets": [target]*5})
    with pytest.raises(ValidationError):
        RollbackBatchCreate.model_validate({**body.model_dump(), "targets": [
            {k:v for k,v in target.items() if k != "expected_organization_id"}]})
    now = utcnow()
    deployment_id = str(uuid4())
    creation_session.add(ClientFlowDeployment(id=deployment_id, client_id=7, **policy.target,
        state="succeeded", requested_at=now, state_updated_at=now, completed_at=now))
    creation_session.flush()
    result = {"request_id": str(request_id), "revision": policy.revision,
              "rollback_authorized": False, "preparations": []}
    append_event(creation_session, deployment_id=deployment_id, event_id=str(request_id),
                 event_type=ROLLBACK_BATCH_RECEIPT,
                 payload={"actor_user_id": 1, "request_sha256": identity, "result": result})
    creation_session.commit()
    assert _rollback_batch_receipt(creation_session, request_id, 1, expected_digest=identity) == result
    with pytest.raises(HTTPException) as wrong_actor:
        _rollback_batch_receipt(creation_session, request_id, 2)
    assert wrong_actor.value.status_code == 404
    with pytest.raises(HTTPException) as wrong_digest:
        _rollback_batch_receipt(creation_session, request_id, 1, expected_digest="0"*64)
    assert wrong_digest.value.status_code == 409
    assert "fixture-secret" not in str(creation_session.get(ClientFlowDeploymentEvent, str(request_id)).payload)


@pytest.mark.parametrize("fail_second", [False, True])
def test_rollback_batch_route_atomic_commit_and_retry(creation_session, monkeypatch, fail_second):
    """Real event writes and transaction rollback; substitute costly host evidence checks."""
    from uuid import uuid4
    from fastapi import HTTPException, Response
    from service1.clientflow_deployments import append_event, utcnow
    from service1 import clientflow_managed_rollback_preparation as prep
    from service1.routers import clientflow_release_administration as api
    from service1.clientflow_local_retention_review import digest
    session = creation_session
    policy = managed.current_policy()
    session.add(Client(id=8, name="second-test", status="approved", ubuntu_version="26.04"))
    anchors = {}
    now = utcnow()
    for client_id in (7, 8):
        anchors[client_id] = str(uuid4())
        session.add(ClientFlowDeployment(id=anchors[client_id], client_id=client_id, **policy.target,
            state="succeeded", requested_at=now, state_updated_at=now, completed_at=now))
    session.commit()
    monkeypatch.setattr(api, "_reauth", lambda *args: None)
    monkeypatch.setattr(api, "_require_locked_reauth", lambda *args: None)
    monkeypatch.setattr(api, "add_audit_log", lambda *args, **kwargs: None)
    monkeypatch.setattr(prep, "_actor", lambda *args: None)
    monkeypatch.setattr(prep, "_control", lambda session: (SimpleNamespace(revision=policy.revision), policy.target))
    calls = []
    def create(session, *, client_id, actor_user_id, source_id, target_id):
        calls.append(client_id)
        if fail_second and client_id == 8:
            raise prep.PreparationDenied("synthetic host evidence failure")
        operation_id = str(uuid4())
        doc = {"operation_id": operation_id, "client_id": client_id, "organization_id": None,
               "deployment_id": anchors[client_id], "control_revision": policy.revision}
        sha = digest(doc)
        append_event(session, deployment_id=anchors[client_id], event_id=operation_id,
                     event_type=prep.REQUESTED, payload={"request": doc, "request_sha256": sha})
        session.flush()
        return {"request": doc, "request_sha256": sha, "state": "requested", "rollback_authorized": False}
    monkeypatch.setattr(prep, "create", create)
    body = api.RollbackBatchCreate(request_id=uuid4(), expected_revision=policy.revision,
        organization_scope={"kind": "all"}, password="test-only", confirmed=True,
        targets=[{"client_id": cid, "expected_organization_id": None,
                  "source_id": policy.target["target_release_id"], "target_id": policy.source["target_release_id"]}
                 for cid in (8, 7)])
    user = SimpleNamespace(id=1)
    if fail_second:
        with pytest.raises(HTTPException) as exc:
            api.create_rollback_batch(body, None, Response(), session, user)
        assert exc.value.status_code == 409
        assert session.exec(select(ClientFlowDeploymentEvent)).all() == []
    else:
        result = api.create_rollback_batch(body, None, Response(), session, user)
        assert result["rollback_authorized"] is False
        assert [row["client_id"] for row in result["preparations"]] == [7, 8]
        assert len(session.exec(select(ClientFlowDeploymentEvent)).all()) == 3
        session.expire_all()
        assert api.create_rollback_batch(body, None, Response(), session, user) == result
        assert len(session.exec(select(ClientFlowDeploymentEvent)).all()) == 3
    assert calls == [7, 8]


def test_rollback_execution_capacity_100_reservations_survives_expiry_and_closure(creation_session):
    from datetime import timedelta
    from uuid import uuid4
    from service1.clientflow_deployments import append_event, utcnow
    from service1 import clientflow_managed_rollback_preparation as prep
    from service1.clientflow_rollback_models import ClientFlowRollbackPermit
    from service1.clientflow_local_retention_review import digest
    session = creation_session
    ClientFlowRollbackPermit.__table__.create(session.connection(), checkfirst=True)
    policy = managed.current_policy()
    now = utcnow()
    operations = []
    for cid in range(100, 200):
        session.add(Client(id=cid, name=f"synthetic-{cid}", status="approved", ubuntu_version="26.04"))
        credential_id, deployment_id, op = (str(uuid4()) for _ in range(3))
        session.add(ClientFlowUpdateCredential(id=credential_id, client_id=cid,
            key_id=f"synthetic-{cid}", public_key_pem="synthetic", created_at=now))
        session.add(ClientFlowDeployment(id=deployment_id, client_id=cid, **policy.target,
            state="succeeded", requested_at=now, state_updated_at=now, completed_at=now))
        doc = {"operation_id": op, "client_id": cid, "organization_id": None,
               "deployment_id": deployment_id, "credential_id": credential_id,
               "source": policy.target, "target": policy.source, "rollback_authorized": False,
               "coordination_id": prep.coordination_id(op),
               "preparation_event_id": prep.event_id(prep.PREPARED, op),
               "cancellation_event_id": prep.event_id(prep.CANCELLED, op),
               "cancellation_ack_event_id": prep.event_id(prep.CANCEL_ACK, op),
               "closure_event_id": prep.event_id(prep.CLOSED, op)}
        sha = digest(doc)
        append_event(session, deployment_id=deployment_id, credential_id=credential_id,
                     event_id=op, event_type=prep.REQUESTED, payload={"request": doc, "request_sha256": sha})
        operations.append((doc, sha))
    session.commit()
    assert len(prep.pending_rollback_inventory(session)["pending_rollbacks"]) == 100
    assert prep.rollback_execution_capacity(session) == {
        "limit": 4, "occupied": 0, "complete": True, "rollback_authorized": False}
    for doc, sha in operations[:4]:
        assert prep.rollback_execution_has_capacity(session)
        append_event(session, deployment_id=doc["deployment_id"], credential_id=doc["credential_id"],
                     event_type="managed_rollback_execution_fenced",
                     event_id=prep.event_id("managed_rollback_execution_fenced", doc["operation_id"]),
                     payload={"operation_id": doc["operation_id"], "request_sha256": sha})
        session.commit()
    assert not prep.rollback_execution_has_capacity(session)
    doc, sha = operations[0]
    # Even a terminal/revoked/expired permit still consumes capacity while
    # the durable preparation remains open. Test a permit without its fence
    # as a conservative malformed-state fallback on the fifth operation.
    fifth, _ = operations[4]
    session.add(ClientFlowRollbackPermit(id=fifth["operation_id"], client_id=fifth["client_id"],
        credential_id=fifth["credential_id"], from_release_id=policy.target["target_release_id"],
        from_sequence=policy.target["target_release_sequence"], to_release_id=policy.source["target_release_id"],
        to_sequence=policy.source["target_release_sequence"],
        release_approval_reference=policy.source["release_approval_reference"],
        bundle_sha256=policy.source["bundle_sha256"], reason_sha256="a"*64, reason="synthetic",
        policy_revision=1, signing_key_id="synthetic", signed_envelope="synthetic",
        issued_at=now-timedelta(hours=2), expires_at=now-timedelta(hours=1), state="revoked"))
    session.commit()
    session.expire_all()
    assert prep.rollback_execution_capacity(session)["occupied"] == 5
    assert not prep.rollback_execution_has_capacity(session)
    # A result marker alone must not release capacity.
    append_event(session, deployment_id=doc["deployment_id"], credential_id=doc["credential_id"],
                 event_type="managed_rollback_result_recorded", payload={"operation_id": doc["operation_id"]})
    session.commit()
    assert prep.rollback_execution_capacity(session)["occupied"] == 5
    for doc, sha in operations[:2]:
        append_event(session, deployment_id=doc["deployment_id"], credential_id=doc["credential_id"],
            event_id=doc["closure_event_id"], event_type=prep.CLOSED, payload={
                "operation_id": doc["operation_id"], "request_sha256": sha,
                "closure_authorized": True, "local_claim_released": True})
        session.commit()
    assert prep.rollback_execution_capacity(session)["occupied"] == 3
    assert prep.rollback_execution_has_capacity(session)
    assert len(prep.pending_rollback_inventory(session)["pending_rollbacks"]) == 98


@pytest.mark.parametrize("outcome", ["closed", "success", "second_failure", "expired"])
def test_batch_approval_is_gated_atomic_and_receipted(creation_session, monkeypatch, outcome):
    from uuid import uuid4
    from fastapi import HTTPException, Response
    from service1.clientflow_deployments import append_event, utcnow
    from service1 import clientflow_managed_rollback_preparation as prep
    from service1 import clientflow_managed_rollback_authority as authority
    from service1 import clientflow_managed_rollback_delivery as delivery
    from service1.clientflow_local_retention_review import digest
    from service1.routers import clientflow_release_administration as api
    session = creation_session
    policy = managed.current_policy()
    session.add(Client(id=8, name="second-approval", status="approved", ubuntu_version="26.04"))
    now = utcnow()
    targets = []
    for cid in (7, 8):
        did, op = str(uuid4()), str(uuid4())
        session.add(ClientFlowDeployment(id=did, client_id=cid, **policy.target,
            state="succeeded", requested_at=now, state_updated_at=now, completed_at=now))
        doc = {"operation_id": op, "client_id": cid, "organization_id": None,
               "deployment_id": did, "credential_id": None,
               "source": policy.target, "target": policy.source, "rollback_authorized": False,
               "control_revision": policy.revision, "coordination_id": prep.coordination_id(op),
               "preparation_event_id": prep.event_id(prep.PREPARED, op),
               "cancellation_event_id": prep.event_id(prep.CANCELLED, op),
               "cancellation_ack_event_id": prep.event_id(prep.CANCEL_ACK, op),
               "closure_event_id": prep.event_id(prep.CLOSED, op)}
        sha = digest(doc)
        append_event(session, deployment_id=did, event_type=prep.REQUESTED, event_id=op,
                     payload={"request": doc, "request_sha256": sha})
        targets.append({"client_id": cid, "expected_organization_id": None,
            "source_id": policy.target["target_release_id"], "target_id": policy.source["target_release_id"],
            "operation_id": op, "request_sha256": sha, "proof_sha256": "a"*64})
    session.commit()
    monkeypatch.setattr(api, "_reauth", lambda *args: None)
    monkeypatch.setattr(api, "_require_locked_reauth", lambda *args: None)
    monkeypatch.setattr(api, "add_audit_log", lambda *args, **kwargs: None)
    monkeypatch.setattr(prep, "_actor", lambda *args: None)
    monkeypatch.setattr(prep, "_control", lambda session: (SimpleNamespace(revision=policy.revision), policy.target))
    monkeypatch.setattr(delivery, "delivery_enabled", lambda: outcome != "closed")
    monkeypatch.setattr(authority, "_now", lambda: 1000)
    calls = []
    # Exercise actual approve/marker and durable writes, substitute expensive
    # artifact, credential and physical evidence verification only.
    def context(session, *, client_id, operation_id, request_sha256, proof_sha256, **kwargs):
        calls.append(client_id)
        if outcome == "second_failure" and client_id == 8:
            raise prep.PreparationDenied("synthetic proof failure")
        row, body = prep._get(session, client_id, operation_id)
        assert request_sha256 == body["request_sha256"] and proof_sha256 == "a"*64
        return row, body, None, None
    monkeypatch.setattr(authority, "_context", context)
    from service1.clientflow_rollback_models import ClientFlowRollbackPermit
    ClientFlowRollbackPermit.__table__.create(session.connection(), checkfirst=True)
    if outcome == "expired":
        original = authority.approve
        def approve_then_expire(*args, **kwargs):
            result = original(*args, **kwargs)
            if kwargs["client_id"] == 8:
                monkeypatch.setattr(authority, "_now", lambda: 1600)
            return result
        monkeypatch.setattr(authority, "approve", approve_then_expire)
    payload = api.RollbackBatchApproval(request_id=uuid4(), expected_revision=policy.revision,
        organization_scope={"kind": "all"}, targets=list(reversed(targets)), reason="synthetic rollback",
        password="test-only", confirmed=True)
    user = SimpleNamespace(id=1)
    if outcome != "success":
        with pytest.raises(HTTPException) as exc:
            api.approve_rollback_batch(payload, None, Response(), session, user)
        assert exc.value.status_code == 409
        assert len(session.exec(select(ClientFlowDeploymentEvent)).all()) == 2
        assert calls == ([] if outcome == "closed" else [7, 8])
    else:
        result = api.approve_rollback_batch(payload, None, Response(), session, user)
        assert result["rollback_authorized"] is False
        assert [x["client_id"] for x in result["approvals"]] == [7, 8]
        assert all(x["expires_at"] == 1600 for x in result["approvals"])
        assert len(session.exec(select(ClientFlowDeploymentEvent)).all()) == 5
        assert session.exec(select(ClientFlowRollbackPermit)).all() == []
        # Read/retry original historical receipt after expiry and gate closure.
        monkeypatch.setattr(authority, "_now", lambda: 2000)
        monkeypatch.setattr(delivery, "delivery_enabled", lambda: False)
        session.expire_all()
        assert api.approve_rollback_batch(payload, None, Response(), session, user) == result
        assert calls == [7, 8]
        assert len(session.exec(select(ClientFlowDeploymentEvent)).all()) == 5


def test_rollback_queue_projection_uses_durable_proofs_and_expiry(creation_session, monkeypatch):
    from uuid import uuid4
    from service1.clientflow_deployments import append_event, utcnow
    from service1 import clientflow_managed_rollback_preparation as prep
    from service1 import clientflow_managed_rollback_authority as authority
    from service1.clientflow_rollback_models import ClientFlowRollbackPermit
    from service1.clientflow_local_retention_review import digest
    from clientflow_release_format.rollback_permit import reason_hash
    session = creation_session
    ClientFlowRollbackPermit.__table__.create(session.connection(), checkfirst=True)
    policy = managed.current_policy()
    now = utcnow()
    did, op = str(uuid4()), str(uuid4())
    session.add(ClientFlowDeployment(id=did, client_id=7, **policy.target,
        state="succeeded", requested_at=now, state_updated_at=now, completed_at=now))
    doc = {"operation_id":op, "client_id":7, "organization_id":None,
           "deployment_id":did, "credential_id":None, "source":policy.target, "target":policy.source,
           "rollback_authorized":False, "coordination_id":prep.coordination_id(op),
           "preparation_event_id":prep.event_id(prep.PREPARED,op),
           "cancellation_event_id":prep.event_id(prep.CANCELLED,op),
           "cancellation_ack_event_id":prep.event_id(prep.CANCEL_ACK,op),
           "closure_event_id":prep.event_id(prep.CLOSED,op)}
    sha=digest(doc)
    append_event(session,deployment_id=did,event_id=op,event_type=prep.REQUESTED,
                 payload={"request":doc,"request_sha256":sha})
    session.commit()
    monkeypatch.setattr(authority,"_now",lambda:1000)
    def queue():
        return prep.pending_rollback_inventory(session,include_queue=True)["rollback_queue"]
    assert queue()["entries"] == [{"client_id":7,"operation_id":op,
        "state":"awaiting_client","approval_expires_at":None}]
    proof={"fixture":True}
    proof_sha=digest(proof)
    append_event(session,deployment_id=did,event_id=doc["preparation_event_id"],event_type=prep.PREPARED,
                 payload={"operation_id":op,"request_sha256":sha,"proof":proof,"proof_sha256":proof_sha})
    session.commit()
    assert queue()["entries"][0]["state"]=="awaiting_approval"
    reason="synthetic rollback"
    event=append_event(session,deployment_id=did,event_id=prep.event_id(authority.APPROVED,op),
        event_type=authority.APPROVED,payload={"operation_id":op,"request_sha256":sha,
            "proof_sha256":proof_sha,"actor_user_id":1,"reason":reason,"reason_sha256":reason_hash(reason),
            "approved_at":1000,"expires_at":1600,"rollback_authorized":False})
    session.commit()
    assert queue()["entries"][0]["state"]=="approved_waiting"
    monkeypatch.setattr(authority,"_now",lambda:1600)
    assert queue()["entries"][0]["state"]=="approval_expired"
    assert queue()["rollback_authorized"] is False
    assert queue()["delivery_enabled"] is False
    event.payload={**event.payload,"proof_sha256":"0"*64}
    session.add(event)
    session.commit()
    assert queue()["complete"] is False and queue()["entries"]==[]


def test_rollback_control_refreshes_cached_identity_when_locking(creation_session, monkeypatch):
    from sqlalchemy import text
    from service1.clientflow_release_admin_models import ClientFlowReleaseControl
    from service1.clientflow_deployments import utcnow
    from service1 import clientflow_managed_rollback_preparation as prep
    session = creation_session
    ClientFlowReleaseControl.__table__.create(session.connection(), checkfirst=True)
    policy = managed.current_policy()
    session.add(ClientFlowReleaseControl(id=1, stable_release_id=policy.source["target_release_id"],
        stable_bundle_sha256=policy.source["bundle_sha256"], revision=5, updated_at=utcnow()))
    session.commit()
    cached = session.get(ClientFlowReleaseControl, 1)
    assert cached.revision == 5
    # Change the backing row without refreshing the identity-map object.
    session.execute(text("UPDATE clientflow_release_control SET revision=6 WHERE id=1"))
    assert cached.revision == 5
    monkeypatch.setattr(managed, "load_catalog", lambda: {})
    monkeypatch.setattr(managed, "require_managed_binding", lambda catalog, row: {"revision":row.revision})
    locked, stable = prep._control(session)
    assert locked is cached and locked.revision == 6 and stable == {"revision":6}


@pytest.mark.parametrize("change", ["none", "password", "session", "inactive", "demoted"])
def test_locked_reauthentication_rejects_changed_actor(creation_session, change):
    from sqlalchemy import text
    from fastapi import HTTPException
    from service1.clientflow_managed_rollback_preparation import PreparationDenied
    from service1.routers.clientflow_release_administration import _require_locked_reauth
    session = creation_session
    session.add(User(id=51, username="batch-admin", email="batch@example.invalid",
        hashed_password="synthetic-hash", role="superadmin", token_version=3, is_active=True))
    session.commit()
    cached = session.get(User, 51)
    authenticated = (cached.id, cached.hashed_password, cached.token_version)
    updates = {"password":"hashed_password='other-hash'", "session":"token_version=4",
               "inactive":"is_active=false", "demoted":"role='admin'"}
    if change != "none":
        session.execute(text("UPDATE user SET "+updates[change]+" WHERE id=51"))
        assert cached.is_superadmin is True and cached.is_active is True
        assert cached.hashed_password == "synthetic-hash" and cached.token_version == 3
        with pytest.raises((PreparationDenied, HTTPException)):
            _require_locked_reauth(session, 51, authenticated)
    else:
        assert _require_locked_reauth(session, 51, authenticated) is cached


@pytest.mark.parametrize("kind", ["forward", "preparation", "approval"])
def test_client_purge_preserves_unresolved_sibling_receipt(creation_session, kind):
    from uuid import uuid4
    from service1.clientflow_deployments import append_event, utcnow
    from service1.clientflow_local_retention_review import digest
    from service1 import clientflow_managed_rollback_preparation as prep
    from service1.lifecycle import ClientPurgeBlocked, _require_batch_receipt_purge_safe
    from service1.routers.clientflow_standard_deployments import MANAGED_ORDER_RECEIPT
    from service1.routers.clientflow_release_administration import (
        ROLLBACK_BATCH_RECEIPT, ROLLBACK_BATCH_APPROVAL_RECEIPT,
    )
    session = creation_session
    policy = managed.current_policy()
    now = utcnow()
    session.add(Client(id=8, name="receipt-sibling", status="approved", ubuntu_version="26.04"))
    session.flush()
    anchors = {}
    members = []
    docs = {}
    for cid in (7, 8):
        did, credential, op = (str(uuid4()) for _ in range(3))
        anchors[cid] = did
        active = kind == "forward" and cid == 8
        session.add(ClientFlowDeployment(id=did, client_id=cid, **policy.target,
            state="authorized" if active else "succeeded", requested_at=now,
            state_updated_at=now, completed_at=None if active else now))
        if kind == "forward":
            members.append({"client_id":cid, "deployment_id":did, "state":"authorized"})
            continue
        session.add(ClientFlowUpdateCredential(id=credential, client_id=cid,
            key_id=f"receipt-{cid}", public_key_pem="synthetic", created_at=now))
        doc = {"operation_id":op, "client_id":cid, "organization_id":None,
               "deployment_id":did, "credential_id":credential,
               "source":policy.target, "target":policy.source, "rollback_authorized":False,
               "coordination_id":prep.coordination_id(op),
               "preparation_event_id":prep.event_id(prep.PREPARED,op),
               "cancellation_event_id":prep.event_id(prep.CANCELLED,op),
               "cancellation_ack_event_id":prep.event_id(prep.CANCEL_ACK,op),
               "closure_event_id":prep.event_id(prep.CLOSED,op)}
        docs[cid] = doc
        append_event(session, deployment_id=did, credential_id=credential,
            event_id=op, event_type=prep.REQUESTED, payload={"request":doc,"request_sha256":digest(doc)})
        members.append({"client_id":cid,"operation_id":op})
    event_type, field = {
        "forward":(MANAGED_ORDER_RECEIPT,"deployments"),
        "preparation":(ROLLBACK_BATCH_RECEIPT,"preparations"),
        "approval":(ROLLBACK_BATCH_APPROVAL_RECEIPT,"approvals"),
    }[kind]
    receipt_id = str(uuid4())
    append_event(session, deployment_id=anchors[7], event_id=receipt_id,
        event_type=event_type, payload={"actor_user_id":1,"request_sha256":"a"*64,
            "result":{field:members}})
    session.commit()
    with pytest.raises(ClientPurgeBlocked, match="uafsluttet klientoperation"):
        _require_batch_receipt_purge_safe(session, client_id=7)
    assert session.get(ClientFlowDeploymentEvent, receipt_id) is not None
    if kind == "forward":
        row = session.get(ClientFlowDeployment, anchors[8])
        row.state = "cancelled"
        row.completed_at = now
        session.add(row)
    else:
        doc = docs[8]
        append_event(session, deployment_id=doc["deployment_id"], credential_id=doc["credential_id"],
            event_id=doc["closure_event_id"], event_type=prep.CLOSED, payload={
                "operation_id":doc["operation_id"],"request_sha256":digest(doc),
                "closure_authorized":True,"local_claim_released":True})
    session.commit()
    _require_batch_receipt_purge_safe(session, client_id=7)
    assert session.get(ClientFlowDeploymentEvent, receipt_id) is not None


def _machine_binding(policy):
    from service1 import clientflow_machine_install as machine
    return {"authority": machine.AUTHORITY, "registry_sha256": machine.REGISTRY,
        "rotation_plan_sha256": machine.PLAN, "client_id": machine.CLIENT_ID,
        "organization_id": None, "credential_id": "00000000-0000-4000-8000-000000000001",
        "survey_id": "00000000-0000-4000-8000-000000000002",
        "source_commit": policy.target["source_commit"], "ci_run_id": 1, "ci_run_attempt": 1}


def test_machine_first_installation_history_cannot_be_forged_as_human_or_reinstall():
    from service1 import clientflow_machine_install as machine
    policy = managed.current_policy()
    binding = _machine_binding(policy)
    row = SimpleNamespace(**policy.target, id="machine-fixture", client_id=3,
                          requested_by_user_id=None, allow_downgrade=False)
    event = SimpleNamespace(credential_id=None, payload={
        **managed.authorization_payload(policy), machine.ORDER_FIELD: binding})
    session = SimpleNamespace(exec=lambda query: SimpleNamespace(all=lambda: [event]))
    managed.require_order_evidence(session, row, policy)
    for field, value in (("client_id", 7), ("ci_run_id", True), ("survey_id", "fake"),
                         ("registry_sha256", "0"*64), ("source_commit", "0"*40)):
        event.payload[machine.ORDER_FIELD] = {**binding, field: value}
        with pytest.raises(managed.ManagedRolloutDenied):
            managed.require_order_evidence(session, row, policy)
    event.payload[machine.ORDER_FIELD] = binding
    row.requested_by_user_id = 1
    with pytest.raises(managed.ManagedRolloutDenied):
        managed.require_order_evidence(session, row, policy)
    row.requested_by_user_id = None
    event.payload.pop(machine.ORDER_FIELD)
    with pytest.raises(managed.ManagedRolloutDenied):
        managed.require_order_evidence(session, row, policy)


def test_machine_current_scope_requires_verified_startup_proof_and_closed_policy(monkeypatch):
    from service1 import clientflow_machine_install as machine
    policy = managed.current_policy()
    monkeypatch.delenv(machine.PROOF_ENV, raising=False)
    monkeypatch.setenv("DATABASE_URL", machine.DB_URL)
    with pytest.raises(managed.ManagedRolloutDenied):
        machine.require_current_scope(policy)
    monkeypatch.setenv(machine.PROOF_ENV, machine.PLAN)
    machine.require_current_scope(policy)
    with pytest.raises(managed.ManagedRolloutDenied):
        machine.require_current_scope(replace(policy, enabled=True))
    with pytest.raises(managed.ManagedRolloutDenied):
        machine.require_current_scope(replace(policy, revision=policy.revision+1))
    # Historical order evidence remains valid even when current proof is gone.
    binding = _machine_binding(policy)
    row = SimpleNamespace(client_id=3, requested_by_user_id=None)
    monkeypatch.delenv(machine.PROOF_ENV)
    assert machine.validate_binding(binding, row, policy) == binding


def test_machine_visibility_keeps_active_recovery_independent_of_current_admission(monkeypatch):
    from service1 import clientflow_machine_install as machine
    checks = []
    monkeypatch.setattr(machine, "require_bound_credential", lambda s, d, c: checks.append(("credential", c)))
    monkeypatch.setattr(machine, "require_access", lambda s, d: checks.append(("access", d.state)))
    def binding(s, d):
        checks.append(("binding", d.state))
        return {}
    monkeypatch.setattr(machine, "bound_order", binding)
    row = SimpleNamespace(state="authorized", completed_at=None)
    assert machine.visible_to_updater(None, row, "credential")
    assert checks == [("credential", "credential"), ("binding", "authorized"), ("access", "authorized")]
    checks.clear()
    row.state = "rolling_back"
    assert machine.visible_to_updater(None, row, "credential")
    assert checks == [("credential", "credential")]
    row.completed_at = object()
    assert not machine.visible_to_updater(None, row, "credential")


def test_machine_history_compatible_baseline_denies_new_creation_but_preserves_history(monkeypatch):
    from service1 import clientflow_machine_install as machine
    policy = managed.current_policy()
    assert machine.MACHINE_INSTALL_EXECUTION_ENABLED is True
    monkeypatch.setattr(machine, "MACHINE_INSTALL_EXECUTION_ENABLED", False)
    with pytest.raises(managed.ManagedRolloutDenied, match="history-compatible backend"):
        machine.require_creation(None, snapshot=policy.target, client_id=3,
            requested_by_user_id=None, allow_downgrade=False,
            expected_source_version=policy.source["target_version"],
            expected_organization_id=None, machine_context=None)
    row = SimpleNamespace(client_id=3, requested_by_user_id=None)
    assert machine.validate_binding(_machine_binding(policy), row, policy) == _machine_binding(policy)


def test_machine_order_persists_null_actor_credential_binding_and_slot(creation_session, monkeypatch):
    """Database-backed order creation and historical validation; no real client."""
    from service1 import clientflow_machine_install as machine
    policy = managed.current_policy()
    binding = _machine_binding(policy)
    creation_session.add(Client(id=3, name="machine-fixture", status="approved", ubuntu_version="26.04"))
    creation_session.commit()
    observed = []

    def fixture_admission(session, **kwargs):
        observed.append(kwargs)
        return {**managed.authorization_payload(policy), machine.ORDER_FIELD: binding}

    monkeypatch.setattr(machine, "require_creation", fixture_admission)
    row = create_authorized_deployment(creation_session, client_id=3,
        requested_by_user_id=None, **policy.target, allow_downgrade=False, reason="fixture",
        managed_authority=machine.AUTHORITY, managed_expected_source_version=policy.source["target_version"],
        managed_expected_organization_id=None, machine_context={"fixture_only": True})
    creation_session.commit()
    creation_session.refresh(row)
    assert row.requested_by_user_id is None and row.state == "authorized"
    assert observed[0]["requested_by_user_id"] is None
    assert managed.has_slot(creation_session, row)
    assert managed.historical_order_policy(creation_session, row) == policy
    assert machine.bound_order(creation_session, row) == binding
    assert machine.existing_attempt(creation_session) == row.id
    machine.require_bound_credential(creation_session, row, binding["credential_id"])
    with pytest.raises(managed.ManagedRolloutDenied, match="identity changed"):
        machine.require_bound_credential(creation_session, row, binding["survey_id"])


@pytest.mark.parametrize("outcome", ["succeeded", "rolled_back", "recovery_failed"])
def test_machine_admission_installation_and_terminal_evidence(creation_session, monkeypatch, tmp_path, outcome):
    """Real DB order and updater transitions; external preflight data is isolated."""
    from datetime import datetime, timezone
    import os
    from uuid import uuid4
    from service1 import clientflow_machine_install as machine
    from service1 import clientflow_rotation_inventory as inventory
    from service1 import clientflow_release_artifacts as artifacts
    from service1.clientflow_deployments import authorize_activation, report_updater_event
    from scripts import audit_clientflow_managed_retention as retention
    from scripts import clientflow_qualification_source_ci as source_ci

    s = creation_session
    policy = managed.current_policy()
    binding = _machine_binding(policy)
    s.delete(s.get(Client, 7))
    client = Client(id=3, name="machine-fixture", status="approved", ubuntu_version="26.04")
    s.add(client)
    s.flush()
    s.add(ClientFlowUpdateCredential(id=binding["credential_id"], client_id=3,
        key_id="a"*64, public_key_pem="fixture", created_at=datetime.now(timezone.utc).replace(tzinfo=None)))
    s.commit()
    monkeypatch.setenv(machine.PROOF_ENV, machine.PLAN)
    monkeypatch.setenv("DATABASE_URL", machine.DB_URL)
    monkeypatch.setenv("CLIENTFLOW_FRESH_INSTALL_SUSPENDED", "1")
    monkeypatch.setenv("CLIENTFLOW_SIGNED_ROLLBACK_ENABLED", "false")
    monkeypatch.setenv("CLIENTFLOW_QUALIFICATION_ENABLED", "0")
    monkeypatch.setattr(artifacts, "_artifact_root", lambda: tmp_path)
    monkeypatch.setattr(managed, "require_control_binding", lambda *a, **k: None)
    monkeypatch.setattr(managed, "require_quiescent_release_authority", lambda *a, **k: None)
    monkeypatch.setattr(managed, "require_client", lambda *a, **k: client)
    monkeypatch.setattr(managed, "require_source_evidence", lambda *a, **k: None)
    database = {"database_snapshot_complete": True, "blockers": [],
        "stable_release_id": machine.SOURCE_ID, "control_revision": machine.REVISION,
        "clients": {3: {"release_id": machine.SOURCE_ID, "evidence": "durable_installation", "online": True}}}
    monkeypatch.setattr(retention, "collect_database", lambda *a, **k: database)
    monkeypatch.setattr(inventory, "latest_survey_id", lambda *a, **k: binding["survey_id"])
    survey = {"installed": {3: machine.SOURCE_ID}, "installed_high_water": {3: 1255}}
    monkeypatch.setattr(inventory, "collect_authenticated_surveys", lambda *a, **k: survey)
    ci = {"repository": source_ci.REPOSITORY, "source_commit": policy.target["source_commit"],
        "run_id": 1, "run_attempt": 1,
        "jobs": [{"id": i+1, "name": name, "conclusion": "success" if name in source_ci.CORE else "skipped"}
                 for i, name in enumerate(sorted(source_ci.CORE | source_ci.SCOPED))]}
    registry = managed.load_registry()
    store = {rid: managed.release_record(registry, rid)["snapshot"] for rid in registry["retained_release_ids"]}
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        context = {"store_fd": fd, "verified_store": store, "source_ci": ci}
        args = dict(client_id=3, requested_by_user_id=None, **policy.target,
            allow_downgrade=False, reason="fixture", managed_authority=machine.AUTHORITY,
            managed_expected_source_version=policy.source["target_version"],
            managed_expected_organization_id=None, machine_context=context)
        # A newer high-water and altered source CI must fail before any order.
        survey["installed_high_water"][3] = 1256
        with pytest.raises(ClientFlowDeploymentConflict, match="high-water"):
            create_authorized_deployment(s, **args)
        s.rollback()
        survey["installed_high_water"][3] = 1255
        ci["source_commit"] = "0"*40
        with pytest.raises(ClientFlowDeploymentConflict, match="Exact original release CI required"):
            create_authorized_deployment(s, **args)
        s.rollback()
        ci["source_commit"] = policy.target["source_commit"]
        assert machine.existing_attempt(s) is None
        row = create_authorized_deployment(s, **args)
        s.commit()
        did = row.id
        assert machine.observe_existing_attempt(s) == {
            "state": "already_attempted", "deployment_id": did, "deployment_state": "authorized"}
        with pytest.raises(ClientFlowDeploymentConflict, match="already attempted"):
            create_authorized_deployment(s, **args)
        s.rollback()
        row = s.get(ClientFlowDeployment, did)
        assert managed.admit_queued_deployment(s, row, binding["credential_id"])
        with pytest.raises(managed.ManagedRolloutDenied):
            managed.admit_queued_deployment(s, row, binding["survey_id"])

        def event(kind, payload=None):
            result, _, replay = report_updater_event(s, deployment_id=did,
                credential_id=binding["credential_id"], event_id=str(uuid4()),
                event_type=kind, payload=payload or {})
            assert not replay
            s.commit()
            return result

        for kind in ("download_started", "bundle_verified", "staged"):
            event(kind)
        activation_id = str(uuid4())
        with pytest.raises(ClientFlowDeploymentConflict):
            authorize_activation(s, deployment_id=did, credential_id=binding["survey_id"],
                                 event_id=str(uuid4()))
        s.rollback()
        assert s.get(ClientFlowDeployment, did).state == "staged"
        authorize_activation(s, deployment_id=did, credential_id=binding["credential_id"],
                             event_id=activation_id)
        s.commit()
        # A rollback to a compatible backend must not block already-activated
        # recovery/terminal reports even if startup proof or creation is gone.
        monkeypatch.setattr(machine, "MACHINE_INSTALL_EXECUTION_ENABLED", False)
        monkeypatch.delenv(machine.PROOF_ENV)
        assert managed.admit_queued_deployment(s, s.get(ClientFlowDeployment, did), binding["credential_id"])
        health_event = str(uuid4())
        health_payload = {"release_id": machine.TARGET_ID}
        for expected_replay in (False, True):
            _, _, replay = report_updater_event(s, deployment_id=did,
                credential_id=binding["credential_id"], event_id=health_event,
                event_type="health_check_started", payload=health_payload)
            assert replay is expected_replay
            s.commit()
        with pytest.raises(ClientFlowDeploymentConflict, match="replay"):
            report_updater_event(s, deployment_id=did,
                credential_id=binding["credential_id"], event_id=health_event,
                event_type="health_check_started", payload={**health_payload, "changed": True})
        s.rollback()
        if outcome == "succeeded":
            event("succeeded", {"observed_release_id": machine.TARGET_ID,
                "observed_release_sequence": 1256, "observed_previous_release_id": machine.SOURCE_ID})
        elif outcome == "rolled_back":
            recovery = {"failed_release_id": machine.TARGET_ID, "restored_release_id": machine.SOURCE_ID}
            event("rollback_started", recovery)
            event("rolled_back", recovery)
        else:
            event("recovery_failed", {"failure_code": "fixture_recovery_failed"})
        assert machine.observe_existing_attempt(s) == {
            "state": "already_attempted", "deployment_id": did, "deployment_state": outcome}
        assert machine.existing_attempt(s) == did
        assert not managed.admit_queued_deployment(s, s.get(ClientFlowDeployment, did), binding["credential_id"])
    finally:
        os.close(fd)


def test_machine_reinstallation_order_requires_separate_authority_and_exact_credential():
    from service1 import clientflow_machine_install as machine
    from service1 import clientflow_forward_reinstall as reinstall
    from uuid import uuid4
    policy = managed.current_policy()
    row = SimpleNamespace(**policy.target,id=str(uuid4()),client_id=3,
        requested_by_user_id=None,allow_downgrade=False)
    binding = _machine_binding(policy)
    exact = {"original_deployment_id":str(uuid4()),"rollback_operation_id":str(uuid4()),
        "rollback_closure_sha256":"a"*64,"highest_release_sequence":1256,
        "manifest_sha256":"b"*64,"source_tree_sha256":"c"*64,
        "update_credential_id":binding["credential_id"]}
    event = SimpleNamespace(credential_id=None,payload={**managed.authorization_payload(policy),
        machine.ORDER_FIELD:{**binding,"authority":machine.REINSTALL_AUTHORITY},
        reinstall.ORDER_FIELD:exact})
    session = SimpleNamespace(exec=lambda query:SimpleNamespace(all=lambda:[event]))
    managed.require_order_evidence(session,row,policy)
    for altered in ({**exact,"update_credential_id":str(uuid4())},
                    {**exact,"original_deployment_id":row.id},
                    {**exact,"highest_release_sequence":1255}):
        event.payload[reinstall.ORDER_FIELD] = altered
        with pytest.raises(managed.ManagedRolloutDenied):
            managed.require_order_evidence(session,row,policy)
    event.payload[reinstall.ORDER_FIELD] = exact
    event.payload[machine.ORDER_FIELD] = binding
    with pytest.raises(managed.ManagedRolloutDenied):
        managed.require_order_evidence(session,row,policy)
    event.payload[machine.ORDER_FIELD] = {**binding,"authority":machine.REINSTALL_AUTHORITY}
    event.payload.pop(reinstall.ORDER_FIELD)
    with pytest.raises(managed.ManagedRolloutDenied):
        managed.require_order_evidence(session,row,policy)


def test_machine_reinstall_creation_is_closed_without_affecting_history(monkeypatch):
    from service1 import clientflow_machine_install as machine
    policy = managed.current_policy()
    assert machine.REINSTALL_CREATION_ENABLED is True
    monkeypatch.setattr(machine,"REINSTALL_CREATION_ENABLED",False)
    with pytest.raises(managed.ManagedRolloutDenied,match="compatible runtime"):
        machine.require_reinstall_creation(None,snapshot=policy.target,client_id=3,
            requested_by_user_id=None,allow_downgrade=False,
            expected_source_version=policy.source["target_version"],
            expected_organization_id=None,machine_context=None)


def test_machine_reinstall_requires_both_authority_fields_in_persisted_order(creation_session,monkeypatch):
    from service1 import clientflow_machine_install as machine
    from service1 import clientflow_forward_reinstall as reinstall
    from uuid import uuid4
    policy = managed.current_policy()
    binding = {**_machine_binding(policy),"authority":machine.REINSTALL_AUTHORITY}
    exact = {"original_deployment_id":str(uuid4()),"rollback_operation_id":str(uuid4()),
        "rollback_closure_sha256":"a"*64,"highest_release_sequence":1256,
        "manifest_sha256":"b"*64,"source_tree_sha256":"c"*64,
        "update_credential_id":binding["credential_id"]}
    creation_session.add(Client(id=3,name="machine-reinstall-fixture",status="approved",ubuntu_version="26.04"))
    creation_session.commit()
    monkeypatch.setattr(machine,"require_reinstall_creation",lambda *a,**k:{
        **managed.authorization_payload(policy),machine.ORDER_FIELD:binding,reinstall.ORDER_FIELD:exact})
    row = create_authorized_deployment(creation_session,client_id=3,requested_by_user_id=None,
        **policy.target,allow_downgrade=False,reason="fixture",managed_authority=machine.REINSTALL_AUTHORITY,
        managed_expected_source_version=policy.source["target_version"],
        managed_expected_organization_id=None,machine_context={"fixture_only":True})
    creation_session.commit()
    assert row.requested_by_user_id is None
    assert managed.has_slot(creation_session,row)
    assert machine.bound_order(creation_session,row) == binding
    assert reinstall.order_binding(creation_session,row) == exact


def test_unclaimed_order_expiry_persists_one_cancellation(creation_session):
    from uuid import uuid4
    from service1.clientflow_deployments import utcnow
    from service1.clientflow_distribution_fleet import order_window, QUEUE_WINDOW

    now = utcnow()
    session = creation_session
    identifier = str(uuid4())
    row = ClientFlowDeployment(id=identifier, client_id=7, **managed.current_policy().target,
        requested_by_user_id=1, state="authorized", requested_at=now, state_updated_at=now)
    session.add(row)
    session.commit()
    assert order_window(session, row, now=now)
    assert not order_window(session, row, now=now+QUEUE_WINDOW)
    session.commit()
    session.expire_all()
    assert session.get(ClientFlowDeployment, identifier).state == "cancelled"
    with pytest.raises(ValueError):
        order_window(session, row, now=now+QUEUE_WINDOW)
    assert len(managed._events(session, identifier, "cancelled")) == 1


def test_offline_order_rejects_nonhuman_or_nonmanaged_authority():
    policy = managed.current_policy()
    args = dict(snapshot=policy.target, client_id=7, requested_by_user_id=1, allow_downgrade=False,
                authority=managed.MANAGED_AUTHORITY, queue_offline=True)
    for change in (dict(requested_by_user_id=None), dict(requested_by_user_id=True),
                   dict(machine_context={}), dict(authority=None), dict(queue_offline=1)):
        with pytest.raises(managed.ManagedRolloutDenied):
            managed.authorize_creation(None, **{**args, **change})
