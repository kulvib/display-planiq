#!/usr/bin/env python3
"""Hosted CI only: actual WASM/FreeRDP TLS, X11 shadow and real GTK gestures.

This is deliberately NOT GNOME/Wayland, production login, a physical client,
release admission, or a replacement for any of the 33 qualification gates.
Only the isolated test root authorization and X11 backend adapter are synthetic.
The real production exercise must observe every distinct compositor marker.
"""
import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import types
from unittest.mock import patch
from cryptography import x509
from cryptography.hazmat.primitives import hashes
import uuid

from prove_clientflow_native_rdp_browser_start import (
    ROOT, assets, worker, protocol, root_sealer, ci_browser,
)
from clientflow_runtime.native_rdp_input_challenge import FUNCTIONAL_SECONDS, PHASES

SIZE = (2560, 1080)
# This CI runner measured a 1067-pixel viewer viewport with the worker's
# 1440-pixel requested browser height. Keep the 1080-pixel framebuffer and
# reserve another 64 pixels only in the disposable headless browser window.
CI_BROWSER_VERTICAL_RESERVE = 64
READY = b"CLIENTFLOW_RDP_INPUT_MAPPED_V1\n"
COMPLETE = b"CLIENTFLOW_RDP_INPUT_COMPLETED_V1\n"


def require(value, stage):
    if not value:
        raise RuntimeError(stage)


def stage(name):
    print("NATIVE_RDP_FUNCTIONAL_CI_STAGE=" + name, flush=True)


def ci_window_args(args):
    original = f"--window-size={SIZE[0]+320},{SIZE[1]+360}"
    require(args.count(original) == 1 and sum(a.startswith("--window-size=") for a in args) == 1,
            "ci_window_size_binding")
    return [f"--window-size={SIZE[0]+320},{SIZE[1]+360+CI_BROWSER_VERTICAL_RESERVE}"
            if a == original else a for a in args]


def certificate_fingerprint(path):
    """Accept only one complete parseable public certificate, never a partial file."""
    if not path.is_file() or path.is_symlink():
        return None
    try:
        raw = path.read_bytes()
        if len(raw) > 65536:
            return None
        # FreeRDP may create the path before writing the complete PEM, or
        # append public descriptive text. Parse the exact certificate block.
        begins, ends = b"-----BEGIN CERTIFICATE-----", b"-----END CERTIFICATE-----"
        if raw.count(begins) != 1 or raw.count(ends) != 1:
            return None
        start = raw.index(begins)
        end = raw.index(ends) + len(ends)
        if end <= start:
            return None
        return x509.load_pem_x509_certificate(raw[start:end] + b"\n").fingerprint(hashes.SHA256()).hex()
    except (OSError, ValueError):
        return None


def prepare_surface(directory):
    source = ROOT / "client/runtime/clientflow_runtime"
    shutil.copyfile(source / "native_rdp_input_challenge.py",
                    directory / "native_rdp_input_challenge.py")
    code = (source / "native_rdp_input_surface.py").read_text(encoding="utf-8")
    # No input state, geometry, paint, focus, deadline or receipt change.
    # The CI fixture is X11, so only substitute the platform lookup in the
    # standalone-script import branch. Never edit the repository/runtime.
    old = "    from remote_desktop_shout import _wayland_display"
    require(code.count(old) == 1, "surface_platform_adapter_changed")
    code = code.replace(old, '    def _wayland_display(): return "ci-x11-unused"', 1)
    # Trace the callback before the positive-input guard. Only fixed action
    # names, booleans and phase are logged; no key values or screen contents.
    old = "            nonlocal final_at\n            if not ready or not focused_surface() or time.monotonic()-started>=HARD_SECONDS:"
    new = '''            nonlocal final_at
            if action.__name__ != "motion":
                print("CI_GTK_CALLBACK", action.__name__, challenge.phase,
                      "ready="+str(ready), "focused="+str(focused_surface()),
                      file=sys.stderr, flush=True)
            if not ready or not focused_surface() or time.monotonic()-started>=HARD_SECONDS:'''
    require(code.count(old) == 1, "surface_guard_changed")
    code = code.replace(old, new, 1)
    path = directory / "native_rdp_input_surface.py"
    compile(code, str(path), "exec")
    path.write_text(code, encoding="utf-8")
    return path


