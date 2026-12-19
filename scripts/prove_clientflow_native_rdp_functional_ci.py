#!/usr/bin/env python3
"""Hosted CI only: actual WASM/FreeRDP TLS, X11 shadow and real GTK gestures.

This is deliberately NOT GNOME/Wayland, production login, a physical client,
release admission, or a replacement for any of the 33 qualification gates.
Only the isolated test root authorization and X11 backend adapter are synthetic.
The real production exercise must observe every distinct compositor marker.
"""
import argparse
import asyncio
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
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
from clientflow_runtime.native_rdp_input_challenge import ARM, RIGHT, FUNCTIONAL_SECONDS, PHASES

SIZE = (2560, 1080)
# This CI runner measured a 1067-pixel viewer viewport with the worker's
# 1440-pixel requested browser height. Keep the 1080-pixel framebuffer and
# reserve another 64 pixels only in the disposable headless browser window.
CI_BROWSER_VERTICAL_RESERVE = 64
READY = b"CLIENTFLOW_RDP_INPUT_MAPPED_V1\n"
COMPLETE = b"CLIENTFLOW_RDP_INPUT_COMPLETED_V1\n"
ARM_HOLD_SECONDS = 0.150
ARM_CLICK_MODES = ("immediate", "held")
ARM_APPROACHES = ("original", "duplicate-center", "displaced")
GDK_CAPTURE_LIBRARY = "native-rdp-gdk-trace.so"
PEER_CAPTURE_LIBRARY = "native-rdp-peer-trace.so"
PEER_TRACE_LIMIT = 65536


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


def compile_gdk_capture(directory):
    flags = subprocess.check_output(["pkg-config", "--cflags", "--libs", "gtk4"],
                                    text=True, timeout=10)
    path = directory / GDK_CAPTURE_LIBRARY
    subprocess.run(["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
                    "-fPIC", "-shared", "-Wl,-z,defs",
                    str(ROOT / "scripts/native_rdp_gdk_trace.c"), "-o", str(path),
                    *shlex.split(flags)], timeout=30, check=True)
    require(path.is_file() and not path.is_symlink(), "native_gdk_capture_library_missing")
    stage("native_gdk_capture_library_built")



def compile_peer_capture(directory):
    flags = subprocess.check_output(["pkg-config", "--cflags", "--libs", "freerdp3", "freerdp-shadow3"],
                                    text=True, timeout=10)
    path = directory / PEER_CAPTURE_LIBRARY
    subprocess.run(["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
                    "-fPIC", "-shared", "-Wl,-z,defs",
                    str(ROOT / "scripts/native_rdp_peer_trace.c"), "-o", str(path),
                    *shlex.split(flags), "-ldl"], timeout=30, check=True)
    require(path.is_file() and not path.is_symlink(), "native_peer_capture_library_missing")
    stage("native_peer_capture_library_built")
    return path


PEER_EVENT = re.compile(rb"CF_PEER_EVENT scope=(decoded|forwarded) seq=([1-9][0-9]{0,2}) "
    rb"monotonic_ms=([0-9]{1,16}) move=([01]) primary=([01]) down=([01]) wheel=([01]) "
    rb"region=(left|center|right|inside_other|outside|not_applicable)")
PEER_STATUSES = {b"CONTEXT_BOUND", b"BOUND", b"ADDITIONAL_PEER", b"UNEXPECTED_PEER_CONTEXT",
                 b"UNEXPECTED_INPUT_CONTEXT", b"UNEXPECTED_SHADOW_CONTEXT", b"OVERFLOW"}


