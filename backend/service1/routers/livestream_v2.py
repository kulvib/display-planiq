"""HTTP boundary for the isolated ClientFlow 1.2 Livestream control plane."""
from __future__ import annotations

import logging
import time

from typing import Any, Optional
import asyncio

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field
from sqlmodel import Session
from starlette.concurrency import run_in_threadpool

from ..blocking_transaction import run_blocking_transaction

from ..auth import get_access_token_session_context, get_current_user_or_client_for_io, oauth2_scheme
from ..db import engine
from ..livestream_wss_admission import PILOT_CLIENT_ID
from ..models import Client, User
from ..realtime_wakeup import current_generation as wake_generation, wait_for_change_async as wait_for_wake_change_async
from ..livestream_v2 import (
    CLIENT_TOKEN_TTL_SECONDS,
    MAX_HLS_FILE_BYTES,
    MAX_HLS_MANIFEST_BYTES,
    TOKEN_ISSUER,
    VIEWER_HEARTBEAT_SECONDS,
    VIEWER_LEASE_SECONDS,
    VIEWER_STOP_GRACE_SECONDS,
    active_viewer_count,
    authenticate_credential,
    claim_command,
    complete_command,
    create_client_token,
    current_generation,
    explicit_stop_latched,
    fail_command,
    generation_started,
    generation_stopped,
    maybe_recover_stale_media,
    reconcile_stopping_generation_from_agent_status,
    renew_command,
    request_restart,
    request_start,
    request_stop,
    require_agent_token,
    update_agent_status,
    viewer_heartbeat,
    viewer_leave,
    write_hls_file,
    safe_hls_filename,
)
from .livestream_media import require_hls_access
from ..livestream_media_capability import issue_livestream_media_capability, TTL_SECONDS as MEDIA_CAPABILITY_TTL_SECONDS
from .. import clientflow_livestream_browser_qualification as browser_qualification
from ..livestream_v2_models import LivestreamV2Command
from datetime import datetime, timezone

router = APIRouter()




class ClaimBody(BaseModel):
    lease_seconds: int = Field(default=60, ge=10, le=300)


class RenewBody(BaseModel):
    claim_token: str = Field(min_length=20, max_length=512)
    lease_seconds: int = Field(default=60, ge=10, le=300)


class CompleteBody(BaseModel):
    claim_token: str = Field(min_length=20, max_length=512)
    result: dict[str, Any] = Field(default_factory=dict)


class FailBody(BaseModel):
    claim_token: str = Field(min_length=20, max_length=512)
    error_code: str = Field(min_length=1, max_length=128)
    error_message: str = Field(default="", max_length=2000)
    retryable: bool = False


class AgentStatusBody(BaseModel):
    schema_version: int
    observed_state: str = Field(min_length=1, max_length=64)
    status_payload: dict[str, Any] = Field(default_factory=dict)
    agent_version: str = Field(min_length=1, max_length=64)
    boot_id: Optional[str] = Field(default=None, max_length=128)


class StoppedBody(BaseModel):
    error_code: Optional[str] = Field(default=None, max_length=128)


class ViewerHeartbeatBody(BaseModel):
    viewer_id: str = Field(min_length=1, max_length=120)
    source: Optional[str] = Field(default=None, max_length=120)


class ViewerLeaveBody(BaseModel):
    viewer_id: str = Field(min_length=1, max_length=120)
    source: Optional[str] = Field(default=None, max_length=120)


class BrowserCommandBody(BaseModel):
    action: str = Field(min_length=1, max_length=64)
    source: Optional[str] = Field(default=None, max_length=120)


def _require_active_platform_client(client: Client) -> None:
    """Check the already authorized inventory row; no second DB lookup."""
    if (
        str(getattr(client, "status", "") or "").lower() != "approved"
        or getattr(client, "deleted_at", None) is not None
    ):
        raise HTTPException(status_code=403, detail="Livestream-klienten er ikke aktiv")


def _require_browser_control_access(user: object, client_id: str) -> Client:
    """Authorize browser control without granting HLS file-write privileges."""
    # First enforce the ordinary client/org read boundary. The legacy
    # require_hls_access(write=True) boundary is intentionally stricter because
    # it protects segment upload/cleanup and only permits the client agent or a
    # superadmin. Browser start/stop is a control operation instead: the active
    # UI contract permits superadmin, same-org admin and same-org bruger.
    client = require_hls_access(user, client_id)
    if (
        getattr(user, "is_superadmin", False)
        or getattr(user, "is_admin", False)
        or getattr(user, "role", None) == "bruger"
    ):
        return client
    raise HTTPException(status_code=403, detail="Du har ikke adgang til at styre Livestream")


