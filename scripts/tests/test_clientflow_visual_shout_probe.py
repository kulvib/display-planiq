"""Real pixel-buffer matcher, ordinary Shout isolation and machine lifecycle."""
import asyncio
from pathlib import Path
import sys
import uuid

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"client/runtime"))
from clientflow_runtime import remote_desktop_visual_pattern as pattern
from clientflow_runtime import remote_desktop_visual_probe as probe

MARKER = "010011100101010110101001"


def image(marker):
    row = b"".join(bytes((192,32,32) if bit=="0" else (32,32,192))*20 for bit in marker)
    return row*270


def test_actual_rgb_pixels_and_both_fullscreen_bands():
    def measure(raw):
        return pattern.measure_pixels(raw,width=480,height=270,stride=1440,channels=3,marker=MARKER)
    assert measure(image(MARKER)) == {"marker_visible":True,"nonuniform":True}
    assert not measure(image("1"*24))["marker_visible"]
    assert not measure(image("1"*24))["nonuniform"]
    mixed = image(MARKER)[:1440*135]+image("0"*24)[1440*135:]
    assert not measure(mixed)["marker_visible"]
    with pytest.raises(ValueError):
        measure(image(MARKER)[:-5])


def test_actual_local_broker_sequence_keeps_only_synthetic_metrics():
    sid = str(uuid.uuid4())
    now = [1_000_000_000]
    mapped = [None]
    calls = []
    def clock():
        return now[0]
    async def sleep(seconds):
        now[0] += int(seconds*1e9)
    def rpc(socket,request,*,timeout):
        assert socket == "local" and timeout==15
        calls.append(request["action"])
        now[0] += 100_000_000
        if request["action"] == "qualification_visual_shout":
            assert request["marker"] == MARKER
            mapped[0] = now[0]
            return {"accepted":True,"action":"shout","mapped_fullscreen":True,
                    "lifecycle_supported":True,"duration":12}
        running = mapped[0] is not None and now[0] < mapped[0]+12_000_000_000
        if request["action"] == "qualification_visual_frame":
            return {"marker_visible":running,"nonuniform":True,"monitor":"local-only",
                    "sample_observed_ns":now[0]}
        if request["action"] == "shout_status":
            return {"state":"running" if running else "completed","duration":12,
                    "request_id":uuid.UUID(sid).hex}
        assert request["action"] == "stop_capture"
        return {}
    result = asyncio.run(probe.run_probe({"type":probe.REQUEST,"session_id":sid,"marker":MARKER,
        "issued_unix_ms":1000,"expires_unix_ms":76000},
        "local",rpc=rpc,sleep=sleep,clock=clock,wall=clock))
    assert result["type"] == probe.RESULT and result["same_monitor"] is True
    assert result["marker"] == MARKER and "local-only" not in str(result)
    assert calls.count("qualification_visual_frame")==5 and calls[-1]=="stop_capture"


def test_replayed_cached_sample_prevents_overlay():
    sid = str(uuid.uuid4())
    calls=[]
    def rpc(_,request,**kwargs):
        calls.append(request["action"])
        return {"marker_visible":False,"nonuniform":True,"monitor":"local","sample_observed_ns":0}
    with pytest.raises(ValueError):
        asyncio.run(probe.run_probe({"type":probe.REQUEST,"session_id":sid,"marker":MARKER,
            "issued_unix_ms":0,"expires_unix_ms":75000},
            "local",rpc=rpc,clock=lambda:100,wall=lambda:100))
    assert calls == ["qualification_visual_frame","stop_capture"]


@pytest.mark.parametrize("now", [6001, 76000, -2001])
def test_late_or_future_challenge_never_touches_capture(now):
    calls=[]
    with pytest.raises(ValueError):
        asyncio.run(probe.run_probe({"type":probe.REQUEST,"session_id":str(uuid.uuid4()),
            "marker":MARKER,"issued_unix_ms":1000,"expires_unix_ms":76000},
            "local",rpc=lambda *a,**k:calls.append(a),wall=lambda:now*1_000_000))
    assert calls == []


def test_local_overlay_cannot_start_near_expiry():
    with pytest.raises(ValueError):
        probe.validate_window(1000,76000,56001,admission=False)
    probe.validate_window(1000,76000,56000,admission=False)
    with pytest.raises(ValueError):
        probe.validate_window(1000,76001,1000,admission=True)


def test_failed_visual_surface_logs_only_fixed_phase_and_still_cleans_up(capsys):
    sid = str(uuid.uuid4())
    calls = []
    def rpc(_, request, **kwargs):
        calls.append(request["action"])
        if request["action"] == "qualification_visual_frame":
            raise ValueError("private monitor and pixels")
        return {}
    with pytest.raises(ValueError):
        asyncio.run(probe.run_probe({"type":probe.REQUEST,"session_id":sid,"marker":MARKER,
            "issued_unix_ms":1000,"expires_unix_ms":76000},
            "local",rpc=rpc,clock=lambda:1_000_000_000,wall=lambda:1_000_000_000))
    assert calls == ["qualification_visual_frame","stop_capture"]
    assert capsys.readouterr().err.splitlines() == [
        "CLIENTFLOW_VISUAL_SHOUT_DENIED=before_surface",
        "CLIENTFLOW_VISUAL_SHOUT_SAMPLE_PHASE=capture_rpc"]


def test_raw_rgb_layout_uses_actual_offset_stride_and_rejects_truncation():
    raw = image(MARKER)
    row_bytes = pattern.WIDTH * 3
    stride = row_bytes + 16
    offset = 32
    padded = b"\x00" * offset + b"".join(
        raw[y * row_bytes:(y + 1) * row_bytes] + b"\xff" * 16
        for y in range(pattern.HEIGHT)
    )
    assert pattern.packed_rgb(padded, offset=offset, stride=stride) == raw
    for data, start, step in (
        (padded, -1, stride), (padded, offset, row_bytes - 1),
        (padded, offset, -stride), (padded[:-17], offset, stride),
        (padded, offset, 100000), (b"x" * (pattern.MAX_RAW_BYTES + 1), 0, stride),
    ):
        with pytest.raises(ValueError):
            pattern.packed_rgb(data, offset=start, stride=step)


@pytest.mark.parametrize("changes, phase", [
    ({"extra":"private"},"response_shape"),
    ({"marker_visible":True},"marker"),
    ({"nonuniform":False},"nonuniform"),
    ({"monitor":""},"monitor_identity"),
    ({"sample_observed_ns":0},"freshness"),
])
def test_pre_overlay_denials_are_distinct_and_never_admit_overlay(capsys, changes, phase):
    calls=[]
    def rpc(_,request,**kwargs):
        calls.append(request["action"])
        if request["action"] == "qualification_visual_frame":
            return {"marker_visible":False,"nonuniform":True,"monitor":"local-only",
                    "sample_observed_ns":1_000_000_000,**changes}
        assert request["action"] == "stop_capture"
        return {}
    with pytest.raises(ValueError):
        asyncio.run(probe.run_probe({"type":probe.REQUEST,"session_id":str(uuid.uuid4()),
            "marker":MARKER,"issued_unix_ms":1000,"expires_unix_ms":76000},
            "local",rpc=rpc,clock=lambda:1_000_000_000,wall=lambda:1_000_000_000))
    assert calls == ["qualification_visual_frame","stop_capture"]
    assert capsys.readouterr().err.splitlines() == [
        "CLIENTFLOW_VISUAL_SHOUT_DENIED=before_surface",
        "CLIENTFLOW_VISUAL_SHOUT_SAMPLE_PHASE="+phase]
