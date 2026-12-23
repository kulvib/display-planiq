"""Exact snapshot, generation and browser-result boundaries."""
from datetime import datetime,timedelta,timezone
from pathlib import Path
from types import SimpleNamespace
import hashlib
import sys
import uuid

import pytest

from service1 import clientflow_livestream_browser_qualification as q
from service1.routers.livestream_media import bind_manifest_generation

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/"client/runtime"))
from clientflow_runtime import livestream_browser_protocol as wire

GEN=str(uuid.uuid4())


def playlist(ext="ts"):
    lines=["#EXTM3U","#EXT-X-VERSION:7","#EXT-X-TARGETDURATION:2","#EXT-X-MEDIA-SEQUENCE:42"]
    if ext=="m4s":
        lines.append(f'#EXT-X-MAP:URI="g-{GEN}-init.mp4"')
    for n in range(42,46):
        lines.extend(("#EXTINF:1.0,",f"g-{GEN}-segment-{n:09d}.{ext}"))
    return bind_manifest_generation(("\n".join(lines)+"\n").encode(),GEN)


@pytest.mark.parametrize("ext",["ts","m4s"])
def test_snapshot_is_exact_finite_generation_media(ext):
    raw=playlist(ext)
    finite,mapping,seq=q.manifest_snapshot(raw,GEN)
    assert seq==[42,45]
    assert finite.endswith(b"#EXT-X-ENDLIST\n")
    assert len(mapping)==(5 if ext=="m4s" else 4)
    assert all(value.startswith("g-"+GEN+"-") for value in mapping.values())
    assert b"https://" not in finite and b"g-"+GEN.encode() not in finite


@pytest.mark.parametrize("mutation",[
    lambda raw:raw.replace(b"000000043",b"000000049"),
    lambda raw:raw.replace(b"#EXTINF:1.0,",b"#EXT-X-KEY:METHOD=AES-128,URI=\"secret\""),
    lambda raw:raw.replace(b"#EXTINF:1.0,",b"#EXTINF:NaN,"),
    lambda raw:raw.replace(b"#EXTINF:1.0,",b"#EXT-X-DISCONTINUITY\n#EXTINF:1.0,",1),
])
def test_untrusted_or_discontinuous_playlist_cannot_be_qualified(mutation):
    with pytest.raises(ValueError):
        q.manifest_snapshot(mutation(playlist()),GEN)


def test_wrong_generation_and_media_symlink_denied(tmp_path):
    with pytest.raises(ValueError):
        q.manifest_snapshot(playlist(),str(uuid.uuid4()))
    secret=tmp_path/"secret"
    secret.write_bytes(b"not media")
    (tmp_path/"media").symlink_to(secret)
    with pytest.raises(OSError):
        q.read_regular(tmp_path,"media",100)
    with pytest.raises(ValueError):
        q.read_regular(tmp_path,"../secret",100)


def fixture():
    names=["hls.js","frame.mjs","proof.mjs","index.m3u8",*(f"segment-{i:09d}.ts" for i in range(3))]
    items=[q.asset(name,b"actual-test-only-bytes") for name in names]
    row=SimpleNamespace(id=str(uuid.uuid4()),payload={"nonce":"a"*64,"generation_id":GEN,
        "geometry":{"width":2560,"height":1080},"snapshot":{"assets":items}})
    header=q._header(row)
    result={"job_id":row.id,"nonce":"a"*64,"generation_id":GEN,"asset_sha256":wire.asset_fingerprint(header),
        "metrics":{"width":2560,"height":1080,"presented_frames":4,"decoded_frames":5,
                   "media_advance_ms":300,"nonuniform_frames":3,"marker_frames":3,"object_fit":"contain"}}
    return row,header,result


def test_client_server_exact_result_and_asset_contract_agree():
    row,header,result=fixture()
    assert wire.validate_header(header)==header
    assert wire.validate_metrics(result["metrics"],header)==result["metrics"]
    assert q.validate_result(row,result)["metrics"]==result["metrics"]
    for change in ({"nonce":"b"*64},{"generation_id":str(uuid.uuid4())},{"asset_sha256":"0"*64}):
        with pytest.raises(ValueError):
            q.validate_result(row,{**result,**change})
    for change in ({"width":1280},{"presented_frames":True},{"media_advance_ms":0},
                   {"object_fit":"fill"},{"decoded_frames":2},{"pixels":"never"},
                   {"nonuniform_frames":0},{"nonuniform_frames":True},{"nonuniform_frames":5},
                   {"marker_frames":0},{"marker_frames":True},{"marker_frames":4}):
        metrics={**result["metrics"],**change}
        with pytest.raises(ValueError):
            q.validate_result(row,{**result,"metrics":metrics})
        with pytest.raises(ValueError):
            wire.validate_metrics(metrics,header)
    legacy = dict(result["metrics"])
    del legacy["nonuniform_frames"]
    with pytest.raises(ValueError):
        q.validate_result(row,{**result,"metrics":legacy})
    with pytest.raises(ValueError):
        wire.validate_metrics(legacy,header)
    assert q.CAPABILITY == wire.CAPABILITY == "browser_playback_marker_probe"
    for nonce in ("a"*64,"b"*64,"0"*64):
        marker=q.marker_for_nonce(nonce)
        assert marker==wire.marker_for_nonce(nonce) and 6<=marker.count("1")<=18
    assert q.marker_for_nonce("a"*64)!=q.marker_for_nonce("b"*64)


def test_actual_source_caps_must_be_fresh_and_unchanged():
    now=datetime.now(timezone.utc)
    generation=SimpleNamespace(id=GEN,created_at=now-timedelta(seconds=10))
    geometry={"generation_id":GEN,"width":2560,"height":1080,"changes":0,"observed_at":now.timestamp()}
    status=SimpleNamespace(status_payload={"capture_geometry":geometry})
    assert q.capture_geometry(status,generation,now)=={"width":2560,"height":1080}
    for change in ({"changes":1},{"width":True},{"observed_at":now.timestamp()-50},
                   {"generation_id":str(uuid.uuid4())}):
        status.status_payload["capture_geometry"]={**geometry,**change}
        with pytest.raises(ValueError):
            q.capture_geometry(status,generation,now)


def test_no_browser_grant_for_old_or_unadvertised_client():
    session=SimpleNamespace(exec=lambda *_:SimpleNamespace(one_or_none=lambda:SimpleNamespace(status_payload={})))
    assert q.context(session,27,runtime_commit="a"*40,now=datetime.now(timezone.utc)) is None


def test_execution_rejects_stale_backend_before_accessing_database(monkeypatch):
    monkeypatch.setenv("RENDER_GIT_COMMIT","b"*40)
    with pytest.raises(ValueError,match="current backend runtime"):
        q.context(None,27,runtime_commit="a"*40,now=datetime.now(timezone.utc),execution=True)


def test_installed_browser_executable_rejects_writable_binary(tmp_path):
    from clientflow_runtime import livestream_browser_worker as worker
    binary=tmp_path/"chrome"
    binary.write_text("test-only")
    binary.chmod(0o777)
    with pytest.raises(RuntimeError,match="Untrusted Chrome executable"):
        worker.trusted_chrome(binary)


@pytest.mark.parametrize("change",[
    {"width":1280},{"changes":1},{"generation_id":"other"},
    {"observed_at":0},None,
])
def test_changed_live_geometry_cannot_finish_verified_job(monkeypatch,change):
    from service1 import livestream_v2 as ls
    now=datetime.now(timezone.utc)
    row,header,result=fixture()
    bound={"client_id":27,"credential_id":"credential","token_version":1,
           "runtime_commit":"a"*40}
    row.payload["binding"]=bound
    row.client_id=27
    row.command_type=q.COMMAND
    row.state=q.RUNNING
    row.created_at=now-timedelta(seconds=5)
    row.lease_expires_at=now+timedelta(seconds=30)
    claim="claim-token"
    row.claim_token_digest=q.digest(claim.encode("ascii"))
    credential=SimpleNamespace(id="credential",client_id=27,token_version=1,revoked_at=None)
    generation=SimpleNamespace(id=GEN,state="running",created_at=now-timedelta(seconds=30))
    geometry={"generation_id":GEN,"width":2560,"height":1080,
              "changes":0,"observed_at":now.timestamp()}
    status=SimpleNamespace(status_payload={"capture_geometry":geometry})
    db=SimpleNamespace(refresh=lambda *_:None,
        exec=lambda *_:SimpleNamespace(one_or_none=lambda:status))
    monkeypatch.setattr(q.managed,"lock_system_client",lambda *_:None)
    monkeypatch.setattr(q.managed,"require_quiescent_release_authority",lambda *a,**kw:None)
    monkeypatch.setattr(q,"context",lambda *a,**kw:bound)
    monkeypatch.setattr(q,"_viewer",lambda *_:SimpleNamespace(ended_at=None))
    monkeypatch.setattr(q,"verify_visual_binding",lambda *a,**kw:None)
    monkeypatch.setattr(ls,"current_generation",lambda *_:generation)
    monkeypatch.setattr(ls,"explicit_stop_latched",lambda *_:False)
    monkeypatch.setattr(ls,"active_viewer_count",lambda *_:1)
    closed=[]
    monkeypatch.setattr(q,"close",lambda *a,**kw:closed.append(kw))

    # Actual completion path, not only the isolated geometry validator.
    q.finish(db,row,credential,claim,now,result=result)
    assert closed==[{"success":True,"result":q.validate_result(row,result)}]
    closed.clear()
    status.status_payload["capture_geometry"]=None if change is None else {**geometry,**change}
    with pytest.raises(ValueError):
        q.finish(db,row,credential,claim,now,result=result)
    assert closed==[]
    # A geometry rejection does not prevent explicit failed-job cleanup.
    q.finish(db,row,credential,claim,now)
    assert closed==[{}]


