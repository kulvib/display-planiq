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


def binding(session, client_id, *, runtime_commit, now, execution=False, capability):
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
    latest, policy = resolve(session, client_id, execution=execution)
    live = observe_live_runtime(session, client_id, policy, now)
    require(live and live[0]["state"] == "PASS", "Current authenticated same-boot evidence missing")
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
    return {"schema_version": 1, "client_id": client_id, "deployment_id": latest.id,
            "release_id": policy.target["target_release_id"], "bundle_sha256": policy.target["bundle_sha256"],
            "runtime_commit": runtime_commit, "boot_id": boot, "credential_id": cred.id,
            "token_version": cred.token_version,
            "installation_completed_at": utc(latest.completed_at).isoformat()}