def _no_cache(response: Response) -> None:
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"


# Single ASGI event-loop ownership; release reservations even on disconnect.
MAX_HLS_UPLOADS = 8
MAX_HLS_UPLOAD_RESERVED_BYTES = 64 * 1024 * 1024
HLS_UPLOAD_TIMEOUT_SECONDS = 60
_upload_reservations: dict[int, int] = {}


def _upload_capacity(request: Request, maximum: int) -> int:
    raw = request.headers.getlist("content-length")
    if len(raw) > 1:
        raise HTTPException(400, "Ugyldig Content-Length")
    if not raw:
        return maximum
    try:
        size = int(raw[0])
    except ValueError as exc:
        raise HTTPException(400, "Ugyldig Content-Length") from exc
    if not 0 < size <= maximum:
        raise HTTPException(413, "Livestreamfil er tom eller for stor")
    return size


def _reserve_upload(client_id: int, size: int) -> None:
    if (client_id in _upload_reservations or len(_upload_reservations) >= MAX_HLS_UPLOADS
            or sum(_upload_reservations.values()) + size > MAX_HLS_UPLOAD_RESERVED_BYTES):
        raise HTTPException(429, "Livestream uploadkapacitet er optaget", headers={"Retry-After": "1"})
    _upload_reservations[client_id] = size


async def _read_bounded_body(request: Request, *, maximum: int) -> bytes:
    raw_length = str(request.headers.get("content-length") or "").strip()
    if raw_length:
        try:
            declared = int(raw_length)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Ugyldig Content-Length") from exc
        if declared < 0:
            raise HTTPException(status_code=400, detail="Ugyldig Content-Length")
        if declared > maximum:
            raise HTTPException(status_code=413, detail="Livestreamfil er for stor")

    payload = bytearray()
    async for chunk in request.stream():
        if not chunk:
            continue
        if len(payload) + len(chunk) > maximum:
            raise HTTPException(status_code=413, detail="Livestreamfil er for stor")
        payload.extend(chunk)
    return bytes(payload)


def _generation_json(generation) -> dict[str, Any] | None:
    if generation is None:
        return None
    return {
        "id": generation.id,
        "client_id": generation.client_id,
        "state": generation.state,
        "requested_action": generation.requested_action,
        "created_at": generation.created_at,
        "started_at": generation.started_at,
        "stopped_at": generation.stopped_at,
        "last_upload_at": generation.last_upload_at,
        "last_manifest_at": generation.last_manifest_at,
        "last_sequence": generation.last_sequence,
        "error_code": generation.error_code,
    }




def _require_livestream_wake_token(authorization: Optional[str], *, client_id: int) -> None:
    with Session(engine) as session:
        require_agent_token(session, authorization, client_id=client_id)


@router.post("/livestream-agent/clients/{client_id}/presence")
def livestream_agent_presence(
    client_id: int,
    authorization: Optional[str] = Header(default=None),
):
    """Authenticated idle liveness without a durable status write.

    The shared QueueAgent sends this pulse after an unchanged status snapshot.
    Without the route the agent receives 404, enters degraded retry and forces
    redundant durable status writes. Keep credential/lifecycle revocation checked
    for each pulse; status remains persisted on change or the 60s checkpoint.
    """
    with Session(engine) as session:
        require_agent_token(session, authorization, client_id=client_id)
    return {"ok": True, "client_id": client_id}


@router.get("/livestream-agent/clients/{client_id}/commands/wait")
async def livestream_command_wait(
    client_id: int,
    after: int = Query(default=0, ge=0),
    timeout_seconds: int = Query(default=25, ge=1, le=30),
    authorization: Optional[str] = Header(default=None),
):
    await run_in_threadpool(_require_livestream_wake_token, authorization, client_id=client_id)
    generation = await wait_for_wake_change_async("livestream", client_id, after, timeout_seconds)
    return {"ok": True, "generation": generation, "changed": generation > int(after)}


