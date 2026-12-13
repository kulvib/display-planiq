from copy import deepcopy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import uuid

import pytest

from service1 import clientflow_coordinated_viewer as lane
from service1 import livestream_v2 as media

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)
SID = str(uuid.uuid4())
ROOT = "cf-viewer-v3-"+"a"*32+"-"+"a"*32
CHILD = "cf-viewer-v3-"+"a"*32+"-"+"b"*32
RESTART = "cf-viewer-v3-"+"c"*32+"-"+"c"*32
BINDING = {"rd": {"client_id": 3}, "livestream": {"client_id": 3},
           "tunnel_id": str(uuid.uuid4()), "deadline": (NOW+timedelta(seconds=360)).isoformat()}


def at(seconds):
    return NOW+timedelta(seconds=seconds)


def viewer(identity=ROOT, source="desktop_visible:1", ended=None, reason=None, created=0, seen=0):
    return SimpleNamespace(viewer_id=identity, source=source, created_at=at(created),
        last_seen_at=at(seen), ended_at=at(ended) if ended is not None else None, end_reason=reason)


def test_machine_identity_never_impersonates_an_ordinary_actor():
    assert lane.principal_key(SID) == "machine_coordinated:"+SID
    assert lane.admit_identity([], ROOT, "desktop_visible:1", now=NOW) is None
    for identity, source in ((CHILD,"desktop_visible:1"), (ROOT,"desktop_hidden:1"),
                             ("arbitrary","desktop_visible:1"), (ROOT,"client_details_livestream")):
        with pytest.raises(ValueError):
            lane.admit_identity([], identity, source, now=NOW)


def test_warm_hidden_resume_and_absolute_restart_are_bounded():
    root = viewer(source="desktop_hidden:2", seen=10)
    assert lane.admit_identity([root], ROOT, "desktop_visible:3", now=at(37)) is root
    with pytest.raises(ValueError):
        lane.admit_identity([root], ROOT, "desktop_visible:1", now=at(37))
    with pytest.raises(ValueError):
        lane.require_retirement([root], ROOT, "desktop_hidden_timeout", now=at(36))
    assert lane.require_retirement([root], ROOT, "desktop_hidden_timeout", now=at(40)) is root
    with pytest.raises(ValueError):
        lane.admit_identity([root], CHILD, "desktop_visible:3", now=at(40))
    root.ended_at, root.end_reason = at(40), "desktop_hidden_timeout"
    assert lane.admit_identity([root], CHILD, "desktop_visible:3", now=at(41)) is None
    with pytest.raises(ValueError):
        lane.admit_identity([root], RESTART, "desktop_visible:3", now=at(41))
    child = viewer(CHILD,"desktop_visible:3",created=41,seen=41)
    with pytest.raises(ValueError):
        lane.require_retirement([root,child], CHILD, "desktop_absolute_timeout", now=at(176))
    assert lane.require_retirement([root,child], CHILD, "desktop_absolute_timeout", now=at(180)) is child
    child.ended_at, child.end_reason = at(180), "desktop_timeout"
    assert lane.admit_identity([root,child], RESTART, "desktop_visible:4", now=at(181)) is None
    with pytest.raises(ValueError):
        lane.admit_identity([root,child,viewer(RESTART,ended=200,reason="leave")],
            "cf-viewer-v3-"+"d"*32+"-"+"d"*32,"desktop_visible:5",now=at(201))


def trace():
    def event(kind, seconds, details):
        return SimpleNamespace(event_type=kind, remote_desktop_session_id=SID,
            actor_user_id=None, credential_id=None, created_at=at(seconds), details=details)
    rows=[event(lane.START,0,{"index":0,"binding":BINDING})]
    for seconds,identity,operation,source in (
        (1,ROOT,"heartbeat","desktop_visible:1"),
        (20,ROOT,"heartbeat","desktop_hidden:2"),
        (47,ROOT,"heartbeat","desktop_visible:3"),
        (50,ROOT,"heartbeat","desktop_hidden:4"),
        (80,ROOT,"leave","desktop_hidden_timeout"),
        (82,CHILD,"heartbeat","desktop_visible:5"),
        (181,CHILD,"leave","desktop_absolute_timeout"),
        (182,RESTART,"heartbeat","desktop_visible:6"),
        (195,RESTART,"leave","qualification_closed"),
    ):
        rows.append(event(lane.TRANSITION,seconds,{"index":len(rows),"viewer_id":identity,
            "operation":operation,"source":source,"generation_id":None}))
    rows.append(event(lane.CLOSE,196,{"index":len(rows),"binding":BINDING}))
    return deepcopy(rows)


def test_server_viewer_trace_is_not_browser_or_physical_proof():
    value=lane.verify_trace(trace(),sid=SID,binding=BINDING,now=at(200))
    assert value["server_viewer_lifecycle_reverified"] is True
    assert value["browser_playback_verified"] is value["tab_visibility_verified"] is False
    assert value["physical_qualification"] is value["promotion_authorized"] is False


@pytest.mark.parametrize("damage", ["warm_replaced","short_too_long","hidden_too_short",
    "early_absolute","foreign_root","forged_actor","wrong_tunnel","no_close","reordered"])
def test_invalid_server_viewer_trace_cannot_be_admitted(damage):
    rows=trace()
    if damage=="warm_replaced": rows[3].details["viewer_id"]=CHILD
    if damage=="short_too_long":
        rows[3].created_at=at(54)
        rows[4].created_at=at(55)
        rows[5].created_at=at(85)
        rows[6].created_at=at(87)
    if damage=="hidden_too_short": rows[5].created_at=at(70)
    if damage=="early_absolute": rows[7].created_at=at(170)
    if damage=="foreign_root": rows[6].details["viewer_id"]=RESTART
    if damage=="forged_actor": rows[1].actor_user_id=7
    if damage=="wrong_tunnel": rows[0].details["binding"]={**BINDING,"tunnel_id":str(uuid.uuid4())}
    if damage=="no_close": rows.pop()
    if damage=="reordered": rows[2],rows[3]=rows[3],rows[2]
    with pytest.raises(ValueError):
        lane.verify_trace(rows,sid=SID,binding=BINDING,now=at(200))


def test_lane_uses_the_production_desktop_timeout_constants():
    assert media.DESKTOP_VIEW_SECONDS == 180
    assert media.DESKTOP_HIDDEN_SECONDS == 30
    assert lane.MAX_LEASES == 3 and lane.MAX_ROOTS == 2
