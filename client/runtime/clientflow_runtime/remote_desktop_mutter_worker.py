"""Remote-Desktop-owned GNOME Mutter -> PipeWire -> JPEG worker.

Executed with Ubuntu's /usr/bin/python3 so PyGObject/GStreamer can be used.
The worker is deliberately network-free and communicates only over stdin/stdout
with the local Remote Desktop capture broker.
"""
from __future__ import annotations

import base64
import ctypes
import ctypes.util
import json
import os
import signal
import subprocess
import sys
import time
from typing import Any

import gi

gi.require_version("Gio", "2.0")
gi.require_version("Gst", "1.0")
gi.require_version("GstApp", "1.0")
from gi.repository import Gio, GLib, Gst, GstApp

MUTTER_DEST = "org.gnome.Mutter.ScreenCast"
MUTTER_ROOT = "/org/gnome/Mutter/ScreenCast"
MUTTER_ROOT_IFACE = "org.gnome.Mutter.ScreenCast"
MUTTER_SESSION_IFACE = "org.gnome.Mutter.ScreenCast.Session"
MUTTER_STREAM_IFACE = "org.gnome.Mutter.ScreenCast.Stream"
DISPLAY_DEST = "org.gnome.Mutter.DisplayConfig"
DISPLAY_ROOT = "/org/gnome/Mutter/DisplayConfig"
DISPLAY_IFACE = "org.gnome.Mutter.DisplayConfig"
REMOTE_DESKTOP_DEST = "org.gnome.Mutter.RemoteDesktop"
REMOTE_DESKTOP_ROOT = "/org/gnome/Mutter/RemoteDesktop"
REMOTE_DESKTOP_ROOT_IFACE = "org.gnome.Mutter.RemoteDesktop"
REMOTE_DESKTOP_SESSION_IFACE = "org.gnome.Mutter.RemoteDesktop.Session"
MAX_FRAME_BYTES = 8 * 1024 * 1024

_STOP = False


def _stop(_signum, _frame) -> None:
    global _STOP
    _STOP = True


def _call(
    bus: Gio.DBusConnection,
    destination: str,
    path: str,
    interface: str,
    method: str,
    parameters: GLib.Variant | None = None,
    reply_signature: str | None = None,
    timeout_ms: int = 10_000,
):
    reply_type = GLib.VariantType.new(reply_signature) if reply_signature else None
    return bus.call_sync(
        destination,
        path,
        interface,
        method,
        parameters,
        reply_type,
        Gio.DBusCallFlags.NONE,
        timeout_ms,
        None,
    )


def _prepare_visual_dmabuf() -> bool:
    """No automatic visual DMA-BUF admission after I188/I194 black samples.

    Retain the explicit diagnostic pipeline and exact marker requirement;
    renewed automatic admission requires positive physical content evidence.
    """
    return False


def _require_elements() -> None:
    required = ("pipewiresrc", "queue", "videoconvert", "videoscale", "jpegenc", "appsink")
    missing = [name for name in required if Gst.ElementFactory.find(name) is None]
    if missing:
        raise RuntimeError("Mangler GStreamer-elementer: " + ", ".join(missing))