# Read-only post-failure DOM inspection. Only literal booleans, bounded numeric
# dimensions and an allowlisted visible status leave the browser. No page text,
# credentials, URL, screenshot, WebSocket payload or input is exported.
READY_DIAGNOSTIC_EXPRESSION = r'''(() => {
  const frames = document.querySelectorAll('iframe[title="ClientFlow Remote Desktop"]');
  const result = {frame_count:frames.length, outer_visible:document.visibilityState==='visible'};
  if(frames.length!==1)return result;
  const f=frames[0], d=f.contentDocument,w=f.contentWindow;
  result.inner_accessible=!!(d&&w);
  if(!d||!w)return result;
  result.inner_visible=d.visibilityState==='visible';
  result.inner_complete=d.readyState==='complete';
  const c=d.querySelector('#viewport > canvas#canvas'), v=d.getElementById('viewport'), s=d.getElementById('status');
  result.canvas=!!c;result.viewport=!!v;result.status_present=!!s;
  if(c){result.source_width=c.width;result.source_height=c.height;}
  if(v){result.viewport_width=v.clientWidth;result.viewport_height=v.clientHeight;}
  if(s){
    result.status_hidden=s.hidden===true;
    const value=s.textContent;
    result.status_class=value==='Forbundet'?'connected':value==='Forbinder …'?'connecting':
      value==='ClientFlow-forbindelsen blev afbrudt. Prøv igen.'?'viewer_failed':'other';
  }
  return result;
})()'''

GEOMETRY_KEYS = frozenset({"source_width", "source_height", "viewport_width", "viewport_height",
    "left", "top", "width", "height", "viewport_left", "viewport_top", "unoccluded", "fullscreen"})
READY_KEYS = frozenset({"frame_count", "outer_visible", "inner_accessible", "inner_visible",
    "inner_complete", "canvas", "viewport", "status_present", "status_hidden", "status_class",
    "source_width", "source_height", "viewport_width", "viewport_height"})
CLIP_PHASES = frozenset({"surface", "source", "viewport", "coordinates", "mode", "scale",
    "centering", "outer_viewport", "bounds", "sample"})


def filtered_fields(value, keys):
    if not isinstance(value, dict):
        return None
    clean = {}
    for key in sorted(keys):
        item = value.get(key)
        if type(item) is bool or (type(item) in (int, float) and -10000000 <= item <= 10000000):
            clean[key] = item
        elif key == "status_class" and item in ("connected", "connecting", "viewer_failed", "other"):
            clean[key] = item
    return clean


