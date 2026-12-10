"""Required real GStreamer RGB/JPEG contract; synthetic pixels only.

The pipeline suffix and frame reader are the production implementation.
No Mutter node, client credential, monitor or physical PASS is simulated.
Run with system Python (PyGObject and distro GStreamer packages).
"""
import pathlib
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]
                      / "client/runtime/clientflow_runtime"))

import remote_desktop_mutter_worker as worker  # noqa: E402
import remote_desktop_visual_pattern as pattern  # noqa: E402

Gst = worker.Gst
MARKER = "010011100101010110101001"
WIDTH, HEIGHT = pattern.WIDTH, pattern.HEIGHT
RGB = b"".join(bytes((192, 32, 32) if bit == "0" else (32, 32, 192))
               * 20 for bit in MARKER) * HEIGHT


def exercise(visual):
    description = worker.FramePipeline.description(1, WIDTH, HEIGHT, 90, visual=visual)
    assert ("jpegenc" not in description) is visual
    assert ("format=RGB" in description) is visual
    suffix = description.split(" ! queue ", 1)[1]
    source = (
        "appsrc name=synthetic is-live=true format=time "
        f"caps=video/x-raw,format=RGB,width={WIDTH},height={HEIGHT},framerate=30/1 "
    )
    pipe = worker.FramePipeline()
    pipe.pipeline = Gst.parse_launch(source + "! queue " + suffix)
    pipe.sink = pipe.pipeline.get_by_name("frame_sink")
    appsrc = pipe.pipeline.get_by_name("synthetic")
    try:
        assert pipe.pipeline.set_state(Gst.State.PLAYING) != Gst.StateChangeReturn.FAILURE
        buffer = Gst.Buffer.new_allocate(None, len(RGB), None)
        assert buffer.fill(0, RGB) == len(RGB)
        buffer.pts = 0
        buffer.duration = Gst.SECOND // 30
        assert appsrc.emit("push-buffer", buffer) == Gst.FlowReturn.OK
        started = time.monotonic_ns()
        frame, width, height, kind, stamp, _ = pipe.capture(visual=visual)
        assert (width, height, kind) == (WIDTH, HEIGHT, "new") and stamp >= started
        if visual:
            assert frame == RGB
            assert pattern.measure_pixels(frame, width=width, height=height,
                stride=width * 3, channels=3, marker=MARKER) == {
                    "marker_visible": True, "nonuniform": True}
            try:
                pipe.capture(visual=True)
            except RuntimeError as exc:
                assert "ingen frame" in str(exc)
            else:
                raise AssertionError("Visual qualification accepted a cached frame")
        else:
            assert frame.startswith(b"\xff\xd8") and frame.endswith(b"\xff\xd9")
            assert pipe.capture()[:4] == (frame, width, height, "cached")
    finally:
        pipe.close()


if __name__ == "__main__":
    Gst.init(None)
    exercise(True)
    exercise(False)
    print("GSTREAMER_VISUAL_RGB_AND_ORDINARY_JPEG=PASS")
