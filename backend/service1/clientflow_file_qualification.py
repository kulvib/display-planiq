"""Authenticated, bounded Remote Desktop file-lane qualification.

The server generates random non-user bytes. Only the exact authenticated
file connection can return the private FileArea readback frames. The
database stores hashes, context and lifecycle, never test bytes, filenames
from users, or credentials. Read-only verification cannot create probes.
"""
from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import hashlib
import os
import re
import secrets
import uuid

from sqlmodel import select

from . import clientflow_managed_rollout as managed
from .remote_desktop_session_models import RemoteDesktopSession, RemoteDesktopSessionEvent
from .remote_desktop_v2_models import (
    RemoteDesktopAgentStatus, RemoteDesktopClient, RemoteDesktopCredential,
)

REQUEST = "machine_file_probe_v1"
RESULT = "machine_file_probe_result_v1"
ERROR = "machine_file_probe_error_v1"
CAPABILITY = "file_round_trip_probe"
REASON = "clientflow_machine_file_qualification_v1"
START = "machine_file_round_trip_started"
PROOF = "machine_file_round_trip_verified"
SIZE = 64
NAME = "challenge.bin"
PROBE_SECONDS = 40
MAX_ATTEMPTS = 3
RETRY_COOLDOWN_SECONDS = 300
DENIED = (ValueError, RuntimeError, OSError, TypeError, KeyError, AttributeError)


def require(ok, message):
    if not ok:
        raise ValueError(message)


def utc(value):
    require(isinstance(value, datetime), "Missing file observation timestamp")
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def digest(value):
    return hashlib.sha256(value).hexdigest()


class Challenge:
    def __init__(self):
        self.raw = secrets.token_bytes(SIZE)
        self.sha256 = digest(self.raw)

    def request(self, session_id):
        return {"type": REQUEST, "session_id": session_id,
                "size_bytes": SIZE, "sha256": self.sha256,
                "data": base64.b64encode(self.raw).decode("ascii")}

    def verify(self, message, session_id):
        require(isinstance(message, dict) and set(message) == {"type", "session_id", "frames", "cleanup"}
                and message["type"] == RESULT and message["session_id"] == session_id
                and message["cleanup"] is True and isinstance(message["frames"], list)
                and len(message["frames"]) == 3, "Machine file response differs")
        offer, chunk, complete = message["frames"]
        require(all(isinstance(frame, dict) for frame in (offer, chunk, complete)),
                "Invalid machine file frames")
        tid = offer.get("transfer_id")
        require(isinstance(tid, str) and re.fullmatch(r"[a-f0-9]{32}", tid),
                "Invalid machine file transfer identity")
        common = {"session_id": session_id, "transfer_id": tid}
        require(offer == {**common, "type": "file_download_offer", "path": NAME, "size_bytes": SIZE}
                and type(offer["size_bytes"]) is int
                and complete == {**common, "type": "file_download_complete",
                                 "size_bytes": SIZE, "sha256": self.sha256}
                and type(complete["size_bytes"]) is int,
                "File download offer or completion differs")
        require(set(chunk) == set(common) | {"type", "offset", "data", "encoding"}
                and all(chunk[k] == v for k, v in common.items())
                and chunk["type"] == "file_download_chunk" and chunk["encoding"] == "base64"
                and type(chunk["offset"]) is int and chunk["offset"] == 0
                and isinstance(chunk["data"], str) and len(chunk["data"]) == 88,
                "File download chunk differs")
        raw = base64.b64decode(chunk["data"], validate=True)
        require(len(raw) == SIZE and secrets.compare_digest(raw, self.raw)
                and digest(raw) == self.sha256, "Actual downloaded bytes differ")
        return {"challenge_sha256": self.sha256, "download_sha256": digest(raw),
                "size_bytes": SIZE, "private_cleanup_reported": True}


