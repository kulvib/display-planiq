"""RD capture must not depend on optional GNOME keyboard injection initialization."""
from __future__ import annotations

import ast
import base64
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
WORKER = ROOT / "client/runtime/clientflow_runtime/remote_desktop_mutter_worker.py"


def test_capture_does_not_initialize_keyboard_but_text_still_does() -> None:
    source = WORKER.read_text(encoding="utf-8")
    tree = ast.parse(source)
    worker_class = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "Worker")

    calls = {"keyboard_init": 0, "capture": 0, "keyboard_close": 0}

    class Cast:
        def __init__(self):
            pass

        def start(self, monitor):
            return 111, "DP-1"

        def close(self):
            pass

    class Pipeline:
        def __init__(self):
            pass

        def close(self):
            pass

        def ensure(self, *_args, **_kwargs):
            pass

        def capture(self):
            calls["capture"] += 1
            return b"jpeg-frame", 1280, 720, "new", 123, 456.0

    class Keyboard:
        def __init__(self):
            calls["keyboard_init"] += 1

        def type_text(self, text):
            assert text == "ok"

        def close(self):
            calls["keyboard_close"] += 1

    namespace: dict[str, Any] = {
        "Any": Any, "base64": base64, "MutterScreenCast": Cast,
        "MutterKeyboard": Keyboard, "FramePipeline": Pipeline,
    }
    exec(compile(ast.Module(body=[worker_class], type_ignores=[]), str(WORKER), "exec"), namespace)
    worker = namespace["Worker"]()
    assert calls["keyboard_init"] == 0
    result = worker.capture({"action": "capture", "width": 1280, "height": 720, "quality": 85})
    assert result["ok"] is True
    assert result["sample_kind"] == "new"
    assert result["sample_observed_ns"] == 123
    assert result["sample_observed_at"] == 456.0
    assert calls["capture"] == 1
    assert calls["keyboard_init"] == 0
    assert worker.text({"text": "ok"})["ok"] is True
    assert calls["keyboard_init"] == 1
    worker.close()
    assert calls["keyboard_close"] == 1
    assert worker.keyboard is None


def test_cached_buffer_preserves_the_original_sample_observation():
    source = WORKER.read_text(encoding="utf-8")
    tree = ast.parse(source)
    pipeline_class = next(node for node in tree.body
                          if isinstance(node, ast.ClassDef) and node.name == "FramePipeline")

    from types import SimpleNamespace
    class Pipeline:
        def get_bus(self):
            return SimpleNamespace(pop_filtered=lambda _: None)
    class Sink:
        def try_pull_sample(self, _timeout):
            return None

    gst = SimpleNamespace(SECOND=1, MessageType=SimpleNamespace(ERROR=1, EOS=2))
    namespace = {"Gst": gst, "GstApp": SimpleNamespace()}
    exec(compile(ast.Module(body=[pipeline_class], type_ignores=[]), str(WORKER), "exec"), namespace)
    pipe = namespace["FramePipeline"]()
    pipe.pipeline, pipe.sink = Pipeline(), Sink()
    pipe.last_frame = b"previous"
    pipe.last_geometry = (1280, 720)
    pipe.last_observation = (123, 456.0)
    assert pipe.capture() == (b"previous", 1280, 720, "cached", 123, 456.0)
    assert pipe.capture() == (b"previous", 1280, 720, "cached", 123, 456.0)
    pipe.pipeline = None
    pipe.close()
    assert pipe.last_observation is None and pipe.last_frame is None


def test_dmabuf_pipeline_is_visual_only_and_preserves_rgb_contract():
    import sys
    import pytest
    sys.path.insert(0, str(WORKER.parent))
    tree = ast.parse(WORKER.read_text(encoding="utf-8"))
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == "FramePipeline")
    scope = {}
    exec(compile(ast.Module(body=[cls], type_ignores=[]), str(WORKER), "exec"), scope)
    describe = scope["FramePipeline"].description
    normal = describe(111, 480, 270, 90, visual=True)
    dmabuf = describe(111, 480, 270, 90, source_mode="dmabuf", visual=True)
    assert "memory:DMABuf" not in normal
    assert "memory:DMABuf),format=DMA_DRM" in dmabuf
    assert "glupload ! glcolorconvert" in dmabuf
    assert "gldownload ! video/x-raw,format=RGBA" in dmabuf
    assert "video/x-raw,width=480,height=270,pixel-aspect-ratio=1/1,format=RGB" in dmabuf
    with pytest.raises(ValueError):
        describe(111, 480, 270, 90, source_mode="dmabuf")


