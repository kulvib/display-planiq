"""63D-15: deterministic zero-frame alternate buffer policy for both media domains.

No actual Mutter session, screen, PipeWire server, display data or network.
All capture tests stub GStreamer and operate only on pipeline specifications.
"""
from __future__ import annotations

import ast
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "client/runtime"))

from clientflow_runtime import livestream_producer  # noqa: E402

LIVESTREAM = ROOT / "client/runtime/clientflow_runtime/livestream_wayland_capture.py"
REMOTE = ROOT / "client/runtime/clientflow_runtime/remote_desktop_mutter_worker.py"


def _ast_entry(path, name):
    return next(
        node for node in ast.parse(path.read_text(encoding="utf-8")).body
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name == name
    )


def test_livestream_normal_then_bounded_capture_policy(monkeypatch):
    class Pipe:
        pass

    descriptions = []
    Gst = SimpleNamespace(Pipeline=Pipe, parse_launch=lambda desc: (descriptions.append(desc), Pipe())[1])
    scope = {"Gst": Gst}
    exec(compile(ast.Module(body=[_ast_entry(LIVESTREAM, "_build_pipeline")], type_ignores=[]), str(LIVESTREAM), "exec"), scope)
    build = scope["_build_pipeline"]

    for mode in ("normal", "bounded"):
        build(63, Path("/tmp/test"), 10, 12000, "veryfast", 2, 8, source_mode=mode)

    original, alternative = descriptions
    assert "pipewiresrc name=capture_source path=63" in original
    assert "use-bufferpool=" not in original
    assert "max-buffers=" not in original
    assert "min-buffers=" not in original
    assert "min-buffers=2 max-buffers=4 use-bufferpool=false" in alternative
    for desc in descriptions:
        assert "x264enc name=h264_encoder tune=zerolatency" in desc
        assert "video/x-raw,format=I420,framerate=10/1" in desc
        assert "hlssink target-duration=2 playlist-length=8" in desc
        assert "width=" not in desc and "height=" not in desc
        assert "videoscale" not in desc
    with pytest.raises(ValueError, match="Unknown PipeWire source mode"):
        build(63, Path("/tmp/test"), 10, 12000, "veryfast", 2, 8, source_mode="unsafe")


def test_producer_fallback_only_after_first_failed_attempt_and_generation_reset(monkeypatch):
    assert [livestream_producer.capture_source_mode(n) for n in (0, 1, 2, 9)] == [
        "normal", "bounded", "bounded", "bounded"
    ]
    producer = livestream_producer.Producer.__new__(livestream_producer.Producer)
    producer._retry_attempts = 0
    producer._retry_generation = None
    producer._retry_deadline = 0.0
    producer._healthy_since = None
    assert livestream_producer.capture_source_mode(producer._retry_attempts) == "normal"
    producer._reset_retry("f3056c30-d524-4a8d-9dd5-cc43fbcd41b6")
    producer._retry_attempts = 1
    assert livestream_producer.capture_source_mode(producer._retry_attempts) == "bounded"
    producer._reset_retry("5f166a2e-edfc-45ef-b4dc-286c3e799416")
    assert producer._retry_attempts == 0
    assert livestream_producer.capture_source_mode(producer._retry_attempts) == "normal"


def test_producer_only_passes_fixed_mode_argument_to_unprivileged_child(monkeypatch, tmp_path):
    import uuid
    monkeypatch.setattr(livestream_producer, "mutter_dmabuf_candidate", lambda: False)
    producer = livestream_producer.Producer.__new__(livestream_producer.Producer)
    producer.generation_id = None
    producer.process = None
    producer._retry_attempts = 1
    producer._configuration = lambda: (10, 12000, "veryfast", 2, 8)
    producer._resolve_wayland_user = lambda: ("clientflow-kiosk", 1001, 1001, "/home/clientflow-kiosk", Path("/run/user/1001"))
    producer._prepare_capture_state = lambda _u, _i: tmp_path / "cache"
    producer._prepare_output = lambda _g, _u, _i: tmp_path / "output"
    producer._wait_ready = lambda _, **_kw: None
    statuses = []
    producer._status = lambda state, **kw: statuses.append((state, kw))
    calls = []

    class Child:
        pid = 1234
        def poll(self):
            return None

    def popen(cmd, **kw):
        calls.append((cmd, kw))
        return Child()

    monkeypatch.setattr(livestream_producer.subprocess, "Popen", popen)
    producer._start(str(uuid.uuid4()))
    assert len(calls) == 1
    cmd, options = calls[0]
    assert cmd[cmd.index("--source-mode") + 1] == "bounded"
    assert "--output" in cmd
    assert options["stdin"] == livestream_producer.subprocess.DEVNULL
    assert options["close_fds"] is True
    assert options["start_new_session"] is True
    assert options["env"]["XDG_SESSION_TYPE"] == "wayland"
    assert [s for s, _ in statuses] == ["starting", "running"]
    assert all(data["source_mode"] == "bounded" for _, data in statuses)