def test_local_source_geometry_is_checked_at_both_browser_boundaries(tmp_path,monkeypatch):
    from clientflow_runtime import livestream_browser_agent as agent
    _,header,_=fixture()
    producer=tmp_path/"producer.json"
    producer.write_text('{"state":"running"}',encoding="utf-8")
    monkeypatch.setattr(agent,"PRODUCER_STATUS_PATH",producer)
    current={"generation_id":GEN,"width":2560,"height":1080}
    monkeypatch.setattr(agent,"geometry",lambda _:current)
    agent.require_job_geometry(header)
    for changed in ({"width":1280},{"height":720},{"generation_id":"other"}):
        monkeypatch.setattr(agent,"geometry",lambda _,changed=changed:{**current,**changed})
        with pytest.raises(ValueError,match="source geometry"):
            agent.require_job_geometry(header)
    monkeypatch.setattr(agent,"geometry",lambda _:None)
    with pytest.raises(ValueError,match="source geometry"):
        agent.require_job_geometry(header)


@pytest.mark.parametrize("phase", sorted(q.PENDING_PHASES))
def test_browser_pending_phase_redacts_denial_and_preserves_fail_closed(phase):
    with pytest.raises(ValueError) as caught:
        with q._phase(phase):
            raise ValueError("private URL, credential and journal details")
    assert q.pending_phase(caught.value) == phase
    assert str(caught.value) == phase
    assert "private" not in str(caught.value)
    with pytest.raises(ValueError):
        q.BrowserQualificationPending("private")
    assert q.pending_phase(ValueError("secret")) == "unclassified"


def test_browser_pending_does_not_replace_inner_phase_or_hide_unexpected_error():
    with pytest.raises(q.BrowserQualificationPending) as caught:
        with q._phase("installation_identity"):
            with q._phase("exercise_scope"):
                raise ValueError("private")
    assert q.pending_phase(caught.value) == "exercise_scope"
    with pytest.raises(IndexError):
        with q._phase("live_same_boot"):
            raise IndexError("unexpected")


@pytest.mark.parametrize("phase", ["installation_identity", "exercise_scope",
    "live_same_boot", "live_configuration", "livestream_credential"])
def test_context_reports_actual_denied_admission_stage(monkeypatch, phase):
    from scripts import clientflow_qualification_live_runtime as live_module
    status=SimpleNamespace(status_payload={q.CAPABILITY:1})
    session=SimpleNamespace(exec=lambda *_:SimpleNamespace(
        one_or_none=lambda:status,limit=lambda *_:SimpleNamespace(all=lambda:[])))
    policy=SimpleNamespace(target={"target_release_sequence":q.FIRST_SCOPED_SEQUENCE})
    def resolve(*a, **k):
        if phase=="installation_identity":
            raise ValueError("private identity")
        return object(),policy
    monkeypatch.setattr(q,"resolve",resolve)
    monkeypatch.setattr(q,"qualification_clients",
        lambda *a: set() if phase=="exercise_scope" else {27})
    def live(*a, **kwargs):
        rows=[{"state":"PASS"} for _ in range(6)]
        if phase=="live_same_boot":
            rows[0]["state"]="FAIL"
        if phase=="live_configuration":
            rows[5]["state"]="FAIL"
        return rows
    monkeypatch.setattr(live_module,"observe_live_runtime",live)
    with pytest.raises(q.BrowserQualificationPending) as caught:
        q.context(session,27,runtime_commit="a"*40,now=datetime.now(timezone.utc))
    assert q.pending_phase(caught.value)==phase


def test_worker_cgroup_diagnostics_are_numeric_and_content_free(tmp_path, monkeypatch, capsys):
    from clientflow_runtime import livestream_browser_worker as worker
    root = tmp_path / "cgroups"
    group = root / "example"
    group.mkdir(parents=True)
    membership = tmp_path / "membership"
    membership.write_text("0::/example\n")
    for name, value in {
        "pids.current": "128\n", "pids.max": "128\n", "pids.peak": "128\n",
        "pids.events": "max 3\nprivate 7\n", "memory.current": "123\n",
        "memory.max": "max\n", "memory.peak": "private path\n",
        "memory.events": "max 2\noom 0\noom_kill 0\nprivate 7\n",
    }.items():
        (group / name).write_text(value)
    observed = worker.resource_counters(root, membership)
    assert observed == {"pids.current":128,"pids.max":128,"pids.peak":128,
        "pids.events.max":3,"memory.current":123,"memory.max":"max",
        "memory.events.max":2,"memory.events.oom":0,"memory.events.oom_kill":0}
    with monkeypatch.context() as scoped:
        scoped.setattr(worker,"resource_counters",lambda:observed)
        worker.QualificationHTTPServer.handle_error(None,None,"private address")
        worker.diagnostic("private path")
        import json
        line = capsys.readouterr().err.strip()
        assert json.loads(line.split("=",1)[1]) == {"phase":"request_handler","resources":observed}
        assert "private" not in line
    membership.write_text("0::/../private\n")
    assert worker.resource_counters(root,membership)=={}
    membership.unlink()
    assert worker.resource_counters(root,membership)=={}


def test_isolated_browser_worker_keeps_measured_task_budget_and_security_boundary():
    from configparser import ConfigParser
    parser = ConfigParser(interpolation=None, strict=True)
    parser.read(ROOT / "client/systemd/clientflow-livestream-browser-qualification.service")
    service = parser["Service"]
    assert service["TasksMax"] == "256"
    assert service["MemoryMax"] == "768M"
    assert service["CPUQuota"] == "100%"
    assert service["RuntimeMaxSec"] == "60"
    assert service["TimeoutStopSec"] == "5"
    assert service["KillMode"] == "control-group"
    assert service["User"] == service["Group"] == "clientflow-ls-browser"
    assert service["CapabilityBoundingSet"] == ""
    assert service["UMask"] == "0077"
    assert service["ProtectSystem"] == "strict"
    for key in ("NoNewPrivileges", "PrivateNetwork", "PrivateTmp", "PrivateDevices",
                "ProtectHome", "ProtectKernelTunables", "ProtectKernelModules",
                "ProtectKernelLogs", "ProtectControlGroups", "RestrictSUIDSGID",
                "LockPersonality", "RestrictRealtime"):
        assert service.getboolean(key)
    assert set(service["RestrictAddressFamilies"].split()) == {
        "AF_UNIX", "AF_INET", "AF_INET6", "AF_NETLINK"}
    assert service["ExecStart"] == (
        "/opt/clientflow/active/client-runtime/libexec/livestream-browser-qualification")



def test_completed_display_sleep_blocks_graphical_job_but_not_read_only_observer(monkeypatch):
    from scripts import clientflow_qualification_live_runtime as live_module
    status=SimpleNamespace(status_payload={q.CAPABILITY:1})
    session=SimpleNamespace(exec=lambda *_:SimpleNamespace(
        one_or_none=lambda:status,limit=lambda *_:SimpleNamespace(all=lambda:[])))
    policy=SimpleNamespace(target={"target_release_sequence":q.FIRST_SCOPED_SEQUENCE})
    monkeypatch.setenv("RENDER_GIT_COMMIT","a"*40)
    monkeypatch.setattr(q,"resolve",lambda *a,**k:(object(),policy))
    monkeypatch.setattr(q,"qualification_clients",lambda *a:{27})
    rows=[{"state":"PASS"} for _ in range(6)]
    rows[1]={"state":"NOT_OBSERVED","diagnostic":"planned_display_sleep"}
    monkeypatch.setattr(live_module,"observe_live_runtime",lambda *a, **kwargs:rows)
    for execution,expected in ((True,"display_sleep"),(False,"livestream_credential")):
        with pytest.raises(q.BrowserQualificationPending) as caught:
            q.context(session,27,runtime_commit="a"*40,now=datetime.now(timezone.utc),
                      execution=execution)
        assert q.pending_phase(caught.value)==expected


