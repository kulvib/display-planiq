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
    def persist(*args):
        captured.append(args)
        return "recorded"
    monkeypatch.setattr(relay,"_persist_transport",persist)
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
    assert t.observation_recorded is True
    assert t.observation_attempts == 1


def _ordinary_tunnel():
    now, binding, row, event = fixture()
    t = relay.NativeRdpTunnel(client_id=42, session_id=row.id, tunnel_id=event.id, user_id=7,
        browser=SimpleNamespace(), agent=SimpleNamespace(),
        managed_request_id=event.details["request_id"], observation_binding=binding,
        observation_opened_at=now-timedelta(seconds=10))
    t.authorized_browser = lambda: True
    t.authorized_agent = lambda: True
    t.ready.set()
    t.browser_to_agent.record(42)
    t.agent_to_browser.record(120)
    return t


@pytest.mark.parametrize("outcomes,expected,recorded", [
    (["retry", "recorded"], 2, True),
    (["retry", "retry", "retry"], 3, False),
    (["denied"], 1, False),
])
def test_ordinary_transport_retries_only_transient_failure(monkeypatch, outcomes, expected, recorded):
    t = _ordinary_tunnel()
    original_binding = deepcopy(t.observation_binding)
    original_tunnel = t.tunnel_id
    calls = []
    results = iter(outcomes)

    def persist(sid, user, data, now):
        calls.append((sid, user, deepcopy(data), now))
        return next(results)

    monkeypatch.setattr(relay, "_persist_transport", persist)
    async def run():
        for _ in range(5):
            await relay._observe_transport(t)
    asyncio.run(run())
    assert len(calls) == t.observation_attempts == expected
    assert t.observation_recorded is recorded
    assert t.observation_terminal is True
    assert all(c[2]["binding"] == original_binding and c[2]["tunnel_id"] == original_tunnel
               for c in calls)


@pytest.mark.parametrize("invalidate", ["closed", "browser", "agent", "binding", "no_agent"])
def test_transport_retry_never_survives_lost_live_admission(monkeypatch, invalidate):
    t = _ordinary_tunnel()
    calls = []
    def persist(*args):
        calls.append(args)
        return "retry"
    monkeypatch.setattr(relay, "_persist_transport", persist)
    async def run():
        await relay._observe_transport(t)
        if invalidate == "closed":
            t.closed.set()
        elif invalidate == "browser":
            t.authorized_browser = lambda: False
        elif invalidate == "agent":
            t.authorized_agent = lambda: False
        elif invalidate == "binding":
            t.observation_binding = None
        else:
            t.agent = None
        await relay._observe_transport(t)
    asyncio.run(run())
    assert len(calls) == 1
    assert not t.observation_recorded


def test_transport_snapshot_pinned_before_timestamp(monkeypatch):
    commands = []
    class DB:
        def execute(self, statement):
            commands.append(str(statement))
            return SimpleNamespace(scalar_one=lambda: commands.append("snapshot_pinned"))
    class Clock:
        @staticmethod
        def now(tz):
            assert commands[-1] == "snapshot_pinned"
            commands.append("now")
            return datetime(2026, 12, 18, tzinfo=tz)
    monkeypatch.setattr(relay, "engine", SimpleNamespace(dialect=SimpleNamespace(name="postgresql")))
    monkeypatch.setattr(relay, "datetime", Clock)
    for read_only, mode in [(True, "READ ONLY"), (False, "READ WRITE")]:
        commands.clear()
        relay._evidence_snapshot(DB(), read_only=read_only)
        assert commands == [
            "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ " + mode,
            "SET LOCAL statement_timeout = '5s'",
            "SET LOCAL lock_timeout = '2s'",
            "SELECT pg_current_snapshot()", "snapshot_pinned", "now",
        ]


def test_record_pins_receipt_to_capture_but_validates_current_snapshot(monkeypatch):
    now, binding, row, event = fixture()
    row.status = "connected"
    snapshot = now + timedelta(milliseconds=100)
    calls = []
    def context(session, client_id, *, runtime_commit, now):
        calls.append(("context", now))
        assert now == snapshot
        return binding
    class DB:
        def get(self, model, key, **kwargs):
            if key == row.id:
                assert kwargs == {"with_for_update": True}
                return row
            return None
        def add(self, receipt):
            calls.append(("receipt", receipt))
    monkeypatch.setattr(q, "context", context)
    q.record(DB(), row.id, row.requested_by_user_id, event.details, now=now, context_now=snapshot)
    receipt = calls[-1][1]
    assert q.utc(receipt.created_at) == now
    assert q.verify(row, receipt, binding, now=snapshot)["encrypted_bidirectional_transport_observed"]
    row.disconnected_at = now
    with pytest.raises(ValueError, match="Native operator session differs"):
        q.record(DB(), row.id, row.requested_by_user_id, event.details, now=now, context_now=snapshot)
    with pytest.raises(ValueError, match="Native transport sampling delayed"):
        q.record(DB(), row.id, row.requested_by_user_id, event.details, now=now,
                 context_now=now + timedelta(seconds=11))


