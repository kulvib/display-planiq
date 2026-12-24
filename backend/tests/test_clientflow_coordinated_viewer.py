from copy import deepcopy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import uuid

import pytest

from service1 import clientflow_coordinated_viewer as lane
from service1 import livestream_v2 as media

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)
SID = str(uuid.uuid4())
ROOT = "cf-viewer-v3-"+"a"*32+"-"+"a"*32
CHILD = "cf-viewer-v3-"+"a"*32+"-"+"b"*32
RESTART = "cf-viewer-v3-"+"c"*32+"-"+"c"*32
BINDING = {"rd": {"client_id": 3}, "livestream": {"client_id": 3},
           "tunnel_id": str(uuid.uuid4()), "deadline": (NOW+timedelta(seconds=360)).isoformat()}


def at(seconds):
    return NOW+timedelta(seconds=seconds)


def viewer(identity=ROOT, source="desktop_visible:1", ended=None, reason=None, created=0, seen=0):
    return SimpleNamespace(viewer_id=identity, source=source, created_at=at(created),
        last_seen_at=at(seen), ended_at=at(ended) if ended is not None else None, end_reason=reason)


def test_machine_identity_never_impersonates_an_ordinary_actor():
    assert lane.principal_key(SID) == "machine_coordinated:"+SID
    assert lane.admit_identity([], ROOT, "desktop_visible:1", now=NOW) is None
    for identity, source in ((CHILD,"desktop_visible:1"), (ROOT,"desktop_hidden:1"),
                             ("arbitrary","desktop_visible:1"), (ROOT,"client_details_livestream")):
        with pytest.raises(ValueError):
            lane.admit_identity([], identity, source, now=NOW)


def test_warm_hidden_resume_and_absolute_restart_are_bounded():
    root = viewer(source="desktop_hidden:2", seen=10)
    assert lane.admit_identity([root], ROOT, "desktop_visible:3", now=at(37)) is root
    with pytest.raises(ValueError):
        lane.admit_identity([root], ROOT, "desktop_visible:1", now=at(37))
    with pytest.raises(ValueError):
        lane.require_retirement([root], ROOT, "desktop_hidden_timeout", now=at(36))
    assert lane.require_retirement([root], ROOT, "desktop_hidden_timeout", now=at(40)) is root
    with pytest.raises(ValueError):
        lane.admit_identity([root], CHILD, "desktop_visible:3", now=at(40))
    root.ended_at, root.end_reason = at(40), "desktop_hidden_timeout"
    assert lane.admit_identity([root], CHILD, "desktop_visible:3", now=at(41)) is None
    with pytest.raises(ValueError):
        lane.admit_identity([root], RESTART, "desktop_visible:3", now=at(41))
    child = viewer(CHILD,"desktop_visible:3",created=41,seen=41)
    with pytest.raises(ValueError):
        lane.require_retirement([root,child], CHILD, "desktop_absolute_timeout", now=at(176))
    assert lane.require_retirement([root,child], CHILD, "desktop_absolute_timeout", now=at(180)) is child
    child.ended_at, child.end_reason = at(180), "desktop_timeout"
    assert lane.admit_identity([root,child], RESTART, "desktop_visible:4", now=at(181)) is None
    with pytest.raises(ValueError):
        lane.admit_identity([root,child,viewer(RESTART,ended=200,reason="leave")],
            "cf-viewer-v3-"+"d"*32+"-"+"d"*32,"desktop_visible:5",now=at(201))


def trace():
    def event(kind, seconds, details):
        return SimpleNamespace(event_type=kind, remote_desktop_session_id=SID,
            actor_user_id=None, credential_id=None, created_at=at(seconds), details=details)
    rows=[event(lane.START,0,{"index":0,"binding":BINDING})]
    for seconds,identity,operation,source in (
        (1,ROOT,"heartbeat","desktop_visible:1"),
        (20,ROOT,"heartbeat","desktop_hidden:2"),
        (47,ROOT,"heartbeat","desktop_visible:3"),
        (50,ROOT,"heartbeat","desktop_hidden:4"),
        (80,ROOT,"leave","desktop_hidden_timeout"),
        (82,CHILD,"heartbeat","desktop_visible:5"),
        (181,CHILD,"leave","desktop_absolute_timeout"),
        (182,RESTART,"heartbeat","desktop_visible:6"),
        (195,RESTART,"leave","qualification_closed"),
    ):
        rows.append(event(lane.TRANSITION,seconds,{"index":len(rows),"viewer_id":identity,
            "operation":operation,"source":source,"generation_id":None}))
    rows.append(event(lane.CLOSE,196,{"index":len(rows),"binding":BINDING}))
    return deepcopy(rows)


def test_server_viewer_trace_is_not_browser_or_physical_proof():
    value=lane.verify_trace(trace(),sid=SID,binding=BINDING,now=at(200))
    assert value["server_viewer_lifecycle_reverified"] is True
    assert value["browser_playback_verified"] is value["tab_visibility_verified"] is False
    assert value["physical_qualification"] is value["promotion_authorized"] is False


@pytest.mark.parametrize("damage", ["warm_replaced","short_too_long","hidden_too_short",
    "early_absolute","foreign_root","forged_actor","wrong_tunnel","no_close","reordered"])
def test_invalid_server_viewer_trace_cannot_be_admitted(damage):
    rows=trace()
    if damage=="warm_replaced": rows[3].details["viewer_id"]=CHILD
    if damage=="short_too_long":
        rows[3].created_at=at(54)
        rows[4].created_at=at(55)
        rows[5].created_at=at(85)
        rows[6].created_at=at(87)
    if damage=="hidden_too_short": rows[5].created_at=at(70)
    if damage=="early_absolute": rows[7].created_at=at(170)
    if damage=="foreign_root": rows[6].details["viewer_id"]=RESTART
    if damage=="forged_actor": rows[1].actor_user_id=7
    if damage=="wrong_tunnel": rows[0].details["binding"]={**BINDING,"tunnel_id":str(uuid.uuid4())}
    if damage=="no_close": rows.pop()
    if damage=="reordered": rows[2],rows[3]=rows[3],rows[2]
    with pytest.raises(ValueError):
        lane.verify_trace(rows,sid=SID,binding=BINDING,now=at(200))


def test_lane_uses_the_production_desktop_timeout_constants():
    assert media.DESKTOP_VIEW_SECONDS == 180
    assert media.DESKTOP_HIDDEN_SECONDS == 30
    assert lane.MAX_LEASES == 3 and lane.MAX_ROOTS == 2


