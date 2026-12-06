"""Server-owned content-free native RDP transport observation.

The two authorized encrypted relay directions are not a login, input,
or rendered-pixel proof. Never decode or retain the binary stream.
"""
from datetime import datetime
import uuid

from sqlmodel import select

from .clientflow_rd_qualification_binding import binding, require, utc
from .remote_desktop_session_models import RemoteDesktopSession, RemoteDesktopSessionEvent

PROOF = "machine_observed_native_rdp_transport_v1"
DENIED = (ValueError, RuntimeError, OSError, TypeError, KeyError, AttributeError)
MAX_EVENTS = 32


def context(session, client_id, *, runtime_commit, now):
    return binding(session, client_id, runtime_commit=runtime_commit, now=now, capability=None)


def _uuid(value):
    return isinstance(value, str) and str(uuid.UUID(value)) == value


def verify(row, event, current, *, now):
    data = event.details
    require(isinstance(data, dict) and set(data) == {
        "binding", "tunnel_id", "request_id", "opened_at", "browser_transport",
        "agent_transport", "browser_frames", "agent_frames", "browser_bytes", "agent_bytes"},
        "Unexpected native transport evidence")
    require(data["binding"] == current and _uuid(data["tunnel_id"]) and _uuid(data["request_id"])
            and event.id == data["tunnel_id"] and event.event_type == PROOF
            and event.remote_desktop_session_id == row.id
            and event.actor_user_id is None and event.credential_id is None
            and row.client_id == current["client_id"] and row.requested_by_user_id is not None,
            "Native transport identity differs")
    for direction in ("browser", "agent"):
        frames, size = data[direction + "_frames"], data[direction + "_bytes"]
        require(data[direction + "_transport"] in {"wss", "https"}
                and type(frames) is int and type(size) is int
                and 0 < frames <= size <= frames * 65536,
                "Invalid forwarded binary counters")
    opened = utc(datetime.fromisoformat(data["opened_at"]))
    completed = utc(event.created_at)
    installation = utc(datetime.fromisoformat(current["installation_completed_at"]))
    require(installation <= opened and utc(row.created_at) <= opened <= completed
            and completed <= utc(row.expires_at) and completed <= utc(now),
            "Native transport chronology differs")
    if row.disconnected_at is not None:
        require(completed <= utc(row.disconnected_at), "Native transport after session close")
    return {"session_id": row.id, "deployment_id": current["deployment_id"],
            "boot_id": current["boot_id"], "runtime_commit": current["runtime_commit"],
            "credential_id": current["credential_id"], "encrypted_bidirectional_transport_observed": True,
            "browser_transport": data["browser_transport"], "agent_transport": data["agent_transport"],
            "rdp_login_verified": False, "input_verified": False, "browser_pixels_verified": False}


def record(session, sid, user_id, data, *, now):
    current = context(session, data["binding"]["client_id"],
                      runtime_commit=data["binding"]["runtime_commit"], now=now)
    require(current is not None and current == data["binding"], "Native RD installation changed")
    row = session.get(RemoteDesktopSession, sid)
    require(row is not None and row.requested_by_user_id == user_id
            and row.status in {"authorized", "connected"}, "Native operator session differs")
    receipt = RemoteDesktopSessionEvent(id=data["tunnel_id"], remote_desktop_session_id=sid,
        event_type=PROOF, created_at=utc(now).replace(tzinfo=None), details=data)
    require(session.get(RemoteDesktopSessionEvent, receipt.id) is None, "Duplicate tunnel receipt")
    verify(row, receipt, current, now=now)
    session.add(receipt)


def observe(session, client_id, *, runtime_commit, now):
    current = context(session, client_id, runtime_commit=runtime_commit, now=now)
    if current is None:
        return None
    after = datetime.fromisoformat(current["installation_completed_at"]).replace(tzinfo=None)
    rows = session.exec(select(RemoteDesktopSession, RemoteDesktopSessionEvent)
        .join(RemoteDesktopSessionEvent, RemoteDesktopSessionEvent.remote_desktop_session_id == RemoteDesktopSession.id)
        .where(RemoteDesktopSession.client_id == client_id, RemoteDesktopSessionEvent.event_type == PROOF,
               RemoteDesktopSessionEvent.created_at >= after)
        .order_by(RemoteDesktopSessionEvent.created_at.desc(), RemoteDesktopSessionEvent.id.desc())
        .limit(MAX_EVENTS)).all()
    for row, receipt in rows:
        require(isinstance(receipt.details, dict), "Invalid server native transport evidence")
        if receipt.details.get("binding") == current:
            return verify(row, receipt, current, now=now)
    return None
