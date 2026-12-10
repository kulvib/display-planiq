"""Selected local order and issuer boundaries, no live release authorization."""
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

import pytest

from clientflow_release_format.rollback_permit import reason_hash
from service1 import clientflow_selected_rollback as selected
from service1 import clientflow_managed_rollback_preparation as prep
from service1 import clientflow_managed_rollback_authority as authority
from service1 import clientflow_rollback_inventory as inventory
from service1.clientflow_managed_release_registry import load_registry, release_record


def pair():
    registry = load_registry()
    source = release_record(registry, registry["active"]["target_release_id"])
    target = next(r for r in registry["releases"] if r["snapshot"]["target_release_sequence"] == 1250)
    return registry, source, target


def test_default_closed_and_reviewed_exact_pair(monkeypatch):
    registry, source, target = pair()
    args = dict(source_id=source["snapshot"]["target_release_id"],
                target_id=target["snapshot"]["target_release_id"], ubuntu_version="26.04")
    assert selected.enabled() is False
    with pytest.raises(prep.PreparationDenied, match="not reviewed"):
        selected.select_pair(registry, **args)
    monkeypatch.setattr(selected.pair_policy, "REVIEWED_LOCAL_PAIRS",
        frozenset({(source["snapshot"]["bundle_sha256"], target["snapshot"]["bundle_sha256"])}))
    actual_source, actual_target, reference = selected.select_pair(registry, **args)
    assert actual_source == source and actual_target == target
    assert reference[args["target_id"]]["snapshot"] == target["snapshot"]
    for delta in ({"ubuntu_version":"unsupported"}, {"target_id":args["source_id"]},
                  {"target_id":"clientflow-1.4.3-seq-1253"}):
        with pytest.raises(prep.PreparationDenied, match="compatibility"):
            selected.select_pair(registry, **{**args, **delta})


def test_server_preference_cannot_be_overridden_by_local_order(monkeypatch):
    registry, _, target = pair()
    selected.require_local_source(registry, target)
    retained = release_record(registry, registry["active"]["source_release_id"])
    for status in ("verified", "unverified"):
        monkeypatch.setattr(inventory, "_server_status", lambda row: status)
        with pytest.raises(prep.PreparationDenied, match="Server"):
            selected.require_local_source(registry, retained)
    monkeypatch.setattr(inventory, "_server_status", lambda row: "absent")
    selected.require_local_source(registry, retained)


def test_one_confirmation_is_exact_expiring_and_nontransferable():
    doc = {"schema_version":2, "installation_source":"local", "actor_user_id":7,
        "reason":"Approved selected rollback", "reason_sha256":reason_hash("Approved selected rollback"),
        "authorization_at":100, "authorization_expires_at":100+authority.APPROVAL_TTL}
    args = dict(actor_user_id=7, reason=doc["reason"], now=100)
    selected.verify_authorization(doc, **args)
    for delta in ({"actor_user_id":8}, {"reason":"Different reason"},
                  {"now":99}, {"now":doc["authorization_expires_at"]}):
        with pytest.raises(prep.PreparationDenied, match="authorization"):
            selected.verify_authorization(doc, **{**args, **delta})
    with pytest.raises(prep.PreparationDenied):
        selected.verify_authorization({**doc, "authorization_expires_at":9999}, **args)


def test_observation_uses_original_confirmation_without_second_approval(monkeypatch):
    opid = str(uuid4())
    row = SimpleNamespace(id=opid)
    body = {"request":{"schema_version":2, "client_id":3, "actor_user_id":7,
                       "authorization_expires_at":700, "reason":"Original confirmation"},
            "request_sha256":"a"*64}
    calls = []
    monkeypatch.setattr(selected, "enabled", lambda: True)
    monkeypatch.setattr(authority, "_now", lambda: 101)
    monkeypatch.setattr(authority, "_marker", lambda *args: None if not calls else object())
    monkeypatch.setattr(authority, "approve", lambda session, **kw: calls.append(kw))
    selected.approve_observation(None, row, body, "b"*64)
    selected.approve_observation(None, row, body, "b"*64)
    assert calls == [{"client_id":3, "operation_id":opid, "request_sha256":"a"*64,
                     "proof_sha256":"b"*64, "actor_user_id":7, "reason":"Original confirmation"}]
    calls.clear()
    monkeypatch.setattr(authority, "_now", lambda: 700)
    selected.approve_observation(None, row, body, "b"*64)
    assert calls == []