def test_transport_diagnostics_fail_closed_without_logging_exception_text():
    assert relay._evidence_error(ValueError("Current authenticated same-boot evidence missing")) == (
        "retry", "same_boot_pending")
    assert relay._evidence_error(ValueError("Native RD installation changed")) == (
        "denied", "installation_changed")
    assert relay._evidence_error(ValueError("untrusted-sensitive-detail")) == (
        "denied", "validation_error")


def functional_fixture():
    now,bound,row,transport=fixture()
    bound["physical_display"]={"width":2560,"height":1080}
    row.requested_by_user_id=None
    row.user_agent=q.FUNCTIONAL_REASON
    row.status="disconnected"
    row.close_reason=q.FUNCTIONAL_REASON
    row.created_at=now-timedelta(seconds=60)
    row.expires_at=row.created_at+timedelta(seconds=q.FUNCTIONAL_SECONDS)
    row.disconnected_at=now
    request=transport.details["request_id"]
    digest="b"*64
    start=SimpleNamespace(id=str(uuid.uuid4()),remote_desktop_session_id=row.id,
        event_type=q.FUNCTIONAL_START,actor_user_id=None,credential_id=None,created_at=row.created_at,
        details={"binding":bound,"request_id":request,"seed_sha256":digest})
    transport.event_type=q.FUNCTIONAL_TRANSPORT
    transport.created_at=now-timedelta(seconds=5)
    common={"session_id":row.id,"request_id":request,"seed_sha256":digest}
    result={"mapped":{**common,"type":"qualification_mapped","sequence":1},
        "cleaned":{**common,"type":"finished","sequence":2,"cleanup":"verified","input_challenge":"completed"},
        "browser":{"presentation":{"source_width":1920,"source_height":1080,
            "confirmed_display_width":2560,"confirmed_display_height":1080,
            "actual_compositor_challenge_match":True,"native_1_to_1_observed":True,
            "zoom_percent_observed":75,"fit_observed":True,"fullscreen_enter_exit_observed":True},
            "input":{"source_width":1920,"source_height":1080,"actual_compositor_challenge_match":True,
                     "input_phases_observed":["pointer","click","drag","scroll","keyboard"],
                     "challenge_markers_observed":6}}}
    proof=SimpleNamespace(id=str(uuid.uuid4()),remote_desktop_session_id=row.id,event_type=q.FUNCTIONAL_PROOF,
        actor_user_id=None,credential_id=None,created_at=now,
        details={"binding":bound,"tunnel_id":transport.id,"result":result})
    return now,bound,row,start,transport,proof


@pytest.mark.parametrize("case",["valid","human","bad_binding","wrong_seed","root_missing","boolean",
    "missing_input","foreign_tunnel","zero_bytes","wrong_resolution","late","forged_actor","extra","missing_cleanup"])
def test_functional_journal_requires_exact_independent_transport_browser_and_root_receipts(case):
    now,bound,row,start,transport,proof=functional_fixture()
    result=proof.details["result"]
    if case=="human": row.requested_by_user_id=7
    elif case=="bad_binding": bound={**bound,"boot_id":"other"}
    elif case=="wrong_seed": result["cleaned"]["seed_sha256"]="c"*64
    elif case=="root_missing": result.pop("mapped")
    elif case=="boolean": result["mapped"]["sequence"]=True
    elif case=="missing_input": result["browser"]["input"]["input_phases_observed"].pop()
    elif case=="foreign_tunnel": proof.details["tunnel_id"]=str(uuid.uuid4())
    elif case=="zero_bytes": transport.details["browser_bytes"]=0
    elif case=="wrong_resolution": result["browser"]["presentation"]["confirmed_display_width"]=640
    elif case=="late": transport.created_at=now+timedelta(seconds=1)
    elif case=="forged_actor": proof.credential_id="cred"
    elif case=="extra": result["credential"]="not allowed"
    elif case=="missing_cleanup": result["cleaned"]["cleanup"]="unknown"
    if case=="valid":
        value=q.verify_functional(row,start,transport,proof,bound,now=now)
        assert all(value[k] is True for k in ("rdp_login_verified","input_verified",
                    "browser_pixels_verified","physical_cleanup_verified"))
    else:
        with pytest.raises(ValueError):
            q.verify_functional(row,start,transport,proof,bound,now=now)


