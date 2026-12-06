"""Content-free server-owned operator shout lifecycle evidence.

No autonomous shout, browser PASS endpoint, or authority. A completed
overlay receipt is supporting evidence, not proof of underlying kiosk pixels.
"""
from datetime import datetime, timedelta, timezone
import uuid

from sqlmodel import select

from .clientflow_rd_qualification_binding import binding, require, utc
from .remote_desktop_session_models import RemoteDesktopSession, RemoteDesktopSessionEvent
from .remote_desktop_shout import valid_request_id

PROOF = "machine_observed_operator_shout_lifecycle_v1"
DENIED = (ValueError, RuntimeError, OSError, TypeError, KeyError, AttributeError)
MAX_EVENTS = 32


def context(session, client_id, *, runtime_commit, now):
    return binding(session, client_id, runtime_commit=runtime_commit, now=now,
                   capability=None)


def details(binding, request_id, duration, started, mapped):
    return {"binding": binding, "request_id": request_id, "duration": duration,
            "started_at": utc(started).isoformat(), "mapped_at": utc(mapped).isoformat(),
            "overlay_completed": True}


def verify(row, event, binding, *, now):
    value = event.details
    require(isinstance(value, dict) and set(value) == {
        "binding", "request_id", "duration", "started_at", "mapped_at", "overlay_completed"},
        "Unexpected shout evidence fields")
    duration, rid = value["duration"], value["request_id"]
    require(value["binding"] == binding and valid_request_id(rid)
            and type(duration) is int and 3 <= duration <= 30
            and value["overlay_completed"] is True
            and event.id == str(uuid.UUID(hex=rid)) and event.event_type == PROOF
            and event.remote_desktop_session_id == row.id
            and event.actor_user_id is None and event.credential_id is None
            and row.client_id == binding["client_id"]
            and row.requested_by_user_id is not None,
            "Shout evidence identity differs")
    started = utc(datetime.fromisoformat(value["started_at"]))
    mapped = utc(datetime.fromisoformat(value["mapped_at"]))
    completed = utc(event.created_at)
    installation = utc(datetime.fromisoformat(binding["installation_completed_at"]))
    require(installation <= started and utc(row.created_at) <= started <= mapped <= completed
            and mapped <= started + timedelta(seconds=10)
            and started + timedelta(seconds=duration) <= completed
            and completed <= mapped + timedelta(seconds=duration + 10)
            and completed <= utc(row.expires_at) and completed <= utc(now),
            "Shout evidence chronology differs")
    if row.disconnected_at is not None:
        require(completed <= utc(row.disconnected_at), "Shout completed after session close")
    return {"session_id": row.id, "deployment_id": binding["deployment_id"],
            "boot_id": binding["boot_id"], "runtime_commit": binding["runtime_commit"],
            "credential_id": binding["credential_id"], "duration": duration,
            "operator_overlay_lifecycle_observed": True,
            "physical_pixels_verified": False, "underlying_kiosk_content_verified": False,
            "browser_render_verified": False}


def record(session, sid, user_id, binding, *, request_id, duration, started, mapped, now):
    current = context(session, binding["client_id"], runtime_commit=binding["runtime_commit"], now=now)
    require(current == binding, "RD installation or credential changed")
    row = session.get(RemoteDesktopSession, sid)
    require(row is not None and row.requested_by_user_id == user_id
            and row.status in {"authorized", "connected"}, "Live operator session differs")
    event = RemoteDesktopSessionEvent(id=str(uuid.UUID(hex=request_id)),
        remote_desktop_session_id=sid, event_type=PROOF,
        created_at=utc(now).replace(tzinfo=None),
        details=details(binding, request_id, duration, started, mapped))
    require(session.get(RemoteDesktopSessionEvent, event.id) is None, "Duplicate shout receipt")
    verify(row, event, binding, now=now)
    session.add(event)


def observe(session, client_id, *, runtime_commit, now):
    current = context(session, client_id, runtime_commit=runtime_commit, now=now)
    if current is None:
        return None
    after = datetime.fromisoformat(current["installation_completed_at"]).replace(tzinfo=None)
    rows = session.exec(select(RemoteDesktopSession, RemoteDesktopSessionEvent)
        .join(RemoteDesktopSessionEvent, RemoteDesktopSessionEvent.remote_desktop_session_id == RemoteDesktopSession.id)
        .where(RemoteDesktopSession.client_id == client_id,
               RemoteDesktopSessionEvent.event_type == PROOF,
               RemoteDesktopSessionEvent.created_at >= after)
        .order_by(RemoteDesktopSessionEvent.created_at.desc(), RemoteDesktopSessionEvent.id.desc())
        .limit(MAX_EVENTS)).all()
    for row, event in rows:
        require(isinstance(event.details, dict), "Invalid server shout evidence")
        if event.details.get("binding") == current:
            return verify(row, event, current, now=now)
    return None