def _load_remote_class(name, scope):
    exec(compile(ast.Module(body=[_ast_entry(REMOTE, name)], type_ignores=[]), str(REMOTE), "exec"), scope)
    return scope[name]


def test_remote_pipeline_preserves_native_and_scaled_geometry_in_both_modes():
    descriptions = []

    class Sink:
        pass

    class Pipeline:
        def get_by_name(self, key):
            assert key == "frame_sink"
            return Sink()
        def set_state(self, _):
            return "SUCCESS"

    Gst = SimpleNamespace(
        Pipeline=Pipeline,
        parse_launch=lambda description: (descriptions.append(description), Pipeline())[1],
        State=SimpleNamespace(PLAYING="PLAYING", NULL="NULL"),
        StateChangeReturn=SimpleNamespace(FAILURE="FAILURE"),
    )
    FramePipeline = _load_remote_class(
        "FramePipeline", {"Gst": Gst, "GstApp": SimpleNamespace(AppSink=Sink)}
    )
    obj = FramePipeline()
    obj.ensure(63, 1280, 720, 85, native=True, source_mode="normal")
    obj.ensure(63, 1280, 720, 85, native=True, source_mode="bounded")
    obj.ensure(63, 1280, 720, 85, native=False, source_mode="bounded")
    obj.ensure(63, 1280, 720, 85, native=False, source_mode="bounded")
    assert len(descriptions) == 3  # identical spec reuses running pipeline
    assert "use-bufferpool=" not in descriptions[0]
    assert "min-buffers=2 max-buffers=4 use-bufferpool=false" in descriptions[1]
    assert "min-buffers=2 max-buffers=4 use-bufferpool=false" in descriptions[2]
    assert "videoscale" not in descriptions[0] + descriptions[1]
    assert "videoscale" in descriptions[2]
    assert "pixel-aspect-ratio=1/1" in descriptions[2]
    assert "width=1280,height=720" in descriptions[2]
    assert "appsink name=frame_sink max-buffers=1 drop=true sync=false" in descriptions[2]
    with pytest.raises(ValueError, match="Ukendt PipeWire source mode"):
        obj.ensure(63, 1280, 720, 85, source_mode="unknown")


def test_remote_retries_just_once_with_bounded_buffers_only_on_no_frame():
    for first_error, expected_modes in (
        ("GStreamer returnerede ingen frame", ["normal", "bounded"]),
        ("Mutter returnerede ingen PipeWire-node", ["normal", "normal"]),
    ):
        seen = []

        class Cast:
            def start(self, monitor):
                assert monitor is None
                return 63, "HDMI-1"
            def close(self):
                pass

        class Pipeline:
            def close(self):
                pass
            def ensure(self, *_args, source_mode="normal", **_kw):
                seen.append(source_mode)
            def capture(self):
                if len(seen) == 1:
                    raise RuntimeError(first_error)
                return b"fake-jpeg", 1280, 720, "new", 123456789, 1000.0

        scope = {"MutterScreenCast": Cast, "FramePipeline": Pipeline,
                 "base64": __import__("base64")}
        Worker = _load_remote_class("Worker", scope)
        worker = Worker()
        result = worker.capture({"action": "capture", "width": 1280, "height": 720, "quality": 85})
        assert result["mime_type"] == "image/jpeg"
        assert result["monitor"] == "HDMI-1"
        assert result["sample_kind"] == "new"
        assert result["sample_observed_ns"] == 123456789
        assert result["sample_observed_at"] == 1000.0
        assert seen == expected_modes
        assert worker.source_mode == expected_modes[-1]
        assert worker.node_id == 63
        assert worker.monitor == "HDMI-1"
        worker.stop_capture()
        assert worker.source_mode == "normal"


