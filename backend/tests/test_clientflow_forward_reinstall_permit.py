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
    "missing_closure","wrong_closure","replaced_closure","untrusted_closure"])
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
    (source/"rollback-trust.json").write_text(json.dumps(trust))
    monkeypatch.setattr(central,"REINSTALL_PROTOCOL_RELEASED",True)
    monkeypatch.setenv("CLIENTFLOW_SIGNED_ROLLBACK_ENABLED","false")
    monkeypatch.setenv("CLIENTFLOW_MANAGED_ROLLBACK_SIGNING_ENABLED","true")
    if case=="expired":
        value.update(issued_at=10,not_before=10,expires_at=20)
    raw = central.sign_reinstall_envelope(value,trust=trust)
    if case=="tampered":
        outer=json.loads(raw);outer["payload"]["rollback_closure_sha256"]="f"*64
        raw=canonical_bytes(outer)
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
    (source/"rollback-trust.json").write_text(json.dumps(trust))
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
