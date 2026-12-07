"""Unprivileged, RD-owned fullscreen shout overlay for GNOME/Wayland."""
from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import sys
import time


def _wayland_display() -> str:
    configured = str(os.environ.get("WAYLAND_DISPLAY") or "").strip()
    if configured:
        return configured
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR") or "")
    if not runtime.is_dir():
        raise RuntimeError("XDG_RUNTIME_DIR mangler for Remote Desktop shout")
    for candidate in sorted(runtime.glob("wayland-*")):
        try:
            if stat.S_ISSOCK(candidate.stat().st_mode):
                return candidate.name
        except OSError:
            continue
    raise RuntimeError("Wayland-socket blev ikke fundet for Remote Desktop shout")


def main() -> int:
    if len(sys.argv) != 2:
        raise RuntimeError("Remote Desktop shout kræver én JSON-payload")
    payload = json.loads(sys.argv[1])
    if not isinstance(payload, dict):
        raise RuntimeError("Remote Desktop shout-payload er ugyldig")
    text = str(payload.get("text") or "").strip()
    if not text or len(text) > 120:
        raise ValueError("Shout-beskeden skal være 1-120 tegn")
    duration = max(3, min(30, int(payload.get("duration") or 8)))
    marker = payload.get("visual_marker")
    if marker is not None:
        # This marker is available only through the dedicated local machine
        # qualification action, never through an ordinary operator Shout.
        from remote_desktop_visual_pattern import valid_marker
        if not valid_marker(marker) or text != "CLIENTFLOW KVALIFIKATION" or duration != 12:
            raise ValueError("Invalid bounded Shout qualification marker")

    os.environ.setdefault("GDK_BACKEND", "wayland")
    os.environ["WAYLAND_DISPLAY"] = _wayland_display()

    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Pango", "1.0")
    from gi.repository import Gdk, Gio, GLib, Gtk, Pango

    app = Gtk.Application(
        application_id="dk.clientflow.RemoteDesktopShout",
        flags=Gio.ApplicationFlags.NON_UNIQUE,
    )

    ready = False
    completed = False

    def activate(application: Gtk.Application) -> None:
        nonlocal ready, completed
        provider = Gtk.CssProvider()
        css = b"window { background: #000000; } label { color: #ffffff; font-weight: 800; font-size: 72px; padding: 72px; }"
        if marker is not None:
            css += b" .visual-zero { background: #c02020; } .visual-one { background: #2020c0; }"
        provider.load_from_data(css)
        display = Gdk.Display.get_default()
        if display is None:
            raise RuntimeError("Wayland-display kunne ikke åbnes for Remote Desktop shout")
        Gtk.StyleContext.add_provider_for_display(
            display,
            provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )

        window = Gtk.ApplicationWindow(application=application)
        window.set_title("ClientFlow Shout")
        window.set_decorated(False)
        label = Gtk.Label(label=text.upper())
        label.set_wrap(True)
        label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        label.set_justify(Gtk.Justification.CENTER)
        label.set_xalign(0.5)
        label.set_yalign(0.5)
        if marker is None:
            window.set_child(label)
        else:
            surface = Gtk.Overlay()
            stripes = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, homogeneous=True)
            for bit in marker:
                stripe = Gtk.Box()
                stripe.set_hexpand(True)
                stripe.set_vexpand(True)
                stripe.add_css_class("visual-one" if bit == "1" else "visual-zero")
                stripes.append(stripe)
            surface.set_child(stripes)
            surface.add_overlay(label)
            window.set_child(surface)
        window.fullscreen()
        window.present()

        def close() -> bool:
            window.close()
            application.quit()
            return GLib.SOURCE_REMOVE

        def mapped() -> bool:
            return (window.get_mapped() and label.get_mapped()
                    and window.is_fullscreen()
                    and label.get_width() > 0 and label.get_height() > 0)

        def finish_after_unmap(deadline: float) -> bool:
            nonlocal completed
            if not window.get_mapped() and not label.get_mapped():
                completed = True
                application.quit()
                return GLib.SOURCE_REMOVE
            if time.monotonic() >= deadline:
                application.quit()
                return GLib.SOURCE_REMOVE
            return GLib.SOURCE_CONTINUE

        def observe_dwell(until: float) -> bool:
            # An early unmap, loss of fullscreen, user close or process kill
            # must never be reported as a normally completed overlay.
            if not mapped():
                return close()
            if time.monotonic() < until:
                return GLib.SOURCE_CONTINUE
            window.hide()
            GLib.timeout_add(25, finish_after_unmap, time.monotonic() + 1.0)
            return GLib.SOURCE_REMOVE

        # Fullscreen is an asynchronous request to the compositor.
        deadline = time.monotonic() + 2.5

        def confirm_ready() -> bool:
            nonlocal ready
            if mapped():
                print("CLIENTFLOW_SHOUT_MAPPED_V1", flush=True)
                ready = True
                GLib.timeout_add(25, observe_dwell, time.monotonic() + duration)
                return GLib.SOURCE_REMOVE
            if time.monotonic() >= deadline:
                close()
                return GLib.SOURCE_REMOVE
            return GLib.SOURCE_CONTINUE

        GLib.timeout_add(25, confirm_ready)

    app.connect("activate", activate)
    result = int(app.run([]))
    return result if ready and completed else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"Remote Desktop shout fejlede: {exc}", file=sys.stderr, flush=True)
        raise