def test_remote_double_zero_frame_failure_has_bounded_termination():
    seen = []

    class Cast:
        def start(self, _):
            return 63, "HDMI-1"
        def close(self):
            pass

    class Pipeline:
        def close(self):
            pass
        def ensure(self, *_args, source_mode="normal", **_kw):
            seen.append(source_mode)
        def capture(self):
            raise RuntimeError("GStreamer returnerede ingen frame")

    scope = {"MutterScreenCast": Cast, "FramePipeline": Pipeline,
             "base64": __import__("base64")}
    Worker = _load_remote_class("Worker", scope)
    worker = Worker()
    with pytest.raises(RuntimeError, match="Mutter/PipeWire capture kunne ikke genetableres"):
        worker.capture({"action": "capture", "width": 1280, "height": 720, "quality": 85})
    assert seen == ["normal", "bounded"]
    assert worker.node_id is None
    assert worker.source_mode == "normal"


def test_phase63d13_update_coordinator_fix_is_still_in_source():
    transaction = (ROOT / "client/release/lib/clientflow_release/transaction.py").read_text()
    controller = (ROOT / "client/release/lib/clientflow_release/update_controller.py").read_text()
    assert "expected_update_deployment_id" in transaction
    assert "expected_update_deployment_id=snapshot.deployment_id" in controller


def _fake_livestream_start(monkeypatch, tmp_path, *, first_error, second_error=None, dmabuf=False):
    import uuid
    monkeypatch.setattr(livestream_producer, "mutter_dmabuf_candidate", lambda: dmabuf)
    producer = livestream_producer.Producer.__new__(livestream_producer.Producer)
    producer._retry_attempts = 0
    producer.generation_id = None
    producer.process = None
    producer.logger = SimpleNamespace(warning=lambda *_args, **_kw: None)
    producer._configuration = lambda: (10, 12000, "veryfast", 2, 8)
    producer._resolve_wayland_user = lambda: ("clientflow-kiosk", 1001, 1001, "/home/clientflow-kiosk", Path("/run/user/1001"))
    producer._prepare_capture_state = lambda _u, _i: tmp_path / "cache"
    producer._prepare_output = lambda _g, _u, _i: tmp_path / "output"
    modes = []
    timeouts = []
    states = []

    class Child:
        pid = 2345
        def poll(self):
            return None

    def popen(cmd, **_kw):
        modes.append(cmd[cmd.index("--source-mode") + 1])
        return Child()

    def wait(_path, *, timeout):
        timeouts.append(timeout)
        if len(timeouts) == 1 and first_error:
            raise RuntimeError(first_error)
        if len(timeouts) == 2 and second_error:
            raise RuntimeError(second_error)

    producer._status = lambda state, **_kw: states.append(state)
    producer._stop = lambda: (
        states.append("stopped"), setattr(producer, "process", None),
        setattr(producer, "generation_id", None),
    )
    producer._wait_ready = wait
    monkeypatch.setattr(livestream_producer.subprocess, "Popen", popen)
    return producer, modes, timeouts, states, str(uuid.uuid4())


def test_livestream_ready_fallback_completes_before_agent_command_expires(monkeypatch, tmp_path):
    producer, modes, timeouts, states, generation = _fake_livestream_start(
        monkeypatch, tmp_path,
        first_error="Wayland capture blev ikke HLS-klar inden for 12 sekunder",
    )
    producer._start(generation)
    assert modes == ["normal", "bounded"]
    assert timeouts == [12.0, 25.0]
    assert sum(timeouts) + 2.0 + 15.0 < 60.0  # margins and bounded child cleanup
    assert states == ["starting", "stopped", "starting", "running"]
    assert producer.generation_id == generation