def test_exact_visual_binding_rejects_wrong_purpose_generation_floor_and_installation(monkeypatch):
    from service1 import clientflow_visual_shout_qualification as visual
    now=datetime.now(timezone.utc)
    row,_,_=fixture()
    row.client_id=27
    row.created_at=now-timedelta(seconds=30)
    bound=dict(client_id=27,deployment_id="d",release_id="r",bundle_sha256="b"*64,
               runtime_commit="a"*40,boot_id="boot",installation_completed_at="2026-12-10T00:00:00+00:00")
    row.payload["binding"]=bound
    sid=str(uuid.uuid4())
    rd_bound={**bound,"credential_id":"rd"}
    marker=q.marker_for_nonce(row.payload["nonce"])
    db=SimpleNamespace(add=lambda *_:None)
    q.bind_visual(db,(row,{"width":2560,"height":1080},40),sid,rd_bound,marker)
    row.payload["snapshot"]["sequence"]=[42,44]
    names=[f"segment-{i:09d}.ts" for i in range(42,45)]
    row.payload["snapshot"]["assets"]=[q.asset(name,b"test-only") for name in
        ["hls.js","frame.mjs","proof.mjs","index.m3u8",*names]]
    row.payload["snapshot"]["media"]={name:f"g-{GEN}-{name}" for name in names}
    row.payload["visual_snapshot_at"]=(now-timedelta(seconds=2)).isoformat()
    rd_row=SimpleNamespace(id=sid,client_id=27,requested_by_user_id=None,user_agent=visual.LS_REASON,
        status="disconnected",close_reason=visual.LS_REASON,created_at=now-timedelta(seconds=25),
        disconnected_at=now-timedelta(seconds=3),expires_at=now+timedelta(seconds=50))
    challenge=visual.Challenge(marker)
    start=SimpleNamespace(actor_user_id=None,credential_id=None,event_type=visual.START,
        remote_desktop_session_id=sid,created_at=rd_row.created_at,
        details={"binding":rd_bound,"challenge_sha256":challenge.sha256})
    result=challenge.verify(dict(type=visual.RESULT,session_id=sid,marker=marker,same_monitor=True,
        before_ms=100,mapped_ms=2000,during_first_ms=2600,during_second_ms=3200,
        completed_ms=14100,after_first_ms=14800,after_second_ms=15400),sid)
    proof=SimpleNamespace(actor_user_id=None,credential_id=None,event_type=visual.PROOF,
        remote_desktop_session_id=sid,created_at=rd_row.disconnected_at,details={"binding":rd_bound,**result})
    db.get=lambda *args:rd_row
    execution_modes=[]
    def visual_context(*a, **k):
        execution_modes.append(k.get("execution",False))
        assert k["now"] == now
        return rd_bound
    monkeypatch.setattr(visual,"context",visual_context)
    monkeypatch.setattr(visual,"events",lambda _s,_sid,kind:[start if kind==visual.START else proof])
    assert q.verify_visual_binding(db,row,now=now,completed_at=now)==(sid,rd_row.disconnected_at)
    assert q.verify_visual_binding(db,row,now=now,completed_at=now,execution=True)==(sid,rd_row.disconnected_at)
    assert execution_modes==[False,True]
    for field,value in (("challenge_sha256","0"*64),("sequence_floor",42)):
        previous=row.payload["visual"][field]
        row.payload["visual"][field]=value
        with pytest.raises(ValueError):
            q.verify_visual_binding(db,row,now=now,completed_at=now)
        row.payload["visual"][field]=previous
    name=names[0]
    row.payload["snapshot"]["media"][name]=f"g-{uuid.uuid4()}-{name}"
    with pytest.raises(ValueError,match="sequence or generation"):
        q.verify_visual_binding(db,row,now=now,completed_at=now)
    row.payload["snapshot"]["media"][name]=f"g-{GEN}-{name}"
    rd_row.user_agent=visual.REASON
    with pytest.raises(ValueError):
        q.verify_visual_binding(db,row,now=now,completed_at=now)
    rd_row.user_agent=visual.LS_REASON
    rd_bound["boot_id"]="different"
    with pytest.raises(ValueError):
        q.verify_visual_binding(db,row,now=now,completed_at=now)



@pytest.mark.parametrize("blocked", ["busy","missing_binding","different_epoch","surface","cooldown",None])
def test_marker_admission_precedes_hls_attempt(monkeypatch, blocked):
    from service1 import clientflow_visual_shout_qualification as visual
    bound={key:"same" for key in q.SHARED_VISUAL_BINDING}
    bound["client_id"]=27
    now=datetime.now(timezone.utc)
    calls=[]
    monkeypatch.setattr(visual,"remote_desktop_busy",lambda *a,**k:blocked=="busy")
    def context(*a,**k):
        calls.append("context")
        if blocked=="missing_binding":
            return None
        return {**bound,"boot_id":"other"} if blocked=="different_epoch" else dict(bound)
    monkeypatch.setattr(visual,"context",context)
    monkeypatch.setattr(visual,"surface_after",lambda *a,**k:blocked!="surface")
    def may_attempt(*a,**k):
        assert k["reason"]==visual.LS_REASON
        calls.append("marker_budget")
        return blocked!="cooldown"
    monkeypatch.setattr(visual,"may_attempt",may_attempt)
    assert visual.livestream_ready(None,bound,now=now) is (blocked is None)
    if blocked=="busy":
        assert not calls
    elif blocked in ("missing_binding","different_epoch","surface"):
        assert calls==["context"]
    else:
        assert calls==["context","marker_budget"]


def test_failed_job_records_fixed_phase_without_fabricating_result(monkeypatch,caplog):
    row=SimpleNamespace(id=str(uuid.uuid4()),payload={"binding":{"runtime_commit":"a"*40}},
        state=q.WAITING,result=None,claim_token_digest="private",lease_expires_at=None)
    viewer=SimpleNamespace(ended_at=None,end_reason=None)
    saved=[]
    monkeypatch.setattr(q,"_viewer",lambda *_:viewer)
    session=SimpleNamespace(add=saved.append)
    now=datetime.now(timezone.utc)
    with pytest.raises(ValueError):
        q.close(session,row,now,reason="private exception")
    assert not saved and viewer.ended_at is None
    with caplog.at_level("INFO",logger="uvicorn.error"):
        q.close(session,row,now,reason="snapshot_sequence")
    assert row.state==q.FAILED and row.result is None
    assert row.payload["failure_phase"]=="snapshot_sequence"
    assert row.claim_token_digest is None and row.lease_expires_at is None
    assert viewer.end_reason=="qualification_closed"
    assert viewer.ended_at==row.completed_at
    assert "phase=snapshot_sequence" in caplog.text
    assert "private" not in caplog.text


@pytest.mark.parametrize("lane",["file","rd"])
def test_other_machine_lanes_do_not_reserve_during_marker_job(monkeypatch,lane):
    from service1 import clientflow_file_qualification as file_gate
    from service1 import clientflow_native_rdp_qualification as rd
    bound={"client_id":27,"credential_id":"credential","token_version":1}
    now=datetime.now(timezone.utc)
    monkeypatch.setattr(q.managed,"lock_system_client",lambda *_:None)
    monkeypatch.setattr(q.managed,"require_quiescent_release_authority",lambda *a,**k:None)
    monkeypatch.setattr(q,"has_active_job",lambda session,cid:cid==27)
    monkeypatch.setattr(file_gate,"binding",lambda *a,**k:bound)
    monkeypatch.setattr(file_gate,"may_attempt",lambda *a,**k:True)
    monkeypatch.setattr(rd,"functional_context",lambda *a,**k:bound)
    monkeypatch.setattr(rd,"_functional_attempts",lambda *a:[])
    session=object()  # Any attempted reservation/DB query fails this test.
    args=dict(credential_id="credential",token_version=1,runtime_commit="a"*40,now=now)
    if lane=="file":
        assert file_gate.reserve(session,27,challenge=object(),**args) is None
    else:
        assert rd.reserve_functional(session,27,**args) is None