@pytest.mark.parametrize("value", [
    None, [], {}, {"operation":"unknown"}, {"operation":"admit","source":"extra"},
    {"operation":"media","viewer_id":ROOT,"name":"/x","url":"https://example.invalid"},
    {"operation":"heartbeat","viewer_id":ROOT,"source":True},
    {"operation":"leave","viewer_id":ROOT,"source":"x"*129},
])
def test_agent_transport_rejects_noncanonical_request_shape(value):
    from service1.routers import remote_desktop_v2 as broker
    with pytest.raises(ValueError):
        broker._coordinated_request_shape(value)


@pytest.mark.parametrize("damage", ["none","unclaimed","unverified","request","grant",
    "credential","client","session","retired"])
def test_agent_media_grant_is_bound_to_consumed_exact_live_rd_order(monkeypatch, damage):
    import hashlib
    from service1.routers import remote_desktop_v2 as broker
    grant = "C"*43
    request_id = str(uuid.uuid4())
    job = SimpleNamespace(client_id=3, grant_used=damage!="unclaimed",
        transport_verified=damage!="unverified", request_id=request_id,
        grant_sha256=hashlib.sha256(grant.encode("ascii")).hexdigest(),
        matches_credential=lambda cid, version: (cid,version)==("credential",1) and damage!="retired")
    monkeypatch.setattr(broker,"FUNCTIONAL_QUALIFICATION_JOBS",{SID:job})
    monkeypatch.setattr(broker,"verify_remote_desktop_agent_token",lambda *a,**k:
        SimpleNamespace(id="other" if damage=="credential" else "credential",token_version=1))
    args=(None,4 if damage=="client" else 3,"other" if damage=="session" else SID,
          "wrong" if damage=="request" else request_id,
          "D"*43 if damage=="grant" else grant,"token")
    if damage=="none":
        assert broker._coordinated_agent_job(*args) is job
    else:
        with pytest.raises(ValueError):
            broker._coordinated_agent_job(*args)


def test_agent_route_dispatch_never_returns_internal_binding(monkeypatch):
    from service1.routers import remote_desktop_v2 as broker
    import json
    committed=[]
    job=SimpleNamespace(owned=lambda:True)
    class DB:
        def __enter__(self): return self
        def __exit__(self,*args): pass
        def commit(self): committed.append(True)
    monkeypatch.setattr(broker,"Session",lambda _:DB())
    monkeypatch.setattr(broker,"_coordinated_agent_job",lambda *args:job)
    monkeypatch.setattr(lane,"admit",lambda session,actual,**kw:{"private":"not exported"})
    raw,mime=broker._coordinated_agent_operation(3,SID,"request","grant","token",{"operation":"admit"})
    assert json.loads(raw)=={"admitted":True} and mime=="application/json" and committed==[True]
    monkeypatch.setattr(lane,"read_live_media",lambda *args,**kw:(b"exact","video/mp2t"))
    assert broker._coordinated_agent_operation(3,SID,"request","grant","token",
        {"operation":"media","viewer_id":ROOT,"name":"segment.ts"})==(b"exact","video/mp2t")
    retired=[]
    def unavailable(*a,**k):
        raise ValueError("Current media lane not eligible")
    monkeypatch.setattr(lane,"current_lane",unavailable)
    monkeypatch.setattr(lane,"close",lambda session,cid,sid,**kw:retired.append((cid,sid)))
    raw,mime=broker._coordinated_agent_operation(3,SID,"request","grant","token",{"operation":"close"})
    assert json.loads(raw)=={"closed":True} and mime=="application/json"
    assert retired==[(3,SID)] and committed==[True,True,True]
    job.owned=lambda:False
    with pytest.raises(ValueError):
        broker._coordinated_agent_operation(3,SID,"request","grant","token",{"operation":"admit"})
    assert committed==[True,True,True]


@pytest.mark.parametrize("damage",["none","foreign_generation","foreign_root","short","long","absolute","geometry","forged_actor","short_skew","long_skew","absolute_skew"])
def test_browser_receipt_is_correlated_but_not_physical_authority(damage):
    binding=deepcopy(BINDING)
    binding["rd"]["physical_display"]={"width":2560,"height":1080}
    rows=trace()
    rows[0].details["binding"]=rows[-1].details["binding"]=binding
    generations=[str(uuid.uuid4()) for _ in range(3)]
    for row in rows:
        if row.event_type==lane.TRANSITION and row.details["operation"]=="heartbeat":
            row.details["generation_id"]=generations[[ROOT,CHILD,RESTART].index(row.details["viewer_id"])]
    value={"root":ROOT,"child":CHILD,"restart":RESTART,"generations":generations.copy(),
        "video_geometry":{"width":1280,"height":540},"short_hidden_ms":26000,
        "long_hidden_ms":30000,"absolute_ms":180000}
    if damage=="foreign_generation": value["generations"][1]=str(uuid.uuid4())
    if damage=="foreign_root": value["root"]=RESTART
    if damage=="short_skew": rows[2].created_at=at(17)
    if damage=="long_skew": value["long_hidden_ms"]=33001
    if damage=="absolute_skew": value["absolute_ms"]=183001
    if damage=="short": value["short_hidden_ms"]=30000
    if damage=="long": value["long_hidden_ms"]=28000
    if damage=="absolute": value["absolute_ms"]=170000
    if damage=="geometry": value["video_geometry"]={"width":1280,"height":720}
    if damage=="forged_actor": rows[1].actor_user_id=7
    if damage=="none":
        result=lane.verify_browser_receipt(value,rows,sid=SID,binding=binding,now=at(200))
        assert result=={"browser_receipt_matches_server":True,"physical_qualification":False,
                        "promotion_authorized":False,"deployment_authorized":False}
    else:
        with pytest.raises(lane.ReceiptRejected) as denied:
            lane.verify_browser_receipt(value,rows,sid=SID,binding=binding,now=at(200))
        expected = {"short":"short_hidden_range", "long":"long_hidden_range",
                    "absolute":"absolute_range", "short_skew":"short_hidden_skew",
                    "long_skew":"long_hidden_skew", "absolute_skew":"absolute_skew"}
        if damage in expected:
            assert denied.value.stage == expected[damage]
            assert str(denied.value) == "Coordinated receipt rejected"