@pytest.mark.parametrize("event",sorted(q.FUNCTIONAL_EVENTS)+["agent_ready"])
def test_public_agent_event_cannot_write_functional_journal(event):
    _,_,row,_,_,_=functional_fixture()
    session=SimpleNamespace(get=lambda *a:row)
    with pytest.raises(HTTPException) as exc:
        record_remote_desktop_event(session,client_id=row.client_id,session_id=row.id,event_type=event,details={})
    assert exc.value.status_code==403


def test_functional_observer_never_passes_relay_only(monkeypatch):
    from service1 import clientflow_file_qualification as files
    now,bound,row,start,transport,proof=functional_fixture()
    monkeypatch.setattr(q,"functional_context",lambda *a,**k:bound)
    monkeypatch.setattr(q,"_functional_attempts",lambda *a,**k:[(row,start)])
    journal={q.FUNCTIONAL_TRANSPORT:[transport],q.FUNCTIONAL_PROOF:[]}
    monkeypatch.setattr(files,"events",lambda session,sid,kind:journal.get(kind,[]))
    assert q.observe_functional(None,row.client_id,runtime_commit=bound["runtime_commit"],now=now) is None
    journal[q.FUNCTIONAL_PROOF]=[proof]
    assert q.observe_functional(None,row.client_id,runtime_commit=bound["runtime_commit"],now=now)["input_verified"]
    journal[q.FUNCTIONAL_TRANSPORT]=[]
    with pytest.raises(ValueError):
        q.observe_functional(None,row.client_id,runtime_commit=bound["runtime_commit"],now=now)


@pytest.mark.parametrize("kind", ["rdp", "shout"])
@pytest.mark.parametrize("case", ["failed", "expired", "completed", "human",
    "wrong_client", "wrong_reason", "missing_start", "forged_start", "proof", "not_expired"])
def test_graphical_probe_closure_never_mints_or_overwrites_proof(monkeypatch, kind, case):
    from service1 import clientflow_rd_qualification_binding as lifecycle
    from service1 import clientflow_file_qualification as files
    from service1 import clientflow_managed_rollout as managed
    from service1 import clientflow_visual_shout_qualification as visual
    now,bound,row,start,transport,proof = functional_fixture()
    reason, start_kind, proof_kind = ((q.FUNCTIONAL_REASON,q.FUNCTIONAL_START,q.FUNCTIONAL_PROOF)
        if kind == "rdp" else (visual.REASON,visual.START,visual.PROOF))
    row.user_agent = reason
    row.status = "connected" if kind == "rdp" else "authorized"
    row.disconnected_at = None
    row.close_reason = None
    start.event_type = start_kind
    added, locks = [], []
    journal = {start_kind:[start],proof_kind:[]}
    if case == "expired": now = row.expires_at + timedelta(seconds=1)
    if case == "completed":
        row.status = "disconnected"
        row.close_reason = reason
        journal[proof_kind] = [proof]
    if case == "human": row.requested_by_user_id = 7
    if case == "wrong_client": row.client_id = 43
    if case == "wrong_reason": row.user_agent = "other"
    if case == "missing_start": journal[start_kind] = []
    if case == "forged_start": start.actor_user_id = 7
    if case == "proof": journal[proof_kind] = [proof]
    monkeypatch.setattr(managed,"lock_system_client",lambda session,cid:locks.append(cid))
    monkeypatch.setattr(files,"events",lambda session,sid,event:journal[event])
    session = SimpleNamespace(get=lambda *args:row,add=added.append)
    def close():
        return lifecycle.close_unsuccessful_probe(session,row.id,bound["client_id"],
            probe_reason=reason,now=now,expired_only=case in {"expired","not_expired"})
    if case in {"human","wrong_client","wrong_reason","missing_start","forged_start","proof"}:
        with pytest.raises(ValueError):
            close()
        assert not added
    elif case in {"completed","not_expired"}:
        assert close() is False and not added
        if case == "completed": assert row.close_reason == reason
    else:
        original_expiry = row.expires_at
        assert close() is True
        assert row.status == case and row.expires_at == original_expiry
        assert len(added) == 2 and added[0] is row
        assert added[1].event_type == case and added[1].event_type != proof_kind
        assert added[1].details == {"reason":row.close_reason,"final_status":case}
        assert close() is False and len(added) == 2
    assert locks and set(locks) == {bound["client_id"]}


