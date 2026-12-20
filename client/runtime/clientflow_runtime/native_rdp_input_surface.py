"""Self-expiring GTK4 input-only challenge surface, with no input injection.

Not registered as an ordinary Shout or capture RPC. A future reviewed
machine-only session must own admission, process lifetime and remote input
fencing before calling this entry point. Never run from a human browser.
"""
import json
import os
import sys
import time

# The installed helper may be launched as a script by the trusted local broker.
if __package__:
    from .native_rdp_input_challenge import InputChallenge, InitialPaint, LEFT, RIGHT, ARM, HARD_SECONDS, FINAL_SECONDS, READY_SECONDS
    from .remote_desktop_shout import _wayland_display
else:
    from native_rdp_input_challenge import InputChallenge, InitialPaint, LEFT, RIGHT, ARM, HARD_SECONDS, FINAL_SECONDS, READY_SECONDS
    from remote_desktop_shout import _wayland_display

READY = "CLIENTFLOW_RDP_INPUT_MAPPED_V1"
COMPLETE = "CLIENTFLOW_RDP_INPUT_COMPLETED_V1"


def _cancel_input(challenge, redraw):
    """Revocation never requires a focused or ready surface."""
    before = (challenge.marker, challenge.pointer_marker)
    challenge.leave()
    if (challenge.marker, challenge.pointer_marker) != before:
        redraw()


