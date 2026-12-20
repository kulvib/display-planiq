"""Synthetic event-state regression only; not a native RDP or GTK live proof."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"client/runtime"))
from clientflow_runtime import native_rdp_input_challenge as q

SEED="a"*64


def arrive(c):
    assert not c.motion(*q.RIGHT)
    assert not c.motion(*q.ARM)


def test_challenge_is_exact_distinct_balanced_and_seed_bound():
    first=q.markers(SEED)
    assert first==q.markers(SEED)
    assert len(set(first))==len(q.PHASES)==6
    assert all(len(s)==24 and 6<=s.count("1")<=18 for s in first)
    assert first!=q.markers("b"*64)
    for invalid in ("","x"*64,"a"*63,None,True):
        with pytest.raises(ValueError):
            q.markers(invalid)


def test_ordered_local_input_receives_one_distinct_marker_per_step():
    c=q.InputChallenge(SEED)
    seen=[c.marker]
    assert c.phase=="pointer"
    assert not c.motion(.25,.5)
    arrive(c)
    assert not c.click_press(.5,.5,1)
    assert not c.click_release(.5,.5,1)
    assert c.marker==q.pointer_arm_marker(SEED)
    assert c.phase=="pointer"
    assert c.motion(.25,.5)
    seen.append(c.marker)
    assert c.phase=="click"
    assert not c.click_press(.25,.5,1)
    assert c.click_release(.25,.5,1)
    seen.append(c.marker)
    assert c.phase=="drag"
    assert not c.drag_begin(.25,.5)
    assert not c.drag_update(.25,0)
    assert c.drag_end(.5,0)
    seen.append(c.marker)
    assert c.phase=="scroll"
    assert c.scroll(0,1)
    seen.append(c.marker)
    assert c.phase=="keyboard"
    assert not c.key_press(True,True)
    assert c.key_release(True,True)
    seen.append(c.marker)
    assert c.phase=="complete"
    assert tuple(seen)==q.markers(SEED)
    assert not c.motion(.25,.5) and not c.key_release(True,True)


def test_out_of_order_wrong_position_and_incomplete_gestures_cannot_pass():
    c=q.InputChallenge(SEED)
    assert not c.click_release(.25,.5,1)
    assert not c.motion(.75,.5)
    assert not c.motion(float("nan"),.5)
    assert not c.motion(.25,.5)
    assert not c.click_press(.5,.5,1)
    assert not c.click_release(.75,.5,1)
    assert not c.motion(.25,.5)
    assert not c.click_press(.5,.5,1)
    assert not c.click_release(.5,.5,1)
    c.leave()
    assert not c.motion(.25,.5)
    arrive(c)
    assert not c.click_press(.5,.5,1)
    assert not c.click_release(.5,.5,1)
    assert c.motion(.25,.5)
    assert not c.click_release(.25,.5,1)
    c.click_press(.75,.5,1)
    assert not c.click_release(.25,.5,1)
    c.click_press(.25,.5,1)
    c.leave()
    assert not c.click_release(.25,.5,1)
    c.click_press(.25,.5,2)
    assert not c.click_release(.25,.5,2)
    c.click_press(.25,.5,1)
    assert c.click_release(.25,.5,1)
    c.drag_begin(.25,.5)
    assert not c.drag_end(.5,0)  # teleport without crossing observation
    c.drag_begin(.25,.5)
    c.drag_update(.25,.3)
    assert not c.drag_end(.5,0)
    c.drag_begin(.25,.5)
    c.drag_update(.25,0)
    assert not c.drag_end(.5,.4)
    c.drag_begin(.25,.5)
    c.drag_update(.25,0)
    assert c.drag_end(.5,0)
    c.motion(.25,.5)
    assert not c.scroll(0,1)
    c.motion(.75,.5)
    assert not c.scroll(0,-1)
    assert not c.scroll(1,1)
    assert c.scroll(0,1)
    assert not c.key_release(True,True)
    c.key_press(False,True)
    assert not c.key_release(True,True)
    c.key_press(True,False)
    assert not c.key_release(True,True)
    c.key_press(True,True)
    c.leave()
    assert not c.key_release(True,True)
    c.key_press(True,True)
    assert c.key_release(True,True)


def test_initial_marker_requires_draw_and_same_frame_paint():
    marker=q.markers(SEED)[0]
    paint=q.InitialPaint(marker)
    assert not paint.painted
    paint.after_paint(1)
    assert not paint.painted
    paint.draw_completed(2,marker)
    assert not paint.painted
    paint.after_paint(3)
    assert not paint.painted
    paint.draw_completed(4,q.markers(SEED)[1])
    paint.after_paint(4)
    assert not paint.painted
    paint.draw_completed(5,marker)
    paint.after_paint(5)
    assert paint.painted
    paint.reset()
    assert not paint.painted
    paint.after_paint(5)
    assert not paint.painted


def test_presentation_marker_stays_fixed_until_deliberate_arming_and_pointer():
    c=q.InputChallenge(SEED)
    initial=c.marker
    for _ in range(10):
        for x,y in (q.LEFT,q.RIGHT,q.ARM):
            assert not c.motion(x,y)
        assert not c.click_press(*q.LEFT,1)
        assert not c.click_release(*q.LEFT,1)
        assert c.marker==initial and c.phase=="pointer"
    assert not c.click_release(*q.ARM,1)
    assert not c.motion(*q.LEFT)
    arrive(c)
    assert not c.click_press(*q.ARM,1)
    assert not c.click_release(*q.ARM,1)
    assert c.marker==q.pointer_arm_marker(SEED)
    assert c.phase=="pointer"
    assert c.motion(*q.LEFT)
    assert c.marker!=initial and c.phase=="click"


def test_native_rdp_cairo_host_dependencies_are_canonical(monkeypatch):
    from clientflow_runtime import platform_prepare as prepare

    repo = Path(__file__).resolve().parents[2]
    monkeypatch.setattr(prepare, "LOCK_PATH", repo / "client/release/runtime-platform-inputs.lock.json")
    rows = prepare._requirements()
    required = {row["package"]: row["minimum_version"] for row in rows}
    assert required["python3-cairo"] == "1.27.0-2build2"
    assert required["python3-gi-cairo"] == "3.56.2-1"
    missing = {"python3-cairo", "python3-gi-cairo"}
    installed = {name: version for name, version in required.items() if name not in missing}
    calls = []

    def run(command, *, timeout):
        calls.append(command)
        if "install" in command:
            assert command[-2:] == ["python3-cairo", "python3-gi-cairo"]
            assert "--no-install-recommends" in command
            installed.update({name: required[name] for name in missing})
        return ""

    monkeypatch.setattr(prepare, "_installed_version", installed.get)
    monkeypatch.setattr(prepare, "_version_at_least", lambda observed, minimum: observed == minimum)
    monkeypatch.setattr(prepare, "_run", run)
    prepare._ensure_packages(rows)
    assert len(calls) == 2 and "update" in calls[0]
    calls.clear()
    prepare._ensure_packages(rows)
    assert not calls


def test_native_rdp_surface_rejects_missing_cairo_before_gtk_import(monkeypatch):
    import types
    from clientflow_runtime import native_rdp_input_surface as surface

    calls = []
    def require_foreign(namespace):
        calls.append(namespace)
        raise ImportError("No Cairo foreign converter")

    gi = types.SimpleNamespace(require_version=lambda *args: calls.append(args),
                               require_foreign=require_foreign)
    monkeypatch.setitem(sys.modules, "gi", gi)
    monkeypatch.setattr(sys, "argv", ["native-rdp-input", '{"seed":"' + SEED + '"}'])
    monkeypatch.setattr(surface, "_wayland_display", lambda: "wayland-test")
    monkeypatch.setenv("GDK_BACKEND", "wayland")
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-test")
    with pytest.raises(ImportError, match="No Cairo foreign converter"):
        surface.main()
    assert calls == [("Gtk", "4.0"), ("Gdk", "4.0"), "cairo"]


def test_arm_checkpoint_is_distinct_bound_and_revoked_on_leave_or_new_press():
    for seed in ("a" * 64, "b" * 64, "0" * 64):
        initial = q.markers(seed)
        armed = q.pointer_arm_marker(seed)
        assert armed not in initial
        assert len(armed) == 24 and 6 <= armed.count("1") <= 18
        c = q.InputChallenge(seed)
        assert not c.click_release(*q.ARM, 1)
        assert c.marker == initial[0]
        arrive(c)
        c.click_press(*q.ARM, 1)
        assert not c.click_release(*q.RIGHT, 1)
        assert c.marker == initial[0]
        arrive(c)
        c.click_press(*q.ARM, 1)
        assert not c.click_release(*q.ARM, 1)
        assert c.marker == armed and c.phase == "pointer"
        c.leave()
        assert c.marker == initial[0] and not c.motion(*q.LEFT)
        arrive(c)
        c.click_press(*q.ARM, 1)
        c.click_release(*q.ARM, 1)
        assert c.marker == armed
        c.click_press(*q.RIGHT, 1)
        assert c.marker == initial[0] and not c.motion(*q.LEFT)
        arrive(c)
        c.click_press(*q.ARM, 1)
        c.click_release(*q.ARM, 1)
        assert c.motion(*q.LEFT)
        assert c.marker == initial[1] and c.phase == "click"
    assert q.pointer_arm_marker("a" * 64) != q.pointer_arm_marker("b" * 64)


def test_surface_cancellation_revokes_armed_marker_without_positive_input_guard():
    from clientflow_runtime import native_rdp_input_surface as surface

    challenge = q.InputChallenge(SEED)
    initial = challenge.marker
    redraws = []
    redraw = lambda: redraws.append(challenge.marker)
    surface._cancel_input(challenge, redraw)
    assert redraws == []
    arrive(challenge)
    challenge.click_press(*q.ARM, 1)
    challenge.click_release(*q.ARM, 1)
    assert challenge.marker == q.pointer_arm_marker(SEED)
    surface._cancel_input(challenge, redraw)
    assert redraws == [initial]
    assert challenge.marker == initial
    assert not challenge.motion(*q.LEFT)
    surface._cancel_input(challenge, redraw)
    assert redraws == [initial]


def test_position_checkpoints_are_seed_bound_and_disjoint_from_acceptance_markers():
    for seed in (SEED, "b"*64, "0"*64):
        codes=q.pointer_position_markers(seed)
        assert set(codes)=={"idle","right","center"}
        assert len(set(codes.values()) | set(q.markers(seed)) | {q.pointer_arm_marker(seed)})==10
        assert all(len(v)==24 and 6<=v.count("1")<=18 for v in codes.values())
    assert q.pointer_position_markers(SEED)!=q.pointer_position_markers("b"*64)


def test_first_press_requires_ordered_actual_arrival_and_rejects_stale_position():
    codes=q.pointer_position_markers(SEED)
    c=q.InputChallenge(SEED)
    initial=c.marker
    assert c.pointer_marker==codes["idle"]
    assert not c.motion(*q.ARM) and c.pointer_marker==codes["idle"]
    c.click_press(*q.ARM,1); c.click_release(*q.ARM,1)
    assert c.marker==initial
    assert not c.motion(*q.RIGHT) and c.pointer_marker==codes["right"]
    assert c.marker==initial
    # Center button coordinates alone cannot establish the arrival.
    c.click_press(*q.ARM,1); c.click_release(*q.ARM,1)
    assert c.marker==initial and c.pointer_marker==codes["idle"]
    arrive(c)
    assert c.pointer_marker==codes["center"] and c.marker==initial
    c.leave()
    assert c.pointer_marker==codes["idle"]
    c.click_press(*q.ARM,1); c.click_release(*q.ARM,1)
    assert c.marker==initial
    arrive(c)
    c.click_press(*q.ARM,1)
    c.motion(*q.LEFT)
    c.motion(*q.ARM)
    c.click_release(*q.ARM,1)
    assert c.marker==initial
    arrive(c)
    assert c.pointer_marker==codes["center"]
    c.click_press(*q.ARM,1); c.click_release(*q.ARM,1)
    assert c.marker==q.pointer_arm_marker(SEED) and c.pointer_marker is None
    assert c.motion(*q.LEFT) and c.marker==q.markers(SEED)[1]


def test_surface_cancellation_redraws_auxiliary_position_even_when_primary_unchanged():
    from clientflow_runtime import native_rdp_input_surface as surface
    c=q.InputChallenge(SEED)
    initial=c.marker
    arrive(c)
    redraws=[]
    surface._cancel_input(c,lambda: redraws.append(c.pointer_marker))
    assert redraws==[q.pointer_position_markers(SEED)["idle"]] and c.marker==initial