def test_installation_anchor_uses_last_closed_installation_not_global_stable(monkeypatch):
    from service1 import clientflow_managed_rollout as managed
    from service1 import clientflow_managed_rollback_closure as closure
    registry, source, target = pair()
    deployment = object()
    historical = SimpleNamespace(target=source["snapshot"])
    monkeypatch.setattr(managed, "historical_order_policy", lambda *args: historical)
    monkeypatch.setattr(managed, "require_success_evidence", lambda *args: None)
    monkeypatch.setattr(closure, "installation_after", lambda *args, **kw: None)
    doc = {"source":source["snapshot"], "highest_release_sequence":source["snapshot"]["target_release_sequence"]}
    selected.require_anchor(None, deployment, doc)
    closed = {"snapshot":target["snapshot"], "highest_release_sequence":doc["highest_release_sequence"]}
    monkeypatch.setattr(closure, "installation_after", lambda *args, **kw: closed)
    with pytest.raises(prep.PreparationDenied, match="history differs"):
        selected.require_anchor(None, deployment, doc)
    selected.require_anchor(None, deployment, {**doc, "source":target["snapshot"]})
    with pytest.raises(prep.PreparationDenied, match="history differs"):
        selected.require_anchor(None, deployment, {**doc, "source":target["snapshot"],
            "highest_release_sequence":target["snapshot"]["target_release_sequence"]})


def _machine_document():
    from service1 import clientflow_machine_rollback as machine
    from service1 import clientflow_machine_install as install
    registry = load_registry()
    src = release_record(registry,install.TARGET_ID)["snapshot"]
    dst = release_record(registry,install.SOURCE_ID)["snapshot"]
    did, sid, opid, cred = (str(uuid4()) for _ in range(4))
    return {"schema_version":2,"operation_id":opid,"client_id":3,"actor_user_id":None,
        "organization_id":None,"deployment_id":did,"credential_id":cred,
        "source":src,"target":dst,"control_revision":install.REVISION,"registry_sha256":install.REGISTRY,
        "security_policy_sha256":"a"*64,"inventory_sha256":"b"*64,"survey_id":sid,
        "installation_source":"server","highest_release_sequence":1256,
        "reason":machine.REASON,"reason_sha256":reason_hash(machine.REASON),
        "authorization_at":100,"authorization_expires_at":100+authority.APPROVAL_TTL,
        "target_manifest_sha256":"c"*64,"target_source_tree_sha256":"d"*64,
        machine.FIELD:{"authority":machine.AUTHORITY,"rotation_plan_sha256":install.PLAN,
                       "first_installation_id":did,"survey_id":sid}}


def test_machine_rollback_history_is_exact_and_creation_closed(monkeypatch):
    from service1 import clientflow_machine_rollback as machine
    doc = _machine_document()
    assert machine.CREATION_ENABLED is True
    monkeypatch.setattr(machine,"CREATION_ENABLED",False)
    with pytest.raises(prep.PreparationDenied,match="compatible runtime"):
        machine.create(None)
    assert machine.validate_document(doc) == doc[machine.FIELD]
    selected.verify_authorization(doc,actor_user_id=None,reason=machine.REASON,now=100)
    for changes in ({"client_id":4},{"actor_user_id":7},{"installation_source":"local"},
                    {"highest_release_sequence":1257},{"control_revision":7},
                    {"deployment_id":str(uuid4())},{"survey_id":str(uuid4())},
                    {"target":doc["source"]},{"registry_sha256":"0"*64}):
        with pytest.raises(prep.PreparationDenied):
            machine.validate_document({**doc,**changes})
    del doc[machine.FIELD]
    with pytest.raises(prep.PreparationDenied):
        selected.verify_authorization(doc,actor_user_id=None,reason=machine.REASON,now=100)