@router.websocket("/livestream-agent/clients/{client_id}/commands/wake/ws")
async def livestream_command_wake_ws(websocket: WebSocket, client_id: int):
    authorization = websocket.headers.get("authorization")
    try:
        try:
            await run_in_threadpool(_require_livestream_wake_token, authorization, client_id=client_id)
        except HTTPException:
            await websocket.close(code=4401, reason="Ugyldigt Livestream wake-token")
            return
        await websocket.accept()
        generation = wake_generation("livestream", client_id)
        await websocket.send_json({"type": "wake_ready", "generation": generation})
        next_auth_recheck = asyncio.get_running_loop().time() + 15.0
        while True:
            now = asyncio.get_running_loop().time()
            timeout = min(15.0, max(0.0, next_auth_recheck - now))
            next_generation = await wait_for_wake_change_async(
                "livestream", client_id, generation, timeout
            )
            rechecked = asyncio.get_running_loop().time() >= next_auth_recheck
            if rechecked:
                # A continuous stream of command wakes must not postpone revocation checks.
                try:
                    await run_in_threadpool(_require_livestream_wake_token, authorization, client_id=client_id)
                except HTTPException:
                    await websocket.close(code=4401, reason="Livestream wake-token skal fornyes")
                    return
                next_auth_recheck = asyncio.get_running_loop().time() + 15.0
            if next_generation > generation:
                generation = next_generation
                await websocket.send_json({"type": "command_available", "generation": generation})
            elif rechecked:
                await websocket.send_json({"type": "keepalive", "generation": generation})
    except (WebSocketDisconnect, RuntimeError, OSError, HTTPException):
        return


@router.post("/livestream-agent/clients/{client_id}/commands/claim")
def agent_claim(
    client_id: int,
    body: ClaimBody,
    authorization: Optional[str] = Header(default=None),
):
    with Session(engine) as session:
        require_agent_token(session, authorization, client_id=client_id)
        claimed = claim_command(session, client_id=client_id, lease_seconds=body.lease_seconds)
        session.commit()
        return {"claimed": claimed}


@router.post("/livestream-agent/clients/{client_id}/commands/{command_id}/renew")
def agent_renew(
    client_id: int,
    command_id: str,
    body: RenewBody,
    authorization: Optional[str] = Header(default=None),
):
    with Session(engine) as session:
        require_agent_token(session, authorization, client_id=client_id)
        renew_command(
            session,
            client_id=client_id,
            command_id=command_id,
            claim_token=body.claim_token,
            lease_seconds=body.lease_seconds,
        )
        session.commit()
        return {"ok": True}


@router.post("/livestream-agent/clients/{client_id}/commands/{command_id}/complete")
def agent_complete(
    client_id: int,
    command_id: str,
    body: CompleteBody,
    authorization: Optional[str] = Header(default=None),
):
    with Session(engine) as session:
        require_agent_token(session, authorization, client_id=client_id)
        complete_command(
            session,
            client_id=client_id,
            command_id=command_id,
            claim_token=body.claim_token,
            result=body.result,
        )
        session.commit()
        return {"ok": True}


@router.post("/livestream-agent/clients/{client_id}/commands/{command_id}/fail")
def agent_fail(
    client_id: int,
    command_id: str,
    body: FailBody,
    authorization: Optional[str] = Header(default=None),
):
    with Session(engine) as session:
        require_agent_token(session, authorization, client_id=client_id)
        fail_command(
            session,
            client_id=client_id,
            command_id=command_id,
            claim_token=body.claim_token,
            error_code=body.error_code,
            error_message=body.error_message,
            retryable=body.retryable,
        )
        session.commit()
        return {"ok": True}


# A separate bounded machine-job lane. No browser/user route grants this
# authority, and the normal generation command queue never claims these states.
def _browser_job(session,client_id,job_id):
    row=session.get(LivestreamV2Command,job_id)
    if row is None or row.client_id!=client_id or row.command_type!=browser_qualification.COMMAND:
        raise HTTPException(404,"Browser qualification job missing")
    return row


@router.post("/livestream-agent/clients/{client_id}/qualification-browser/claim")
def browser_qualification_claim(client_id:int,response:Response,authorization:Optional[str]=Header(default=None)):
    request_started=time.monotonic()
    _no_cache(response)
    with Session(engine) as session:
        credential=require_agent_token(session,authorization,client_id=client_id)
        try:
            offer=browser_qualification.claim(session,credential,datetime.now(timezone.utc),
                                                   request_started=request_started)
            session.commit()
            return {"offer":offer}
        except browser_qualification.DENIED as exc:
            session.rollback()
            logging.getLogger("uvicorn.error").info(
                "machine_browser_qualification_claim_denied phase=%s",
                browser_qualification.pending_phase(exc))
            raise HTTPException(409,"Browser qualification unavailable") from exc