def main():
    if len(sys.argv)!=2 or len(sys.argv[1])>160:
        raise ValueError("Invalid input challenge payload")
    payload=json.loads(sys.argv[1])
    if not isinstance(payload,dict) or set(payload)!={"seed"}:
        raise ValueError("Invalid input challenge fields")
    challenge=InputChallenge(payload["seed"])
    os.environ.setdefault("GDK_BACKEND","wayland")
    os.environ["WAYLAND_DISPLAY"]=_wayland_display()
    import gi
    gi.require_version("Gtk","4.0")
    gi.require_version("Gdk","4.0")
    # Fail before creating a window if the native GTK draw callback cannot
    # receive a Cairo context. Ubuntu system Python owns both bindings.
    gi.require_foreign("cairo")
    from gi.repository import Gdk, Gio, GLib, Gtk

    app=Gtk.Application(application_id="dk.clientflow.RdpInputQualification",
                        flags=Gio.ApplicationFlags.NON_UNIQUE)
    started=time.monotonic()
    ready=False
    completed=False
    final_at=None

    def activate(application):
        nonlocal ready,completed,final_at
        window=Gtk.ApplicationWindow(application=application)
        window.set_title("ClientFlow input qualification")
        window.set_decorated(False)
        area=Gtk.DrawingArea()
        area.set_focusable(True)
        window.set_child(area)
        initial_paint=InitialPaint(challenge.marker)
        paint_clock=None
        paint_handler=None

        def draw(_area,cr,width,height):
            marker=challenge.marker
            for i,bit in enumerate(marker):
                cr.set_source_rgb(*( (192/255,32/255,32/255) if bit=="0"
                                     else (32/255,32/255,192/255) ))
                x=i*width/24
                cr.rectangle(x,0,(i+1)*width/24-x,height)
                cr.fill()
            # Separate auxiliary readiness bands, away from the original
            # 1/8 and 7/8 samples and the center guide. Neither presentation
            # nor any gesture marker changes on mere preposition motion.
            pointer_marker=challenge.pointer_marker
            if pointer_marker is not None:
                for i,bit in enumerate(pointer_marker):
                    cr.set_source_rgb(*((192/255,32/255,32/255) if bit=="0"
                                          else (32/255,32/255,192/255)))
                    x=i*width/24
                    for y in (.30,.56):
                        cr.rectangle(x,y*height,(i+1)*width/24-x,.14*height)
                        cr.fill()
            # Center guide only, leaving both visual verification bands clear.
            for x,y in (LEFT,ARM,RIGHT):
                cr.set_source_rgb(1,1,1)
                cr.arc(x*width,y*height,min(width,height)*.025,0,6.284)
                cr.fill()
            if not ready and paint_clock is not None:
                initial_paint.draw_completed(paint_clock.get_frame_counter(),marker)
        area.set_draw_func(draw)

        def focused_surface():
            return (window.get_mapped() and window.is_fullscreen()
                    and window.is_active() and area.has_focus()
                    and area.get_width()>=320 and area.get_height()>=200)

        def close():
            window.hide()
            application.quit()

        def guarded(action,*args):
            nonlocal final_at
            if not ready or not focused_surface() or time.monotonic()-started>=HARD_SECONDS:
                return False
            before = (challenge.marker, challenge.pointer_marker)
            advanced = action(*args)
            # Arming, cancellation and phase changes all require a redraw.
            # Only actual completion starts the final hold timer.
            if (challenge.marker, challenge.pointer_marker) != before:
                area.queue_draw()
            if advanced and challenge.phase == "complete":
                final_at=time.monotonic()
            return True

        def xy(x,y):
            return x/max(1,area.get_width()),y/max(1,area.get_height())

        motion=Gtk.EventControllerMotion()
        motion.connect("motion",lambda _c,x,y:guarded(challenge.motion,*xy(x,y)))
        # Revocation must never pass through the positive-input guard.
        motion.connect("leave",lambda _c:_cancel_input(challenge, area.queue_draw))
        area.add_controller(motion)

        click=Gtk.GestureClick()
        click.set_button(1)
        click.connect("pressed",lambda _g,n,x,y:guarded(challenge.click_press,*xy(x,y),n))
        click.connect("released",lambda _g,n,x,y:guarded(challenge.click_release,*xy(x,y),n))
        area.add_controller(click)

        drag=Gtk.GestureDrag()
        drag.set_button(1)
        drag.connect("drag-begin",lambda _g,x,y:guarded(challenge.drag_begin,*xy(x,y)))
        drag.connect("drag-update",lambda _g,dx,dy:guarded(challenge.drag_update,*xy(dx,dy)))
        drag.connect("drag-end",lambda _g,dx,dy:guarded(challenge.drag_end,*xy(dx,dy)))
        area.add_controller(drag)
        click.group(drag)

        scroll=Gtk.EventControllerScroll.new(Gtk.EventControllerScrollFlags.BOTH_AXES)
        def scrolled(_controller,dx,dy):
            guarded(challenge.scroll,dx,dy)
            return True
        scroll.connect("scroll",scrolled)
        area.add_controller(scroll)

        keys=Gtk.EventControllerKey()
        modifiers=(Gdk.ModifierType.SHIFT_MASK|Gdk.ModifierType.CONTROL_MASK
                   |Gdk.ModifierType.ALT_MASK|Gdk.ModifierType.SUPER_MASK
                   |Gdk.ModifierType.META_MASK|Gdk.ModifierType.HYPER_MASK)
        def key_pressed(_c,keyval,_keycode,state):
            guarded(challenge.key_press,keyval==Gdk.KEY_space,not bool(state&modifiers))
            return True
        def key_released(_c,keyval,_keycode,state):
            guarded(challenge.key_release,keyval==Gdk.KEY_space,not bool(state&modifiers))
        keys.connect("key-pressed",key_pressed)
        keys.connect("key-released",key_released)
        area.add_controller(keys)

        def tick():
            nonlocal ready,completed,paint_clock,paint_handler
            now=time.monotonic()
            if now-started>=HARD_SECONDS:
                close()
                return GLib.SOURCE_REMOVE
            if not ready:
                area.grab_focus()
                if focused_surface():
                    clock=area.get_frame_clock()
                    if clock is not None and clock!=paint_clock:
                        if paint_clock is not None and paint_handler is not None:
                            paint_clock.disconnect(paint_handler)
                        paint_clock=clock
                        initial_paint.reset()
                        paint_handler=clock.connect("after-paint",
                            lambda current:initial_paint.after_paint(current.get_frame_counter()))
                        area.queue_draw()
                    elif clock is not None and initial_paint.painted:
                        # Mapping/focus alone was insufficient: the initial
                        # marker must have been drawn and its frame processed.
                        # The independent RDP browser still has to match it.
                        clock.disconnect(paint_handler)
                        paint_handler=None
                        ready=True
                        print(READY,flush=True)
                else:
                    if paint_clock is not None and paint_handler is not None:
                        paint_clock.disconnect(paint_handler)
                    paint_clock=paint_handler=None
                    initial_paint.reset()
                if not ready and now-started>=READY_SECONDS:
                    close()
                    return GLib.SOURCE_REMOVE
            elif not focused_surface():
                close()
                return GLib.SOURCE_REMOVE
            elif final_at is not None and now-final_at>=FINAL_SECONDS:
                completed=True
                close()
                return GLib.SOURCE_REMOVE
            return GLib.SOURCE_CONTINUE

        window.fullscreen()
        window.present()
        GLib.timeout_add(25,tick)

    app.connect("activate",activate)
    code=int(app.run([]))
    if code==0 and ready and completed:
        print(COMPLETE,flush=True)
        return 0
    return 1


if __name__=="__main__":
    raise SystemExit(main())
