import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import uuid

import pytest
from fastapi import HTTPException

from service1 import clientflow_native_rdp_qualification as q
from service1.remote_desktop_v2 import record_remote_desktop_event
from service1.routers import native_rdp_tunnel as relay


def fixture():
    now=datetime(2026,12,6,tzinfo=timezone.utc)
    binding={"client_id":42,"deployment_id":"d","boot_id":"boot","runtime_commit":"a"*40,
             "credential_id":"cred","token_version":1,
             "installation_completed_at":(now-timedelta(minutes=2)).isoformat()}
    sid=str(uuid.uuid4())
    tid=str(uuid.uuid4())
    row=SimpleNamespace(id=sid,client_id=42,requested_by_user_id=7,
        created_at=now-timedelta(minutes=1),expires_at=now+timedelta(minutes=1),disconnected_at=None)
    data={"binding":binding,"tunnel_id":tid,"request_id":str(uuid.uuid4()),
        "opened_at":(now-timedelta(seconds=10)).isoformat(),"browser_transport":"wss",
        "agent_transport":"https","browser_frames":2,"browser_bytes":42,
        "agent_frames":3,"agent_bytes":120}
    event=SimpleNamespace(id=tid,remote_desktop_session_id=sid,event_type=q.PROOF,
        actor_user_id=None,credential_id=None,created_at=now,details=data)
    return now,binding,row,event


def test_transport_does_not_assert_login_or_pixels():
    now,binding,row,event=fixture()
    proof=q.verify(row,event,binding,now=now)
    assert proof["encrypted_bidirectional_transport_observed"] is True
    assert proof["rdp_login_verified"] is proof["input_verified"] is proof["browser_pixels_verified"] is False


@pytest.mark.parametrize("case",["boot","runtime","credential","empty","bool","size","direction","actor","session","closed","extra"])
def test_stale_malformed_or_forged_evidence_rejected(case):
    now,binding,row,event=fixture()
    binding=deepcopy(binding)
    if case=="boot":binding["boot_id"]="other"
    elif case=="runtime":binding["runtime_commit"]="b"*40
    elif case=="credential":binding["token_version"]=2
    elif case=="empty":event.details["agent_frames"]=0
    elif case=="bool":event.details["agent_frames"]=True
    elif case=="size":event.details["browser_bytes"]=200000
    elif case=="direction":event.details["agent_transport"]="unknown"
    elif case=="actor":event.credential_id="cred"
    elif case=="session":event.remote_desktop_session_id="other"
    elif case=="closed":row.disconnected_at=now-timedelta(seconds=1)
    else:event.details["packet"]="not allowed"
    with pytest.raises(ValueError):
        q.verify(row,event,binding,now=now)


def test_public_agent_event_cannot_mint_native_transport_proof():
    _,_,row,_=fixture()
    session=SimpleNamespace(get=lambda *a:row)
    with pytest.raises(HTTPException) as exc:
        record_remote_desktop_event(session,client_id=42,session_id=row.id,event_type=q.PROOF,details={})
    assert exc.value.status_code==403


def test_observation_is_once_after_both_real_relay_counters(monkeypatch):
    now,binding,row,event=fixture()
    t=relay.NativeRdpTunnel(client_id=42,session_id=row.id,tunnel_id=event.id,user_id=7,
        browser=SimpleNamespace(),agent=SimpleNamespace(native_rdp_https_adapter=True),
        managed_request_id=event.details["request_id"],observation_binding=binding,
        observation_opened_at=now-timedelta(seconds=10))
    t.authorized_browser=lambda:True
    t.authorized_agent=lambda:True
    t.ready.set()
    captured=[]
    monkeypatch.setattr(relay,"_persist_transport",lambda *args:captured.append(args))
    async def run():
        t.browser_to_agent.record(42)
        await relay._observe_transport(t)
        assert not captured
        t.agent_to_browser.record(120)
        await relay._observe_transport(t)
        await relay._observe_transport(t)
    asyncio.run(run())
    assert len(captured)==1
    sid,user,data,_=captured[0]
    assert sid==row.id and user==7
    assert data["browser_bytes"]==42 and data["agent_bytes"]==120
    assert data["agent_transport"]=="https"
    assert set(data)==set(event.details)