@router.post("/livestream-agent/clients/{client_id}/qualification-browser/{job_id}/media/{name}")
def browser_qualification_media(client_id:int,job_id:str,name:str,body:RenewBody,
                                authorization:Optional[str]=Header(default=None)):
    with Session(engine) as session:
        credential=require_agent_token(session,authorization,client_id=client_id)
        row=_browser_job(session,client_id,job_id)
        try:
            data=browser_qualification.read_asset(session,row,credential,body.claim_token,name,datetime.now(timezone.utc))
        except browser_qualification.DENIED as exc:
            # Do not expose claim values, asset names, raw exceptions, or
            # installation identifiers. The fixed internal phase is sufficient.
            logging.getLogger("uvicorn.error").info(
                "machine_browser_qualification_media_denied phase=%s",
                browser_qualification.pending_phase(exc))
            raise HTTPException(409,"Exact browser qualification media unavailable") from exc
    response=Response(data,media_type="application/octet-stream")
    _no_cache(response)
    return response


@router.post("/livestream-agent/clients/{client_id}/qualification-browser/{job_id}/media-bundle")
def browser_qualification_media_bundle(client_id:int,job_id:str,body:RenewBody,
                                       authorization:Optional[str]=Header(default=None)):
    with Session(engine) as session:
        credential=require_agent_token(session,authorization,client_id=client_id)
        row=_browser_job(session,client_id,job_id)
        try:
            data=browser_qualification.read_bundle(session,row,credential,body.claim_token,datetime.now(timezone.utc))
        except browser_qualification.DENIED as exc:
            logging.getLogger("uvicorn.error").info(
                "machine_browser_qualification_bundle_denied phase=%s",
                browser_qualification.pending_phase(exc))
            raise HTTPException(409,"Exact browser qualification media unavailable") from exc
    response=Response(data,media_type="application/octet-stream")
    _no_cache(response)
    return response


@router.post("/livestream-agent/clients/{client_id}/qualification-browser/{job_id}/complete")
def browser_qualification_complete(client_id:int,job_id:str,body:CompleteBody,
                                   authorization:Optional[str]=Header(default=None)):
    with Session(engine) as session:
        credential=require_agent_token(session,authorization,client_id=client_id)
        try:
            browser_qualification.finish(session,_browser_job(session,client_id,job_id),credential,
                body.claim_token,datetime.now(timezone.utc),result=body.result)
            session.commit()
        except browser_qualification.DENIED as exc:
            session.rollback()
            logging.getLogger("uvicorn.error").info(
                "machine_browser_qualification_complete_denied phase=%s",
                browser_qualification.pending_phase(exc))
            raise HTTPException(409,"Actual browser qualification differs") from exc
    return {"ok":True}


@router.post("/livestream-agent/clients/{client_id}/qualification-browser/{job_id}/fail")
def browser_qualification_fail(client_id:int,job_id:str,body:RenewBody,
                               authorization:Optional[str]=Header(default=None)):
    with Session(engine) as session:
        credential=require_agent_token(session,authorization,client_id=client_id)
        try:
            browser_qualification.finish(session,_browser_job(session,client_id,job_id),credential,
                body.claim_token,datetime.now(timezone.utc))
            session.commit()
        except browser_qualification.DENIED as exc:
            session.rollback()
            logging.getLogger("uvicorn.error").info(
                "machine_browser_qualification_fail_denied phase=%s",
                browser_qualification.pending_phase(exc))
            raise HTTPException(409,"Browser qualification no longer active") from exc
    return {"ok":True}


@router.put("/livestream-agent/clients/{client_id}/status")
def agent_status(
    client_id: int,
    body: AgentStatusBody,
    authorization: Optional[str] = Header(default=None),
):
    if body.schema_version != 1:
        raise HTTPException(status_code=400, detail="Ukendt Livestream status schema_version")
    with Session(engine) as session:
        credential = require_agent_token(session, authorization, client_id=client_id)
        update_agent_status(
            session,
            client_id=client_id,
            credential=credential,
            observed_state=body.observed_state,
            status_payload=body.status_payload,
            agent_version=body.agent_version,
            boot_id=body.boot_id,
        )
        reconcile_stopping_generation_from_agent_status(
            session,
            client_id=client_id,
            status_payload=body.status_payload,
        )
        recovered = maybe_recover_stale_media(session, client_id)
        session.commit()
        return {"ok": True, "recovery_enqueued": recovered}


