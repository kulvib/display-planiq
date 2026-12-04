"""Purpose separation and exact signed reinstallation proof, synthetic only."""
import json
import uuid
import time

import pytest

from clientflow_release_format.forward_reinstall_permit import PURPOSE, validate_payload, parse_envelope
from clientflow_release_format.rollback_permit import (RollbackPermitError, canonical_bytes,
    verify_envelope_structure)
from service1 import clientflow_forward_reinstall as central
from service1 import clientflow_rollback_signing as signing
from clientflow_release import forward_reinstall as local, transaction as txn
from clientflow_release import forward_reinstall_closure as receipts
from clientflow_release.local_retention import _digest
from test_clientflow_signed_rollback_permit_contract import setup, CURRENT, PREVIOUS, APPROVAL


def payload(original):
    now = int(time.time())
    return {"schema_version":1,"purpose":PURPOSE,"algorithm":"Ed25519",
        "issuer_key_id":original["issuer_key_id"],"deployment_id":str(uuid.uuid4()),
        "rollback_operation_id":original["permit_id"],"rollback_closure_sha256":"d"*64,
        "client_id":original["client_id"],"update_credential_id":original["update_credential_id"],
        "from_release_id":PREVIOUS,"from_sequence":1239,"to_release_id":CURRENT,"to_sequence":1241,
        "highest_release_sequence":1241,"bundle_sha256":"b"*64,"manifest_sha256":"c"*64,
        "source_tree_sha256":"e"*64,"release_approval_reference":APPROVAL,
        "policy_revision":1,"minimum_safe_release_sequence":1239,
        "issued_at":now,"not_before":now,"expires_at":now+180}


def test_reinstall_signature_cannot_be_used_as_rollback(tmp_path, monkeypatch):
    layout, _, original, sign = setup(tmp_path, monkeypatch)
    value = payload(original)
    validate_payload(value)
    trust = local.verifier._trust(layout, CURRENT)
    with pytest.raises(signing.RollbackSigningUnavailable):
        central.sign_reinstall_envelope(value, trust=trust)
    monkeypatch.setattr(central, "REINSTALL_PROTOCOL_RELEASED", True)
    monkeypatch.setenv("CLIENTFLOW_SIGNED_ROLLBACK_ENABLED", "false")
    monkeypatch.setenv("CLIENTFLOW_MANAGED_ROLLBACK_SIGNING_ENABLED", "true")
    raw = central.sign_reinstall_envelope(value, trust=trust)
    decoded, sig = parse_envelope(raw)
    assert decoded == value and len(sig) == 64
    with pytest.raises(RollbackPermitError):
        verify_envelope_structure(raw)
    with pytest.raises(RollbackPermitError):
        parse_envelope(signing.canonical_bytes({"payload":original,"signature_b64":"x"}))
    for delta in ({"highest_release_sequence":1242},{"to_sequence":1239},
                  {"deployment_id":value["rollback_operation_id"]},
                  {"expires_at":value["issued_at"]+301},{"bundle_sha256":"x"},
                  {"client_id":True},{"purpose":"planiq.clientflow.manual-rollback.v1"}):
        with pytest.raises(RollbackPermitError):
            validate_payload({**value,**delta})


@pytest.mark.parametrize("case", ["valid","wrong_deployment","wrong_hash","wrong_history","wrong_water","expired","tampered",
    "missing_closure","wrong_closure","replaced_closure","untrusted_closure","wrong_pinned_trust"])
