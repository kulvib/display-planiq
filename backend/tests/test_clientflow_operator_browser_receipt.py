from datetime import datetime, timedelta, timezone

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from service1 import clientflow_operator_browser_receipt as receipt


def setup_report(monkeypatch):
    private=Ed25519PrivateKey.generate()
    public=private.public_key().public_bytes(Encoding.Raw,PublicFormat.Raw)
    monkeypatch.setenv(receipt.KEY_ENV,public.hex())
    start=datetime(2026,12,12,12,tzinfo=timezone.utc)
    checkpoints=[]
    for i,seconds in enumerate((0,20,50,200)):
        value={"schema_version":2,"client_id":3,"runtime_commit":"a"*40,
               "epoch":"b"*64,"session":"c"*64,"sampled_at":(start+timedelta(seconds=seconds)).isoformat(),
               "rd_present":i>0,"rd":"d"*64 if i else None,
               "media":{"generation":"e"*64,"sequence":i} if i in (1,2) else None,
               "control_room_projection_verified":True,"release_administration_projection_verified":True,
               "physical_qualification":False,"promotion_authorized":False,"deployment_authorized":False}
        checkpoints.append(receipt.seal("f"*64,value))
    report={"schema_version":3,"client_id":3,"frontend_commit":"a"*40,"backend_commit":"a"*40,
            "observations":dict.fromkeys(receipt.OBSERVATIONS,True),
            "administrative_observations":dict.fromkeys(receipt.ADMIN_OBSERVATIONS,True),
            "order_receipts":dict.fromkeys(receipt.orders.KINDS),"checkpoints":checkpoints}
    return private,public,report,start+timedelta(seconds=210)


def sign(private,report):
    return private.sign(b"clientflow/operator-browser-report/v3\x00"+receipt.canonical(report)).hex()


def test_exact_signature_and_server_checkpoints(monkeypatch):
    private,public,report,now=setup_report(monkeypatch)
    assert receipt.validate_report(report,sign(private,report),public,now=now)[-1]["rd"]=="d"*64
    assert receipt.event_id(report)==receipt.event_id(report)
    for mutate in (
        lambda r:r["observations"].update(short_real_tab_switch=False),
        lambda r:r.update(schema_version=2),
        lambda r:r["order_receipts"].update(update=True),
        lambda r:r["order_receipts"].update(fake="0"*36),
        lambda r:r["order_receipts"].pop("server"),
        lambda r:r["administrative_observations"].update(control_automatic_refresh=False),
        lambda r:r["administrative_observations"].update(browser_order_receipt_verified=True),
        lambda r:r["administrative_observations"].pop("control_network_values"),
        lambda r:r.update(frontend_commit="c"*40),
        lambda r:r["checkpoints"][1]["checkpoint"].update(rd="f"*64),
        lambda r:r["checkpoints"][2].update(challenge="0"*64),
        lambda r:r["checkpoints"][3]["checkpoint"].update(promotion_authorized=True),
    ):
        from copy import deepcopy
        bad=deepcopy(report)
        mutate(bad)
        with pytest.raises(receipt.DENIED):
            receipt.validate_report(bad,sign(private,bad),public,now=now)
    with pytest.raises(receipt.DENIED):
        receipt.validate_report(report,"0"*128,public,now=now)
    with pytest.raises(receipt.DENIED):
        receipt.validate_report(report,sign(private,report),public,now=now-timedelta(seconds=30))


def test_shortened_server_chronology_and_replayed_context_rejected(monkeypatch):
    private,public,report,now=setup_report(monkeypatch)
    value=dict(report["checkpoints"][3]["checkpoint"])
    value["sampled_at"]=(now-timedelta(seconds=100)).isoformat()
    report["checkpoints"][3]=receipt.seal("f"*64,value)
    with pytest.raises(receipt.DENIED):
        receipt.validate_report(report,sign(private,report),public,now=now)


def test_unconfigured_key_is_closed(monkeypatch):
    monkeypatch.delenv(receipt.KEY_ENV,raising=False)
    assert receipt.key_bytes() is None
    assert receipt.observe(None,3,runtime_commit="a"*40,now=datetime.now(timezone.utc)) is None
    with pytest.raises(ValueError):
        receipt.seal("f"*64,{})
    monkeypatch.setenv(receipt.KEY_ENV,"invalid")
    with pytest.raises(ValueError):
        receipt.key_bytes()


def test_full_browser_observation_must_fit_actual_installation_and_rd_session(monkeypatch):
    from types import SimpleNamespace
    _,_,report,now=setup_report(monkeypatch)
    baseline,first,last,final=[item["checkpoint"] for item in report["checkpoints"]]
    started=receipt.stamp(baseline["sampled_at"])
    bound={"installation_completed_at":(started-timedelta(seconds=1)).isoformat()}
    row=SimpleNamespace(created_at=started+timedelta(seconds=5),
                        expires_at=now+timedelta(seconds=5),disconnected_at=None)
    def verify():
        receipt.require_observation_lifetime(row,bound,baseline,first,last,final,now=now)
    verify()
    for attr,value in (("created_at",started-timedelta(seconds=1)),
                       ("created_at",started+timedelta(seconds=21)),
                       ("expires_at",started+timedelta(seconds=199)),
                       ("disconnected_at",started+timedelta(seconds=199))):
        old=getattr(row,attr)
        setattr(row,attr,value)
        with pytest.raises(ValueError):
            verify()
        setattr(row,attr,old)
    bound["installation_completed_at"]=(started+timedelta(seconds=1)).isoformat()
    with pytest.raises(ValueError):
        verify()