@router.post("/livestream-agent/clients/{client_id}/generations/{generation_id}/started")
def agent_generation_started(
    client_id: int,
    generation_id: str,
    authorization: Optional[str] = Header(default=None),
):
    with Session(engine) as session:
        require_agent_token(session, authorization, client_id=client_id)
        generation = generation_started(session, client_id=client_id, generation_id=generation_id)
        session.commit()
        return _generation_json(generation)


@router.post("/livestream-agent/clients/{client_id}/generations/{generation_id}/stopped")
def agent_generation_stopped(
    client_id: int,
    generation_id: str,
    body: StoppedBody,
    authorization: Optional[str] = Header(default=None),
):
    with Session(engine) as session:
        require_agent_token(session, authorization, client_id=client_id)
        generation = generation_stopped(
            session,
            client_id=client_id,
            generation_id=generation_id,
            error_code=body.error_code,
        )
        # A viewer may have returned while a stop command was already leased.
        # In that race, create the next generation only after the old one has
        # actually stopped.  Normal grace-return never reaches this branch.
        if (
            not explicit_stop_latched(session, client_id)
            and active_viewer_count(session, client_id) > 0
            and current_generation(session, client_id) is None
        ):
            request_start(session, client_id, source="viewer_returned_during_stop")
        session.commit()
        return _generation_json(generation)


@router.put("/livestream-agent/clients/{client_id}/generations/{generation_id}/files/{filename}")
async def agent_upload_file(
    client_id: int,
    generation_id: str,
    filename: str,
    request: Request,
    sequence: int = Query(default=0, ge=0),
    sha256: str = Query(min_length=64, max_length=64),
    authorization: Optional[str] = Header(default=None),
):
    # Authenticate before consuming the request body so unauthenticated callers
    # cannot make the service buffer an arbitrary upload. The body is then
    # streamed with the same hard limit enforced by the storage layer.
    def authenticate():
        with Session(engine) as auth_session:
            require_agent_token(auth_session, authorization, client_id=client_id)

    await run_in_threadpool(authenticate)

    maximum = MAX_HLS_MANIFEST_BYTES if safe_hls_filename(filename) == "index.m3u8" else MAX_HLS_FILE_BYTES
    size = _upload_capacity(request, maximum)
    _reserve_upload(client_id, size)
    try:
        try:
            payload = await asyncio.wait_for(_read_bounded_body(request, maximum=size),
                                             timeout=HLS_UPLOAD_TIMEOUT_SECONDS)
        except asyncio.TimeoutError as exc:
            raise HTTPException(408, "Livestream upload timeout") from exc
        def publish():
            # The entire transaction, including Client FOR UPDATE and filesystem
            # publication, belongs to one worker. A receipt may hold that row
            # while asking the event loop to revalidate its live RD relay.
            with Session(engine) as session:
                # Recheck credentials after a potentially slow body transfer.
                require_agent_token(session, authorization, client_id=client_id)
                write_hls_file(
                    session,
                    client_id=client_id,
                    generation_id=generation_id,
                    filename=filename,
                    payload=payload,
                    sha256=sha256,
                    sequence=sequence,
                )
                session.commit()
                return {"ok": True, "generation_id": generation_id, "filename": filename}

        # Keep the loop-owned capacity reservation until publication really
        # terminates, even when the HTTP task is cancelled mid-transaction.
        return await run_blocking_transaction(publish)
    finally:
        _upload_reservations.pop(client_id, None)


