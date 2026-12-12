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


@pytest.mark.parametrize("damage", [None,"same_status","too_early","future_status","flag"])
def test_v2_requires_new_durable_sample_and_keeps_authority_closed(database,damage):
    from service1.clientflow_machine_browser_read_receipt import DOMAIN_V2
    key=Ed25519PrivateKey.generate()
    report,_,_,_=sample()
    report.update(schema_version=2,automatic_refresh_verified=damage!="flag")
    first=NOW-timedelta(seconds=25)
    last=first+timedelta(seconds=1 if damage=="too_early" else 21)
    reads=[{"sha256":report["response_sha256"][0],"sampled_at":first.isoformat(),
            "status_reported_at":first.isoformat()},
           {"sha256":report["response_sha256"][1],"sampled_at":last.isoformat(),
            "status_reported_at":(first if damage=="same_status" else
                last+timedelta(seconds=1) if damage=="future_status" else last).isoformat()}]
    sig=key.sign(DOMAIN_V2+canonical(report)).hex()
    pub=key.public_key().public_bytes(Encoding.Raw,PublicFormat.Raw).hex()
    if damage:
        with pytest.raises(Denied):
            record(database,SCOPE,report,sig,pub,reads,now=NOW)
        assert database.exec(select(AuditLog)).all()==[]
    else:
        result=record(database,SCOPE,report,sig,pub,reads,now=NOW)
        database.commit()
        assert result["isolated_automatic_refresh_verified"] is True
        assert result["browser_qualification"] is result["physical_qualification"] is False
        assert result["promotion_authorized"] is result["deployment_authorized"] is False
        assert verify_row(database.exec(select(AuditLog)).one(),SCOPE,now=NOW)==result


@pytest.mark.parametrize("damage", [None,"digest","flag","wrong_signature_domain"])
def test_v3_binds_same_actual_machine_history_to_both_server_reads(database,damage):
    from service1.clientflow_machine_browser_read_receipt import DOMAIN_V2, DOMAIN_V3
    key=Ed25519PrivateKey.generate()
    report,_,_,_=sample()
    report.update(schema_version=3,automatic_refresh_verified=True,
        machine_history_rendered=damage!="flag",machine_history_sha256="b"*64)
    first=NOW-timedelta(seconds=25)
    last=first+timedelta(seconds=21)
    reads=[{"sha256":digest,"sampled_at":stamp.isoformat(),"status_reported_at":stamp.isoformat(),
            "history_sha256":("c"*64 if damage=="digest" and i==1 else "b"*64)}
           for i,(digest,stamp) in enumerate(zip(report["response_sha256"],(first,last)))]
    sig=key.sign((DOMAIN_V2 if damage=="wrong_signature_domain" else DOMAIN_V3)+canonical(report)).hex()
    pub=key.public_key().public_bytes(Encoding.Raw,PublicFormat.Raw).hex()
    if damage:
        with pytest.raises(Denied):
            record(database,SCOPE,report,sig,pub,reads,now=NOW)
        assert database.exec(select(AuditLog)).all()==[]
    else:
        result=record(database,SCOPE,report,sig,pub,reads,now=NOW)
        database.commit()
        assert result["machine_order_history_rendered_verified"] is True
        assert result["browser_qualification"] is result["physical_qualification"] is False
        assert result["promotion_authorized"] is result["deployment_authorized"] is False
        assert verify_row(database.exec(select(AuditLog)).one(),SCOPE,now=NOW)==result


@pytest.mark.parametrize("damage", [None,"surface_digest","surface_flag","old_domain"])
def test_v4_binds_exact_shared_release_surface_to_both_server_reads(database,damage):
    from service1.clientflow_machine_browser_read_receipt import DOMAIN_V3, DOMAIN_V4
    key=Ed25519PrivateKey.generate()
    report,_,_,_=sample()
    report.update(schema_version=4,automatic_refresh_verified=True,machine_history_rendered=True,
        machine_history_sha256="b"*64,release_surface_rendered=damage!="surface_flag",
        release_surface_sha256="c"*64)
    first=NOW-timedelta(seconds=25)
    last=first+timedelta(seconds=21)
    reads=[{"sha256":digest,"sampled_at":stamp.isoformat(),"status_reported_at":stamp.isoformat(),
            "history_sha256":"b"*64,
            "release_surface_sha256":"d"*64 if damage=="surface_digest" and i==1 else "c"*64}
           for i,(digest,stamp) in enumerate(zip(report["response_sha256"],(first,last)))]
    sig=key.sign((DOMAIN_V3 if damage=="old_domain" else DOMAIN_V4)+canonical(report)).hex()
    pub=key.public_key().public_bytes(Encoding.Raw,PublicFormat.Raw).hex()
    if damage:
        with pytest.raises(Denied):
            record(database,SCOPE,report,sig,pub,reads,now=NOW)
        assert database.exec(select(AuditLog)).all()==[]
    else:
        result=record(database,SCOPE,report,sig,pub,reads,now=NOW)
        database.commit()
        assert result["machine_release_surface_rendered_verified"] is True
        assert result["browser_qualification"] is result["physical_qualification"] is False
        assert result["promotion_authorized"] is result["deployment_authorized"] is False
        assert verify_row(database.exec(select(AuditLog)).one(),SCOPE,now=NOW)==result


def test_v4_new_surface_retains_immutable_previous_receipt(database):
    from service1.clientflow_machine_browser_read_receipt import DOMAIN_V4
    key=Ed25519PrivateKey.generate()
    pub=key.public_key().public_bytes(Encoding.Raw,PublicFormat.Raw).hex()
    report,_,_,_=sample()
    report.update(schema_version=4,automatic_refresh_verified=True,machine_history_rendered=True,
        machine_history_sha256="b"*64,release_surface_rendered=True)
    first=NOW-timedelta(seconds=25)
    last=first+timedelta(seconds=21)

    def store(digest):
        value={**report,"release_surface_sha256":digest}
        reads=[{"sha256":body,"sampled_at":stamp.isoformat(),"status_reported_at":stamp.isoformat(),
                "history_sha256":"b"*64,"release_surface_sha256":digest}
               for body,stamp in zip(value["response_sha256"],(first,last))]
        signature=key.sign(DOMAIN_V4+canonical(value)).hex()
        result=record(database,SCOPE,value,signature,pub,reads,now=NOW)
        database.commit()
        return result

    first_result=store("c"*64)
    assert store("c"*64)==first_result
    assert len(database.exec(select(AuditLog)).all())==1
    assert store("d"*64)==first_result
    rows=database.exec(select(AuditLog)).all()
    assert len(rows)==2
    assert {row.details["report"]["release_surface_sha256"] for row in rows}=={"c"*64,"d"*64}
    assert all(verify_row(row,SCOPE,now=NOW)==first_result for row in rows)
