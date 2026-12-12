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


@pytest.fixture
def history_db():
    from sqlmodel import Session, create_engine
    engine = create_engine("sqlite://")
    ClientFlowDeployment.__table__.create(engine)
    ClientFlowDeploymentEvent.__table__.create(engine)
    try:
        with Session(engine) as session:
            yield session
    finally:
        engine.dispose()


def test_batch_non_anchor_discovery_is_client_scoped_before_limit(history_db, monkeypatch):
    from service1 import clientflow_managed_rollback_preparation as prep
    from datetime import timedelta
    import uuid

    db=history_db
    stamp=NOW.replace(tzinfo=None)
    release="clientflow-1.4.14-seq-1264"

    def deployment(cid, actor):
        row=ClientFlowDeployment(id=str(uuid.uuid4()),client_id=cid,
            target_release_id=release,target_version="1.4.14",target_release_sequence=1264,
            bundle_sha256="b"*64,bundle_size=1,release_approval_reference="test",
            requested_by_user_id=actor,requested_at=stamp,state="succeeded",
            state_updated_at=stamp,completed_at=stamp)
        db.add(row)
        return row

    def event(anchor, kind, payload, seconds=0):
        row=ClientFlowDeploymentEvent(id=str(uuid.uuid4()),deployment_id=anchor.id,
            event_type=kind,received_at=stamp+timedelta(seconds=seconds),payload=payload)
        db.add(row)
        return row

    def target(row):
        return {"client_id":row.client_id,"deployment_id":row.id,"state":"authorized"}

    anchor,selected,unrelated=deployment(4,7),deployment(3,7),deployment(5,7)
    body={"actor_user_id":7,"request_sha256":"a"*64,"result":{
        "target_release_id":release,"deployments":[target(anchor),target(selected)]}}
    good=event(anchor,standard.MANAGED_ORDER_RECEIPT,body)
    # Unrelated fleet history must not consume the selected-client budget.
    for i in range(orders.MAX_HISTORY+5):
        event(unrelated,standard.MANAGED_ORDER_RECEIPT,{"actor_user_id":7,"result":{
            "deployments":[target(unrelated),{"client_id":"3"},True,"invalid"]}},i+1)
    wrong_kind=event(anchor,prep.REQUESTED,body,110)
    forged=event(anchor,standard.MANAGED_ORDER_RECEIPT,{
        **body,"result":{**body["result"],"deployments":[target(anchor),
            {**target(unrelated),"client_id":3}]}},111)
    db.commit()

    rows=orders._historical_rows(db,3,limit=orders.MAX_HISTORY+1)
    assert [row.id for row in rows]==[forged.id,good.id]
    assert wrong_kind.id not in {row.id for row in rows}
    client=SimpleNamespace(id=3,status="approved",deleted_at=None)
    original_get=db.get
    monkeypatch.setattr(db,"get",lambda model,key: client if model is Client and key==3 else original_get(model,key))
    now=NOW+timedelta(minutes=3)
    discovered=orders.discover(db,3,7,now=now)
    assert discovered["locators"]["update"]["request_id"]==good.id
    assert discovered["locators"]["server"] is discovered["locators"]["local"] is None
    assert discovered["deployment_authorized"] is discovered["promotion_authorized"] is False
    assert orders.historical_coverage(db,3,{7},now=now)=="partial_verified_in_scope"
    assert orders.historical_coverage(db,3,{8},now=now)=="no_verified_receipt_in_scope"


def test_postgresql_candidate_query_uses_structural_jsonb_membership():
    from sqlalchemy.dialects import postgresql
    statement=orders._historical_query(3,dialect="postgresql",limit=101)
    compiled=statement.compile(dialect=postgresql.dialect())
    assert "@>" in str(compiled)
    assert any(value=={"result":{"deployments":[{"client_id":3}]}}
               for value in compiled.params.values())
    assert " LIMIT " in str(compiled)
    with pytest.raises(ValueError):
        orders._historical_query(3,dialect="unknown",limit=101)
