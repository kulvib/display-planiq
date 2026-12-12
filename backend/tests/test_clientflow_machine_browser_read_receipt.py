from datetime import datetime, timedelta, timezone

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from sqlmodel import Session, create_engine, select

from service1.clientflow_machine_browser_read_receipt import (
    DOMAIN, ACTION, ENTITY, record, verify_row,
)
from service1.clientflow_machine_browser_identity import canonical, Denied
from service1.models import AuditLog

NOW = datetime.now(timezone.utc)
SCOPE = {"runtime_commit":"a"*40,"source_commit":"b"*40,
         "release_id":"clientflow-1.4.15-seq-1265","client_id":3,"epoch":"c"*64}


@pytest.fixture
def database():
    engine = create_engine("sqlite://")
    AuditLog.__table__.create(engine)
    try:
        with Session(engine) as session:
            yield session
    finally:
        engine.dispose()


def sample():
    key = Ed25519PrivateKey.generate()
    report = {"schema_version":1,"scope":dict(SCOPE),"run_id":"123","lease_sha256":"d"*64,
              "response_sha256":["e"*64,"f"*64],"rendered_read_pair":True,"fleet_search_round_trip":True}
    reads = [{"sha256":digest,"sampled_at":(NOW-timedelta(seconds=2-i)).isoformat()}
             for i,digest in enumerate(report["response_sha256"])]
    signature = key.sign(DOMAIN+canonical(report)).hex()
    public = key.public_key().public_bytes(Encoding.Raw,PublicFormat.Raw).hex()
    return report, signature, public, reads


def test_actual_journal_is_immutable_and_non_authorizing(database):
    report,sig,pub,reads = sample()
    result = record(database,SCOPE,report,sig,pub,reads,now=NOW)
    database.commit()
    assert result["isolated_browser_read_receipt_verified"] is True
    assert result["physical_qualification"] is result["promotion_authorized"] is False
    assert record(database,SCOPE,report,sig,pub,reads,now=NOW)==result
    database.commit()
    rows=database.exec(select(AuditLog)).all()
    assert len(rows)==1 and rows[0].action==ACTION and rows[0].entity_type==ENTITY
    assert verify_row(rows[0],SCOPE,now=NOW)==result
    assert "private_key" not in str(rows[0].details) and "token_sha256" not in str(rows[0].details)
    for changed in ({"epoch":"a"*64},{"client_id":4},{"runtime_commit":"d"*40}):
        with pytest.raises(Denied):
            verify_row(rows[0],{**SCOPE,**changed},now=NOW)
    rows[0].actor_user_id=7
    with pytest.raises(Denied):
        verify_row(rows[0],SCOPE,now=NOW)


@pytest.mark.parametrize("damage", ["signature","digest","actor","observation","chronology","authority"])
def test_invalid_receipts_never_write(database,damage):
    report,sig,pub,reads=sample()
    if damage=="signature": sig="0"*128
    elif damage=="digest": reads[0]["sha256"]="0"*64
    elif damage=="actor": report["scope"]["client_id"]=4
    elif damage=="observation": report["rendered_read_pair"]=False
    elif damage=="chronology": reads[1]["sampled_at"]=reads[0]["sampled_at"]
    elif damage=="authority": report["promotion_authorized"]=True
    with pytest.raises(Denied):
        record(database,SCOPE,report,sig,pub,reads,now=NOW)
    assert database.exec(select(AuditLog)).all()==[]
