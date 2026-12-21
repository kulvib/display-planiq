"""Session-bound, outbound-only GNOME RDP binary tunnel for the Viborg1 browser pilot.

The existing Remote Desktop browser websocket is the control-plane authority.
This route is a byte-preserving data plane: never decode, cache, log, reorder or
drop RDP packets. Each connection is bound to one active browser session,
one ClientFlow remote-desktop credential and one randomly generated generation.
No listening RDP port is opened on Render or on the ClientFlow agent.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import logging
import os
import re
import time
import uuid

from fastapi import APIRouter, WebSocket
from fastapi.websockets import WebSocketDisconnect
from sqlalchemy import text, update
from sqlalchemy.exc import DBAPIError, IntegrityError, OperationalError
from sqlmodel import Session

from ..db import engine
from .. import clientflow_native_rdp_qualification as qualification
from ..remote_desktop_v2 import (
    SESSION_SECONDS, authorize_native_rdp_client, native_rdp_pilot_admitted,
    native_rdp_transport_allowed, verify_remote_desktop_agent_token,
)
from ..remote_desktop_session_models import RemoteDesktopSession
from ..websocket_auth import authenticate_browser_websocket_with_context
from .remote_desktop_v2 import (
    BROWSERS,
    CONTROL_AGENTS,
    FUNCTIONAL_QUALIFICATION_JOBS,
    _extract_agent_bearer,
    _platform_client_accessible,
    _remote_desktop_browser_auth_state,
    _remote_desktop_agent_channel_valid,
    _send_agent,
    _send_browser,
    _ws_origin_allowed,
)

router = APIRouter(tags=["native-rdp-pilot"])
logger = logging.getLogger(__name__)

MAX_BINARY_PACKET = 64 * 1024
MAX_TUNNELS = 128
VIBORG1_PILOT_CLIENT_ID = 3  # Historical pilot identity, not the policy decision.
MAX_TUNNEL_LIFETIME = 60 * 60
CHECK_INTERVAL = 15.0
OPEN_TIMEOUT = 12.0
SEND_TIMEOUT = 8.0  # Bounded backpressure: close stalled tunnel, never retain GBs of RDP frames.
CLOSE_TIMEOUT = 3.0
# Retry only server-owned ordinary evidence in the same live relay. This is
# not a new physical qualification attempt, session, credential or grant.
MAX_ORDINARY_OBSERVATION_ATTEMPTS = 3
_TUNNELS: dict[str, "NativeRdpTunnel"] = {}
_CLIENT_TUNNELS: dict[int, str] = {}
_LOCK = asyncio.Lock()


@dataclass
class BinaryFlow:
    """Opaque frame/byte counters; never parse or retain RDP contents."""
    frames: int = 0
    bytes: int = 0
    first_at: float | None = None

    def record(self, length: int) -> None:
        if self.first_at is None:
            self.first_at = time.monotonic()
        self.frames += 1
        self.bytes += length


@dataclass
class NativeRdpTunnel:
    client_id: int
    session_id: str
    tunnel_id: str
    user_id: int | None
    browser: WebSocket
    created_at: float = field(default_factory=time.monotonic)
    agent: WebSocket | None = None
    ready: asyncio.Event = field(default_factory=asyncio.Event)
    closed: asyncio.Event = field(default_factory=asyncio.Event)
    to_browser: asyncio.Lock = field(default_factory=asyncio.Lock)
    to_agent: asyncio.Lock = field(default_factory=asyncio.Lock)
    # Keep the exact control-plane channel generation, not just its credential.
    control_channel: object | None = None
    agent_credential_id: str | None = None
    agent_token_version: int | None = None
    managed_request_id: str | None = None
    renewable: bool = False
    status_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    status_announced: bool = False
    browser_to_agent: BinaryFlow = field(default_factory=BinaryFlow)
    agent_to_browser: BinaryFlow = field(default_factory=BinaryFlow)
    observation_binding: dict | None = None
    observation_opened_at: datetime | None = None
    observation_attempted: bool = False
    observation_attempts: int = 0
    observation_recorded: bool = False
    observation_terminal: bool = False
    machine_job: object | None = None
    observation_lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def authorized_browser(self) -> bool:
        if self.machine_job is not None:
            job = self.machine_job
            return (self.user_id is None and not self.renewable
                    and job.session_id == self.session_id and job.client_id == self.client_id
                    and job.tunnel_id == self.tunnel_id and job.request_id == self.managed_request_id
                    and job.channel is self.control_channel and job.valid()
                    and authorize_native_rdp_client(self.client_id)
                    and native_rdp_transport_allowed(self.client_id, "browser", _binary_transport(self.browser)))
        active = BROWSERS.get(self.session_id)
        if active is None or active.client_id != self.client_id or active.user_id != self.user_id:
            return False
        current, state = _remote_desktop_browser_auth_state(active)
        if current is None or not current.is_superadmin or state != "ok":
            return False
        if not authorize_native_rdp_client(self.client_id):
            return False
        if not native_rdp_pilot_admitted(self.client_id) and (
            not self.managed_request_id
            or getattr(active, "native_rdp_managed_request_id", None) != self.managed_request_id
            or not getattr(active, "native_rdp_managed_ready", False)
            or getattr(active, "native_rdp_managed_channel", None) is not self.control_channel
            or CONTROL_AGENTS.get(self.client_id) is not self.control_channel
        ):
            return False
        return native_rdp_transport_allowed(self.client_id, "browser", _binary_transport(self.browser))

    def authorized_agent(self) -> bool:
        if self.agent is not None and not native_rdp_transport_allowed(self.client_id, "agent", _binary_transport(self.agent)):
            return False
        # On an established socket the short-lived handshake token may expire.
        # Recheck credential revocation and version, not its original JWT exp.
        # Reuse the existing agent-control-channel validator; never store JWTs
        # or query PostgreSQL for every binary RDP packet.
        control = CONTROL_AGENTS.get(self.client_id)
        if not control or control is not self.control_channel or not self.agent_credential_id:
            return False
        if (
            str(control.credential_id) != self.agent_credential_id
            or int(control.token_version) != self.agent_token_version
        ):
            return False
        try:
            return _remote_desktop_agent_channel_valid(control)
        except Exception:
            return False


def operator_checkpoint_identity(client_id, user_id, auth_binding, user_token_version):
    """Snapshot only the exact live ordinary relay on the owning event loop.

    No DB, IO, mutation, credential export or browser-originated identifiers.
    Call on both sides of the independent read-only DB observation.
    """
    tid = _CLIENT_TUNNELS.get(client_id)
    if tid is None:
        # A control-plane browser may be connected before its binary tunnel
        # opens. Never mistake that interval for an unused client.
        if any(active.client_id == client_id for active in BROWSERS.values()):
            raise ValueError("Native RD control session already exists")
        return None
    tunnel = _TUNNELS.get(tid)
    if tunnel is None or tunnel.client_id != client_id or tunnel.tunnel_id != tid:
        raise ValueError("Native relay identity differs")
    if tunnel.machine_job is not None or tunnel.user_id != user_id:
        raise ValueError("Native relay belongs to a different principal")
    active = BROWSERS.get(tunnel.session_id)
    if (active is None or active.client_id != client_id or active.user_id != user_id
            or active.auth_session_binding != auth_binding
            or active.user_token_version != user_token_version):
        raise ValueError("Native relay belongs to a different login")
    control = CONTROL_AGENTS.get(client_id)
    # Keep every original readiness predicate, but distinguish fixed internal
    # reasons so a generic checkpoint 409 can be diagnosed without identities.
    if tunnel.closed.is_set() or not tunnel.ready.is_set() or tunnel.agent is None:
        raise ValueError("Native relay sockets not ready")
    if (not tunnel.observation_attempted or not tunnel.browser_to_agent.frames
            or not tunnel.agent_to_browser.frames):
        raise ValueError("Native relay observation pending")
    if control is None or control is not tunnel.control_channel:
        raise ValueError("Native relay control channel differs")
    if (str(control.credential_id) != tunnel.agent_credential_id
            or control.token_version != tunnel.agent_token_version):
        raise ValueError("Native relay agent credential differs")
    if active.native_rdp_managed_request_id != tunnel.managed_request_id:
        raise ValueError("Native relay managed request differs")
    if not active.native_rdp_managed_ready or active.native_rdp_managed_channel is not control:
        raise ValueError("Native relay managed channel not ready")
    if active.native_idle is not None and active.native_idle.expired(time.monotonic()):
        raise ValueError("Native relay idle deadline expired")
    return (tunnel.session_id, tid, tunnel.agent_credential_id, tunnel.agent_token_version)


def _traffic_summary(tunnel: NativeRdpTunnel, phase: str) -> None:
    """Periodic bounded diagnostics; no tickets, secrets, packet content or IDs."""
    # Uvicorn configures uvicorn.error at INFO, while other module loggers may
    # inherit root WARNING. The latter silently hid the physical 63D-45 flow
    # counters even though the browser/agent WebSockets were accepted.
    # Preserve normal module logging when enabled (including pytest caplog),
    # otherwise route ONLY these content-blind summaries via uvicorn.error.
    flow_logger = logger if logger.isEnabledFor(logging.INFO) else logging.getLogger("uvicorn.error")
    flow_logger.info(
        "native_rdp_flow client_id=%d phase=%s elapsed_s=%d "
        "browser_to_agent_frames=%d browser_to_agent_bytes=%d "
        "agent_to_browser_frames=%d agent_to_browser_bytes=%d "
        "first_browser_byte_ms=%d first_agent_byte_ms=%d",
        tunnel.client_id, phase, int(time.monotonic() - tunnel.created_at),
        tunnel.browser_to_agent.frames, tunnel.browser_to_agent.bytes,
        tunnel.agent_to_browser.frames, tunnel.agent_to_browser.bytes,
        int((tunnel.browser_to_agent.first_at - tunnel.created_at) * 1000)
        if tunnel.browser_to_agent.first_at is not None else -1,
        int((tunnel.agent_to_browser.first_at - tunnel.created_at) * 1000)
        if tunnel.agent_to_browser.first_at is not None else -1,
    )


def _evidence_log(event, reason, *, level=logging.INFO):
    # Never export actor, credentials, raw binding, exception message,
    # transport identifiers or packet bytes. Preserve INFO visibility on Render.
    target = logger if logger.isEnabledFor(level) else logging.getLogger("uvicorn.error")
    target.log(level, "%s reason=%s", event, reason)


def _evidence_snapshot(db, *, read_only):
    if engine.dialect.name == "postgresql":
        mode = "READ ONLY" if read_only else "READ WRITE"
        db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ " + mode))
        db.execute(text("SET LOCAL statement_timeout = '5s'"))
        db.execute(text("SET LOCAL lock_timeout = '2s'"))
        # Explicitly pin the transaction snapshot BEFORE taking its observation
        # timestamp. An authenticated status report concurrent with thread
        # scheduling must not appear newer than the observation of that report.
        db.execute(text("SELECT pg_current_snapshot()")).scalar_one()
    return datetime.now(timezone.utc)


def _evidence_error(exc):
    # Known, content-free reason codes; never log str(exc) or a DB exception's
    # query/parameters. Only transient failures are eligible for another read.
    if isinstance(exc, ValueError):
        reasons = {
            "Current authenticated same-boot evidence missing": ("retry", "same_boot_pending"),
            "Native transport sampling delayed": ("retry", "snapshot_delayed"),
            "Native RD installation changed": ("denied", "installation_changed"),
            "Native operator session differs": ("denied", "session_changed"),
            "Duplicate tunnel receipt": ("denied", "duplicate_receipt"),
            "Unexpected native transport evidence": ("denied", "evidence_shape"),
            "Native transport identity differs": ("denied", "evidence_identity"),
            "Invalid forwarded binary counters": ("denied", "evidence_counters"),
            "Native transport chronology differs": ("denied", "evidence_chronology"),
            "Native transport after session close": ("denied", "session_closed"),
            "Remote Desktop identity differs": ("denied", "credential_binding"),
            "Remote Desktop identity not approved": ("denied", "credential_admission"),
        }
        return reasons.get(str(exc), ("denied", "validation_error"))
    if isinstance(exc, IntegrityError):
        return "denied", "database_integrity"
    if isinstance(exc, DBAPIError):
        code = getattr(exc.orig, "sqlstate", None) or getattr(exc.orig, "pgcode", None)
        if code in {"40001", "40P01", "55P03", "57014"}:
            return "retry", "database_concurrency"
        if getattr(exc, "connection_invalidated", False) or isinstance(exc, OperationalError):
            return "retry", "database_unavailable"
        return "denied", "database_error"
    return "denied", type(exc).__name__


def _qualification_context(client_id, channel):
    runtime = os.environ.get("RENDER_GIT_COMMIT", "")
    if not re.fullmatch(r"[a-f0-9]{40}", runtime):
        _evidence_log("native_rdp_evidence_unavailable", "runtime_commit", level=logging.WARNING)
        return None
    try:
        with Session(engine) as db:
            snapshot_at = _evidence_snapshot(db, read_only=True)
            value = qualification.context(db, client_id, runtime_commit=runtime, now=snapshot_at)
            if (value is not None and str(value["credential_id"]) == str(channel.credential_id)
                    and value["token_version"] == channel.token_version):
                return value
        _evidence_log("native_rdp_evidence_unavailable", "exact_binding_missing", level=logging.WARNING)
    except Exception as exc:
        _, reason = _evidence_error(exc)
        _evidence_log("native_rdp_evidence_unavailable", reason, level=logging.WARNING)
    return None


def _persist_transport(session_id, user_id, details, now):
    try:
        with Session(engine) as db:
            snapshot_at = _evidence_snapshot(db, read_only=False)
            qualification.record(db, session_id, user_id, details, now=now, context_now=snapshot_at)
            db.commit()
        _evidence_log("native_rdp_evidence_recorded", "committed")
        return "recorded"
    except Exception as exc:
        disposition, reason = _evidence_error(exc)
        _evidence_log("native_rdp_evidence_not_recorded", reason, level=logging.WARNING)
        return disposition


def _persist_machine_transport(job, details, now):
    with Session(engine) as db:
        qualification.record_functional_transport(db, job.session_id, job.bound, details,
            credential_id=job.channel.credential_id, token_version=job.channel.token_version, now=now)
        db.commit()


def _sample_machine_media(job, now):
    # Optional observation, in an independent read-only session. A denied
    # sample cannot interrupt the native data tunnel or invalidate RD proof.
    from .. import clientflow_qualification_media_overlap as overlap
    try:
        with Session(engine) as db:
            return overlap.sample(db, job.bound, now=now)
    except Exception as exc:
        logger.info("machine_native_rdp_media_sample_pending reason=%s", type(exc).__name__)
        return None


async def _bounded_machine_media_sample(job, now):
    try:
        return await asyncio.wait_for(asyncio.to_thread(_sample_machine_media, job, now), timeout=2.0)
    except asyncio.TimeoutError:
        return None


async def _observe_transport(tunnel):
    async with tunnel.observation_lock:
        await _observe_transport_locked(tunnel)


async def _observe_transport_locked(tunnel):
    machine = tunnel.machine_job is not None
    if (tunnel.observation_binding is None
            or tunnel.observation_opened_at is None or tunnel.closed.is_set()
            or tunnel.agent is None or not tunnel.ready.is_set()
            or not tunnel.managed_request_id
            or not tunnel.browser_to_agent.frames or not tunnel.agent_to_browser.frames
            or (machine and tunnel.observation_attempted)
            or (not machine and (tunnel.observation_recorded or tunnel.observation_terminal
                or tunnel.observation_attempts >= MAX_ORDINARY_OBSERVATION_ATTEMPTS))):
        return
    tunnel.observation_attempted = True
    if not machine:
        tunnel.observation_attempts += 1
    try:
        authorized = tunnel.authorized_browser() and tunnel.authorized_agent()
    except Exception as exc:
        if machine:
            raise
        disposition, reason = _evidence_error(exc)
        tunnel.observation_terminal = disposition != "retry"
        _evidence_log("native_rdp_evidence_authorization_error", reason, level=logging.WARNING)
        return
    if not authorized:
        if not machine:
            tunnel.observation_terminal = True
            _evidence_log("native_rdp_evidence_not_recorded", "authorization_denied", level=logging.WARNING)
        return
    data = {"binding": tunnel.observation_binding, "tunnel_id": tunnel.tunnel_id,
            "request_id": tunnel.managed_request_id, "opened_at": tunnel.observation_opened_at.isoformat(),
            "browser_transport": _binary_transport(tunnel.browser), "agent_transport": _binary_transport(tunnel.agent),
            "browser_frames": tunnel.browser_to_agent.frames, "browser_bytes": tunnel.browser_to_agent.bytes,
            "agent_frames": tunnel.agent_to_browser.frames, "agent_bytes": tunnel.agent_to_browser.bytes}
    if tunnel.machine_job is not None:
        job = tunnel.machine_job
        try:
            await asyncio.to_thread(_persist_machine_transport,job,data,datetime.now(timezone.utc))
        except Exception as exc:
            job.failed = True
            logger.info("machine_native_rdp_transport_denied reason=%s",type(exc).__name__)
            return
        job.transport_verified = True
        if not tunnel.closed.is_set():
            job.media_first = await _bounded_machine_media_sample(job, datetime.now(timezone.utc))
    else:
        disposition = await asyncio.to_thread(
            _persist_transport, tunnel.session_id, tunnel.user_id, data, datetime.now(timezone.utc))
        tunnel.observation_recorded = disposition == "recorded"
        tunnel.observation_terminal = disposition != "retry"
        if (disposition == "retry"
                and tunnel.observation_attempts >= MAX_ORDINARY_OBSERVATION_ATTEMPTS):
            tunnel.observation_terminal = True
            _evidence_log("native_rdp_evidence_not_recorded", "retry_budget_exhausted", level=logging.WARNING)


async def _watch_traffic(tunnel: NativeRdpTunnel) -> None:
    while not tunnel.closed.is_set():
        try:
            await asyncio.wait_for(tunnel.closed.wait(), timeout=10.0)
        except asyncio.TimeoutError:
            _traffic_summary(tunnel, "active")
            await _observe_transport(tunnel)
            if tunnel.renewable:
                if not await renew_managed_tunnel(tunnel):
                    await _cleanup(tunnel)
                    return


def renew_persisted_session(browser) -> bool:
    """Extend an existing, already-authorized managed session before expiry.

    No resurrection, no changes to login lifetime, no per-frame DB writes.
    Only the current managed tunnel calls this after both auth checks.
    """
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    if browser.expires_at <= now:
        return False
    # Renew near expiry only, including short configured session windows.
    window = min(120, max(20, SESSION_SECONDS // 3))
    if browser.expires_at > now + timedelta(seconds=window):
        return True
    expiry = now + timedelta(seconds=SESSION_SECONDS)
    with Session(engine) as db:
        result = db.execute(
            update(RemoteDesktopSession)
            .where(
                RemoteDesktopSession.id == browser.session_id,
                RemoteDesktopSession.client_id == browser.client_id,
                RemoteDesktopSession.requested_by_user_id == browser.user_id,
                RemoteDesktopSession.status.in_(("requested", "authorized", "connected")),
                RemoteDesktopSession.expires_at > now,
                RemoteDesktopSession.expires_at <= now + timedelta(seconds=window),
            )
            .values(expires_at=expiry)
        )
        if result.rowcount != 1:
            db.rollback()
            return False
        db.commit()
    browser.expires_at = expiry
    return True


async def renew_managed_tunnel(tunnel: NativeRdpTunnel) -> bool:
    # A renewal is authorized on the same server-side control generation.
    # No renewal is sent through the binary data stream or by the browser.
    active = BROWSERS.get(tunnel.session_id)
    control = CONTROL_AGENTS.get(tunnel.client_id)
    if (tunnel.closed.is_set() or not tunnel.ready.is_set() or not tunnel.renewable
            or not tunnel.managed_request_id or active is None
            or getattr(active, "native_rdp_managed_request_id", None) != tunnel.managed_request_id
            or not getattr(active, "native_rdp_managed_renewable", False)
            or not getattr(active, "native_rdp_managed_ready", False)
            or getattr(active, "native_rdp_managed_channel", None) is not control
            or control is not tunnel.control_channel
            or not tunnel.authorized_browser() or not tunnel.authorized_agent()):
        return False
    try:
        await asyncio.wait_for(_send_agent(control, {
            "type": "native_rdp_renew", "session_id": tunnel.session_id,
            "request_id": tunnel.managed_request_id, "tunnel_id": tunnel.tunnel_id,
        }), timeout=2)
        if (tunnel.closed.is_set() or BROWSERS.get(tunnel.session_id) is not active
                or CONTROL_AGENTS.get(tunnel.client_id) is not control
                or getattr(active, "native_rdp_managed_request_id", None) != tunnel.managed_request_id
                or not getattr(active, "native_rdp_managed_ready", False)):
            return False
        return renew_persisted_session(active)
    except (OSError, RuntimeError, asyncio.TimeoutError, WebSocketDisconnect):
        return False


async def _reject(ws: WebSocket, reason: str, code: int = 4403) -> None:
    try:
        await asyncio.wait_for(
            ws.close(code=code, reason=reason[:100]), timeout=CLOSE_TIMEOUT
        )
    except (asyncio.TimeoutError, RuntimeError, OSError, WebSocketDisconnect):
        pass


async def _pump(tunnel: NativeRdpTunnel, incoming: WebSocket, *, browser_side: bool) -> None:
    """Constant-task, byte-preserving RDP relay with periodic authorization.

    Keep the receive task alive across idle authorization checks, rather than
    cancelling and restarting it every 15 seconds or allocating two tasks and
    a gather per RDP frame. No RDP payload is inspected, buffered or dropped.
    """
    if not (tunnel.authorized_browser() and tunnel.authorized_agent()):
        return
    next_check = time.monotonic() + CHECK_INTERVAL
    receive_task: asyncio.Task | None = None
    closed_task = asyncio.create_task(tunnel.closed.wait())
    try:
        while not tunnel.closed.is_set():
            if not tunnel.renewable and time.monotonic() >= tunnel.created_at + MAX_TUNNEL_LIFETIME:
                return
            if receive_task is None:
                receive_task = asyncio.create_task(incoming.receive())
            done, _ = await asyncio.wait(
                (receive_task, closed_task),
                timeout=max(0.0, min(CHECK_INTERVAL, next_check - time.monotonic())),
                return_when=asyncio.FIRST_COMPLETED,
            )
            if closed_task in done or tunnel.closed.is_set():
                return
            if not tunnel.renewable and time.monotonic() >= tunnel.created_at + MAX_TUNNEL_LIFETIME:
                return
            if receive_task not in done:
                if not (tunnel.authorized_browser() and tunnel.authorized_agent()):
                    return
                next_check = time.monotonic() + CHECK_INTERVAL
                continue

            message = receive_task.result()
            receive_task = None
            if message.get("type") == "websocket.disconnect":
                return
            packet = message.get("bytes")
            if not isinstance(packet, bytes) or not (0 < len(packet) <= MAX_BINARY_PACKET):
                frame_class = (
                    "nonbinary" if not isinstance(packet, bytes)
                    else "empty" if not packet else "oversized"
                )
                logger.warning(
                    "native_rdp_invalid_frame client_id=%d direction=%s class=%s",
                    tunnel.client_id, "browser_to_agent" if browser_side else "agent_to_browser",
                    frame_class,
                )
                return
            # The generation check is in-memory; no per-frame database query.
            if (tunnel.control_channel is not None and
                    CONTROL_AGENTS.get(tunnel.client_id) is not tunnel.control_channel):
                return
            peer = tunnel.agent if browser_side else tunnel.browser
            if peer is None:
                return
            lock = tunnel.to_agent if browser_side else tunnel.to_browser
            async with lock:
                # asyncio.timeout avoids a separate wait_for task on every RDP
                # frame; stalled peers still fail closed after SEND_TIMEOUT.
                async with asyncio.timeout(SEND_TIMEOUT):
                    await peer.send_bytes(packet)
            flow = tunnel.browser_to_agent if browser_side else tunnel.agent_to_browser
            flow.record(len(packet))
            if time.monotonic() >= next_check:
                if not (tunnel.authorized_browser() and tunnel.authorized_agent()):
                    return
                next_check = time.monotonic() + CHECK_INTERVAL
    finally:
        tasks = [closed_task]
        if receive_task is not None:
            tasks.append(receive_task)
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def _binary_transport(peer: object) -> str:
    # Server-created HTTP adapter, never browser input or environment flags.
    return "https" if getattr(peer, "native_rdp_https_adapter", False) is True else "wss"


async def _publish_transport(tunnel: NativeRdpTunnel, *, ready: bool) -> None:
    """Best-effort UI-only status over the existing authorized control path."""
    if tunnel.machine_job is not None:
        return
    async with tunnel.status_lock:
        if ready:
            if tunnel.closed.is_set() or tunnel.agent is None or not tunnel.ready.is_set():
                return
            if tunnel.status_announced:
                return
            tunnel.status_announced = True
        elif not tunnel.status_announced:
            return
        else:
            tunnel.status_announced = False
        payload = {
            "type": "native_rdp_transport",
            "session_id": tunnel.session_id,
            "tunnel_id": tunnel.tunnel_id,
            "phase": "ready" if ready else "closed",
        }
        if ready:
            payload.update(browser=_binary_transport(tunnel.browser),
                           agent=_binary_transport(tunnel.agent))
        try:
            await asyncio.wait_for(
                _send_browser(tunnel.session_id, tunnel.client_id, payload),
                timeout=0.5,
            )
        except Exception:
            # Presentation cannot prevent RDP data transfer or cleanup.
            pass


async def _cleanup(tunnel: NativeRdpTunnel) -> None:
    if tunnel.closed.is_set():
        return
    # A short completed machine tunnel must not depend on a 10-second
    # sampling tick. Record only the independently forwarded counters.
    if tunnel.machine_job is not None:
        await _observe_transport(tunnel)
        if tunnel.closed.is_set():
            return
    closed_at = datetime.now(timezone.utc)
    tunnel.closed.set()
    _traffic_summary(tunnel, "closed")
    # Retain the one-client reservation until both close attempts complete.
    # Otherwise a new tunnel could overlap an old, still-closing generation.
    try:
        await _publish_transport(tunnel, ready=False)
        await asyncio.gather(*(
            _reject(socket, "RDP-session afsluttet", 1000)
            for socket in (tunnel.agent, tunnel.browser) if socket is not None
        ))
    finally:
        async with _LOCK:
            if _TUNNELS.get(tunnel.tunnel_id) is tunnel:
                _TUNNELS.pop(tunnel.tunnel_id, None)
            if _CLIENT_TUNNELS.get(tunnel.client_id) == tunnel.tunnel_id:
                _CLIENT_TUNNELS.pop(tunnel.client_id, None)
        if tunnel.machine_job is not None:
            job = tunnel.machine_job
            try:
                job.media_closed_at = closed_at
                if job.transport_verified and getattr(job, "media_first", None) is not None:
                    job.media_last = await _bounded_machine_media_sample(job, closed_at)
            finally:
                # The receipt window starts only after both close attempts and
                # removal of the exact relay from the in-memory registry.
                job.transport_retired_at=datetime.now(timezone.utc)
                job.transport_retired_mono=time.monotonic()
                job.transport_closed.set()


async def close_native_rdp_session(client_id: int, session_id: str) -> None:
    """Close only the matching generation on control-plane session teardown."""
    async with _LOCK:
        tunnel_id = _CLIENT_TUNNELS.get(client_id)
        tunnel = _TUNNELS.get(tunnel_id) if tunnel_id is not None else None
        if tunnel is None or tunnel.session_id != session_id:
            return
    await _cleanup(tunnel)


@router.websocket("/remote-desktop/browser/{client_id}/native-rdp/{session_id}/ws")
async def native_rdp_browser_ws(ws: WebSocket, client_id: int, session_id: str) -> None:
    if not native_rdp_transport_allowed(client_id, "browser", _binary_transport(ws)):
        await _reject(ws, "GNOME RDP-transport ikke godkendt", 4403)
        return
    if not _ws_origin_allowed(ws):
        await _reject(ws, "Ugyldig Origin")
        return
    try:
        with Session(engine) as db:
            user, protocol, binding = authenticate_browser_websocket_with_context(
                ws, client_id=client_id, capability="remote_desktop", session=db
            )
        active = BROWSERS.get(session_id)
        control = CONTROL_AGENTS.get(client_id)
        valid = bool(
            user is not None and user.id is not None
            and user.is_active and user.is_superadmin
            and active is not None
            and active.client_id == client_id
            and active.user_id == int(user.id)
            and active.user_token_version == int(user.token_version or 0)
            and active.auth_session_binding == binding
            and _platform_client_accessible(client_id, user)
            and control is not None
        )
        managed_request_id = getattr(active, "native_rdp_managed_request_id", None)
        if managed_request_id is not None:
            valid = valid and active.native_rdp_managed_ready and active.native_rdp_managed_channel is control
        if valid:
            current, state = _remote_desktop_browser_auth_state(active)
            valid = (current is not None and current.is_superadmin and state == "ok"
                     and authorize_native_rdp_client(client_id, force=True))
        if not native_rdp_pilot_admitted(client_id) and managed_request_id is None:
            valid = False
        if not valid:
            await _reject(ws, "RDP-session ikke godkendt")
            return
        try:
            uuid.UUID(session_id)
        except (TypeError, ValueError):
            await _reject(ws, "RDP-session-id ugyldigt", 4400)
            return

        tunnel = NativeRdpTunnel(
            client_id=client_id, session_id=session_id,
            tunnel_id=str(uuid.uuid4()), user_id=int(user.id), browser=ws,
            control_channel=control, managed_request_id=managed_request_id,
            renewable=bool(managed_request_id and getattr(active, "native_rdp_managed_renewable", False)),
        )
        async with _LOCK:
            denied = (
                len(_TUNNELS) >= MAX_TUNNELS or client_id in _CLIENT_TUNNELS
                or BROWSERS.get(session_id) is not active
                or CONTROL_AGENTS.get(client_id) is not control
            )
            if not denied:
                _TUNNELS[tunnel.tunnel_id] = tunnel
                _CLIENT_TUNNELS[client_id] = tunnel.tunnel_id
        if denied:
            await _reject(ws, "RDP-kanalen er allerede i brug eller sessionen er lukket", 4409)
            return

        monitor: asyncio.Task | None = None
        try:
            await ws.accept(subprotocol=protocol)
            if tunnel.closed.is_set() or not tunnel.authorized_browser():
                return
            if CONTROL_AGENTS.get(client_id) is not control:
                return
            if managed_request_id is not None:
                tunnel.observation_binding = await asyncio.to_thread(_qualification_context, client_id, control)
                tunnel.observation_opened_at = datetime.now(timezone.utc)
                if (tunnel.closed.is_set() or not tunnel.authorized_browser()
                        or CONTROL_AGENTS.get(client_id) is not control):
                    return
            await _send_agent(control, {
                "type": "native_rdp_open",
                "session_id": session_id,
                "tunnel_id": tunnel.tunnel_id,
                **({"managed_request_id": managed_request_id} if managed_request_id else {}),
            })
            await asyncio.wait_for(tunnel.ready.wait(), timeout=OPEN_TIMEOUT)
            if tunnel.agent is None or tunnel.closed.is_set():
                return
            await _publish_transport(tunnel, ready=True)
            if tunnel.closed.is_set():
                return
            monitor = asyncio.create_task(_watch_traffic(tunnel))
            await _pump(tunnel, ws, browser_side=True)
        except (asyncio.TimeoutError, WebSocketDisconnect, OSError, RuntimeError) as exc:
            logger.info("native_rdp_browser_closed client_id=%s reason=%s", client_id, type(exc).__name__)
        finally:
            if monitor is not None:
                monitor.cancel()
                await asyncio.gather(monitor, return_exceptions=True)
            await _cleanup(tunnel)
    except WebSocketDisconnect:
        return


@router.websocket("/remote-desktop-agent/clients/{client_id}/native-qualification/{session_id}/ws")
async def native_rdp_functional_browser_ws(ws: WebSocket, client_id: int, session_id: str) -> None:
    """Machine browser proxy, never a browser user or a generic RDP grant.

    Only the existing Remote Desktop credential and the one-time grant sent
    on its exact live control generation can claim the durable machine order.
    """
    if (ws.headers.get("origin") is not None
            or not native_rdp_transport_allowed(client_id,"browser",_binary_transport(ws))):
        await _reject(ws,"Machine qualification unavailable")
        return
    grant = ws.headers.get("x-clientflow-qualification","")
    try:
        with Session(engine) as db:
            credential = verify_remote_desktop_agent_token(db,_extract_agent_bearer(ws),client_id=client_id)
        job = FUNCTIONAL_QUALIFICATION_JOBS.get(session_id)
        if (job is None or job.client_id!=client_id
                or not job.matches_credential(credential.id,int(credential.token_version))
                or not job.matches_grant(grant) or not job.valid()
                or (job.assets is not None and not job.asset_delivered)):
            await _reject(ws,"Machine qualification denied")
            return
    except Exception:
        await _reject(ws,"Machine qualification denied",4401)
        return
    async with _LOCK:
        denied = (len(_TUNNELS)>=MAX_TUNNELS or client_id in _CLIENT_TUNNELS
                  or not job.matches_grant(grant) or not job.owned())
        if not denied:
            tunnel=NativeRdpTunnel(client_id=client_id,session_id=session_id,
                tunnel_id=str(uuid.uuid4()),user_id=None,browser=ws,control_channel=job.channel,
                managed_request_id=job.request_id, machine_job=job,
                observation_binding=job.bound,observation_opened_at=datetime.now(timezone.utc))
            job.grant_used=True
            job.tunnel_id=tunnel.tunnel_id
            _TUNNELS[tunnel.tunnel_id]=tunnel
            _CLIENT_TUNNELS[client_id]=tunnel.tunnel_id
    del grant
    if denied:
        await _reject(ws,"Machine qualification occupied",4409)
        return
    monitor=None
    try:
        await ws.accept()
        if not tunnel.authorized_browser() or tunnel.closed.is_set():
            return
        await _send_agent(job.channel,{"type":"native_rdp_functional_open",
            "session_id":session_id,"request_id":job.request_id,"tunnel_id":tunnel.tunnel_id})
        await asyncio.wait_for(tunnel.ready.wait(),timeout=OPEN_TIMEOUT)
        if tunnel.agent is None or tunnel.closed.is_set():
            return
        monitor=asyncio.create_task(_watch_traffic(tunnel))
        await _pump(tunnel,ws,browser_side=True)
    except (asyncio.TimeoutError,WebSocketDisconnect,OSError,RuntimeError) as exc:
        logger.info("machine_native_rdp_relay_closed client_id=%s reason=%s",client_id,type(exc).__name__)
    finally:
        if monitor is not None:
            monitor.cancel()
            await asyncio.gather(monitor,return_exceptions=True)
        await _cleanup(tunnel)


@router.websocket("/remote-desktop-agent/clients/{client_id}/native-rdp/{session_id}/{tunnel_id}/ws")
async def native_rdp_agent_ws(ws: WebSocket, client_id: int, session_id: str, tunnel_id: str) -> None:
    if not native_rdp_transport_allowed(client_id, "agent", _binary_transport(ws)):
        await _reject(ws, "GNOME RDP-transport ikke godkendt", 4403)
        return
    try:
        token = _extract_agent_bearer(ws)
        with Session(engine) as db:
            credential = verify_remote_desktop_agent_token(db, token, client_id=client_id)
    except Exception:
        await _reject(ws, "Ugyldig agentgodkendelse", 4401)
        return
    async with _LOCK:
        tunnel = _TUNNELS.get(tunnel_id)
        if (
            tunnel is None or tunnel.client_id != client_id or tunnel.session_id != session_id
            or tunnel.closed.is_set() or tunnel.agent is not None
            or not tunnel.authorized_browser()
        ):
            await _reject(ws, "RDP-tunnel er lukket eller tilhører en anden session")
            return
        control = CONTROL_AGENTS.get(client_id)
        if (
            control is None or control is not tunnel.control_channel
            or str(control.credential_id) != str(credential.id)
            or int(control.token_version) != int(credential.token_version)
        ):
            await _reject(ws, "Agent og kontrolkanal har forskellig identitet", 4401)
            return
        tunnel.agent = ws
        tunnel.agent_credential_id = str(credential.id)
        tunnel.agent_token_version = int(credential.token_version)

    try:
        await ws.accept()
        if tunnel.closed.is_set():
            return
        tunnel.ready.set()
        await _pump(tunnel, ws, browser_side=False)
    except (asyncio.TimeoutError, WebSocketDisconnect, OSError, RuntimeError) as exc:
        logger.info("native_rdp_agent_closed client_id=%s reason=%s", client_id, type(exc).__name__)
    finally:
        await _cleanup(tunnel)