def test_generation_publication_is_journaled_without_faking_visibility(monkeypatch):
    generation=str(uuid.uuid4())
    history=trace()[:2]
    prior=viewer(source="desktop_visible:1")
    prior.principal_key=lane.principal_key(SID)
    job=SimpleNamespace(client_id=3,session_id=SID)
    appended=[]
    monkeypatch.setattr(lane,"current_lane",lambda *a,**k:(BINDING,history))
    monkeypatch.setattr(lane,"viewer_rows",lambda *a,**k:[prior])
    monkeypatch.setattr(lane.media,"viewer_heartbeat",lambda *a,**k:
        (prior,SimpleNamespace(id=generation,state="running",created_at=at(1)),None))
    monkeypatch.setattr(lane,"append",lambda session,sid,kind,value,rows,**k:appended.append(value))
    value=lane.heartbeat(None,job,ROOT,"desktop_visible:1",now=at(2))
    assert value["generation_id"]==generation
    assert appended==[{"operation":"heartbeat","viewer_id":ROOT,
                       "source":"desktop_visible:1","generation_id":generation}]


@pytest.mark.parametrize("damage",["none","v2_window","late_lane","wrong_deadline","old_proof","missing_input_completion",
                                  "wrong_tunnel","wrong_disconnected","foreign_proof","changed_media",
                                  "foreign_generation_client","missing_generation","stale_generation",
                                  "no_publication","timing_disagreement"])
def test_durable_coordinated_receipt_uses_retired_relay_not_later_cleanup(monkeypatch,damage):
    from service1 import clientflow_qualification_media_overlap as overlap
    monkeypatch.setattr(lane, "_receipt_time", lambda: at(220))
    bound={k:"exact-"+k for k in overlap.SHARED}
    bound.update(client_id=3,runtime_commit="c"*40,
                 physical_display={"width":2560,"height":1080})
    binding={"rd":bound,"livestream":{k:bound[k] for k in overlap.SHARED},
             "tunnel_id":str(uuid.uuid4()),"deadline":at(360).isoformat()}
    rows=trace()
    rows[0].details["binding"]=rows[-1].details["binding"]=binding
    generations=[str(uuid.uuid4()) for _ in range(3)]
    for event in rows:
        if event.event_type==lane.TRANSITION and event.details["operation"]=="heartbeat":
            event.details["generation_id"]=generations[[ROOT,CHILD,RESTART].index(event.details["viewer_id"])]
    value={"root":ROOT,"child":CHILD,"restart":RESTART,"generations":generations,
           "video_geometry":{"width":1280,"height":540},"short_hidden_ms":26000,
           "long_hidden_ms":30000,"absolute_ms":180000}
    transport=SimpleNamespace(id=binding["tunnel_id"],created_at=at(0))
    proof=SimpleNamespace(id=str(uuid.uuid4()),created_at=at(210),
        details={"transport_retired_at":at(197).isoformat(),"result":{"input_completed":{}}})
    row=SimpleNamespace(id=SID,expires_at=at(360),disconnected_at=at(197))
    added=[]
    generation_rows={ident:SimpleNamespace(id=ident,client_id=3,state="stopped",
        error_code=None,created_at=at(start),started_at=at(start+1),
        last_manifest_at=at(start+2),last_upload_at=at(start+3),last_sequence=3)
        for ident,start in zip(generations,(1,82,182))}
    transaction=SimpleNamespace(is_active=True)
    session=SimpleNamespace(get=lambda model,key:row if model is lane.RemoteDesktopSession
                            else generation_rows.get(key),add=added.append,
                            get_transaction=lambda:transaction)
    monkeypatch.setattr(lane.managed,"lock_system_client",lambda *a:None)
    monkeypatch.setattr(lane.rd,"functional_context",lambda *a,**k:bound)
    monkeypatch.setattr(lane.marker,"context",lambda *a,**k:binding["livestream"])
    monkeypatch.setattr(overlap,"journal",lambda *a,**k:(transport,proof))
    monkeypatch.setattr(lane,"journal",lambda *a:rows)
    monkeypatch.setattr(lane,"events",lambda *a:added.copy())
    if damage=="late_lane":
        proof.details["transport_retired_at"]=at(195).isoformat()
        row.disconnected_at=at(195)
    if damage=="wrong_deadline": binding["deadline"]=at(361).isoformat()
    if damage=="old_proof": del proof.details["transport_retired_at"]
    if damage=="missing_input_completion": del proof.details["result"]["input_completed"]
    if damage=="wrong_tunnel": binding["tunnel_id"]=str(uuid.uuid4())
    if damage=="wrong_disconnected": row.disconnected_at=at(198)
    if damage=="foreign_generation_client": generation_rows[generations[0]].client_id=4
    if damage=="missing_generation": del generation_rows[generations[0]]
    if damage=="stale_generation": generation_rows[generations[0]].created_at=at(-1)
    if damage=="no_publication": generation_rows[generations[0]].last_manifest_at=None
    if damage=="timing_disagreement": value["long_hidden_ms"]=37000
    if damage=="v2_window":
        bound["credential_id"]="rd-credential"
        value.update(schema_version=2,short_hidden_ms=27200,
                     short_hidden_bounds_ms={"minimum":27100,"maximum":27200})
    if damage not in {"none","foreign_proof","changed_media","v2_window"}:
        with pytest.raises(ValueError):
            lane.record_browser_receipt(session,SID,bound,value,now=at(220))
        assert not added
        return
    lane.record_browser_receipt(session,SID,bound,value,now=at(220))
    assert len(added)==1 and added[0].event_type==lane.rd.COORDINATED_BROWSER_PROOF
    if damage=="v2_window":
        functional={**bound,"session_id":SID}
        windows={}
        for field in ("deployment_id","boot_id","credential_id","runtime_commit"):
            with pytest.raises(ValueError):
                lane.observe_browser_receipt(session,3,{**functional,field:"foreign"},
                    runtime_commit=bound["runtime_commit"],now=at(221),windows=windows)
            assert not windows
        result=lane.observe_browser_receipt(session,3,functional,
            runtime_commit=bound["runtime_commit"],now=at(221),windows=windows)
        assert windows == {SID:(generations[1],at(82),at(181))}
        assert result["bounded_short_tab_switch_reverified"] is True
        assert result["physical_qualification"] is False
        return
    if damage=="foreign_proof":
        added[0].details["rd_proof_id"]=str(uuid.uuid4())
        with pytest.raises(ValueError):
            lane.observe_browser_receipt(session,3,{"session_id":SID},runtime_commit=bound["runtime_commit"],now=at(221))
    else:
        if damage=="changed_media":
            monkeypatch.setattr(lane.marker,"context",lambda *a,**k:None)
        observed=lane.observe_browser_receipt(session,3,{"session_id":SID},
            runtime_commit=bound["runtime_commit"],now=at(221))
        if damage=="changed_media":
            assert observed is None
        else:
            assert observed=={"browser_receipt_matches_server":True,"physical_qualification":False,
                              "promotion_authorized":False,"deployment_authorized":False}


