"""Independent machine visual journal and exact control-channel boundary."""
import asyncio
from datetime import datetime,timezone,timedelta
from types import SimpleNamespace
import uuid

import pytest
from fastapi import HTTPException

from service1 import clientflow_visual_shout_qualification as gate
from service1.remote_desktop_v2 import record_remote_desktop_event
from service1.routers import remote_desktop_v2 as router


def sample():
    c=gate.Challenge()
    sid=str(uuid.uuid4())
    message={"type":gate.RESULT,"session_id":sid,"marker":c.marker,"same_monitor":True,
        "before_ms":100,"mapped_ms":2000,"during_first_ms":2600,"during_second_ms":3200,
        "completed_ms":14100,"after_first_ms":14800,"after_second_ms":15400}
    return c,sid,message


@pytest.mark.parametrize("changes", [
    {"marker":"0"*24},{"same_monitor":1},{"during_first_ms":True},
    {"during_second_ms":2601},{"completed_ms":9000},{"after_second_ms":14801},
    {"after_second_ms":56000},{"extra":"private"}])
def test_bad_challenge_or_chronology_cannot_pass(changes):
    c,sid,message=sample()
    with pytest.raises(ValueError):
        c.verify({**message,**changes},sid)


def test_server_journal_bound_to_exact_epoch_and_actual_challenge():
    c,sid,message=sample()
    now=datetime.now(timezone.utc)
    binding={"client_id":27,"deployment_id":"d","boot_id":"boot","runtime_commit":"a"*40}
    row=SimpleNamespace(id=sid,client_id=27,requested_by_user_id=None,user_agent=gate.REASON,
        status="disconnected",close_reason=gate.REASON,created_at=now-timedelta(seconds=16),
        disconnected_at=now,expires_at=now+timedelta(seconds=20))
    start=SimpleNamespace(actor_user_id=None,credential_id=None,event_type=gate.START,
        remote_desktop_session_id=sid,created_at=row.created_at,
        details={"binding":binding,"challenge_sha256":c.sha256})
    proof=SimpleNamespace(actor_user_id=None,credential_id=None,event_type=gate.PROOF,
        remote_desktop_session_id=sid,created_at=now,details={"binding":binding,**c.verify(message,sid)})
    result=gate.verify(row,start,proof,binding,now=now)
    assert result["actual_compositor_shout_marker_verified"] and result["same_monitor_marker_removed"]
    assert not result["physical_monitor_verified"] and not result["browser_ui_verified"]
    assert "marker" not in proof.details
    with pytest.raises(ValueError):
        gate.verify(row,start,proof,{**binding,"boot_id":"other"},now=now)
    proof.credential_id="untrusted"
    with pytest.raises(ValueError):
        gate.verify(row,start,proof,binding,now=now)


def test_only_original_control_connection_can_supply_reply(monkeypatch):
    _,sid,message=sample()
    original=SimpleNamespace(client_id=27)
    replacement=SimpleNamespace(client_id=27)
    queue=asyncio.Queue(maxsize=2)
    monkeypatch.setattr(router,"CONTROL_AGENTS",{27:original})
    monkeypatch.setattr(router,"VISUAL_QUALIFICATION_PROBES",{sid:(original,queue)})
    assert gate.REQUEST not in router.BROWSER_MESSAGE_TYPES
    assert router._receive_visual_qualification(replacement,message)
    assert queue.empty()
    assert router._receive_visual_qualification(original,message)
    assert queue.get_nowait() is message
    router.CONTROL_AGENTS[27]=replacement
    assert router._receive_visual_qualification(original,message)
    assert queue.empty()


def test_machine_visual_events_not_public_agent_events():
    row=SimpleNamespace(client_id=27,requested_by_user_id=None,user_agent=gate.REASON)
    session=SimpleNamespace(get=lambda *a:row)
    for kind in (gate.START,gate.PROOF,"agent_ready"):
        with pytest.raises(HTTPException) as exc:
            record_remote_desktop_event(session,client_id=27,session_id=str(uuid.uuid4()),
                event_type=kind,details={})
        assert exc.value.status_code==403