def test_client_verifies_exact_closed_rollback_and_pinned_signature(tmp_path,monkeypatch,case):
    layout, _, original, _ = setup(tmp_path,monkeypatch)
    value = payload(original)
    closure = {"operation_id":original["permit_id"],"request_sha256":"a"*64,
               "local_claim_released":True,"closure_authorized":True,
               "installation":{"snapshot":{"target_release_id":PREVIOUS,"target_release_sequence":1239},
                   "highest_release_sequence":1241,"previous_release_id":CURRENT}}
    ack = {"closure":closure,"closure_sha256":_digest(closure)}
    value["rollback_closure_sha256"]=ack["closure_sha256"]
    if case!="missing_closure":
        receipts.preserve_receipt(layout,operation={"request":{"schema_version":2,
            "operation_id":original["permit_id"]},"request_sha256":"a"*64},ack=ack)
    if case=="wrong_closure":
        value["rollback_closure_sha256"]="f"*64
    if case=="replaced_closure":
        closure["installation"]["previous_release_id"]=PREVIOUS
        ack["closure_sha256"]=_digest(closure)
        receipts.preserve_receipt(layout,operation={"request":{"schema_version":2,
            "operation_id":original["permit_id"]},"request_sha256":"a"*64},ack=ack)
    if case=="untrusted_closure":
        receipts.receipt_path(layout).chmod(0o644)
    trust = local.verifier._trust(layout,CURRENT)
    source = layout.releases/PREVIOUS/"release"
    source.mkdir(exist_ok=True)
    (source/"rollback-trust.json").write_text(
        json.dumps({"schema_version":1,"enabled":False,"keys":[]}))
    monkeypatch.setattr(central,"REINSTALL_PROTOCOL_RELEASED",True)
    monkeypatch.setenv("CLIENTFLOW_SIGNED_ROLLBACK_ENABLED","false")
    monkeypatch.setenv("CLIENTFLOW_MANAGED_ROLLBACK_SIGNING_ENABLED","true")
    if case=="expired":
        value.update(issued_at=10,not_before=10,expires_at=20)
    raw = central.sign_reinstall_envelope(value,trust=trust)
    if case=="tampered":
        outer=json.loads(raw);outer["payload"]["rollback_closure_sha256"]="f"*64
        raw=canonical_bytes(outer)
    if case=="wrong_pinned_trust":
        (layout.releases/CURRENT/"release"/"rollback-trust.json").write_text(
            json.dumps({"schema_version":1,"enabled":False,"keys":[]}))
    path=tmp_path/"reinstall.json";path.write_bytes(raw);path.chmod(0o600)
    state=txn.load_state(layout)
    state.update(active_release_id=PREVIOUS,previous_release_id=CURRENT,
                 staged_release_id=None,activation_intent=None,highest_release_sequence=1241)
    state["used_rollback_permits"]={original["permit_id"]:PREVIOUS}
    state["rollback_reports"]={}
    state["installed"][CURRENT].update(manifest_sha256="c"*64,release_approval_reference=APPROVAL)
    if case=="wrong_history": state["used_rollback_permits"]={}
    if case=="wrong_water": state["highest_release_sequence"]=1242
    layout.active.unlink();layout.active.symlink_to(layout.releases/PREVIOUS)
    monkeypatch.setattr(local,"_manifest",lambda *a,**kw:{})
    monkeypatch.setattr(local,"_bounded_source_tree",lambda root:"e"*64)
    monkeypatch.setattr(txn,"_validate_prepared_release_tree",lambda *a:None)
    monkeypatch.setattr(txn,"_verify_prepared_runtime_seal",lambda *a:None)
    args=dict(deployment_id=str(uuid.uuid4()) if case=="wrong_deployment" else value["deployment_id"],
              permit_file=path,expected_target=CURRENT,
              expected_bundle_sha256="a"*64 if case=="wrong_hash" else "b"*64,expected_approval=APPROVAL)
    before=txn.load_state(layout)
    if case=="valid":
        assert local.verify_reinstall(layout,state,**args)==value
    else:
        with pytest.raises(RollbackPermitError):
            local.verify_reinstall(layout,state,**args)
    assert txn.load_state(layout)==before