def test_machine_approval_requires_matching_bound_order_and_never_uses_human_actor():
    from service1 import clientflow_machine_rollback as machine
    doc = _machine_document()
    data = {"operation_id":doc["operation_id"],"request_sha256":"a"*64,"proof_sha256":"b"*64,
            "actor_user_id":None,"reason":machine.REASON,"reason_sha256":reason_hash(machine.REASON),
            "approved_at":101,"expires_at":101+authority.APPROVAL_TTL,"rollback_authorized":False,
            machine.FIELD:doc[machine.FIELD]}
    event = SimpleNamespace(payload=data)
    assert authority._validate_authority_marker(event,authority.APPROVED,doc) is event
    with pytest.raises(prep.PreparationDenied):
        authority._validate_authority_marker(event,authority.APPROVED)
    for changed in ({**data,"actor_user_id":7},{**data,machine.FIELD:{**doc[machine.FIELD],"survey_id":str(uuid4())}}):
        with pytest.raises(prep.PreparationDenied):
            authority._validate_authority_marker(SimpleNamespace(payload=changed),authority.APPROVED,doc)
    with pytest.raises(prep.PreparationDenied):
        machine.require_actor(None,SimpleNamespace(deployment_id=doc["deployment_id"],
            credential_id=doc["credential_id"]),doc,7)


def test_human_selected_order_cannot_use_machine_null_actor(monkeypatch):
    monkeypatch.setattr(selected,"lock_system_client",lambda *a:None)
    monkeypatch.setattr(prep,"_identity",lambda *a:(object(),object()))
    monkeypatch.setattr(prep,"_control",lambda *a:(object(),object()))
    with pytest.raises(prep.PreparationDenied,match="requires a user"):
        selected.create(None,client_id=3,actor_user_id=None,request_id=str(uuid4()),
            survey_id=str(uuid4()),source_id="source",target_id="target",
            expected_organization_id=None,expected_revision=6,reason="fixture",
            reauthenticate=lambda:pytest.fail("null actor must not reauthenticate"))


def test_machine_protocol_does_not_open_human_rollback_gates(monkeypatch):
    from service1 import clientflow_managed_rollout as managed
    from service1 import clientflow_machine_install as install
    from service1 import clientflow_machine_rollback as machine
    from service1 import clientflow_managed_rollback_delivery as delivery
    from service1 import clientflow_server_rollback_artifact as server
    from service1 import clientflow_rollback_signing as signing
    from service1 import clientflow_forward_reinstall as reinstall
    monkeypatch.setenv(install.PROOF_ENV,install.PLAN)
    monkeypatch.setenv("DATABASE_URL",install.DB_URL)
    monkeypatch.setenv("CLIENTFLOW_SIGNED_ROLLBACK_ENABLED","false")
    monkeypatch.setenv("CLIENTFLOW_MANAGED_ROLLBACK_SIGNING_ENABLED","false")
    monkeypatch.setenv(prep.FLAG,"false")
    monkeypatch.setenv(delivery.DELIVERY_FLAG,"false")
    doc = _machine_document()
    assert machine.operation_enabled(doc)
    assert delivery.operation_delivery_enabled(doc)
    assert not prep.enabled() and not delivery.delivery_enabled() and not server.enabled()
    assert not signing.managed_signing_enabled()
    assert not selected.source_enabled("server")
    reinstall.require_released(machine_scope=True)
    with pytest.raises(managed.ManagedRolloutDenied):
        reinstall.require_released()
    registry = load_registry()
    src,dst,_ = machine.qualification_pair(registry,source_id=install.TARGET_ID,
        target_id=install.SOURCE_ID,ubuntu_version="26.04")
    assert src["snapshot"] == doc["source"] and dst["snapshot"] == doc["target"]
    with pytest.raises(prep.PreparationDenied):
        machine.qualification_pair(registry,source_id=install.TARGET_ID,
            target_id="clientflow-1.4.4-seq-1254",ubuntu_version="26.04")
    with pytest.raises(prep.PreparationDenied):
        selected.select_pair(registry,source_id=install.TARGET_ID,
            target_id=install.SOURCE_ID,ubuntu_version="26.04",installation_source="server")
    monkeypatch.setenv("CLIENTFLOW_SIGNED_ROLLBACK_ENABLED","true")
    assert not machine.operation_enabled(doc)