@pytest.mark.parametrize("ext",["ts","m4s"])
def test_marker_snapshot_selects_three_or_four_strictly_post_challenge_segments(ext):
    raw=playlist(ext)
    for floor,expected in [(41,[42,45]),(42,[43,45])]:
        finite,mapping,sequence=q.manifest_snapshot(raw,GEN,sequence_floor=floor)
        assert sequence==expected
        media=[name for name in mapping if name.startswith("segment-")]
        assert [int(name[8:17]) for name in media]==list(range(expected[0],expected[1]+1))
        assert f"#EXT-X-MEDIA-SEQUENCE:{expected[0]}".encode() in finite
        assert all(int(name[8:17])>floor for name in media)
        assert ("init.mp4" in mapping)==(ext=="m4s")
        assert finite.endswith(b"#EXT-X-ENDLIST\n")
    for floor in (43,44,45,46,-1,True,"42"):
        with pytest.raises(ValueError):
            q.manifest_snapshot(raw,GEN,sequence_floor=floor)


@pytest.mark.parametrize("ext",["ts","m4s"])
def test_snapshot_reads_and_hashes_only_eligible_assets(tmp_path,monkeypatch,ext):
    raw=playlist(ext)
    (tmp_path/"index.m3u8").write_bytes(raw)
    monkeypatch.setattr(q,"browser_assets",lambda *_:[])
    for n in range(43,46):
        (tmp_path/f"g-{GEN}-segment-{n:09d}.{ext}").write_bytes(f"actual-{n}".encode())
    if ext=="m4s":
        (tmp_path/f"g-{GEN}-init.mp4").write_bytes(b"init")
    # Segment 42 is deliberately absent. It must not be read for this job.
    snap=q.snapshot(tmp_path,GEN,sequence_floor=42)
    assert snap["sequence"]==[43,45]
    assert snap["manifest_sha256"]==q.digest(raw)
    assert snap["assets"][0]==q.asset("index.m3u8",snap["playlist"].encode("ascii"))
    for name in snap["media"]:
        assert q.asset(name,(tmp_path/snap["media"][name]).read_bytes()) in snap["assets"]
    assert not any("000000042" in item["name"] for item in snap["assets"])
    with pytest.raises(ValueError):
        q.snapshot(tmp_path,GEN,sequence_floor=43)


@pytest.fixture
def immutable_media(tmp_path,monkeypatch):
    (tmp_path/"index.m3u8").write_bytes(playlist())
    monkeypatch.setattr(q,"browser_assets",lambda *_:[])
    for n in range(43,46):
        (tmp_path/f"g-{GEN}-segment-{n:09d}.ts").write_bytes(f"actual-{n}".encode())
    media={}
    snap=q.snapshot(tmp_path,GEN,sequence_floor=42,collect=media)
    return snap,media


def test_snapshot_cache_survives_rotation_without_rereading_or_disk_retention(tmp_path,immutable_media):
    snap,media=immutable_media
    clock=[100.]
    cache=q.SnapshotMediaCache(clock=lambda:clock[0])
    jid=str(uuid.uuid4())
    cache.store(jid,GEN,snap,media,ttl=30)
    assert cache.available(jid,GEN,snap)
    for name,path in snap["media"].items():
        (tmp_path/path).unlink()
        assert cache.read(jid,GEN,snap,name)==media[name]
    # The cache owns a copy of the mapping, not a mutable caller alias.
    original=dict(media)
    media.clear()
    assert all(cache.read(jid,GEN,snap,name)==raw for name,raw in original.items())
    cache.discard("unrelated")
    assert cache.available(jid,GEN,snap)
    clock[0]=130
    assert not cache.available(jid,GEN,snap)
    with pytest.raises(ValueError):
        cache.read(jid,GEN,snap,next(iter(original)))


@pytest.mark.parametrize("damage",["wrong_job","wrong_generation","wrong_manifest","wrong_digest","unlisted"])
def test_snapshot_cache_never_serves_another_job_or_changed_descriptor(immutable_media,damage):
    from copy import deepcopy
    snap,media=immutable_media
    cache=q.SnapshotMediaCache(clock=lambda:100.)
    jid=str(uuid.uuid4())
    cache.store(jid,GEN,snap,media,ttl=30)
    other=deepcopy(snap)
    target=jid
    generation=GEN
    name=next(iter(media))
    if damage=="wrong_job": target=str(uuid.uuid4())
    if damage=="wrong_generation": generation=str(uuid.uuid4())
    if damage=="wrong_manifest": other["manifest_sha256"]="0"*64
    if damage=="wrong_digest": other["assets"][-1]["sha256"]="0"*64
    if damage=="unlisted": name="secret"
    with pytest.raises(ValueError):
        cache.read(target,generation,other,name)
    assert cache.available(jid,GEN,snap)


@pytest.mark.parametrize("damage",["extra","missing","changed","ttl","expired","other_active"])
def test_snapshot_cache_rejects_bad_or_second_media_set(immutable_media,damage):
    snap,media=immutable_media
    cache=q.SnapshotMediaCache(clock=lambda:100.)
    jid=str(uuid.uuid4())
    ttl=30
    if damage=="extra": media["secret"]=b"x"
    if damage=="missing": media.pop(next(iter(media)))
    if damage=="changed": media[next(iter(media))]=b"wrong"
    if damage=="ttl": ttl=31
    if damage=="expired": ttl=0
    if damage=="other_active":
        cache.store(str(uuid.uuid4()),GEN,snap,media,ttl=30)
    with pytest.raises(ValueError):
        cache.store(jid,GEN,snap,media,ttl=ttl)
    assert not cache.available(jid,GEN,snap)


def test_claim_cache_marker_never_falls_back_to_live_files_after_restart(monkeypatch,immutable_media):
    snap,media=immutable_media
    cache=q.SnapshotMediaCache(clock=lambda:100.)
    monkeypatch.setattr(q,"_snapshot_media",cache)
    row=SimpleNamespace(id=str(uuid.uuid4()),payload={"generation_id":GEN,"snapshot":snap})
    assert q._snapshot_available(row)  # legacy job, exact filesystem contract
    row.payload["snapshot_memory"]=True
    assert not q._snapshot_available(row)
    cache.store(row.id,GEN,snap,media,ttl=10)
    assert q._snapshot_available(row)
    cache.discard(row.id)
    assert not q._snapshot_available(row)


def test_snapshot_total_bound_is_enforced_before_each_read(tmp_path,monkeypatch):
    (tmp_path/"index.m3u8").write_bytes(playlist())
    monkeypatch.setattr(q,"browser_assets",lambda *_:[])
    for n in range(43,46):
        (tmp_path/f"g-{GEN}-segment-{n:09d}.ts").write_bytes(b"x"*100)
    finite,_,_=q.manifest_snapshot(playlist(),GEN,sequence_floor=42)
    monkeypatch.setattr(q,"MAX_TOTAL",len(finite)+250)
    collect={}
    with pytest.raises(ValueError):
        q.snapshot(tmp_path,GEN,sequence_floor=42,collect=collect)
    assert collect=={}


@pytest.fixture
def immutable_running_job(monkeypatch,immutable_media):
    from service1 import livestream_v2 as ls
    now=datetime.now(timezone.utc)
    snap,media=immutable_media
    row,_,_=fixture()
    bound={"client_id":27,"credential_id":"credential","token_version":1,
           "runtime_commit":"a"*40}
    row.payload.update(binding=bound,snapshot=snap,snapshot_memory=True)
    row.client_id=27
    row.command_type=q.COMMAND
    row.state=q.RUNNING
    row.created_at=now-timedelta(seconds=5)
    row.lease_expires_at=now+timedelta(seconds=30)
    claim="claim-token"
    row.claim_token_digest=q.digest(claim.encode("ascii"))
    credential=SimpleNamespace(id="credential",client_id=27,token_version=1,revoked_at=None)
    generation=SimpleNamespace(id=GEN,state="running",created_at=now-timedelta(seconds=30))
    geometry={"generation_id":GEN,"width":2560,"height":1080,
              "changes":0,"observed_at":now.timestamp()}
    status=SimpleNamespace(status_payload={"capture_geometry":geometry})
    viewer=SimpleNamespace(ended_at=None,end_reason=None)
    saved=[]
    transaction=SimpleNamespace(is_active=True)
    db=SimpleNamespace(refresh=lambda *_:None,add=saved.append,
        get_transaction=lambda:transaction,
        exec=lambda *_:SimpleNamespace(one_or_none=lambda:status,all=lambda:[row]))
    cache=q.SnapshotMediaCache(clock=lambda:100.)
    cache.store(row.id,GEN,snap,media,ttl=30)
    monkeypatch.setattr(q,"_snapshot_media",cache)
    monkeypatch.setattr(q.managed,"lock_system_client",lambda *_:None)
    monkeypatch.setattr(q,"context",lambda *a,**kw:bound)
    monkeypatch.setattr(q,"_viewer",lambda *_:viewer)
    monkeypatch.setattr(q,"verify_visual_binding",lambda *a,**kw:None)
    monkeypatch.setattr(ls,"current_generation",lambda *_:generation)
    monkeypatch.setattr(ls,"explicit_stop_latched",lambda *_:False)
    monkeypatch.setattr(ls,"active_viewer_count",lambda *_:1)
    return db,row,credential,claim,now,cache,media,viewer,status,generation