class MutterScreenCast:
    def __init__(self) -> None:
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self.session_path: str | None = None
        self.stream_path: str | None = None
        self.subscription_id = 0
        self.node_id: int | None = None
        self.loop: GLib.MainLoop | None = None
        self.monitor: str | None = None
        self.area_binding = None

    def monitor_candidates(self, preferred: str | None) -> list[str]:
        candidates: list[str] = []
        if preferred:
            candidates.append(preferred)
        result = _call(
            self.bus,
            DISPLAY_DEST,
            DISPLAY_ROOT,
            DISPLAY_IFACE,
            "GetCurrentState",
        ).unpack()
        for monitor in result[1]:
            try:
                connector = str(monitor[0][0])
            except Exception:
                continue
            if connector and connector not in candidates:
                candidates.append(connector)
        if not candidates:
            raise RuntimeError("Mutter returnerede ingen aktive monitorer")
        return candidates

    def display_state(self):
        return _call(self.bus, DISPLAY_DEST, DISPLAY_ROOT, DISPLAY_IFACE,
                     "GetCurrentState", timeout_ms=2000).unpack()

    def check_area(self):
        if self.area_binding is not None:
            from livestream_wayland_capture import _single_monitor_area
            if _single_monitor_area(self.display_state()) != self.area_binding:
                raise ValueError("Visual qualification capture topology changed")

    def start(self, preferred_monitor: str | None, *, visual: bool = False) -> tuple[int, str]:
        self.close()
        if visual:
            from livestream_wayland_capture import _single_monitor_area
            self.area_binding = _single_monitor_area(self.display_state(), preferred_monitor or "")
        options = {"disable-animations": GLib.Variant("b", True)}
        result = _call(
            self.bus,
            MUTTER_DEST,
            MUTTER_ROOT,
            MUTTER_ROOT_IFACE,
            "CreateSession",
            GLib.Variant("(a{sv})", (options,)),
            "(o)",
        )
        self.session_path = str(result.unpack()[0])
        if not self.session_path.startswith("/"):
            raise RuntimeError("Mutter returnerede ingen ScreenCast-session")

        last_error: Exception | None = None
        if self.area_binding is not None:
            _, self.monitor, area = self.area_binding
            result = _call(
                self.bus, MUTTER_DEST, self.session_path, MUTTER_SESSION_IFACE,
                "RecordArea",
                GLib.Variant("(iiiia{sv})", (*area, {"cursor-mode": GLib.Variant("u", 1)})),
                "(o)",
            )
            self.stream_path = str(result.unpack()[0])
            self.check_area()
        else:
            for connector in self.monitor_candidates(preferred_monitor):
                try:
                    result = _call(
                        self.bus,
                        MUTTER_DEST,
                        self.session_path,
                        MUTTER_SESSION_IFACE,
                        "RecordMonitor",
                        GLib.Variant(
                            "(sa{sv})",
                            (connector, {"cursor-mode": GLib.Variant("u", 1)}),
                        ),
                        "(o)",
                    )
                    self.stream_path = str(result.unpack()[0])
                    self.monitor = connector
                    break
                except Exception as exc:
                    last_error = exc
        if not self.stream_path or not self.monitor:
            raise RuntimeError(f"Ingen Mutter-monitor kunne optages: {last_error}")

        self.subscription_id = self.bus.signal_subscribe(
            MUTTER_DEST,
            MUTTER_STREAM_IFACE,
            "PipeWireStreamAdded",
            self.stream_path,
            None,
            Gio.DBusSignalFlags.NONE,
            self._on_signal,
        )
        _call(
            self.bus,
            MUTTER_DEST,
            self.session_path,
            MUTTER_SESSION_IFACE,
            "Start",
        )

        self.loop = GLib.MainLoop()
        timed_out = {"value": False}

        def timeout():
            timed_out["value"] = True
            if self.loop is not None:
                self.loop.quit()
            return GLib.SOURCE_REMOVE

        timer = GLib.timeout_add_seconds(10, timeout)
        try:
            if self.node_id is None:
                self.loop.run()
        finally:
            try:
                GLib.source_remove(timer)
            except Exception:
                pass
            self.loop = None

        if timed_out["value"] or self.node_id is None:
            raise RuntimeError("Mutter returnerede ingen PipeWire-node")
        return self.node_id, self.monitor

    def _on_signal(self, _connection, _sender, _path, _interface, signal_name, parameters) -> None:
        if signal_name != "PipeWireStreamAdded":
            return
        for value in parameters.unpack():
            if isinstance(value, int):
                self.node_id = int(value)
                if self.loop is not None:
                    self.loop.quit()
                return

    def close(self) -> None:
        if self.subscription_id:
            try:
                self.bus.signal_unsubscribe(self.subscription_id)
            except Exception:
                pass
            self.subscription_id = 0
        if self.session_path:
            try:
                _call(
                    self.bus,
                    MUTTER_DEST,
                    self.session_path,
                    MUTTER_SESSION_IFACE,
                    "Stop",
                    timeout_ms=5_000,
                )
            except Exception:
                pass
        self.session_path = None
        self.stream_path = None
        self.node_id = None
        self.monitor = None
        self.area_binding = None