def test_livestream_non_timeout_error_does_not_attempt_bounded_mode(monkeypatch, tmp_path):
    producer, modes, timeouts, states, generation = _fake_livestream_start(
        monkeypatch, tmp_path, first_error="No valid Mutter monitor found",
    )
    with pytest.raises(RuntimeError, match="No valid Mutter monitor found"):
        producer._start(generation)
    assert modes == ["normal"]
    assert timeouts == [12.0]
    assert states == ["starting", "stopped"]


def test_livestream_failed_bounded_retry_stops_no_duplicate_third_capture(monkeypatch, tmp_path):
    producer, modes, timeouts, states, generation = _fake_livestream_start(
        monkeypatch, tmp_path,
        first_error="Wayland capture blev ikke HLS-klar inden for 12 sekunder",
        second_error="Wayland capture blev ikke HLS-klar inden for 25 sekunder",
    )
    with pytest.raises(RuntimeError, match="25 sekunder"):
        producer._start(generation)
    assert modes == ["normal", "bounded"]
    assert states == ["starting", "stopped", "starting", "stopped"]
    assert "running" not in states


def test_stop_wait_retains_shorter_default():
    import inspect
    from clientflow_runtime import livestream_agent
    assert inspect.signature(livestream_agent.LivestreamHandler._wait_producer).parameters["timeout"].default == 45.0


def test_first_segment_at_deadline_is_not_discarded(monkeypatch, tmp_path):
    producer = livestream_producer.Producer.__new__(livestream_producer.Producer)
    producer.process = SimpleNamespace(poll=lambda: None)
    clock = [0.0]

    def sleep(seconds):
        clock[0] += seconds
        if clock[0] >= 25.05:
            (tmp_path / "index.m3u8").write_text("#EXTM3U\n#EXTINF:1.0,\nsegment-000000001.ts\n")
            (tmp_path / "segment-000000001.ts").write_bytes(b"media")

    monkeypatch.setattr(livestream_producer, "time", SimpleNamespace(
        monotonic=lambda: clock[0], sleep=sleep,
    ))
    producer._wait_ready(tmp_path, timeout=25.0)
    assert 25.05 <= clock[0] <= 26.0


def test_zero_frame_timeout_still_bounded_and_dead_child_rejected(monkeypatch, tmp_path):
    producer = livestream_producer.Producer.__new__(livestream_producer.Producer)
    producer.process = SimpleNamespace(poll=lambda: None)
    clock = [0.0]
    monkeypatch.setattr(livestream_producer, "time", SimpleNamespace(
        monotonic=lambda: clock[0], sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds),
    ))
    with pytest.raises(RuntimeError, match="25 sekunder"):
        producer._wait_ready(tmp_path, timeout=25.0)
    assert clock[0] == 26.0
    producer.process = SimpleNamespace(poll=lambda: 1)
    with pytest.raises(RuntimeError, match="exit code 1"):
        producer._wait_ready(tmp_path, timeout=25.0)
    assert clock[0] == 26.0


def test_agent_waits_for_exact_running_generation_through_local_retry(monkeypatch, tmp_path):
    import json
    from clientflow_runtime import livestream_agent as agent
    path = tmp_path / "producer.json"
    clock = [0.0]
    generation = "f3056c30-d524-4a8d-9dd5-cc43fbcd41b6"

    def sleep(seconds):
        clock[0] += seconds
        state, identity = (
            ("retrying", generation) if clock[0] < 30
            else ("running", "") if clock[0] < 34
            else ("running", "different") if clock[0] < 36
            else ("running", generation)
        )
        path.write_text(json.dumps({"state": state, "generation_id": identity}))

    path.write_text(json.dumps({"state": "starting", "generation_id": generation}))
    monkeypatch.setattr(agent, "PRODUCER_STATUS_PATH", path)
    monkeypatch.setattr(agent, "time", SimpleNamespace(monotonic=lambda: clock[0], sleep=sleep))
    calls = []
    transport = SimpleNamespace(
        credential=SimpleNamespace(client_id=3),
        json_request=lambda *args, **kw: calls.append((args, kw)) or {"id": generation},
    )
    monkeypatch.setattr(agent, "call", lambda *args: None)
    result = agent.LivestreamHandler(transport)(SimpleNamespace(
        command_type="start", payload={"generation_id": generation},
    ))
    assert clock[0] == 36.0
    assert result["producer"]["generation_id"] == generation
    assert len(calls) == 1
    assert calls[0][0][1].endswith(f"/{generation}/started")


