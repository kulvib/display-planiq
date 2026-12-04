"""Exercise real local journal and coordinator; no release activation."""
from copy import deepcopy
from types import SimpleNamespace
import os
from uuid import uuid4

import pytest

from test_clientflow_local_retention_transaction import fixture, ACTIVE, PREVIOUS
from clientflow_release import managed_rollback_preparation as prep, install_coordinator, transaction as txn
from clientflow_release.local_retention import _digest, _inventory
from clientflow_release.updater_transport import UpdaterHTTPError


class Central:
    def __init__(self, request):
        self.body={"request":request,"request_sha256":_digest(request)}
        self.proof=None
        self.cancelled=False
        self.revoked=False
        self.observations=0
        self.ack=None

    def issue_access_token(self):
        if self.revoked:
            raise UpdaterHTTPError(401,"revoked")
        return "fixture-token"

    def status(self):
        doc=self.body["request"]
        return {**deepcopy(self.body),"state":"cancelled" if self.cancelled else "prepared" if self.proof else "requested",
                "proof_sha256":_digest(self.proof) if self.proof else None,
                "cancellation":{"operation_id":doc["operation_id"],"request_sha256":self.body["request_sha256"],
                                "actor_user_id":1} if self.cancelled else None,"rollback_authorized":False}

    def _json_request(self,*,method,path,access_token,payload):
        assert method=="POST" and access_token=="fixture-token"
        if path==prep.PATH+"/status":
            assert payload["operation_id"] in (None,self.body["request"]["operation_id"])
            value=self.status()
            if self.ack is not None:
                value["cancellation_ack"]=self.ack
            return {"operation":value,"rollback_authorized":False}
        if path==prep.PATH+"/cancellation-receipt":
            ack={**payload,"cancellation_event_id":self.body["request"].get("cancellation_event_id")}
            assert self.ack is None or self.ack==ack
            self.ack=ack
            return {"ack":ack,"ack_sha256":_digest(ack)}
        assert path==prep.PATH+"/observe"
        self.observations+=1
        assert payload["request_sha256"]==self.body["request_sha256"]
        self.proof={"inventory":payload["inventory"],"state_sha256":payload["state_sha256"],
                    "coordination_id":payload["coordination_id"],"local_claim_reported":True,"rollback_authorized":False}
        return self.status()


def setup(tmp_path,monkeypatch):
    layout,state,old=fixture(tmp_path,monkeypatch)
    root=prep._root(layout)
    install_coordinator.release(owner="update_clientflow",operation_id=old["operation_id"],root=root)
    inventory=_inventory(state,layout,owner=os.geteuid())
    rows={r["target_release_id"]:{k:v for k,v in r.items() if k!="manifest_sha256"} for r in inventory["records"]}
    config=SimpleNamespace(client_id=3,credential_id=str(uuid4()))
    operation_id=str(uuid4())
    coordination_id=txn._manual_rollback_coordination_id(permit_id=operation_id,active=ACTIVE,target=PREVIOUS,
        approval=rows[PREVIOUS]["release_approval_reference"],reason="fixture")
    request={"schema_version":1,"operation_id":operation_id,"coordination_id":coordination_id,
             "client_id":3,"credential_id":config.credential_id,
             "source":rows[ACTIVE],"target":rows[PREVIOUS],"rollback_authorized":False}
    return layout,state,config,Central(request)