async def source_geometry_diagnostic(ws, page_url, viewer_url, *, identity, original):
    """Record existing readiness RPC values; do not retry or relax the proof."""
    base_rpc, base_clip = worker._rpc, worker._clip
    report = {"frame_checks": 0, "dom_checks": 0, "dom_null": 0,
              "clip_attempts": 0, "clip_successes": 0, "last_clip_phase": None}
    context = None

    async def traced_rpc(socket, ident, method, params=None):
        nonlocal context
        result = await base_rpc(socket, ident, method, params)
        if method == "Page.getFrameTree":
            report["frame_checks"] += 1
        elif method == "Page.createIsolatedWorld":
            raw = result.get("executionContextId")
            if type(raw) is int and raw > 0:
                context = raw
        elif method == "Runtime.evaluate":
            report["dom_checks"] += 1
            value = filtered_fields(result.get("result", {}).get("value"), GEOMETRY_KEYS)
            if value is None:
                report["dom_null"] += 1
            report["last_geometry"] = value
        elif method == "Page.getLayoutMetrics":
            report["last_layout"] = filtered_fields(result.get("cssVisualViewport"),
                {"pageX", "pageY", "clientWidth", "clientHeight", "scale"})
        return result

    def traced_clip(value, metrics, source, **kwargs):
        report["clip_attempts"] += 1
        previous = kwargs.get("diagnostic")
        def mark(phase):
            if phase in CLIP_PHASES:
                report["last_clip_phase"] = phase
            if previous is not None:
                previous(phase)
        kwargs["diagnostic"] = mark
        clip = base_clip(value, metrics, source, **kwargs)
        report["clip_successes"] += 1
        report["native_fits"] = source[0] <= value["viewport_width"] and source[1] <= value["viewport_height"]
        return clip

    try:
        with patch.object(worker, "_rpc", traced_rpc), patch.object(worker, "_clip", traced_clip):
            result = await original(ws, page_url, viewer_url, identity=identity)
    except (ValueError, RuntimeError, TypeError, KeyError, asyncio.TimeoutError):
        # Original readiness already failed. One bounded observation on the
        # existing isolated world is diagnostic-only; the error still escapes.
        if context is not None:
            try:
                raw = await asyncio.wait_for(base_rpc(ws, 900001, "Runtime.evaluate", {
                    "expression": READY_DIAGNOSTIC_EXPRESSION, "contextId": context,
                    "returnByValue": True, "silent": True, "awaitPromise": False}), .75)
                report["post_failure_dom"] = filtered_fields(raw.get("result", {}).get("value"), READY_KEYS)
            except Exception:
                report["post_failure_dom"] = None
        report["ready"] = False
        raise
    else:
        report["ready"] = True
        return result
    finally:
        print("RDP_CI_GEOMETRY_TRACE=" + json.dumps(report, sort_keys=True), flush=True)


# FreeRDP log messages can contain usernames, paths and certificates. Export
# only fixed diagnostic classes and the documented ERRCONNECT/STATE tokens.
SHADOW_CLASSES = {
    "tls_certificate": re.compile(r"\btls\b|certificate|x509", re.I),
    "auth": re.compile(r"authenticat|logon|credssp|\bnla\b", re.I),
    "protocol": re.compile(r"negotiat|capabilit|licens|activat|connection_state", re.I),
    "graphics": re.compile(r"graphics|framebuffer|rdpgfx|surface|bitmap|xdamage|xfixes|xrandr", re.I),
    "transport": re.compile(r"transport|peer_recv|disconnect|socket|connection reset|broken pipe", re.I),
}


def shadow_log_summary(raw):
    # No raw log line ever leaves the temporary CI directory.
    counts = {key: 0 for key in SHADOW_CLASSES}
    levels = {key: 0 for key in ("ERROR", "WARN", "INFO", "DEBUG", "TRACE")}
    states = set()
    error_codes = set()
    for line in raw.decode("utf-8", errors="replace").splitlines():
        for level in levels:
            if f"[{level}]" in line:
                levels[level] += 1
        for key, pattern in SHADOW_CLASSES.items():
            if pattern.search(line):
                counts[key] += 1
        states.update(re.findall(r"\bCONNECTION_STATE_[A-Z0-9_]{1,48}\b", line))
        error_codes.update(re.findall(r"\bERRCONNECT_[A-Z0-9_]{1,48}\b", line))
    return {"levels": levels, "classes": counts, "states": sorted(states)[:24],
            "error_codes": sorted(error_codes)[:24]}

async def stop_process(process):
    if process is not None and process.returncode is None:
        try:
            process.terminate()
        except ProcessLookupError:
            await process.wait()
            return
        try:
            await asyncio.wait_for(process.wait(), 4)
        except asyncio.TimeoutError:
            process.kill()
            await process.wait()