@pytest.mark.parametrize("case", ["success","no_permit","interrupted","wrong_claim","replay"])
def test_signed_reinstall_consumes_authority_with_activation_intent(tmp_path,monkeypatch,case):
    from clientflow_release import install_coordinator
    layout,calls,original,_=setup(tmp_path,monkeypatch)
    value=payload(original)
    closure={"operation_id":original["permit_id"],"request_sha256":"a"*64,
        "local_claim_released":True,"closure_authorized":True,
        "installation":{"snapshot":{"target_release_id":PREVIOUS,"target_release_sequence":1239},
                        "highest_release_sequence":1241,"previous_release_id":CURRENT}}
    ack={"closure":closure,"closure_sha256":_digest(closure)}
    value["rollback_closure_sha256"]=ack["closure_sha256"]
    receipts.preserve_receipt(layout,operation={"request":{"schema_version":2,
        "operation_id":original["permit_id"]},"request_sha256":"a"*64},ack=ack)
    trust=local.verifier._trust(layout,CURRENT)
    source=layout.releases/PREVIOUS/"release"
    source.mkdir(exist_ok=True)
    (source/"rollback-trust.json").write_text(
        json.dumps({"schema_version":1,"enabled":False,"keys":[]}))
    monkeypatch.setattr(central,"REINSTALL_PROTOCOL_RELEASED",True)
    monkeypatch.setenv("CLIENTFLOW_SIGNED_ROLLBACK_ENABLED","false")
    monkeypatch.setenv("CLIENTFLOW_MANAGED_ROLLBACK_SIGNING_ENABLED","true")
    raw=central.sign_reinstall_envelope(value,trust=trust)
    token=tmp_path/"reinstall.json";token.write_bytes(raw);token.chmod(0o600)
    state=txn.load_state(layout)
    state.update(active_release_id=PREVIOUS,previous_release_id=CURRENT,
                 staged_release_id=CURRENT,activation_intent=None,highest_release_sequence=1241)
    state["used_rollback_permits"]={original["permit_id"]:PREVIOUS}
    state["rollback_reports"]={}
    state["installed"][CURRENT].update(manifest_sha256="c"*64,release_approval_reference=APPROVAL)
    txn.save_state(layout,state)
    layout.active.unlink();layout.active.symlink_to(layout.releases/PREVIOUS)
    monkeypatch.setattr(local,"_manifest",lambda *a,**kw:{})
    monkeypatch.setattr(local,"_bounded_source_tree",lambda root:"e"*64)
    monkeypatch.setattr(txn,"_validate_prepared_release_tree",lambda *a:None)
    monkeypatch.setattr(txn,"_verify_prepared_runtime_seal",lambda *a:None)
    root=layout.path("/var/lib/clientflow/install-coordinator")
    install_coordinator.claim(owner="update_clientflow",operation_id=str(uuid.uuid4()) if case=="wrong_claim"
                              else value["deployment_id"],root=root)
    args=dict(expected_release_approval_reference=APPROVAL,layout=layout,
              expected_update_deployment_id=value["deployment_id"])
    if case in {"no_permit","wrong_claim"}:
        with pytest.raises(txn.TransactionError):
            txn.activate_release(CURRENT,**args,forward_reinstall_permit_file=None if case=="no_permit" else token)
        assert txn.load_state(layout)==state and not calls
        return
    if case=="interrupted":
        original_disable=txn._disable_target
        def stop(_):
            raise InterruptedError("power loss after atomic intent")
        monkeypatch.setattr(txn,"_disable_target",stop)
        with pytest.raises(InterruptedError):
            txn.activate_release(CURRENT,**args,forward_reinstall_permit_file=token)
        durable=txn.load_state(layout)
        assert durable["activation_intent"]["release_id"]==CURRENT
        assert durable["forward_reinstall_activation"]["deployment_id"]==value["deployment_id"]
        assert durable["highest_release_sequence"]==1241
        token.unlink()
        monkeypatch.setattr(local.verifier,"_time_verified",lambda _:value["expires_at"]+600)
        monkeypatch.setattr(txn,"_disable_target",original_disable)
        result=txn.activate_release(CURRENT,**args)
    else:
        result=txn.activate_release(CURRENT,**args,forward_reinstall_permit_file=token)
    after=txn.load_state(layout)
    assert result["status"]=="active"
    assert after["active_release_id"]==CURRENT and after["previous_release_id"]==PREVIOUS
    assert after["highest_release_sequence"]==1241 and after["activation_intent"] is None
    assert after["forward_reinstall_activation"]["deployment_id"]==value["deployment_id"]
    assert calls.count("health:"+CURRENT)==1
    if case=="replay":
        before_calls=list(calls)
        with pytest.raises(txn.TransactionError):
            txn.activate_release(CURRENT,**args,forward_reinstall_permit_file=token)
        assert calls==before_calls and txn.load_state(layout)==after