@pytest.mark.parametrize("interrupt",[None,"journal_durable","claim_durable","observation_response"])
def test_restartable_preparation_and_cancellation(tmp_path,monkeypatch,interrupt):
    layout,state,config,central=setup(tmp_path,monkeypatch)
    def checkpoint(stage):
        if stage==interrupt:
            raise InterruptedError(stage)
    if interrupt:
        with pytest.raises(InterruptedError):
            prep.run_once(central,config,layout=layout,start=True,checkpoint=checkpoint)
    result=prep.run_once(central,config,layout=layout,start=True)
    assert result["status"]=="rollback_prepared" and result["rollback_authorized"] is False
    assert install_coordinator.snapshot(root=prep._root(layout))==prep._binding(central.body)
    assert txn.load_state(layout)==state
    assert central.observations==1
    prep.run_once(central,config,layout=layout)
    assert central.observations==1
    central.revoked=True
    with pytest.raises(UpdaterHTTPError):
        prep.run_once(central,config,layout=layout)
    assert prep.has_pending(layout)
    assert install_coordinator.snapshot(root=prep._root(layout))==prep._binding(central.body)
    central.revoked=False
    central.cancelled=True
    def cancellation_checkpoint(stage):
        if stage=="cancellation_durable":
            raise InterruptedError(stage)
    with pytest.raises(InterruptedError):
        prep.run_once(central,config,layout=layout,checkpoint=cancellation_checkpoint)
    assert prep.has_pending(layout)
    assert prep.run_once(central,config,layout=layout)["status"]=="rollback_preparation_cancelled"
    assert not prep.has_pending(layout)
    assert install_coordinator.snapshot(root=prep._root(layout)) is None
    assert txn.load_state(layout)==state


def test_preparation_does_not_claim_wrong_predecessor(tmp_path,monkeypatch):
    layout,state,config,central=setup(tmp_path,monkeypatch)
    central.body["request"]["target"]["bundle_sha256"]="f"*64
    central.body["request_sha256"]=_digest(central.body["request"])
    with pytest.raises(txn.TransactionError,match="provenance"):
        prep.run_once(central,config,layout=layout,start=True)
    assert not prep.has_pending(layout)
    assert install_coordinator.snapshot(root=prep._root(layout)) is None
    assert txn.load_state(layout)==state



@pytest.mark.parametrize("interrupt",[None,"lost_response","expiry_cancellation_durable"])
def test_expired_lost_grant_never_activates(tmp_path,monkeypatch,interrupt):
    from clientflow_release import managed_rollback_execution as execution
    layout,state,config,central=setup(tmp_path,monkeypatch)
    assert prep.run_once(central,config,layout=layout,start=True)["status"]=="rollback_prepared"
    previous=central._json_request
    expired={"state":"expired_unstarted_review","envelope_sha256":"a"*64,"closure_authorized":False}
    closure=None
    def status():
        value={**deepcopy(central.body),"state":"cancelled" if closure else "prepared",
            "proof_sha256":_digest(central.proof),"cancellation":closure,"rollback_authorized":False}
        if closure is None:
            value["execution"]=expired
        return value
    def post(*,method,path,access_token,payload):
        nonlocal closure
        if path!=execution.PATH+"/expire":
            return previous(method=method,path=path,access_token=access_token,payload=payload)
        assert txn.load_state(layout)==state
        assert payload["proof_sha256"]==_digest(central.proof)
        assert payload["state_sha256"]==_digest(state)
        assert install_coordinator.snapshot(root=prep._root(layout))==prep._binding(central.body)
        closure={**payload,"reason":"expired_unstarted"}
        if interrupt=="lost_response":
            raise InterruptedError("lost expiry response")
        return status()
    monkeypatch.setattr(central,"status",status)
    monkeypatch.setattr(central,"_json_request",post)
    def checkpoint(stage):
        if stage==interrupt:
            raise InterruptedError(stage)
    if interrupt:
        with pytest.raises(InterruptedError):
            prep.run_once(central,config,layout=layout,checkpoint=checkpoint)
        assert prep.has_pending(layout)
    assert prep.run_once(central,config,layout=layout)["status"]=="rollback_preparation_cancelled"
    assert not prep.has_pending(layout)
    assert install_coordinator.snapshot(root=prep._root(layout)) is None
    assert txn.load_state(layout)==state


def test_expiry_never_releases_changed_local_state(tmp_path,monkeypatch):
    from clientflow_release import managed_rollback_execution as execution
    layout,state,config,central=setup(tmp_path,monkeypatch)
    prep.run_once(central,config,layout=layout,start=True)
    data=prep._load(layout,config)
    changed=deepcopy(state)
    changed["used_rollback_permits"]={central.body["request"]["operation_id"]:PREVIOUS}
    txn.save_state(layout,changed)
    with pytest.raises(txn.TransactionError,match="state changed"):
        execution._expire_unstarted(central,config,layout,data,"a"*64,lambda _:None)
    assert prep.has_pending(layout)
    assert install_coordinator.snapshot(root=prep._root(layout))==prep._binding(central.body)