class FunctionalWire:
    """Test-only root stand-in; all RDP frames go to the actual TLS peer."""
    def __init__(self, header, path, fingerprint, surface, env):
        self.header, self.path, self.fingerprint = header, path, fingerprint
        self.surface, self.env = surface, env
        self.broker = root_sealer()
        self.envelope = None
        self.reader = self.writer = self.reader_task = self.fixture = None
        self.queue = asyncio.Queue(maxsize=32)
        self.mapped = self.completed = self.browser_closed = False
        self.result = None
        self.out_bytes = self.in_bytes = 0

    async def pump(self):
        while True:
            data = await self.reader.read(protocol.MAX_FRAME)
            if not data:
                await self.queue.put(None)
                return
            self.in_bytes += len(data)
            await self.queue.put(data)

    async def send(self, value):
        if type(value) is bytes:
            require(self.writer is not None and 0 < len(value) <= protocol.MAX_FRAME,
                    "bad_test_rdp_frame")
            self.writer.write(value)
            await self.writer.drain()
            self.out_bytes += len(value)
            return
        require(isinstance(value, dict), "bad_test_wire_type")
        if value.get("type") == "public_key":
            require(set(value) == {"type", "public_key"} and self.envelope is None
                    and re.fullmatch(r"[A-Za-z0-9_-]{87}", value["public_key"]), "test_key")
            request = {"schema": 1, "session_id": self.header["session_id"],
                       "request_id": self.header["request_id"], "public_key": value["public_key"]}
            expiry = int(time.time()) + 45
            with patch.object(self.broker.proof, "bound_client_id", lambda: self.header["client_id"]), \
                    patch.object(self.broker, "_root_private", lambda *_a, **_k:
                                 b"cfpilot01234567\n" + b"A" * 48 + b"\n"):
                self.envelope = self.broker._seal(request, authorize=lambda _: (expiry, self.fingerprint))
        elif value == {"type": "open"}:
            require(self.envelope is not None and self.writer is None, "test_open_order")
            self.reader, self.writer = await asyncio.wait_for(asyncio.open_unix_connection(str(self.path)), 8)
            self.reader_task = asyncio.create_task(self.pump())
            stage("private_real_rdp_socket_connected")
        elif value == {"type": "begin"}:
            require(self.writer is not None and self.fixture is None and not self.mapped, "test_begin_order")
            deadline = time.monotonic() + FUNCTIONAL_SECONDS
            self.fixture = await asyncio.create_subprocess_exec(
                "/usr/bin/python3", "-B", "-u", str(self.surface),
                json.dumps({"seed": self.header["seed"]}), env=self.env,
                stdin=subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            )
            stage("actual_gtk_surface_started")
            require(await asyncio.wait_for(self.fixture.stdout.readline(), 8) == READY,
                    "actual_gtk_surface_not_ready")
            require(self.fixture.returncode is None and time.monotonic() < deadline,
                    "actual_gtk_surface_lost")
            self.mapped = True
            await self.queue.put({"type": "mapped", "deadline": deadline})
            stage("actual_gtk_mapped_and_painted")
        elif value == {"type": "qualification_complete"}:
            require(self.mapped and not self.completed, "test_completion_order")
            remaining = await asyncio.wait_for(self.fixture.stdout.read(1024), 12)
            require(await asyncio.wait_for(self.fixture.wait(), 2) == 0 and remaining == COMPLETE,
                    "actual_gtk_completion_missing")
            self.completed = True
            await self.queue.put({"type": "qualification_completed"})
            stage("actual_gtk_all_gestures_completed")
        elif value.get("type") == "result":
            require(set(value) == {"type", "browser"} and self.completed and self.result is None,
                    "test_result_order")
            self.result = value["browser"]
            await self.queue.put({"type": "stop"})
        elif value == {"type": "browser_closed"}:
            require(self.result is not None and not self.browser_closed, "test_closed_order")
            self.browser_closed = True
        else:
            raise RuntimeError("unexpected_test_wire_message")

    async def expect(self, kind, fields=(), timeout=10):
        if kind == "envelope":
            require(fields == ("envelope",) and self.envelope is not None, "test_envelope_order")
            return {"type": "envelope", "envelope": self.envelope}
        require(kind == "ready" and not fields and self.writer is not None, "test_ready_order")
        return {"type": "ready"}

    async def recv(self):
        item = await self.queue.get()
        require(item is not None, "real_rdp_peer_closed")
        return item

    async def close(self):
        try:
            if self.reader_task is not None:
                self.reader_task.cancel()
                await asyncio.gather(self.reader_task, return_exceptions=True)
            if self.writer is not None:
                self.writer.close()
                try:
                    await asyncio.wait_for(self.writer.wait_closed(), 4)
                except ConnectionError:
                    pass
        finally:
            await stop_process(self.fixture)


