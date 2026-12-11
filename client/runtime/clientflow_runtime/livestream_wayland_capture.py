"""GNOME Mutter ScreenCast -> PipeWire -> GStreamer HLS capture helper.

This helper is intentionally standalone and is executed with /usr/bin/python3
inside the active graphical user's GNOME/Wayland session. It has no backend
credential and does not use the XDG ScreenCast portal, so normal automated
livestream start/stop never requires a screen-selection dialog.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time

import gi

gi.require_version("Gio", "2.0")
gi.require_version("Gst", "1.0")
from gi.repository import Gio, GLib, Gst

MUTTER_DEST = "org.gnome.Mutter.ScreenCast"
MUTTER_ROOT = "/org/gnome/Mutter/ScreenCast"
MUTTER_ROOT_IFACE = "org.gnome.Mutter.ScreenCast"
MUTTER_SESSION_IFACE = "org.gnome.Mutter.ScreenCast.Session"
MUTTER_STREAM_IFACE = "org.gnome.Mutter.ScreenCast.Stream"
DISPLAY_DEST = "org.gnome.Mutter.DisplayConfig"
DISPLAY_ROOT = "/org/gnome/Mutter/DisplayConfig"
DISPLAY_IFACE = "org.gnome.Mutter.DisplayConfig"

_STOP = False


def _handle_stop(_signum, _frame) -> None:
    global _STOP
    _STOP = True


def _require_elements() -> None:
    required = (
        "pipewiresrc",
        "queue",
        "videoconvert",
        "videorate",
        "x264enc",
        "h264parse",
        "mpegtsmux",
        "hlssink",
    )
    missing = [name for name in required if Gst.ElementFactory.find(name) is None]
    if missing:
        raise RuntimeError("Missing GStreamer elements: " + ", ".join(missing))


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


def _monitor_candidates() -> list[str]:
    """Return active connector candidates, preferring the current Mutter monitor."""
    candidates: list[str] = []
    forced = os.environ.get("CLIENTFLOW_MONITOR", "").strip()
    if forced:
        candidates.append(forced)

    try:
        out = subprocess.check_output(
            [
                "/usr/bin/gdbus",
                "call",
                "--session",
                "--dest",
                DISPLAY_DEST,
                "--object-path",
                DISPLAY_ROOT,
                "--method",
                f"{DISPLAY_IFACE}.GetCurrentState",
            ],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
        # Connector names are stable Mutter identifiers such as HDMI-1, DP-1, eDP-1.
        for value in re.findall(r"'((?:DP|HDMI|eDP|DVI|VGA|Virtual)-\d+(?:-\d+)?)'", out):
            if value not in candidates:
                candidates.append(value)
    except Exception:
        pass

    return candidates or ["HDMI-1"]


def _single_monitor_area(state, forced=""):
    """Return only the full, unscaled, unrotated single-monitor area.

    RecordArea coordinates are logical. Do not infer native pixels for
    fractional scale, transforms, mirrors or multi-monitor layouts. Those
    layouts retain the existing monitor capture path until separately proven.
    """
    serial, monitors, logical, _properties = state
    if len(logical) != 1 or len(monitors) != 1:
        return None
    x, y, scale, transform, primary, specs, _properties = logical[0]
    if primary is not True or scale != 1.0 or transform != 0 or len(specs) != 1:
        return None
    spec, modes, _properties = monitors[0]
    if tuple(spec) != tuple(specs[0]) or (forced and spec[0] != forced):
        return None
    current = [mode for mode in modes if mode[-1].get("is-current") is True]
    if len(current) != 1:
        return None
    width, height = current[0][1:3]
    if (type(serial) is not int or not all(type(v) is int for v in (x, y, width, height))
            or not 320 <= width <= 8192 or not 200 <= height <= 8192
            or width % 2 or height % 2 or width * height > 32 * 1024 * 1024):
        return None
    return serial, spec[0], (x, y, width, height)


class MutterScreenCast:
    def __init__(self) -> None:
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self.session_path: str | None = None
        self.stream_path: str | None = None
        self.subscription_id: int = 0
        self.node_id: int | None = None
        self.loop: GLib.MainLoop | None = None

    def create_session(self) -> None:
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
            raise RuntimeError("Mutter returned no ScreenCast session path")

    def display_state(self):
        return _call(self.bus, DISPLAY_DEST, DISPLAY_ROOT, DISPLAY_IFACE,
                     "GetCurrentState", timeout_ms=2000).unpack()

    def record_area(self, area) -> None:
        if not self.session_path:
            raise RuntimeError("Mutter ScreenCast session is not created")
        result = _call(
            self.bus, MUTTER_DEST, self.session_path, MUTTER_SESSION_IFACE,
            "RecordArea",
            GLib.Variant("(iiiia{sv})", (*area, {"cursor-mode": GLib.Variant("u", 1)})),
            "(o)",
        )
        self.stream_path = str(result.unpack()[0])
        if not self.stream_path.startswith("/"):
            raise RuntimeError("Mutter returned no ScreenCast area stream path")

    def record_monitor(self) -> str:
        if not self.session_path:
            raise RuntimeError("Mutter ScreenCast session is not created")
        options = {"cursor-mode": GLib.Variant("u", 1)}
        last_error: Exception | None = None
        for connector in _monitor_candidates():
            try:
                result = _call(
                    self.bus,
                    MUTTER_DEST,
                    self.session_path,
                    MUTTER_SESSION_IFACE,
                    "RecordMonitor",
                    GLib.Variant("(sa{sv})", (connector, options)),
                    "(o)",
                )
                self.stream_path = str(result.unpack()[0])
                if not self.stream_path.startswith("/"):
                    raise RuntimeError("Mutter returned no ScreenCast stream path")
                return connector
            except Exception as exc:
                last_error = exc
                message = str(exc).lower()
                if "unknown monitor" in message or "ukendt monitor" in message:
                    continue
                raise
        raise RuntimeError(f"No valid Mutter monitor found: {last_error}")

    def _on_signal(self, _connection, _sender, _path, _interface, signal_name, parameters):
        if signal_name != "PipeWireStreamAdded":
            return
        try:
            values = parameters.unpack()
            for value in values:
                if isinstance(value, int):
                    self.node_id = int(value)
                    if self.loop is not None:
                        self.loop.quit()
                    return
        except Exception:
            return

    def start(self) -> int:
        if not self.session_path or not self.stream_path:
            raise RuntimeError("Mutter ScreenCast stream is not prepared")

        # Subscribe before Session.Start so the PipeWireStreamAdded signal cannot race us.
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
            None,
            None,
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
            if timer:
                try:
                    GLib.source_remove(timer)
                except Exception:
                    pass
            self.loop = None

        if timed_out["value"] or self.node_id is None:
            raise RuntimeError("Mutter returned no PipeWire node within 10 seconds")
        return self.node_id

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
                    None,
                    None,
                    timeout_ms=5_000,
                )
            except Exception:
                pass
            self.session_path = None


def _build_pipeline(
    node_id: int,
    output: Path,
    fps: int,
    bitrate_kbit: int,
    preset: str,
    segment_seconds: int,
    playlist_size: int,
    source_mode: str = "normal",
    continuous: bool = False,
) -> Gst.Pipeline:
    # The first attempt preserves the established fast path. When a verified
    # zero-buffer startup times out, the producer may try a bounded, non-pool
    # PipeWire negotiation on its next attempt. Do not copy pixels by default.
    if source_mode not in {"normal", "bounded", "dmabuf"}:
        raise ValueError("Unknown PipeWire source mode")
    source_options = (
        " min-buffers=2 max-buffers=4 use-bufferpool=false"
        if source_mode == "bounded" else ""
    )
    # Exact format/import path observed on Viborg1. Force DMA-BUF at the
    # source; download to the established CPU encoder without resizing.
    gpu_import = (
        "! video/x-raw(memory:DMABuf),format=DMA_DRM "
        "! glupload ! glcolorconvert "
        "! video/x-raw(memory:GLMemory),format=RGBA,texture-target=2D "
        "! gldownload ! video/x-raw,format=RGBA "
        if source_mode == "dmabuf" else ""
    )
    location = str(output / "segment-%09d.ts").replace('"', '\\"')
    playlist = str(output / "index.m3u8").replace('"', '\\"')
    key_interval = fps * segment_seconds
    max_files = playlist_size + 2
    keepalive_ms = max(1, round(1000 / fps))

    # Preserve the selected Mutter monitor's native geometry (including portrait,
    # 16:10 and ultrawide). The earlier fixed 1280x720 caps were an unverified
    # startup workaround and must not change the image aspect ratio. Stage names
    # remain stable for read-only 62A buffer-progress diagnostics. No new source,
    # authorization, or media transport is introduced here.
    description = (
        f"pipewiresrc name=capture_source path={node_id} do-timestamp=true on-disconnect=error "
        f"keepalive-time={keepalive_ms}{source_options} "
        f"{gpu_import}"
        "! queue max-size-buffers=8 leaky=downstream "
        "! videoconvert ! videorate "
        f"! video/x-raw,format=I420,framerate={fps}/1 "
        f"! x264enc name=h264_encoder tune=zerolatency speed-preset={preset} key-int-max={key_interval} "
        f"bframes=0 bitrate={bitrate_kbit} "
        + ("! tee name=cf_encode cf_encode. ! queue " if continuous else "")
        + "! h264parse config-interval=-1 "
        "! mpegtsmux name=ts_mux "
        f"! hlssink target-duration={segment_seconds} playlist-length={playlist_size} "
        f"max-files={max_files} location=\"{location}\" playlist-location=\"{playlist}\""
    )
    if continuous:
        if segment_seconds != 1:
            raise ValueError("Continuous pilot requires one-second keyframes")
        description += (
            " cf_encode. ! queue name=cf_mp4_queue max-size-buffers=30 "
            "max-size-bytes=4194304 max-size-time=2000000000 leaky=downstream "
            "! valve name=cf_mp4_valve "
            "! h264parse config-interval=-1 ! video/x-h264,stream-format=avc,alignment=au "
            "! mp4mux fragment-duration=1000 streamable=true "
            "! appsink name=cf_mp4_sink async=false sync=false max-buffers=4 drop=false"
        )
    pipeline = Gst.parse_launch(description)
    if not isinstance(pipeline, Gst.Pipeline):
        raise RuntimeError("GStreamer pipeline could not be created")
    return pipeline


def _observe_source_geometry(pipeline, output, previous, changes):
    """Actual negotiated source caps after a real buffer, not desired resolution.

    Record only geometry. A geometry transition invalidates this generation for
    browser qualification; the existing capture and HLS pipeline is unchanged.
    """
    pad = pipeline.get_by_name("capture_source").get_static_pad("src")
    caps = pad.get_current_caps()
    current = None
    if caps is not None and caps.get_size() == 1:
        structure = caps.get_structure(0)
        ok_w,width = structure.get_int("width")
        ok_h,height = structure.get_int("height")
        if ok_w and ok_h and 16 <= width <= 8192 and 16 <= height <= 8192:
            current = (int(width),int(height))
    if previous is not None and current != previous:
        changes += 1
    document = {"generation_id":output.parent.name,"width":current[0] if current else None,
        "height":current[1] if current else None,"changes":changes,"observed_at":time.time()}
    path = output / ".qualification-geometry.json"
    temporary = output / (".qualification-geometry." + str(os.getpid()) + ".tmp")
    try:
        fd = os.open(temporary,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o640)
        with os.fdopen(fd,"w",encoding="ascii") as stream:
            json.dump(document,stream,separators=(",",":"),allow_nan=False)
        os.replace(temporary,path)
    finally:
        temporary.unlink(missing_ok=True)
    return current,changes


def _run_pipeline(pipeline: Gst.Pipeline, output: Path, *, topology_check=None) -> None:
    """Log bounded stage progress without copying pixels or exposing screenshots.

    The producer owns the 25s startup deadline. Once HLS becomes ready,
    require new playlist/media output at least every 90s. Static desktops
    remain valid: this checks transport output rather than pixel changes.
    No network calls, screenshots or credentials enter the monitor.
    """
    counters = {"source": 0, "encoded": 0, "muxed": 0}
    probes = []

    def count_buffer(_pad, info, stage):
        # mpegtsmux may push Gst.BufferList, not just Gst.Buffer. A BUFFER-only
        # probe reported muxed_buffers=0 while clients received valid HLS.
        list_flag = getattr(Gst.PadProbeType, "BUFFER_LIST", 0)
        if info is not None and list_flag and info.type & list_flag:
            buffers = info.get_buffer_list()
            counters[stage] += buffers.length() if buffers is not None else 1
        else:
            counters[stage] += 1
        return Gst.PadProbeReturn.OK

    for name, stage in (
        ("capture_source", "source"),
        ("h264_encoder", "encoded"),
        ("ts_mux", "muxed"),
    ):
        element = pipeline.get_by_name(name)
        if element is None:
            raise RuntimeError(f"GStreamer progress element missing: {name}")
        pad = element.get_static_pad("src")
        if pad is None:
            raise RuntimeError(f"GStreamer progress pad missing: {name}")
        probe_id = pad.add_probe(
            Gst.PadProbeType.BUFFER | getattr(Gst.PadProbeType, "BUFFER_LIST", 0),
            count_buffer,
            stage,
        )
        probes.append((pad, probe_id))

    bus = pipeline.get_bus()
    started = time.monotonic()
    last_report = started
    ready_seen = False
    last_output_marker = None
    last_output_at = started
    last_output_counters = counters.copy()
    last_running_report = started
    last_startup_report = started
    last_geometry_report = started - 5
    last_topology_check = started
    source_geometry = None
    geometry_changes = 0

    def pipeline_state():
        """Low-cost, content-free GStreamer state for zero-buffer diagnosis."""
        method = getattr(pipeline, "get_state", None)
        if not callable(method):
            return "unavailable"
        try:
            _result, state, pending = method(0)  # zero wait; never block capture
            return str(getattr(state, "value_nick", state))[:32]
        except Exception:
            return "unknown"

    def source_has_caps():
        source = pipeline.get_by_name("capture_source")
        pad = source.get_static_pad("src") if source is not None else None
        method = getattr(pad, "get_current_caps", None)
        if not callable(method):
            return "unknown"
        try:
            return "yes" if method() is not None else "no"
        except Exception:
            return "unknown"

    def source_memory_caps():
        """Report negotiated caps features, not actual buffer allocation."""
        try:
            source = pipeline.get_by_name("capture_source")
            pad = source.get_static_pad("src") if source is not None else None
            caps = pad.get_current_caps() if pad is not None else None
            if caps is None or caps.get_size() != 1:
                return "unknown"
            features = caps.get_features(0)
            if features is None or features.is_any():
                return "unknown"
            if features.contains("memory:DMABuf"):
                return "dmabuf"
            if features.contains("memory:SystemMemory"):
                return "system_memory"
            return "other"
        except Exception:
            return "unknown"

    def output_marker():
        """Observe HLS progress, not scene changes or JPEG/frame content."""
        try:
            stat = (output / "index.m3u8").stat()
        except FileNotFoundError:
            return None
        latest = None
        for segment in output.glob("segment-*.ts"):
            try:
                segment_stat = segment.stat()
            except FileNotFoundError:  # hlssink rotates segments concurrently
                continue
            marker = (segment.name, segment_stat.st_mtime_ns, segment_stat.st_size)
            if latest is None or marker[1] > latest[1]:
                latest = marker
        if latest is None:
            return None
        return (stat.st_mtime_ns, stat.st_size, latest)

    try:
        if topology_check is not None:
            topology_check()
        state_result = pipeline.set_state(Gst.State.PLAYING)
        if state_result == Gst.StateChangeReturn.FAILURE:
            raise RuntimeError("GStreamer could not enter PLAYING state")
        while not _STOP:
            message = bus.timed_pop_filtered(
                Gst.SECOND,
                Gst.MessageType.ERROR | Gst.MessageType.EOS,
            )
            if message is not None:
                if message.type == Gst.MessageType.ERROR:
                    error, debug = message.parse_error()
                    raise RuntimeError(f"GStreamer error: {error.message}; debug={debug or ''}")
                if message.type == Gst.MessageType.EOS:
                    if not _STOP:
                        raise RuntimeError("GStreamer stream ended unexpectedly")
                    break
            now = time.monotonic()
            if topology_check is not None and now - last_topology_check >= 1:
                last_topology_check = now
                topology_check()
            if (counters["source"] > 0 and now-last_geometry_report >= 3
                    and callable(getattr(pipeline.get_by_name("capture_source").get_static_pad("src"),
                                         "get_current_caps",None))):
                last_geometry_report = now
                try:
                    source_geometry,geometry_changes = _observe_source_geometry(
                        pipeline,output,source_geometry,geometry_changes)
                except (OSError,ValueError,TypeError,AttributeError,RuntimeError):
                    # Qualification diagnostics must not stop ordinary capture.
                    pass
            marker = output_marker()
            if not ready_seen and marker is not None:
                ready_seen = True
                last_output_marker = marker
                last_output_at = now
                last_output_counters = counters.copy()
                print(f"clientflow_hls_first_segment elapsed_s={now - started:.2f}", flush=True)
            elif ready_seen:
                if marker is not None and marker != last_output_marker:
                    last_output_marker = marker
                    last_output_at = now
                    last_output_counters = counters.copy()
                if now - last_running_report >= 30:
                    last_running_report = now
                    print(
                        "clientflow_hls_running "
                        f"elapsed_s={int(now - started)} "
                        f"output_age_s={int(now - last_output_at)} "
                        f"source_buffers={counters['source']} "
                        f"encoded_buffers={counters['encoded']} "
                        f"muxed_buffers={counters['muxed']}",
                        flush=True,
                    )
                if now - last_output_at >= 90:
                    if counters["source"] == last_output_counters["source"]:
                        stage = "pipewire_no_buffers"
                    elif counters["encoded"] == last_output_counters["encoded"]:
                        stage = "encoder_no_buffers"
                    elif counters["muxed"] == last_output_counters["muxed"]:
                        stage = "mux_no_buffers"
                    else:
                        stage = "hls_sink_no_segments"
                    print(
                        "clientflow_hls_stalled "
                        f"output_age_s={int(now - last_output_at)} "
                        f"stage={stage} "
                        f"source_buffers={counters['source']} "
                        f"encoded_buffers={counters['encoded']} "
                        f"muxed_buffers={counters['muxed']}",
                        flush=True,
                    )
                    raise RuntimeError(f"HLS output stalled for 90 seconds ({stage})")
            if not ready_seen and now - last_startup_report >= 10:
                last_startup_report = now
                if counters["source"] == 0:
                    stage = "pipewire_no_buffers"
                elif counters["encoded"] == 0:
                    stage = "encoder_no_buffers"
                elif counters["muxed"] == 0:
                    stage = "mux_no_buffers"
                else:
                    stage = "hls_sink_no_segments"
                print(
                    "clientflow_capture_startup_stage "
                    f"elapsed_s={int(now - started)} stage={stage} "
                    f"pipeline_state={pipeline_state()} "
                    f"source_caps={source_has_caps()} "
                    f"source_memory_caps={source_memory_caps()}",
                    flush=True,
                )
            if not ready_seen and now - last_report >= 5:
                last_report = now
                print(
                    "clientflow_hls_progress "
                    f"elapsed_s={int(now - started)} "
                    f"source_buffers={counters['source']} "
                    f"encoded_buffers={counters['encoded']} "
                    f"muxed_buffers={counters['muxed']}",
                    flush=True,
                )
    finally:
        pipeline.set_state(Gst.State.NULL)
        for pad, probe_id in probes:
            pad.remove_probe(probe_id)
        print(
            "clientflow_hls_final "
            f"elapsed_s={int(time.monotonic() - started)} "
            f"source_buffers={counters['source']} "
            f"encoded_buffers={counters['encoded']} "
            f"muxed_buffers={counters['muxed']}",
            flush=True,
        )


def _prepare_dmabuf_environment() -> None:
    """Configure only this capture child, not GNOME or the host."""
    runtime = Path(os.environ["XDG_RUNTIME_DIR"])
    sockets = sorted(path.name for path in runtime.glob("wayland-*") if path.is_socket())
    if "wayland-0" in sockets:
        display = "wayland-0"
    elif len(sockets) == 1:
        display = sockets[0]
    else:
        raise RuntimeError("DMA-BUF requires an unambiguous Wayland socket")
    os.environ["WAYLAND_DISPLAY"] = display
    os.environ["GST_GL_PLATFORM"] = "egl"
    os.environ["GST_GL_WINDOW"] = "wayland"
    os.environ["MESA_SHADER_CACHE_DISABLE"] = "true"


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True)
    parser.add_argument("--fps", type=int, required=True)
    parser.add_argument("--bitrate-kbit", type=int, required=True)
    parser.add_argument("--preset", required=True)
    parser.add_argument("--segment-seconds", type=int, required=True)
    parser.add_argument("--playlist-size", type=int, required=True)
    parser.add_argument("--source-mode", choices=("normal", "bounded", "dmabuf"), default="normal")
    parser.add_argument("--continuous", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    output = Path(args.output)
    if not output.is_absolute():
        raise RuntimeError("Output path must be absolute")
    if not 1 <= args.fps <= 30:
        raise RuntimeError("fps is outside allowed range")
    if not 1000 <= args.bitrate_kbit <= 50000:
        raise RuntimeError("bitrate_kbit is outside allowed range")
    if args.preset not in {"ultrafast", "superfast", "veryfast", "faster", "fast", "medium"}:
        raise RuntimeError("Unsupported x264 preset")
    if not 1 <= args.segment_seconds <= 10:
        raise RuntimeError("segment_seconds is outside allowed range")
    if not 3 <= args.playlist_size <= 30:
        raise RuntimeError("playlist_size is outside allowed range")
    if os.environ.get("XDG_SESSION_TYPE") != "wayland":
        raise RuntimeError("Active graphical session is not Wayland")

    signal.signal(signal.SIGTERM, _handle_stop)
    signal.signal(signal.SIGINT, _handle_stop)
    if args.source_mode == "dmabuf":
        _prepare_dmabuf_environment()
    Gst.init(None)
    _require_elements()
    if args.source_mode == "dmabuf":
        missing = [name for name in ("glupload", "glcolorconvert", "gldownload")
                   if Gst.ElementFactory.find(name) is None]
        if missing:
            raise RuntimeError("DMA-BUF capture elements unavailable: " + ", ".join(missing))
    output.mkdir(parents=True, exist_ok=True)

    capture = MutterScreenCast()
    try:
        capture.create_session()
        forced = os.environ.get("CLIENTFLOW_MONITOR", "").strip()
        area_binding = (_single_monitor_area(capture.display_state(), forced)
                        if args.source_mode in {"normal", "bounded"} else None)
        topology_check = None
        if area_binding is None:
            monitor = capture.record_monitor()
            target = "monitor"
        else:
            _, monitor, area = area_binding
            capture.record_area(area)
            target = "area"

            def topology_check():
                if _single_monitor_area(capture.display_state(), forced) != area_binding:
                    raise RuntimeError("Mutter capture area topology changed")

        node_id = capture.start()
        print(
            f"clientflow_wayland_capture_ready backend=mutter node={node_id} "
            f"monitor={monitor} fps={args.fps} bitrate_kbit={args.bitrate_kbit} "
            f"source_mode={args.source_mode} capture_target={target} phase=node_only",
            flush=True,
        )
        pipeline = _build_pipeline(
            node_id,
            output,
            args.fps,
            args.bitrate_kbit,
            args.preset,
            args.segment_seconds,
            args.playlist_size,
            source_mode=args.source_mode,
            continuous=args.continuous,
        )
        if args.continuous:
            # The helper is executed as a standalone system-Python script.
            from livestream_fmp4_capture import FragmentHandoff
            handoff = FragmentHandoff(Gst, pipeline, output)
            handoff.start()
            try:
                _run_pipeline(pipeline, output, topology_check=topology_check)
            finally:
                handoff.close()
        else:
            _run_pipeline(pipeline, output, topology_check=topology_check)
        return 0
    finally:
        capture.close()


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130)
    except Exception as exc:
        print(f"clientflow_wayland_capture_failed: {exc}", file=sys.stderr, flush=True)
        raise SystemExit(1)