@pytest.mark.parametrize("stage",["cancellation_claim_released","cancellation_ack_received"])
def test_cancellation_keeps_journal_until_authenticated_ack(tmp_path,monkeypatch,stage):
    layout,state,config,central=setup(tmp_path,monkeypatch)
    prep.run_once(central,config,layout=layout,start=True)
    central.cancelled=True
    def interrupt(observed):
        if observed==stage:
            raise InterruptedError(stage)
    with pytest.raises(InterruptedError):
        prep.run_once(central,config,layout=layout,checkpoint=interrupt)
    assert prep.has_pending(layout)
    assert install_coordinator.snapshot(root=prep._root(layout)) is None
    assert (central.ack is not None)==(stage=="cancellation_ack_received")
    assert prep.run_once(central,config,layout=layout)["status"]=="rollback_preparation_cancelled"
    assert central.ack["local_claim_released"] is True
    assert not prep.has_pending(layout)
    assert txn.load_state(layout)==state



@pytest.mark.parametrize("interrupt",[None,"receipt_durable","binding_verified","key_published","credential_published"])
@pytest.mark.parametrize("remote_receipt", [False, True])
def test_shared_key_install_preserves_original_rollback_journal(tmp_path,monkeypatch,interrupt,remote_receipt):
    from clientflow_release import retention_credential_recovery as recovery
    from clientflow_release.filesystem import atomic_write_json
    from clientflow_release.update_auth import generate_update_key,UPDATE_TOKEN_AUDIENCE
    from clientflow_release.updater_config import UpdaterConfig
    layout,state,config,central=setup(tmp_path,monkeypatch)
    prep.run_once(central,config,layout=layout,start=True)
    root=layout.path("/etc/clientflow/update")
    root.mkdir(parents=True,mode=0o700)
    _,old_kid,_,_=generate_update_key(root/"private-key.pem")
    baseline={"schema_version":1,"backend_url":"https://display.example.invalid","client_id":config.client_id,
        "credential_id":config.credential_id,"key_id":old_kid,"algorithm":"Ed25519",
        "token_audience":UPDATE_TOKEN_AUDIENCE,"access_token_issuer":"planiq-clientflow-update",
        "access_token_audience":"urn:planiq:clientflow-update:resource"}
    atomic_write_json(root/"credential.json",baseline)
    original=prep.journal_path(layout).read_bytes()
    remote_request={"action":"rollback_recovery_prepare","client_id":config.client_id,
        "operation_id":central.body["request"]["operation_id"],"request_sha256":central.body["request_sha256"]}
    for invalid in ({**remote_request,"request_sha256":"f"*64},
                    {**remote_request,"operation_id":str(uuid4())},
                    {**remote_request,"action":"retention_recovery_prepare"}):
        with pytest.raises(txn.TransactionError):
            recovery.remote(invalid,layout=layout,operation_kind="rollback")
    prepared=recovery.remote(remote_request,layout=layout,operation_kind="rollback")
    assert prepared["key_id"]!=old_kid
    assert recovery.prepare(layout=layout,operation_kind="rollback")==prepared
    replacement=str(uuid4())
    code="cfup_"+"a"*43
    calls=[]
    class Transport:
        def __init__(self,value):
            self.config=value
        def recover_rollback_credential_receipt(self,operation_id,public_key_pem):
            from clientflow_release.updater_transport import UpdaterHTTPError
            assert operation_id==remote_request["operation_id"]
            if not remote_receipt:
                raise UpdaterHTTPError(401,"no committed recovery")
            return self.provision_retention_credential(code,public_key_pem)
        def provision_retention_credential(self,supplied_code,public_key_pem):
            assert supplied_code==code and "BEGIN PUBLIC KEY" in public_key_pem
            calls.append(self.config.key_id)
            return {"id":replacement,"client_id":config.client_id,"key_id":prepared["key_id"],
                "revoked_at":None,"rotated_from_credential_id":config.credential_id,
                **{k:baseline[k] for k in ("algorithm","token_audience","access_token_issuer","access_token_audience")}}
        def issue_access_token(self):
            assert self.config.credential_id==replacement
            return "fixture-token"
        def _json_request(self,**kwargs):
            return central._json_request(**kwargs)
    def checkpoint(stage):
        if stage==interrupt:
            raise InterruptedError(stage)
    install_request={**remote_request,"action":"rollback_recovery_install","key_id":prepared["key_id"],
                     **({"receipt_only":True} if remote_receipt else {"code":code})}
    with pytest.raises(txn.TransactionError):
        recovery.remote({**install_request,"key_id":"f"*32},layout=layout,operation_kind="rollback",transport_factory=Transport)
    if interrupt:
        with pytest.raises(InterruptedError):
            recovery.install(layout=layout,operation_kind="rollback",code_provider=lambda:code,
                             transport_factory=Transport,checkpoint=checkpoint,recover_receipt=remote_receipt)
    result=recovery.remote(install_request,layout=layout,operation_kind="rollback",transport_factory=Transport)
    assert result["credential_id"]==replacement and calls==[prepared["key_id"]]
    assert result["rollback_completed"] is False and "retention_completed" not in result
    installed=UpdaterConfig.from_paths(credential_file=root/"credential.json",private_key=root/"private-key.pem",
        state_root=layout.path("/var/lib/clientflow/updater"))
    assert prep.journal_path(layout).read_bytes()==original and txn.load_state(layout)==state
    assert install_coordinator.snapshot(root=prep._root(layout))==prep._binding(central.body)
    assert prep.run_once(Transport(installed),installed,layout=layout)["status"]=="rollback_recovery_waiting_cancellation"
    central.cancelled=True
    assert prep.run_once(Transport(installed),installed,layout=layout)["status"]=="rollback_preparation_cancelled"
    assert not prep.has_pending(layout) and txn.load_state(layout)==state