def peer_trace_summary(raw):
    statuses, events = [], []
    rejected = 0
    for line in raw.splitlines():
        if line.startswith(b"CF_PEER_STATUS=") and line[15:] in PEER_STATUSES:
            statuses.append(line[15:].decode("ascii"))
            continue
        match = PEER_EVENT.fullmatch(line)
        if not match or int(match[2]) > 128 or len(events) >= 256:
            rejected += 1
            continue
        events.append({"scope": match[1].decode("ascii"), "seq": int(match[2]),
            "monotonic_ms": int(match[3]), "move": bool(int(match[4])),
            "primary": bool(int(match[5])), "down": bool(int(match[6])),
            "wheel": bool(int(match[7])), "region": match[8].decode("ascii")})
    decoded = [e["seq"] for e in events if e["scope"] == "decoded"]
    forwarded = [e["seq"] for e in events if e["scope"] == "forwarded"]
    ordered = True
    last_decoded = 0
    for event in events:
        if event["scope"] == "decoded":
            last_decoded = event["seq"]
        elif event["seq"] != last_decoded:
            ordered = False
    valid = (ordered and statuses == ["CONTEXT_BOUND", "BOUND"] and rejected == 0 and bool(decoded)
             and bool(forwarded) and decoded == list(range(1, len(decoded)+1))
             and len(set(forwarded)) == len(forwarded) and set(forwarded) <= set(decoded))
    return {"statuses": statuses[:8], "rejected": rejected, "valid": valid,
            "events": events, "decoded": len(decoded), "forwarded": len(forwarded)}


def read_peer_trace(stream):
    # Do not seek the open file description shared with the writer.
    raw = os.pread(stream.fileno(), PEER_TRACE_LIMIT + 1, 0)
    report = peer_trace_summary(raw[:PEER_TRACE_LIMIT])
    report["truncated"] = len(raw) > PEER_TRACE_LIMIT
    if report["truncated"]:
        report["valid"] = False
    return report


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
            trace = (action.__name__ != "motion" or challenge.phase == "pointer") and trace_counts[0] < 64
            if trace:
                trace_counts[0] += 1
                center = (action.__name__ in ("click_press", "click_release", "motion")
                          and len(args) >= 2 and abs(args[0] - ARM[0]) <= .045
                          and abs(args[1] - ARM[1]) <= .09)
                single = action.__name__ in ("click_press", "click_release") and len(args) == 3 and args[2] == 1
                print("CI_GTK_CALLBACK", action.__name__, challenge.phase,
                      "ready="+str(ready), "focused="+str(focused_surface()),
                      "center="+str(center), "single="+str(single), file=sys.stderr, flush=True)
            if not ready or not focused_surface() or time.monotonic()-started>=HARD_SECONDS:'''
    require(code.count(old) == 1, "surface_guard_changed")
    code = code.replace(old, new, 1)
    old = "        def guarded(action,*args):"
    require(code.count(old) == 1, "surface_trace_scope_changed")
    code = code.replace(old, "        trace_counts = [0]\n" + old, 1)
    old = "            advanced = action(*args)\n"
    require(code.count(old) == 1, "surface_action_changed")
    code = code.replace(old, old + '''            if trace:
                print("CI_GTK_TRANSITION", action.__name__, challenge.phase,
                      "marker_changed="+str(challenge.marker != before),
                      "advanced="+str(advanced), file=sys.stderr, flush=True)
''', 1)
    old = "            marker=challenge.marker\n"
    require(code.count(old) == 1, "surface_draw_changed")
    code = code.replace(old, old + '''            if paint_trace[0] != marker and paint_trace[1] < 64:
                paint_trace[0] = marker
                paint_trace[1] += 1
                print("CI_GTK_DRAW", challenge.phase, "armed="+str(challenge._pointer_armed),
                      file=sys.stderr, flush=True)
''', 1)
    old = "        def draw(_area,cr,width,height):"
    require(code.count(old) == 1, "surface_draw_scope_changed")
    code = code.replace(old, "        paint_trace = [None, 0]\n" + old, 1)
    old = '        motion.connect("leave",lambda _c:_cancel_input(challenge, area.queue_draw))'
    require(code.count(old) == 1, "surface_leave_changed")
    code = code.replace(old, '''        def traced_leave(_controller):
            before = challenge.marker
            _cancel_input(challenge, area.queue_draw)
            if trace_counts[0] < 64:
                trace_counts[0] += 1
                print("CI_GTK_LEAVE", challenge.phase, "marker_changed="+str(challenge.marker != before),
                      file=sys.stderr, flush=True)
        motion.connect("leave",traced_leave)''', 1)
    # This is the disposable fixture, not the physical GTK surface. The C
    # callback observes native GDK delivery before the existing gestures and
    # always returns FALSE. Avoid relying on old PyGObject's GdkEvent marshalling.
    old = "        motion=Gtk.EventControllerMotion()"
    require(code.count(old) == 1, "surface_capture_scope_changed")
    code = code.replace(old, '''        import ctypes
        gdk_capture = ctypes.CDLL(os.path.join(os.path.dirname(__file__), "native-rdp-gdk-trace.so"))
        gdk_capture.clientflow_ci_attach_capture.argtypes = []
        gdk_capture.clientflow_ci_attach_capture.restype = ctypes.c_int
        if gdk_capture.clientflow_ci_attach_capture() != 1:
            raise RuntimeError("native_gdk_capture_attach_failed")