@router.post("/livestream-v2/hls/{client_id}/viewer-heartbeat")
def browser_viewer_heartbeat(
    client_id: str,
    body: ViewerHeartbeatBody,
    response: Response,
    user=Depends(get_current_user_or_client_for_io),
    token: str = Depends(oauth2_scheme),
):
    _require_active_platform_client(require_hls_access(user, client_id))
    _no_cache(response)
    cid = int(client_id)
    with Session(engine) as session:
        viewer, generation, command = viewer_heartbeat(
            session,
            client_id=cid,
            principal=user,
            viewer_id=body.viewer_id,
            source=body.source,
        )
        session.commit()
        auth_session_binding = None
        parent_session_expires_at = None
        if isinstance(user, User):
            auth_session_binding, parent_session_expires_at = get_access_token_session_context(token, user)
        media_capability, media_capability_expires_at = issue_livestream_media_capability(
            client_id=cid,
            principal=user,
            auth_session_binding=auth_session_binding,
            parent_session_expires_at=parent_session_expires_at,
        )
        # Native HLS cannot attach Authorization headers. Mirror the same short-
        # lived read-only capability into an HttpOnly, SameSite cookie scoped to
        # this client's HLS path. Current Hls.js still uses the explicit Bearer
        # header, so no credential is exposed in a media URL.
        response.set_cookie(
            key="clientflow_hls_media_capability",
            value=media_capability,
            max_age=MEDIA_CAPABILITY_TTL_SECONDS,
            path=f"/hls/{cid}",
            secure=True,
            httponly=True,
            samesite="strict",
        )
        return {
            "ok": True,
            "viewer_id": viewer.viewer_id,
            "active_viewers": active_viewer_count(session, cid),
            "heartbeat_seconds": VIEWER_HEARTBEAT_SECONDS,
            "lease_seconds": VIEWER_LEASE_SECONDS,
            "stop_grace_seconds": VIEWER_STOP_GRACE_SECONDS,
            "media_capability": media_capability,
            "media_capability_expires_at": media_capability_expires_at.isoformat(),
            "media_capability_ttl_seconds": MEDIA_CAPABILITY_TTL_SECONDS,
            "generation": _generation_json(generation),
            "continuous_wss_pilot": isinstance(user, User) and cid == PILOT_CLIENT_ID,
            "start_enqueued": command is not None,
        }


@router.post("/livestream-v2/hls/{client_id}/viewer-leave")
def browser_viewer_leave(
    client_id: str,
    body: ViewerLeaveBody,
    response: Response,
    user=Depends(get_current_user_or_client_for_io),
):
    require_hls_access(user, client_id)
    _no_cache(response)
    cid = int(client_id)
    with Session(engine) as session:
        viewer = viewer_leave(
            session,
            client_id=cid,
            principal=user,
            viewer_id=body.viewer_id,
            source=body.source,
        )
        count = active_viewer_count(session, cid)
        session.commit()
        return {
            "ok": True,
            "viewer_id": body.viewer_id,
            "removed": viewer is not None,
            "active_viewers": count,
            "stop_grace_seconds": VIEWER_STOP_GRACE_SECONDS,
        }


@router.get("/livestream-v2/hls/{client_id}/viewer-status")
def browser_viewer_status(
    client_id: str,
    response: Response,
    user=Depends(get_current_user_or_client_for_io),
):
    _require_active_platform_client(require_hls_access(user, client_id))
    _no_cache(response)
    with Session(engine) as session:
        return {
            "client_id": int(client_id),
            "active_viewers": active_viewer_count(session, int(client_id)),
            "heartbeat_seconds": VIEWER_HEARTBEAT_SECONDS,
            "lease_seconds": VIEWER_LEASE_SECONDS,
            "stop_grace_seconds": VIEWER_STOP_GRACE_SECONDS,
        }


@router.post("/livestream-v2/clients/{client_id}/command")
def browser_command(
    client_id: str,
    body: BrowserCommandBody,
    response: Response,
    user=Depends(get_current_user_or_client_for_io),
):
    _require_active_platform_client(_require_browser_control_access(user, client_id))
    _no_cache(response)
    cid = int(client_id)
    action = str(body.action or "").strip().lower()
    with Session(engine) as session:
        if action == "livestream_start":
            generation, command = request_start(session, cid, source=body.source or "browser_manual_start")
        elif action == "livestream_stop":
            generation, command = request_stop(
                session,
                cid,
                source=body.source or "browser_manual_stop",
                explicit=True,
            )
        elif action == "livestream_restart":
            generation, command = request_restart(session, cid, source=body.source or "browser_manual_restart")
        else:
            raise HTTPException(status_code=400, detail="Ugyldig Livestream-kommando")
        session.commit()
        return {
            "ok": True,
            "action": action,
            "generation_id": generation.id if generation else None,
            "already_requested": command is None,
        }