def test_selected_local_preparation_preserves_non_predecessor_and_matches_backend(tmp_path, monkeypatch):
    from test_clientflow_local_release_inventory_140 import OLDER
    from service1.clientflow_managed_rollback_preparation import _validate_inventory
    from service1.clientflow_local_retention_review import LocalRetentionReviewRequest
    layout, state, config, central = setup(tmp_path, monkeypatch)
    observed = _inventory(state, layout, owner=os.geteuid())
    target = next({k:v for k,v in row.items() if k != "manifest_sha256"}
                  for row in observed["records"] if row["target_release_id"] == OLDER)
    request = central.body["request"]
    request.update(schema_version=2, installation_source="local",
                   highest_release_sequence=observed["highest_release_sequence"], target=target)
    # The coordinator derives from the permit/operation ID, not the predecessor.
    central.body["request_sha256"] = _digest(request)
    assert prep.run_once(central, config, layout=layout, start=True)["status"] == "rollback_prepared"
    actual = central.proof["inventory"]
    assert actual["previous_release_id"] == PREVIOUS
    assert request["target"]["target_release_id"] == OLDER != PREVIOUS
    assert _validate_inventory(request, LocalRetentionReviewRequest.model_validate(actual)) == actual
    with pytest.raises(ValueError):
        _validate_inventory({**request, "schema_version": 1},
                            LocalRetentionReviewRequest.model_validate(actual))
    with pytest.raises(ValueError):
        _validate_inventory({**request, "highest_release_sequence": request["highest_release_sequence"]+1},
                            LocalRetentionReviewRequest.model_validate(actual))
    central.cancelled = True
    assert prep.run_once(central, config, layout=layout)["status"] == "rollback_preparation_cancelled"
    assert txn.load_state(layout) == state
    assert install_coordinator.snapshot(root=prep._root(layout)) is None


def test_authenticated_idle_rollback_discovery_default_on_explicit_opt_out(tmp_path,monkeypatch):
    layout,_,config,central=setup(tmp_path,monkeypatch)
    calls=[]
    monkeypatch.setattr(prep,"run_once",lambda *a,**k:calls.append(k) or {"status":"fixture"})
    monkeypatch.delenv(prep.AUTO_FLAG,raising=False)
    assert prep.maybe_start(central,config,layout=layout)=={"status":"fixture"}
    assert calls==[{"layout":layout,"start":True}]
    monkeypatch.setenv(prep.AUTO_FLAG,"false")
    assert prep.maybe_start(central,config,layout=layout) is None
    assert len(calls)==1
