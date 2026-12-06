"""Server-owned standard PTY qualification; no user or root impersonation.

The exact reviewed target, deployment, boot, terminal credential and server
commit are bound to a single bounded attempt. Ordinary browser authorization
is unchanged. Only the authenticated socket may supply the actual response;
no endpoint accepts a qualification PASS from a client or browser.
"""
from __future__ import annotations

import base64
import binascii
from datetime import datetime, timedelta, timezone
import hashlib
import os
import re
import secrets
import uuid

from sqlmodel import select

from . import clientflow_managed_rollout as managed
from .terminal_v2 import _event, terminal_session_start_message
from .terminal_v2_models import (
    TerminalAgentStatus, TerminalClient, TerminalCredential, TerminalSession, TerminalSessionEvent,
)

REASON = "clientflow_machine_standard_pty_qualification_v1"
START = "machine_standard_pty_qualification_started"
PROOF = "machine_standard_pty_round_trip_verified"
MAX_OUTPUT = 8192
PROBE_SECONDS = 40
DENIED = (ValueError, RuntimeError, OSError)


def require(ok, message):
    if not ok:
        raise ValueError(message)


def utc(value):
    require(isinstance(value, datetime), "Missing observation time")
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def digest(value):
    return hashlib.sha256(value).hexdigest()