@pytest.mark.parametrize("damage",[None,"claim","credential","expired","generation",
    "geometry","viewer","stop","other_viewer","retired"])
def test_real_running_asset_boundary_preserves_all_authority_and_exact_media(
        monkeypatch,immutable_running_job,damage):
    from service1 import livestream_v2 as ls
    db,row,credential,claim,now,cache,media,viewer,status,generation=immutable_running_job
    def forbidden(*args,**kwargs):
        pytest.fail("A memory-staged job must never reopen rotating HLS files")
    monkeypatch.setattr(q,"read_regular",forbidden)
    if damage=="claim": claim="wrong"
    if damage=="credential": credential.id="other"
    if damage=="expired": row.lease_expires_at=now
    if damage=="generation": generation.id=str(uuid.uuid4())
    if damage=="geometry": status.status_payload["capture_geometry"]["width"]=1280
    if damage=="viewer": viewer.ended_at=now
    if damage=="stop": monkeypatch.setattr(ls,"explicit_stop_latched",lambda *_:True)
    if damage=="other_viewer": monkeypatch.setattr(ls,"active_viewer_count",lambda *_:2)
    if damage=="retired": cache.discard(row.id)
    name=next(iter(media))
    if damage:
        expected = {"claim":"active_claim", "credential":"active_credential",
            "expired":"active_claim", "generation":"active_generation",
            "geometry":"active_geometry", "viewer":"active_viewer",
            "stop":"active_generation", "other_viewer":"active_viewer",
            "retired":"asset_read"}[damage]
        with pytest.raises(q.BrowserQualificationPending) as caught:
            q.read_asset(db,row,credential,claim,name,now)
        assert q.pending_phase(caught.value) == expected
    else:
        assert q.read_asset(db,row,credential,claim,name,now)==media[name]
        with pytest.raises(q.BrowserQualificationPending) as caught:
            q.read_asset(db,row,credential,claim,"unlisted",now)
        assert q.pending_phase(caught.value) == "asset_descriptor"


@pytest.mark.parametrize("retired",[False,True])
def test_actual_claim_closes_missing_staging_without_issuing_token(immutable_running_job,retired):
    db,row,credential,_,now,cache,_,viewer,_,_=immutable_running_job
    row.state=q.READY
    row.claim_token_digest=None
    row.lease_expires_at=None
    row.attempts=0
    if retired:
        cache.discard(row.id)
    offer=q.claim(db,credential,now)
    if retired:
        assert offer is None and row.state==q.FAILED
        assert row.payload["failure_phase"]=="snapshot_retired"
        assert row.claim_token_digest is None and row.attempts==0 and row.result is None
        assert viewer.ended_at==row.completed_at
    else:
        assert offer["header"]==q._header(row)
        assert row.state==q.RUNNING and row.attempts==1
        assert row.claim_token_digest==q.digest(offer["claim_token"].encode("ascii"))
        assert row.lease_expires_at is not None
        assert viewer.ended_at is None


def test_actual_failure_closure_discards_cached_screen_bytes(immutable_running_job):
    db,row,_,_,now,cache,_,viewer,_,_=immutable_running_job
    assert q._snapshot_available(row)
    q.close(db,row,now,reason="worker_failed")
    assert row.state==q.FAILED and viewer.ended_at==row.completed_at
    assert row.claim_token_digest is None and row.result is None
    assert not q._snapshot_available(row)


@pytest.mark.parametrize("bound_marker,exclusive,should_wake", [
    (False, True, True), (True, True, False), (False, False, False),
])
def test_waiting_job_notifies_only_unbound_exclusive_marker(monkeypatch, bound_marker, exclusive, should_wake):
    from service1 import clientflow_machine_install as install, livestream_v2 as media

    now = datetime.now(timezone.utc)
    binding = {"client_id": 3}
    row = SimpleNamespace(client_id=3, state=q.WAITING, created_at=now,
        payload={"binding": binding, "generation_id": GEN})
    if bound_marker:
        row.payload["visual"] = {}
    viewer = SimpleNamespace(ended_at=None, last_seen_at=None)
    results = iter(([3], [row]))
    db = SimpleNamespace(exec=lambda *_: SimpleNamespace(all=lambda: next(results)),
        refresh=lambda *_: None, add=lambda *_: None)
    policy = SimpleNamespace(target={"target_release_sequence": q.FIRST_SCOPED_SEQUENCE})

    monkeypatch.setattr(install, "current_install_policy", lambda: policy)
    monkeypatch.setattr(q, "qualification_clients", lambda *_: {3})
    monkeypatch.setattr(q.managed, "lock_system_client", lambda *_: None)
    monkeypatch.setattr(q, "context", lambda *a, **k: binding)
    monkeypatch.setattr(media, "current_generation", lambda *_: SimpleNamespace(id=GEN, state="running"))
    monkeypatch.setattr(media, "explicit_stop_latched", lambda *_: False)
    monkeypatch.setattr(media, "active_viewer_count", lambda *_: 1 if exclusive else 2)
    monkeypatch.setattr(q, "_viewer", lambda *_: viewer)
    closed = []
    monkeypatch.setattr(q, "close", lambda *a, **k: closed.append(k["reason"]))

    assert q.tick(db, runtime_commit="a"*40, now=now) is should_wake
    assert closed == ([] if exclusive else ["viewer_not_exclusive"])


def test_livestream_marker_wake_after_commit_and_independent_of_inventory(monkeypatch):
    import asyncio
    from service1 import main, clientflow_machine_install as install
    from service1.routers import remote_desktop_v2 as rd

    calls = []
    class DB:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def commit(self): calls.append("committed")
    monkeypatch.setenv("DATABASE_URL", install.DB_URL)
    monkeypatch.setenv("RENDER_GIT_COMMIT", "a"*40)
    monkeypatch.setattr(main, "IS_PRODUCTION", True)
    monkeypatch.setattr(main, "Session", lambda *_: DB())
    def tick(*a, **k):
        calls.append("waiting")
        return True
    monkeypatch.setattr(q, "tick", tick)
    assert main.browser_qualification_tick_once() is True
    assert calls == ["waiting", "committed"]

    async def visual_tick():
        calls.append("visual")
        raise asyncio.CancelledError
    monkeypatch.setattr(rd, "visual_qualification_tick", visual_tick)
    async def exercise():
        wake = asyncio.Event()
        wake.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(main.visual_qualification_loop(wake), timeout=1)
        assert not wake.is_set()
    asyncio.run(exercise())
    assert calls == ["waiting", "committed", "visual"]


def test_marker_candidate_denial_logs_fixed_phase_without_reserving(monkeypatch, caplog):
    from service1 import livestream_v2 as media

    now = datetime.now(timezone.utc)
    binding = {"client_id": 3}
    row = SimpleNamespace(client_id=3, state=q.WAITING, created_at=now,
        payload={"binding": binding, "generation_id": GEN})
    db = SimpleNamespace(exec=lambda *_: SimpleNamespace(
        all=lambda: [row], one_or_none=lambda: None))
    monkeypatch.setattr(q, "context", lambda *a, **k: binding)
    monkeypatch.setattr(q, "_viewer", lambda *_: SimpleNamespace(ended_at=None))
    monkeypatch.setattr(media, "current_generation", lambda *_: SimpleNamespace(id=GEN,state="running"))
    monkeypatch.setattr(media, "explicit_stop_latched", lambda *_: False)
    monkeypatch.setattr(media, "active_viewer_count", lambda *_: 1)
    def denied(*args):
        raise ValueError("private marker data")
    monkeypatch.setattr(q, "capture_geometry", denied)

    with caplog.at_level("INFO", logger="uvicorn.error"):
        assert q.visual_candidate(db, 3, runtime_commit="a"*40, now=now) is None
    assert "machine_livestream_marker_pending phase=marker_geometry" in caplog.text
    assert "private marker data" not in caplog.text
    assert row.state == q.WAITING and "visual" not in row.payload


@pytest.mark.parametrize("waiting", [False, True])
def test_browser_loop_wakes_only_after_waiting_tick(monkeypatch, waiting):
    import asyncio
    from service1 import main
    sleeps = 0

    async def sleep(_):
        nonlocal sleeps
        sleeps += 1
        if sleeps > 1:
            raise asyncio.CancelledError

    monkeypatch.setattr(main.asyncio, "sleep", sleep)
    monkeypatch.setattr(main, "browser_qualification_tick_once", lambda: waiting)

    async def exercise():
        wake = asyncio.Event()
        with pytest.raises(asyncio.CancelledError):
            await main.browser_qualification_loop(wake)
        assert wake.is_set() is waiting
    asyncio.run(exercise())

