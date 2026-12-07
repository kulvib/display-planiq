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
                   "media_advance_ms":300,"object_fit":"contain"}}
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
                   {"object_fit":"fill"},{"decoded_frames":2},{"pixels":"never"}):
        metrics={**result["metrics"],**change}
        with pytest.raises(ValueError):
            q.validate_result(row,{**result,"metrics":metrics})
        with pytest.raises(ValueError):
            wire.validate_metrics(metrics,header)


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