class Challenge:
    """Fixed read-only shell input, no request-derived command or arguments."""
    def __init__(self):
        nonce = secrets.token_hex(32)
        self.marker = ("CFQ:" + nonce).encode("ascii")
        # A terminal echo cannot contain the actual marker: the two halves
        # are separate quoted printf arguments, not a literal expected line.
        self.command = ("printf '\\nCFQ:%s%s\\n' '" + nonce[:32] + "' '" + nonce[32:]
                        + "'\n")
        self.output = bytearray()
        self.ready = False
        self.exited = False
        self.exit_requested = False

    @property
    def marker_sha256(self):
        return digest(self.marker)

    def accept_ready(self, message):
        require(not self.ready and not self.exited
                and message.get("privilege_level") == "standard", "Unexpected PTY ready")
        self.ready = True

    def accept_output(self, message):
        if not self.ready:
            return  # initial prompt is not response evidence
        require(not self.exited and message.get("encoding") == "base64"
                and isinstance(message.get("data"), str)
                and len(message["data"]) <= MAX_OUTPUT * 2, "Unexpected PTY output")
        try:
            data = base64.b64decode(message["data"], validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError("Invalid PTY output encoding") from exc
        require(len(self.output) + len(data) <= MAX_OUTPUT, "PTY output exceeded bound")
        self.output.extend(data)

    def request_exit(self):
        # Wait until actual output has arrived before asking the shell to
        # exit; the real broker may stop reading when its process exits.
        if self.exit_requested or not self.ready:
            return False
        lines = bytes(self.output).replace(b"\r\n", b"\n").split(b"\n")
        count = lines[1:-1].count(self.marker)
        require(count <= 1, "Duplicate PTY response")
        if count == 0:
            return False
        self.exit_requested = True
        return True

    def accept_exit(self, message):
        require(self.ready and self.exit_requested and not self.exited
                and type(message.get("exit_code")) is int
                and message["exit_code"] == 0, "PTY did not exit successfully")
        self.exited = True
        lines = bytes(self.output).replace(b"\r\n", b"\n").split(b"\n")
        # Require a full newline-terminated line, not a prefix or command echo.
        require(lines[1:-1].count(self.marker) == 1, "Exact PTY challenge response absent")
        return {"response_sha256": self.marker_sha256, "exit_code": 0}


def _bound_context(session, client_id, *, runtime_commit, now):
    """Derive exact read-only context and policy from authenticated state."""
    from . import clientflow_machine_install as machine
    from scripts.clientflow_qualification_live_runtime import observe_live_runtime

    require(re.fullmatch(r"[a-f0-9]{40}", runtime_commit) is not None, "Runtime commit missing")
    latest = managed.latest_order(session, client_id)
    require(latest is not None and latest.state == "succeeded" and latest.completed_at is not None
            and latest.requested_by_user_id is None, "No completed machine installation")
    historical = managed.historical_order_policy(session, latest)
    policy = machine.policy_for_order(historical)
    require(policy == historical and policy.enabled is False, "Closed exact machine edge required")
    # Immutable order and reviewed registry are still mandatory. The
    # process-local root startup receipt gates *writes*, not observation.
    scope = machine._scope(policy, client_id)
    require(machine.fingerprint(managed.load_registry()) == scope["registry"],
            "Current reviewed machine registry differs")
    machine.bound_order(session, latest)
    managed.require_control_binding(session, policy)
    managed.require_transition_security(policy)
    managed.require_managed_interlocks()
    require(os.environ.get("CLIENTFLOW_QUALIFICATION_ENABLED", "0") == "0",
            "Historical fault authority must remain closed")
    managed.require_physical_target(session, client_id, policy)
    live = observe_live_runtime(session, client_id, policy, now)
    require(bool(live) and live[0]["state"] == "PASS", "Current authenticated same-boot evidence missing")
    boot = live[0]["evidence"]["boot_id"]
    terminal = session.get(TerminalClient, client_id)
    status = session.exec(select(TerminalAgentStatus).where(
        TerminalAgentStatus.client_id == client_id)).one_or_none()
    credentials = session.exec(select(TerminalCredential).where(
        TerminalCredential.client_id == client_id, TerminalCredential.revoked_at.is_(None)
    ).limit(2)).all()
    require(terminal is not None and terminal.status == "approved" and status is not None
            and len(credentials) == 1, "Terminal domain not approved")
    credential = credentials[0]
    require(status.credential_id == credential.id and status.boot_id == boot
            and status.agent_version == policy.target["target_version"]
            and type(credential.token_version) is int, "Terminal identity differs")
    context = {"schema_version": 1, "client_id": client_id, "deployment_id": latest.id,
            "release_id": policy.target["target_release_id"],
            "bundle_sha256": policy.target["bundle_sha256"], "runtime_commit": runtime_commit,
            "boot_id": boot, "credential_id": credential.id, "token_version": credential.token_version,
            "installation_completed_at": utc(latest.completed_at).isoformat()}
    return context, policy


def binding(session, client_id, *, runtime_commit, now):
    """Read-only proof binding; never needs or mints execution authority."""
    context, _ = _bound_context(session, client_id, runtime_commit=runtime_commit, now=now)
    return context


def execution_binding(session, client_id, *, runtime_commit, now):
    """Only the live root-proven API runtime may reserve or record probes."""
    from . import clientflow_machine_install as machine
    context, policy = _bound_context(session, client_id, runtime_commit=runtime_commit, now=now)
    machine.require_current_scope(policy)
    return context


def attempts(session, context):
    after = datetime.fromisoformat(context["installation_completed_at"]).replace(tzinfo=None)
    rows = session.exec(select(TerminalSession).where(
        TerminalSession.client_id == context["client_id"], TerminalSession.reason == REASON,
        TerminalSession.created_at >= after
    ).order_by(TerminalSession.created_at.desc(), TerminalSession.id.desc()).limit(33)).all()
    require(len(rows) <= 32, "Terminal qualification attempt inventory exceeded")
    for row in rows:
        starts = events(session, row.id, START)
        require(len(starts) == 1 and server_event(starts[0]), "Invalid machine terminal attempt")
        if starts[0].details.get("binding") == context:
            yield row, starts[0]


def events(session, session_id, event_type):
    return session.exec(select(TerminalSessionEvent).where(
        TerminalSessionEvent.terminal_session_id == session_id,
        TerminalSessionEvent.event_type == event_type
    ).order_by(TerminalSessionEvent.created_at, TerminalSessionEvent.id).limit(3)).all()


def server_event(event):
    return event.actor_user_id is None and event.credential_id is None


def reserve(session, client_id, *, credential_id, token_version, runtime_commit, challenge, now):
    context = execution_binding(session, client_id, runtime_commit=runtime_commit, now=now)
    require(context["credential_id"] == credential_id and context["token_version"] == token_version,
            "Connected terminal credential differs")
    managed.require_quiescent_release_authority(session, now=now)
    # No automatic retries of a committed attempt, including lost responses.
    if list(attempts(session, context)):
        return None
    naive = utc(now).replace(tzinfo=None)
    if session.exec(select(TerminalSession.id).where(
        TerminalSession.client_id == client_id,
        TerminalSession.status.in_(("requested", "authorized", "connected")),
        TerminalSession.expires_at > naive).limit(1)).first() is not None:
        return None
    row = TerminalSession(id=str(uuid.uuid4()), client_id=client_id,
        requested_by_user_id=None, privilege_level="standard", reason=REASON,
        created_at=naive, authorized_at=naive, expires_at=naive + timedelta(seconds=PROBE_SECONDS),
        status="authorized")
    session.add(row)
    session.flush([row])
    _event(session, terminal_session_id=row.id, event_type=START,
           details={"binding": context, "challenge_sha256": challenge.marker_sha256})
    return terminal_session_start_message(row), context


def verify_event_chain(session, row, start, context, result, *, now):
    require(row.client_id == context["client_id"] and row.reason == REASON
            and row.requested_by_user_id is None and row.privilege_level == "standard"
            and row.status == "disconnected" and type(row.exit_code) is int and row.exit_code == 0
            and row.connected_at is not None and row.disconnected_at is not None
            and server_event(start) and start.details == {
                "binding": context, "challenge_sha256": result["response_sha256"]}
            and re.fullmatch(r"[a-f0-9]{64}", result["response_sha256"])
            and result["exit_code"] == 0, "Machine terminal result differs")
    started, exited = events(session, row.id, "pty_started"), events(session, row.id, "pty_exited")
    require(len(started) == len(exited) == 1
            and all(event.actor_user_id is None and event.credential_id == context["credential_id"]
                    for event in (started[0], exited[0]))
            and exited[0].details.get("exit_code") == 0
            and utc(row.created_at) <= utc(start.created_at) <= utc(started[0].created_at)
            <= utc(exited[0].created_at) <= utc(row.expires_at)
            and utc(exited[0].created_at) <= utc(now)
            and utc(row.connected_at) <= utc(row.disconnected_at) <= utc(row.expires_at),
            "Authenticated PTY lifecycle differs")


def record_success(session, session_id, context, result, *, now):
    current = execution_binding(session, context["client_id"], runtime_commit=context["runtime_commit"], now=now)
    require(current == context, "Installation, boot or credential changed during PTY probe")
    managed.require_quiescent_release_authority(session, now=now)
    row = session.get(TerminalSession, session_id)
    starts = events(session, session_id, START)
    require(row is not None and len(starts) == 1 and not events(session, session_id, PROOF),
            "Missing or duplicate machine terminal challenge")
    verify_event_chain(session, row, starts[0], context, result, now=now)
    require(utc(now) <= utc(row.expires_at), "PTY qualification expired")
    _event(session, terminal_session_id=session_id, event_type=PROOF,
           details={"binding": context, **result})


def observe(session, client_id, *, runtime_commit, now):
    context = binding(session, client_id, runtime_commit=runtime_commit, now=now)
    candidates = list(attempts(session, context))
    if not candidates:
        return None
    require(len(candidates) == 1, "Ambiguous machine terminal attempt")
    row, start = candidates[0]
    proofs = events(session, row.id, PROOF)
    if not proofs:
        return None
    require(len(proofs) == 1 and server_event(proofs[0]), "Untrusted terminal proof")
    proof = proofs[0]
    result = {"response_sha256": proof.details["response_sha256"], "exit_code": proof.details["exit_code"]}
    require(proof.details == {"binding": context, **result}
            and utc(row.disconnected_at) <= utc(proof.created_at) <= utc(row.expires_at),
            "Terminal proof context or chronology differs")
    verify_event_chain(session, row, start, context, result, now=now)
    return {"terminal_session_id": row.id, "credential_id": context["credential_id"],
            "boot_id": context["boot_id"], "deployment_id": context["deployment_id"],
            "runtime_commit": runtime_commit, "response_sha256": result["response_sha256"],
            "standard_pty_round_trip_verified": True, "browser_ui_verified": False,
            "root_terminal_verified": False}