def test_proof_module_denial_distinguishes_digest_from_geometry(immutable_running_job, tmp_path):
    db,row,credential,claim,now,cache,media,viewer,status,generation=immutable_running_job
    exact=b"immutable proof module"
    snap=row.payload["snapshot"]
    snap["assets"]=[x for x in snap["assets"] if x["name"]!="proof.mjs"]+[q.asset("proof.mjs",exact)]
    path=tmp_path/"proof.mjs"
    path.write_bytes(exact)
    assert q.read_asset(db,row,credential,claim,"proof.mjs",now,asset_root=tmp_path)==exact
    path.write_bytes(b"private different bytes")
    with pytest.raises(q.BrowserQualificationPending) as caught:
        q.read_asset(db,row,credential,claim,"proof.mjs",now,asset_root=tmp_path)
    assert str(caught.value)=="asset_digest"
    status.status_payload["capture_geometry"]["width"]=1280
    with pytest.raises(q.BrowserQualificationPending) as caught:
        q.read_asset(db,row,credential,claim,"proof.mjs",now,asset_root=tmp_path)
    assert str(caught.value)=="active_geometry"
    assert row.state==q.RUNNING and getattr(row,"result",None) is None

def test_asset_read_cannot_outlive_current_claim(monkeypatch, immutable_running_job):
    db,row,credential,claim,now,cache,media,viewer,status,generation=immutable_running_job
    elapsed=iter((100., 131.))
    monkeypatch.setattr(q,"time",SimpleNamespace(monotonic=lambda:next(elapsed)))
    with pytest.raises(q.BrowserQualificationPending) as caught:
        q.read_asset(db,row,credential,claim,next(iter(media)),now)
    assert q.pending_phase(caught.value)=="active_claim"
    assert row.state==q.RUNNING


@pytest.mark.parametrize("operation", ["claim","finish"])
def test_visual_execution_revalidation_preserves_original_journal_clock(monkeypatch, immutable_running_job, operation):
    db,row,credential,claim,now,cache,_,_,_,_=immutable_running_job
    calls=[]
    def visual(*a, **kw):
        calls.append(kw)
    monkeypatch.setattr(q,"verify_visual_binding",visual)
    monkeypatch.setattr(q.managed,"require_quiescent_release_authority",lambda *a,**kw:None)
    if operation=="claim":
        row.state=q.READY
        row.claim_token_digest=None
        row.lease_expires_at=None
        row.attempts=0
        assert q.claim(db,credential,now) is not None
        assert row.lease_expires_at==min(q._deadline(row),now+timedelta(seconds=q.CLAIM_SECONDS)).replace(tzinfo=None)
    else:
        _,_,result=fixture()
        result={**result,"job_id":row.id,"asset_sha256":q._fingerprint(q._header(row))}
        q.finish(db,row,credential,claim,now,result=result)
        assert row.state==q.VERIFIED and row.completed_at==now.replace(tzinfo=None)
    if operation=="claim":
        assert isinstance(calls[0].pop("observation"),q.ExecutionObservation)
    assert calls==[{"now":now,"completed_at":now,"execution":True}]


@pytest.mark.parametrize("operation", ["claim","finish"])
def test_visual_execution_cannot_grant_or_complete_after_original_deadline(monkeypatch, immutable_running_job, operation):
    db,row,credential,claim,now,cache,_,_,_,_=immutable_running_job
    monkeypatch.setattr(q.managed,"require_quiescent_release_authority",lambda *a,**kw:None)
    elapsed=iter((100., 101.))
    monkeypatch.setattr(q,"time",SimpleNamespace(monotonic=lambda:next(elapsed)))
    if operation=="claim":
        row.state=q.READY
        row.created_at=now-timedelta(seconds=q.JOB_SECONDS-0.5)
        row.claim_token_digest=None
        row.lease_expires_at=None
        row.attempts=0
        call=lambda:q.claim(db,credential,now)
    else:
        row.lease_expires_at=now+timedelta(milliseconds=500)
        _,_,result=fixture()
        result={**result,"job_id":row.id,"asset_sha256":q._fingerprint(q._header(row))}
        call=lambda:q.finish(db,row,credential,claim,now,result=result)
    with pytest.raises(q.BrowserQualificationPending) as caught:
        call()
    assert q.pending_phase(caught.value)=="active_claim"
    assert row.state==(q.READY if operation=="claim" else q.RUNNING)
    assert getattr(row,"result",None) is None
    if operation=="claim":
        assert row.claim_token_digest is None and row.attempts==0


@pytest.mark.parametrize("damage,phase", [
    ("quiescence","quiescence"),("journal","visual_journal"),("identity","visual_identity"),
    ("result","result_validation"),("cleanup","result_cleanup")])
def test_finish_diagnostic_stage_preserves_rejection_and_redacts(monkeypatch, immutable_running_job, damage, phase):
    db,row,credential,claim,now,cache,_,_,_,_=immutable_running_job
    _,_,result=fixture()
    result={**result,"job_id":row.id,"asset_sha256":q._fingerprint(q._header(row))}
    def denied(*a,**kw):
        raise ValueError("private credential and journal")
    def identity_denied(*a,**kw):
        raise q.BrowserQualificationPending("visual_identity")
    monkeypatch.setattr(q.managed,"require_quiescent_release_authority",denied if damage=="quiescence" else lambda *a,**kw:None)
    if damage in ("journal","identity"):
        monkeypatch.setattr(q,"verify_visual_binding",identity_denied if damage=="identity" else denied)
    if damage=="result":
        result["nonce"]="b"*64
    if damage=="cleanup":
        monkeypatch.setattr(q,"close",denied)
    with pytest.raises(q.BrowserQualificationPending) as caught:
        q.finish(db,row,credential,claim,now,result=result)
    assert q.pending_phase(caught.value)==phase
    assert "private" not in str(caught.value)
    assert row.state==q.RUNNING and getattr(row,"result",None) is None


@pytest.mark.parametrize("operation,phase,detail", [
    ("claim","visual_identity","Browser qualification unavailable"),
    ("complete","result_validation","Actual browser qualification differs"),
    ("fail","active_generation","Browser qualification no longer active")])
@pytest.mark.parametrize("classified",[True,False])
def test_browser_route_denial_logs_only_fixed_phase(monkeypatch,caplog,operation,phase,detail,classified):
    from fastapi import HTTPException, Response
    from service1.routers import livestream_v2 as router
    state=[]
    class MockSession:
        def __init__(self,*args): pass
        def __enter__(self): return self
        def __exit__(self,*args): pass
        def rollback(self): state.append("rollback")
        def commit(self): pytest.fail("A denied request must never commit")
    def denied(*a,**kw):
        if classified:
            with q._phase(phase):
                raise ValueError("private nonce and credential")
        raise ValueError("private nonce and credential")
    monkeypatch.setattr(router,"Session",MockSession)
    monkeypatch.setattr(router,"require_agent_token",lambda *a,**kw:object())
    monkeypatch.setattr(router,"_browser_job",lambda *a:object())
    monkeypatch.setattr(q,"claim" if operation=="claim" else "finish",denied)
    body=SimpleNamespace(claim_token="private-claim-token",result={})
    with caplog.at_level("INFO",logger="uvicorn.error"):
        with pytest.raises(HTTPException) as caught:
            endpoint=getattr(router,"browser_qualification_"+operation)
            if operation=="claim":
                endpoint(27,Response(),authorization="private-token")
            else:
                endpoint(27,"private-job",body,authorization="private-token")
    assert caught.value.status_code==409 and caught.value.detail==detail
    assert state==["rollback"]
    assert f"machine_browser_qualification_{operation}_denied phase={phase if classified else 'unclassified'}" in caplog.text
    assert "private" not in caplog.text


@pytest.mark.parametrize("damage", ["none","already_read","foreign_credential","retired","expired"])
def test_lost_claim_response_reuses_original_token_once_without_new_lease_or_write(
        monkeypatch, immutable_running_job, damage):
    db,row,credential,_,now,cache,_,_,_,_=immutable_running_job
    row.state=q.READY
    row.claim_token_digest=None
    row.lease_expires_at=None
    row.attempts=0
    writes=[]
    db.add=writes.append
    offer=q.claim(db,credential,now)
    assert offer is not None and writes==[row]
    lease=row.lease_expires_at
    if damage=="already_read":
        q.read_asset(db,row,credential,offer["claim_token"],"index.m3u8",now)
    if damage=="retired":
        cache.discard(row.id)
    if damage=="expired":
        assert q.claim(db,credential,q.utc(lease)) is None
        return
    if damage=="foreign_credential":
        credential.token_version=2
        with pytest.raises(q.BrowserQualificationPending) as caught:
            q.claim(db,credential,now)
        assert q.pending_phase(caught.value)=="active_credential"
        return
    replay=q.claim(db,credential,now)
    if damage=="none":
        assert replay==offer
        assert q.claim(db,credential,now) is None
    else:
        assert replay is None
    assert row.attempts==1 and row.lease_expires_at==lease
    assert row.state==q.RUNNING and writes==[row]