def test_machine_rollback_creation_requires_verified_locked_context_before_db(monkeypatch):
    from service1 import clientflow_machine_install as install
    from service1 import clientflow_machine_rollback as machine
    monkeypatch.setenv(install.PROOF_ENV,install.PLAN)
    monkeypatch.setenv("DATABASE_URL",install.DB_URL)
    monkeypatch.setenv("CLIENTFLOW_SIGNED_ROLLBACK_ENABLED","false")
    monkeypatch.setattr(prep,"lock_system_client",lambda *a:pytest.fail("unverified context reached DB"))
    with pytest.raises(prep.PreparationDenied,match="Internal verified rollback context"):
        machine.create(None)


def test_machine_reentry_preflight_verifies_both_retained_bytes_and_signer_floors(monkeypatch):
    from service1 import clientflow_machine_rollback as machine
    from service1 import clientflow_machine_install as install
    from service1 import clientflow_managed_rollout as managed
    from service1 import clientflow_rollback_readiness as readiness
    from service1 import clientflow_rollback_signing as signing
    from service1.clientflow_rollback_archive_reference import load_reference
    registry = load_registry()
    policy = managed.current_policy()
    src = release_record(registry,install.TARGET_ID)
    dst = release_record(registry,install.SOURCE_ID)
    refs = {r["snapshot"]["target_release_id"]:r for r in load_reference(registry)["verified"]}
    report = {"inventory":{"records":[{**policy.target,
        "manifest_sha256":refs[install.TARGET_ID]["manifest_sha256"]}]}}
    calls = []
    monkeypatch.setattr(selected,"require_source",lambda reg,row,kind:
        calls.append(("artifact",row["snapshot"]["target_release_sequence"],kind)))
    monkeypatch.setattr(readiness,"approved_source_trust",lambda *a,**k:{"fixture":True})
    monkeypatch.setattr(signing,"configured_public_identity",lambda:{"key_id":"fixture","public_key_b64":"fixture"})
    def verify(trust,**kw):
        assert trust == {"fixture":True}
        calls.append(("signer",kw["target_sequence"]))
    monkeypatch.setattr(readiness,"require_matching_signer",verify)
    machine.require_reentry_preflight(registry,policy,src,dst,refs,report)
    assert calls == [("artifact",1255,"server"),("artifact",1256,"server"),
                     ("signer",1255),("signer",1256)]
    report["inventory"]["records"][0]["manifest_sha256"] = "0"*64
    calls.clear()
    with pytest.raises(prep.PreparationDenied,match="manifest differs"):
        machine.require_reentry_preflight(registry,policy,src,dst,refs,report)
    assert not calls


@pytest.mark.parametrize("blocked",["none","no_ack","prepared","approved","fenced","permit","result","closure","other_cancel"])
def test_machine_retry_requires_unstarted_expiry_and_authenticated_cleanup(monkeypatch,blocked):
    from service1 import clientflow_machine_rollback as machine
    from service1 import clientflow_managed_rollback_delivery as delivery
    from service1 import clientflow_managed_rollback_closure as closure
    doc = _machine_document()
    row = SimpleNamespace(id=doc["operation_id"])
    cancelled = SimpleNamespace(received_at=doc["authorization_expires_at"]+1,
        payload={"operation_id":row.id,"request_sha256":"a"*64,
        "reason":"selected_authorization_expired",
        "authorization_expires_at":doc["authorization_expires_at"]})
    if blocked == "other_cancel":
        cancelled.payload["reason"] = "different"
    prepared = SimpleNamespace(received_at=doc["authorization_expires_at"]-2,
        payload={"proof_sha256":"b"*64})
    approved = SimpleNamespace(received_at=doc["authorization_expires_at"]-1,
        payload={"proof_sha256":"b"*64})
    ack = object()
    monkeypatch.setattr(prep,"_marker",lambda s,r,b,k:
        cancelled if k==prep.CANCELLED else
        prepared if k==prep.PREPARED and blocked in {"prepared","approved"} else None)
    monkeypatch.setattr(authority,"_marker",lambda s,r,b,k:
        approved if k==authority.APPROVED and blocked=="approved" else
        object() if k==authority.ISSUED and blocked=="fenced" else None)
    monkeypatch.setattr(delivery,"_result",lambda *a:object() if blocked=="result" else None)
    monkeypatch.setattr(closure,"_closed_marker",lambda *a:object() if blocked=="closure" else None)
    monkeypatch.setattr(prep,"cancellation_ack",lambda *a:None if blocked=="no_ack" else ack)
    session=SimpleNamespace(get=lambda *a:object() if blocked=="permit" else None)
    assert machine.retry_ack(session,row,{"request":doc}) is (
        ack if blocked in {"none","prepared","approved"} else None)