def binding(session, client_id, *, runtime_commit, now, execution=False):
    from . import clientflow_machine_install as machine
    from scripts.clientflow_qualification_live_runtime import observe_live_runtime

    require(isinstance(runtime_commit, str) and re.fullmatch(r"[a-f0-9]{40}", runtime_commit),
            "Exact server commit required")
    status = session.exec(select(RemoteDesktopAgentStatus).where(
        RemoteDesktopAgentStatus.client_id == client_id)).one_or_none()
    # Existing immutable client releases lack this capability. Do not send an
    # unknown message, manufacture PASS, or create a failed attempt on them.
    if status is None or not isinstance(status.status_payload, dict):
        return None
    capability = status.status_payload.get(CAPABILITY)
    if type(capability) is not int or capability != 1:
        return None
    latest = managed.latest_order(session, client_id)
    require(latest is not None and latest.state == "succeeded" and latest.completed_at is not None
            and latest.requested_by_user_id is None, "No completed machine installation")
    historical = managed.historical_order_policy(session, latest)
    policy = machine.policy_for_order(historical)
    require(policy == historical and policy.enabled is False, "Closed exact machine edge required")
    scope = machine._scope(policy, client_id)
    require(machine.fingerprint(managed.load_registry()) == scope["registry"],
            "Reviewed registry differs")
    if execution:
        machine.require_current_scope(policy)
    machine.bound_order(session, latest)
    managed.require_control_binding(session, policy)
    managed.require_transition_security(policy)
    managed.require_managed_interlocks()
    require(os.environ.get("CLIENTFLOW_QUALIFICATION_ENABLED", "0") == "0",
            "Historical fault authority must remain closed")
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


def events(session, sid, kind):
    return session.exec(select(RemoteDesktopSessionEvent).where(
        RemoteDesktopSessionEvent.remote_desktop_session_id == sid,
        RemoteDesktopSessionEvent.event_type == kind
    ).order_by(RemoteDesktopSessionEvent.created_at, RemoteDesktopSessionEvent.id).limit(3)).all()


def server_event(event):
    return event.actor_user_id is None and event.credential_id is None


def is_probe(row):
    return row is not None and row.requested_by_user_id is None and row.user_agent == REASON


def attempts(session, context):
    after = datetime.fromisoformat(context["installation_completed_at"]).replace(tzinfo=None)
    rows = session.exec(select(RemoteDesktopSession).where(
        RemoteDesktopSession.client_id == context["client_id"],
        RemoteDesktopSession.user_agent == REASON,
        RemoteDesktopSession.requested_by_user_id.is_(None),
        RemoteDesktopSession.created_at >= after
    ).order_by(RemoteDesktopSession.created_at.desc(), RemoteDesktopSession.id.desc()).limit(33)).all()
    require(len(rows) <= 32, "File qualification attempt inventory exceeded")
    for row in rows:
        starts = events(session, row.id, START)
        require(is_probe(row) and len(starts) == 1 and server_event(starts[0]),
                "Invalid machine file attempt")
        if starts[0].details.get("binding") == context:
            yield row, starts[0]


def may_attempt(session, context, *, now):
    candidates = list(attempts(session, context))
    require(len(candidates) <= MAX_ATTEMPTS, "Machine file attempt limit exceeded")
    for row, _ in candidates:
        if events(session, row.id, PROOF):
            return False
    if len(candidates) >= MAX_ATTEMPTS:
        return False
    return not candidates or utc(now) >= (
        utc(candidates[0][0].expires_at) + timedelta(seconds=RETRY_COOLDOWN_SECONDS))


def reserve(session, client_id, *, credential_id, token_version, runtime_commit, challenge, now):
    managed.lock_system_client(session, client_id)
    context = binding(session, client_id, runtime_commit=runtime_commit, now=now, execution=True)
    if context is None:
        return None
    require(context["credential_id"] == credential_id and context["token_version"] == token_version,
            "Connected file credential differs")
    managed.require_quiescent_release_authority(session, now=now)
    if not may_attempt(session, context, now=now):
        return None
    naive = utc(now).replace(tzinfo=None)
    if session.exec(select(RemoteDesktopSession.id).where(
        RemoteDesktopSession.client_id == client_id,
        RemoteDesktopSession.status.in_(("requested", "authorized", "connected")),
        RemoteDesktopSession.expires_at > naive).limit(1)).first() is not None:
        return None
    row = RemoteDesktopSession(id=str(uuid.uuid4()), client_id=client_id,
        requested_by_user_id=None, user_agent=REASON, created_at=naive,
        expires_at=naive + timedelta(seconds=PROBE_SECONDS), status="authorized")
    session.add(row)
    session.flush([row])
    session.add(RemoteDesktopSessionEvent(id=str(uuid.uuid4()), remote_desktop_session_id=row.id,
        event_type=START, created_at=naive,
        details={"binding": context, "challenge_sha256": challenge.sha256}))
    return challenge.request(row.id), context