@pytest.mark.parametrize("case", ["valid", "wrong_client", "wrong_credential", "wrong_deployment",
    "wrong_bundle", "wrong_approval", "wrong_target", "oversize", "noncanonical", "missing"])
def test_privileged_reinstall_transport_binding(tmp_path, monkeypatch, case):
    from types import SimpleNamespace
    from clientflow_release.update_controller import UpdateControllerTransport
    from clientflow_release.updater_transport import UpdaterTransportError

    layout, _, original, _ = setup(tmp_path, monkeypatch)
    value = payload(original)
    trust = local.verifier._trust(layout, CURRENT)
    monkeypatch.setattr(central, "REINSTALL_PROTOCOL_RELEASED", True)
    monkeypatch.setenv("CLIENTFLOW_SIGNED_ROLLBACK_ENABLED", "false")
    monkeypatch.setenv("CLIENTFLOW_MANAGED_ROLLBACK_SIGNING_ENABLED", "true")
    raw = central.sign_reinstall_envelope(value, trust=trust)
    config = SimpleNamespace(client_id=value["client_id"], credential_id=value["update_credential_id"])
    snapshot = SimpleNamespace(deployment_id=value["deployment_id"], target_release_id=CURRENT,
        target_release_sequence=value["to_sequence"], bundle_sha256=value["bundle_sha256"],
        release_approval_reference=APPROVAL)
    if case == "wrong_client":
        config.client_id += 1
    elif case == "wrong_credential":
        config.credential_id = str(uuid.uuid4())
    elif case == "wrong_deployment":
        snapshot.deployment_id = str(uuid.uuid4())
    elif case == "wrong_bundle":
        snapshot.bundle_sha256 = "f"*64
    elif case == "wrong_approval":
        snapshot.release_approval_reference = "different"
    elif case == "wrong_target":
        snapshot.target_release_id = PREVIOUS
    response = {"envelope": raw.decode("ascii")}
    if case == "oversize":
        response["envelope"] = "x"*8193
    elif case == "noncanonical":
        response["envelope"] += " "
    elif case == "missing":
        response = {}
    transport = UpdateControllerTransport(config, opener=object())
    def respond(**kwargs):
        assert kwargs == {"method":"POST", "path":
            f"/api/clientflow-update/deployments/{snapshot.deployment_id}/forward-reinstall-permit",
            "access_token":"test-token", "payload":{}}
        return response
    monkeypatch.setattr(transport, "_json_request", respond)
    if case == "valid":
        assert transport.get_forward_reinstall_permit("test-token", snapshot=snapshot) == raw
    else:
        with pytest.raises(UpdaterTransportError):
            transport.get_forward_reinstall_permit("test-token", snapshot=snapshot)


