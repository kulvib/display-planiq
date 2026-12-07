"""Synthetic event-state regression only; not a native RDP or GTK live proof."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"client/runtime"))
from clientflow_runtime import native_rdp_input_challenge as q

SEED="a"*64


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
