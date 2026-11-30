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