@pytest.mark.parametrize("damage", ["none","root","starting","hidden","missing_root","foreign_child",
                                  "wrong_retirement","retired_child","late","restart"])
def test_control_room_hint_is_only_for_running_resumed_child_with_remaining_budget(damage):
    root=viewer(ROOT,ended=60,reason="desktop_hidden_timeout")
    child=viewer(CHILD,source="desktop_visible:3",created=62,seen=70)
    rows=[root,child]
    identity,source,state,now=CHILD,"desktop_visible:3","running",at(70)
    if damage=="root": identity=ROOT
    if damage=="starting": state="starting"
    if damage=="hidden": source="desktop_hidden:4"
    if damage=="missing_root": rows=[child]
    if damage=="foreign_child": child.viewer_id=RESTART
    if damage=="wrong_retirement": root.end_reason="leave"
    if damage=="retired_child": child.ended_at=at(69)
    if damage=="late": now=at(105)
    if damage=="restart": rows.append(viewer(RESTART,created=180))
    result=lane.control_room_window(rows,identity,source,state,now=now)
    assert result==(35 if damage=="none" else 0)


def test_control_room_hint_is_exact_job_and_client_scoped(monkeypatch):
    from service1.routers import remote_desktop_v2 as rd
    job=SimpleNamespace(client_id=3,owned=lambda:True,transport_verified=True,
                        transport_closed=SimpleNamespace(is_set=lambda:False),control_read_until=135.0)
    monkeypatch.setattr(rd,"FUNCTIONAL_QUALIFICATION_JOBS",{SID:job})
    monkeypatch.setattr(rd.time,"monotonic",lambda:100.0)
    assert rd.coordinated_control_read_ready(3) is True
    assert rd.coordinated_control_read_ready(4) is False
    job.transport_verified=False
    assert rd.coordinated_control_read_ready(3) is False
    job.transport_verified=True
    job.transport_closed.is_set=lambda:True
    assert rd.coordinated_control_read_ready(3) is False
    job.transport_closed.is_set=lambda:False
    job.owned=lambda:False
    assert rd.coordinated_control_read_ready(3) is False
    job.owned=lambda:True
    monkeypatch.setattr(rd.time,"monotonic",lambda:135.0)
    assert rd.coordinated_control_read_ready(3) is False


def test_status_presence_hint_uses_existing_authenticated_hot_path_only(monkeypatch):
    from service1.routers import shared_domain as shared, remote_desktop_v2 as rd
    called=[]
    monkeypatch.setattr(shared,"verify_shared_agent_wake_token",
                        lambda token,**kw:called.append(("auth",kw["domain"],kw["client_id"])))
    monkeypatch.setattr(shared,"touch_presence",lambda domain,cid:called.append(("touch",domain,cid)) or 123)
    monkeypatch.setattr(rd,"coordinated_control_read_ready",lambda cid:called.append(("hint",cid)) or True)
    def no_db(*a,**k):
        raise AssertionError("Presence must remain DB-free")
    monkeypatch.setattr(shared,"Session",no_db)
    result=shared._agent_presence("status",3,"token")
    assert result=={"ok":True,"client_id":3,"domain":"status","observed_at":123,
                    "control_room_qualification_ready":True}
    assert called==[("auth","status",3),("touch","status",3),("hint",3)]
    called.clear()
    result=shared._agent_presence("display",3,"token")
    assert result=={"ok":True,"client_id":3,"domain":"display","observed_at":123}
    assert called==[("auth","display",3),("touch","display",3)]


@pytest.mark.parametrize("damage", ["none","foreign_generation","early_read","late_read",
                                  "no_manifest_advance","missing_child","missing_retirement"])
def test_control_pair_requires_exact_resumed_child_generation_and_interval(damage):
    rows=trace()
    generation=str(uuid.uuid4())
    value={"child":CHILD,"generations":[str(uuid.uuid4()),generation,str(uuid.uuid4())]}
    for event in rows:
        if event.event_type==lane.TRANSITION and event.details["viewer_id"]==CHILD:
            event.details["generation_id"]=generation
    first={"sampled_at":at(90).isoformat(),"media":{"generation_id":generation}}
    last={"sampled_at":at(155).isoformat(),"media":{"generation_id":generation,
                                                  "last_manifest_at":at(150).isoformat()}}
    if damage=="foreign_generation": last["media"]["generation_id"]=str(uuid.uuid4())
    if damage=="early_read": first["sampled_at"]=at(81).isoformat()
    if damage=="late_read": last["sampled_at"]=at(182).isoformat()
    if damage=="no_manifest_advance": last["media"]["last_manifest_at"]=at(89).isoformat()
    if damage=="missing_child": rows=[row for row in rows if row.details.get("viewer_id")!=CHILD]
    if damage=="missing_retirement":
        rows=[row for row in rows if row.details.get("source")!="desktop_absolute_timeout"]
    assert lane.control_pair_in_child_window(value,rows,first,last)==(damage=="none")