class MutterKeyboard:
    """Unprivileged Unicode text injection through Mutter RemoteDesktop."""

    def __init__(self) -> None:
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        library = ctypes.util.find_library("xkbcommon")
        if not library:
            raise RuntimeError("libxkbcommon blev ikke fundet")
        self.xkb = ctypes.CDLL(library)
        self.xkb.xkb_utf32_to_keysym.argtypes = [ctypes.c_uint32]
        self.xkb.xkb_utf32_to_keysym.restype = ctypes.c_uint32
        self.session_path: str | None = None

    def _ensure_session(self) -> str:
        if self.session_path:
            return self.session_path
        result = _call(
            self.bus, REMOTE_DESKTOP_DEST, REMOTE_DESKTOP_ROOT,
            REMOTE_DESKTOP_ROOT_IFACE, "CreateSession", reply_signature="(o)",
        )
        session_path = str(result.unpack()[0])
        _call(
            self.bus, REMOTE_DESKTOP_DEST, session_path,
            REMOTE_DESKTOP_SESSION_IFACE, "Start",
        )
        self.session_path = session_path
        return session_path

    def _keysym(self, character: str) -> int:
        if character in {"\n", "\r"}:
            return 0xFF0D
        if character == "\t":
            return 0xFF09
        if ord(character) < 0x20 or ord(character) == 0x7F:
            raise ValueError(f"Kontroltegnet kan ikke indtastes sikkert: {character!r}")
        keysym = int(self.xkb.xkb_utf32_to_keysym(ord(character)))
        if keysym == 0:
            raise ValueError(f"Unicode-tegnet kan ikke oversættes: {character!r}")
        return keysym

    def _notify(self, session_path: str, keysym: int, pressed: bool) -> None:
        _call(
            self.bus, REMOTE_DESKTOP_DEST, session_path,
            REMOTE_DESKTOP_SESSION_IFACE, "NotifyKeyboardKeysym",
            GLib.Variant("(ub)", (keysym, pressed)),
        )

    def type_text(self, text: str) -> None:
        if len(text) > 1000:
            raise ValueError("Tekstinput er for langt")
        if not text:
            return
        last_error: Exception | None = None
        for attempt in range(2):
            try:
                session_path = self._ensure_session()
                for character in text:
                    keysym = self._keysym(character)
                    self._notify(session_path, keysym, True)
                    self._notify(session_path, keysym, False)
                return
            except Exception as exc:
                last_error = exc
                self.close()
                if attempt == 0:
                    continue
                break
        raise RuntimeError(f"Mutter Unicode-input fejlede: {last_error}")

    def close(self) -> None:
        if not self.session_path:
            return
        try:
            _call(
                self.bus, REMOTE_DESKTOP_DEST, self.session_path,
                REMOTE_DESKTOP_SESSION_IFACE, "Stop", timeout_ms=5_000,
            )
        except Exception:
            pass
        self.session_path = None


