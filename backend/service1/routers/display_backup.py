"""Single-use, session-bound, superadmin-only native browser ZIP download."""
from datetime import datetime, timezone
import hashlib
import os
import secrets
from threading import Lock
from time import monotonic
from anyio import CancelScope, fail_after

from fastapi import APIRouter, Depends, Form, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlmodel import Session, select

from .. import browser_backup
from ..audit import add_audit_log
from ..auth import (get_current_superadmin_user, verify_password,
                    _coerce_aware_utc, _refresh_session_expires_at)
from ..db import engine, get_session
from ..models import RefreshToken, User
from ..rate_limit import assert_key_not_limited, clear_key_rate_limit, record_key_attempt

router = APIRouter(prefix="/superadmin/backup", tags=["display-backup"])
guard = Lock()
pending = None
busy = False
latest = None
TTL = 90
MAX_TRANSFER_SECONDS = 900
HEADERS = {"Cache-Control": "no-store, private", "Pragma": "no-cache",
           "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff"}


class TicketRequest(BaseModel):
    password: str = Field(min_length=1, max_length=256)


def origin(request):
    value = request.headers.get("origin", "")
    # Canonical configured frontend only; no wildcard or untrusted redirect.
    expected = os.environ.get("FRONTEND_URL", "").rstrip("/")
    if not expected.startswith("https://") or value != expected:
        raise HTTPException(403, "Ugyldig frontend-origin")
    return value


def actor(request, user):
    real = getattr(request.state, "real_actor", None) or user
    if not user.is_superadmin or real.id != user.id or getattr(request.state, "impersonation_active", False):
        raise HTTPException(403, "Kræver superadministrator uden bruger-skift")


def audit(session, user, action, status="success", **details):
    add_audit_log(session, action=action, actor=user, entity_type="display_backup",
                  status=status, severity="critical", is_critical=True, details=details)
    session.commit()


def session_is_active(session, ticket):
    user = session.get(User, ticket["user_id"])
    if user is None or not user.is_active or not user.is_superadmin or user.token_version != ticket["version"]:
        return None
    now = datetime.now(timezone.utc)
    rows = session.exec(select(RefreshToken).where(
        RefreshToken.session_id == ticket["session_id"], RefreshToken.user_id == user.id,
        RefreshToken.revoked_at.is_(None), RefreshToken.impersonated_user_id.is_(None)).limit(2)).all()
    if len(rows) != 1:
        return None
    row = rows[0]
    expiry = _coerce_aware_utc(row.expires_at)
    if expiry is None or expiry <= now or _refresh_session_expires_at(row) <= now:
        return None
    return user


def available():
    # Cheap status check; exact source bytes verified again during preparation.
    return (os.environ.get("RENDER") == "true" and browser_backup.SOCKET.is_dir()
            and (browser_backup.SOURCE / "source.json").is_file())


def expire_pending():
    """Called under guard; expired grants never reserve the global slot."""
    global pending, latest
    if pending and pending["expires"] <= monotonic():
        latest = {"user_id": pending["user_id"], "state": "expired"}
        pending = None


@router.get("/status")
def status(request: Request, response: Response, user: User = Depends(get_current_superadmin_user)):
    actor(request, user)
    response.headers.update(HEADERS)
    with guard:
        expire_pending()
        state = latest["state"] if latest and latest["user_id"] == user.id else None
        return {"available": available(), "busy": busy or pending is not None,
                "last_state": state, "offsite_verified": False}