def test_first_viewer_journal_cannot_precede_production_generation_creation(monkeypatch):
    # Simulate the real nested production calls: viewer_heartbeat assigns
    # its own UTC timestamp and request_start creates a generation later.
    # No extra heartbeat or phase change should be needed to prove creation.
    received=at(1)
    created=received+timedelta(microseconds=500)
    first=viewer(created=1,seen=1)
    first.principal_key=lane.principal_key(SID)
    generation=SimpleNamespace(id=str(uuid.uuid4()),client_id=3,state="running",
        error_code=None,created_at=created,started_at=at(2),
        last_manifest_at=at(3),last_upload_at=at(4),last_sequence=1)
    rows=trace()[:1]
    job=SimpleNamespace(client_id=3,session_id=SID)
    monkeypatch.setattr(lane,"current_lane",lambda *a,**k:(BINDING,rows))
    monkeypatch.setattr(lane,"viewer_rows",lambda *a,**k:[])
    monkeypatch.setattr(lane.media,"viewer_heartbeat",lambda *a,**k:(first,generation,None))
    session=SimpleNamespace(add=rows.append,flush=lambda:None,get=lambda *a:generation)
    lane.heartbeat(session,job,ROOT,"desktop_visible:1",now=received)
    assert rows[-1].details["generation_id"]==generation.id
    assert lane.utc(rows[-1].created_at)==created
    lane.append(session,SID,lane.CLOSE,{"binding":BINDING},rows,now=at(5))
    lane.verify_generation_history(session,{"generations":[generation.id]},rows,client_id=3,now=at(6))
    # The original pre-mutation timestamp must still be rejected.
    rows[1].created_at=received
    with pytest.raises(ValueError):
        lane.verify_generation_history(session,{"generations":[generation.id]},rows,client_id=3,now=at(6))


def test_close_journal_cannot_precede_actual_owned_viewer_retirement(monkeypatch):
    rows=trace()[:2]
    owned=viewer()
    ended=at(3)+timedelta(microseconds=500)
    monkeypatch.setattr(lane.managed,"lock_system_client",lambda *a:None)
    monkeypatch.setattr(lane,"journal",lambda *a:rows)
    monkeypatch.setattr(lane,"viewer_rows",lambda *a:[owned])
    def leave(*a,**k):
        owned.ended_at=ended
        return owned
    monkeypatch.setattr(lane.media,"viewer_leave",leave)
    session=SimpleNamespace(add=rows.append,flush=lambda:None)
    lane.close(session,3,SID,now=at(3))
    assert rows[-1].event_type==lane.CLOSE
    assert lane.utc(rows[-1].created_at)==ended


@pytest.mark.parametrize("damage", ["none","too_short","cutoff","reversed","bool",
    "point","unknown_field","missing_bounds","unknown_version","legacy_with_bounds","server_disagrees"])
def test_versioned_bounded_visibility_requires_real_server_chronology(damage):
    binding=deepcopy(BINDING)
    binding["rd"]["physical_display"]={"width":2560,"height":1080}
    rows=trace()
    rows[0].details["binding"]=rows[-1].details["binding"]=binding
    generations=[str(uuid.uuid4()) for _ in range(3)]
    for row in rows:
        if row.event_type==lane.TRANSITION and row.details["operation"]=="heartbeat":
            row.details["generation_id"]=generations[[ROOT,CHILD,RESTART].index(row.details["viewer_id"])]
    value={"schema_version":2,"root":ROOT,"child":CHILD,"restart":RESTART,"generations":generations,
        "video_geometry":{"width":1280,"height":540},"short_hidden_ms":27200,
        "short_hidden_bounds_ms":{"minimum":27100,"maximum":27200},
        "long_hidden_ms":30000,"absolute_ms":180000}
    bounds=value["short_hidden_bounds_ms"]
    if damage=="too_short": bounds["minimum"]=26999
    if damage=="cutoff": bounds["maximum"]=value["short_hidden_ms"]=30000
    if damage=="reversed": bounds["minimum"]=27300
    if damage=="bool": bounds["minimum"]=True
    if damage=="point": value["short_hidden_ms"]=27100
    if damage=="unknown_field": bounds["extra"]=1
    if damage=="missing_bounds": value.pop("short_hidden_bounds_ms")
    if damage=="unknown_version": value["schema_version"]=3
    if damage=="legacy_with_bounds": value.pop("schema_version")
    if damage=="server_disagrees": rows[2].created_at=at(24)
    if damage=="none":
        result=lane.verify_browser_receipt(value,rows,sid=SID,binding=binding,now=at(200))
        assert result=={"browser_receipt_matches_server":True,
            "coordinated_browser_receipt_version":2,"bounded_short_tab_switch_reverified":True,
            "physical_qualification":False,"promotion_authorized":False,"deployment_authorized":False}
    else:
        with pytest.raises(ValueError):
            lane.verify_browser_receipt(value,rows,sid=SID,binding=binding,now=at(200))


def test_execution_observation_is_exact_and_expires(monkeypatch):
    from service1 import clientflow_qualification_installation as installation
    from scripts import clientflow_qualification_live_runtime as runtime

    commit = "a"*40
    monkeypatch.setenv("RENDER_GIT_COMMIT", commit)
    tx = SimpleNamespace(is_active=True)
    session = SimpleNamespace(get_transaction=lambda: tx)
    resolved = (object(), object())
    live = [{"state": "PASS"}]
    calls = []

    def resolve(actual, client_id, *, execution):
        assert actual is session and client_id == 3 and execution is True
        calls.append("resolve")
        return resolved

    def observe(actual, client_id, policy, now, *, execution_observation):
        assert actual is session and client_id == 3 and policy is resolved[1]
        assert now == NOW and execution_observation is True
        calls.append("live")
        return live

    monkeypatch.setattr(installation, "resolve", resolve)
    monkeypatch.setattr(runtime, "observe_live_runtime", observe)
    scope = dict(runtime_commit=commit, now=NOW, execution=True)
    with installation.ExecutionObservation(session, 3, commit, NOW) as evidence:
        for _ in range(5):
            assert evidence.installation(session, 3, **scope) is resolved
            assert evidence.live(session, 3, **scope) is live
        assert calls == ["resolve", "live"]
        for wrong_session, wrong_client, wrong_scope in (
            (object(), 3, scope),
            (session, 4, scope),
            (session, 3, {**scope, "now": at(1)}),
            (session, 3, {**scope, "runtime_commit": "b"*40}),
            (session, 3, {**scope, "execution": False}),
        ):
            with pytest.raises(ValueError, match="scope differs"):
                evidence.live(wrong_session, wrong_client, **wrong_scope)
        tx.is_active = False
        with pytest.raises(ValueError, match="scope differs"):
            evidence.live(session, 3, **scope)
        tx.is_active = True
        with monkeypatch.context() as mp:
            mp.setattr(session, "get_transaction", lambda: SimpleNamespace(is_active=True))
            with pytest.raises(ValueError, match="scope differs"):
                evidence.live(session, 3, **scope)
    with pytest.raises(ValueError, match="scope differs"):
        evidence.live(session, 3, **scope)
    with installation.ExecutionObservation(session, 3, commit, NOW) as next_request:
        next_request.live(session, 3, **scope)
    assert calls == ["resolve", "live", "resolve", "live"]