class FramePipeline:
    def __init__(self) -> None:
        self.pipeline: Gst.Pipeline | None = None
        self.sink: GstApp.AppSink | None = None
        self.spec: tuple[int, int, int, int, bool, str, bool] | None = None
        self.last_frame: bytes | None = None
        self.last_geometry: tuple[int, int] | None = None
        self.last_observation: tuple[int, float] | None = None
        self.visual_phase = "not_started"

    def close(self) -> None:
        if self.pipeline is not None:
            self.pipeline.set_state(Gst.State.NULL)
        self.pipeline = None
        self.sink = None
        self.spec = None
        self.last_frame = None
        self.last_geometry = None
        self.last_observation = None

    @staticmethod
    def description(node_id: int, width: int, height: int, quality: int,
                    native: bool = False, source_mode: str = "normal",
                    visual: bool = False) -> str:
        if source_mode not in {"normal", "bounded", "dmabuf"} or (source_mode == "dmabuf" and not visual):
            raise ValueError("Ukendt PipeWire source mode")
        if visual:
            from remote_desktop_visual_pattern import WIDTH, HEIGHT
            if native or (width, height) != (WIDTH, HEIGHT):
                raise ValueError("Invalid visual capture dimensions")
        # Bound negotiated capture buffers only when the initial zero-frame
        # capture failed. Default preserves the native/fast capture path.
        source_options = (
            " min-buffers=2 max-buffers=4 use-bufferpool=false"
            if source_mode == "bounded" else ""
        )
        gpu_import = (
            "! video/x-raw(memory:DMABuf),format=DMA_DRM "
            "! glupload ! glcolorconvert "
            "! video/x-raw(memory:GLMemory),format=RGBA,texture-target=2D "
            "! gldownload ! video/x-raw,format=RGBA "
            if source_mode == "dmabuf" else ""
        )
        if native:
            description = (
                f"pipewiresrc path={node_id} do-timestamp=true on-disconnect=error keepalive-time=100{source_options} "
                "! queue max-size-buffers=2 leaky=downstream "
                "! videoconvert "
                f"! jpegenc quality={quality} "
                "! appsink name=frame_sink max-buffers=1 drop=true sync=false"
            )
        else:
            # The content-free visual probe consumes actual raw RGB, not an
            # encoded image that needs an external sandboxed JPEG loader.
            raw_format = ",format=RGB" if visual else ""
            encoder = "" if visual else f"! jpegenc quality={quality} "
            description = (
                f"pipewiresrc path={node_id} do-timestamp=true on-disconnect=error keepalive-time=100{source_options} "
                f"{gpu_import}"
                "! queue max-size-buffers=2 leaky=downstream "
                "! videoconvert ! videoscale "
                f"! video/x-raw,width={width},height={height},pixel-aspect-ratio=1/1{raw_format} "
                + encoder +
                "! appsink name=frame_sink max-buffers=1 drop=true sync=false"
            )
        return description

    def ensure(
        self, node_id: int, width: int, height: int, quality: int,
        native: bool = False, source_mode: str = "normal", visual: bool = False,
    ) -> None:
        description = self.description(node_id, width, height, quality, native, source_mode, visual)
        spec = (node_id, width, height, quality, bool(native), source_mode, bool(visual))
        if self.pipeline is not None and self.spec == spec:
            return
        self.close()
        pipeline = Gst.parse_launch(description)
        if not isinstance(pipeline, Gst.Pipeline):
            raise RuntimeError("GStreamer pipeline kunne ikke oprettes")
        sink = pipeline.get_by_name("frame_sink")
        if not isinstance(sink, GstApp.AppSink):
            pipeline.set_state(Gst.State.NULL)
            raise RuntimeError("GStreamer appsink mangler")
        result = pipeline.set_state(Gst.State.PLAYING)
        if result == Gst.StateChangeReturn.FAILURE:
            pipeline.set_state(Gst.State.NULL)
            raise RuntimeError("GStreamer kunne ikke starte")
        self.pipeline = pipeline
        self.sink = sink
        self.spec = spec

    @staticmethod
    def visual_layout(caps, buffer, width: int, height: int) -> tuple[int, int]:
        from remote_desktop_visual_pattern import WIDTH, HEIGHT, MAX_RAW_BYTES
        gi.require_version("GstVideo", "1.0")
        from gi.repository import GstVideo
        if ((width, height) != (WIDTH, HEIGHT) or not caps.is_fixed()
                or caps.get_size() != 1
                or caps.get_structure(0).get_name() != "video/x-raw"
                or caps.get_structure(0).get_string("format") != "RGB"
                or not 0 < buffer.get_size() <= MAX_RAW_BYTES):
            raise ValueError("Invalid visual RGB caps or buffer size")
        layout = GstVideo.VideoInfo.new_from_caps(caps)
        if layout is None or layout.finfo.format != GstVideo.VideoFormat.RGB:
            raise ValueError("Invalid visual RGB layout")
        meta = GstVideo.buffer_get_video_meta(buffer)
        if meta is not None:
            if (meta.format != GstVideo.VideoFormat.RGB or meta.n_planes != 1
                    or (meta.width, meta.height) != (width, height)):
                raise ValueError("Invalid visual RGB video metadata")
            return int(meta.offset[0]), int(meta.stride[0])
        return int(layout.offset[0]), int(layout.stride[0])

    def capture(self, *, visual: bool = False) -> tuple[bytes, int, int, str, int, float]:
        self.visual_phase = "pipeline_ready"
        if self.pipeline is None or self.sink is None:
            raise RuntimeError("GStreamer pipeline er ikke startet")
        self.visual_phase = "pipeline_bus"
        bus = self.pipeline.get_bus()
        message = bus.pop_filtered(Gst.MessageType.ERROR | Gst.MessageType.EOS)
        if message is not None:
            if message.type == Gst.MessageType.ERROR:
                error, debug = message.parse_error()
                raise RuntimeError(f"GStreamer-fejl: {error.message}; debug={debug or ''}")
            raise RuntimeError("GStreamer-stream stoppede")

        self.visual_phase = "new_sample"
        sample = self.sink.try_pull_sample(2 * Gst.SECOND)
        if sample is None:
            if (not visual and self.last_frame is not None and self.last_geometry is not None
                    and self.last_observation is not None):
                return self.last_frame, *self.last_geometry, "cached", *self.last_observation
            raise RuntimeError("GStreamer returnerede ingen frame")
        self.visual_phase = "sample_caps"
        caps = sample.get_caps()
        if caps is None or caps.get_size() < 1:
            raise RuntimeError("GStreamer-frame mangler geometri")
        structure = caps.get_structure(0)
        ok_width, actual_width = structure.get_int("width")
        ok_height, actual_height = structure.get_int("height")
        if not ok_width or not ok_height or actual_width <= 0 or actual_height <= 0:
            raise RuntimeError("GStreamer-frame har ugyldig geometri")
        buffer = sample.get_buffer()
        if buffer is None:
            raise RuntimeError("GStreamer returnerede ingen buffer")
        if visual:
            self.visual_phase = "rgb_layout"
            offset, stride = self.visual_layout(caps, buffer, actual_width, actual_height)
        self.visual_phase = "buffer_map"
        ok, info = buffer.map(Gst.MapFlags.READ)
        if not ok:
            raise RuntimeError("GStreamer-frame kunne ikke læses")
        try:
            frame = bytes(info.data)
        finally:
            buffer.unmap(info)
        if not frame or len(frame) > MAX_FRAME_BYTES:
            raise RuntimeError("Mutter/PipeWire returnerede en tom eller for stor frame")
        # Timestamp the actual buffer read, not a later cache replay. This
        # is a worker observation, not a hardware presentation timestamp.
        observed = (time.monotonic_ns(), time.time())
        geometry = (int(actual_width), int(actual_height))
        if visual:
            self.visual_phase = "rgb_plane"
            from remote_desktop_visual_pattern import packed_rgb
            frame = packed_rgb(frame, offset=offset, stride=stride)
        else:
            self.last_frame = frame
            self.last_geometry = geometry
            self.last_observation = observed
        self.visual_phase = "complete"
        return frame, *geometry, "new", *observed