def test_agent_retry_is_bounded_and_never_acks_wrong_generation(monkeypatch, tmp_path):
    import json
    from clientflow_runtime import livestream_agent as agent
    path = tmp_path / "producer.json"
    path.write_text(json.dumps({"state": "retrying", "generation_id": "expected"}))
    clock = [0.0]
    monkeypatch.setattr(agent, "PRODUCER_STATUS_PATH", path)
    monkeypatch.setattr(agent, "time", SimpleNamespace(
        monotonic=lambda: clock[0], sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds),
    ))
    handler = agent.LivestreamHandler(None)
    with pytest.raises(agent.CommandRejected, match="kontrolleret nyt capture-forsøg") as exc:
        handler._wait_producer("expected", {"running"}, timeout=2.0)
    assert exc.value.retryable is True
    assert clock[0] == 2.0
    path.write_text(json.dumps({"state": "running", "generation_id": "wrong"}))
    with pytest.raises(agent.CommandRejected, match="nåede ikke"):
        handler._wait_producer("expected", {"running"}, timeout=2.0)
    assert clock[0] == 4.0


def test_first_bounded_attempt_accepts_observed_nineteen_second_readiness(monkeypatch, tmp_path):
    producer, modes, timeouts, states, generation = _fake_livestream_start(
        monkeypatch, tmp_path,
        first_error="Wayland capture blev ikke HLS-klar inden for 12 sekunder",
    )
    actual_wait = producer._wait_ready

    def observed_wait(path, *, timeout):
        actual_wait(path, timeout=timeout)
        if modes[-1] == "bounded" and timeout + 1.0 < 19.04:
            raise RuntimeError("Observed first segment would be discarded")
    producer._wait_ready = observed_wait
    producer._start(generation)
    assert modes == ["normal", "bounded"]
    assert timeouts == [12.0, 25.0]
    assert states[-1] == "running"


def test_start_wait_is_extended_without_extending_stop_or_acknowledging_wrong_generation(monkeypatch):
    from clientflow_runtime import livestream_agent as agent
    generation = "f3056c30-d524-4a8d-9dd5-4e8cf4e2eb46"
    waits = []
    calls = []
    transport = SimpleNamespace(
        credential=SimpleNamespace(client_id=3),
        json_request=lambda *args, **kw: calls.append((args, kw)) or {"id": generation},
    )
    handler = agent.LivestreamHandler(transport)
    monkeypatch.setattr(agent, "call", lambda *args: {"generation_id": generation})

    def wait(identity, wanted, timeout=45.0):
        waits.append((identity, wanted, timeout))
        return {"generation_id": identity, "state": next(iter(wanted))}

    monkeypatch.setattr(handler, "_wait_producer", wait)
    handler(SimpleNamespace(command_type="start", payload={"generation_id": generation}))
    handler(SimpleNamespace(command_type="stop", payload={}))
    assert waits == [(generation, {"running"}, 60.0), (generation, {"stopped"}, 45.0)]
    assert calls[0][0][1].endswith(f"/{generation}/started")
    assert calls[1][0][1].endswith(f"/{generation}/stopped")
    monkeypatch.setattr(handler, "_wait_producer", lambda *a, **k: {"state": "running", "generation_id": "wrong"})
    with pytest.raises(agent.CommandRejected, match="ikke verificeret klar"):
        handler(SimpleNamespace(command_type="start", payload={"generation_id": generation}))
    assert len(calls) == 2