@pytest.mark.parametrize("case", ["ordinary", "first", "resume", "wrong_resume", "inactive", "exception", "state_parent_mode"])
def test_controller_reinstall_handoff_lifetime(tmp_path, monkeypatch, case):
    from types import SimpleNamespace
    from clientflow_release.update_controller import UpdateController, UpdateControllerError

    layout, _, original, _ = setup(tmp_path, monkeypatch)
    value = payload(original)
    deployment_id = value["deployment_id"]
    state = txn.load_state(layout)
    state.update(active_release_id=PREVIOUS, previous_release_id=CURRENT,
        highest_release_sequence=1241, staged_release_id=CURRENT, activation_intent=None)
    closure = {"operation_id":original["permit_id"], "request_sha256":"a"*64,
        "closure_authorized":True, "local_claim_released":True,
        "installation":{"snapshot":{"target_release_id":PREVIOUS,"target_release_sequence":1239},
                        "highest_release_sequence":1241,"previous_release_id":CURRENT}}
    if case != "ordinary":
        receipts.preserve_receipt(layout, operation={"request":{"schema_version":2,
            "operation_id":original["permit_id"]},"request_sha256":"a"*64},
            ack={"closure":closure,"closure_sha256":_digest(closure)})
    if case in {"resume", "wrong_resume"}:
        state["activation_intent"] = {"release_id":CURRENT}
        state["forward_reinstall_activation"] = {"deployment_id":
            deployment_id if case == "resume" else str(uuid.uuid4())}
    root = tmp_path / "controller-test"
    root.mkdir(mode=0o700)
    if case == "state_parent_mode":
        from clientflow_release.update_controller import ControllerStateStore
        ControllerStateStore(root)._save()
        assert root.stat().st_mode & 0o077
    calls = []
    def fetch(token, *, snapshot):
        calls.append((token, snapshot.deployment_id))
        return b"synthetic envelope"
    controller = SimpleNamespace(layout=layout, controller_state_root=root,
        transport=SimpleNamespace(get_forward_reinstall_permit=fetch),
        _fresh_active=lambda _: ("token", None if case == "inactive" else {"state":"activating"}),
        _deployment_state=lambda d:d["state"])
    snapshot = SimpleNamespace(deployment_id=deployment_id, target_release_id=CURRENT)
    args = UpdateController._forward_reinstall_activation_args(controller, snapshot, state)
    if case in {"wrong_resume", "inactive"}:
        with pytest.raises(UpdateControllerError):
            with args:
                pytest.fail("Unsafe handoff")
        assert not calls
        return
    if case in {"ordinary", "resume"}:
        with args as result:
            assert result == {}
        assert not calls
        return
    def consume():
        with args as result:
            path = result["forward_reinstall_permit_file"]
            assert path.is_absolute() and path.read_bytes() == b"synthetic envelope"
            assert path.stat().st_mode & 0o077 == 0
            assert path.parent.stat().st_mode & 0o077 == 0
            assert root.stat().st_mode & 0o077 == 0
            if case == "exception":
                raise RuntimeError("interrupted activation")
    if case == "exception":
        with pytest.raises(RuntimeError, match="interrupted activation"):
            consume()
    else:
        consume()
    assert calls == [("token", deployment_id)]
    assert not list((root/"handoff").iterdir())