def test_slow_initial_claim_does_not_consume_ready_job(monkeypatch, immutable_running_job):
    db,row,credential,_,now,_,_,_,_,_=immutable_running_job
    row.state=q.READY
    row.claim_token_digest=None
    row.lease_expires_at=None
    row.attempts=0
    elapsed=iter((100.,104.1))
    monkeypatch.setattr(q,"time",SimpleNamespace(monotonic=lambda:next(elapsed)))
    assert q.claim(db,credential,now) is None
    assert row.state==q.READY and row.attempts==0 and row.claim_token_digest is None


def test_marker_publication_clock_after_samples_preserves_original_budget(monkeypatch, caplog):
    from service1 import livestream_v2 as media
    from scripts import clientflow_qualification_live_runtime as live

    now=datetime.now(timezone.utc)-timedelta(seconds=2)
    sampled_at=now+timedelta(seconds=1)
    binding={"client_id":3,"installation_completed_at":(now-timedelta(seconds=60)).isoformat()}
    row=SimpleNamespace(client_id=3,state=q.WAITING,created_at=now,
                        payload={"binding":binding,"generation_id":GEN})
    generation=SimpleNamespace(id=GEN,client_id=3,state="running",error_code=None,
        created_at=now,started_at=now,last_manifest_at=sampled_at,last_upload_at=sampled_at,last_sequence=9)
    status=SimpleNamespace(status_payload={"producer":{"state":"running","generation_id":GEN},
        "uploader":{"state":"uploading","manifest_generation_id":GEN,
                    "manifest_first_sequence":6,"manifest_last_sequence":9}})
    db=SimpleNamespace(exec=lambda *_:SimpleNamespace(all=lambda:[row],one_or_none=lambda:status))
    monkeypatch.setattr(q,"context",lambda *a,**k:binding)
    monkeypatch.setattr(q,"_viewer",lambda *_:SimpleNamespace(ended_at=None))
    monkeypatch.setattr(q,"capture_geometry",lambda *a:{"width":1280,"height":540})
    monkeypatch.setattr(media,"current_generation",lambda *_:generation)
    monkeypatch.setattr(media,"explicit_stop_latched",lambda *_:False)
    monkeypatch.setattr(media,"active_viewer_count",lambda *_:1)
    class Clock:
        @staticmethod
        def now(tz): return sampled_at
        @staticmethod
        def fromisoformat(value): return datetime.fromisoformat(value)
    monkeypatch.setattr(q,"datetime",Clock)
    completed=datetime.fromisoformat(binding["installation_completed_at"])
    diagnostic={}
    with pytest.raises(ValueError):
        live._livestream_publication(status,[generation],client_id=3,now=now,completed_at=completed,
                                     diagnostic=diagnostic)
    assert diagnostic["phase"]=="manifest_clock"
    assert q.visual_candidate(db,3,runtime_commit="a"*40,now=now)==(row,{"width":1280,"height":540},9)
    # A fresh clock must not extend the unchanged 180-second job budget.
    row.created_at=now-timedelta(seconds=q.JOB_SECONDS-75-.5)
    with caplog.at_level("INFO",logger="uvicorn.error"):
        assert q.visual_candidate(db,3,runtime_commit="a"*40,now=now) is None
    assert "phase=marker_budget" in caplog.text and row.state==q.WAITING


def complete_bundle_fixture(immutable_running_job,tmp_path):
    db,row,credential,claim,now,cache,media,*_=immutable_running_job
    snap=row.payload["snapshot"]
    cache.discard(row.id)
    modules={name:("exact-"+name).encode() for name in ("hls.js","frame.mjs","proof.mjs")}
    for name,value in modules.items():
        (tmp_path/name).write_bytes(value)
    snap["assets"]=[q.asset(name,value) for name,value in modules.items()]+snap["assets"]
    cache.store(row.id,GEN,snap,media,ttl=30)
    assets={**modules,"index.m3u8":snap["playlist"].encode("ascii"),**media}
    return b"".join(assets[item["name"]] for item in snap["assets"])


@pytest.mark.parametrize("damage",[None,"claim","credential","expired","generation",
    "geometry","viewer","stop","other_viewer","retired","digest","descriptor","oversize"])
def test_bundle_revalidates_once_and_preserves_every_asset_boundary(
        monkeypatch,immutable_running_job,tmp_path,damage):
    from service1 import livestream_v2 as ls
    db,row,credential,claim,now,cache,media,viewer,status,generation=immutable_running_job
    expected=complete_bundle_fixture(immutable_running_job,tmp_path)
    original=q.context
    contexts=[]
    def context(*a,**kw):
        contexts.append(1)
        return original(*a,**kw)
    monkeypatch.setattr(q,"context",context)
    if damage=="claim": claim="wrong"
    if damage=="credential": credential.id="other"
    if damage=="expired": row.lease_expires_at=now
    if damage=="generation": generation.id=str(uuid.uuid4())
    if damage=="geometry": status.status_payload["capture_geometry"]["width"]=1280
    if damage=="viewer": viewer.ended_at=now
    if damage=="stop": monkeypatch.setattr(ls,"explicit_stop_latched",lambda *_:True)
    if damage=="other_viewer": monkeypatch.setattr(ls,"active_viewer_count",lambda *_:2)
    if damage=="retired": cache.discard(row.id)
    if damage=="digest": (tmp_path/"proof.mjs").write_bytes(b"bad")
    if damage=="descriptor": row.payload["snapshot"]["assets"][0]["name"]="secret"
    if damage=="oversize": monkeypatch.setattr(q,"MAX_TOTAL",len(expected)-1)
    if damage:
        with pytest.raises(q.BrowserQualificationPending):
            q.read_bundle(db,row,credential,claim,now,asset_root=tmp_path)
        assert len(contexts)<=1
    else:
        assert q.read_bundle(db,row,credential,claim,now,asset_root=tmp_path)==expected
        assert bytes(wire.unpack_bundle(q._header(row),expected))==expected
        assert len(contexts)==1
    assert row.state==q.RUNNING and not getattr(row,"result",None)


@pytest.mark.parametrize("damage",["truncated","extra","corrupt","reordered","descriptor"])
def test_bundle_client_checks_every_byte_before_worker(damage):
    row,header,_=fixture()
    parts=[("asset-"+item["name"]).encode() for item in header["assets"]]
    header["assets"]=[q.asset(item["name"],part) for item,part in zip(header["assets"],parts)]
    data=b"".join(parts)
    assert bytes(wire.unpack_bundle(header,data))==data
    if damage=="truncated": data=data[:-1]
    if damage=="extra": data+=b"x"
    if damage=="corrupt": data=b"x"+data[1:]
    if damage=="reordered": data=b"".join(parts[::-1])
    if damage=="descriptor": header["assets"][0]["sha256"]="0"*64
    with pytest.raises(ValueError):
        wire.unpack_bundle(header,data)


@pytest.mark.parametrize("damage",[None,"claim","credential","revoked","proof","epoch",
                                    "deadline","restart","rolled_back","persisted_result","failed"])
def test_completion_redelivery_acknowledges_only_original_durable_proof(
        monkeypatch,immutable_running_job,damage):
    db,row,credential,claim,now,cache,media,viewer,status,generation=immutable_running_job
    _,_,result=fixture()
    result={**result,"job_id":row.id,"asset_sha256":q._fingerprint(q._header(row))}
    monkeypatch.setattr(q,"_completion_ack",q.CompletionAcknowledgment())
    monkeypatch.setattr(q.managed,"require_quiescent_release_authority",lambda *a,**kw:None)
    writes=[]
    db.add=writes.append
    expires=row.lease_expires_at
    q.finish(db,row,credential,claim,now,result=result)
    assert row.state==q.VERIFIED and len(writes)==2
    assert row.claim_token_digest is None and row.lease_expires_at is None
    completed=row.completed_at
    if damage=="claim": claim="different"
    if damage=="credential": credential.token_version=2
    if damage=="revoked": credential.revoked_at=now
    if damage=="proof": result={**result,"metrics":{**result["metrics"],"media_advance_ms":301}}
    if damage=="epoch": row.payload["binding"]["runtime_commit"]="b"*40
    if damage=="deadline": now=expires
    if damage=="restart": monkeypatch.setattr(q,"_completion_ack",q.CompletionAcknowledgment())
    if damage=="rolled_back": row.state=q.RUNNING
    if damage=="failed": row.state=q.FAILED
    if damage=="persisted_result": row.result={**row.result,"metrics":{**row.result["metrics"],"media_advance_ms":302}}
    # No fresh visual proof can be manufactured on a duplicate.
    monkeypatch.setattr(q,"verify_visual_binding",lambda *a,**kw:pytest.fail("Duplicate performed new proof"))
    if damage is None:
        q.finish(db,row,credential,claim,now,result=result)
    else:
        with pytest.raises(q.BrowserQualificationPending):
            q.finish(db,row,credential,claim,now,result=result)
    assert len(writes)==2 and row.completed_at==completed