def verify_proof(row, start, proof, context, *, now):
    result = proof.details
    require(is_probe(row) and row.client_id == context["client_id"] and row.status == "disconnected"
            and row.close_reason == REASON and server_event(start) and server_event(proof)
            and set(result) == {"binding", "challenge_sha256", "download_sha256", "size_bytes",
                                "private_cleanup_reported"}
            and result["binding"] == context and type(result["size_bytes"]) is int
            and result["size_bytes"] == SIZE and result["private_cleanup_reported"] is True
            and isinstance(result["challenge_sha256"], str)
            and re.fullmatch(r"[a-f0-9]{64}", result["challenge_sha256"])
            and result["download_sha256"] == result["challenge_sha256"]
            and start.details == {"binding": context, "challenge_sha256": result["challenge_sha256"]}
            and utc(row.created_at) <= utc(start.created_at) <= utc(row.disconnected_at)
            == utc(proof.created_at) <= utc(row.expires_at) and utc(proof.created_at) <= utc(now),
            "Machine file proof context or lifecycle differs")
    return {"file_session_id": row.id, "deployment_id": context["deployment_id"],
            "boot_id": context["boot_id"], "runtime_commit": context["runtime_commit"],
            "credential_id": context["credential_id"], "download_sha256": result["download_sha256"],
            "size_bytes": SIZE, "private_file_area_round_trip_verified": True,
            "browser_ui_verified": False, "kiosk_home_path_verified": False}


def record_success(session, sid, context, result, *, now):
    managed.lock_system_client(session, context["client_id"])
    current = binding(session, context["client_id"], runtime_commit=context["runtime_commit"],
                      now=now, execution=True)
    require(current == context, "Installation, boot or file credential changed")
    managed.require_quiescent_release_authority(session, now=now)
    row = session.get(RemoteDesktopSession, sid)
    starts = events(session, sid, START)
    require(is_probe(row) and row.status == "authorized" and len(starts) == 1
            and not events(session, sid, PROOF), "Missing or duplicate machine file challenge")
    candidates = list(attempts(session, context))
    require(0 < len(candidates) <= MAX_ATTEMPTS and candidates[0][0].id == sid
            and all(not events(session, prior.id, PROOF) for prior, _ in candidates[1:]),
            "Machine file attempt is superseded or already verified")
    stamp = utc(now).replace(tzinfo=None)
    row.status = "disconnected"
    row.disconnected_at = stamp
    row.last_activity_at = stamp
    row.close_reason = REASON
    proof = RemoteDesktopSessionEvent(id=str(uuid.uuid4()), remote_desktop_session_id=sid,
        event_type=PROOF, created_at=stamp, details={"binding": context, **result})
    verify_proof(row, starts[0], proof, context, now=now)
    session.add(row)
    session.add(proof)


def observe(session, client_id, *, runtime_commit, now):
    context = binding(session, client_id, runtime_commit=runtime_commit, now=now)
    if context is None:
        return None
    candidates = list(attempts(session, context))
    if not candidates:
        return None
    require(len(candidates) <= MAX_ATTEMPTS, "Machine file attempt limit exceeded")
    row, start = candidates[0]
    proofs = events(session, row.id, PROOF)
    for older, _ in candidates[1:]:
        require(not events(session, older.id, PROOF)
                and utc(older.expires_at) + timedelta(seconds=RETRY_COOLDOWN_SECONDS)
                    <= utc(row.created_at), "Ambiguous machine file retry history")
    if not proofs:
        return None
    require(len(proofs) == 1, "Duplicate machine file proof")
    return verify_proof(row, start, proofs[0], context, now=now)
