#!/usr/bin/env python3
"""CI-only real GTK4 event/paint fixture on a fresh isolated Xvfb display.

Actual GTK controllers, Cairo rendering, XTest input via xdotool and independent
X11 pixel sampling. Not Wayland, GNOME RDP, a live browser, or physical evidence.
No production path, credential, existing display or PASS journal is touched.
"""
from __future__ import annotations

import ctypes as C
import ctypes.util
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "client/runtime"))
from clientflow_runtime import native_rdp_input_challenge as challenge

SEED = "a" * 64
WIDTH, HEIGHT = 1024, 768
TITLE = "ClientFlow input qualification"


def require(condition, stage):
    if not condition:
        raise RuntimeError(stage)


def cmd(*args):
    return subprocess.check_output(args, text=True, timeout=3,
                                   env=dict(os.environ, LC_ALL="C")).strip()


def wait_until(predicate, stage, *, seconds=3):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(.05)
    raise RuntimeError(stage)


def stop(process):
    if process is not None and process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=3)


class XColor(C.Structure):
    _fields_ = [("pixel", C.c_ulong), ("red", C.c_ushort),
                ("green", C.c_ushort), ("blue", C.c_ushort),
                ("flags", C.c_char), ("pad", C.c_char)]


class Pixels:
    def __init__(self):
        self.x = C.CDLL(C.util.find_library("X11") or "libX11.so.6")
        signatures = {
            "XOpenDisplay": ([C.c_char_p], C.c_void_p),
            "XDefaultRootWindow": ([C.c_void_p], C.c_ulong),
            "XDefaultScreen": ([C.c_void_p], C.c_int),
            "XDisplayWidth": ([C.c_void_p, C.c_int], C.c_int),
            "XDisplayHeight": ([C.c_void_p, C.c_int], C.c_int),
            "XDefaultColormap": ([C.c_void_p, C.c_int], C.c_ulong),
            "XGetImage": ([C.c_void_p, C.c_ulong, C.c_int, C.c_int,
                           C.c_uint, C.c_uint, C.c_ulong, C.c_int], C.c_void_p),
            "XGetPixel": ([C.c_void_p, C.c_int, C.c_int], C.c_ulong),
            "XQueryColor": ([C.c_void_p, C.c_ulong, C.POINTER(XColor)], C.c_int),
            "XDestroyImage": ([C.c_void_p], C.c_int),
            "XCloseDisplay": ([C.c_void_p], C.c_int),
        }
        for name, (args, result) in signatures.items():
            fn = getattr(self.x, name)
            fn.argtypes, fn.restype = args, result
        self.display = self.x.XOpenDisplay(None)
        require(self.display, "fixture_display_open")
        screen = self.x.XDefaultScreen(self.display)
        require((self.x.XDisplayWidth(self.display, screen),
                 self.x.XDisplayHeight(self.display, screen)) == (WIDTH, HEIGHT),
                "fixture_display_size")
        self.root = self.x.XDefaultRootWindow(self.display)
        self.colormap = self.x.XDefaultColormap(self.display, screen)

    def close(self):
        if self.display:
            self.x.XCloseDisplay(self.display)
            self.display = None

    def matches(self, marker):
        # Only the synthetic fixture display is sampled, never saved or logged.
        # Two independent bands avoid the white center guides and cursor.
        for y in (HEIGHT // 4, HEIGHT * 3 // 4):
            image = self.x.XGetImage(self.display, self.root, 0, y, WIDTH, 1,
                                     C.c_ulong(-1).value, 2)
            require(image, "fixture_pixel_capture")
            try:
                for i, bit in enumerate(marker):
                    color = XColor()
                    color.pixel = self.x.XGetPixel(image, int((i + .5) * WIDTH / 24), 0)
                    require(self.x.XQueryColor(self.display, self.colormap, C.byref(color)),
                            "fixture_pixel_color")
                    expected = (192, 32, 32) if bit == "0" else (32, 32, 192)
                    values = (color.red, color.green, color.blue)
                    if any(abs(actual / 257 - target) > 20
                           for actual, target in zip(values, expected, strict=True)):
                        return False
            finally:
                self.x.XDestroyImage(image)
        return True


def run():
    require(os.environ.get("GITHUB_ACTIONS") == "true" and os.geteuid() != 0
            and re.fullmatch(r":[0-9]+", os.environ.get("DISPLAY", ""))
            and Path(os.environ.get("XAUTHORITY", "/nonexistent")).is_file(),
            "fixture_requires_isolated_ci_display")
    # Xvfb-run owns the fresh display. Deny a display with a preexisting WM.
    initial_wm = cmd("xprop", "-root", "_NET_SUPPORTING_WM_CHECK")
    require(any(message in initial_wm for message in
                ("not found", "no such atom on any window")),
            "fixture_display_already_owned")
    env = dict(os.environ, GDK_BACKEND="x11", GSK_RENDERER="cairo",
               GTK_A11Y="none", NO_AT_BRIDGE="1", GSETTINGS_BACKEND="memory")
    wm = surface = pixels = None
    with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
        try:
            wm = subprocess.Popen(["openbox", "--sm-disable"], env=env,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            wait_until(lambda: "window id #" in cmd("xprop", "-root", "_NET_SUPPORTING_WM_CHECK"),
                       "fixture_window_manager")
            # Substitute only Wayland discovery inside the disposable CI child;
            # Gtk, input handlers, guards, frame clock and Cairo remain real.
            child = (
                "import sys; sys.path.insert(0,sys.argv[1]); "
                "from clientflow_runtime import native_rdp_input_surface as s; "
                "s._wayland_display=lambda:'ci-x11-unused'; "
                "sys.argv=['native-rdp-input',sys.argv[2]]; raise SystemExit(s.main())"
            )
            surface = subprocess.Popen(
                [sys.executable, "-B", "-c", child, str(ROOT / "client/runtime"),
                 '{"seed":"' + SEED + '"}'], env=env, stdin=subprocess.DEVNULL,
                stdout=output, stderr=errors)
            def logged(file, code):
                return code.encode() in os.pread(file.fileno(), 16384, 0).splitlines()
            wait_until(lambda: logged(output, "CLIENTFLOW_RDP_INPUT_MAPPED_V1"),
                       "fixture_surface_ready", seconds=5)
            require(surface.poll() is None, "fixture_surface_retired")
            window = cmd("xdotool", "getactivewindow")
            require(cmd("xdotool", "getwindowname", window) == TITLE,
                    "fixture_active_window")
            pixels = Pixels()
            codes = challenge.markers(SEED)
            def marker(value, stage):
                require(surface.poll() is None, "fixture_surface_retired")
                require(cmd("xdotool", "getactivewindow") == window, "fixture_focus_changed")
                wait_until(lambda: pixels.matches(value), stage, seconds=2.5)
            def move(x):
                cmd("xdotool", "mousemove", str(x), str(HEIGHT // 2))
            def click():
                cmd("xdotool", "click", "1")
            marker(codes[0], "fixture_initial_pixels")
            # Unarmed motion cannot advance the initial marker.
            move(WIDTH // 4)
            marker(codes[0], "fixture_unarmed_motion")
            move(WIDTH // 2)
            click()
            marker(challenge.pointer_arm_marker(SEED), "fixture_armed_pixels")
            wait_until(lambda: logged(errors, "CLIENTFLOW_NATIVE_RDP_INPUT_DIAGNOSTIC=pointer_arm_painted"),
                       "fixture_armed_paint")
            move(WIDTH // 4)
            marker(codes[1], "fixture_pointer_pixels")
            click()
            marker(codes[2], "fixture_click_pixels")
            cmd("xdotool", "mousedown", "1")
            move(WIDTH // 2)
            time.sleep(.2)
            move(WIDTH * 3 // 4)
            time.sleep(.15)
            cmd("xdotool", "mouseup", "1")
            marker(codes[3], "fixture_drag_pixels")
            cmd("xdotool", "click", "5")
            marker(codes[4], "fixture_scroll_pixels")
            cmd("xdotool", "key", "space")
            marker(codes[5], "fixture_keyboard_pixels")
            require(surface.wait(timeout=7) == 0, "fixture_surface_exit")
            require(os.pread(output.fileno(), 16384, 0).splitlines() ==
                    [b"CLIENTFLOW_RDP_INPUT_MAPPED_V1", b"CLIENTFLOW_RDP_INPUT_COMPLETED_V1"],
                    "fixture_completion_receipt")
            print("CLIENTFLOW_NATIVE_RDP_GTK_X11_FIXTURE=PASS_NOT_PHYSICAL", flush=True)
        except BaseException:
            # Only fixed diagnostic codes from synthetic GTK, never raw logs.
            for line in os.pread(errors.fileno(), 16384, 0).decode(errors="replace").splitlines():
                if re.fullmatch(r"CLIENTFLOW_NATIVE_RDP_INPUT_DIAGNOSTIC=[a-z_]+", line):
                    print(line, flush=True)
            raise
        finally:
            if pixels is not None:
                pixels.close()
            stop(surface)
            stop(wm)


if __name__ == "__main__":
    run()
