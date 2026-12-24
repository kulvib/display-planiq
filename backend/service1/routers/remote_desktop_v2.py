"""Remote Desktop v2 broker for the isolated seq-1200 agent contract.

Browser-facing routes intentionally retain the existing frontend contract.
Agent-facing authentication, status, control and file channels are owned by the
Remote Desktop domain and do not use the shared client-token verifier.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import logging
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import time
from typing import Any, Optional
import uuid

from fastapi import APIRouter, File, Form, HTTPException, Request, Response, UploadFile, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field
from sqlmodel import Session, select
from ..blocking_transaction import run_blocking_transaction
from starlette.background import BackgroundTask
from starlette.responses import FileResponse

from ..auth import get_access_token_session_binding, validate_browser_auth_session_binding, verify_ws_token
from ..client_activity import end_activity_lease, maintain_activity_lease
from ..db import engine
from .. import clientflow_file_qualification as file_qualification
from .. import clientflow_shout_qualification as shout_qualification
from .. import clientflow_visual_shout_qualification as visual_qualification
from .. import clientflow_native_rdp_qualification as functional_qualification
from ..db_hotpath_telemetry import instrument_websocket_recheck
from ..models import Client, User
from ..http_ws_relay import close_relay, create_relay, get_relay, require_relay_scope
from ..remote_desktop_v2 import (
    authorize_remote_desktop_session,
    authorize_native_rdp_client,
    native_rdp_pilot_admitted,
    bearer_token,
    close_remote_desktop_session,
    record_remote_desktop_event,
    update_remote_desktop_agent_status,
    verify_remote_desktop_agent_token,
)
from ..remote_desktop_v2_models import RemoteDesktopAgentStatus, RemoteDesktopClient, RemoteDesktopCredential
from ..remote_desktop_session_models import RemoteDesktopSession, RemoteDesktopSessionEvent
from ..remote_desktop_shout import ShoutRequest, valid_request_id
from ..websocket_auth import authenticate_browser_websocket_with_context
from ..websocket_protocol import ProtocolError, decode_json_message

router = APIRouter(tags=["remote-desktop-v2"])
logger = logging.getLogger(__name__)

MAX_BROWSER_MESSAGE_CHARS = 2_100_000
MAX_AGENT_CONTROL_CHARS = 20_000_000
MAX_AGENT_FILE_CHARS = 4_500_000
MAX_TRANSFER_BYTES = min(
    max(1, int(os.getenv("CLIENTFLOW_REMOTE_DESKTOP_MAX_TRANSFER_BYTES", str(100 * 1024 * 1024)))),
    100 * 1024 * 1024,
)
TRANSFER_TTL_SECONDS = min(
    max(60, int(os.getenv("CLIENTFLOW_REMOTE_DESKTOP_TRANSFER_TTL_SECONDS", str(30 * 60)))),
    4 * 3600,
)
TRANSFER_DIR = Path(os.getenv("CLIENTFLOW_REMOTE_DESKTOP_TRANSFER_DIR", "/tmp/clientflow_remote_desktop_transfers_v2"))
REMOTE_DESKTOP_BROWSER_AUTH_RECHECK_SECONDS = 15.0
REMOTE_DESKTOP_AGENT_AUTH_RECHECK_SECONDS = 15.0
UPLOAD_CHUNK_BYTES = 512 * 1024
ALLOWED_WS_ORIGINS = [
    item.strip().rstrip("/")
    for item in (os.getenv("CORS_ALLOW_ORIGINS") or os.getenv("FRONTEND_URL") or "").split(",")
    if item.strip()
]
IS_PRODUCTION = os.getenv("ENVIRONMENT", "production") == "production"
_SAFE_NAME = re.compile(r"^[^/\\\x00-\x1f\x7f]{1,255}$")
REMOTE_DESKTOP_HOME_PATH = "/home/clientflow-kiosk"

BROWSER_MESSAGE_TYPES = {
    "native_rdp_autologin_request", "native_rdp_autologin_cancel", "native_rdp_user_activity",
    "start_stream", "stop_stream", "mouse", "key", "text", "shout",
    "request_frame", "file_list_request", "file_download_request",
    "file_multi_download_request", "file_delete_request",
    "file_rename_request", "file_mkdir_request", "file_move_request",
}


@dataclass
class AgentChannel:
    client_id: int
    credential_id: str
    token_version: int
    websocket: Any
    connected_at: float = field(default_factory=time.time)
    send_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    # Only acknowledged sessions may use a newly registered input socket.
    ready_sessions: set[str] = field(default_factory=set)


NATIVE_IDLE_SECONDS = 600
NATIVE_IDLE_WARNING_SECONDS = 60
NATIVE_IDLE_CLOSE_CODE = 4408


@dataclass
class NativeIdle:
    request_id: str
    deadline: float
    warned: bool = False

    def expired(self, now: float) -> bool:
        return now >= self.deadline

    def touch(self, request_id: str, now: float) -> bool:
        if request_id != self.request_id or self.expired(now):
            return False
        self.deadline = now + NATIVE_IDLE_SECONDS
        self.warned = False
        return True

    def next_check(self) -> float:
        return self.deadline if self.warned else self.deadline - NATIVE_IDLE_WARNING_SECONDS


@dataclass
class BrowserSession:
    session_id: str
    client_id: int
    websocket: Any
    user_id: int
    username: str
    user_token_version: int
    auth_session_binding: str
    expires_at: datetime
    connected_at: float = field(default_factory=time.time)
    screen_width: Optional[int] = None
    screen_height: Optional[int] = None
    geometry_fallback_attempted: bool = False
    shout_protocol_channel: AgentChannel | None = None
    shout_pending: ShoutRequest | None = None
    shout_lifecycle: tuple[ShoutRequest, float] | None = None
    shout_evidence: tuple[ShoutRequest, dict, datetime, datetime | None] | None = None
    # 63D-49 one-shot bootstrap challenge, never a password, private key,
    # TLS certificate or a persisted credential.
    native_rdp_autologin_pending: Optional[str] = None
    native_rdp_autologin_expires_at: float = 0.0
    native_rdp_managed_request_id: Optional[str] = None
    native_rdp_managed_channel: Any = None
    native_rdp_managed_ready: bool = False
    native_rdp_managed_renewable: bool = False
    native_idle: NativeIdle | None = None
    # One most-recent waiting video frame, not an unbounded outgoing JPEG FIFO.
    # Control and file events retain FIFO semantics and the same authentication.
    pending_frame: Optional[dict[str, Any]] = None
    frame_sender: Optional[asyncio.Task[None]] = None
    send_lock: asyncio.Lock = field(default_factory=asyncio.Lock)


@dataclass
class DownloadTransfer:
    transfer_id: str
    client_id: int
    session_id: str
    filename: str
    path: Path
    size_bytes: int
    sha256: str
    owner_user_id: int
    created_at: float = field(default_factory=time.time)


@dataclass
class DownloadState:
    transfer_id: str
    client_id: int
    session_id: str
    path: Path
    relative_path: str = ""
    filename: str = "download.bin"
    expected_size: Optional[int] = None
    received: int = 0
    digest: Any = field(default_factory=hashlib.sha256)


@dataclass
class OperationExpectation:
    frontend_type: str
    batch_id: Optional[str] = None
    show_hidden: bool = False


@dataclass
class OperationBatch:
    frontend_type: str
    total: int
    done: int = 0
    errors: list[str] = field(default_factory=list)


CONTROL_AGENTS: dict[int, AgentChannel] = {}
# Dedicated low-volume input transport; the existing control channel remains
# a backwards-compatible fallback during rolling client upgrades.
INPUT_AGENTS: dict[int, AgentChannel] = {}
FILE_AGENTS: dict[int, AgentChannel] = {}
BROWSERS: dict[str, BrowserSession] = {}
DOWNLOADS: dict[str, DownloadState] = {}
TRANSFERS: dict[str, DownloadTransfer] = {}
UPLOAD_ACKS: dict[tuple[str, str], asyncio.Queue[dict[str, Any]]] = {}
DIRECT_OPERATION_ACKS: dict[str, asyncio.Queue[dict[str, Any]]] = {}
OPERATION_EXPECTATIONS: dict[str, deque[OperationExpectation]] = defaultdict(deque)
OPERATION_BATCHES: dict[str, OperationBatch] = {}
LOCK = asyncio.Lock()


class AgentStatusBody(BaseModel):
    schema_version: int = Field(ge=1)
    observed_state: str = Field(min_length=1, max_length=80)
    status_payload: dict[str, Any] = Field(default_factory=dict)
    agent_version: Optional[str] = Field(default=None, max_length=80)
    boot_id: Optional[str] = Field(default=None, max_length=128)


class AgentEventBody(BaseModel):
    event_type: str = Field(min_length=1, max_length=80)
    details: dict[str, Any] = Field(default_factory=dict)


class RemoteDesktopHttpBrowserOpenBody(BaseModel):
    ticket: str = Field(min_length=32, max_length=256)
    subprotocol: str = Field(min_length=1, max_length=80)


class RemoteDesktopHttpRelaySendBody(BaseModel):
    payload: dict[str, Any]


def _ws_origin_allowed(websocket: WebSocket) -> bool:
    origin = websocket.headers.get("origin")
    if not origin:
        return not IS_PRODUCTION
    return origin.rstrip("/") in ALLOWED_WS_ORIGINS


async def _close_with_reason(websocket: WebSocket, code: int, reason: str) -> None:
    try:
        await websocket.close(code=code, reason=reason[:120])
    except Exception:
        pass


async def _send_json(ws: WebSocket, payload: dict[str, Any]) -> None:
    await ws.send_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))


async def _send_agent(channel: AgentChannel, payload: dict[str, Any]) -> None:
    async with channel.send_lock:
        await _send_json(channel.websocket, payload)


def _extract_agent_bearer(websocket: WebSocket) -> str:
    header = websocket.headers.get("authorization") or ""
    return bearer_token(header)


def _extract_http_token(request: Request) -> Optional[str]:
    header = request.headers.get("authorization") or ""
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    return request.cookies.get("access_token") or None


def _get_http_user(request: Request) -> Optional[User | Client]:
    token = _extract_http_token(request)
    if not token:
        return None
    with Session(engine) as session:
        return verify_ws_token(token, session)



def _http_browser_session_binding(request: Request, user: User) -> str:
    token = _extract_http_token(request)
    if not token:
        raise HTTPException(status_code=401, detail="Remote Desktop-session mangler adgangstoken")
    return get_access_token_session_binding(token, user)

def _require_superadmin(principal: User | Client | None) -> User:
    if not isinstance(principal, User):
        raise HTTPException(status_code=401, detail="Ikke logget ind")
    if not getattr(principal, "is_superadmin", False) or not getattr(principal, "is_active", False):
        raise HTTPException(status_code=403, detail="Kun superadmin må bruge Remote Desktop")
    if principal.id is None:
        raise HTTPException(status_code=401, detail="Bruger mangler database-id")
    return principal


def _platform_client_accessible(client_id: int, user: User) -> bool:
    with Session(engine) as session:
        client = session.get(Client, client_id)
        return bool(client and getattr(user, "is_superadmin", False))


def _configured_resolution(client_id: int) -> tuple[Optional[int], Optional[int]]:
    try:
        with Session(engine) as session:
            client = session.get(Client, client_id)
            if not client:
                return None, None
            for w_name, h_name in (
                ("display_resolution_current_width", "display_resolution_current_height"),
                ("display_resolution_width", "display_resolution_height"),
            ):
                try:
                    width = int(getattr(client, w_name, 0) or 0)
                    height = int(getattr(client, h_name, 0) or 0)
                except (TypeError, ValueError):
                    continue
                if width > 0 and height > 0:
                    return width, height
    except Exception:
        pass
    return None, None


def _agent_ready(client_id: int) -> bool:
    return client_id in CONTROL_AGENTS and client_id in FILE_AGENTS


def _remote_desktop_browser_auth_state(browser: BrowserSession) -> tuple[Optional[User], str]:
    """Revalidate login-session, superadmin role and persisted RD session lifetime."""
    idle = getattr(browser, "native_idle", None)
    if idle is not None and idle.expired(time.monotonic()):
        return None, "idle_timeout"
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with Session(engine) as session:
        user = validate_browser_auth_session_binding(
            session,
            user_id=browser.user_id,
            user_token_version=browser.user_token_version,
            auth_session_binding=browser.auth_session_binding,
        )
        row = session.get(RemoteDesktopSession, browser.session_id)
        rd_client = session.get(RemoteDesktopClient, browser.client_id)
        if user is None or not getattr(user, "is_superadmin", False):
            return None, "login_session_invalid"
        if rd_client is None or rd_client.status != "approved":
            return None, "remote_desktop_client_disabled"
        if row is None or row.client_id != browser.client_id:
            return None, "remote_desktop_session_missing"
        if row.status in {"revoked", "expired", "failed"}:
            return None, row.status
        if row.expires_at <= now:
            row.status = "expired"
            row.disconnected_at = row.disconnected_at or now
            row.last_activity_at = now
            row.close_reason = "session_expired"
            session.add(row)
            session.add(RemoteDesktopSessionEvent(
                id=str(uuid.uuid4()),
                remote_desktop_session_id=row.id,
                event_type="expired",
                actor_user_id=browser.user_id,
                created_at=now,
                details={"reason": "session_expired"},
            ))
            session.commit()
            return None, "expired"
        return user, "ok"


@instrument_websocket_recheck("remote_desktop_ws_recheck")
def _remote_desktop_agent_channel_valid(channel: AgentChannel) -> bool:
    """Bounded revalidation for an established RD agent channel."""
    with Session(engine) as session:
        # Keep the 15-second revocation recheck for both idle WebSocket channels
        # while fetching credential and client lifecycle in one SQL statement.
        authorization_row = session.exec(
            select(RemoteDesktopCredential, RemoteDesktopClient.status)
            .join(RemoteDesktopClient, RemoteDesktopClient.id == RemoteDesktopCredential.client_id)
            .where(
                RemoteDesktopCredential.id == channel.credential_id,
                RemoteDesktopClient.id == channel.client_id,
            )
        ).first()
    if authorization_row is None:
        return False
    credential, client_status = authorization_row
    return bool(
        client_status == "approved"
        and credential.client_id == channel.client_id
        and credential.revoked_at is None
        and int(credential.token_version) == int(channel.token_version)
    )


async def _browser_for_session(session_id: str, client_id: int) -> Optional[BrowserSession]:
    async with LOCK:
        browser = BROWSERS.get(session_id)
    return browser if browser and browser.client_id == client_id else None


async def _send_browser_serialized(browser: BrowserSession, payload: dict[str, Any]) -> None:
    # WebSocket send operations must never overlap; ordered control messages
    # can wait behind at most one already-in-flight JPEG, not a video backlog.
    async with browser.send_lock:
        await _send_json(browser.websocket, payload)


async def _drain_browser_frames(browser: BrowserSession) -> None:
    try:
        while browser.pending_frame is not None:
            current = browser.pending_frame
            browser.pending_frame = None
            await _send_browser_serialized(browser, current)
            # Release the event loop so a control event can acquire send_lock.
            await asyncio.sleep(0)
    except asyncio.CancelledError:
        raise
    except Exception:
        # A closed browser is handled by the existing session cleanup.
        browser.pending_frame = None
    finally:
        browser.frame_sender = None


async def _send_browser(session_id: str, client_id: int, payload: dict[str, Any]) -> None:
    browser = await _browser_for_session(session_id, client_id)
    if browser is None:
        return
    if payload.get("type") == "frame":
        # Latest-only pending frame for both WSS and HTTPS. Never discard a
        # click, button release, key or any non-frame response.
        browser.pending_frame = payload
        if browser.frame_sender is None or browser.frame_sender.done():
            browser.frame_sender = asyncio.create_task(_drain_browser_frames(browser))
        return
    try:
        await _send_browser_serialized(browser, payload)
    except Exception:
        pass


async def _broadcast_agent_status(client_id: int) -> None:
    async with LOCK:
        browsers = [item for item in BROWSERS.values() if item.client_id == client_id]
        ready = _agent_ready(client_id)
    width, height = _configured_resolution(client_id)
    payload = {
        "type": "agent_status",
        "agent_connected": ready,
        "control_connected": client_id in CONTROL_AGENTS,
        "files_connected": client_id in FILE_AGENTS,
        "width": width,
        "height": height,
    }
    for browser in browsers:
        try:
            await _send_browser_serialized(browser, payload)
        except Exception:
            pass


def _cleanup_transfers() -> None:
    now = time.time()
    for transfer_id, item in list(TRANSFERS.items()):
        if now - item.created_at <= TRANSFER_TTL_SECONDS:
            continue
        TRANSFERS.pop(transfer_id, None)
        try:
            item.path.unlink(missing_ok=True)
        except OSError:
            pass


def _release_transfer(transfer_id: str) -> None:
    transfer = TRANSFERS.pop(transfer_id, None)
    if transfer is None:
        return
    try:
        transfer.path.unlink(missing_ok=True)
    except OSError:
        pass


def _safe_filename(value: object) -> str:
    raw = str(value or "upload.bin").replace("\\", "/")
    name = raw.rsplit("/", 1)[-1]
    if not _SAFE_NAME.fullmatch(name) or name in {".", ".."}:
        raise HTTPException(status_code=400, detail="Remote Desktop-filnavnet er ugyldigt")
    return name


def _safe_relative_path(value: object) -> str:
    raw = str(value or "").replace("\\", "/")
    if raw.startswith("/"):
        raise HTTPException(status_code=400, detail="Remote Desktop-filstien er ugyldig")
    raw = raw.rstrip("/")
    path = PurePosixPath(raw)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
        if raw:
            raise HTTPException(status_code=400, detail="Remote Desktop-filstien er ugyldig")
        return ""
    return path.as_posix() if path.parts else ""


def _join_relative(parent: object, name: object) -> str:
    parent_path = _safe_relative_path(parent)
    child = str(name or "").strip()
    if not _SAFE_NAME.fullmatch(child) or child in {".", ".."}:
        raise HTTPException(status_code=400, detail="Remote Desktop-filnavnet er ugyldigt")
    return f"{parent_path}/{child}" if parent_path else child


def _parse_upload_conflict_strategies(raw: str, count: int) -> list[str]:
    if not raw:
        return ["keep_both"] * count
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=400, detail="Uploadens konfliktstrategier er ugyldige") from exc
    if not isinstance(parsed, list) or len(parsed) != count:
        raise HTTPException(status_code=400, detail="Uploadens konfliktstrategier matcher ikke filerne")
    strategies = [str(item or "keep_both") for item in parsed]
    if any(item != "keep_both" for item in strategies):
        raise HTTPException(
            status_code=400,
            detail="Remote Desktop v2 understøtter kun 'Behold begge' for filer, der sendes til backend",
        )
    return strategies


def _map_file_entries(entries: object, *, show_hidden: bool) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    if not isinstance(entries, list):
        return result
    for item in entries:
        if not isinstance(item, dict):
            continue
        relative = str(item.get("path") or "")
        name = str(item.get("name") or Path(relative).name)
        hidden = name.startswith(".")
        if hidden and not show_hidden:
            continue
        result.append({
            "name": name,
            "relative_path": relative,
            "is_dir": item.get("type") == "directory",
            "size_bytes": item.get("size_bytes"),
            "modified_at": item.get("modified_at"),
            "hidden": hidden,
        })
        if len(result) >= 500:
            break
    return result


def _parent_path(path: str) -> str:
    pure = PurePosixPath(path)
    if not pure.parts or len(pure.parts) == 1:
        return ""
    return PurePosixPath(*pure.parts[:-1]).as_posix()


def _input_key_sequence(raw: object) -> list[dict[str, Any]]:
    key_map = {
        "return": "Enter", "enter": "Enter", "escape": "Escape", "backspace": "Backspace",
        "delete": "Delete", "tab": "Tab", "up": "ArrowUp", "down": "ArrowDown",
        "left": "ArrowLeft", "right": "ArrowRight", "home": "Home", "end": "End",
        "page_up": "PageUp", "pageup": "PageUp", "page_down": "PageDown", "pagedown": "PageDown",
        "space": " ", "ctrl": "Control", "control": "Control", "alt": "Alt",
        "shift": "Shift", "super": "Meta", "meta": "Meta",
    }
    parts = [part for part in str(raw or "").split("+") if part]
    if not parts:
        return []
    normalized = [key_map.get(part.lower(), part if len(part) == 1 else key_map.get(part, part)) for part in parts]
    if len(normalized) == 1:
        return [{"type": "key", "key": normalized[0], "event": "press"}]
    modifiers = normalized[:-1]
    main = normalized[-1]
    sequence: list[dict[str, Any]] = []
    for modifier in modifiers:
        sequence.append({"type": "key", "key": modifier, "event": "down"})
    sequence.append({"type": "key", "key": main, "event": "press"})
    for modifier in reversed(modifiers):
        sequence.append({"type": "key", "key": modifier, "event": "up"})
    return sequence


def _mouse_sequence(
    message: dict[str, Any],
    screen_width: Optional[int],
    screen_height: Optional[int],
) -> list[dict[str, Any]]:
    action = str(message.get("action") or message.get("event") or "move")
    width, height = screen_width, screen_height
    moves: list[dict[str, Any]] = []
    if width and height and message.get("x") is not None and message.get("y") is not None:
        try:
            x = min(1.0, max(0.0, float(message["x"]) / float(width)))
            y = min(1.0, max(0.0, float(message["y"]) / float(height)))
            moves.append({"type": "mouse", "event": "move", "x": x, "y": y})
        except (TypeError, ValueError, ZeroDivisionError):
            pass
    button = int(message.get("button", 1) or 1)
    if action == "move":
        return moves or [{"type": "mouse", "event": "move", "x": 0.0, "y": 0.0}]
    if action == "scroll":
        return moves + [{"type": "mouse", "event": "scroll", "delta": int(message.get("delta", 0) or 0)}]
    if action in {"down", "up"}:
        return moves + [{"type": "mouse", "event": action, "button": button}]
    if action in {"click", "right_click"}:
        return moves + [{"type": "mouse", "event": "click", "button": 3 if action == "right_click" else button}]
    if action == "double_click":
        return moves + [
            {"type": "mouse", "event": "click", "button": button},
            {"type": "mouse", "event": "click", "button": button},
        ]
    return moves + [{"type": "mouse", "event": "click", "button": button}]


async def _open_session_on_available_channels(browser: BrowserSession) -> None:
    control = CONTROL_AGENTS.get(browser.client_id)
    files = FILE_AGENTS.get(browser.client_id)
    input_channel = INPUT_AGENTS.get(browser.client_id)
    payload = {"type": "session_open", "session_id": browser.session_id}
    if control:
        await _send_agent(control, payload)
    if files:
        await _send_agent(files, payload)
    if input_channel:
        try:
            await _send_agent(input_channel, payload)
        except Exception:
            # Input is optional; the original control connection remains usable.
            logger.warning("remote_desktop_input_session_open_failed client_id=%s", browser.client_id)


async def _close_session_on_available_channels(browser: BrowserSession) -> None:
    payload = {"type": "session_close", "session_id": browser.session_id}
    control = CONTROL_AGENTS.get(browser.client_id)
    files = FILE_AGENTS.get(browser.client_id)
    input_channel = INPUT_AGENTS.get(browser.client_id)
    if input_channel:
        input_channel.ready_sessions.discard(browser.session_id)

    async def close_channel(channel):
        try:
            await asyncio.wait_for(_send_agent(channel, payload), timeout=3.0)
        except Exception:
            # Closing a stale channel is best effort; the local lease and
            # independent watchdog do not rely on the close message arriving.
            pass

    # A blocked file channel must not delay stopping the desktop.
    await asyncio.gather(*(close_channel(channel) for channel in
                           (control, files, input_channel) if channel is not None))


@router.put("/remote-desktop-agent/clients/{client_id}/status")
def remote_desktop_agent_status(client_id: int, body: AgentStatusBody, request: Request):
    token = bearer_token(request.headers.get("authorization"))
    with Session(engine) as session:
        credential = verify_remote_desktop_agent_token(session, token, client_id=client_id)
        row = update_remote_desktop_agent_status(
            session,
            credential=credential,
            schema_version=body.schema_version,
            observed_state=body.observed_state,
            status_payload=body.status_payload,
            agent_version=body.agent_version,
            boot_id=body.boot_id,
        )
        session.commit()
        return {
            "ok": True,
            "client_id": row.client_id,
            "credential_id": row.credential_id,
            "observed_state": row.observed_state,
            "reported_at": row.reported_at,
        }


@router.post("/remote-desktop-agent/clients/{client_id}/sessions/{session_id}/events")
def remote_desktop_agent_event(client_id: int, session_id: str, body: AgentEventBody, request: Request):
    token = bearer_token(request.headers.get("authorization"))
    with Session(engine) as session:
        credential = verify_remote_desktop_agent_token(session, token, client_id=client_id)
        event = record_remote_desktop_event(
            session,
            client_id=client_id,
            session_id=session_id,
            event_type=body.event_type,
            details=body.details,
            credential=credential,
        )
        session.commit()
        return {"ok": True, "event_id": event.id}


def _rd_agent_credential(token: str, client_id: int):
    with Session(engine) as session:
        return verify_remote_desktop_agent_token(session, token, client_id=client_id)


async def _authenticate_agent_websocket(websocket: WebSocket, client_id: int):
    try:
        token = _extract_agent_bearer(websocket)
        return await run_blocking_transaction(_rd_agent_credential, token, client_id)
    except HTTPException as exc:
        await _close_with_reason(websocket, 4401 if exc.status_code == 401 else 4403, str(exc.detail))
        return None


def _pop_session_operation_state(session_id: str) -> tuple[list[OperationExpectation], set[str]]:
    expectations = list(OPERATION_EXPECTATIONS.pop(session_id, deque()))
    batch_ids = {item.batch_id for item in expectations if item.batch_id}
    for batch_id in batch_ids:
        OPERATION_BATCHES.pop(batch_id, None)
    DIRECT_OPERATION_ACKS.pop(session_id, None)
    return expectations, batch_ids


async def _fail_file_channel_state(client_id: int, reason: str) -> None:
    async with LOCK:
        session_ids = [item.session_id for item in BROWSERS.values() if item.client_id == client_id]

    for session_id in session_ids:
        expectations, _ = _pop_session_operation_state(session_id)
        notified_batches: set[str] = set()
        for expected in expectations:
            if expected.batch_id:
                if expected.batch_id in notified_batches:
                    continue
                notified_batches.add(expected.batch_id)
            payload: dict[str, Any] = {
                "type": expected.frontend_type,
                "ok": False,
                "message": reason,
            }
            if expected.frontend_type == "file_list_result":
                payload["entries"] = []
                payload["show_hidden"] = expected.show_hidden
            await _send_browser(session_id, client_id, payload)

        for (upload_session_id, transfer_id), queue in list(UPLOAD_ACKS.items()):
            if upload_session_id != session_id:
                continue
            await queue.put({
                "type": "file_error",
                "session_id": session_id,
                "transfer_id": transfer_id,
                "error": reason,
            })

    for transfer_id, state in list(DOWNLOADS.items()):
        if state.client_id != client_id:
            continue
        DOWNLOADS.pop(transfer_id, None)
        state.path.unlink(missing_ok=True)
        await _send_browser(state.session_id, client_id, {
            "type": "file_download_result",
            "ok": False,
            "message": reason,
        })


async def _register_agent_channel(client_id: int, channel_name: str, channel: AgentChannel) -> None:
    registry = {"control": CONTROL_AGENTS, "input": INPUT_AGENTS, "files": FILE_AGENTS}[channel_name]
    async with LOCK:
        old = registry.get(client_id)
        registry[client_id] = channel
        browsers = [item for item in BROWSERS.values() if item.client_id == client_id]
    if channel_name == "files" and old and old.websocket is not channel.websocket:
        await _fail_file_channel_state(
            client_id,
            "Remote Desktop-filkanalen blev genetableret. Prøv filoperationen igen.",
        )
    if old and old.websocket is not channel.websocket:
        try:
            await old.websocket.close(code=4400, reason="Ny Remote Desktop-agentkanal forbandt")
        except Exception:
            pass
    for browser in browsers:
        try:
            await _send_agent(channel, {"type": "session_open", "session_id": browser.session_id})
        except Exception:
            break
    await _broadcast_agent_status(client_id)


async def _unregister_agent_channel(client_id: int, channel_name: str, websocket: WebSocket) -> None:
    registry = {"control": CONTROL_AGENTS, "input": INPUT_AGENTS, "files": FILE_AGENTS}[channel_name]
    removed_current = False
    async with LOCK:
        current = registry.get(client_id)
        if current and current.websocket is websocket:
            registry.pop(client_id, None)
            removed_current = True
    if channel_name == "files" and removed_current:
        await _fail_file_channel_state(
            client_id,
            "Remote Desktop-filkanalen blev afbrudt. Prøv filoperationen igen, når forbindelsen er genetableret.",
        )
    await _broadcast_agent_status(client_id)


def _shout_evidence_context(client_id, channel):
    # Optional observation must never prevent an ordinary operator action.
    runtime = os.environ.get("RENDER_GIT_COMMIT", "")
    if not re.fullmatch(r"[a-f0-9]{40}", runtime):
        return None
    try:
        with Session(engine) as session:
            now = datetime.now(timezone.utc)
            binding = shout_qualification.context(session, client_id, runtime_commit=runtime, now=now)
            if (binding is not None and binding["credential_id"] == channel.credential_id
                    and binding["token_version"] == channel.token_version):
                return binding
    except Exception as exc:
        logger.info("shout_evidence_unavailable reason=%s", type(exc).__name__)
    return None


def _persist_shout_evidence(browser, pending, evidence):
    if evidence is None or evidence[0] is not pending or evidence[3] is None:
        return
    _, binding, started, mapped = evidence
    try:
        with Session(engine) as session:
            shout_qualification.record(session, browser.session_id, browser.user_id, binding,
                request_id=pending.agent_id, duration=pending.duration, started=started,
                mapped=mapped, now=datetime.now(timezone.utc))
            session.commit()
    except Exception as exc:
        logger.info("shout_evidence_not_recorded reason=%s", type(exc).__name__)


async def _handle_control_agent_message(
    client_id: int, credential_id: str, message: dict[str, Any], *,
    input_websocket: Any = None, control_websocket: Any = None,
) -> None:
    session_id = str(message.get("session_id") or "")
    if not session_id:
        return
    browser = await _browser_for_session(session_id, client_id)
    if not browser:
        return
    message_type = str(message.get("type") or "")
    if message_type == "input_ready":
        # Ignore delayed acknowledgements from a replaced or closed input socket.
        if input_websocket is not None:
            async with LOCK:
                channel = INPUT_AGENTS.get(client_id)
                if channel and channel.websocket is input_websocket and browser.session_id in BROWSERS:
                    channel.ready_sessions.add(session_id)
        return
    if message_type in {"native_rdp_autologin_envelope", "native_rdp_autologin_denied"}:
        # The agent is authenticated on this control channel and the browser
        # must STILL have a valid superadmin login-session, role and RD lease.
        # Neither Render nor Postgres should ever see a GNOME plaintext secret.
        request_id = str(message.get("request_id") or "")
        if (
            input_websocket is not None or not re.fullmatch(
                r"[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}",
                request_id,
            ) or browser.native_rdp_autologin_pending != request_id
            or time.monotonic() > browser.native_rdp_autologin_expires_at
        ):
            return
        managed_channel = getattr(browser, "native_rdp_managed_channel", None)
        if managed_channel is not None and (
            CONTROL_AGENTS.get(client_id) is not managed_channel
            or managed_channel.websocket is not control_websocket
            or str(managed_channel.credential_id) != str(credential_id)
        ):
            return
        current, state = _remote_desktop_browser_auth_state(browser)
        if current is None or state != "ok" or not current.is_superadmin:
            browser.native_rdp_autologin_pending = None
            browser.native_rdp_autologin_expires_at = 0.0
            return
        browser.native_rdp_autologin_pending = None
        browser.native_rdp_autologin_expires_at = 0.0
        if message_type == "native_rdp_autologin_envelope" and (
                not authorize_native_rdp_client(client_id, force=True)
                or (managed_channel is None and not native_rdp_pilot_admitted(client_id))):
            message_type = "native_rdp_autologin_denied"
            if managed_channel is not None:
                # A failed cancellation write cannot preserve local admission.
                try:
                    await _send_agent(managed_channel, {"type": "native_rdp_autologin_cancel",
                        "session_id": session_id, "request_id": request_id})
                except Exception:
                    logger.warning("Native RDP cancellation delivery failed")
        if message_type == "native_rdp_autologin_denied":
            if managed_channel is not None:
                browser.native_idle = None
                browser.native_rdp_managed_request_id = None
                browser.native_rdp_managed_channel = None
                browser.native_rdp_managed_ready = False
                browser.native_rdp_managed_renewable = False
            await _send_browser(session_id, client_id, {
                "type": "native_rdp_autologin_denied", "request_id": request_id
            })
            return
        envelope = message.get("envelope")
        keys = {
            "schema", "session_id", "request_id", "public_key", "salt",
            "nonce", "ciphertext", "expires_unix",
        }
        if (
            not isinstance(envelope, dict) or set(envelope) != keys
            or type(envelope.get("schema")) is not int or envelope["schema"] != 1
            or envelope.get("session_id") != session_id
            or envelope.get("request_id") != request_id
            or type(envelope.get("expires_unix")) is not int
            or not 0 < envelope["expires_unix"] - int(time.time()) <= 60
            or any(
                not isinstance(envelope.get(key), str)
                or not 1 <= len(envelope[key]) <= size
                or not re.fullmatch(r"[A-Za-z0-9_-]+", envelope[key])
                for key, size in (
                    ("public_key", 100), ("salt", 24),
                    ("nonce", 20), ("ciphertext", 1024),
                )
            )
        ):
            return
        if managed_channel is not None:
            browser.native_rdp_managed_ready = True
            browser.native_rdp_managed_renewable = message.get("renewable") is True
        # One-time, scoped opaque envelope. NO JSON logging, database,
        # status payload, audit.details or HTTPS response with credentials.
        await _send_browser(session_id, client_id, {
            "type": "native_rdp_autologin_envelope",
            "request_id": request_id, "envelope": envelope,
        })
        return
    if message_type == "agent_ready":
        channel = CONTROL_AGENTS.get(client_id)
        if (input_websocket is None and channel is not None
                and channel.websocket is control_websocket
                and channel.credential_id == credential_id):
            browser.shout_protocol_channel = (
                channel if type(message.get("shout_correlation")) is int
                and message["shout_correlation"] == 1 else None)
        with Session(engine) as session:
            try:
                from ..remote_desktop_v2_models import RemoteDesktopCredential
                credential = session.get(RemoteDesktopCredential, credential_id)
                if credential:
                    record_remote_desktop_event(
                        session,
                        client_id=client_id,
                        session_id=session_id,
                        event_type="agent_ready",
                        details={},
                        credential=credential,
                    )
                    session.commit()
            except Exception:
                session.rollback()
        return
    if message_type == "input_result":
        if message.get("ok") is False:
            await _send_browser(session_id, client_id, {"type": "error", "message": str(message.get("error") or "Input fejlede")})
        return
    if message_type == "shout_result":
        channel = CONTROL_AGENTS.get(client_id)
        pending = browser.shout_pending
        if (input_websocket is not None or channel is None or channel.websocket is not control_websocket
                or channel.credential_id != credential_id or pending is None):
            return
        consumed, forward = pending.consume(channel, message, time.monotonic())
        if not consumed:
            return
        browser.shout_pending = None
        if not forward:
            return
        current, state = await run_blocking_transaction(lambda: _remote_desktop_browser_auth_state(browser))
        if (current is None or state != "ok" or not current.is_superadmin
                or BROWSERS.get(session_id) is not browser or CONTROL_AGENTS.get(client_id) is not channel):
            return
        mapped = (message["ok"] is True and pending.correlated
                  and message.get("mapped_fullscreen") is True)
        ok = message["ok"] is True and (mapped or not pending.correlated)
        text = ("Shout out bekræftet i fuldskærm" if mapped else
                "Shout out modtaget af ældre klient (visning ikke verificeret)" if ok else
                "Shout out kunne ikke bekræftes på klienten")
        if mapped and message.get("lifecycle_supported") is True:
            browser.shout_lifecycle = (pending, time.monotonic())
            evidence = browser.shout_evidence
            if evidence is not None and evidence[0] is pending:
                browser.shout_evidence = (*evidence[:3], datetime.now(timezone.utc))
        await _send_browser(session_id, client_id, pending.reply(ok, text, mapped=mapped))
        return
    if message_type == "shout_completed":
        channel = CONTROL_AGENTS.get(client_id)
        lifecycle = browser.shout_lifecycle
        if (input_websocket is not None or channel is None or channel.websocket is not control_websocket
                or channel.credential_id != credential_id or lifecycle is None):
            return
        pending, mapped_at = lifecycle
        if not pending.completion_matches(channel, message, time.monotonic(), mapped_at):
            return
        browser.shout_lifecycle = None
        evidence = browser.shout_evidence
        browser.shout_evidence = None
        current, state = await run_blocking_transaction(lambda: _remote_desktop_browser_auth_state(browser))
        if (current is None or state != "ok" or not current.is_superadmin
                or BROWSERS.get(session_id) is not browser or CONTROL_AGENTS.get(client_id) is not channel):
            return
        if (not await run_blocking_transaction(_remote_desktop_agent_channel_valid, channel)
                or CONTROL_AGENTS.get(client_id) is not channel or BROWSERS.get(session_id) is not browser):
            return
        await asyncio.to_thread(_persist_shout_evidence, browser, pending, evidence)
        if pending.browser_id is not None:
            await _send_browser(session_id, client_id, {"type": "shout_completed",
                "request_id": pending.browser_id, "duration": pending.duration})
        return
    if message_type == "error":
        await _send_browser(session_id, client_id, {"type": "error", "message": str(message.get("error") or "Remote Desktop-agentfejl")})
        return
    if message_type in {"frame", "stream_started", "stream_stopped"}:
        payload = dict(message)
        if message_type in {"frame", "stream_started"}:
            # A valid agent-reported native geometry is authoritative. The
            # inventory fallback is attempted only once per browser session:
            # never start a SQLModel session on every JPEG frame.
            try:
                live_width = int(payload.get("screen_width") or payload.get("width") or 0)
                live_height = int(payload.get("screen_height") or payload.get("height") or 0)
            except (TypeError, ValueError):
                live_width = live_height = 0
            if 0 < live_width <= 7680 and 0 < live_height <= 4320:
                browser.screen_width = live_width
                browser.screen_height = live_height
            elif not browser.screen_width or not browser.screen_height:
                if not browser.geometry_fallback_attempted:
                    browser.geometry_fallback_attempted = True
                    width, height = await run_blocking_transaction(lambda: _configured_resolution(client_id))
                    browser.screen_width = width
                    browser.screen_height = height
        if message_type == "frame":
            # Always send the validated, session-authoritative geometry.
            # setdefault() would retain a malformed agent value (including
            # "invalid") even after the bounded fallback had succeeded.
            payload["screen_width"] = browser.screen_width
            payload["screen_height"] = browser.screen_height
        await _send_browser(session_id, client_id, payload)


async def _finalize_download(client_id: int, message: dict[str, Any]) -> None:
    transfer_id = str(message.get("transfer_id") or "")
    state = DOWNLOADS.pop(transfer_id, None)
    if state is None:
        return
    try:
        expected_size = int(message.get("size_bytes", -1))
        expected_sha = str(message.get("sha256") or "")
        if (
            state.expected_size is None
            or state.expected_size != expected_size
            or state.received != expected_size
            or state.digest.hexdigest() != expected_sha
        ):
            raise ValueError("Downloadens størrelse eller SHA-256 matcher ikke")
        browser = await _browser_for_session(state.session_id, client_id)
        if browser is None:
            state.path.unlink(missing_ok=True)
            return
        transfer = DownloadTransfer(
            transfer_id=transfer_id,
            client_id=client_id,
            session_id=state.session_id,
            filename=state.filename,
            path=state.path,
            size_bytes=state.received,
            sha256=expected_sha,
            owner_user_id=browser.user_id,
        )
        TRANSFERS[transfer_id] = transfer
        await _send_browser(state.session_id, client_id, {
            "type": "file_download_ready",
            "transfer_id": transfer_id,
            "filename": state.filename,
            "size_bytes": state.received,
            "sha256": expected_sha,
        })
    except Exception as exc:
        state.path.unlink(missing_ok=True)
        await _send_browser(state.session_id, client_id, {
            "type": "file_download_result", "ok": False, "message": str(exc)[:500]
        })


async def _handle_operation_result(client_id: int, session_id: str, message: dict[str, Any]) -> None:
    direct = DIRECT_OPERATION_ACKS.get(session_id)
    if direct is not None:
        await direct.put(message)
        return
    queue = OPERATION_EXPECTATIONS.get(session_id)
    if not queue:
        return
    expected = queue.popleft()
    error = str(message.get("error") or "") if message.get("type") == "file_error" else ""
    if expected.batch_id:
        batch = OPERATION_BATCHES.get(expected.batch_id)
        if batch is None:
            return
        batch.done += 1
        if error:
            batch.errors.append(error)
        if batch.done >= batch.total:
            OPERATION_BATCHES.pop(expected.batch_id, None)
            await _send_browser(session_id, client_id, {
                "type": batch.frontend_type,
                "ok": not batch.errors,
                "message": batch.errors[0] if batch.errors else None,
            })
        return
    await _send_browser(session_id, client_id, {
        "type": expected.frontend_type,
        "ok": not bool(error),
        "message": error or None,
        "path": message.get("path"),
    })


# A probe is server-owned and never enters ordinary browser relay queues.
FILE_QUALIFICATION_PROBES: dict[str, tuple[AgentChannel, asyncio.Queue]] = {}
FILE_QUALIFICATION_CURSOR = 0


def _reserve_file_qualification(channel, runtime_commit, challenge):
    with Session(engine) as session:
        result = file_qualification.reserve(session, channel.client_id,
            credential_id=channel.credential_id, token_version=channel.token_version,
            runtime_commit=runtime_commit, challenge=challenge, now=datetime.now(timezone.utc))
        session.commit()
        return result


def _persist_file_qualification(sid, context, result):
    with Session(engine) as session:
        file_qualification.record_success(session, sid, context, result,
                                          now=datetime.now(timezone.utc))
        session.commit()


def _receive_file_qualification(channel, message):
    if message.get("type") not in {file_qualification.RESULT, file_qualification.ERROR}:
        return False
    sid = message.get("session_id")
    entry = FILE_QUALIFICATION_PROBES.get(sid) if isinstance(sid, str) else None
    if entry is not None and entry[0] is channel and FILE_AGENTS.get(channel.client_id) is channel:
        queue = entry[1]
        try:
            queue.put_nowait(message)
        except asyncio.QueueFull:
            while not queue.empty():
                queue.get_nowait()
            queue.put_nowait({"type": file_qualification.ERROR})
    return True


async def _run_file_qualification(channel, runtime_commit):
    challenge = file_qualification.Challenge()
    sid = None
    try:
        if FILE_AGENTS.get(channel.client_id) is not channel:
            return
        if not await asyncio.to_thread(_remote_desktop_agent_channel_valid, channel):
            return
        reserved = await asyncio.to_thread(_reserve_file_qualification, channel, runtime_commit, challenge)
        if reserved is None:
            return
        payload, context = reserved
        sid = payload["session_id"]
        queue = asyncio.Queue(maxsize=2)
        FILE_QUALIFICATION_PROBES[sid] = (channel, queue)
        if FILE_AGENTS.get(channel.client_id) is not channel:
            return
        await asyncio.wait_for(_send_agent(channel, payload), timeout=5)
        response = await asyncio.wait_for(queue.get(), timeout=20)
        result = challenge.verify(response, sid)
        if (FILE_AGENTS.get(channel.client_id) is not channel
                or not await asyncio.to_thread(_remote_desktop_agent_channel_valid, channel)
                or FILE_AGENTS.get(channel.client_id) is not channel):
            return
        await asyncio.to_thread(_persist_file_qualification, sid, context, result)
        logger.info("machine_file_qualification_verified client_id=%s", channel.client_id)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.info("machine_file_qualification_pending client_id=%s reason=%s",
                    channel.client_id, type(exc).__name__)
    finally:
        if sid is not None:
            FILE_QUALIFICATION_PROBES.pop(sid, None)


async def file_qualification_tick():
    global FILE_QUALIFICATION_CURSOR
    from .. import clientflow_machine_install as machine
    from ..clientflow_fleet_successor_planning import MAX_REVIEW_CLIENTS

    runtime_commit = os.environ.get("RENDER_GIT_COMMIT", "")
    if (not IS_PRODUCTION or os.environ.get("DATABASE_URL") != machine.DB_URL
            or not re.fullmatch(r"[a-f0-9]{40}", runtime_commit)):
        return
    async with LOCK:
        if len(FILE_AGENTS) > MAX_REVIEW_CLIENTS or FILE_QUALIFICATION_PROBES:
            return
        ordered = sorted(FILE_AGENTS)
        selected = ([cid for cid in ordered if cid > FILE_QUALIFICATION_CURSOR]
                    + [cid for cid in ordered if cid <= FILE_QUALIFICATION_CURSOR])[:4]
        if not selected:
            return
        FILE_QUALIFICATION_CURSOR = selected[-1]
        channels = [FILE_AGENTS[cid] for cid in selected]
    await asyncio.gather(*(_run_file_qualification(channel, runtime_commit) for channel in channels))


VISUAL_QUALIFICATION_PROBES: dict[str, tuple[AgentChannel, asyncio.Queue]] = {}
VISUAL_QUALIFICATION_CURSOR = 0
# Serialize async admission before either coordinator registers its job.
GRAPHICAL_QUALIFICATION_LOCK = asyncio.Lock()


def _receive_visual_qualification(channel, message):
    if message.get("type") not in {visual_qualification.RESULT,visual_qualification.ERROR}:
        return False
    sid = message.get("session_id")
    entry = VISUAL_QUALIFICATION_PROBES.get(sid) if isinstance(sid,str) else None
    if entry is not None and entry[0] is channel and CONTROL_AGENTS.get(channel.client_id) is channel:
        queue = entry[1]
        try:
            queue.put_nowait(message)
        except asyncio.QueueFull:
            while not queue.empty():
                queue.get_nowait()
            queue.put_nowait({"type":visual_qualification.ERROR})
    return True


def _reserve_visual_qualification(channel,runtime_commit,challenge):
    with Session(engine) as session:
        result = visual_qualification.reserve(session,channel.client_id,
            credential_id=channel.credential_id,token_version=channel.token_version,
            runtime_commit=runtime_commit,challenge=challenge,now=datetime.now(timezone.utc))
        session.commit()
        return result


def _persist_visual_qualification(sid,bound,result,reason):
    with Session(engine) as session:
        visual_qualification.record_success(session,sid,bound,result,now=datetime.now(timezone.utc),reason=reason)
        session.commit()


def _persist_unverified_qualification(sid, client_id, reason):
    from ..clientflow_rd_qualification_binding import close_unsuccessful_probe
    try:
        with Session(engine) as session:
            closed = close_unsuccessful_probe(session, sid, client_id, probe_reason=reason,
                                               now=datetime.now(timezone.utc))
            session.commit()
        if closed:
            logger.info("machine_graphical_qualification_closed client_id=%s", client_id)
    except Exception as exc:
        # The expiry reconciler also covers a failed finalization or process restart.
        logger.info("machine_graphical_qualification_close_pending client_id=%s reason=%s",
                    client_id, type(exc).__name__)


def _expire_graphical_qualification_sessions():
    from ..clientflow_rd_qualification_binding import expire_graphical_probes
    with Session(engine) as session:
        closed = expire_graphical_probes(session, now=datetime.now(timezone.utc))
        session.commit()
    if closed:
        logger.info("machine_graphical_qualification_expired count=%s", closed)


async def _run_visual_qualification(channel,runtime_commit):
    challenge = visual_qualification.Challenge()
    sid = None
    reason = visual_qualification.REASON
    try:
        if CONTROL_AGENTS.get(channel.client_id) is not channel:
            return
        if not await asyncio.to_thread(_remote_desktop_agent_channel_valid,channel):
            return
        reserved = await asyncio.to_thread(_reserve_visual_qualification,channel,runtime_commit,challenge)
        if reserved is None:
            return
        payload,bound,reason = reserved
        sid = payload["session_id"]
        challenge=visual_qualification.Challenge(payload["marker"])
        queue = asyncio.Queue(maxsize=2)
        VISUAL_QUALIFICATION_PROBES[sid] = (channel,queue)
        if CONTROL_AGENTS.get(channel.client_id) is not channel:
            return
        await asyncio.wait_for(_send_agent(channel,payload),timeout=5)
        reply = await asyncio.wait_for(queue.get(),timeout=60)
        result = challenge.verify(reply,sid)
        if (CONTROL_AGENTS.get(channel.client_id) is not channel
                or not await asyncio.to_thread(_remote_desktop_agent_channel_valid,channel)
                or CONTROL_AGENTS.get(channel.client_id) is not channel):
            return
        await asyncio.to_thread(_persist_visual_qualification,sid,bound,result,reason)
        logger.info("machine_visual_shout_verified client_id=%s",channel.client_id)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.info("machine_visual_shout_pending client_id=%s reason=%s",channel.client_id,type(exc).__name__)
    finally:
        if sid is not None:
            try:
                await asyncio.to_thread(_persist_unverified_qualification, sid,
                    channel.client_id, reason)
            finally:
                VISUAL_QUALIFICATION_PROBES.pop(sid,None)


async def visual_qualification_tick():
    if GRAPHICAL_QUALIFICATION_LOCK.locked():
        return
    async with GRAPHICAL_QUALIFICATION_LOCK:
        await _visual_qualification_tick()


async def _visual_qualification_tick():
    global VISUAL_QUALIFICATION_CURSOR
    from .. import clientflow_machine_install as machine
    from ..clientflow_fleet_successor_planning import MAX_REVIEW_CLIENTS
    runtime = os.environ.get("RENDER_GIT_COMMIT","")
    if (not IS_PRODUCTION or os.environ.get("DATABASE_URL") != machine.DB_URL
            or not re.fullmatch(r"[a-f0-9]{40}",runtime)):
        return
    async with LOCK:
        if len(CONTROL_AGENTS) > MAX_REVIEW_CLIENTS or VISUAL_QUALIFICATION_PROBES:
            return
        ordered = sorted(CONTROL_AGENTS)
        selected = ([cid for cid in ordered if cid > VISUAL_QUALIFICATION_CURSOR]
            + [cid for cid in ordered if cid <= VISUAL_QUALIFICATION_CURSOR])[:4]
        if not selected:
            return
        VISUAL_QUALIFICATION_CURSOR = selected[-1]
        channels = [CONTROL_AGENTS[cid] for cid in selected]
    # The durable reviewed exercise permits at most one client. Do not start
    # parallel deliberate graphical tests across the fleet.
    for channel in channels:
        await _run_visual_qualification(channel,runtime)


# The machine browser is a separate, server-reserved principal. It is not
# inserted in BROWSERS and cannot acquire a human ticket, session or MFA grant.
FUNCTIONAL_QUALIFICATION_JOBS = {}
FUNCTIONAL_QUALIFICATION_CURSOR = 0
FUNCTIONAL_FAILURE_PHASES = frozenset({"admission","order","assets","worker_socket",
    "browser_key","root_lease","browser_open","relay_open","functional_exercise",
    "browser_cleanup","root_cleanup"})


@dataclass
class FunctionalRdpJob:
    channel: AgentChannel
    session_id: str
    request_id: str
    bound: dict
    grant_sha256: str
    deadline: float
    grant_used: bool = False
    tunnel_id: str | None = None
    failed: bool = False
    transport_verified: bool = False
    transport_closed: asyncio.Event = field(default_factory=asyncio.Event)
    reply: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=1))
    reply_received: bool = False
    checked_at: float = -1.0
    check_result: bool = False
    assets: dict | None = None
    asset_delivered: bool = False
    media_first: dict | None = None
    media_last: dict | None = None
    media_closed_at: datetime | None = None
    transport_retired_at: datetime | None = None
    transport_retired_mono: float | None = None
    control_read_until: float = 0.0

    @property
    def client_id(self):
        return self.channel.client_id

    def owned(self):
        return (not self.failed and time.monotonic() < self.deadline
                and FUNCTIONAL_QUALIFICATION_JOBS.get(self.session_id) is self
                and CONTROL_AGENTS.get(self.client_id) is self.channel
                and self.bound["client_id"] == self.client_id
                and self.bound["credential_id"] == self.channel.credential_id
                and self.bound["token_version"] == self.channel.token_version)

    def completion_owned(self):
        # Receipt-only authority. Never use this for assets, relays or media.
        retired=self.transport_retired_mono
        return (not self.failed and self.transport_verified and self.transport_closed.is_set()
                and self.transport_retired_at is not None and retired is not None
                and retired<=self.deadline
                and retired<=time.monotonic()<=retired+functional_qualification.CLEANUP_RECEIPT_SECONDS
                and FUNCTIONAL_QUALIFICATION_JOBS.get(self.session_id) is self
                and CONTROL_AGENTS.get(self.client_id) is self.channel
                and self.bound["client_id"]==self.client_id
                and self.bound["credential_id"]==self.channel.credential_id
                and self.bound["token_version"]==self.channel.token_version)

    def valid(self):
        if not self.owned():
            return False
        now = time.monotonic()
        # A bounded, short authorization cache; channel replacement always
        # invalidates immediately, and durable completion rechecks without it.
        if self.checked_at < 0 or now - self.checked_at >= 10:
            self.check_result = _functional_binding_valid(self)
            self.checked_at = time.monotonic()
            if not self.check_result:
                self.failed = True
        return self.check_result and self.owned()

    def matches_credential(self, credential_id, token_version):
        return (self.owned() and str(self.channel.credential_id) == str(credential_id)
                and type(token_version) is int and self.channel.token_version == token_version)

    def matches_grant(self, grant):
        return (self.owned() and not self.grant_used and isinstance(grant, str)
                and re.fullmatch(r"[A-Za-z0-9_-]{43}", grant) is not None
                and secrets.compare_digest(hashlib.sha256(grant.encode("ascii")).hexdigest(),
                                           self.grant_sha256))


def coordinated_control_read_ready(client_id):
    """Content-free scheduling hint on already authenticated Status responses.

    No DB read, user token, viewer identity or additional authority. The
    current Status credential must still pass the private read endpoint.
    A restarted process or retired/replaced RD job immediately loses the hint.
    """
    now=time.monotonic()
    return any(job.client_id==client_id and job.owned()
               and job.transport_verified and not job.transport_closed.is_set()
               and now<job.control_read_until
               for job in tuple(FUNCTIONAL_QUALIFICATION_JOBS.values()))


def _coordinated_agent_job(session, client_id, session_id, request_id, grant, token):
    """Reuse the already consumed order grant only for its live media lane."""
    credential = verify_remote_desktop_agent_token(session, token, client_id=client_id)
    job = FUNCTIONAL_QUALIFICATION_JOBS.get(session_id)
    if (job is None or job.client_id != client_id or not job.grant_used
            or not job.transport_verified or request_id != job.request_id
            or not job.matches_credential(credential.id, int(credential.token_version))
            or not isinstance(grant, str) or re.fullmatch(r"[A-Za-z0-9_-]{43}", grant) is None
            or not secrets.compare_digest(hashlib.sha256(grant.encode("ascii")).hexdigest(),
                                          job.grant_sha256)):
        # Token verification above has already succeeded. Do not log
        # unauthenticated attempts, credentials, grant or order identity.
        logger.warning("clientflow_coordinated_agent_denied stage=order_binding")
        raise ValueError("Coordinated agent order differs")
    return job


def _coordinated_request_shape(value):
    if not isinstance(value, dict):
        raise ValueError("Invalid coordinated request")
    operation = value.get("operation")
    if operation in ("admit", "close"):
        expected = {"operation"}
    elif operation in ("heartbeat", "leave"):
        expected = {"operation", "viewer_id", "source"}
    elif operation == "media":
        expected = {"operation", "viewer_id", "name"}
    else:
        raise ValueError("Invalid coordinated operation")
    if set(value) != expected or any(not isinstance(v, str) or not 0 < len(v) <= 128
                                     for v in value.values()):
        raise ValueError("Invalid coordinated request")
    return operation


def _coordinated_agent_operation(client_id, session_id, request_id, grant, token, value):
    from .. import clientflow_coordinated_viewer as lane
    operation = _coordinated_request_shape(value)
    with Session(engine) as session:
        job = _coordinated_agent_job(session, client_id, session_id, request_id, grant, token)
        now = datetime.now(timezone.utc)
        sampled_mono=time.monotonic()
        hint_seconds=0
        if operation == "admit":
            lane.admit(session, job, now=now)
            result = {"admitted": True}
        elif operation == "close":
            # The exact authenticated job owns only its own viewer identities.
            # Cleanup must not require current media eligibility or exclusive
            # viewing: a foreign viewer or changed media binding is precisely
            # when its old lane must be retired. Admission/read stay fenced.
            lane.close(session, client_id, session_id, now=now)
            result = {"closed": True}
        elif operation == "heartbeat":
            result = lane.heartbeat(session, job, value["viewer_id"], value["source"], now=now)
            if (result["generation_state"]=="running"
                    and value["source"].startswith("desktop_visible:")
                    and lane.root_id(value["viewer_id"])!=value["viewer_id"]):
                hint_seconds=lane.control_room_window(
                    lane.viewer_rows(session,client_id,session_id),value["viewer_id"],
                    value["source"],result["generation_state"],now=now)
        elif operation == "leave":
            result = lane.leave(session, job, value["viewer_id"], value["source"], now=now)
        else:
            result = lane.read_live_media(session, job, value["viewer_id"], value["name"], now=now)
        if not job.owned():
            if operation == "media":
                logger.warning("clientflow_coordinated_media_denied stage=order_retired")
            raise ValueError("Coordinated agent order retired")
        try:
            session.commit()
        except Exception:
            if operation == "media":
                logger.warning("clientflow_coordinated_media_denied stage=commit")
            raise
        # Publish only after the actual viewer mutation committed. A media
        # segment read neither creates nor extends a scheduling hint.
        if operation!="media":
            job.control_read_until=sampled_mono+hint_seconds if hint_seconds>0 else 0.0
    if operation == "media":
        return result
    return json.dumps(result, separators=(",", ":"), ensure_ascii=True).encode("ascii"), "application/json"


def _retire_coordinated_agent_lane(client_id, session_id):
    from .. import clientflow_coordinated_viewer as lane
    with Session(engine) as session:
        lane.close(session, client_id, session_id, now=datetime.now(timezone.utc))
        session.commit()


@router.post("/remote-desktop-agent/clients/{client_id}/native-qualification/{session_id}/coordinated")
async def coordinated_agent_request(client_id: int, session_id: str, request: Request):
    """Agent only: finite control and current generation media, never a browser token."""
    try:
        if (request.headers.get("origin") is not None
                or request.headers.get("cookie") is not None
                or request.headers.get("content-type") != "application/json"
                or not functional_qualification._uuid(session_id)):
            raise ValueError("Invalid coordinated request")
        raw = bytearray()
        async with asyncio.timeout(3):
            async for chunk in request.stream():
                if len(raw) + len(chunk) > 1024:
                    raise ValueError("Coordinated request exceeds bound")
                raw.extend(chunk)

        def unique(pairs):
            value = dict(pairs)
            if len(value) != len(pairs):
                raise ValueError("Duplicate coordinated request key")
            return value

        value = json.loads(raw, object_pairs_hook=unique)
        data, mime = await run_blocking_transaction(_coordinated_agent_operation,
            client_id, session_id, request.headers.get("x-clientflow-request",""),
            request.headers.get("x-clientflow-qualification",""),
            _extract_agent_bearer(request), value)
        return Response(content=data, media_type=mime, headers={"Cache-Control":"no-store",
            "X-Content-Type-Options":"nosniff"})
    except Exception:
        raise HTTPException(403,"Coordinated machine request denied") from None


def _functional_binding_valid(job):
    try:
        if not _remote_desktop_agent_channel_valid(job.channel):
            return False
        with Session(engine) as session:
            now = datetime.now(timezone.utc)
            row = session.get(RemoteDesktopSession, job.session_id)
            if (not functional_qualification.is_functional_probe(row)
                    or row.client_id != job.client_id
                    or row.status not in {"authorized", "connected"}
                    or functional_qualification.utc(row.expires_at) <= now):
                return False
            return functional_qualification.functional_context(session, job.client_id,
                runtime_commit=job.bound["runtime_commit"], now=now, execution=True) == job.bound
    except Exception:
        return False


def _receive_functional_qualification(channel, message):
    if message.get("type") not in {"native_rdp_functional_result", "native_rdp_functional_error"}:
        return False
    sid = message.get("session_id")
    job = FUNCTIONAL_QUALIFICATION_JOBS.get(sid) if isinstance(sid, str) else None
    if job is None or job.channel is not channel or not (job.owned() or job.completion_owned()):
        return True
    if job.reply_received:
        job.failed = True
        return True
    job.reply_received = True
    expected = {"type", "session_id", "request_id"}
    if message.get("type") == "native_rdp_functional_result":
        expected.add("result")
        valid_phase = True
    else:
        expected.add("phase")
        valid_phase = (isinstance(message.get("phase"),str)
                       and message["phase"] in FUNCTIONAL_FAILURE_PHASES)
    if (not valid_phase or set(message) != expected or message.get("request_id") != job.request_id
            or len(json.dumps(message, ensure_ascii=True)) > 8192):
        job.failed = True
        job.reply.put_nowait({"type": "native_rdp_functional_error"})
    else:
        job.reply.put_nowait(message)
    return True


def _reserve_functional_qualification(channel, runtime_commit):
    with Session(engine) as session:
        now = datetime.now(timezone.utc)
        reserved = functional_qualification.reserve_functional(session, channel.client_id,
            credential_id=channel.credential_id, token_version=channel.token_version,
            runtime_commit=runtime_commit, now=now)
        if reserved is None:
            return None
        if not authorize_native_rdp_client(channel.client_id, force=True):
            session.rollback()
            return None
        from ..clientflow_native_rdp_assets import read_archive
        _,metadata=read_archive()
        session.commit()
        return *reserved,metadata


def _persist_functional_qualification(job, result):
    # Split the optional coordinated observation from the independent RD proof.
    if not job.completion_owned() or not isinstance(result,dict):
        raise ValueError("Functional completion authority unavailable")
    result=dict(result)
    if not isinstance(result.get("browser"),dict):
        raise ValueError("Missing functional browser result")
    browser=dict(result["browser"])
    coordinated=browser.pop("coordinated",None)
    result["browser"]=browser
    with Session(engine) as session:
        functional_qualification.record_functional_success(session, job.session_id, job.bound, result,
            credential_id=job.channel.credential_id, token_version=job.channel.token_version,
            now=datetime.now(timezone.utc),transport_retired_at=job.transport_retired_at)
        if not job.completion_owned():
            raise ValueError("Functional completion authority retired")
        session.commit()
    if coordinated is None:
        logger.warning("machine_coordinated_browser_pending stage=browser_missing")
    else:
        from .. import clientflow_coordinated_viewer as lane
        stage = "transaction"
        try:
            with Session(engine) as session:
                lane.record_browser_receipt(session, job.session_id, job.bound, coordinated,
                                            now=datetime.now(timezone.utc))
                stage = "completion_authority"
                if not job.completion_owned():
                    raise ValueError("Coordinated completion authority retired")
                stage = "commit"
                session.commit()
        except Exception as exc:
            # One content-free reason per attempt. Never log the exception
            # text, request body, identifiers or raw browser observations.
            if isinstance(exc, lane.ReceiptRejected):
                stage = exc.stage
            logger.warning("machine_coordinated_browser_pending stage=%s", stage)
        else:
            logging.getLogger("uvicorn.error").info("machine_coordinated_browser_recorded")
    # Persist optional media overlap only after the independent verified RD
    # proof is committed. A failed observation cannot undo that proof.
    if job.media_first is not None and job.media_last is not None:
        from .. import clientflow_qualification_media_overlap as overlap
        try:
            with Session(engine) as session:
                overlap.record(session, job.session_id, job.bound, job.media_first, job.media_last,
                               job.media_closed_at, now=datetime.now(timezone.utc))
                session.commit()
        except Exception as exc:
            logger.info("machine_native_rdp_media_overlap_pending reason=%s", type(exc).__name__)
    # All available committed journal results are ready for a fresh read.
    from ..clientflow_qualification_evidence_snapshot import request_refresh
    request_refresh()


async def _run_functional_qualification(channel, runtime_commit):
    from .native_rdp_tunnel import close_native_rdp_session
    job = None
    sid = None
    try:
        if (CONTROL_AGENTS.get(channel.client_id) is not channel
                or not await asyncio.to_thread(_remote_desktop_agent_channel_valid, channel)):
            return
        reserved = await asyncio.to_thread(_reserve_functional_qualification, channel, runtime_commit)
        if reserved is None:
            return
        payload, bound, asset_metadata = reserved
        sid = payload["session_id"]
        remaining = (datetime.fromisoformat(payload["expires_at"]) - datetime.now(timezone.utc)).total_seconds()
        if not 0 < remaining <= functional_qualification.FUNCTIONAL_SECONDS:
            return
        grant = secrets.token_urlsafe(32)
        job = FunctionalRdpJob(channel, payload["session_id"], payload["request_id"], bound,
            hashlib.sha256(grant.encode("ascii")).hexdigest(), time.monotonic()+remaining,
            assets=asset_metadata)
        if CONTROL_AGENTS.get(channel.client_id) is not channel or FUNCTIONAL_QUALIFICATION_JOBS:
            return
        FUNCTIONAL_QUALIFICATION_JOBS[job.session_id] = job
        await asyncio.wait_for(_send_agent(channel, {"type": "native_rdp_functional_start",
            **payload, **asset_metadata, "browser_grant": grant}), timeout=5)
        del grant
        try:
            reply = await asyncio.wait_for(job.reply.get(),timeout=max(0,job.deadline-time.monotonic()))
        except asyncio.TimeoutError:
            if not job.completion_owned():
                return
            reply = await asyncio.wait_for(job.reply.get(),timeout=max(0,
                job.transport_retired_mono+functional_qualification.CLEANUP_RECEIPT_SECONDS-time.monotonic()))
        if reply.get("type") != "native_rdp_functional_result" or not (job.owned() or job.completion_owned()):
            phase=reply.get("phase")
            if isinstance(phase,str) and phase in FUNCTIONAL_FAILURE_PHASES:
                logger.info("machine_native_rdp_functional_pending client_id=%s phase=%s",
                            channel.client_id,phase)
            return
        if not job.transport_closed.is_set():
            await asyncio.wait_for(job.transport_closed.wait(),timeout=min(12,max(0,job.deadline-time.monotonic())))
        if (not job.completion_owned()
                or not await asyncio.to_thread(_remote_desktop_agent_channel_valid,job.channel)
                or not job.completion_owned()):
            return
        await asyncio.to_thread(_persist_functional_qualification, job, reply["result"])
        logger.info("machine_native_rdp_functional_verified client_id=%s",channel.client_id)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.info("machine_native_rdp_functional_pending client_id=%s reason=%s",
                    channel.client_id,type(exc).__name__)
    finally:
        try:
            if job is not None and FUNCTIONAL_QUALIFICATION_JOBS.get(job.session_id) is job:
                job.failed = True
                try:
                    await asyncio.to_thread(_retire_coordinated_agent_lane, channel.client_id, job.session_id)
                except Exception as exc:
                    logger.info("machine_coordinated_viewer_cleanup_pending client_id=%s reason=%s",
                                channel.client_id,type(exc).__name__)
                try:
                    await close_native_rdp_session(channel.client_id,job.session_id)
                    if CONTROL_AGENTS.get(channel.client_id) is channel:
                        await asyncio.wait_for(_send_agent(channel,{"type":"native_rdp_functional_cancel",
                            "session_id":job.session_id,"request_id":job.request_id}),timeout=3)
                except Exception as exc:
                    logger.info("machine_native_rdp_functional_cleanup_pending client_id=%s reason=%s",
                                channel.client_id,type(exc).__name__)
        finally:
            try:
                if sid is not None:
                    await asyncio.to_thread(_persist_unverified_qualification, sid,
                        channel.client_id, functional_qualification.FUNCTIONAL_REASON)
            finally:
                if job is not None and FUNCTIONAL_QUALIFICATION_JOBS.get(job.session_id) is job:
                    FUNCTIONAL_QUALIFICATION_JOBS.pop(job.session_id,None)


async def functional_qualification_tick():
    if GRAPHICAL_QUALIFICATION_LOCK.locked():
        return
    async with GRAPHICAL_QUALIFICATION_LOCK:
        await _functional_qualification_tick()


async def _functional_qualification_tick():
    global FUNCTIONAL_QUALIFICATION_CURSOR
    from .. import clientflow_machine_install as machine
    from ..clientflow_fleet_successor_planning import MAX_REVIEW_CLIENTS
    runtime = os.environ.get("RENDER_GIT_COMMIT","")
    if (not IS_PRODUCTION or os.environ.get("DATABASE_URL") != machine.DB_URL
            or not re.fullmatch(r"[a-f0-9]{40}",runtime)):
        return
    await asyncio.to_thread(_expire_graphical_qualification_sessions)
    async with LOCK:
        if (len(CONTROL_AGENTS)>MAX_REVIEW_CLIENTS or FUNCTIONAL_QUALIFICATION_JOBS
                or VISUAL_QUALIFICATION_PROBES):
            return
        ordered = sorted(CONTROL_AGENTS)
        selected = ([cid for cid in ordered if cid>FUNCTIONAL_QUALIFICATION_CURSOR]
            + [cid for cid in ordered if cid<=FUNCTIONAL_QUALIFICATION_CURSOR])[:4]
        if not selected:
            return
        FUNCTIONAL_QUALIFICATION_CURSOR = selected[-1]
        channels = [CONTROL_AGENTS[cid] for cid in selected]
    # At most the exact reviewed exercise is eligible; no simultaneous
    # machine RDP sessions or fleet-wide graphical workload.
    for channel in channels:
        await _run_functional_qualification(channel,runtime)


@router.get("/remote-desktop-agent/clients/{client_id}/native-qualification/{session_id}/assets")
async def functional_browser_assets(client_id:int,session_id:str,request:Request):
    from ..clientflow_native_rdp_assets import read_archive
    if request.headers.get("origin") is not None:
        raise HTTPException(403,"Machine qualification assets denied")
    try:
        with Session(engine) as session:
            credential=verify_remote_desktop_agent_token(session,_extract_agent_bearer(request),client_id=client_id)
        job=FUNCTIONAL_QUALIFICATION_JOBS.get(session_id)
        grant=request.headers.get("x-clientflow-qualification","")
        if (job is None or job.client_id!=client_id
                or not job.matches_credential(credential.id,int(credential.token_version))
                or not job.matches_grant(grant) or not job.valid() or job.asset_delivered):
            raise ValueError("Machine job differs")
        # No await before claiming the one finite archive delivery.
        job.asset_delivered=True
        raw,metadata=await asyncio.to_thread(read_archive)
        if metadata!=job.assets or not job.matches_grant(grant) or not job.owned():
            job.failed=True
            raise ValueError("Machine browser build differs")
        return Response(content=raw,media_type="application/octet-stream",headers={"Cache-Control":"no-store"})
    except Exception:
        raise HTTPException(403,"Machine qualification assets denied") from None


async def _handle_file_agent_message(client_id: int, message: dict[str, Any]) -> None:
    message_type = str(message.get("type") or "")
    session_id = str(message.get("session_id") or "")
    transfer_id = str(message.get("transfer_id") or "")

    if session_id and message_type in {
        "file_download_offer", "file_download_chunk", "file_download_complete",
        "file_upload_result", "file_operation_result", "file_list_result",
    }:
        await _send_browser(session_id, client_id, {"type": "file_activity", "operation": message_type})

    if transfer_id and (session_id, transfer_id) in UPLOAD_ACKS and message_type in {"file_upload_result", "file_error"}:
        await UPLOAD_ACKS[(session_id, transfer_id)].put(message)
        return

    if message_type == "file_list_result":
        queue = OPERATION_EXPECTATIONS.get(session_id)
        show_hidden = False
        if queue and queue[0].frontend_type == "file_list_result":
            show_hidden = queue.popleft().show_hidden
        path = str(message.get("path") or "")
        if path == ".":
            path = ""
        await _send_browser(session_id, client_id, {
            "type": "file_list_result",
            "ok": True,
            "path": path,
            "display_path": f"{REMOTE_DESKTOP_HOME_PATH}/{path}" if path else REMOTE_DESKTOP_HOME_PATH,
            "home_path": REMOTE_DESKTOP_HOME_PATH,
            "parent_path": _parent_path(path),
            "shortcuts": [],
            "entries": _map_file_entries(message.get("entries"), show_hidden=show_hidden),
            "show_hidden": show_hidden,
            "truncated": bool(message.get("truncated")),
        })
        return

    if message_type == "file_download_offer":
        state = DOWNLOADS.get(transfer_id)
        if state is None:
            return
        state.relative_path = str(message.get("path") or "")
        state.filename = Path(state.relative_path).name or "download.bin"
        state.expected_size = int(message.get("size_bytes", 0) or 0)
        if state.expected_size < 0 or state.expected_size > MAX_TRANSFER_BYTES:
            DOWNLOADS.pop(transfer_id, None)
            state.path.unlink(missing_ok=True)
            await _send_browser(session_id, client_id, {"type": "file_download_result", "ok": False, "message": "Filen er for stor"})
            return
        await _send_browser(session_id, client_id, {
            "type": "file_download_result", "ok": True, "status": "uploading",
            "message": "Klient-agenten sender filen til backend...",
        })
        return

    if message_type == "file_download_chunk":
        state = DOWNLOADS.get(transfer_id)
        if state is None:
            return
        try:
            offset = int(message.get("offset", -1))
            if offset != state.received:
                raise ValueError("Downloadchunk har forkert offset")
            payload = base64.b64decode(str(message.get("data") or ""), validate=True)
            if (
                not payload
                or state.received + len(payload) > MAX_TRANSFER_BYTES
                or (state.expected_size is not None and state.received + len(payload) > state.expected_size)
            ):
                raise ValueError("Downloadchunk er ugyldig")
            with state.path.open("ab") as handle:
                handle.write(payload)
            state.digest.update(payload)
            state.received += len(payload)
        except (ValueError, binascii.Error, OSError) as exc:
            DOWNLOADS.pop(transfer_id, None)
            state.path.unlink(missing_ok=True)
            await _send_browser(session_id, client_id, {"type": "file_download_result", "ok": False, "message": str(exc)[:500]})
        return

    if message_type == "file_download_complete":
        await _finalize_download(client_id, message)
        return

    if message_type in {"file_operation_result", "file_error"}:
        if message_type == "file_error" and transfer_id:
            # A transfer error not consumed by an upload waiter belongs to a download.
            state = DOWNLOADS.pop(transfer_id, None)
            if state:
                state.path.unlink(missing_ok=True)
                await _send_browser(session_id, client_id, {
                    "type": "file_download_result", "ok": False,
                    "message": str(message.get("error") or "Filoverførsel fejlede"),
                })
                return
        queue = OPERATION_EXPECTATIONS.get(session_id)
        if message_type == "file_error" and queue and queue[0].frontend_type == "file_list_result":
            expected = queue.popleft()
            await _send_browser(session_id, client_id, {
                "type": "file_list_result",
                "ok": False,
                "message": str(message.get("error") or "Kunne ikke læse Remote Desktop-filområdet"),
                "entries": [],
                "show_hidden": expected.show_hidden,
            })
            return
        await _handle_operation_result(client_id, session_id, message)


@router.post("/remote-desktop-agent/clients/{client_id}/{channel}/http/open")
async def remote_desktop_agent_http_open(
    client_id: int, channel: str, request: Request,
):
    if channel not in {"control", "input", "files"}:
        raise HTTPException(status_code=404, detail="Ukendt Remote Desktop relay-kanal")
    token = bearer_token(request.headers.get("authorization"))
    credential = await run_blocking_transaction(_rd_agent_credential, token, client_id)
    handler = {"control": remote_desktop_agent_control_ws, "input": remote_desktop_agent_input_ws, "files": remote_desktop_agent_files_ws}[channel]
    relay = await create_relay(
        lambda ws: handler(ws, client_id),
        headers={"authorization": f"Bearer {token}"},
        client_host=(request.client.host if request.client else None),
        scope={"kind": "rd_agent", "client_id": client_id, "channel": channel, "credential_id": credential.id},
    )
    return {"relay_id": relay.relay_id, "transport": "https_long_poll", "channel": channel}


@router.post("/remote-desktop-agent/clients/{client_id}/{channel}/http/{relay_id}/send")
async def remote_desktop_agent_http_send(
    client_id: int, channel: str, relay_id: str, body: RemoteDesktopHttpRelaySendBody, request: Request,
):
    if channel not in {"control", "input", "files"}:
        raise HTTPException(status_code=404, detail="Ukendt Remote Desktop relay-kanal")
    token = bearer_token(request.headers.get("authorization"))
    credential = await run_blocking_transaction(_rd_agent_credential, token, client_id)
    relay = await get_relay(relay_id)
    require_relay_scope(relay, kind="rd_agent", client_id=client_id, channel=channel, credential_id=credential.id)
    raw = json.dumps(body.payload, ensure_ascii=False, separators=(",", ":"))
    maximum = MAX_AGENT_CONTROL_CHARS if channel == "control" else MAX_AGENT_FILE_CHARS
    if len(raw) > maximum:
        raise HTTPException(status_code=413, detail="Remote Desktop relay-meddelelse er for stor")
    await relay.push_from_http(raw)
    return {"ok": True}


@router.get("/remote-desktop-agent/clients/{client_id}/{channel}/http/{relay_id}/poll")
async def remote_desktop_agent_http_poll(
    client_id: int, channel: str, relay_id: str, request: Request,
    timeout_seconds: int = 25,
):
    if channel not in {"control", "input", "files"}:
        raise HTTPException(status_code=404, detail="Ukendt Remote Desktop relay-kanal")
    timeout_seconds = min(30, max(1, int(timeout_seconds)))
    token = bearer_token(request.headers.get("authorization"))
    credential = await run_blocking_transaction(_rd_agent_credential, token, client_id)
    relay = await get_relay(relay_id)
    require_relay_scope(relay, kind="rd_agent", client_id=client_id, channel=channel, credential_id=credential.id)
    return {"messages": await relay.poll_to_http(timeout_seconds), "closed": relay.closed}


@router.websocket("/remote-desktop-agent/clients/{client_id}/control/ws")
async def remote_desktop_agent_control_ws(websocket: WebSocket, client_id: int):
    await websocket.accept()
    credential = await _authenticate_agent_websocket(websocket, client_id)
    if credential is None:
        return
    channel = AgentChannel(client_id=client_id, credential_id=credential.id, token_version=int(credential.token_version), websocket=websocket)
    await _register_agent_channel(client_id, "control", channel)
    receive_task = None
    next_auth_recheck = time.monotonic() + REMOTE_DESKTOP_AGENT_AUTH_RECHECK_SECONDS
    try:
        receive_task = asyncio.create_task(websocket.receive_text())
        while True:
            timeout = max(0.0, next_auth_recheck - time.monotonic())
            done, _ = await asyncio.wait({receive_task}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
            if receive_task not in done:
                if (not await run_blocking_transaction(_remote_desktop_agent_channel_valid, channel)
                        or CONTROL_AGENTS.get(client_id) is not channel):
                    await _close_with_reason(websocket, 4401, "Remote Desktop credential er ikke længere gyldigt")
                    return
                next_auth_recheck = time.monotonic() + REMOTE_DESKTOP_AGENT_AUTH_RECHECK_SECONDS
                continue
            raw = receive_task.result()
            receive_task = asyncio.create_task(websocket.receive_text())
            if time.monotonic() >= next_auth_recheck:
                if (not await run_blocking_transaction(_remote_desktop_agent_channel_valid, channel)
                        or CONTROL_AGENTS.get(client_id) is not channel):
                    await _close_with_reason(websocket, 4401, "Remote Desktop credential er ikke længere gyldigt")
                    return
                next_auth_recheck = time.monotonic() + REMOTE_DESKTOP_AGENT_AUTH_RECHECK_SECONDS
            try:
                decoded = decode_json_message(raw, max_chars=MAX_AGENT_CONTROL_CHARS)
            except ProtocolError as exc:
                if exc.close_code:
                    await _close_with_reason(websocket, exc.close_code, exc.message)
                    return
                continue
            if (not _receive_functional_qualification(channel,decoded.payload)
                    and not _receive_visual_qualification(channel,decoded.payload)):
                await _handle_control_agent_message(client_id, credential.id, decoded.payload,
                                                    control_websocket=websocket)
    except WebSocketDisconnect:
        pass
    finally:
        if receive_task is not None and not receive_task.done():
            receive_task.cancel()
            try:
                await receive_task
            except asyncio.CancelledError:
                pass
        await _unregister_agent_channel(client_id, "control", websocket)


@router.websocket("/remote-desktop-agent/clients/{client_id}/input/ws")
async def remote_desktop_agent_input_ws(websocket: WebSocket, client_id: int):
    """Authenticated input-only agent lane, isolated from multi-MB JPEG sends."""
    await websocket.accept()
    credential = await _authenticate_agent_websocket(websocket, client_id)
    if credential is None:
        return
    channel = AgentChannel(client_id=client_id, credential_id=credential.id,
                           token_version=int(credential.token_version), websocket=websocket)
    await _register_agent_channel(client_id, "input", channel)
    receive_task = None
    next_auth_recheck = time.monotonic() + REMOTE_DESKTOP_AGENT_AUTH_RECHECK_SECONDS
    try:
        receive_task = asyncio.create_task(websocket.receive_text())
        while True:
            timeout = max(0.0, next_auth_recheck - time.monotonic())
            done, _ = await asyncio.wait({receive_task}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
            if receive_task not in done:
                if (not await run_blocking_transaction(_remote_desktop_agent_channel_valid, channel)
                        or INPUT_AGENTS.get(client_id) is not channel):
                    await _close_with_reason(websocket, 4401, "Remote Desktop credential er ikke længere gyldigt")
                    return
                next_auth_recheck = time.monotonic() + REMOTE_DESKTOP_AGENT_AUTH_RECHECK_SECONDS
                continue
            raw = receive_task.result()
            receive_task = asyncio.create_task(websocket.receive_text())
            if time.monotonic() >= next_auth_recheck:
                if (not await run_blocking_transaction(_remote_desktop_agent_channel_valid, channel)
                        or INPUT_AGENTS.get(client_id) is not channel):
                    await _close_with_reason(websocket, 4401, "Remote Desktop credential er ikke længere gyldigt")
                    return
                next_auth_recheck = time.monotonic() + REMOTE_DESKTOP_AGENT_AUTH_RECHECK_SECONDS
            try:
                decoded = decode_json_message(raw, max_chars=MAX_BROWSER_MESSAGE_CHARS)
            except ProtocolError as exc:
                if exc.close_code:
                    await _close_with_reason(websocket, exc.close_code, exc.message)
                    return
                continue
            # Never allow frame injection or file operations through the input lane.
            if decoded.type not in {"input_ready", "input_result", "error"}:
                await _close_with_reason(websocket, 4400, "Ukendt inputkanal-meddelelse")
                return
            await _handle_control_agent_message(client_id, credential.id, decoded.payload, input_websocket=websocket)
    except WebSocketDisconnect:
        pass
    finally:
        if receive_task is not None and not receive_task.done():
            receive_task.cancel()
            try:
                await receive_task
            except asyncio.CancelledError:
                pass
        await _unregister_agent_channel(client_id, "input", websocket)


@router.websocket("/remote-desktop-agent/clients/{client_id}/files/ws")
async def remote_desktop_agent_files_ws(websocket: WebSocket, client_id: int):
    await websocket.accept()
    credential = await _authenticate_agent_websocket(websocket, client_id)
    if credential is None:
        return
    channel = AgentChannel(client_id=client_id, credential_id=credential.id, token_version=int(credential.token_version), websocket=websocket)
    await _register_agent_channel(client_id, "files", channel)
    receive_task = None
    next_auth_recheck = time.monotonic() + REMOTE_DESKTOP_AGENT_AUTH_RECHECK_SECONDS
    try:
        receive_task = asyncio.create_task(websocket.receive_text())
        while True:
            timeout = max(0.0, next_auth_recheck - time.monotonic())
            done, _ = await asyncio.wait({receive_task}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
            if receive_task not in done:
                if (not await run_blocking_transaction(_remote_desktop_agent_channel_valid, channel)
                        or FILE_AGENTS.get(client_id) is not channel):
                    await _close_with_reason(websocket, 4401, "Remote Desktop credential er ikke længere gyldigt")
                    return
                next_auth_recheck = time.monotonic() + REMOTE_DESKTOP_AGENT_AUTH_RECHECK_SECONDS
                continue
            raw = receive_task.result()
            receive_task = asyncio.create_task(websocket.receive_text())
            if time.monotonic() >= next_auth_recheck:
                if (not await run_blocking_transaction(_remote_desktop_agent_channel_valid, channel)
                        or FILE_AGENTS.get(client_id) is not channel):
                    await _close_with_reason(websocket, 4401, "Remote Desktop credential er ikke længere gyldigt")
                    return
                next_auth_recheck = time.monotonic() + REMOTE_DESKTOP_AGENT_AUTH_RECHECK_SECONDS
            try:
                decoded = decode_json_message(raw, max_chars=MAX_AGENT_FILE_CHARS)
            except ProtocolError as exc:
                if exc.close_code:
                    await _close_with_reason(websocket, exc.close_code, exc.message)
                    return
                continue
            if not _receive_file_qualification(channel, decoded.payload):
                await _handle_file_agent_message(client_id, decoded.payload)
    except WebSocketDisconnect:
        pass
    finally:
        if receive_task is not None and not receive_task.done():
            receive_task.cancel()
            try:
                await receive_task
            except asyncio.CancelledError:
                pass
        await _unregister_agent_channel(client_id, "files", websocket)


async def _browser_file_operation(client_id: int, session_id: str, message: dict[str, Any]) -> None:
    file_agent = FILE_AGENTS.get(client_id)
    if not file_agent:
        await _send_browser(session_id, client_id, {"type": "error", "message": "Remote Desktop-filkanalen er ikke forbundet"})
        return
    message_type = str(message.get("type") or "")
    if message_type == "file_list_request":
        show_hidden = bool(message.get("show_hidden"))
        OPERATION_EXPECTATIONS[session_id].append(OperationExpectation("file_list_result", show_hidden=show_hidden))
        await _send_agent(file_agent, {"type": "file_list_request", "session_id": session_id, "path": _safe_relative_path(message.get("path"))})
        return
    if message_type == "file_download_request":
        transfer_id = uuid.uuid4().hex
        TRANSFER_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = TRANSFER_DIR / f"download-{transfer_id}.part"
        path.touch(mode=0o600, exist_ok=False)
        DOWNLOADS[transfer_id] = DownloadState(transfer_id=transfer_id, client_id=client_id, session_id=session_id, path=path)
        await _send_agent(file_agent, {
            "type": "file_download_request", "session_id": session_id,
            "transfer_id": transfer_id, "path": _safe_relative_path(message.get("path")),
        })
        return
    if message_type == "file_multi_download_request":
        await _send_browser(session_id, client_id, {
            "type": "file_download_result", "ok": False,
            "message": "Multi-download er ikke understøttet af Remote Desktop v2-agenten endnu.",
        })
        return
    if message_type == "file_delete_request":
        OPERATION_EXPECTATIONS[session_id].append(OperationExpectation("file_delete_result"))
        await _send_agent(file_agent, {"type": "file_delete_request", "session_id": session_id, "path": _safe_relative_path(message.get("path"))})
        return
    if message_type == "file_mkdir_request":
        path = _join_relative(message.get("path"), message.get("name"))
        OPERATION_EXPECTATIONS[session_id].append(OperationExpectation("file_mkdir_result"))
        await _send_agent(file_agent, {"type": "file_mkdir_request", "session_id": session_id, "path": path})
        return
    if message_type == "file_rename_request":
        source = _safe_relative_path(message.get("path"))
        destination = _join_relative(_parent_path(source), message.get("new_name"))
        OPERATION_EXPECTATIONS[session_id].append(OperationExpectation("file_rename_result"))
        await _send_agent(file_agent, {
            "type": "file_rename_request", "session_id": session_id,
            "path": source, "new_path": destination,
        })
        return
    if message_type == "file_move_request":
        paths = [_safe_relative_path(item) for item in (message.get("paths") or []) if str(item or "")]
        destination_dir = _safe_relative_path(message.get("destination_path"))
        if not paths:
            await _send_browser(session_id, client_id, {"type": "file_move_result", "ok": False, "message": "Ingen filer valgt"})
            return
        batch_id = uuid.uuid4().hex
        OPERATION_BATCHES[batch_id] = OperationBatch(frontend_type="file_move_result", total=len(paths))
        for source in paths:
            destination = _join_relative(destination_dir, PurePosixPath(source).name)
            OPERATION_EXPECTATIONS[session_id].append(OperationExpectation("file_move_result", batch_id=batch_id))
            await _send_agent(file_agent, {
                "type": "file_move_request", "session_id": session_id,
                "path": source, "destination": destination,
            })
        return


async def _send_browser_input(
    client_id: int, session_id: str, control: AgentChannel, payload: dict[str, Any],
) -> None:
    """Prefer an ACKed input lane, reverting to control on a transport failure.

    A stable ID lets the local privileged input broker suppress replays if the
    socket write succeeded even though the sender reported a connection error.
    """
    payload = {**payload, "session_id": session_id, "input_id": str(uuid.uuid4())}
    input_channel = INPUT_AGENTS.get(client_id)
    if input_channel is not None and session_id in input_channel.ready_sessions:
        try:
            await _send_agent(input_channel, payload)
            return
        except Exception:
            input_channel.ready_sessions.discard(session_id)
            logger.warning("remote_desktop_input_lane_send_failed_using_control client_id=%s", client_id)
    try:
        await _send_agent(control, payload)
    except Exception:
        # A transient agent disconnect must not tear down the browser websocket.
        await _send_browser(session_id, client_id, {
            "type": "error", "message": "Remote Desktop-input kunne ikke leveres. Prøv igen.",
        })


async def _browser_control_message(client_id: int, session_id: str, message: dict[str, Any]) -> None:
    control = CONTROL_AGENTS.get(client_id)
    if not control:
        await _send_browser(session_id, client_id, {"type": "error", "message": "Remote Desktop-controlkanalen er ikke forbundet"})
        return
    message_type = str(message.get("type") or "")
    if message_type == "native_rdp_autologin_cancel":
        browser = await _browser_for_session(session_id, client_id)
        if browser is None:
            return
        # Cancellation remains available for an already bound managed request.
        request_id = message.get("request_id")
        if not request_id or request_id != getattr(browser, "native_rdp_managed_request_id", None):
            return
        bound = browser.native_rdp_managed_channel
        browser.native_rdp_autologin_pending = None
        browser.native_rdp_autologin_expires_at = 0.0
        browser.native_idle = None
        browser.native_rdp_managed_request_id = None
        browser.native_rdp_managed_channel = None
        browser.native_rdp_managed_ready = False
        browser.native_rdp_managed_renewable = False
        from .native_rdp_tunnel import close_native_rdp_session
        await close_native_rdp_session(client_id, session_id)
        if control is bound:
            await _send_agent(control, {"type": "native_rdp_autologin_cancel",
                                        "session_id": session_id, "request_id": request_id})
        return
    if message_type == "native_rdp_autologin_request":
        browser = await _browser_for_session(session_id, client_id)
        if browser is None:
            return
        current, state = _remote_desktop_browser_auth_state(browser)
        if current is None or state != "ok" or not current.is_superadmin:
            await _send_browser(session_id, client_id, {
                "type": "native_rdp_autologin_denied"
            })
            return
        request_id = message.get("request_id")
        public_key = message.get("public_key")
        request_pattern = r"[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}"
        if (not isinstance(request_id, str)
                or not re.fullmatch(request_pattern, request_id)
                or not isinstance(public_key, str)
                or not 80 <= len(public_key) <= 92
                or not re.fullmatch(r"[A-Za-z0-9_-]+", public_key)):
            await _send_browser(session_id, client_id, {
                "type": "native_rdp_autologin_denied"
            })
            return
        now = time.monotonic()
        managed = message.get("managed") is True
        if (not authorize_native_rdp_client(client_id, force=True)
                or (not managed and not native_rdp_pilot_admitted(client_id))):
            await _send_browser(session_id, client_id, {
                "type": "native_rdp_autologin_denied", "request_id": request_id,
            })
            return
        if (getattr(browser, "native_rdp_managed_request_id", None) is not None
                or (browser.native_rdp_autologin_pending is not None
                    and now < browser.native_rdp_autologin_expires_at)):
            await _send_browser(session_id, client_id, {
                "type": "native_rdp_autologin_denied"
            })
            return
        browser.native_rdp_autologin_pending = request_id
        browser.native_rdp_autologin_expires_at = now + (180 if managed else 20)
        if managed:
            browser.native_idle = NativeIdle(request_id, now + NATIVE_IDLE_SECONDS)
            browser.native_rdp_managed_request_id = request_id
            browser.native_rdp_managed_channel = control
            browser.native_rdp_managed_ready = False
            browser.native_rdp_managed_renewable = False
        try:
            await _send_agent(control, {
                "type": "native_rdp_autologin_request",
                "session_id": session_id, "request_id": request_id,
                "public_key": public_key, **({"managed": True} if managed else {}),
            })
        except Exception:
            browser.native_rdp_autologin_pending = None
            browser.native_rdp_autologin_expires_at = 0.0
            if managed:
                browser.native_idle = None
                browser.native_rdp_managed_request_id = None
                browser.native_rdp_managed_channel = None
                browser.native_rdp_managed_ready = False
                browser.native_rdp_managed_renewable = False
            raise
        return
    if message_type in {"start_stream", "stop_stream", "request_frame"}:
        payload = dict(message)
        payload["session_id"] = session_id
        if not bool(payload.get("native", False)):
            width, height = _configured_resolution(client_id)
            payload.setdefault("screen_width", width)
            payload.setdefault("screen_height", height)
        await _send_agent(control, payload)
        return
    if message_type == "mouse":
        browser = await _browser_for_session(session_id, client_id)
        width = browser.screen_width if browser else None
        height = browser.screen_height if browser else None
        if not width or not height:
            width, height = _configured_resolution(client_id)
        for payload in _mouse_sequence(message, width, height):
            await _send_browser_input(client_id, session_id, control, payload)
        return
    if message_type == "key":
        sequence = _input_key_sequence(message.get("key"))
        if not sequence:
            await _send_browser(session_id, client_id, {"type": "error", "message": "Tasten kunne ikke oversættes sikkert"})
            return
        for payload in sequence:
            await _send_browser_input(client_id, session_id, control, payload)
        return
    if message_type == "text":
        await _send_browser_input(client_id, session_id, control, {"type": "text", "text": str(message.get("text") or "")[:1000]})
        return
    if message_type == "shout":
        browser = await _browser_for_session(session_id, client_id)
        if browser is None:
            return
        current, state = _remote_desktop_browser_auth_state(browser)
        if current is None or state != "ok" or not current.is_superadmin:
            return
        browser_id = message.get("request_id")
        if browser_id is not None and not valid_request_id(browser_id):
            return
        now = time.monotonic()
        try:
            duration = max(3, min(30, int(message.get("duration") or 8)))
        except (TypeError, ValueError):
            duration = 8
        pending = ShoutRequest.create(control, browser_id, browser.shout_protocol_channel is control, now, duration)
        text = str(message.get("text") or "").strip()[:120]
        if not text:
            await _send_browser(session_id, client_id, pending.reply(False, "Shout out-beskeden er tom"))
            return
        previous = browser.shout_pending
        if previous is not None and not previous.can_replace(control, now):
            await _send_browser(session_id, client_id, pending.reply(False,
                "En tidligere Shout out afventer stadig kvittering. Ved ældre klienter kan ny forbindelse være nødvendig."))
            return
        browser.shout_lifecycle = None
        browser.shout_evidence = None
        browser.shout_pending = pending
        if pending.correlated:
            binding = await asyncio.to_thread(_shout_evidence_context, client_id, control)
            if (CONTROL_AGENTS.get(client_id) is not control or BROWSERS.get(session_id) is not browser
                    or browser.shout_pending is not pending):
                return
            if binding is not None:
                # The server receipt clock begins immediately before dispatch.
                browser.shout_evidence = (pending, binding, datetime.now(timezone.utc), None)
        try:
            await asyncio.wait_for(_send_agent(control, {
                "type": "shout", "session_id": session_id, "text": text, "duration": duration,
                "shout_request_id": pending.agent_id,
            }), timeout=3.0)
        except Exception:
            # A failed send may already have reached the agent. Keep the
            # pending fence until it expires (or the legacy response drains).
            if browser.shout_pending is pending:
                await _send_browser(session_id, client_id, pending.reply(False,
                    "Shout out kunne ikke leveres sikkert."))
        return


@router.post("/remote-desktop/browser/{client_id}/http/open")
async def remote_desktop_browser_http_open(
    client_id: int, body: RemoteDesktopHttpBrowserOpenBody, request: Request,
):
    principal = await run_blocking_transaction(_get_http_user, request)
    user = _require_superadmin(principal)
    auth_session_binding = _http_browser_session_binding(request, user)
    if not await run_blocking_transaction(_platform_client_accessible, client_id, user):
        raise HTTPException(status_code=404, detail="Klient ikke fundet eller ingen adgang")
    relay = await create_relay(
        lambda ws: remote_desktop_browser_ws(ws, client_id),
        headers={
            "sec-websocket-protocol": f"{body.subprotocol},{body.ticket}",
            "origin": request.headers.get("origin") or "",
            "user-agent": request.headers.get("user-agent") or "",
        },
        client_host=(request.client.host if request.client else None),
        scope={
            "kind": "rd_browser", "client_id": client_id, "user_id": int(user.id),
            "user_token_version": int(getattr(user, "token_version", 0) or 0),
            "auth_session_binding": auth_session_binding,
        },
    )
    return {"relay_id": relay.relay_id, "transport": "https_long_poll"}


@router.post("/remote-desktop/browser/{client_id}/http/{relay_id}/send")
async def remote_desktop_browser_http_send(
    client_id: int, relay_id: str, body: RemoteDesktopHttpRelaySendBody, request: Request,
):
    user = _require_superadmin(await run_blocking_transaction(_get_http_user, request))
    auth_session_binding = _http_browser_session_binding(request, user)
    relay = await get_relay(relay_id)
    require_relay_scope(
        relay, kind="rd_browser", client_id=client_id, user_id=int(user.id),
        user_token_version=int(getattr(user, "token_version", 0) or 0),
        auth_session_binding=auth_session_binding,
    )
    raw = json.dumps(body.payload, ensure_ascii=False, separators=(",", ":"))
    if len(raw) > MAX_BROWSER_MESSAGE_CHARS:
        raise HTTPException(status_code=413, detail="Remote Desktop browser-relay meddelelse er for stor")
    await relay.push_from_http(raw)
    return {"ok": True}


@router.get("/remote-desktop/browser/{client_id}/http/{relay_id}/poll")
async def remote_desktop_browser_http_poll(
    client_id: int, relay_id: str, request: Request, timeout_seconds: int = 25,
):
    user = _require_superadmin(await run_blocking_transaction(_get_http_user, request))
    auth_session_binding = _http_browser_session_binding(request, user)
    relay = await get_relay(relay_id)
    require_relay_scope(
        relay, kind="rd_browser", client_id=client_id, user_id=int(user.id),
        user_token_version=int(getattr(user, "token_version", 0) or 0),
        auth_session_binding=auth_session_binding,
    )
    timeout_seconds = min(30, max(1, int(timeout_seconds)))
    return {"messages": await relay.poll_to_http(timeout_seconds), "closed": relay.closed}


@router.delete("/remote-desktop/browser/{client_id}/http/{relay_id}")
async def remote_desktop_browser_http_close(client_id: int, relay_id: str, request: Request):
    user = _require_superadmin(await run_blocking_transaction(_get_http_user, request))
    auth_session_binding = _http_browser_session_binding(request, user)
    relay = await get_relay(relay_id)
    require_relay_scope(
        relay, kind="rd_browser", client_id=client_id, user_id=int(user.id),
        user_token_version=int(getattr(user, "token_version", 0) or 0),
        auth_session_binding=auth_session_binding,
    )
    await close_relay(relay_id, reason="remote_desktop_browser_http_closed")
    return {"ok": True}


@router.websocket("/remote-desktop/browser/{client_id}/ws")
async def remote_desktop_browser_ws(websocket: WebSocket, client_id: int):
    if not _ws_origin_allowed(websocket):
        await _close_with_reason(websocket, 4403, "Ugyldig WebSocket Origin")
        return
    def authenticate():
        with Session(engine) as session:
            return authenticate_browser_websocket_with_context(
                websocket, client_id=client_id, capability="remote_desktop", session=session
            )
    user, selected_subprotocol, auth_session_binding = await run_blocking_transaction(authenticate)
    if not user:
        await _close_with_reason(websocket, 4401, "Ikke logget ind")
        return
    relay_scope = getattr(websocket, "scope", {})
    if relay_scope.get("kind") == "rd_browser" and (
        relay_scope.get("user_id") != user.id
        or relay_scope.get("user_token_version") != int(user.token_version or 0)
        or relay_scope.get("auth_session_binding") != auth_session_binding
    ):
        await _close_with_reason(websocket, 4403, "ClientFlow-ticket matcher ikke relay-ejeren")
        return
    if not getattr(user, "is_superadmin", False):
        await _close_with_reason(websocket, 4403, "Kun superadmin må åbne fjernskrivebord")
        return
    if not await run_blocking_transaction(_platform_client_accessible, client_id, user):
        await _close_with_reason(websocket, 4404, "Klient ikke fundet eller ingen adgang")
        return
    if user.id is None:
        await _close_with_reason(websocket, 4401, "Bruger mangler database-id")
        return
    if not auth_session_binding:
        await _close_with_reason(websocket, 4401, "Remote Desktop kræver en aktiv login-session")
        return

    await websocket.accept(subprotocol=selected_subprotocol)
    session_id = str(uuid.uuid4())
    def authorize():
        with Session(engine) as db:
            rd_session = authorize_remote_desktop_session(
                db,
                session_id=session_id,
                client_id=client_id,
                user=user,
                source_ip=(websocket.client.host if websocket.client else None),
                user_agent=websocket.headers.get("user-agent"),
            )
            db.commit()
            db.refresh(rd_session)
            return rd_session.expires_at
    try:
        expires_at = await run_blocking_transaction(authorize)
    except asyncio.CancelledError:
        def retire_cancelled_authorization():
            with Session(engine) as db:
                close_remote_desktop_session(db, client_id=client_id, session_id=session_id,
                    actor_user_id=int(user.id), reason="browser_authorization_cancelled")
                db.commit()
        await run_blocking_transaction(retire_cancelled_authorization)
        raise
    except HTTPException as exc:
        await _close_with_reason(websocket, 4404 if exc.status_code == 404 else 4400, str(exc.detail))
        return

    browser = BrowserSession(
        session_id=session_id,
        client_id=client_id,
        websocket=websocket,
        user_id=int(user.id),
        username=user.username,
        user_token_version=int(getattr(user, "token_version", 0) or 0),
        auth_session_binding=auth_session_binding,
        expires_at=expires_at,
    )
    async with LOCK:
        BROWSERS[session_id] = browser
    await _open_session_on_available_channels(browser)
    width, height = await run_blocking_transaction(_configured_resolution, client_id)
    await _send_browser_serialized(browser, {
        "type": "hello",
        "role": "browser",
        "shout_correlation": 1,
        "session_id": session_id,
        "client_id": client_id,
        "agent_connected": _agent_ready(client_id),
        "width": width,
        "height": height,
    })
    if not _agent_ready(client_id):
        await _send_browser_serialized(browser, {"type": "status", "level": "warning", "message": "Venter på Remote Desktop-agentens control- og file-kanaler."})

    activity_lease_task = asyncio.create_task(
        maintain_activity_lease(
            engine,
            client_id=client_id,
            domain="remote_desktop",
            session_id=session_id,
        )
    )
    receive_task = None
    close_reason = "browser_disconnected"
    next_auth_recheck = time.monotonic() + REMOTE_DESKTOP_BROWSER_AUTH_RECHECK_SECONDS
    try:
        receive_task = asyncio.create_task(websocket.receive_text())
        while True:
            idle = browser.native_idle
            due = min(next_auth_recheck, idle.next_check()) if idle else next_auth_recheck
            timeout = max(0.0, due - time.monotonic())
            done, _ = await asyncio.wait(
                {receive_task}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED
            )
            idle = browser.native_idle
            now_mono = time.monotonic()
            if idle and idle.expired(now_mono):
                close_reason = "idle_timeout"
                # Authorization fails before the notice and existing teardown.
                try:
                    await asyncio.wait_for(_send_browser_serialized(browser, {
                        "type": "native_rdp_idle", "phase": "expired",
                        "request_id": idle.request_id,
                    }), timeout=1)
                except (OSError, RuntimeError, asyncio.TimeoutError, WebSocketDisconnect):
                    pass
                await _close_with_reason(websocket, NATIVE_IDLE_CLOSE_CODE, "ClientFlow inaktivitet")
                return
            if idle and not idle.warned and now_mono >= idle.next_check():
                idle.warned = True
                await asyncio.wait_for(_send_browser_serialized(browser, {
                    "type": "native_rdp_idle", "phase": "warning",
                    "request_id": idle.request_id,
                    "seconds": max(1, min(NATIVE_IDLE_WARNING_SECONDS, int(idle.deadline - now_mono + 0.999))),
                }), timeout=3)
            if receive_task not in done:
                if time.monotonic() < next_auth_recheck:
                    continue
                current_user, state = await run_blocking_transaction(_remote_desktop_browser_auth_state, browser)
                if current_user is None:
                    close_reason = state
                    await _close_with_reason(websocket, NATIVE_IDLE_CLOSE_CODE if state == "idle_timeout" else 4401 if state == "login_session_invalid" else 4403, "ClientFlow-sessionen er ikke længere gyldig")
                    return
                user = current_user
                next_auth_recheck = time.monotonic() + REMOTE_DESKTOP_BROWSER_AUTH_RECHECK_SECONDS
                continue

            raw = receive_task.result()
            receive_task = asyncio.create_task(websocket.receive_text())
            if time.monotonic() >= next_auth_recheck:
                current_user, state = await run_blocking_transaction(_remote_desktop_browser_auth_state, browser)
                if current_user is None:
                    close_reason = state
                    await _close_with_reason(websocket, NATIVE_IDLE_CLOSE_CODE if state == "idle_timeout" else 4401 if state == "login_session_invalid" else 4403, "ClientFlow-sessionen er ikke længere gyldig")
                    return
                user = current_user
                next_auth_recheck = time.monotonic() + REMOTE_DESKTOP_BROWSER_AUTH_RECHECK_SECONDS
            try:
                decoded = decode_json_message(
                    raw,
                    allowed_types=BROWSER_MESSAGE_TYPES | {"ping"},
                    max_chars=MAX_BROWSER_MESSAGE_CHARS,
                )
            except ProtocolError as exc:
                if exc.close_code:
                    await _close_with_reason(websocket, exc.close_code, exc.message)
                    return
                await _send_browser_serialized(browser, {"type": "error", "message": exc.message})
                continue
            if decoded.type == "ping":
                await _send_browser_serialized(browser, {"type": "pong", "ts": time.time()})
                continue
            if decoded.type == "native_rdp_user_activity":
                idle = browser.native_idle
                if (idle and set(decoded.payload) == {"type", "request_id"}
                        and idle.request_id == browser.native_rdp_managed_request_id):
                    warned = idle.warned
                    if idle.touch(decoded.payload.get("request_id"), time.monotonic()) and warned:
                        await asyncio.wait_for(_send_browser_serialized(browser, {
                            "type": "native_rdp_idle", "phase": "reset",
                            "request_id": idle.request_id,
                        }), timeout=3)
                continue
            message = dict(decoded.payload)
            message["session_id"] = session_id
            try:
                if decoded.type.startswith("file_"):
                    await _browser_file_operation(client_id, session_id, message)
                else:
                    await _browser_control_message(client_id, session_id, message)
            except HTTPException as exc:
                await _send_browser_serialized(browser, {"type": "error", "message": str(exc.detail)[:500]})
    except WebSocketDisconnect:
        pass
    finally:
        # Invalidate the control-plane session before auxiliary cleanup or DB IO.
        async with LOCK:
            BROWSERS.pop(session_id, None)
        browser.native_rdp_autologin_pending = None
        browser.native_rdp_autologin_expires_at = 0.0
        # Local import avoids the router's existing reverse module dependency.
        from .native_rdp_tunnel import close_native_rdp_session
        await close_native_rdp_session(client_id, session_id)
        # Also stop a managed login that is still preparing and has not opened
        # a native data tunnel yet. Do this before DB or transfer cleanup.
        await _close_session_on_available_channels(browser)
        if receive_task is not None and not receive_task.done():
            receive_task.cancel()
            try:
                await receive_task
            except asyncio.CancelledError:
                pass
        activity_lease_task.cancel()
        try:
            await activity_lease_task
        except asyncio.CancelledError:
            pass
        try:
            def persist_activity_close():
                with Session(engine) as activity_session:
                    end_activity_lease(
                        activity_session,
                        client_id=client_id,
                        domain="remote_desktop",
                        session_id=session_id,
                        reason=close_reason,
                    )
                    activity_session.commit()

            await run_blocking_transaction(persist_activity_close)
        except Exception:
            # Activity leases are auxiliary shared infrastructure; RD cleanup
            # must continue even if presence persistence is temporarily down.
            logger.warning(
                "remote_desktop_activity_lease_close_failed client_id=%s session_id=%s",
                client_id, session_id, exc_info=True,
            )
        browser.pending_frame = None
        if browser.frame_sender and not browser.frame_sender.done():
            browser.frame_sender.cancel()
            try:
                await browser.frame_sender
            except asyncio.CancelledError:
                pass
        _pop_session_operation_state(session_id)
        for transfer_id, state in list(DOWNLOADS.items()):
            if state.session_id == session_id:
                DOWNLOADS.pop(transfer_id, None)
                state.path.unlink(missing_ok=True)
        for transfer_id, transfer in list(TRANSFERS.items()):
            if transfer.session_id == session_id:
                _release_transfer(transfer_id)
        def persist_session_close():
            with Session(engine) as db:
                close_remote_desktop_session(
                    db,
                    client_id=client_id,
                    session_id=session_id,
                    actor_user_id=browser.user_id,
                    reason=close_reason,
                )
                db.commit()
        await run_blocking_transaction(persist_session_close)


async def _wait_upload_ack(session_id: str, transfer_id: str, *, timeout: float = 20.0) -> dict[str, Any]:
    queue = UPLOAD_ACKS[(session_id, transfer_id)]
    try:
        return await asyncio.wait_for(queue.get(), timeout=timeout)
    except asyncio.TimeoutError as exc:
        raise HTTPException(status_code=504, detail="Remote Desktop-agenten kvitterede ikke for filoverførslen") from exc


async def _send_upload_file(
    file_agent: AgentChannel,
    *,
    browser: BrowserSession,
    source: Path,
    filename: str,
    destination_path: str,
    sha256: str,
    size_bytes: int,
) -> str:
    target = _join_relative(destination_path, filename)
    transfer_id = uuid.uuid4().hex
    key = (browser.session_id, transfer_id)
    UPLOAD_ACKS[key] = asyncio.Queue()
    try:
        # keep_both is the safe v2 default. Retry deterministic suffixed names
        # if the isolated file area already contains the target.
        stem = Path(filename).stem
        suffix = Path(filename).suffix
        for attempt in range(0, 101):
            candidate = target if attempt == 0 else _join_relative(destination_path, f"{stem} ({attempt}){suffix}")
            await _send_agent(file_agent, {
                "type": "file_upload_offer",
                "session_id": browser.session_id,
                "transfer_id": transfer_id,
                "path": candidate,
                "size_bytes": size_bytes,
                "sha256": sha256,
            })
            ack = await _wait_upload_ack(browser.session_id, transfer_id)
            if ack.get("type") == "file_upload_result" and ack.get("accepted"):
                target = candidate
                break
            error = str(ack.get("error") or "Remote Desktop-agenten afviste uploaden")
            if "findes allerede" not in error or attempt >= 100:
                raise HTTPException(status_code=409, detail=error)
        offset = 0
        with source.open("rb") as handle:
            while chunk := handle.read(UPLOAD_CHUNK_BYTES):
                await _send_agent(file_agent, {
                    "type": "file_upload_chunk",
                    "session_id": browser.session_id,
                    "transfer_id": transfer_id,
                    "offset": offset,
                    "data": base64.b64encode(chunk).decode("ascii"),
                })
                ack = await _wait_upload_ack(browser.session_id, transfer_id)
                if ack.get("type") != "file_upload_result" or not ack.get("accepted"):
                    raise HTTPException(status_code=502, detail=str(ack.get("error") or "Uploadchunk blev afvist"))
                offset += len(chunk)
        await _send_agent(file_agent, {
            "type": "file_upload_complete",
            "session_id": browser.session_id,
            "transfer_id": transfer_id,
        })
        ack = await _wait_upload_ack(browser.session_id, transfer_id)
        if ack.get("type") != "file_upload_result" or not ack.get("accepted"):
            raise HTTPException(status_code=502, detail=str(ack.get("error") or "Upload kunne ikke afsluttes"))
        return target
    finally:
        UPLOAD_ACKS.pop(key, None)


async def _stage_upload(upload: UploadFile, client_id: int) -> tuple[Path, int, str, str]:
    TRANSFER_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    filename = _safe_filename(upload.filename or "upload.bin")
    path = TRANSFER_DIR / f"upload-{client_id}-{uuid.uuid4().hex}.part"
    size = 0
    digest = hashlib.sha256()
    try:
        with path.open("xb") as handle:
            while True:
                chunk = await upload.read(UPLOAD_CHUNK_BYTES)
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_TRANSFER_BYTES:
                    raise HTTPException(status_code=413, detail="Upload er for stor. Maksimum er 100 MB pr. fil")
                handle.write(chunk)
                digest.update(chunk)
    except Exception:
        path.unlink(missing_ok=True)
        raise
    finally:
        await upload.close()
    return path, size, digest.hexdigest(), filename


@router.post("/remote-desktop/clients/{client_id}/files/upload-multiple")
async def remote_desktop_upload_multiple_files(
    client_id: int,
    request: Request,
    session_id: str = Form(...),
    destination_path: str = Form(""),
    conflict_strategies_json: str = Form(""),
    files: list[UploadFile] = File(...),
):
    user = _require_superadmin(_get_http_user(request))
    browser = await _browser_for_session(session_id, client_id)
    if browser is None or browser.user_id != int(user.id):
        raise HTTPException(status_code=400, detail="Remote Desktop-sessionen er ikke aktiv")
    file_agent = FILE_AGENTS.get(client_id)
    if not file_agent:
        raise HTTPException(status_code=409, detail="Remote Desktop-filkanalen er ikke forbundet")
    destination_path = _safe_relative_path(destination_path)
    _parse_upload_conflict_strategies(conflict_strategies_json, len(files))

    staged: list[tuple[Path, int, str, str]] = []
    total_batch = 0
    try:
        for upload in files:
            item = await _stage_upload(upload, client_id)
            staged.append(item)
            total_batch += item[1]
            if total_batch > MAX_TRANSFER_BYTES:
                raise HTTPException(status_code=413, detail="Samlet upload er for stor. Maksimum er 100 MB i alt")
    except Exception:
        for path, *_ in staged:
            path.unlink(missing_ok=True)
        raise

    completed = 0
    uploaded_paths: list[str] = []
    try:
        for path, size, sha256, filename in staged:
            target = await _send_upload_file(
                file_agent,
                browser=browser,
                source=path,
                filename=filename,
                destination_path=destination_path,
                sha256=sha256,
                size_bytes=size,
            )
            completed += 1
            uploaded_paths.append(target)
    finally:
        for path, *_ in staged:
            path.unlink(missing_ok=True)
    return {
        "ok": True,
        "count": completed,
        "total_size_bytes": total_batch,
        "destination_path": destination_path,
        "paths": uploaded_paths,
        "message": f"{completed} fil(er) uploadet og kvitteret af Remote Desktop-agenten.",
    }


@router.post("/remote-desktop/clients/{client_id}/files/upload")
async def remote_desktop_upload_file(
    client_id: int,
    request: Request,
    session_id: str = Form(...),
    destination_path: str = Form(""),
    conflict_strategy: str = Form("keep_both"),
    file: UploadFile = File(...),
):
    result = await remote_desktop_upload_multiple_files(
        client_id=client_id,
        request=request,
        session_id=session_id,
        destination_path=destination_path,
        conflict_strategies_json=json.dumps([conflict_strategy]),
        files=[file],
    )
    return result


@router.get("/remote-desktop/clients/{client_id}/files/browser-download/{transfer_id}")
def remote_desktop_browser_download(client_id: int, transfer_id: str, request: Request):
    user = _require_superadmin(_get_http_user(request))
    _cleanup_transfers()
    transfer = TRANSFERS.get(transfer_id)
    if transfer is None or transfer.client_id != client_id:
        raise HTTPException(status_code=404, detail="Download-transfer ikke fundet")
    if transfer.owner_user_id != int(user.id):
        raise HTTPException(status_code=403, detail="Download-transfer tilhører en anden session")
    if not transfer.path.exists():
        TRANSFERS.pop(transfer_id, None)
        raise HTTPException(status_code=404, detail="Download-filen findes ikke længere")
    response = FileResponse(
        str(transfer.path),
        media_type="application/octet-stream",
        filename=transfer.filename,
        background=BackgroundTask(_release_transfer, transfer_id),
    )
    response.headers["X-ClientFlow-File-SHA256"] = transfer.sha256
    response.headers["X-ClientFlow-File-Size"] = str(transfer.size_bytes)
    return response


@router.get("/remote-desktop/clients/{client_id}/native-release-eligibility")
def native_release_eligibility(client_id: int, request: Request, response: Response):
    """Explicit superadmin-only inspection; never allocates a native session."""
    from ..native_rdp_admission import ADMITTED_RELEASE_MODES, release_eligibility
    user = _require_superadmin(_get_http_user(request))
    if not _platform_client_accessible(client_id, user):
        raise HTTPException(status_code=404, detail="Klient ikke fundet")
    response.headers["Cache-Control"] = "no-store"
    with Session(engine) as session:
        reason = release_eligibility(session, client_id=client_id)
    return {"client_id": client_id, "release_eligible": reason == "eligible",
            "reason": reason,
            # Advisory capability; the managed request separately authorizes.
            "native_transport_admitted": reason in ADMITTED_RELEASE_MODES}


@router.get("/remote-desktop/clients/{client_id}/status")
def remote_desktop_status(client_id: int, request: Request):
    user = _require_superadmin(_get_http_user(request))
    if not _platform_client_accessible(client_id, user):
        raise HTTPException(status_code=404, detail="Klient ikke fundet")
    width, height = _configured_resolution(client_id)
    with Session(engine) as session:
        status_row = session.exec(
            select(RemoteDesktopAgentStatus).where(RemoteDesktopAgentStatus.client_id == client_id)
        ).first()
    return {
        "client_id": client_id,
        "agent_connected": _agent_ready(client_id),
        "control_connected": client_id in CONTROL_AGENTS,
        "files_connected": client_id in FILE_AGENTS,
        "width": width,
        "height": height,
        "observed_state": status_row.observed_state if status_row else None,
        "agent_version": status_row.agent_version if status_row else None,
        "reported_at": status_row.reported_at if status_row else None,
        "status_payload": status_row.status_payload if status_row else {},
    }