def test_admission_shares_only_locked_execution_observation(monkeypatch):
    from service1 import clientflow_qualification_installation as installation
    from scripts import clientflow_qualification_live_runtime as runtime

    commit = "a"*40
    monkeypatch.setenv("RENDER_GIT_COMMIT", commit)
    tx = SimpleNamespace(is_active=True)
    session = SimpleNamespace(get_transaction=lambda: tx)
    job = SimpleNamespace(client_id=3, session_id=SID,
        bound={"runtime_commit": commit, "deployment_id": "d", "boot_id": "b"})
    calls = []
    observed = []
    resolved = (object(), object())
    live = [{"state": "PASS"}]
    monkeypatch.setattr(lane.managed, "lock_system_client", lambda *a: calls.append("lock"))
    monkeypatch.setattr(installation, "resolve", lambda *a, **k: (calls.append("resolve"), resolved)[1])
    monkeypatch.setattr(runtime, "observe_live_runtime", lambda *a, **k: (calls.append("live"), live)[1])

    def sample(actual, *, now, observation):
        assert actual is session and now == NOW
        observed.append(observation)
        opts = dict(runtime_commit=commit, now=now, execution=True)
        assert observation.installation(session, 3, **opts) is resolved
        assert observation.live(session, 3, **opts) is live

    def relay(actual, actual_job, *, now, observation):
        assert actual_job is job
        sample(actual, now=now, observation=observation)
        return None, BINDING

    def marker(actual, client, *, runtime_commit, now, execution, observation):
        assert client == 3 and runtime_commit == commit and execution is True
        sample(actual, now=now, observation=observation)
        return {"actual_browser_frames_verified": True, "expected_content_verified": True,
                "deployment_id": "d", "boot_id": "b"}

    monkeypatch.setattr(lane, "exact_relay", relay)
    monkeypatch.setattr(lane.marker, "observe", marker)
    monkeypatch.setattr(lane.managed, "require_quiescent_release_authority",
                        lambda *a, **k: calls.append("quiescence"))
    monkeypatch.setattr(lane, "journal", lambda *a: [])
    monkeypatch.setattr(lane.marker, "has_active_job", lambda *a: False)
    monkeypatch.setattr(lane.media, "explicit_stop_latched", lambda *a: False)
    monkeypatch.setattr(lane, "exclusive", lambda *a, **k: calls.append("exclusive"))
    monkeypatch.setattr(lane, "viewer_rows", lambda *a: [])
    monkeypatch.setattr(lane.media, "current_generation", lambda *a: None)
    monkeypatch.setattr(lane, "append", lambda *a, **k: calls.append("append"))
    assert lane.admit(session, job, now=NOW) == BINDING
    assert observed[0] is observed[1]
    assert calls == ["lock", "resolve", "live", "quiescence", "exclusive", "append"]
    with pytest.raises(ValueError, match="scope differs"):
        observed[0].live(session, 3, runtime_commit=commit, now=NOW, execution=True)
    monkeypatch.setattr(lane.marker, "observe", lambda *a, **k: None)
    with pytest.raises(ValueError, match="Independent decoded marker proof required"):
        lane.admit(session, job, now=NOW)
    assert calls.count("append") == 1


@pytest.mark.parametrize("damage,stage", [
    ("none", None), ("lane", "lane"), ("viewer", "viewer_identity"),
    ("expired", "viewer_deadline"), ("count", "viewer_count"),
    ("generation", "running_generation"), ("manifest_missing", "manifest_read"),
    ("manifest_generation", "manifest_generation"), ("name", "media_name"),
    ("membership", "manifest_membership"), ("media_missing", "media_read"),
    ("recheck_missing", "manifest_recheck_read"),
    ("recheck_generation", "manifest_recheck_generation"),
])
def test_media_denials_report_fixed_stage_without_request_data(monkeypatch, tmp_path, caplog, damage, stage):
    import logging
    from service1.routers.livestream_media import bind_manifest_generation

    generation = str(uuid.uuid4())
    other = str(uuid.uuid4())
    name = f"g-{generation}-segment-000000001.ts"
    old = f"g-{generation}-segment-000000000.ts"
    private = "private-test-value"
    manifest = tmp_path / "index.m3u8"
    payload = (f"#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:1\n"
               f"#EXT-X-MEDIA-SEQUENCE:1\n#EXTINF:1.0,\n{name}\n").encode("ascii")
    bound = bind_manifest_generation(payload, generation)
    changed = bind_manifest_generation(payload, other)
    if damage != "manifest_missing":
        manifest.write_bytes(changed if damage == "manifest_generation" else bound)
    if damage != "media_missing":
        (tmp_path / name).write_bytes(b"synthetic-video")
    (tmp_path / old).write_bytes(b"retired-video")

    def lane_guard(*args, **kwargs):
        if damage == "lane":
            raise ValueError(private)
        return (2 if damage == "count" else 1), []

    monkeypatch.setattr(lane, "current_lane", lane_guard)
    row = viewer(ended=0 if damage == "viewer" else None,
                 created=-200 if damage == "expired" else 0)
    inventories = []
    monkeypatch.setattr(lane, "viewer_rows", lambda *args: inventories.append(1) or [row])
    monkeypatch.setattr(media, "active_viewer_count", lambda *args: pytest.fail("duplicate count"))
    monkeypatch.setattr(media, "current_generation", lambda *args: SimpleNamespace(
        id=generation, state="stopped" if damage == "generation" else "running"))
    monkeypatch.setattr(lane, "safe_client_dir", lambda cid: str(tmp_path))
    read = lane.marker.read_regular

    def read_with_rollover(directory, filename, maximum):
        result = read(directory, filename, maximum)
        if filename == name:
            if damage == "recheck_missing":
                manifest.unlink()
            elif damage == "recheck_generation":
                manifest.write_bytes(changed)
        return result

    monkeypatch.setattr(lane.marker, "read_regular", read_with_rollover)
    job = SimpleNamespace(client_id=3, session_id=SID)
    requested = private if damage == "name" else old if damage == "membership" else name
    with caplog.at_level(logging.WARNING, logger=lane.__name__):
        if stage is None:
            assert lane.read_live_media(None, job, ROOT, requested, now=NOW) == (
                b"synthetic-video", "video/mp2t")
            assert lane.read_live_media(None, job, ROOT, "index.m3u8", now=NOW) == (
                bound, "application/vnd.apple.mpegurl")
            assert inventories == [1, 1]
        else:
            with pytest.raises((ValueError, OSError)):
                lane.read_live_media(None, job, ROOT, requested, now=NOW)

    records = [r for r in caplog.records if "clientflow_coordinated_media_denied" in r.message]
    if stage is None:
        assert not records
    else:
        assert len(records) == 1
        assert records[0].levelno == logging.WARNING
        assert records[0].message.startswith(
            f"clientflow_coordinated_media_denied kind=media stage={stage} elapsed_ms=")
        assert not records[0].exc_info
        assert all(value not in records[0].message for value in (private, ROOT, SID, name, generation))