@pytest.mark.parametrize("manifest,segment", [
    ("#EXTM3U\n", b"media"),
    ("#EXTM3U\n#EXTINF:1.0,\nsegment-000000002.ts\n", b"media"),
    ("#EXTM3U\n#EXTINF:1.0,\nsegment-000000001.ts\n", b""),
    ("#EXTM3U\n#EXTINF:1.0,\n../segment-000000001.ts\n", b"media"),
    ("#EXTM3U\nsegment-000000001.ts\n", b"media"),
    ("#EXTM3U\n#EXTINF:1.0,\nhttps://example.invalid/segment-000000001.ts\n", b"media"),
])
def test_local_ready_rejects_non_playable_evidence(tmp_path, manifest, segment):
    (tmp_path / "index.m3u8").write_text(manifest)
    (tmp_path / "segment-000000001.ts").write_bytes(segment)
    assert not livestream_producer.Producer._has_ready_media(tmp_path)


def test_local_ready_rejects_symlink_and_fifo_without_blocking(tmp_path):
    target = tmp_path / "target"
    target.write_bytes(b"media")
    segment = tmp_path / "segment-000000001.ts"
    segment.symlink_to(target)
    manifest = tmp_path / "index.m3u8"
    manifest.write_text("#EXTM3U\n#EXTINF:1.0,\nsegment-000000001.ts\n")
    assert not livestream_producer.Producer._has_ready_media(tmp_path)
    segment.unlink()
    segment.write_bytes(b"media")
    assert livestream_producer.Producer._has_ready_media(tmp_path)
    manifest.unlink()
    manifest.symlink_to(target)
    assert not livestream_producer.Producer._has_ready_media(tmp_path)
    manifest.unlink()
    __import__("os").mkfifo(manifest)
    assert not livestream_producer.Producer._has_ready_media(tmp_path)


def test_start_intent_change_never_launches_alternative_capture(monkeypatch, tmp_path):
    producer, modes, timeouts, states, generation = _fake_livestream_start(
        monkeypatch, tmp_path, first_error=None,
    )
    def cancelled(*args, **kwargs):
        raise livestream_producer.CaptureIntentChanged("stop requested")

    producer._wait_ready = cancelled
    with pytest.raises(livestream_producer.CaptureIntentChanged):
        producer._start(generation)
    assert modes == ["normal"]
    assert states == ["starting", "stopped"]
    assert producer.process is None
    assert producer.generation_id is None


@pytest.mark.parametrize("status,version,rc,expected", [
    ("ii", "50.1-0ubuntu2.5", 0, False),
    ("ii", "50.1-0ubuntu2.6", 0, False),
    ("ii", "50.5-0ubuntu1", 0, False),
    ("rc", "50.1-0ubuntu2.5", 0, False),
    ("ii", "50.1-0ubuntu2.5", 1, False),
])
def test_dmabuf_package_admission_is_exact(monkeypatch, status, version, rc, expected):
    def run(command, **kwargs):
        assert command[0] == "/usr/bin/dpkg-query"
        assert command[-1] == "libmutter-18-0"
        assert kwargs["timeout"] == 2
        return SimpleNamespace(stdout=f"{status} \t{version}", returncode=rc)
    monkeypatch.setattr(livestream_producer.subprocess, "run", run)
    assert livestream_producer.mutter_dmabuf_candidate() is expected


def test_dmabuf_candidate_probe_failure_is_not_admission(monkeypatch):
    def run(*args, **kwargs):
        raise OSError("no dpkg")
    monkeypatch.setattr(livestream_producer.subprocess, "run", run)
    assert livestream_producer.mutter_dmabuf_candidate() is False


def test_dmabuf_alternative_matches_physically_observed_pipeline():
    class Pipe:
        pass
    descriptions = []
    Gst = SimpleNamespace(Pipeline=Pipe, parse_launch=lambda desc: (descriptions.append(desc), Pipe())[1])
    scope = {"Gst": Gst}
    exec(compile(ast.Module(body=[_ast_entry(LIVESTREAM, "_build_pipeline")], type_ignores=[]), str(LIVESTREAM), "exec"), scope)
    for mode in ("normal", "bounded", "dmabuf"):
        scope["_build_pipeline"](70, Path("/tmp/test"), 10, 12000, "veryfast", 1, 8, source_mode=mode)
    normal, bounded, dma = descriptions
    assert "glupload" not in normal and "glupload" not in bounded
    assert "video/x-raw(memory:DMABuf),format=DMA_DRM ! glupload ! glcolorconvert" in dma
    assert "video/x-raw(memory:GLMemory),format=RGBA,texture-target=2D ! gldownload ! video/x-raw,format=RGBA" in dma
    assert "width=" not in dma and "height=" not in dma and "videoscale" not in dma
    assert "x264enc name=h264_encoder" in dma and "hlssink target-duration=1 playlist-length=8" in dma


