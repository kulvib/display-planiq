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
                   "media_advance_ms":300,"nonuniform_frames":3,"object_fit":"contain"}}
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
                   {"nonuniform_frames":0},{"nonuniform_frames":True},{"nonuniform_frames":5}):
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
    assert q.CAPABILITY == wire.CAPABILITY == "browser_playback_content_probe"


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
    monkeypatch.setattr(ls,"current_generation",lambda *_:generation)
    monkeypatch.setattr(ls,"explicit_stop_latched",lambda *_:False)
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
    def live(*a):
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
    monkeypatch.setattr(live_module,"observe_live_runtime",lambda *a:rows)
    for execution,expected in ((True,"display_sleep"),(False,"livestream_credential")):
        with pytest.raises(q.BrowserQualificationPending) as caught:
            q.context(session,27,runtime_commit="a"*40,now=datetime.now(timezone.utc),
                      execution=execution)
        assert q.pending_phase(caught.value)==expected