@pytest.mark.parametrize("status,expected_paths",[
    (None,["/media-bundle"]), (404,["/media-bundle"]+["/media"]*7),
    (405,["/media-bundle"]+["/media"]*7), (409,["/media-bundle"]),
    (403,["/media-bundle"]), (503,["/media-bundle","/media-bundle"])])
def test_agent_batch_negotiation_and_bounded_retry(monkeypatch,status,expected_paths):
    from clientflow_runtime import livestream_browser_agent as agent
    row,header,_=fixture()
    parts={item["name"]:("asset-"+item["name"]).encode() for item in header["assets"]}
    header["assets"]=[q.asset(name,data) for name,data in parts.items()]
    calls=[]
    def request(method,path,**kw):
        route="/media-bundle" if path.endswith("/media-bundle") else "/media"
        calls.append(route)
        assert 0<kw["timeout"]<=13
        assert kw["max_response_bytes"]>0
        if len(calls)==1 and status:
            raise agent.TransportError("private",status_code=status)
        data=b"".join(parts.values()) if route=="/media-bundle" else parts[path.rsplit("/",1)[1]]
        return SimpleNamespace(body=data)
    transport=SimpleNamespace(request=request)
    monkeypatch.setattr(agent.time,"monotonic",lambda:100.)
    call=lambda:agent.fetch_media(transport,"/job",{"claim_token":"private"},header,113.)
    if status in (409,403):
        with pytest.raises(agent.TransportError):
            call()
    else:
        assert bytes(call())==b"".join(parts.values())
    assert calls==expected_paths


@pytest.mark.parametrize("first,expected,success",[
    (None,1,True),(503,2,True),(408,2,True),(409,1,False),(403,1,False),
    ("socket",2,True),("malformed",2,True),("expired",1,False),("persistent",2,False)])
def test_agent_final_receipt_redelivery_preserves_exact_payload_and_original_budget(
        monkeypatch,capsys,first,expected,success):
    from clientflow_runtime import livestream_browser_agent as agent
    row,header,result=fixture()
    calls=[]
    clock=[100.]
    monkeypatch.setattr(agent.time,"monotonic",lambda:clock[0])
    monkeypatch.setattr(agent,"require_job_geometry",lambda *_:None)
    def submit(method,path,**kw):
        calls.append((path,kw["json_body"],kw["timeout"]))
        if first=="persistent" or (len(calls)==1 and first is not None):
            if first=="socket": raise OSError("private")
            if first=="malformed": return {"ok":False}
            if first=="expired":
                clock[0]=155.
                raise OSError("private")
            raise agent.TransportError("private",status_code=503 if first=="persistent" else first)
        return {"ok":True}
    transport=SimpleNamespace(json_request=submit)
    call=lambda:agent.submit_completion(transport,"/job",{"claim_token":"private"},header,result,155.)
    if success:
        call()
    else:
        with pytest.raises(agent.CompletionUncertain):
            call()
    assert len(calls)==expected
    assert all(path=="/job/complete" and data=={"claim_token":"private","result":result}
               and 0<timeout<=8 for path,data,timeout in calls)
    assert "private" not in capsys.readouterr().out


def test_agent_validates_snapshot_before_socket_activation(monkeypatch):
    from clientflow_runtime import livestream_browser_agent as agent
    row,header,result=fixture()
    phases=[]
    monkeypatch.setattr(agent,"require_job_geometry",lambda *_:phases.append("geometry"))
    def fetch(*a):
        phases.append("fetch")
        raise ValueError("private")
    monkeypatch.setattr(agent,"fetch_media",fetch)
    monkeypatch.setattr(agent.socket,"socket",lambda *_:pytest.fail("Unverified media activated worker"))
    transport=SimpleNamespace(credential=SimpleNamespace(client_id=27))
    with pytest.raises(ValueError):
        agent.run_job(transport,{"header":header,"claim_token":"x"*32})
    assert phases==["geometry","fetch"]


def test_agent_uncertain_completion_never_sends_contradictory_failure(monkeypatch,tmp_path):
    from clientflow_runtime import livestream_browser_agent as agent
    _,header,_=fixture()
    producer=tmp_path/"producer.json"
    producer.write_text('{"state":"running"}')
    monkeypatch.setattr(agent,"PRODUCER_STATUS_PATH",producer)
    monkeypatch.setattr(agent,"capability",lambda:1)
    def uncertain(*a):
        raise agent.CompletionUncertain("private")
    monkeypatch.setattr(agent,"run_job",uncertain)
    requests=[]
    def request(method,path,**kw):
        requests.append(path)
        assert path.endswith("/claim")
        return {"offer":{"header":header,"claim_token":"x"*32}}
    stopped=SimpleNamespace(wait=lambda _:bool(requests))
    agent.worker(SimpleNamespace(credential=SimpleNamespace(client_id=27),json_request=request),stopped)
    assert len(requests)==1


def test_bounded_http_media_body_does_not_read_unbounded_response(monkeypatch):
    from clientflow_runtime import net
    import io
    calls=[]
    class Response(io.BytesIO):
        status=200
        headers={}
        def read(self,size=-1):
            calls.append(size)
            return super().read(size)
    transport=object.__new__(net.DomainTransport)
    transport._ssl_context=None
    monkeypatch.setattr(net,"urlopen",lambda *a,**kw:Response(b"a"*100))
    with pytest.raises(net.TransportError,match="exceeds exact media bound"):
        transport._raw_request("POST","https://example.invalid",body=b"",headers={},timeout=1,max_response_bytes=8)
    assert calls==[9]
    response=transport._raw_request("POST","https://example.invalid",body=b"",headers={},timeout=1,max_response_bytes=100)
    assert response.body==b"a"*100 and calls[-1]==101


def test_agent_complete_socket_wire_and_receipt_handoff(monkeypatch):
    """Actual framed local socket bytes and result handoff, simulated browser."""
    from clientflow_runtime import livestream_browser_agent as agent
    import socket
    import threading
    row,header,result=fixture()
    parts={item["name"]:("asset-"+item["name"]).encode() for item in header["assets"]}
    header["assets"]=[q.asset(name,data) for name,data in parts.items()]
    result["asset_sha256"]=wire.asset_fingerprint(header)
    left,right=socket.socketpair()
    right.settimeout(3)
    errors=[]
    calls=[]
    class Connected:
        def __enter__(self): return self
        def __exit__(self,*a): left.close()
        def connect(self,path): calls.append("connect")
        def settimeout(self,timeout): left.settimeout(timeout)
        def sendall(self,data): left.sendall(data)
        def recv(self,n): return left.recv(n)
    def worker():
        try:
            with right:
                actual=wire.validate_header(wire.read_json(right))
                assert actual==header
                for item in actual["assets"]:
                    assert wire.verify_asset(item,wire.recv_exact(right,item["size"]))==parts[item["name"]]
                wire.send_json(right,{"ok":True,"result":result})
        except Exception as exc:
            errors.append(exc)
    thread=threading.Thread(target=worker,daemon=True)
    thread.start()
    monkeypatch.setattr(agent.socket,"socket",lambda *_:Connected())
    monkeypatch.setattr(agent,"require_job_geometry",lambda *_:calls.append("geometry"))
    def media(method,path,**kw):
        assert path.endswith("/media-bundle")
        calls.append("media")
        return SimpleNamespace(body=b"".join(parts.values()))
    def receipt(method,path,**kw):
        assert path.endswith("/complete")
        assert kw["json_body"]=={"claim_token":"x"*32,"result":result}
        calls.append("receipt")
        return {"ok":True}
    try:
        agent.run_job(SimpleNamespace(credential=SimpleNamespace(client_id=27),
            request=media,json_request=receipt),{"header":header,"claim_token":"x"*32})
    finally:
        left.close()
        thread.join(timeout=4)
    assert not thread.is_alive() and not errors
    assert calls==["geometry","media","geometry","connect","geometry","geometry","receipt"]