def _report_visual_capture_denial(phase, pipeline, attempt):
    # Fixed stages and existing bounded attempt ordinal only.
    phases = {"stream_start", "pipeline_start", "sample", "sample_identity",
              "pixel_measurement"}
    sample_phases = {"not_started", "pipeline_ready", "pipeline_bus", "new_sample",
                     "sample_caps", "rgb_layout", "buffer_map", "rgb_plane", "complete"}
    detail = pipeline.visual_phase if phase == "sample" else "not_started"
    if phase not in phases or detail not in sample_phases or attempt not in (0,1):
        raise ValueError("Invalid visual capture diagnostic")
    print("CLIENTFLOW_VISUAL_CAPTURE_DENIED="+phase+" sample="+detail
          +" attempt="+str(attempt+1), file=sys.stderr, flush=True)


class Worker:
    def __init__(self, *, visual_dmabuf: bool = False) -> None:
        self.visual_dmabuf = visual_dmabuf
        self.cast = MutterScreenCast()
        # Capture must remain available even when keyboard injection dependencies
        # (e.g. libxkbcommon) are missing or disabled in the kiosk session.
        self.keyboard: MutterKeyboard | None = None
        self.pipeline = FramePipeline()
        self.node_id: int | None = None
        self.monitor: str | None = None
        self.requested_monitor: str | None = None
        self.visual_capture = False
        self.source_mode = "normal"

    def stop_capture(self) -> None:
        self.pipeline.close()
        self.cast.close()
        self.node_id = None
        self.monitor = None
        self.requested_monitor = None
        self.visual_capture = False
        self.source_mode = "normal"

    def close(self) -> None:
        self.stop_capture()
        if self.keyboard is not None:
            self.keyboard.close()
            self.keyboard = None

    def _start_stream(self, requested_monitor: str | None, *, visual: bool = False) -> None:
        self.pipeline.close()
        self.node_id, self.monitor = (self.cast.start(requested_monitor, visual=True)
                                     if visual else self.cast.start(requested_monitor))
        self.requested_monitor = requested_monitor
        self.visual_capture = visual

    def capture(self, request: dict[str, Any]) -> dict[str, Any]:
        if request.get("action") != "capture":
            raise ValueError("Worker accepterer kun capture")
        native = bool(request.get("native", False))
        width = int(request.get("width", 1280))
        height = int(request.get("height", 720))
        quality = int(request.get("quality", 85))
        if (not native and (not 320 <= width <= 7680 or not 200 <= height <= 4320)) or not 20 <= quality <= 95:
            raise ValueError("Capture-dimensioner eller kvalitet er ugyldige")
        monitor_raw = request.get("monitor")
        requested_monitor = str(monitor_raw).strip() if monitor_raw else None

        visual = "visual_marker" in request
        if visual:
            from remote_desktop_visual_pattern import measure_pixels, valid_marker, WIDTH, HEIGHT
            marker = request["visual_marker"]
            if not valid_marker(marker) or native or (width, height) != (WIDTH, HEIGHT):
                raise ValueError("Invalid visual capture request")

        last_error: Exception | None = None
        for attempt in range(2):
            phase = "stream_start"
            mode = self.source_mode
            try:
                if (self.node_id is None or requested_monitor != self.requested_monitor
                        or visual != self.visual_capture):
                    self._start_stream(requested_monitor, visual=visual)
                assert self.node_id is not None
                if visual:
                    self.cast.check_area()
                phase = "pipeline_start"
                mode = ("dmabuf" if visual and self.visual_dmabuf and attempt == 0
                        and self.cast.area_binding is None else self.source_mode)
                self.pipeline.ensure(
                    self.node_id, width, height, quality,
                    native=native, source_mode=mode, visual=visual,
                )
                phase = "sample"
                observation = self.pipeline.capture(visual=True) if visual else self.pipeline.capture()
                phase = "sample_identity"
                frame, actual_width, actual_height, sample_kind, observed_ns, observed_at = observation
                if visual:
                    # Raw pixels never leave this unprivileged worker.
                    if (actual_width, actual_height) != (WIDTH, HEIGHT) or sample_kind != "new":
                        raise ValueError("Missing new exact visual capture")
                    phase = "pixel_measurement"
                    result = measure_pixels(frame, width=WIDTH, height=HEIGHT,
                                            stride=WIDTH * 3, channels=3, marker=marker)
                    # A newly negotiated DMA-BUF stream can deliver a sample
                    # that does not prove visible content. Allow at most two
                    # more real samples on this stream; never admit a uniform
                    # frame, synthesize pixels or replay a cached observation.
                    if mode == "dmabuf":
                        for _ in range(2):
                            if result["nonuniform"]:
                                break
                            phase = "sample"
                            frame, actual_width, actual_height, sample_kind, stamp, _ = (
                                self.pipeline.capture(visual=True)
                            )
                            phase = "sample_identity"
                            if ((actual_width, actual_height) != (WIDTH, HEIGHT)
                                    or sample_kind != "new" or stamp <= observed_ns):
                                raise ValueError("Missing new exact visual capture")
                            observed_ns = stamp
                            phase = "pixel_measurement"
                            result = measure_pixels(frame, width=WIDTH, height=HEIGHT,
                                                    stride=WIDTH * 3, channels=3, marker=marker)
                    self.cast.check_area()
                    return {"ok": True, **result, "monitor": self.monitor,
                            "sample_observed_ns": observed_ns}
                return {
                    "ok": True,
                    "encoding": "base64",
                    "mime_type": "image/jpeg",
                    "data": base64.b64encode(frame).decode("ascii"),
                    "monitor": self.monitor,
                    "sample_kind": sample_kind,
                    "sample_observed_ns": observed_ns,
                    "sample_observed_at": observed_at,
                    "width": actual_width,
                    "height": actual_height,
                    "screen_width": actual_width,
                    "screen_height": actual_height,
                    "native": native,
                }
            except RuntimeError as exc:
                last_error = exc
                if visual:
                    _report_visual_capture_denial(phase, self.pipeline, attempt)
                # Recover one genuine zero-frame failure using an alternative
                # bounded buffer negotiation. Other faults retain the existing
                # clean restart, but never change capture transport or auth.
                fallback = (attempt == 0 and mode != "dmabuf"
                            and "GStreamer returnerede ingen frame" in str(exc))
                self.close()
                if attempt == 0:
                    if fallback:
                        self.source_mode = "bounded"
                    continue
                break
            except Exception:
                if visual:
                    _report_visual_capture_denial(phase, self.pipeline, attempt)
                    self.stop_capture()
                raise
        raise RuntimeError(f"Mutter/PipeWire capture kunne ikke genetableres: {last_error}")


    def text(self, request: dict[str, Any]) -> dict[str, Any]:
        text = str(request.get("text") or "")
        if len(text) > 1000:
            raise ValueError("Tekstinput er for langt")
        if self.keyboard is None:
            self.keyboard = MutterKeyboard()
        self.keyboard.type_text(text)
        return {"ok": True, "action": "text", "characters": len(text)}

    def handle(self, request: dict[str, Any]) -> dict[str, Any]:
        action = str(request.get("action") or "")
        if action == "capture":
            return self.capture(request)
        if action == "text":
            return self.text(request)
        if action == "stop_capture":
            self.stop_capture()
            return {"ok": True, "action": action}
        raise ValueError("Worker accepterer kun capture, text og stop_capture")


def _write(payload: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def main() -> int:
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    visual_dmabuf = _prepare_visual_dmabuf()
    Gst.init(None)
    _require_elements()
    visual_dmabuf = visual_dmabuf and all(
        Gst.ElementFactory.find(name) is not None
        for name in ("glupload", "glcolorconvert", "gldownload")
    )
    worker = Worker(visual_dmabuf=visual_dmabuf)
    try:
        for raw in sys.stdin:
            if _STOP:
                break
            if len(raw) > 64 * 1024:
                _write({"ok": False, "error": "Worker-request er for stor"})
                continue
            request = None
            try:
                request = json.loads(raw)
                if not isinstance(request, dict):
                    raise ValueError("Worker-request skal være et JSON-objekt")
                _write(worker.handle(request))
            except Exception as exc:
                if isinstance(request,dict) and "visual_marker" in request:
                    _write({"ok":False,"error":"Visual qualification capture denied"})
                else:
                    _write({"ok": False, "error": str(exc)[:1000]})
        return 0
    finally:
        worker.close()


if __name__ == "__main__":
    raise SystemExit(main())
