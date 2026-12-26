"""Offline signed one-shot rollback proof against root transaction (synthetic only)."""
from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
import sys
import time
import uuid

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PrivateFormat, PublicFormat, NoEncryption

ROOT = Path(__file__).resolve().parents[2]
for folder in (ROOT / "client/release/lib", ROOT / "backend", ROOT / "backend/tests"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

from clientflow_release import transaction
from clientflow_release_format.rollback_permit import (
    PURPOSE, RollbackPermitError, b64_encode, canonical_bytes, reason_hash, strict_load,
)
from service1.clientflow_rollback_signing import sign_permit
from test_clientflow_manual_rollback_1241 import CURRENT, PREVIOUS, APPROVAL, prepare

REASON = "Approved pilot rollback for security-contract test"
SHA = "a" * 64


def setup(tmp_path, monkeypatch):
    layout, calls = prepare(tmp_path, monkeypatch)
    monkeypatch.setattr(transaction, "_canonical_activation_approval",
                        lambda _layout, state, target, *, expected_approval_reference: APPROVAL)
    source = layout.releases / CURRENT / "release"
    source.mkdir()
    private = Ed25519PrivateKey.generate()
    pub = private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    der = private.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
    key_id = hashlib.sha256(der).hexdigest()[:32]
    (source / "rollback-trust.json").write_text(json.dumps({
        "schema_version": 1, "enabled": True,
        "keys": [{"key_id": key_id, "public_key_b64": b64_encode(pub),
                  "min_policy_revision": 1, "minimum_safe_release_sequence": 1239}],
    }))
    identity = layout.path("/etc/clientflow/update/credential.json")
    identity.parent.mkdir(parents=True)
    credential_id = str(uuid.uuid4())
    identity.write_text(json.dumps({"client_id": 1, "credential_id": credential_id}))
    identity.chmod(0o600)
    state = transaction.load_state(layout)
    state["installed"][PREVIOUS]["bundle_sha256"] = SHA
    state["installed"][CURRENT]["bundle_sha256"] = "b" * 64
    transaction.save_state(layout, state)
    private_pem = private.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
    monkeypatch.setenv("CLIENTFLOW_SIGNED_ROLLBACK_ENABLED", "true")
    monkeypatch.setenv("CLIENTFLOW_ROLLBACK_SIGNING_KEY_PEM_B64", base64.b64encode(private_pem).decode("ascii"))
    now = int(time.time())
    payload = {
        "schema_version": 1, "purpose": PURPOSE, "algorithm": "Ed25519", "issuer_key_id": key_id,
        "permit_id": str(uuid.uuid4()), "client_id": 1, "update_credential_id": credential_id,
        "from_release_id": CURRENT, "from_sequence": 1241,
        "to_release_id": PREVIOUS, "to_sequence": 1239,
        "release_approval_reference": APPROVAL, "bundle_sha256": SHA,
        "reason_sha256": reason_hash(REASON), "policy_revision": 1,
        "minimum_safe_release_sequence": 1239,
        "issued_at": now, "not_before": now, "expires_at": now + 180,
    }
    token = layout.path("/var/lib/clientflow/release/approved-permit.json")
    def sign(fields=None):
        signed, actual_kid = sign_permit(payload if fields is None else fields)
        assert actual_kid == key_id
        token.write_text(signed)
        token.chmod(0o600)
        return token
    return layout, calls, payload, sign


def test_signature_and_once_only_flow(tmp_path, monkeypatch):
    layout, calls, payload, sign = setup(tmp_path, monkeypatch)
    token = sign()
    result = transaction.rollback_release(release_id=PREVIOUS, expected_release_approval_reference=APPROVAL,
                                          reason=REASON, permit_file=token, layout=layout)
    assert result["rollback_permit_id"] == payload["permit_id"]
    state = transaction.load_state(layout)
    assert state["used_rollback_permits"] == {payload["permit_id"]: PREVIOUS}
    assert state["activation_intent"] is None
    assert state["history"][-1]["permit_id"] == payload["permit_id"]
    assert calls.index("health:" + PREVIOUS) < calls.index("_enable_target")
    # Simulate a later valid forward reactivation: old permit cannot repeat.
    state["active_release_id"] = CURRENT
    state["previous_release_id"] = PREVIOUS
    transaction.save_state(layout, state)
    layout.active.unlink()
    layout.active.symlink_to("releases/" + CURRENT)
    with pytest.raises(transaction.TransactionError, match="brugt"):
        transaction.rollback_release(release_id=PREVIOUS, expected_release_approval_reference=APPROVAL,
                                     reason=REASON, permit_file=token, layout=layout)


@pytest.mark.parametrize("change", [
    "none", "wrong_client", "wrong_credential", "wrong_source", "wrong_target", "wrong_hash",
    "wrong_reason", "policy_floor", "policy_revision", "expired", "not_before", "bad_signature", "unknown_kid",
])
def test_invalid_permit_rejected_before_mutation(tmp_path, monkeypatch, change):
    layout, calls, original, sign = setup(tmp_path, monkeypatch)
    token = None
    if change == "none":
        pass
    elif change == "bad_signature":
        token = sign()
        obj = json.loads(token.read_text())
        obj["signature_b64"] = b64_encode(b"A" * 64)
        token.write_bytes(canonical_bytes(obj))
    elif change == "unknown_kid":
        token = sign()
        # Instead change the trusted key list, preserving signed token.
        trust = layout.releases / CURRENT / "release/rollback-trust.json"
        obj = json.loads(trust.read_text())
        obj["keys"][0]["key_id"] = "0" * 32
        trust.write_text(json.dumps(obj))
    elif change in {"policy_floor", "policy_revision"}:
        token = sign()
        trust = layout.releases / CURRENT / "release/rollback-trust.json"
        obj = json.loads(trust.read_text())
        obj["keys"][0]["minimum_safe_release_sequence" if change == "policy_floor" else "min_policy_revision"] = 1240 if change == "policy_floor" else 2
        trust.write_text(json.dumps(obj))
    else:
        changed = dict(original)
        if change == "wrong_client": changed["client_id"] = 999
        if change == "wrong_credential": changed["update_credential_id"] = str(uuid.uuid4())
        if change == "wrong_source": changed["from_release_id"] = "clientflow-1.3.39-seq-1241"
        if change == "wrong_target": changed["to_release_id"] = "clientflow-1.3.37-seq-1239"
        if change == "wrong_hash": changed["bundle_sha256"] = "b" * 64
        if change == "wrong_reason": changed["reason_sha256"] = "c" * 64
        if change == "expired":
            changed["issued_at"] = original["issued_at"] - 400
            changed["not_before"] = changed["issued_at"]
            changed["expires_at"] = changed["issued_at"] + 180
        if change == "not_before":
            changed["issued_at"] = original["issued_at"] + 10
            changed["not_before"] = changed["issued_at"]
            changed["expires_at"] = changed["issued_at"] + 180
        token = sign(changed)
    with pytest.raises((transaction.TransactionError, RollbackPermitError, ValueError)):
        transaction.rollback_release(release_id=PREVIOUS, expected_release_approval_reference=APPROVAL,
                                     reason=REASON, permit_file=token, layout=layout)
    assert calls == []
    assert transaction.load_state(layout)["active_release_id"] == CURRENT
    assert transaction.load_state(layout)["history"] == []


def test_resume_existing_committed_signed_intent_when_expired(tmp_path, monkeypatch):
    layout, calls, payload, sign = setup(tmp_path, monkeypatch)
    token = sign()
    state = transaction.load_state(layout)
    state["used_rollback_permits"] = {payload["permit_id"]: PREVIOUS}
    state["activation_intent"] = {
        "release_id": PREVIOUS, "previous_release_id": CURRENT,
        "release_approval_reference": APPROVAL,
        "manual_rollback_permit_id": payload["permit_id"],
    }
    state["history"] = [
        {"event": "manual_rollback_requested", "from_release_id": CURRENT, "to_release_id": PREVIOUS,
         "release_approval_reference": APPROVAL, "reason": REASON, "permit_id": payload["permit_id"]},
        {"event": "activation_intent_committed", "release_id": PREVIOUS,
         "previous_release_id": CURRENT, "release_approval_reference": APPROVAL},
    ]
    transaction.save_state(layout, state)
    from clientflow_release import rollback_verifier
    monkeypatch.setattr(rollback_verifier, "_time_verified", lambda _: (_ for _ in ()).throw(AssertionError("resume should not re-read clock")))
    result = transaction.rollback_release(release_id=PREVIOUS, expected_release_approval_reference=APPROVAL,
                                          reason=REASON, permit_file=token, layout=layout)
    assert result["rollback_permit_id"] == payload["permit_id"]
    assert transaction.load_state(layout)["activation_intent"] is None


def test_strict_json_rejects_duplicate_and_noncanonical():
    with pytest.raises(RollbackPermitError): strict_load(b'{"a":1,"a":2}')
    with pytest.raises(RollbackPermitError): strict_load(b'{"a": 1}')
    with pytest.raises(RollbackPermitError): strict_load(b'{"x":NaN}')


def test_signed_resume_after_symlink_switch_uses_pinned_source_trust(tmp_path, monkeypatch):
    layout, calls, payload, sign = setup(tmp_path, monkeypatch)
    token = sign()
    state = transaction.load_state(layout)
    state["used_rollback_permits"] = {payload["permit_id"]: PREVIOUS}
    state["activation_intent"] = {
        "release_id": PREVIOUS, "previous_release_id": CURRENT,
        "release_approval_reference": APPROVAL, "manual_rollback_permit_id": payload["permit_id"],
    }
    state["history"] = [
        {"event": "manual_rollback_requested", "from_release_id": CURRENT, "to_release_id": PREVIOUS,
         "release_approval_reference": APPROVAL, "reason": REASON, "permit_id": payload["permit_id"]},
        {"event": "activation_intent_committed", "release_id": PREVIOUS,
         "previous_release_id": CURRENT, "release_approval_reference": APPROVAL},
    ]
    transaction.save_state(layout, state)
    layout.active.unlink()
    layout.active.symlink_to("releases/" + PREVIOUS)
    result = transaction.rollback_release(
        release_id=PREVIOUS, expected_release_approval_reference=APPROVAL,
        reason=REASON, permit_file=token, layout=layout,
    )
    assert result["rollback_permit_id"] == payload["permit_id"]
    assert transaction.load_state(layout)["active_release_id"] == PREVIOUS


def test_uncommitted_signed_request_resumes_without_double_audit(tmp_path, monkeypatch):
    layout, calls, payload, sign = setup(tmp_path, monkeypatch)
    token = sign()
    state = transaction.load_state(layout)
    state["used_rollback_permits"] = {payload["permit_id"]: PREVIOUS}
    state["history"] = [{
        "event": "manual_rollback_requested", "permit_id": payload["permit_id"],
        "from_release_id": CURRENT, "to_release_id": PREVIOUS,
        "release_approval_reference": APPROVAL, "reason": REASON,
    }]
    transaction.save_state(layout, state)
    result = transaction.rollback_release(
        release_id=PREVIOUS, expected_release_approval_reference=APPROVAL,
        reason=REASON, permit_file=token, layout=layout,
    )
    assert result["rollback_permit_id"] == payload["permit_id"]
    requests = [v for v in transaction.load_state(layout)["history"]
                if v.get("event") == "manual_rollback_requested"]
    assert len(requests) == 1


def test_missing_or_disabled_trust_preserves_legacy_release_behavior(tmp_path, monkeypatch):
    layout, calls = prepare(tmp_path, monkeypatch)
    result = transaction.rollback_release(
        release_id=PREVIOUS, expected_release_approval_reference=APPROVAL,
        reason=REASON, layout=layout,
    )
    assert result["status"] == "active"
    assert "rollback_permit_id" not in result


def test_completed_rollback_can_be_reported_with_same_deterministic_event(tmp_path, monkeypatch):
    layout, _, payload, sign = setup(tmp_path, monkeypatch)
    from clientflow_release.rollback_reporter import report_completed_rollback
    transaction.rollback_release(
        release_id=PREVIOUS, expected_release_approval_reference=APPROVAL,
        reason=REASON, permit_file=sign(), layout=layout,
    )
    observed = []
    class Transport:
        def issue_access_token(self):
            return "synthetic-authenticated-token"
        def _json_request(self, **kwargs):
            observed.append(kwargs)
            return {"status": "succeeded", "replayed": len(observed) > 1}
    transport = Transport()
    report_completed_rollback(payload["permit_id"], layout=layout, transport=transport)
    report_completed_rollback(payload["permit_id"], layout=layout, transport=transport)
    assert len(observed) == 2
    assert observed[0]["payload"]["event_id"] == observed[1]["payload"]["event_id"]
    assert observed[0]["path"].endswith(payload["permit_id"] + "/events")
    assert observed[0]["payload"]["outcome"] == "succeeded"


def test_unfinished_rollback_cannot_report_success(tmp_path, monkeypatch):
    layout, _, payload, sign = setup(tmp_path, monkeypatch)
    from clientflow_release.rollback_reporter import report_completed_rollback
    with pytest.raises(transaction.TransactionError, match="afsluttet"):
        report_completed_rollback(payload["permit_id"], layout=layout, transport=object())


@pytest.mark.parametrize("trust_mode", ["missing", "disabled"])
def test_new_source_never_falls_back_to_unsigned_rollback(tmp_path, monkeypatch, trust_mode):
    """A 1242+ source must not silently take the historical unsigned path."""
    from clientflow_release import rollback_verifier
    from clientflow_release_format.rollback_permit import SIGNED_ROLLBACK_MIN_SOURCE_SEQUENCE

    layout, calls = prepare(tmp_path, monkeypatch)
    future = f"clientflow-1.3.41-seq-{SIGNED_ROLLBACK_MIN_SOURCE_SEQUENCE}"
    old_source = layout.releases / CURRENT
    new_source = layout.releases / future
    old_source.rename(new_source)
    manifest = new_source / "release-manifest.json"
    document = json.loads(manifest.read_text())
    document["release_id"] = future
    manifest.write_text(json.dumps(document))
    trust = new_source / "release/rollback-trust.json"
    if trust_mode == "disabled":
        trust.parent.mkdir()
        trust.write_text(json.dumps({"schema_version": 1, "enabled": False, "keys": []}))

    state = transaction.load_state(layout)
    state["installed"][future] = state["installed"].pop(CURRENT)
    state["installed"][future]["release_sequence"] = SIGNED_ROLLBACK_MIN_SOURCE_SEQUENCE
    state["active_release_id"] = future
    state["highest_release_sequence"] = SIGNED_ROLLBACK_MIN_SOURCE_SEQUENCE
    transaction.save_state(layout, state)
    layout.active.unlink()
    layout.active.symlink_to("releases/" + future)

    with pytest.raises(transaction.TransactionError, match="gyldig central tilladelse"):
        transaction.rollback_release(
            release_id=PREVIOUS, expected_release_approval_reference=APPROVAL,
            reason=REASON, layout=layout,
        )
    assert calls == []
    assert transaction.load_state(layout)["active_release_id"] == future
    with pytest.raises(RollbackPermitError, match="rollback-trust"):
        rollback_verifier._trust(layout, future)


def test_historical_source_preserves_unsigned_rollback_contract(tmp_path, monkeypatch):
    layout, calls = prepare(tmp_path, monkeypatch)
    result = transaction.rollback_release(
        release_id=PREVIOUS, expected_release_approval_reference=APPROVAL,
        reason=REASON, layout=layout,
    )
    assert result["status"] == "active"
    assert "rollback_permit_id" not in result
    assert calls



def test_managed_signed_transaction_keeps_exact_installation_claim(tmp_path,monkeypatch):
    from clientflow_release import install_coordinator, managed_rollback_preparation as prep
    layout,calls,payload,sign=setup(tmp_path,monkeypatch)
    token=sign()
    operation_id=payload["permit_id"]
    coordination_id=transaction._manual_rollback_coordination_id(permit_id=operation_id,
        active=CURRENT,target=PREVIOUS,approval=APPROVAL,reason=REASON)
    operation={"request":{"operation_id":operation_id,"coordination_id":coordination_id,
               "source":{"target_release_id":CURRENT},"target":{"target_release_id":PREVIOUS,
               "release_approval_reference":APPROVAL}}}
    prep.journal_path(layout).write_text(json.dumps({"operation":operation}))
    prep.journal_path(layout).chmod(0o600)
    root=prep._root(layout)
    install_coordinator.claim(owner="update_clientflow",operation_id=coordination_id,root=root)
    with pytest.raises(transaction.TransactionError,match="Managed rollback"):
        transaction.rollback_release(release_id=PREVIOUS,expected_release_approval_reference=APPROVAL,
            reason=REASON,permit_file=token,layout=layout)
    result=transaction.rollback_release(release_id=PREVIOUS,expected_release_approval_reference=APPROVAL,
        reason=REASON,permit_file=token,layout=layout,managed_operation_id=operation_id)
    assert result["rollback_permit_id"]==operation_id
    assert transaction.load_state(layout)["rollback_reports"][operation_id]["outcome"]=="succeeded"
    assert install_coordinator.snapshot(root=root)==prep._binding(operation)
    assert "health:"+PREVIOUS in calls



@pytest.mark.parametrize("interrupt",[None,"grant_durable","before_activation","activation_returned",
                                      "result_durable","result_ack_durable","lost_result_response"])
@pytest.mark.parametrize("outcome", ["succeeded", "failed"])
def test_managed_executor_restarts_without_repeating_activation(tmp_path,monkeypatch,interrupt,outcome):
    from copy import deepcopy
    from types import SimpleNamespace
    from clientflow_release import install_coordinator,managed_rollback_preparation as prep
    from clientflow_release import managed_rollback_execution as executor, managed_rollback_closure as close
    from clientflow_release.local_retention import _digest
    from clientflow_release.updater_transport import UpdaterHTTPError
    layout,calls,payload,sign=setup(tmp_path,monkeypatch)
    monkeypatch.delenv(close.AUTO_FLAG, raising=False)
    active = PREVIOUS if outcome == "succeeded" else CURRENT
    previous = CURRENT if outcome == "succeeded" else None
    if outcome == "failed":
        original_health = transaction._health_check
        def fail_target(layout_arg, release_id, *, timeout):
            original_health(layout_arg, release_id, timeout=timeout)
            if release_id == PREVIOUS:
                raise transaction.TransactionError("Synthetic target health failure")
        monkeypatch.setattr(transaction, "_health_check", fail_target)
    envelope=sign().read_text()
    opid=payload["permit_id"]
    doc={"schema_version":1,"operation_id":opid,"client_id":payload["client_id"],
         "credential_id":payload["update_credential_id"],"rollback_authorized":False,
         "coordination_id":transaction._manual_rollback_coordination_id(permit_id=opid,
             active=CURRENT,target=PREVIOUS,approval=APPROVAL,reason=REASON),
         "source":{"target_release_id":CURRENT,"target_release_sequence":1241},
         "target":{"target_release_id":PREVIOUS,"target_release_sequence":1239,
                   "release_approval_reference":APPROVAL,"bundle_sha256":SHA}}
    data={"operation":{"request":doc,"request_sha256":_digest(doc)},
          "inventory":{},"state_sha256":"a"*64,"cancellation":None}
    prep._save(layout,data)
    with transaction.TransactionLock(layout):
        pass
    root=prep._root(layout)
    install_coordinator.claim(owner="update_clientflow",operation_id=doc["coordination_id"],root=root)
    config=SimpleNamespace(client_id=doc["client_id"],credential_id=doc["credential_id"])
    # The signed transaction and coordinator are real. Artifact and host
    # filesystem evidence have their own tests; the packages here are minimal.
    pair=[{"release_id":rid,"manifest_sha256":"a"*64,"source_tree_sha256":"b"*64,
           "prepared_runtime_sha256":"c"*64} for rid in sorted([CURRENT,PREVIOUS])]
    monkeypatch.setattr(executor,"_pair",lambda *args:deepcopy(pair))
    status={"proof_sha256":"d"*64,"execution":{"state":"approved","approval_sha256":"e"*64,"delivery_enabled":True}}
    class Central:
        denied=False
        result=None
        lost=False
        grants=0
        cleanup_grant=None
        closure_ack=None
        before_cleanup=None
        def issue_access_token(self):
            if self.denied:
                raise UpdaterHTTPError(401,"revoked")
            return "fixture"
        def _json_request(self,*,method,path,access_token,payload):
            assert method=="POST" and access_token=="fixture"
            if path==executor.PATH+"/grant":
                self.grants+=1
                assert payload["verified_pair"]==pair
                return {**{k:payload[k] for k in ("operation_id","request_sha256","proof_sha256","approval_sha256")},
                        "mode":"managed_rollback_execution_grant","rollback_authorized":True,
                        "evidence_sha256":_digest({"pair":pair,"stable_dispatcher_verified":True}),
                        "envelope_sha256":hashlib.sha256(envelope.encode("ascii")).hexdigest(),
                        "signed_envelope":envelope,"reason":REASON}
            if path==close.PATH+"/cleanup":
                assert self.result is not None
                assert install_coordinator.snapshot(root=root)==prep._binding(data["operation"])
                local=transaction.load_state(layout)
                assert local["rollback_reports"][opid]==self.result["receipt"]
                assert _digest(local)==self.result["state_sha256"]
                cleaned=deepcopy(local)
                del cleaned["rollback_reports"][opid]
                assert payload=={
                    "operation_id":opid,
                    "request_sha256":data["operation"]["request_sha256"],
                    "result_sha256":_digest(self.result),
                    "cleanup_state_sha256":_digest(cleaned),
                }
                self.before_cleanup=deepcopy(local)
                grant={**payload,"local_cleanup_authorized":True}
                response={"grant":grant,"grant_sha256":_digest(grant)}
                assert self.cleanup_grant is None or self.cleanup_grant==response
                self.cleanup_grant=response
                return deepcopy(response)
            if path==close.PATH+"/close":
                assert self.cleanup_grant is not None
                assert install_coordinator.snapshot(root=root) is None
                local=transaction.load_state(layout)
                cleaned=deepcopy(self.before_cleanup)
                del cleaned["rollback_reports"][opid]
                assert local==cleaned
                grant=self.cleanup_grant["grant"]
                assert payload=={**{k:v for k,v in grant.items() if k!="local_cleanup_authorized"},
                    "grant_sha256":self.cleanup_grant["grant_sha256"],"local_claim_released":True}
                body={**payload,"installation":{
                    "snapshot":doc["target"] if outcome=="succeeded" else doc["source"],
                    "highest_release_sequence":1241,"previous_release_id":previous},
                    "closure_authorized":True}
                response={"closure":body,"closure_sha256":_digest(body)}
                assert self.closure_ack is None or self.closure_ack==response
                self.closure_ack=response
                return deepcopy(response)
            assert path==executor.PATH+"/reconcile"
            assert payload["receipt"]["outcome"]==outcome and payload["active_release_id"]==active
            assert payload["previous_release_id"]==previous
            assert self.result is None or self.result==payload
            self.result=deepcopy(payload)
            if interrupt=="lost_result_response" and not self.lost:
                self.lost=True
                raise InterruptedError("lost result response")
            return {"state":"result_recorded","result_sha256":_digest(payload),"closure_authorized":False}
    central=Central()
    def checkpoint(stage):
        if stage==interrupt:
            raise InterruptedError(stage)
    if interrupt is not None:
        with pytest.raises(InterruptedError):
            executor.run_once(central,config,layout=layout,data=data,status=status,checkpoint=checkpoint)
        assert executor.has_pending(layout)
        assert install_coordinator.snapshot(root=root)==prep._binding(data["operation"])
        if interrupt in {"grant_durable","before_activation"}:
            central.denied=True
            with pytest.raises(UpdaterHTTPError):
                executor.run_once(central,config,layout=layout,data=data,status=status)
            assert transaction.load_state(layout)["active_release_id"]==CURRENT
            assert not calls
            central.denied=False
    result=executor.run_once(central,config,layout=layout,data=data,status=status)
    assert result=={"status":"rollback_closed","operation_id":opid,"closure_authorized":True}
    assert calls.count("switch:"+PREVIOUS)==1 and calls.count("health:"+PREVIOUS)==1
    assert calls.count("health:"+CURRENT)==(1 if outcome=="failed" else 0)
    final=transaction.load_state(layout)
    assert final["highest_release_sequence"]==1241
    assert final["active_release_id"]==active and final["previous_release_id"]==previous
    assert final["activation_intent"] is None
    assert final["used_rollback_permits"][opid]==PREVIOUS
    assert opid not in final["rollback_reports"]
    assert central.result is not None and central.closure_ack is not None
    assert final["history"]==central.before_cleanup["history"]
    assert not prep.has_pending(layout) and not executor.has_pending(layout)
    assert not close.has_pending(layout,data)
    assert install_coordinator.snapshot(root=root) is None
    assert not (layout.state_root/"managed-rollback-permit.json").exists()
    # With no preparation left the canonical observer has no transaction to resume.
    assert prep.run_once(central,config,layout=layout,start=False) is None
    assert calls.count("switch:"+PREVIOUS)==1



@pytest.mark.parametrize("interrupt",[None,"cleanup_journal_durable","cleanup_grant_durable",
    "cleanup_state_durable","cleanup_claim_released","cleanup_ack_durable","cleanup_auxiliary_removed",
    "lost_closure_response"])
def test_managed_cleanup_restart_keeps_consumed_permit(tmp_path,monkeypatch,interrupt):
    from copy import deepcopy
    from types import SimpleNamespace
    from clientflow_release import install_coordinator,managed_rollback_preparation as prep
    from clientflow_release import managed_rollback_closure as close,managed_rollback_execution as executor
    from clientflow_release.local_retention import _digest
    layout,calls,payload,sign=setup(tmp_path,monkeypatch)
    token=sign()
    opid=payload["permit_id"]
    doc={"schema_version":1,"operation_id":opid,"client_id":payload["client_id"],
         "credential_id":payload["update_credential_id"],"rollback_authorized":False,
         "coordination_id":transaction._manual_rollback_coordination_id(permit_id=opid,
             active=CURRENT,target=PREVIOUS,approval=APPROVAL,reason=REASON),
         "source":{"target_release_id":CURRENT},"target":{"target_release_id":PREVIOUS,
             "release_approval_reference":APPROVAL}}
    data={"operation":{"request":doc,"request_sha256":_digest(doc)},
          "inventory":{},"state_sha256":"a"*64,"cancellation":None}
    prep._save(layout,data)
    root=prep._root(layout)
    install_coordinator.claim(owner="update_clientflow",operation_id=doc["coordination_id"],root=root)
    transaction.rollback_release(release_id=PREVIOUS,expected_release_approval_reference=APPROVAL,
        reason=REASON,permit_file=token,layout=layout,managed_operation_id=opid)
    state=transaction.load_state(layout)
    result={"operation_id":opid,"request_sha256":data["operation"]["request_sha256"],
        "active_release_id":PREVIOUS,"previous_release_id":CURRENT,"highest_release_sequence":1241,
        "state_sha256":_digest(state),"receipt":state["rollback_reports"][opid]}
    execution={"result":result,"ack":{"state":"result_recorded","result_sha256":_digest(result),"closure_authorized":False}}
    executor.journal_path(layout).write_text("{}")
    executor.journal_path(layout).chmod(0o600)
    config=SimpleNamespace(client_id=doc["client_id"],credential_id=doc["credential_id"])
    class Central:
        grant=None
        ack=None
        lost=False
        def issue_access_token(self):
            return "fixture"
        def _json_request(self,*,method,path,access_token,payload):
            assert access_token=="fixture" and method=="POST"
            if path==close.PATH+"/cleanup":
                assert install_coordinator.snapshot(root=root)==prep._binding(data["operation"])
                assert transaction.load_state(layout)["rollback_reports"][opid]==result["receipt"]
                g={**payload,"local_cleanup_authorized":True}
                self.grant={"grant":g,"grant_sha256":_digest(g)}
                return deepcopy(self.grant)
            assert path==close.PATH+"/close" and self.grant is not None
            assert install_coordinator.snapshot(root=root) is None
            cleaned=transaction.load_state(layout)
            assert opid not in cleaned["rollback_reports"]
            assert cleaned["used_rollback_permits"][opid]==PREVIOUS
            assert _digest(cleaned)==payload["cleanup_state_sha256"]
            body={**payload,"installation":{"snapshot":doc["target"],"highest_release_sequence":1241,
                "previous_release_id":CURRENT},"closure_authorized":True}
            ack={"closure":body,"closure_sha256":_digest(body)}
            assert self.ack is None or self.ack==ack
            self.ack=ack
            if interrupt=="lost_closure_response" and not self.lost:
                self.lost=True
                raise InterruptedError("lost closure response")
            return deepcopy(ack)
    central=Central()
    def checkpoint(stage):
        if stage==interrupt:
            raise InterruptedError(stage)
    if interrupt is not None:
        with pytest.raises(InterruptedError):
            close.run_once(central,config,layout=layout,data=data,execution=execution,checkpoint=checkpoint)
        assert prep.has_pending(layout)
    closed=close.run_once(central,config,layout=layout,data=data,execution=execution)
    assert closed["status"]=="rollback_closed" and closed["closure_authorized"] is True
    assert not prep.has_pending(layout) and not executor.has_pending(layout) and not close.has_pending(layout,data)
    assert transaction.load_state(layout)["used_rollback_permits"][opid]==PREVIOUS
    assert calls.count("switch:"+PREVIOUS)==1



def test_managed_consumption_and_intent_are_same_durable_checkpoint(tmp_path,monkeypatch):
    from clientflow_release import install_coordinator,managed_rollback_preparation as prep
    from clientflow_release import rollback_verifier
    layout,calls,payload,sign=setup(tmp_path,monkeypatch)
    token=sign()
    opid=payload["permit_id"]
    cid=transaction._manual_rollback_coordination_id(permit_id=opid,active=CURRENT,target=PREVIOUS,
        approval=APPROVAL,reason=REASON)
    operation={"request":{"operation_id":opid,"coordination_id":cid,
        "source":{"target_release_id":CURRENT},"target":{"target_release_id":PREVIOUS,
        "release_approval_reference":APPROVAL}}}
    prep.journal_path(layout).write_text(json.dumps({"operation":operation}))
    prep.journal_path(layout).chmod(0o600)
    install_coordinator.claim(owner="update_clientflow",operation_id=cid,root=prep._root(layout))
    original=transaction._activate_release
    def interrupted(*args,**kwargs):
        durable=transaction.load_state(layout)
        assert durable["used_rollback_permits"][opid]==PREVIOUS
        assert durable["activation_intent"]["manual_rollback_permit_id"]==opid
        assert [x["event"] for x in durable["history"]]==["manual_rollback_requested","activation_intent_committed"]
        raise InterruptedError("before runtime mutation")
    with monkeypatch.context() as fault:
        fault.setattr(transaction,"_activate_release",interrupted)
        with pytest.raises(InterruptedError):
            transaction.rollback_release(release_id=PREVIOUS,expected_release_approval_reference=APPROVAL,
                reason=REASON,permit_file=token,layout=layout,managed_operation_id=opid)
    assert transaction._activate_release is original and not calls
    monkeypatch.setattr(rollback_verifier,"_time_verified",lambda _: (_ for _ in ()).throw(
        AssertionError("durable intent must not require new time window")))
    result=transaction.rollback_release(release_id=PREVIOUS,expected_release_approval_reference=APPROVAL,
        reason=REASON,permit_file=token,layout=layout,managed_operation_id=opid)
    assert result["rollback_permit_id"]==opid and calls.count("switch:"+PREVIOUS)==1
    assert install_coordinator.snapshot(root=prep._root(layout))==prep._binding(operation)


def test_managed_failed_restore_uses_existing_source_recovery_engine(tmp_path,monkeypatch):
    from clientflow_release import install_coordinator,managed_rollback_preparation as prep
    from clientflow_release import managed_rollback_execution as executor
    layout,calls,payload,sign=setup(tmp_path,monkeypatch)
    token=sign()
    opid=payload["permit_id"]
    cid=transaction._manual_rollback_coordination_id(permit_id=opid,active=CURRENT,target=PREVIOUS,
        approval=APPROVAL,reason=REASON)
    operation={"request":{"operation_id":opid,"coordination_id":cid,
        "source":{"target_release_id":CURRENT},"target":{"target_release_id":PREVIOUS,
        "release_approval_reference":APPROVAL}}}
    prep.journal_path(layout).write_text(json.dumps({"operation":operation}))
    prep.journal_path(layout).chmod(0o600)
    root=prep._root(layout)
    install_coordinator.claim(owner="update_clientflow",operation_id=cid,root=root)
    state=transaction.load_state(layout)
    manifest=json.loads((layout.releases/CURRENT/"release-manifest.json").read_text())
    state["installed"][CURRENT]["manifest_sha256"]=transaction._manifest_digest(manifest)
    transaction.save_state(layout,state)
    def failed_health(*args,**kwargs):
        calls.append("failed-health")
        raise transaction.TransactionError("synthetic both health checks fail")
    with monkeypatch.context() as fault:
        fault.setattr(transaction,"_health_check",failed_health)
        with pytest.raises(transaction.TransactionError,match="automatisk rollback fejlede"):
            transaction.rollback_release(release_id=PREVIOUS,expected_release_approval_reference=APPROVAL,
                reason=REASON,permit_file=token,layout=layout,managed_operation_id=opid)
    state=transaction.load_state(layout)
    assert executor._failed_recovery(state,opid)
    receipt=state["rollback_reports"][opid]
    assert receipt["outcome"]=="failed"
    with pytest.raises(transaction.TransactionError,match="Managed recovery"):
        transaction.recover_failed_update(expected_failed_release_id=PREVIOUS,expected_previous_release_id=CURRENT,
            expected_release_approval_reference=APPROVAL,layout=layout)
    # The synthetic fixture lacks full runtime payloads; the separate sealed
    # pair tests exercise that boundary. The original source recovery is real.
    checked=[]
    def verify(layout_arg,state_arg,opid_arg,failed,previous,approval):
        assert (layout_arg,opid_arg,failed,previous,approval)==(layout,opid,PREVIOUS,CURRENT,APPROVAL)
        assert state_arg["rollback_reports"][opid]==receipt
        checked.append(True)
    monkeypatch.setattr(executor,"verify_recovery_source",verify)
    monkeypatch.setattr(transaction,"_validate_prepared_release_tree",lambda path,observed:
        None if path==layout.releases/CURRENT and observed==manifest else
        (_ for _ in ()).throw(AssertionError("wrong synthetic recovery source")))
    result=transaction.recover_failed_update(expected_failed_release_id=PREVIOUS,expected_previous_release_id=CURRENT,
        expected_release_approval_reference=APPROVAL,layout=layout,managed_operation_id=opid)
    state=transaction.load_state(layout)
    assert checked==[True] and result["restored_release_id"]==CURRENT
    assert state["active_release_id"]==CURRENT and state["activation_intent"] is None
    assert state["rollback_reports"][opid]==receipt and state["used_rollback_permits"][opid]==PREVIOUS
    assert install_coordinator.snapshot(root=root)==prep._binding(operation)
    assert calls.count("switch:"+PREVIOUS)==1



@pytest.mark.parametrize("scenario", ["valid", "valid_server", "missing_publication",
                                      "changed_publication", "legacy", "bad_signature", "wrong_target",
                                      "wrong_highwater", "wrong_source_kind", "no_claim", "changed_digest"])
def test_selected_managed_rollback_requires_exact_signed_claim(tmp_path, monkeypatch, scenario):
    from clientflow_release import install_coordinator, managed_rollback_preparation as prep
    from clientflow_release.local_retention import _digest
    layout, calls, payload, sign = setup(tmp_path, monkeypatch)
    # The target is older than the immediate predecessor, not a forward edge.
    intermediate = "clientflow-1.3.39-seq-1240"
    (layout.releases / intermediate).mkdir()
    state = transaction.load_state(layout)
    state["installed"][intermediate] = {"release_sequence": 1240}
    state["previous_release_id"] = intermediate
    transaction.save_state(layout, state)
    opid = payload["permit_id"]
    doc = {"schema_version": 1 if scenario == "legacy" else 2,
           "operation_id": opid, "rollback_authorized": False,
           "installation_source": "server" if scenario == "wrong_source_kind" else "local",
           "highest_release_sequence": 1240 if scenario == "wrong_highwater" else 1241,
           "coordination_id": transaction._manual_rollback_coordination_id(permit_id=opid,
               active=CURRENT, target=PREVIOUS, approval=APPROVAL, reason=REASON),
           "source": {"target_release_id": CURRENT, "target_release_sequence": 1241},
           "target": {"target_release_id": intermediate if scenario == "wrong_target" else PREVIOUS,
                      "target_release_sequence": 1239, "release_approval_reference": APPROVAL}}
    server = scenario in {"valid_server", "missing_publication", "changed_publication"}
    if server:
        from clientflow_release.server_rollback_publication import _snapshot
        record = state["installed"][PREVIOUS]
        record.update(version="1.3.38", bundle_size=1234, release_approval_reference=APPROVAL,
                      manifest_sha256="d"*64, source_commit="e"*40, release_candidate_sha256="f"*64,
                      prepared_runtime_sha256="1"*64)
        doc.update(installation_source="server", target=_snapshot(PREVIOUS, record),
                   inventory_sha256="2"*64, target_manifest_sha256=record["manifest_sha256"],
                   target_source_tree_sha256="3"*64)
        if scenario != "missing_publication":
            state["history"].append(dict(event="server_rollback_prepared", operation_id=opid,
                request_sha256=_digest(doc) if scenario != "changed_publication" else "0"*64,
                release_id=PREVIOUS, prepared_runtime_sha256=record["prepared_runtime_sha256"]))
        transaction.save_state(layout, state)
    operation = {"request": doc, "request_sha256": "0"*64 if scenario == "changed_digest" else _digest(doc)}
    prep._save(layout, {"operation": operation, "cancellation": None})
    root = prep._root(layout)
    if scenario != "no_claim":
        install_coordinator.claim(owner="update_clientflow", operation_id=doc["coordination_id"], root=root)
    token = sign()
    if scenario == "bad_signature":
        envelope = json.loads(token.read_text())
        envelope["signature"] = b64_encode(bytes(64))
        token.write_text(json.dumps(envelope))
    before = transaction.load_state(layout)
    def run():
        return transaction.rollback_release(release_id=PREVIOUS, expected_release_approval_reference=APPROVAL,
            reason=REASON, permit_file=token, layout=layout, managed_operation_id=opid)
    if scenario not in {"valid", "valid_server"}:
        with pytest.raises(transaction.TransactionError):
            run()
        assert transaction.load_state(layout) == before
        assert calls == []
        return
    result = run()
    after = transaction.load_state(layout)
    assert result["rollback_permit_id"] == opid
    assert after["active_release_id"] == PREVIOUS and after["previous_release_id"] == CURRENT
    assert after["highest_release_sequence"] == 1241
    assert after["used_rollback_permits"][opid] == PREVIOUS
    assert intermediate in after["installed"]
    assert install_coordinator.snapshot(root=root) == prep._binding(operation)


def test_installer_cli_forwards_exact_permit_to_transaction(tmp_path, monkeypatch):
    from clientflow_release import cli

    layout, calls, payload, sign = setup(tmp_path, monkeypatch)
    args = ["rollback", "--root", str(layout.root), "--release-id", PREVIOUS,
            "--expected-release-approval-reference", APPROVAL, "--reason", REASON]
    before = transaction.load_state(layout)
    with pytest.raises(transaction.TransactionError):
        cli.main(args)
    assert transaction.load_state(layout) == before and not calls
    assert cli.main([*args, "--permit-file", str(sign())]) == 0
    state = transaction.load_state(layout)
    assert state["used_rollback_permits"] == {payload["permit_id"]: PREVIOUS}
    assert state["active_release_id"] == PREVIOUS
    assert state["highest_release_sequence"] == before["highest_release_sequence"]