def test_graphical_expiry_sweep_is_bounded_and_deterministic(monkeypatch):
    from service1 import clientflow_rd_qualification_binding as lifecycle
    from service1 import clientflow_visual_shout_qualification as visual
    now = datetime.now(timezone.utc)
    rows = [("z",5,q.FUNCTIONAL_REASON),("b",3,visual.REASON),("a",3,q.FUNCTIONAL_REASON)]
    calls = []
    def execute(query):
        sql = str(query.compile(compile_kwargs={"literal_binds":True}))
        assert "LIMIT 32" in sql and "requested_by_user_id IS NULL" in sql
        assert q.FUNCTIONAL_REASON in sql and visual.REASON in sql
        assert "expires_at <=" in sql
        return SimpleNamespace(all=lambda:rows)
    def close(session,sid,cid,**kw):
        assert kw["expired_only"] is True and kw["now"] == now
        calls.append((sid,cid,kw["probe_reason"]))
        return True
    monkeypatch.setattr(lifecycle,"close_unsuccessful_probe",close)
    assert lifecycle.expire_graphical_probes(SimpleNamespace(exec=execute),now=now) == 3
    assert calls == [rows[2],rows[1],rows[0]]


@pytest.mark.parametrize("kind", [q.COORDINATED_VIEWER_START, q.COORDINATED_VIEWER_TRANSITION,
                                  q.COORDINATED_VIEWER_CLOSE])
def test_public_agent_event_cannot_mint_coordinated_viewer_journal(kind):
    _,_,row,_=fixture()
    with pytest.raises(HTTPException) as exc:
        record_remote_desktop_event(SimpleNamespace(get=lambda *a:row),
            client_id=42,session_id=row.id,event_type=kind,details={})
    assert exc.value.status_code==403


@pytest.mark.parametrize("damage",["none","wrong_sequence","wrong_request","wrong_seed","wrong_final","missing"])
def test_split_input_completion_is_independently_bound_to_root_cleanup(damage):
    now,bound,row,start,transport,proof=functional_fixture()
    result=proof.details["result"]
    result["input_completed"]={k:result["mapped"][k] for k in ("session_id","request_id","seed_sha256")}
    result["input_completed"].update(type="qualification_completed",sequence=2)
    result["cleaned"]["sequence"]=3
    if damage=="wrong_sequence": result["input_completed"]["sequence"]=True
    if damage=="wrong_request": result["input_completed"]["request_id"]="foreign"
    if damage=="wrong_seed": result["input_completed"]["seed_sha256"]="f"*64
    if damage=="wrong_final": result["cleaned"]["sequence"]=2
    if damage=="missing": del result["input_completed"]
    if damage=="none":
        assert q.verify_functional(row,start,transport,proof,bound,now=now)["physical_cleanup_verified"]
    else:
        with pytest.raises(ValueError):
            q.verify_functional(row,start,transport,proof,bound,now=now)


@pytest.mark.parametrize("damage",["none","late_transport","late_receipt","wrong_disconnected","early_receipt"])
def test_retired_transport_allows_only_bounded_cleanup_receipt(damage):
    now,bound,row,start,transport,proof=functional_fixture()
    retired=row.expires_at-timedelta(seconds=10)
    proof.created_at=retired+timedelta(seconds=30)
    now=proof.created_at
    if damage=="late_transport": retired=row.expires_at+timedelta(seconds=1)
    if damage=="late_receipt": proof.created_at=now=retired+timedelta(seconds=q.CLEANUP_RECEIPT_SECONDS+1)
    if damage=="early_receipt": proof.created_at=now=retired-timedelta(seconds=1)
    row.disconnected_at=retired
    proof.details["transport_retired_at"]=q.utc(retired).isoformat()
    if damage=="wrong_disconnected": row.disconnected_at=retired-timedelta(seconds=1)
    if damage=="none":
        assert q.verify_functional(row,start,transport,proof,bound,now=now)["physical_cleanup_verified"]
    else:
        with pytest.raises(ValueError):
            q.verify_functional(row,start,transport,proof,bound,now=now)