def test_coordinated_denied_phase_is_visible_at_warning_without_exception_details(caplog):
    import logging
    error = ValueError("private-test-value")
    with caplog.at_level(logging.WARNING, logger=lane.__name__):
        with pytest.raises(ValueError) as caught:
            with lane._timed("live_lane_binding"):
                raise error
    assert caught.value is error
    assert len(caplog.records) == 1
    assert caplog.records[0].message.startswith(
        "clientflow_coordinated_phase phase=live_lane_binding outcome=denied elapsed_ms=")
    assert "private-test-value" not in caplog.text
    assert caplog.records[0].exc_info is None


def test_rotated_manifest_membership_is_exact_viewer_generation_and_time_bounded(monkeypatch,tmp_path):
    from service1.routers.livestream_media import bind_manifest_generation

    tick=[0.]
    window=lane.ManifestReadWindow(clock=lambda:tick[0])
    monkeypatch.setattr(lane,"_manifest_reads",window)
    generation=str(uuid.uuid4())
    name=f"g-{generation}-segment-000000001.ts"
    newer=f"g-{generation}-segment-000000002.ts"
    unrelated=f"g-{generation}-segment-000000000.ts"
    def publish(segment,sequence):
        payload=(f"#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:1\n"
                 f"#EXT-X-MEDIA-SEQUENCE:{sequence}\n#EXTINF:1.0,\n{segment}\n").encode("ascii")
        (tmp_path/"index.m3u8").write_bytes(bind_manifest_generation(payload,generation))
    for file in (name,newer,unrelated):
        (tmp_path/file).write_bytes(b"synthetic-video")
    publish(name,1)
    monkeypatch.setattr(lane,"current_lane",lambda *a,**k:(1, []))
    getter=[viewer()]
    monkeypatch.setattr(lane,"viewer_rows",lambda *a:getter)
    monkeypatch.setattr(media,"active_viewer_count",lambda *a:1)
    monkeypatch.setattr(media,"current_generation",
        lambda *a:SimpleNamespace(id=generation,state="running"))
    monkeypatch.setattr(lane,"safe_client_dir",lambda cid:str(tmp_path))
    job=SimpleNamespace(client_id=3,session_id=SID)
    lane.read_live_media(None,job,ROOT,"index.m3u8",now=NOW)
    publish(newer,2)
    tick[0]=1.
    assert lane.read_live_media(None,job,ROOT,name,now=NOW)==(b"synthetic-video","video/mp2t")
    with pytest.raises(ValueError):
        lane.read_live_media(None,job,ROOT,unrelated,now=NOW)
    # Another real lane or viewer may not inherit the previous manifest.
    assert not window.permits((3,SID,CHILD,generation),name)
    assert not window.permits((3,str(uuid.uuid4()),ROOT,generation),name)
    assert not window.permits((3,SID,ROOT,str(uuid.uuid4())),name)
    tick[0]=window.TTL
    with pytest.raises(ValueError):
        lane.read_live_media(None,job,ROOT,name,now=NOW)
    publish(name,1)
    lane.read_live_media(None,job,ROOT,"index.m3u8",now=NOW)
    publish(newer,2)
    window.retire(3,SID,ROOT)
    with pytest.raises(ValueError):
        lane.read_live_media(None,job,ROOT,name,now=NOW)


def test_running_requires_live_bound_manifest_before_player_start(monkeypatch, tmp_path):
    generation = SimpleNamespace(id=str(uuid.uuid4()), state="running", last_manifest_at=None)
    monkeypatch.setattr(lane, "safe_client_dir", lambda _: str(tmp_path))
    from service1.routers.livestream_media import bind_manifest_generation
    assert lane.playback_state(3, None) is None
    assert lane.playback_state(3, generation) == "starting"
    generation.last_manifest_at = NOW
    assert lane.playback_state(3, generation) == "starting"
    playlist = tmp_path / "index.m3u8"
    for ident in (str(uuid.uuid4()), generation.id):
        name = f"g-{ident}-segment-000000001.ts"
        playlist.write_bytes(bind_manifest_generation(
            f"#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXTINF:1.0,\n{name}\n".encode(), ident))
        assert lane.playback_state(3, generation) == ("running" if ident == generation.id else "starting")
    playlist.unlink()
    assert lane.playback_state(3, generation) == "starting"


def test_live_lane_checks_one_inventory_per_request(monkeypatch):
    from contextlib import nullcontext
    calls = []
    job = SimpleNamespace(client_id=3, session_id=SID, bound={"runtime_commit":"c"*40})
    session = SimpleNamespace(exec=lambda stmt: SimpleNamespace(first=lambda: None))
    monkeypatch.setattr(lane.managed, "lock_system_client", lambda *a: calls.append("lock"))
    monkeypatch.setattr(lane, "ExecutionObservation", lambda *a: nullcontext())
    monkeypatch.setattr(lane, "exact_relay", lambda *a, **k: (None, BINDING))
    monkeypatch.setattr(lane.managed, "require_quiescent_release_authority",
                        lambda *a, **k: calls.append(("batch", k["batch"])))
    monkeypatch.setattr(lane, "journal", lambda *a: trace()[:2])
    monkeypatch.setattr(lane.marker, "has_active_job", lambda *a: False)
    monkeypatch.setattr(media, "explicit_stop_latched", lambda *a: False)
    monkeypatch.setattr(media, "active_viewer_count", lambda *a: calls.append("count") or 1)
    monkeypatch.setattr(media, "ephemeral_viewer_keys", lambda *a, **k: set())
    assert lane.current_lane(session, job, now=NOW)[0] == 1
    assert calls == ["lock", ("batch", True), "count"]
    monkeypatch.setattr(media, "ephemeral_viewer_keys", lambda *a, **k: {("other", "foreign")})
    with pytest.raises(ValueError, match="Foreign Livestream"):
        lane.current_lane(session, job, now=NOW)
    assert calls == ["lock", ("batch", True), "count"] * 2