def test_machine_history_refuses_unacknowledged_retry_or_reused_survey(monkeypatch):
    from service1 import clientflow_machine_rollback as machine
    doc = _machine_document()
    first=SimpleNamespace(id=doc["deployment_id"])
    older=SimpleNamespace(id=doc["operation_id"],deployment_id=first.id,
        credential_id=doc["credential_id"],received_at=1)
    newer=SimpleNamespace(id=str(uuid4()),deployment_id=first.id,
        credential_id=doc["credential_id"],received_at=3)
    second=deepcopy(doc)
    second["operation_id"]=newer.id
    bodies={older.id:{"request":doc},newer.id:{"request":second}}
    session=SimpleNamespace(exec=lambda q:SimpleNamespace(all=lambda:[older,newer]))
    monkeypatch.setattr(prep,"_view",lambda row:bodies[row.id])
    monkeypatch.setattr(machine,"retry_ack",lambda *a:None)
    with pytest.raises(prep.PreparationDenied,match="authenticated cleanup"):
        machine.operation_history(session,first)
    monkeypatch.setattr(machine,"retry_ack",lambda *a:SimpleNamespace(received_at=2))
    with pytest.raises(prep.PreparationDenied,match="new survey"):
        machine.operation_history(session,first)
    second["survey_id"]=str(uuid4())
    second[machine.FIELD]["survey_id"]=second["survey_id"]
    assert machine.operation_history(session,first)==[(older,bodies[older.id]),(newer,bodies[newer.id])]


@pytest.mark.parametrize("schema,source,verified", [
    (2, "server", True), (2, "local", True), (1, None, True),
    (2, None, False), (2, "unknown", False), (1, "server", False),
    (None, None, True), (None, "server", False),
])
def test_pending_rollback_source_is_exact_request_field(monkeypatch, schema, source, verified):
    op, deployment, credential = (str(uuid4()) for _ in range(3))
    doc = {"schema_version": schema, "operation_id": op, "deployment_id": deployment,
           "credential_id": credential, "actor_user_id": 7, "client_id": 3,
           "organization_id": None, "rollback_authorized": False,
           "cancellation_event_id": prep.event_id(prep.CANCELLED, op),
           "cancellation_ack_event_id": prep.event_id(prep.CANCEL_ACK, op),
           "closure_event_id": prep.event_id(prep.CLOSED, op),
           "preparation_event_id": prep.event_id(prep.PREPARED, op),
           "coordination_id": prep.coordination_id(op),
           "source": {"target_release_id": "clientflow-1.4.11-seq-1261", "target_release_sequence":1261},
           "target": {"target_release_id": "clientflow-1.4.9-seq-1259", "target_release_sequence":1259}}
    if source is not None:
        doc["installation_source"] = source
    row = SimpleNamespace(id=op, deployment_id=deployment, credential_id=credential,
        event_type=prep.REQUESTED, payload={"request":doc,"request_sha256":prep.digest(doc)})
    monkeypatch.setattr(prep, "_pending_query", lambda **kw: SimpleNamespace(limit=lambda n: object()))
    session = SimpleNamespace(exec=lambda q: SimpleNamespace(all=lambda: [(row,3)]))
    result = prep.pending_rollback_inventory(session)
    assert result["pending_rollbacks_complete"] is verified
    if verified:
        assert result["pending_rollbacks"][0]["installation_source"] == source
    else:
        assert result["pending_rollbacks"] == []
    row.payload["request_sha256"] = "0"*64
    assert prep.pending_rollback_inventory(session) == {
        "pending_rollbacks_complete":False,"pending_rollbacks":[]}