def test_cleanup_receipt_authority_never_reopens_active_grant(monkeypatch):
    import asyncio
    import time
    from service1.routers import remote_desktop_v2 as router
    async def run():
        now=time.monotonic()
        channel=SimpleNamespace(client_id=3,credential_id="credential",token_version=1)
        job=router.FunctionalRdpJob(channel,str(uuid.uuid4()),str(uuid.uuid4()),
            {"client_id":3,"credential_id":"credential","token_version":1},"a"*64,now-1)
        monkeypatch.setattr(router,"FUNCTIONAL_QUALIFICATION_JOBS",{job.session_id:job})
        monkeypatch.setattr(router,"CONTROL_AGENTS",{3:channel})
        job.transport_verified=True
        job.transport_retired_at=datetime.now(timezone.utc)
        job.transport_retired_mono=now-2
        assert not job.completion_owned()
        job.transport_closed.set()
        assert job.completion_owned() and not job.owned() and not job.matches_grant("C"*43)
        job.transport_retired_mono=now
        assert not job.completion_owned()
        job.transport_retired_mono=now-2
        router.CONTROL_AGENTS.clear()
        assert not job.completion_owned()
    asyncio.run(run())


@pytest.mark.parametrize("damage",["none","cooldown","older_coordinated","older_corrupt"])
def test_failed_new_coordinated_attempt_preserves_independent_older_rd_proof(monkeypatch,damage):
    from service1 import clientflow_file_qualification as files
    now,bound,older,start,transport,proof=functional_fixture()
    newer=deepcopy(older)
    newer.id=str(uuid.uuid4())
    newer.status="failed"
    newer.created_at=older.expires_at+timedelta(seconds=q.COOLDOWN_SECONDS)
    newer.expires_at=newer.created_at+timedelta(seconds=q.FUNCTIONAL_SECONDS)
    now=newer.expires_at+timedelta(seconds=1)
    if damage=="cooldown": newer.created_at-=timedelta(seconds=1)
    if damage=="older_corrupt": proof.details["result"]["cleaned"]["cleanup"]="unknown"
    monkeypatch.setattr(q,"functional_context",lambda *a,**k:bound)
    monkeypatch.setattr(q,"_functional_attempts",lambda *a,**k:[(newer,None),(older,start)])
    journal={(older.id,q.FUNCTIONAL_PROOF):[proof],(older.id,q.FUNCTIONAL_TRANSPORT):[transport],
        (older.id,q.COORDINATED_BROWSER_PROOF):[object()] if damage=="older_coordinated" else []}
    monkeypatch.setattr(files,"events",lambda session,sid,kind:journal.get((sid,kind),[]))
    if damage in {"none","older_coordinated"}:
        result=q.observe_functional(None,older.client_id,runtime_commit=bound["runtime_commit"],now=now)
        assert result["session_id"]==older.id and result["physical_cleanup_verified"]
    else:
        with pytest.raises(ValueError):
            q.observe_functional(None,older.client_id,runtime_commit=bound["runtime_commit"],now=now)


@pytest.mark.parametrize("damage", ["none","missing_rd","duplicate_coordinated"])
def test_coordinated_selection_never_substitutes_for_independent_rd(monkeypatch,damage):
    from service1 import clientflow_file_qualification as files
    now,bound,row,start,transport,proof=functional_fixture()
    monkeypatch.setattr(q,"functional_context",lambda *a,**k:bound)
    monkeypatch.setattr(q,"_functional_attempts",lambda *a,**k:[(row,start)])
    journal={q.FUNCTIONAL_TRANSPORT:[transport],q.FUNCTIONAL_PROOF:[proof],
             q.COORDINATED_BROWSER_PROOF:[object()]}
    if damage=="missing_rd": journal[q.FUNCTIONAL_PROOF]=[]
    if damage=="duplicate_coordinated": journal[q.COORDINATED_BROWSER_PROOF].append(object())
    monkeypatch.setattr(files,"events",lambda session,sid,kind:journal.get(kind,[]))
    if damage=="none":
        result=q.observe_functional(None,row.client_id,runtime_commit=bound["runtime_commit"],now=now)
        assert result["session_id"]==row.id and result["input_verified"]
    else:
        with pytest.raises(ValueError):
            q.observe_functional(None,row.client_id,runtime_commit=bound["runtime_commit"],now=now)