def test_qualified_dmabuf_fallback_after_normal_timeout(monkeypatch, tmp_path):
    producer, modes, timeouts, states, generation = _fake_livestream_start(
        monkeypatch, tmp_path, first_error="Wayland capture blev ikke HLS-klar inden for 12 sekunder", dmabuf=True,
    )
    producer._start(generation)
    assert modes == ["normal", "dmabuf"]
    assert timeouts == [12.0, 25.0]
    assert states == ["starting", "stopped", "starting", "running"]


def test_dmabuf_failure_preserves_bounded_retry(monkeypatch, tmp_path):
    producer, modes, timeouts, states, generation = _fake_livestream_start(
        monkeypatch, tmp_path, first_error="Wayland capture blev ikke HLS-klar inden for 12 sekunder",
        second_error="Wayland capture-processen stoppede med exit code 1", dmabuf=True,
    )
    with pytest.raises(RuntimeError, match="exit code 1"):
        producer._start(generation)
    assert modes == ["normal", "dmabuf"]
    assert "running" not in states
    assert [livestream_producer.capture_source_mode(n, dmabuf_candidate=True) for n in range(1, 5)] == [
        "bounded", "dmabuf", "bounded", "dmabuf",
    ]


def test_qualified_normal_success_does_not_use_gl(monkeypatch, tmp_path):
    producer, modes, _, states, generation = _fake_livestream_start(
        monkeypatch, tmp_path, first_error=None, dmabuf=True,
    )
    producer._start(generation)
    assert modes == ["normal"]
    assert states == ["starting", "running"]


def _display_state(width=2560, height=1080, *, scale=1.0, transform=0,
                   primary=True, x=0, y=0, current=True):
    spec = ("HDMI-1", "vendor", "product", "serial")
    mode = ("mode", width, height, 60.0, 1.0, [1.0], {"is-current": current})
    return (5, [(spec, [mode], {})], [(x, y, scale, transform, primary, [spec], {})], {})


@pytest.mark.parametrize("width,height", [(2560, 1080), (1920, 1080), (1080, 1920), (3840, 2160)])
def test_area_selection_uses_exact_single_monitor_native_geometry(width, height):
    scope = {}
    exec(compile(ast.Module(body=[_ast_entry(LIVESTREAM, "_single_monitor_area")],
                            type_ignores=[]), str(LIVESTREAM), "exec"), scope)
    assert scope["_single_monitor_area"](_display_state(width, height)) == (
        5, "HDMI-1", (0, 0, width, height))


@pytest.mark.parametrize("kwargs", [
    {"scale": 1.25}, {"transform": 1}, {"primary": False}, {"current": False},
    {"width": 8193}, {"height": 199}, {"width": 1921},
])
def test_area_selection_does_not_infer_unsupported_geometry(kwargs):
    scope = {}
    exec(compile(ast.Module(body=[_ast_entry(LIVESTREAM, "_single_monitor_area")],
                            type_ignores=[]), str(LIVESTREAM), "exec"), scope)
    assert scope["_single_monitor_area"](_display_state(**kwargs)) is None


def test_area_selection_rejects_multiple_monitors_and_forced_mismatch():
    scope = {}
    exec(compile(ast.Module(body=[_ast_entry(LIVESTREAM, "_single_monitor_area")],
                            type_ignores=[]), str(LIVESTREAM), "exec"), scope)
    select = scope["_single_monitor_area"]
    serial, physical, logical, props = _display_state()
    assert select((serial, physical * 2, logical, props)) is None
    assert select((serial, physical, logical * 2, props)) is None
    assert select(_display_state(), "DP-1") is None
    assert select(_display_state(), "HDMI-1") is not None
    assert select(_display_state(x=-2560)) == (5, "HDMI-1", (-2560, 0, 2560, 1080))