@router.post("/ticket")
def issue(payload: TicketRequest, request: Request, response: Response,
          session: Session = Depends(get_session), user: User = Depends(get_current_superadmin_user)):
    global pending, latest
    actor(request, user)
    bound_origin = origin(request)
    response.headers.update(HEADERS)
    if not available():
        raise HTTPException(503, "Backup er ikke tilgængelig i dette build")
    key = f"user:{user.id}"
    assert_key_not_limited(bucket="display-backup-password", key=key, max_attempts=5, window_seconds=300,
                          detail="For mange forsøg. Prøv senere.")
    if not verify_password(payload.password, user.hashed_password):
        record_key_attempt(bucket="display-backup-password", key=key, window_seconds=300)
        audit(session, user, "display_backup_reauthentication_failed", status="failed")
        raise HTTPException(403, "Adgangskoden er forkert")
    clear_key_rate_limit(bucket="display-backup-password", key=key)
    row = session.get(RefreshToken, getattr(request.state, "refresh_token_row_id", None))
    if row is None or not row.session_id or row.user_id != user.id:
        raise HTTPException(401, "Sessionen mangler sikkerhedsbinding")
    ticket = {"user_id": user.id, "version": user.token_version, "session_id": row.session_id,
              "origin": bound_origin, "expires": monotonic()+TTL}
    if not session_is_active(session, ticket):
        raise HTTPException(401, "Sessionen er udløbet")
    secret = secrets.token_urlsafe(32)
    ticket["digest"] = hashlib.sha256(secret.encode()).hexdigest()
    with guard:
        expire_pending()
        if busy or pending is not None:
            raise HTTPException(409, "En backup er allerede reserveret eller i gang")
        audit(session, user, "display_backup_ticket_issued")
        pending = ticket
        latest = {"user_id": user.id, "state": "authorized"}
    return {"ticket": secret, "expires_in": TTL}


def claim(secret, bound_origin):
    global pending, busy, latest
    digest = hashlib.sha256(secret.encode()).hexdigest()
    with guard:
        expire_pending()
        ticket = pending
        if (busy or ticket is None
                or ticket["origin"] != bound_origin
                or not secrets.compare_digest(ticket["digest"], digest)):
            raise HTTPException(403, "Downloadtilladelsen er ugyldig eller udløbet")
        pending = None
        busy = True
        latest = {"user_id": ticket["user_id"], "state": "preparing"}
        return ticket


def finish(ticket, state):
    global busy, latest
    with guard:
        latest = {"user_id": ticket["user_id"], "state": state}
        busy = False


def record_result(ticket, state):
    with Session(engine) as session:
        user = session.get(User, ticket["user_id"])
        audit(session, user, "display_backup_" + state,
              status="success" if state == "response_completed" else "failed",
              offsite_verified=False)


class BackupResponse(StreamingResponse):
    """Cleanup even on disconnect; completion is server response, not Dropbox."""
    def __init__(self, ticket, temp, path, filename):
        self.ticket = ticket
        self.temp = temp
        self.complete = False

        def chunks():
            with path.open("rb") as stream:
                next_check = 0.0
                while data := stream.read(1024**2):
                    if monotonic() >= next_check:
                        with Session(engine) as session:
                            if session_is_active(session, ticket) is None:
                                raise RuntimeError("Backup session no longer active")
                        next_check = monotonic() + 15
                    yield data
            self.complete = True

        super().__init__(chunks(), media_type="application/zip", headers={
            **HEADERS, "Content-Length": str(path.stat().st_size),
            "Content-Disposition": f'attachment; filename="{filename}"'})

    async def __call__(self, scope, receive, send):
        from starlette.concurrency import run_in_threadpool
        state = "failed"
        try:
            with fail_after(MAX_TRANSFER_SECONDS):
                await super().__call__(scope, receive, send)
            if self.complete:
                state = "response_completed"
        finally:
            with CancelScope(shield=True):
                try:
                    self.temp.cleanup()
                    await run_in_threadpool(record_result, self.ticket, state)
                finally:
                    finish(self.ticket, state)


@router.post("/download")
def download(request: Request, ticket: str = Form(min_length=43, max_length=64)):
    # The opaque capability is POSTed, never put in a URL, cookie or log.
    grant = claim(ticket, origin(request))
    temp = None
    try:
        with Session(engine) as session:
            user = session_is_active(session, grant)
            if user is None:
                raise HTTPException(403, "Sessionen er udløbet")
            audit(session, user, "display_backup_started")
        temp, path, filename = browser_backup.prepare()
        with Session(engine) as session:
            user = session_is_active(session, grant)
            if user is None:
                raise HTTPException(403, "Sessionen er udløbet")
            audit(session, user, "display_backup_prepared")
        with guard:
            latest["state"] = "sending"
        return BackupResponse(grant, temp, path, filename)
    except BaseException as exc:
        try:
            if temp is not None:
                temp.cleanup()
            record_result(grant, "failed")
        finally:
            finish(grant, "failed")
        if isinstance(exc, HTTPException):
            raise
        raise HTTPException(503, "Backup kunne ikke klargøres. Kontrollér lager og driftsstatus.") from None
