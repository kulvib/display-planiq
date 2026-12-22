"""Shared exact closed-installation RD observation identity; no probe authority."""
from datetime import datetime, timezone
import re

from sqlmodel import select

from .clientflow_qualification_installation import resolve
from .remote_desktop_v2_models import (
    RemoteDesktopAgentStatus, RemoteDesktopClient, RemoteDesktopCredential,
)


def require(ok, message):
    if not ok:
        raise ValueError(message)


def utc(value):
    require(isinstance(value, datetime), "Missing RD observation time")
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def binding(session, client_id, *, runtime_commit, now, execution=False, capability, functional=False, observation=None):
    from scripts.clientflow_qualification_live_runtime import observe_live_runtime

    require(isinstance(runtime_commit, str) and re.fullmatch(r"[a-f0-9]{40}", runtime_commit),
            "Exact server commit required")
    status = session.exec(select(RemoteDesktopAgentStatus).where(
        RemoteDesktopAgentStatus.client_id == client_id)).one_or_none()
    if status is None or not isinstance(status.status_payload, dict):
        return None
    if capability is not None:
        value = status.status_payload.get(capability)
        if type(value) is not int or value != 1:
            return None
    if observation is None:
        latest, policy = resolve(session, client_id, execution=execution)
        # Historical/read-only observations retain their original exact cutoff.
        live = observe_live_runtime(session, client_id, policy, now,
            **({"execution_observation": True} if execution else {}))
    else:
        scope = dict(runtime_commit=runtime_commit, now=now, execution=execution)
        latest, policy = observation.installation(session, client_id, **scope)
        live = observation.live(session, client_id, **scope)
    require(live and live[0]["state"] == "PASS", "Current authenticated same-boot evidence missing")
    geometry = None
    if functional:
        if not all(live[i]["state"] == "PASS" for i in (0,1,2,5)):
            return None
        geometry = live[1].get("evidence", {}).get("physical_display_geometry")
        if geometry is None:
            return None
    boot = live[0]["evidence"]["boot_id"]
    client = session.get(RemoteDesktopClient, client_id)
    creds = session.exec(select(RemoteDesktopCredential).where(
        RemoteDesktopCredential.client_id == client_id, RemoteDesktopCredential.revoked_at.is_(None)
    ).limit(2)).all()
    require(client is not None and client.status == "approved" and len(creds) == 1,
            "Remote Desktop identity not approved")
    cred = creds[0]
    require(status.credential_id == cred.id and status.boot_id == boot
            and status.agent_version == policy.target["target_version"]
            and type(cred.token_version) is int, "Remote Desktop identity differs")
    return {**({"physical_display": geometry} if functional else {}),
            "schema_version": 1, "client_id": client_id, "deployment_id": latest.id,
            "release_id": policy.target["target_release_id"], "bundle_sha256": policy.target["bundle_sha256"],
            "runtime_commit": runtime_commit, "boot_id": boot, "credential_id": cred.id,
            "token_version": cred.token_version,
            "installation_completed_at": utc(latest.completed_at).isoformat()}


def _probe_lifecycles():
    # Lazy imports preserve the existing binding/qualification dependency direction.
    from . import clientflow_native_rdp_qualification as rdp
    from . import clientflow_visual_shout_qualification as shout
    return {rdp.FUNCTIONAL_REASON: (rdp.FUNCTIONAL_START, rdp.FUNCTIONAL_PROOF),
            shout.REASON: (shout.START, shout.PROOF),
            shout.LS_REASON: (shout.START, shout.PROOF)}


def close_unsuccessful_probe(session, sid, client_id, *, probe_reason, now,
                             expired_only=False):
    """Retire only an exact server-owned graphical order, never create proof.

    Use the same per-client transaction lock as reservation, transport and
    success. A completed proof is immutable; cooldown remains based on the
    original expires_at. Failure is session lifecycle, not physical cleanup.
    """
    import uuid
    from . import clientflow_managed_rollout as managed
    from .clientflow_file_qualification import events, server_event
    from .remote_desktop_session_models import RemoteDesktopSession, RemoteDesktopSessionEvent

    specs = _probe_lifecycles()
    require(probe_reason in specs, "Unsupported graphical probe lifecycle")
    managed.lock_system_client(session, client_id)
    row = session.get(RemoteDesktopSession, sid)
    require(row is not None and row.id == sid and row.client_id == client_id
            and row.requested_by_user_id is None and row.user_agent == probe_reason,
            "Graphical probe closure identity differs")
    if row.status not in {"authorized", "connected"}:
        return False
    stamp = utc(now).replace(tzinfo=None)
    require(utc(row.created_at) <= utc(now), "Graphical probe closure precedes order")
    expired = utc(row.expires_at) <= utc(now)
    if expired_only and not expired:
        return False
    start_kind, proof_kind = specs[probe_reason]
    starts = events(session, sid, start_kind)
    require(len(starts) == 1 and server_event(starts[0])
            and starts[0].remote_desktop_session_id == sid
            and starts[0].event_type == start_kind
            and utc(starts[0].created_at) == utc(row.created_at)
            and isinstance(starts[0].details, dict)
            and isinstance(starts[0].details.get("binding"), dict)
            and starts[0].details["binding"].get("client_id") == client_id
            and not events(session, sid, proof_kind),
            "Graphical probe closure journal differs")
    row.status = "expired" if expired else "failed"
    row.close_reason = "qualification_probe_expired" if expired else "qualification_probe_failed"
    row.disconnected_at = row.last_activity_at = stamp
    session.add(row)
    session.add(RemoteDesktopSessionEvent(id=str(uuid.uuid4()),
        remote_desktop_session_id=sid, event_type=row.status, created_at=stamp,
        details={"reason": row.close_reason, "final_status": row.status}))
    return True


def expire_graphical_probes(session, *, now):
    """Bounded restart-safe reconciliation, including clients now offline."""
    from .remote_desktop_session_models import RemoteDesktopSession
    stamp = utc(now).replace(tzinfo=None)
    rows = session.exec(select(RemoteDesktopSession.id, RemoteDesktopSession.client_id,
        RemoteDesktopSession.user_agent).where(
            RemoteDesktopSession.requested_by_user_id.is_(None),
            RemoteDesktopSession.user_agent.in_(tuple(_probe_lifecycles())),
            RemoteDesktopSession.status.in_(("authorized", "connected")),
            RemoteDesktopSession.expires_at <= stamp
        ).order_by(RemoteDesktopSession.expires_at, RemoteDesktopSession.id).limit(32)).all()
    # Deterministic lock order across clients; never sweep operator sessions.
    return sum(close_unsuccessful_probe(session, sid, cid, probe_reason=reason,
                    now=now, expired_only=True)
               for sid,cid,reason in sorted(rows, key=lambda row: (row[1], row[0])))