def test_visual_dmabuf_waits_for_real_nonuniform_samples_and_preserves_normal_capture():
    import sys
    import pytest
    sys.path.insert(0, str(WORKER.parent))
    tree = ast.parse(WORKER.read_text(encoding="utf-8"))
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == "Worker")
    marker = "010011100101010110101001"
    row = b"".join(bytes((192,32,32) if bit == "0" else (32,32,192))*20 for bit in marker)
    valid = row * 270
    blank = bytes(len(valid))
    modes = []
    samples = []

    class Cast:
        area_binding = None
        def start(self, monitor, *, visual=False):
            return 111, "DP-1"
        def check_area(self):
            pass
        def close(self):
            pass

    class Pipeline:
        def ensure(self, *_args, **kwargs):
            modes.append(kwargs["source_mode"])
        def capture(self, *, visual=False):
            if not visual:
                return b"jpeg", 1280, 720, "new", 100, 1.0
            return samples.pop(0)
        def close(self):
            pass

    scope = {"Any": Any, "base64": base64, "MutterScreenCast": Cast,
             "FramePipeline": Pipeline}
    exec(compile(ast.Module(body=[cls], type_ignores=[]), str(WORKER), "exec"), scope)
    worker = scope["Worker"](visual_dmabuf=True)
    request = {"action": "capture", "width": 480, "height": 270,
               "visual_marker": marker}
    samples.extend([(blank, 480, 270, "new", 1, 1.0),
                    (valid, 480, 270, "new", 2, 1.0)])
    result = worker.capture(request)
    assert result["marker_visible"] and result["nonuniform"]
    assert result["sample_observed_ns"] == 2 and modes == ["dmabuf"]
    samples.extend((blank, 480, 270, "new", i, 1.0) for i in (3, 4, 5))
    result = worker.capture(request)
    assert not result["nonuniform"] and not result["marker_visible"]
    assert result["sample_observed_ns"] == 5 and not samples
    worker.capture({"action": "capture"})
    assert modes[-1] == "normal"
    samples.extend([(blank, 480, 270, "new", 6, 1.0),
                    (valid, 480, 270, "new", 6, 1.0)])
    scope["_report_visual_capture_denial"] = lambda *_: None
    with pytest.raises(ValueError, match="Missing new exact"):
        worker.capture(request)


def test_visual_area_isolated_from_ordinary_capture_and_disables_dma_fallback():
    import sys
    import pytest
    sys.path.insert(0,str(WORKER.parent))
    tree=ast.parse(WORKER.read_text(encoding="utf-8"))
    cls=next(node for node in tree.body if isinstance(node,ast.ClassDef) and node.name=="Worker")
    marker="010011100101010110101001"
    row=b"".join(bytes((192,32,32) if bit=="0" else (32,32,192))*20 for bit in marker)
    samples=[(row*270,480,270,"new",1,1.0)]
    modes=[]
    starts=[]
    class Cast:
        area_binding=None
        changed=False
        def start(self,monitor,*,visual=False):
            starts.append(visual)
            self.area_binding=(5,"DP-1",(0,0,2560,1080)) if visual else None
            return 111,"DP-1"
        def close(self):
            self.area_binding=None
        def check_area(self):
            if self.changed:
                raise ValueError("Visual qualification capture topology changed")
    class Pipeline:
        def ensure(self,*args,**kwargs):
            modes.append(kwargs["source_mode"])
        def capture(self,*,visual=False):
            return samples.pop(0) if visual else (b"jpeg",1280,720,"new",2,1.0)
        def close(self):
            pass
    scope={"Any":Any,"base64":base64,"MutterScreenCast":Cast,"FramePipeline":Pipeline,
           "_report_visual_capture_denial":lambda *args:None}
    exec(compile(ast.Module(body=[cls],type_ignores=[]),str(WORKER),"exec"),scope)
    worker=scope["Worker"](visual_dmabuf=True)
    request={"action":"capture","width":480,"height":270,"visual_marker":marker}
    assert worker.capture(request)["marker_visible"] is True
    assert starts==[True] and modes==["normal"]
    worker.capture({"action":"capture"})
    assert starts==[True,False] and modes==["normal","normal"]
    worker.cast.changed=True
    with pytest.raises(ValueError,match="topology changed"):
        worker.capture(request)
    assert worker.node_id is None and worker.cast.area_binding is None
