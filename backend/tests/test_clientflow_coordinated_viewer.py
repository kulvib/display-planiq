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


@pytest.mark.parametrize("damage",["none","foreign_generation","foreign_root","short","long","absolute","geometry","forged_actor"])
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
        with pytest.raises(ValueError):
            lane.verify_browser_receipt(value,rows,sid=SID,binding=binding,now=at(200))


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
        (prior,SimpleNamespace(id=generation,state="running"),None))
    monkeypatch.setattr(lane,"append",lambda session,sid,kind,value,rows,**k:appended.append(value))
    value=lane.heartbeat(None,job,ROOT,"desktop_visible:1",now=at(2))
    assert value["generation_id"]==generation
    assert appended==[{"operation":"heartbeat","viewer_id":ROOT,
                       "source":"desktop_visible:1","generation_id":generation}]


@pytest.mark.parametrize("damage",["none","late_lane","wrong_deadline","old_proof","missing_input_completion",
                                  "wrong_tunnel","wrong_disconnected","foreign_proof","changed_media",
                                  "foreign_generation_client","missing_generation","stale_generation",
                                  "no_publication","timing_disagreement"])
def test_durable_coordinated_receipt_uses_retired_relay_not_later_cleanup(monkeypatch,damage):
    from service1 import clientflow_qualification_media_overlap as overlap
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
    session=SimpleNamespace(get=lambda model,key:row if model is lane.RemoteDesktopSession
                            else generation_rows.get(key),add=added.append)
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
    if damage not in {"none","foreign_proof","changed_media"}:
        with pytest.raises(ValueError):
            lane.record_browser_receipt(session,SID,bound,value,now=at(220))
        assert not added
        return
    lane.record_browser_receipt(session,SID,bound,value,now=at(220))
    assert len(added)==1 and added[0].event_type==lane.rd.COORDINATED_BROWSER_PROOF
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
