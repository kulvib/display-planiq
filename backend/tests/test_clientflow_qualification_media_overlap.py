from copy import deepcopy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import uuid

import pytest
from fastapi import HTTPException

from service1 import clientflow_qualification_media_overlap as overlap
from service1 import clientflow_native_rdp_qualification as rd
from service1.remote_desktop_v2 import record_remote_desktop_event


def sample_pair():
    base = datetime(2026,12,12,10,tzinfo=timezone.utc)
    def at(sec):
        return base+timedelta(seconds=sec)
    bound={"client_id":42,"deployment_id":"d","release_id":"r","bundle_sha256":"a"*64,
           "runtime_commit":"b"*40,"boot_id":str(uuid.uuid4()),
           "installation_completed_at":at(-100).isoformat(),"credential_id":"rd","token_version":1}
    media={**bound,"credential_id":"ls"}
    generation=str(uuid.uuid4())
    def snap(t,seq):
        return {"binding":deepcopy(media),"generation_id":generation,"sampled_at":at(t).isoformat(),
            "manifest_at":at(t-1).isoformat(),"upload_at":at(t).isoformat(),
            "sequence":seq,"generation_started_at":at(-10).isoformat()}
    return snap(1,10),snap(20,15),dict(bound=bound,transport_at=at(0),
        closed_at=at(20),proof_at=at(25),now=at(30))


@pytest.mark.parametrize("case",["valid","same_sequence","regressed","foreign_generation",
    "foreign_boot","foreign_installation","rotated_credential","foreign_client",
    "future_upload","late_manifest","after_close","before_transport",
    "invalid_sequence","extra","missing","different_start","wrong_epoch","malformed_timestamp"])
def test_only_actual_advance_inside_connected_epoch_is_support(case):
    a,b,kw=sample_pair()
    if case=="same_sequence": b["sequence"]=a["sequence"]
    elif case=="regressed": b["sequence"]=9
    elif case=="foreign_generation": b["generation_id"]=str(uuid.uuid4())
    elif case=="foreign_boot": b["binding"]["boot_id"]="other"
    elif case=="foreign_installation": b["binding"]["deployment_id"]="other"
    elif case=="rotated_credential": b["binding"]["token_version"]=2
    elif case=="foreign_client": b["binding"]["client_id"]=43
    elif case=="future_upload": b["upload_at"]=kw["proof_at"].isoformat()
    elif case=="late_manifest": b["manifest_at"]=kw["proof_at"].isoformat()
    elif case=="after_close": kw["closed_at"]-=timedelta(seconds=1)
    elif case=="before_transport": kw["transport_at"]+=timedelta(seconds=2)
    elif case=="invalid_sequence": a["sequence"]=True
    elif case=="extra": b["browser_verified"]=True
    elif case=="missing": b=None
    elif case=="different_start": b["generation_started_at"]=a["sampled_at"]
    elif case=="wrong_epoch": kw["bound"]["runtime_commit"]="c"*40
    elif case=="malformed_timestamp": b["sampled_at"]="invalid"
    if case=="valid":
        proof=overlap.validate_pair(a,b,**kw)
        assert proof["server_media_publication_during_verified_rdp"]
        assert proof["manifest_sequence_advance"]==5
        assert not any(proof[k] for k in ("browser_playback_verified","tab_visibility_verified",
                                          "concurrent_operator_ui_verified"))
        assert "binding" not in proof
    else:
        with pytest.raises(ValueError):
            overlap.validate_pair(a,b,**kw)


def test_public_event_cannot_mint_overlap_even_on_ordinary_session():
    row=SimpleNamespace(id=str(uuid.uuid4()),client_id=42,requested_by_user_id=7,user_agent="ordinary")
    with pytest.raises(HTTPException) as exc:
        record_remote_desktop_event(SimpleNamespace(get=lambda *a:row),
            client_id=42,session_id=row.id,event_type=rd.FUNCTIONAL_MEDIA_OVERLAP,details={})
    assert exc.value.status_code==403


def test_missing_overlap_samples_never_touch_database():
    class NoDatabase:
        def __getattr__(self,name):
            raise AssertionError(name)
    overlap.record(NoDatabase(),"test",{},None,None,None,now=datetime.now(timezone.utc))


def test_absent_receipt_is_not_evidence(monkeypatch):
    monkeypatch.setattr(overlap,"events",lambda *a:[])
    assert overlap.observe(None,42,{"session_id":"test"},runtime_commit="a"*40,
                           now=datetime.now(timezone.utc)) is None