def test_observation_waits_for_independent_current_kiosk_after_overlay(monkeypatch):
    now=datetime.now(timezone.utc)
    row=SimpleNamespace(id="probe",disconnected_at=now)
    monkeypatch.setattr(gate,"context",lambda *a,**k:{})
    monkeypatch.setattr(gate,"attempts",lambda *a:iter([(row,object())]))
    monkeypatch.setattr(gate,"events",lambda *a:[object()])
    monkeypatch.setattr(gate,"verify",lambda *a,**k:{"actual_compositor_shout_marker_verified":True})
    monkeypatch.setattr(gate,"surface_after",lambda *a,**k:False)
    assert gate.observe(None,27,runtime_commit="a"*40,now=now) is None
    monkeypatch.setattr(gate,"surface_after",lambda *a,**k:k["after"]==now)
    assert gate.observe(None,27,runtime_commit="a"*40,now=now)["configured_browser_surface_observed_after_shout"]


def test_server_challenge_contains_exact_bounded_lease():
    c,sid,_=sample()
    now=datetime(2026,12,7,12,tzinfo=timezone.utc)
    request=c.request(sid,now=now)
    assert request["issued_unix_ms"]==int(now.timestamp()*1000)
    assert request["expires_unix_ms"]-request["issued_unix_ms"]==gate.PROBE_SECONDS*1000


@pytest.mark.parametrize("first,second", [
    ("visual","functional"),("functional","visual")])
def test_graphical_qualification_admission_is_serial_before_job_registration(monkeypatch,first,second):
    async def run():
        lock = asyncio.Lock()
        monkeypatch.setattr(router,"GRAPHICAL_QUALIFICATION_LOCK",lock)
        started,release = asyncio.Event(),asyncio.Event()
        calls=[]
        async def first_tick():
            calls.append(first)
            started.set()
            await release.wait()
        async def second_tick():
            calls.append(second)
        monkeypatch.setattr(router,"_"+first+"_qualification_tick",first_tick)
        monkeypatch.setattr(router,"_"+second+"_qualification_tick",second_tick)
        one=getattr(router,first+"_qualification_tick")
        two=getattr(router,second+"_qualification_tick")
        task=asyncio.create_task(one())
        try:
            await asyncio.wait_for(started.wait(),1)
            await asyncio.wait_for(two(),1)
            assert calls == [first]
        finally:
            release.set()
            await asyncio.wait_for(task,1)
        await asyncio.wait_for(two(),1)
        assert calls == [first,second] and not lock.locked()
    asyncio.run(run())


def test_livestream_visual_purpose_is_separate_and_server_owned():
    from service1.clientflow_rd_qualification_binding import _probe_lifecycles
    row=SimpleNamespace(client_id=27,requested_by_user_id=None,user_agent=gate.LS_REASON)
    assert gate.is_probe(row)
    assert _probe_lifecycles()[gate.LS_REASON]==(gate.START,gate.PROOF)
    session=SimpleNamespace(get=lambda *a:row)
    with pytest.raises(HTTPException) as exc:
        record_remote_desktop_event(session,client_id=27,session_id=str(uuid.uuid4()),
            event_type=gate.PROOF,details={})
    assert exc.value.status_code==403
    with pytest.raises(ValueError):
        gate.Challenge("1"*24)


def test_livestream_overlay_retry_preserves_original_shout_proof_and_limits(monkeypatch):
    now=datetime.now(timezone.utc)
    row=SimpleNamespace(id="old",status="disconnected",
                        expires_at=now-timedelta(seconds=gate.COOLDOWN+1))
    rows=[(row,object())]
    proofs=[object()]
    calls=[]
    monkeypatch.setattr(gate,"attempts",lambda *a,**k:iter(rows))
    monkeypatch.setattr(gate,"events",lambda *a:proofs)
    monkeypatch.setattr(gate,"verify",lambda *a,**k:calls.append(k["reason"]))
    assert gate.may_attempt(None,{},now=now,reason=gate.LS_REASON)
    assert calls==[gate.LS_REASON]
    assert not gate.may_attempt(None,{},now=now,reason=gate.REASON)
    row.expires_at=now-timedelta(seconds=gate.COOLDOWN-1)
    assert not gate.may_attempt(None,{},now=now,reason=gate.LS_REASON)
    row.expires_at=now-timedelta(seconds=gate.COOLDOWN+1)
    row.status="authorized"
    assert not gate.may_attempt(None,{},now=now,reason=gate.LS_REASON)
    row.status="disconnected"
    rows.extend([(row,object()),(row,object())])
    assert not gate.may_attempt(None,{},now=now,reason=gate.LS_REASON)