''' + old, 1)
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


# Read-only, passive event capture in the verified inner frame's isolated
# world. Never focus, click, dispatch, suppress, or modify any element.
INPUT_EVENTS = frozenset({"pointermove", "pointerdown", "pointerup", "pointercancel",
                          "mousemove", "mousedown", "mouseup", "click", "focus", "blur"})
INPUT_TRACE_INSTALL = r'''(() => {
  const c=document.querySelector('#viewport > canvas#canvas');
  if(!c||document.querySelectorAll('#canvas').length!==1)return false;
  const events=[], cap=96;
  let dropped=0;
  const names=['pointermove','pointerdown','pointerup','pointercancel','mousemove',
    'mousedown','mouseup','click','focus','blur'];
  const observe=e=>{
    if(events.length>=cap){dropped++;return;}
    const r=c.getBoundingClientRect();
    const x=(e.clientX-r.left)/r.width,y=(e.clientY-r.top)/r.height;
    const pos=Number.isFinite(x)&&Number.isFinite(y);
    events.push({kind:e.type,trusted:e.isTrusted===true,canvas:e.target===c,
      focused:document.activeElement===c,document_focused:document.hasFocus(),
      center:pos&&Math.abs(x-.5)<=.045&&Math.abs(y-.5)<=.09,
      in_canvas:pos&&x>=0&&x<=1&&y>=0&&y<=1,
      button:Number.isInteger(e.button)?e.button:-1,
      buttons:Number.isInteger(e.buttons)?e.buttons:0});
  };
  for(const name of names)document.addEventListener(name,observe,{capture:true,passive:true});
  globalThis.__cfCiInputTrace=()=>({events:events.slice(),dropped,
    canvas_focused:document.activeElement===c,document_focused:document.hasFocus()});
  return true;
})()'''
INPUT_TRACE_READ = "typeof globalThis.__cfCiInputTrace==='function'?globalThis.__cfCiInputTrace():null"
INPUT_BOOLEAN = frozenset({"trusted", "canvas", "focused", "document_focused", "center", "in_canvas"})


def filter_input_trace(value):
    """Export only a fixed event vocabulary, booleans and bounded buttons."""
    if not isinstance(value, dict) or not isinstance(value.get("events"), list):
        return None
    result = {"events": []}
    for event in value["events"][:96]:
        if not isinstance(event, dict) or not isinstance(event.get("kind"), str) or event["kind"] not in INPUT_EVENTS:
            continue
        clean = {"kind": event["kind"]}
        for key in INPUT_BOOLEAN:
            if type(event.get(key)) is bool:
                clean[key] = event[key]
        for key in ("button", "buttons"):
            if type(event.get(key)) is int and -1 <= event[key] <= 31:
                clean[key] = event[key]
        result["events"].append(clean)
    for key in ("document_focused", "canvas_focused"):
        if type(value.get(key)) is bool:
            result[key] = value[key]
    if type(value.get("dropped")) is int and 0 <= value["dropped"] <= 1000000:
        result["dropped"] = value["dropped"]
    return result


def x11_pointer_target(query):
    """Use read-only private-display queries, never synthetic input.

    IDs and coordinates are used only locally to classify the target against
    the exact fixture title. No raw X11 output is exported.
    """
    found = query("xdotool", "search", "--onlyvisible", "--name", "^ClientFlow input qualification$")
    ids = found.strip().splitlines() if found else []
    if len(ids) != 1 or not re.fullmatch(r"[1-9][0-9]{0,15}", ids[0]):
        return {"fixture_identified":False}
    client = int(ids[0])
    tree = query("xwininfo", "-id", str(client), "-tree")
    info = query("xwininfo", "-id", str(client))
    pointer = query("xdotool", "getmouselocation", "--shell")
    focused = query("xdotool", "getwindowfocus")
    active = query("xdotool", "getactivewindow")
    result = {"fixture_identified":True}
    children = set(int(x,16) for x in re.findall(r"(?m)^\s+(0x[0-9a-fA-F]+)\s",tree or ""))
    parent = re.search(r"Parent window id:\s+(0x[0-9a-fA-F]+)",tree or "")
    def id_value(value):
        value=(value or "").strip()
        return int(value) if re.fullmatch(r"[0-9]{1,16}",value) else None
    def coordinate(output,key):
        m=re.search(r"(?m)^\s*"+re.escape(key)+r"\s*:\s*(-?\d+)\s*$",output or "")
        return int(m.group(1)) if m else None
    focus_id,active_id=id_value(focused),id_value(active)
    if focus_id is not None:
        result["focus_is_fixture"]=focus_id==client or focus_id in children
    if active_id is not None:
        result["active_is_fixture"]=active_id==client
    fields=dict(re.findall(r"(?m)^(X|Y|WINDOW)=(-?\d+)$",pointer or ""))
    if "WINDOW" in fields:
        target=id_value(fields["WINDOW"])
        if target is not None:
            result["pointer_is_fixture"]=target==client or target in children
            result["pointer_is_fixture_frame"]=parent is not None and target==int(parent.group(1),16)
    left,top,w,h=(coordinate(info,key) for key in ("Absolute upper-left X","Absolute upper-left Y","Width","Height"))
    if all(type(v) is int for v in (left,top,w,h)) and w>0 and h>0 and "X" in fields and "Y" in fields:
        x,y=(int(fields["X"])-left)/w,(int(fields["Y"])-top)/h
        result["pointer_inside_fixture"]=0<=x<=1 and 0<=y<=1
        result["pointer_center"]=abs(x-.5)<=.045 and abs(y-.5)<=.09
    return result


async def sample_x11_pointer(env, trace, wire):
    def snapshot():
        def query(*args):
            try:
                reply=subprocess.run(args,env=env,capture_output=True,text=True,timeout=.5,check=False)
                return reply.stdout if reply.returncode==0 and len(reply.stdout)<=65536 else None
            except (OSError,subprocess.TimeoutExpired):
                return None
        return x11_pointer_target(query)
    previous=None
    for _ in range(160):
        if trace.finished:
            break
        phase=trace.phase
        out_before,in_before=wire.out_bytes,wire.in_bytes
        result=await asyncio.to_thread(snapshot)
        after=trace.phase
        change=(phase,after,result)
        if previous!=change and len(trace.x11_samples)<64:
            trace.x11_samples.append({"phase_before":phase,"phase_after":after,"observation":result,
                "relay_to_peer_before":out_before,"relay_from_peer_before":in_before,
                "relay_to_peer_after":wire.out_bytes,"relay_from_peer_after":wire.in_bytes})
            previous=change
        await asyncio.sleep(.2)


async def exercise_with_target_sampler(ws, *, target_sampler, env, trace, wire, **kwargs):
    """Compare just the X11 target sampler; all other observations stay intact."""
    require(target_sampler in ("enabled", "disabled"), "invalid_target_sampler_mode")
    sampler = None
    if target_sampler == "enabled":
        sampler = asyncio.create_task(sample_x11_pointer(env, trace, wire))
    try:
        return await trace.exercise(ws, wire=wire, **kwargs)
    finally:
        if sampler is not None:
            sampler.cancel()
            await asyncio.gather(sampler, return_exceptions=True)
        print("RDP_CI_X11_TARGET_TRACE=" + json.dumps(trace.x11_samples, sort_keys=True), flush=True)


class InputTrace:
    """Correlate the existing exercise phases and CDP acknowledgements with
    content-blind relay totals, and read the actual passive browser events.
    Observations cannot authorize input or change the exercise result.
    """
    def __init__(self, *, arm_click_mode="immediate", arm_approach="original"):
        require(arm_click_mode in ARM_CLICK_MODES, "invalid_arm_click_mode")
        require(arm_approach in ARM_APPROACHES, "invalid_arm_approach")
        require(arm_approach == "original" or arm_click_mode == "immediate",
                "confounded_arm_variation")
        self.arm_click_mode = arm_click_mode
        self.arm_hold_count = 0
        self.arm_approach = arm_approach
        self.arm_approach_count = 0
        self.context = None
        self.tree = None
        self.ident = 910000
        self.install_status = "not_started"
        self.samples = []
        self.phase = "initial"
        self.finished = False
        self.x11_samples = []

    async def rpc(self, socket, method, params=None):
        self.ident += 1
        return await asyncio.wait_for(worker._rpc(socket, self.ident, method, params), .75)

    async def anchored(self, socket, page_url, viewer_url, expected):
        tree = worker._tree(await self.rpc(socket, "Page.getFrameTree"),
                            worker._url_identity(page_url), viewer_url)
        require(tree == expected, "input_trace_tree_changed")

    async def install(self, socket, page_url, viewer_url, tree):
        try:
            await self.anchored(socket, page_url, viewer_url, tree)
            world = await self.rpc(socket, "Page.createIsolatedWorld", {
                "frameId": tree[1], "worldName": "clientflow-ci-passive-input-observer"})
            context = world.get("executionContextId")
            require(type(context) is int and context > 0, "input_trace_world")
            reply = await self.rpc(socket, "Runtime.evaluate", {"contextId": context,
                "expression": INPUT_TRACE_INSTALL, "returnByValue": True, "silent": True})
            require("exceptionDetails" not in reply and reply.get("result", {}).get("value") is True,
                    "input_trace_not_installed")
            await self.anchored(socket, page_url, viewer_url, tree)
            self.context, self.tree = context, tree
            self.install_status = "installed"
        except Exception:
            self.install_status = "unavailable"

    def record(self, wire, phase, kind):
        self.phase = phase
        if len(self.samples) < 96:
            self.samples.append({"phase": phase, "kind": kind,
                "relay_to_peer": wire.out_bytes, "relay_from_peer": wire.in_bytes,
                "monotonic_ms": time.monotonic_ns() // 1_000_000})

    async def read(self, socket, page_url, viewer_url):
        if self.context is None:
            return None
        try:
            await self.anchored(socket, page_url, viewer_url, self.tree)
            reply = await self.rpc(socket, "Runtime.evaluate", {"contextId": self.context,
                "expression": INPUT_TRACE_READ, "returnByValue": True, "silent": True})
            require("exceptionDetails" not in reply, "input_trace_read_failed")
            await self.anchored(socket, page_url, viewer_url, self.tree)
            return filter_input_trace(reply.get("result", {}).get("value"))
        except Exception:
            return None

    async def exercise(self, socket, *, original, exercise_class, wire, **kwargs):
        base_step, base_rpc = exercise_class.step, exercise_class.rpc

        def step(driver, phase):
            result = base_step(driver, phase)
            self.record(wire, driver.phase, "phase_start")
            return result

        async def rpc(driver, method, params=None):
            kind = (params or {}).get("type")
            observed = method == "Input.dispatchMouseEvent" and kind in (
                "mouseMoved", "mousePressed", "mouseReleased", "mouseWheel")
            if observed:
                self.record(wire, driver.phase, kind+"_sent")
            result = await base_rpc(driver, method, params)
            if observed:
                self.record(wire, driver.phase, kind+"_ack")
            # Vary just the initial single arm click in this CI experiment.
            # The next original call still performs its full frame/geometry
            # guard before releasing. No extra click, retry or deadline change.
            if (self.arm_click_mode == "held" and observed and
                    driver.phase == "input_pointer_arm" and kind == "mousePressed"):
                require(self.arm_hold_count == 0 and params.get("button") == "left"
                        and params.get("clickCount") == 1 and params.get("buttons") == 1,
                        "unexpected_arm_click_contract")
                self.arm_hold_count += 1
                await asyncio.sleep(ARM_HOLD_SECONDS)
                self.record(wire, driver.phase, "arm_hold_completed")
            return result

        # Both extra-move conditions call the original guarded mouse method
        # once, immediately before its original center move. The duplicated
        # center is an equal-RPC control; only displaced changes position.
        # Neither condition adds a press, retry, hold, or deadline change.
        base_mouse = getattr(exercise_class, "mouse", None)

        async def mouse(driver, kind, point, **mouse_kwargs):
            if driver.phase == "input_pointer_arm" and kind == "mouseMoved":
                require(self.arm_approach_count == 0 and not mouse_kwargs
                        and point == driver.point(driver.geometry, ARM),
                        "unexpected_arm_approach_contract")
                extra = driver.point(driver.geometry,
                    RIGHT if self.arm_approach == "displaced" else ARM)
                self.arm_approach_count += 1
                self.record(wire, driver.phase, "arm_approach_started")
                await base_mouse(driver, "mouseMoved", extra)
                self.record(wire, driver.phase, "arm_approach_completed")
            return await base_mouse(driver, kind, point, **mouse_kwargs)

        self.record(wire, "initial", "exercise_started")
        try:
            with ExitStack() as stack:
                stack.enter_context(patch.object(exercise_class, "step", step))
                stack.enter_context(patch.object(exercise_class, "rpc", rpc))
                if self.arm_approach != "original":
                    require(callable(base_mouse), "arm_approach_mouse_missing")
                    stack.enter_context(patch.object(exercise_class, "mouse", mouse))
                return await original(socket, **kwargs)
        finally:
            self.record(wire, "final", "exercise_ended")
            self.finished = True
            events = await self.read(socket, kwargs["page_url"], kwargs["viewer_url"])
            print("RDP_CI_INPUT_TRACE=" + json.dumps({"observer":self.install_status,
                "samples": self.samples, "browser":events, "arm_click_mode":self.arm_click_mode,
                "arm_hold_count":self.arm_hold_count, "arm_approach":self.arm_approach,
                "arm_approach_count":self.arm_approach_count}, sort_keys=True), flush=True)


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


X11_EVENT_NAMES = frozenset({"RawButtonPress", "RawButtonRelease", "ButtonPress", "ButtonRelease",
                             "RawMotion", "Motion", "Enter", "Leave", "FocusIn", "FocusOut"})


def x11_input_summary(raw):
    # xinput's raw log is private and can include device IDs, coordinates,
    # and key codes. Only aggregate fixed pointer/focus event names leave CI.
    counts = dict.fromkeys(sorted(X11_EVENT_NAMES), 0)
    for kind in re.findall(rb"(?m)^[ \t]*EVENT type\s+\d+\s+\(([A-Za-z]+)\)", raw):
        value = kind.decode("ascii")
        if value in counts:
            counts[value] += 1
    return counts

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


async def run(raw, *, target_sampler, arm_click_mode, arm_approach):
    require(target_sampler in ("enabled", "disabled"), "invalid_target_sampler_mode")
    print("NATIVE_RDP_FUNCTIONAL_CI_TARGET_SAMPLER=" + target_sampler, flush=True)
    require(arm_click_mode in ARM_CLICK_MODES, "invalid_arm_click_mode")
    print("NATIVE_RDP_FUNCTIONAL_CI_ARM_CLICK=" + arm_click_mode, flush=True)
    require(arm_approach in ARM_APPROACHES, "invalid_arm_approach")
    require(arm_approach == "original" or arm_click_mode == "immediate",
            "confounded_arm_variation")
    print("NATIVE_RDP_FUNCTIONAL_CI_ARM_APPROACH=" + arm_approach, flush=True)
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
        compile_gdk_capture(root)
        peer_capture = compile_peer_capture(root)
        surface = prepare_surface(root)
        sock = root / "shadow.sock"
        wm = peer = xinput = None
        shadow_log = xinput_log = peer_log = None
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
            peer_log = (root / "peer-trace.log").open("x+b", buffering=0)
            require("LD_PRELOAD" not in env, "unexpected_inherited_preload")
            peer_env = dict(env, LD_PRELOAD=str(peer_capture), CF_CI_PEER_TRACE_FD=str(peer_log.fileno()))
            peer = await asyncio.create_subprocess_exec(shadow, "/ipc-socket:" + str(sock),
                "-auth", "+may-view", "+may-interact", "/sec:tls", env=peer_env,
                pass_fds=(peer_log.fileno(),), stdin=subprocess.DEVNULL,
                stdout=shadow_log, stderr=subprocess.STDOUT)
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
            # Passive monitor of the disposable X11 root, not an input source.
            # Failure to obtain this supporting trace cannot create a PASS.
            xinput_log = (root / "xinput.log").open("w+b")
            try:
                xinput = await asyncio.create_subprocess_exec("stdbuf", "-oL", "xinput", "test-xi2", "--root",
                    env=env, stdin=subprocess.DEVNULL, stdout=xinput_log, stderr=subprocess.STDOUT)
            except OSError:
                xinput = None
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
            original_exercise = worker.exercise_native_functional
            from clientflow_runtime.native_rdp_browser_exercise import Exercise
            input_trace = InputTrace(arm_click_mode=arm_click_mode, arm_approach=arm_approach)
            async def observed_geometry(ws, page_url, viewer_url, *, identity):
                result = await source_geometry_diagnostic(ws, page_url, viewer_url,
                    identity=identity, original=original_geometry)
                # Install before the GTK challenge's original clock starts.
                await input_trace.install(ws, page_url, viewer_url, result[1])
                return result
            async def observed_exercise(ws, **kwargs):
                return await exercise_with_target_sampler(
                    ws, target_sampler=target_sampler, env=env, trace=input_trace,
                    original=original_exercise, exercise_class=Exercise, wire=wire, **kwargs)
            with patch.object(worker, "trusted_chrome", ci_browser), patch.object(worker, "subprocess", launcher), \
                    patch.object(worker, "source_geometry", observed_geometry), \
                    patch.object(worker, "exercise_native_functional", observed_exercise):
                await asyncio.wait_for(worker.run_browser(wire, header, bodies, startup_timeout=90), 205)
            require(input_trace.arm_hold_count == (1 if arm_click_mode == "held" else 0),
                    "arm_click_study_mode_not_exercised")
            require(input_trace.arm_approach_count == (0 if arm_approach == "original" else 1),
                    "arm_approach_study_mode_not_exercised")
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
            require(read_peer_trace(peer_log)["valid"], "decoded_peer_trace_unverified")
            stage("REAL_BROWSER_RDP_GTK_REGRESSION_PASS_PHYSICAL_QUALIFICATION_FALSE")
        finally:
            try:
                if wire is not None:
                    print(f"RDP_CI_RELAY_BYTES_IN={wire.in_bytes} OUT={wire.out_bytes}", flush=True)
                    await wire.close()
            finally:
                try:
                    await stop_process(peer)
                    if peer_log is not None:
                        print("RDP_CI_DECODED_PEER_TRACE=" + json.dumps(read_peer_trace(peer_log),
                            sort_keys=True), flush=True)
                    if shadow_log is not None:
                        # Read only a bounded tail after process shutdown.
                        shadow_log.seek(0, os.SEEK_END)
                        shadow_log.seek(max(0, shadow_log.tell() - 65536))
                        print("RDP_CI_SHADOW_LOG=" + json.dumps(shadow_log_summary(shadow_log.read(65536)),
                            sort_keys=True), flush=True)
                finally:
                    if peer_log is not None:
                        peer_log.close()
                    if shadow_log is not None:
                        shadow_log.close()
                    try:
                        alive = xinput is not None and xinput.returncode is None
                        await stop_process(xinput)
                        if xinput_log is not None:
                            xinput_log.seek(0, os.SEEK_END)
                            size = xinput_log.tell()
                            xinput_log.seek(max(0, size - 65536))
                            print("RDP_CI_X11_TRACE=" + json.dumps({"monitor_alive_before_cleanup":alive,
                                "truncated":size > 65536, "events":x11_input_summary(xinput_log.read(65536))},
                                sort_keys=True), flush=True)
                    finally:
                        if xinput_log is not None:
                            xinput_log.close()
                        await stop_process(wm)


if __name__ == "__main__":
    require(os.environ.get("GITHUB_ACTIONS") == "true" and os.getuid() != 0, "hosted_ci_only")
    parser = argparse.ArgumentParser()
    parser.add_argument("--archive", required=True, type=Path)
    parser.add_argument("--x11-target-sampler", required=True, choices=("enabled", "disabled"))
    parser.add_argument("--arm-click-mode", required=True, choices=ARM_CLICK_MODES)
    parser.add_argument("--arm-approach", required=True, choices=ARM_APPROACHES)
    args = parser.parse_args()
    with args.archive.open("rb") as stream:
        raw = stream.read(assets.MAX_ARCHIVE + 1)
    require(0 < len(raw) <= assets.MAX_ARCHIVE, "archive_size")
    asyncio.run(asyncio.wait_for(run(raw, target_sampler=args.x11_target_sampler, arm_click_mode=args.arm_click_mode, arm_approach=args.arm_approach), 245))