async def run(raw):
    digest = hashlib.sha256(raw).hexdigest()
    bodies = assets.validate_archive(raw, size=len(raw), sha256=digest)
    shadow = shutil.which("freerdp-shadow-cli3")
    require(shadow and shutil.which("openbox") and os.environ.get("DISPLAY"), "ci_display_dependencies")
    # The only RDP listener is a Unix socket inside this private directory;
    # no TCP port, production session, certificate or host credentials.
    with tempfile.TemporaryDirectory(prefix="cf-rdp-ci-") as temp:
        root = Path(temp)
        root.chmod(0o700)
        env = dict(os.environ)
        for key in ("HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_RUNTIME_DIR"):
            path = root / key.lower()
            path.mkdir(mode=0o700)
            env[key] = str(path)
        env.update(GDK_BACKEND="x11", GTK_A11Y="none", XDG_SESSION_TYPE="x11")
        surface = prepare_surface(root)
        sock = root / "shadow.sock"
        wm = peer = None
        shadow_log = None
        wire = None
        processes = []
        real_spawn = subprocess.Popen
        try:
            wm = await asyncio.create_subprocess_exec("openbox", env=env,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            for _ in range(50):
                require(wm.returncode is None, "window_manager_exited")
                check = await asyncio.to_thread(subprocess.run, ["xprop", "-root", "_NET_SUPPORTING_WM_CHECK"],
                    env=env, capture_output=True, timeout=2, check=False)
                if re.search(rb"window id # 0x[1-9a-f][0-9a-f]*", check.stdout):
                    break
                await asyncio.sleep(.2)
            else:
                raise RuntimeError("window_manager_not_ready")
            stage("isolated_x11_window_manager_ready")
            display_info = await asyncio.to_thread(subprocess.run, ["xdpyinfo"], env=env,
                capture_output=True, timeout=4, check=True)
            sizes = re.findall(rb"dimensions:\s+(\d+)x(\d+) pixels", display_info.stdout)
            require(sizes == [(str(SIZE[0]).encode(), str(SIZE[1]).encode())], "ci_x11_size_differs")
            stage("isolated_x11_dimensions_verified")
            shadow_log = (root / "shadow.log").open("w+b")
            peer = await asyncio.create_subprocess_exec(shadow, "/ipc-socket:" + str(sock),
                "-auth", "+may-view", "+may-interact", "/sec:tls", env=env,
                stdin=subprocess.DEVNULL, stdout=shadow_log, stderr=subprocess.STDOUT)
            fingerprint = None
            for _ in range(100):
                require(peer.returncode is None, "shadow_server_exited")
                found = list(root.rglob("shadow.crt"))
                if sock.is_socket() and len(found) == 1:
                    fingerprint = certificate_fingerprint(found[0])
                    if fingerprint is not None:
                        break
                await asyncio.sleep(.2)
            require(sock.is_socket() and stat.S_ISSOCK(sock.lstat().st_mode), "shadow_private_socket_not_ready")
            require(fingerprint is not None, "shadow_complete_certificate_not_ready")
            stage("real_shadow_tls_certificate_pinned")
            header = protocol.validate_header({"type": "job", "client_id": 37,
                "session_id": str(uuid.uuid4()), "request_id": str(uuid.uuid4()),
                "seed": "a" * 64, "physical_display": {"width": SIZE[0], "height": SIZE[1]},
                "asset_size": len(raw), "asset_sha256": digest, "deadline": time.monotonic() + 210})
            wire = FunctionalWire(header, sock, fingerprint, surface, env)

            def spawn(args, **kwargs):
                require("--no-sandbox" not in args and args[-1] == "about:blank", "test_browser_launcher")
                args = ci_window_args(args)
                process = real_spawn([args[0], "--no-sandbox", "--no-proxy-server",
                    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1",
                    *args[1:]], **kwargs)
                processes.append(process)
                return process

            launcher = types.SimpleNamespace(Popen=spawn, DEVNULL=subprocess.DEVNULL,
                TimeoutExpired=subprocess.TimeoutExpired)
            # Patch only the worker module, not global subprocess.Popen; GTK
            # and the actual RDP server must retain their normal launch paths.
            original_geometry = worker.source_geometry
            async def observed_geometry(ws, page_url, viewer_url, *, identity):
                return await source_geometry_diagnostic(ws, page_url, viewer_url,
                    identity=identity, original=original_geometry)
            with patch.object(worker, "trusted_chrome", ci_browser), patch.object(worker, "subprocess", launcher), \
                    patch.object(worker, "source_geometry", observed_geometry):
                await asyncio.wait_for(worker.run_browser(wire, header, bodies, startup_timeout=90), 205)
            require(wire.browser_closed and wire.completed and len(processes) == 1
                    and processes[0].poll() is not None, "test_cleanup_unverified")
            require(set(wire.result) == {"presentation", "input"}, "test_result_fields")
            result = wire.result["input"]
            require(result["input_phases_observed"] == list(PHASES[:-1])
                    and result["challenge_markers_observed"] == len(PHASES)
                    and result["actual_compositor_challenge_match"] is True, "missing_actual_input_observation")
            presentation = wire.result["presentation"]
            require(all(presentation[k] is True for k in ("actual_compositor_challenge_match",
                "native_1_to_1_observed", "fit_observed", "fullscreen_enter_exit_observed"))
                and presentation["zoom_percent_observed"] == 75
                and (presentation["confirmed_display_width"], presentation["confirmed_display_height"]) == SIZE,
                "missing_actual_presentation_observation")
            require(wire.in_bytes > 0 and wire.out_bytes > 0, "missing_real_rdp_traffic")
            stage("REAL_BROWSER_RDP_GTK_REGRESSION_PASS_PHYSICAL_QUALIFICATION_FALSE")
        finally:
            try:
                if wire is not None:
                    print(f"RDP_CI_RELAY_BYTES_IN={wire.in_bytes} OUT={wire.out_bytes}", flush=True)
                    await wire.close()
            finally:
                try:
                    await stop_process(peer)
                    if shadow_log is not None:
                        # Read only a bounded tail after process shutdown.
                        shadow_log.seek(0, os.SEEK_END)
                        shadow_log.seek(max(0, shadow_log.tell() - 65536))
                        print("RDP_CI_SHADOW_LOG=" + json.dumps(shadow_log_summary(shadow_log.read(65536)),
                            sort_keys=True), flush=True)
                finally:
                    if shadow_log is not None:
                        shadow_log.close()
                    await stop_process(wm)


if __name__ == "__main__":
    require(os.environ.get("GITHUB_ACTIONS") == "true" and os.getuid() != 0, "hosted_ci_only")
    parser = argparse.ArgumentParser()
    parser.add_argument("--archive", required=True, type=Path)
    args = parser.parse_args()
    with args.archive.open("rb") as stream:
        raw = stream.read(assets.MAX_ARCHIVE + 1)
    require(0 < len(raw) <= assets.MAX_ARCHIVE, "archive_size")
    asyncio.run(asyncio.wait_for(run(raw), 245))
