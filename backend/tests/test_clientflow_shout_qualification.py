from copy import deepcopy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import uuid

import pytest
from fastapi import HTTPException

from service1 import clientflow_shout_qualification as q
from service1.remote_desktop_v2 import record_remote_desktop_event


def fixture():
    now=datetime(2026,12,6,tzinfo=timezone.utc)
    binding={"client_id":3,"deployment_id":"d","boot_id":"boot","runtime_commit":"a"*40,
             "credential_id":"cred","token_version":1,"installation_completed_at":(now-timedelta(minutes=2)).isoformat()}
    sid=str(uuid.uuid4())
    rid=uuid.uuid4().hex
    row=SimpleNamespace(id=sid,client_id=3,requested_by_user_id=7,
        created_at=now-timedelta(minutes=1),expires_at=now+timedelta(minutes=1),disconnected_at=None)
    event=SimpleNamespace(id=str(uuid.UUID(hex=rid)),remote_desktop_session_id=sid,
        event_type=q.PROOF,actor_user_id=None,credential_id=None,created_at=now,
        details=q.details(binding,rid,8,now-timedelta(seconds=9),now-timedelta(seconds=8)))
    return now,binding,row,event


def test_exact_lifecycle_is_supporting_evidence_only():
    now,binding,row,event=fixture()
    proof=q.verify(row,event,binding,now=now)
    assert proof["operator_overlay_lifecycle_observed"] is True
    assert proof["physical_pixels_verified"] is proof["underlying_kiosk_content_verified"] is proof["browser_render_verified"] is False


@pytest.mark.parametrize("case",["boot","runtime","credential","duration","early","late","actor","session","closed","extra"])
def test_stale_malformed_or_forged_evidence_rejected(case):
    now,binding,row,event=fixture()
    binding=deepcopy(binding)
    if case=="boot":binding["boot_id"]="other"
    elif case=="runtime":binding["runtime_commit"]="b"*40
    elif case=="credential":binding["token_version"]=2
    elif case=="duration":event.details["duration"]=True
    elif case=="early":event.created_at=now-timedelta(seconds=2)
    elif case=="late":event.created_at=now+timedelta(seconds=30)
    elif case=="actor":event.credential_id="cred"
    elif case=="session":event.remote_desktop_session_id="other"
    elif case=="closed":row.disconnected_at=now-timedelta(seconds=1)
    else:event.details["text"]="not permitted"
    with pytest.raises(ValueError):
        q.verify(row,event,binding,now=now)


def test_public_agent_event_cannot_mint_server_proof():
    _,_,row,_=fixture()
    session=SimpleNamespace(get=lambda *a:row)
    with pytest.raises(HTTPException) as exc:
        record_remote_desktop_event(session,client_id=3,session_id=row.id,event_type=q.PROOF,details={})
    assert exc.value.status_code==403