@pytest.mark.parametrize("blocked", [None, *range(10)])
def test_batched_quiescence_checks_every_blocker_in_one_query(monkeypatch, blocked):
    from service1 import clientflow_retention_reservation as retention
    from sqlalchemy.dialects import postgresql
    order = []
    monkeypatch.setattr(retention, "require_no_pending", lambda *_: order.append("retention"))

    def execute(query):
        if not order or order[-1] != "retention":
            order.append("recovery")
            return SimpleNamespace(all=lambda: [])
        sql = str(query.compile(dialect=postgresql.dialect()))
        assert sql.count("EXISTS (SELECT") >= 10
        assert len(query.selected_columns) == 10
        order.append("checks")
        return SimpleNamespace(one=lambda: tuple(i == blocked for i in range(10)))

    def run():
        lane.managed.require_quiescent_release_authority(SimpleNamespace(exec=execute), now=NOW, batch=True)

    if blocked is None:
        run()
        assert order == ["retention", "checks", "recovery"]
    else:
        with pytest.raises(lane.managed.ManagedRolloutDenied):
            run()
        assert order == ["retention", "checks"]


@pytest.mark.parametrize("first", ["rd", "maintenance"])
def test_periodic_work_never_overlaps_a_live_exercise(monkeypatch, first):
    import asyncio
    from service1 import main, clientflow_qualification_evidence_snapshot as snapshot
    from service1.routers import remote_desktop_v2, terminal

    async def simulate():
        order = []
        entered = asyncio.Event()
        release = asyncio.Event()
        queued = asyncio.Event()
        workload = asyncio.Lock()

        async def hold(name):
            order.append(name)
            if name == first:
                entered.set()
                await release.wait()
            order.append(name+" done")

        async def rd():
            await hold("rd")

        async def noop():
            pass

        async def run(fn):
            if fn is main.observe_machine_qualification_once:
                await hold("maintenance")
            else:
                assert fn is main.maintain_release_inventory_once

        seen = set()
        async def tick(seconds):
            if seconds in seen:
                raise asyncio.CancelledError
            seen.add(seconds)
            if len(seen) == 2:
                queued.set()

        monkeypatch.setattr(main, "asyncio", SimpleNamespace(
            sleep=tick, gather=asyncio.gather, to_thread=run, CancelledError=asyncio.CancelledError))
        monkeypatch.setattr(remote_desktop_v2, "functional_qualification_tick", rd)
        monkeypatch.setattr(remote_desktop_v2, "file_qualification_tick", noop)
        monkeypatch.setattr(terminal, "terminal_qualification_tick", noop)
        monkeypatch.setattr(snapshot, "_refresh_requested", True)
        tasks = {"rd":main.functional_rdp_qualification_loop,
                 "maintenance":main.release_inventory_maintenance_loop}
        second = next(k for k in tasks if k != first)
        a = asyncio.create_task(tasks[first](workload))
        await entered.wait()
        b = asyncio.create_task(tasks[second](workload))
        await queued.wait()
        await asyncio.sleep(0)
        assert order == [first]
        release.set()
        results = await asyncio.gather(a, b, return_exceptions=True)
        assert all(isinstance(exc, asyncio.CancelledError) for exc in results)
        assert order == [first, first+" done", second, second+" done"]
        assert not workload.locked() and not snapshot.take_refresh_request()

    asyncio.run(asyncio.wait_for(simulate(), 5))


def test_receipt_rejects_clock_regression_before_identity_reads(monkeypatch):
    locked = []
    monkeypatch.setattr(lane.managed, "lock_system_client", lambda db, cid: locked.append(cid))
    monkeypatch.setattr(lane, "_receipt_time", lambda: NOW - timedelta(microseconds=1))
    with pytest.raises(lane.ReceiptRejected) as denied:
        lane.record_browser_receipt(None, SID, {"client_id": 3}, {}, now=NOW)
    assert locked == [3] and denied.value.stage == "observation_clock"


@pytest.mark.parametrize("stage", [
    "browser_missing", "client_lock", "completion_authority", "commit", "recorded",
])
def test_optional_receipt_diagnostics_follow_commit_and_never_log_payload(monkeypatch, caplog, stage):
    from service1.routers import remote_desktop_v2 as broker
    from service1 import clientflow_qualification_evidence_snapshot as snapshot

    marker = "sensitive-test-only"
    commits = []
    refreshed = []

    class Transaction:
        def __init__(self, _engine):
            self.name = "browser" if commits else "rd"

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def commit(self):
            if self.name == "browser" and stage == "commit":
                raise RuntimeError(marker)
            commits.append(self.name)

    def verify_rd(db, sid, bound, result, **kw):
        assert result["browser"] == {"presentation": {}}
        assert db.name == "rd"

    def lock(*args):
        raise RuntimeError(marker)

    def check_receipt(db, sid, bound, value, *, now):
        assert commits == ["rd"] and db.name == "browser" and value == {"private": marker}

    monkeypatch.setattr(broker, "Session", Transaction)
    monkeypatch.setattr(lane.rd, "record_functional_success", verify_rd)
    monkeypatch.setattr(snapshot, "request_refresh", lambda: refreshed.append(True))
    if stage == "client_lock":
        monkeypatch.setattr(lane.managed, "lock_system_client", lock)
    else:
        monkeypatch.setattr(lane, "record_browser_receipt", check_receipt)
    job = SimpleNamespace(session_id=SID, bound={"client_id": 3}, transport_retired_at=NOW,
        media_first=None, media_last=None, channel=SimpleNamespace(credential_id=marker, token_version=1),
        completion_owned=lambda: not commits or stage != "completion_authority")
    browser = {"presentation": {}}
    if stage != "browser_missing":
        browser["coordinated"] = {"private": marker}
    with caplog.at_level("INFO"):
        broker._persist_functional_qualification(job, {"browser": browser})
    messages = [record.getMessage() for record in caplog.records
                if "machine_coordinated_browser_" in record.getMessage()]
    if stage == "recorded":
        assert commits == ["rd", "browser"]
        assert messages == ["machine_coordinated_browser_recorded"]
    else:
        assert commits == ["rd"]
        assert messages == ["machine_coordinated_browser_pending stage=" + stage]
    assert refreshed == [True]
    assert marker not in caplog.text and SID not in caplog.text