def test_reinstall_order_is_hard_closed(monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(central, "REINSTALL_PROTOCOL_RELEASED", False)
    with pytest.raises(central.managed.ManagedRolloutDenied, match="not released"):
        central.review_order(None, None, None, None)
    with pytest.raises(central.managed.ManagedRolloutDenied, match="not released"):
        central.issue_for_deployment(None, client_id=1, credential_id="x", deployment_id="y")


@pytest.mark.parametrize("case", ["first", "retry", "wrong_client", "wrong_state", "wrong_credential",
    "wrong_activation", "no_order", "changed_closure", "missing_issuance"])
def test_central_exact_reinstall_issuance_is_bound_and_retryable(tmp_path, monkeypatch, case):
    from types import SimpleNamespace
    from service1 import clientflow_deployments as deployments, system_control
    layout, _, original, _ = setup(tmp_path, monkeypatch)
    value = payload(original)
    trust = local.verifier._trust(layout, CURRENT)
    monkeypatch.setattr(central, "REINSTALL_PROTOCOL_RELEASED", True)
    monkeypatch.setenv("CLIENTFLOW_SIGNED_ROLLBACK_ENABLED", "false")
    monkeypatch.setenv("CLIENTFLOW_MANAGED_ROLLBACK_SIGNING_ENABLED", "true")
    source = {"target_release_id": PREVIOUS, "target_release_sequence":1239, "target_version":"old"}
    target = {"target_release_id": CURRENT, "target_release_sequence":1241, "target_version":"new",
        "bundle_sha256":value["bundle_sha256"], "release_approval_reference":APPROVAL}
    policy = SimpleNamespace(source=source, target=target)
    binding = {key:value[key] for key in ("rollback_operation_id", "rollback_closure_sha256",
        "highest_release_sequence", "manifest_sha256", "source_tree_sha256", "update_credential_id")}
    binding["original_deployment_id"] = str(uuid.uuid4())
    row = SimpleNamespace(id=value["deployment_id"], client_id=value["client_id"],
        state="staged" if case == "wrong_state" else "activating", completed_at=None,
        allow_downgrade=False, requested_by_user_id=1)
    cid, cred = row.client_id, value["update_credential_id"]
    order = SimpleNamespace(credential_id=None, payload={central.ORDER_FIELD:binding})
    start = SimpleNamespace(credential_id=cred if case != "wrong_activation" else str(uuid.uuid4()),
        payload={"previous_state":"staged"})
    issued = []
    def events(_session, _id, event_type):
        return {"managed_forward_authorized":[] if case == "no_order" else [order],
            "activation_started":[start], central.ISSUANCE_EVENT:issued}[event_type]
    def append(_session, **kwargs):
        assert kwargs["deployment_id"] == row.id
        assert kwargs["event_type"] == central.ISSUANCE_EVENT
        issued.append(SimpleNamespace(credential_id=kwargs["credential_id"], payload=kwargs["payload"]))
    session = SimpleNamespace(refresh=lambda _:None, flush=lambda:None, get=lambda *_:SimpleNamespace(id=cid))
    monkeypatch.setattr(system_control, "lock_system_client", lambda *_:None)
    monkeypatch.setattr(deployments, "deployment_for_update", lambda *_:row)
    monkeypatch.setattr(deployments, "append_event", append)
    monkeypatch.setattr(central.managed, "_events", events)
    monkeypatch.setattr(central.managed, "historical_order_policy", lambda *_:policy)
    monkeypatch.setattr(central.managed, "policy_for_source", lambda *_:policy)
    for name in ("require_order_evidence", "require_access", "require_credential", "require_scope_binding"):
        monkeypatch.setattr(central.managed, name, lambda *_:None)
    evidence = dict(binding)
    if case == "changed_closure":
        evidence["rollback_closure_sha256"] = "f"*64
    monkeypatch.setattr(central.managed, "require_source_evidence", lambda *a, **k:evidence)
    monkeypatch.setattr(central, "_trusted_signer", lambda *_:trust)
    from service1 import clientflow_release_security_policy
    monkeypatch.setattr(clientflow_release_security_policy, "read_release_security_policy",
        lambda:{"revision":1,"minimum_safe_release_sequence":1239})
    clock = [value["issued_at"]]
    monkeypatch.setattr(central.time, "time", lambda:clock[0])
    args = {"client_id":cid+1 if case == "wrong_client" else cid,
            "credential_id":str(uuid.uuid4()) if case == "wrong_credential" else cred,
            "deployment_id":row.id}
    if case == "missing_issuance":
        with pytest.raises(central.managed.ManagedRolloutDenied, match="issuance receipt"):
            central.require_issued(session, row, cred)
        return
    if case not in {"first", "retry"}:
        with pytest.raises(central.managed.ManagedRolloutDenied):
            central.issue_for_deployment(session, **args)
        assert not issued
        return
    result = central.issue_for_deployment(session, **args)
    first, _ = parse_envelope(result["envelope"].encode("ascii"))
    assert first["deployment_id"] == row.id and first["rollback_operation_id"] == binding["rollback_operation_id"]
    assert first["expires_at"] == clock[0]+300 and len(issued) == 1
    central.require_issued(session, row, cred)
    if case == "retry":
        clock[0] += 301
        result = central.issue_for_deployment(session, **args)
        second, _ = parse_envelope(result["envelope"].encode("ascii"))
        assert second["issued_at"] == clock[0] and len(issued) == 1
        assert {k:v for k,v in first.items() if k not in {"issued_at","not_before","expires_at"}} == {
            k:v for k,v in second.items() if k not in {"issued_at","not_before","expires_at"}}


def test_machine_signing_scope_rejects_other_client_and_other_pair(monkeypatch):
    from service1 import clientflow_machine_install as install
    from service1 import clientflow_machine_rollback as machine
    monkeypatch.setenv(install.PROOF_ENV,install.PLAN)
    monkeypatch.setenv("DATABASE_URL",install.DB_URL)
    monkeypatch.setenv("CLIENTFLOW_SIGNED_ROLLBACK_ENABLED","false")
    monkeypatch.setenv("CLIENTFLOW_MANAGED_ROLLBACK_SIGNING_ENABLED","false")
    value = {"client_id":install.CLIENT_ID,"from_release_id":install.SOURCE_ID,
        "from_sequence":1255,"to_release_id":install.TARGET_ID,"to_sequence":1256,
        "bundle_sha256":machine.SOURCE_SHA}
    signing._require_machine_payload(value,reinstall=True)
    for delta in ({"client_id":4},{"to_sequence":1257},{"bundle_sha256":"a"*64},
                  {"from_release_id":install.TARGET_ID}):
        with pytest.raises(signing.RollbackSigningUnavailable):
            signing._require_machine_payload({**value,**delta},reinstall=True)
    with pytest.raises(signing.RollbackSigningUnavailable):
        signing._require_machine_payload(value)
    monkeypatch.delenv(install.PROOF_ENV)
    with pytest.raises(signing.RollbackSigningUnavailable):
        signing._require_machine_payload(value,reinstall=True)


def test_machine_early_reinstall_gate_is_not_generic_authority(monkeypatch):
    from service1 import clientflow_machine_install as install
    from service1 import clientflow_machine_rollback as machine
    from service1 import system_control
    monkeypatch.setattr(central,"REINSTALL_PROTOCOL_RELEASED",False)
    monkeypatch.setenv(install.PROOF_ENV,install.PLAN)
    monkeypatch.setenv("DATABASE_URL",install.DB_URL)
    monkeypatch.setenv("CLIENTFLOW_SIGNED_ROLLBACK_ENABLED","false")
    monkeypatch.setenv("CLIENTFLOW_MANAGED_ROLLBACK_SIGNING_ENABLED","false")
    assert machine.client_protocol_enabled(3)
    assert not machine.client_protocol_enabled(4)
    assert not machine.client_protocol_enabled(True)
    monkeypatch.setattr(system_control,"lock_system_client",lambda *a:pytest.fail("wrong client reached DB"))
    for cid in (4,True):
        with pytest.raises(central.managed.ManagedRolloutDenied,match="not released"):
            central.issue_for_deployment(None,client_id=cid,credential_id="unused",deployment_id="unused")
    monkeypatch.delenv(install.PROOF_ENV)
    with pytest.raises(central.managed.ManagedRolloutDenied,match="not released"):
        central.issue_for_deployment(None,client_id=3,credential_id="unused",deployment_id="unused")
