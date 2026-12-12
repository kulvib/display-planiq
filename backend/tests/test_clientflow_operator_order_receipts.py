from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from service1 import clientflow_operator_order_receipts as orders
from service1.clientflow_update_models import ClientFlowDeployment, ClientFlowDeploymentEvent
from service1.models import Client
from service1.routers import clientflow_standard_deployments as standard

NOW=datetime(2026,12,12,12,tzinfo=timezone.utc)
ID="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
DEPLOYMENT="bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"


def test_references_allow_explicit_absence_but_reject_duplicates_or_unknown_fields():
    assert orders.validate_references(dict.fromkeys(orders.KINDS))==dict.fromkeys(orders.KINDS)
    for value in ({"update":ID}, {"update":ID,"server":ID,"local":None},
                  {"update":True,"server":None,"local":None}):
        with pytest.raises(ValueError):
            orders.validate_references(value)


def test_update_receipt_uses_real_actor_client_deployment_and_original_commit():
    release="clientflow-1.4.14-seq-1264"
    result={"target_release_id":release,"deployments":[
        {"client_id":3,"deployment_id":DEPLOYMENT,"state":"authorized"}]}
    event=SimpleNamespace(id=ID,event_type=standard.MANAGED_ORDER_RECEIPT,credential_id=None,
        received_at=NOW,deployment_id=DEPLOYMENT,payload={"actor_user_id":7,"request_sha256":"a"*64,"result":result})
    deployment=SimpleNamespace(id=DEPLOYMENT,client_id=3,requested_by_user_id=7,target_release_id=release,
        allow_downgrade=False,requested_at=NOW,completed_at=NOW)
    client=SimpleNamespace(id=3,status="approved",deleted_at=None)
    def get(model,key):
        return {(ClientFlowDeploymentEvent,ID):event,(ClientFlowDeployment,DEPLOYMENT):deployment,(Client,3):client}.get((model,key))
    session=SimpleNamespace(get=get)
    assert orders.update_locator(session,event,3,7,NOW)=={"request_id":ID,"target_release_id":release,
        "targets":[{"client_id":3}]}
    assert orders.verify(session,3,7,{"update":ID,"server":None,"local":None},now=NOW) is False
    for attr,value in (("requested_by_user_id",8),("client_id",4),("completed_at",None),("allow_downgrade",True)):
        old=getattr(deployment,attr)
        setattr(deployment,attr,value)
        with pytest.raises(ValueError):
            orders.update_locator(session,event,3,7,NOW)
        setattr(deployment,attr,old)
    with pytest.raises(ValueError):
        orders.update_locator(session,event,3,8,NOW)
    event.credential_id="untrusted"
    with pytest.raises(ValueError):
        orders.update_locator(session,event,3,7,NOW)


def test_no_historical_order_references_never_mean_verified():
    client=SimpleNamespace(id=3,status="approved",deleted_at=None)
    session=SimpleNamespace(get=lambda *args:client)
    assert orders.verify(session,3,7,dict.fromkeys(orders.KINDS),now=NOW) is False
