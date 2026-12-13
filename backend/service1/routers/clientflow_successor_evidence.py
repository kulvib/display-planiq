"""Read-only, canonical main GitHub OIDC observation; no rollout authority."""
from __future__ import annotations

import os
import re
import threading
import time
from typing import Annotated

import jwt
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from ..db import IS_PRODUCTION

router = APIRouter(prefix="/clientflow/internal", tags=["clientflow-engineering"])
ISSUER = "https://token.actions.githubusercontent.com"
AUDIENCE = "planiq-display-successor-review"
REPOSITORY = "kulvib/display-planiq"
REPOSITORY_ID = "1334135139"
WORKFLOW_REF = REPOSITORY + "/.github/workflows/release-successor-review.yml@refs/heads/main"
QUALIFICATION_AUDIENCE = "planiq-display-live-qualification-evidence"
RUNNER_AUDIENCE = "planiq-display-live-qualification-runner"
QUALIFICATION_WORKFLOW_REF = REPOSITORY + "/.github/workflows/release-live-qualification.yml@refs/heads/main"
_SCOPE = {
    "successor": (AUDIENCE, WORKFLOW_REF, frozenset({"workflow_dispatch", "workflow_run"})),
    "qualification": (QUALIFICATION_AUDIENCE, QUALIFICATION_WORKFLOW_REF,
                      frozenset({"workflow_dispatch", "schedule"})),
    "runner": (RUNNER_AUDIENCE, QUALIFICATION_WORKFLOW_REF,
               frozenset({"workflow_dispatch", "schedule"})),
}
SHA = re.compile(r"[0-9a-f]{40}")
KID = re.compile(r"[A-Za-z0-9_-]{1,128}")
MAX_TOKEN = 16384
# Cache public keys, never observations. Unknown key IDs do not trigger a
# refresh per request. A failed issuer fetch is bounded and fails closed.
_jwks = jwt.PyJWKClient(ISSUER + "/.well-known/jwks", cache_jwk_set=True,
                         lifespan=300, timeout=5)
_key_lock = threading.Lock()
_observe_lock = threading.Lock()
_key_retry_after = 0.0
_observe_after = 0.0


def _identity(claims, *, purpose="successor"):
    audience, workflow_ref, events = _SCOPE[purpose]
    sha = claims.get("sha")
    return (isinstance(sha, str) and SHA.fullmatch(sha)
            and claims.get("iss") == ISSUER and claims.get("aud") == audience
            and claims.get("repository") == REPOSITORY
            and claims.get("repository_id") == REPOSITORY_ID
            and claims.get("ref") == "refs/heads/main"
            and claims.get("workflow_ref") == workflow_ref
            and claims.get("workflow_sha") == sha
            and claims.get("runner_environment") == "github-hosted"
            and claims.get("event_name") in events
            and isinstance(claims.get("sub"), str) and bool(claims["sub"])
            and isinstance(claims.get("run_id"), str)
            and re.fullmatch(r"[1-9][0-9]{0,18}", claims["run_id"])
            and all(type(claims.get(key)) is int for key in ("iat", "nbf", "exp"))
            and 0 < claims["exp"] - claims["iat"] <= 600)


def _key(kid):
    global _key_retry_after
    with _key_lock:
        if time.monotonic() < _key_retry_after:
            raise ValueError("OIDC issuer temporarily unavailable")
        try:
            keys = _jwks.get_signing_keys()
        except (jwt.PyJWTError, OSError, ValueError):
            _key_retry_after = time.monotonic() + 30
            raise
        matches = [key for key in keys if key.key_id == kid and key.algorithm_name == "RS256"]
        if len(matches) != 1:
            raise ValueError("OIDC signing key unavailable")
        return matches[0].key


def verify_identity(token, *, purpose="successor"):
    audience, _, _ = _SCOPE[purpose]
    if not isinstance(token, str) or not 0 < len(token) <= MAX_TOKEN:
        raise ValueError("Invalid OIDC token")
    header = jwt.get_unverified_header(token)
    if header.get("alg") != "RS256" or not isinstance(header.get("kid"), str) or not KID.fullmatch(header["kid"]):
        raise ValueError("Invalid OIDC header")
    # Cheap prefilter only. No observation or permission follows from
    # unsigned claims: the signature and all claims are verified below.
    unsigned = jwt.decode(token, options={"verify_signature": False})
    if not _identity(unsigned, purpose=purpose):
        raise ValueError("Unexpected OIDC identity")
    claims = jwt.decode(token, _key(header["kid"]), algorithms=["RS256"],
                        issuer=ISSUER, audience=audience, leeway=5,
                        options={"require": ["iss", "aud", "sub", "exp", "iat", "nbf"]})
    if not _identity(claims, purpose=purpose):
        raise ValueError("Unexpected verified OIDC identity")
    return claims


@router.post("/successor-evidence", include_in_schema=False)
def successor_evidence(request: Request):
    global _observe_after
    commit = os.environ.get("RENDER_GIT_COMMIT", "")
    if not IS_PRODUCTION or not SHA.fullmatch(commit):
        raise HTTPException(status_code=404, detail="Unavailable")
    headers = request.headers.getlist("authorization")
    if len(headers) != 1 or not headers[0].startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Unauthorized")
    try:
        verify_identity(headers[0][7:])
    except (jwt.PyJWTError, OSError, ValueError, TypeError, KeyError):
        raise HTTPException(status_code=401, detail="Unauthorized") from None
    # Only an authenticated canonical main workflow can acquire this
    # process-local, nonblocking observation slot; no request parameters.
    if not _observe_lock.acquire(blocking=False):
        raise HTTPException(status_code=429, detail="Observation busy")
    try:
        if time.monotonic() < _observe_after:
            raise HTTPException(status_code=429, detail="Observation busy")
        _observe_after = time.monotonic() + 30
        try:
            from scripts.clientflow_general_successor_preflight import observe
            result = observe(commit)
        except Exception:
            # No internal database details, credentials or paths in response.
            raise HTTPException(status_code=503, detail="Closed observation unavailable") from None
        return JSONResponse(result, headers={"Cache-Control": "no-store", "Pragma": "no-cache"})
    finally:
        _observe_lock.release()


@router.post("/live-qualification-evidence", include_in_schema=False)
def live_qualification_evidence(request: Request):
    """Exact deployed-main, content-free cached observation; no user/session grant."""
    from .. import clientflow_qualification_evidence_snapshot as snapshot

    commit = os.environ.get("RENDER_GIT_COMMIT", "")
    if not IS_PRODUCTION or not SHA.fullmatch(commit):
        raise HTTPException(status_code=404, detail="Unavailable")
    headers = request.headers.getlist("authorization")
    if len(headers) != 1 or not headers[0].startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Unauthorized")
    try:
        claims = verify_identity(headers[0][7:], purpose="qualification")
    except (jwt.PyJWTError, OSError, ValueError, TypeError, KeyError):
        raise HTTPException(status_code=401, detail="Unauthorized") from None
    if claims["sha"] != commit:
        raise HTTPException(status_code=409, detail="Exact main deployment pending")
    result = snapshot.read(commit)
    if result is None:
        raise HTTPException(status_code=409, detail="Fresh qualification observation pending")
    return JSONResponse(result, headers={"Cache-Control": "no-store", "Pragma": "no-cache"})


class RunnerKeyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    public_key: str = Field(pattern=r"^[a-f0-9]{64}$", min_length=64, max_length=64)


class RunnerProofRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    nonce: str = Field(pattern=r"^[a-f0-9]{64}$", min_length=64, max_length=64)
    signature: str = Field(pattern=r"^[a-f0-9]{128}$", min_length=128, max_length=128)


def _runner_identity(request):
    from .. import clientflow_machine_browser_identity as identity

    commit = os.environ.get("RENDER_GIT_COMMIT", "")
    if not IS_PRODUCTION or not SHA.fullmatch(commit):
        raise HTTPException(status_code=404, detail="Unavailable")
    headers = request.headers.getlist("authorization")
    if len(headers) != 1 or not headers[0].startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Unauthorized")
    token = headers[0][7:]
    try:
        claims = verify_identity(token, purpose="runner")
        caller = identity.caller(claims, token)
    except (jwt.PyJWTError, OSError, ValueError, TypeError, KeyError):
        raise HTTPException(status_code=401, detail="Unauthorized") from None
    if caller["runtime_commit"] != commit:
        raise HTTPException(status_code=409, detail="Exact main deployment pending")
    return caller


def _runner_response(operation):
    from .. import clientflow_machine_browser_identity as identity

    try:
        result = operation()
    except identity.Pending:
        raise HTTPException(status_code=409, detail="Runner qualification scope pending") from None
    except identity.Busy:
        raise HTTPException(status_code=429, detail="Runner challenge busy") from None
    except identity.Denied:
        raise HTTPException(status_code=403, detail="Runner proof denied") from None
    except Exception:
        raise HTTPException(status_code=503, detail="Runner verification unavailable") from None
    return JSONResponse(result, headers={"Cache-Control": "no-store", "Pragma": "no-cache"})


@router.post("/live-qualification-runner/challenge", include_in_schema=False)
def runner_challenge(body: RunnerKeyRequest, request: Request):
    from .. import clientflow_machine_browser_identity as identity

    caller = _runner_identity(request)
    return _runner_response(lambda: identity.issue(caller, body.public_key))


@router.post("/live-qualification-runner/verify", include_in_schema=False)
def runner_verify(body: RunnerProofRequest, request: Request):
    from .. import clientflow_machine_browser_identity as identity

    caller = _runner_identity(request)
    return _runner_response(lambda: identity.verify(caller, body.nonce, body.signature))


class RunnerReadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    lease_id: str = Field(pattern=r"^[a-f0-9]{64}$", min_length=64, max_length=64)
    sequence: int = Field(ge=1, le=2)
    signature: str = Field(pattern=r"^[a-f0-9]{128}$", min_length=128, max_length=128)


@router.post("/live-qualification-runner/read-administration", include_in_schema=False)
def runner_read_administration(body: RunnerReadRequest, request: Request):
    """Browser-bound proof only; no human cookie, bearer or arbitrary client."""
    from .. import clientflow_machine_browser_identity as identity

    commit = os.environ.get("RENDER_GIT_COMMIT", "")
    if not IS_PRODUCTION or not SHA.fullmatch(commit):
        raise HTTPException(status_code=404, detail="Unavailable")
    if (request.headers.getlist("origin") != ["https://display.planiq.dk"]
            or request.headers.getlist("authorization") or request.headers.getlist("cookie")):
        raise HTTPException(status_code=403, detail="Runner origin or credential denied")
    return _runner_response(lambda: identity.read_projection(
        commit, body.lease_id, body.sequence, body.signature))


class RunnerReceiptScope(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    runtime_commit: str = Field(pattern=r"^[a-f0-9]{40}$", min_length=40, max_length=40)
    source_commit: str = Field(pattern=r"^[a-f0-9]{40}$", min_length=40, max_length=40)
    release_id: str = Field(pattern=r"^clientflow-[0-9]+\.[0-9]+\.[0-9]+-seq-[1-9][0-9]*$", max_length=80)
    client_id: int = Field(gt=0, le=2147483647)
    epoch: str = Field(pattern=r"^[a-f0-9]{64}$", min_length=64, max_length=64)


class RunnerReceiptReport(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    schema_version: int = Field(ge=4, le=4)
    scope: RunnerReceiptScope
    run_id: str = Field(pattern=r"^[1-9][0-9]{0,18}$", max_length=19)
    lease_sha256: str = Field(pattern=r"^[a-f0-9]{64}$", min_length=64, max_length=64)
    response_sha256: list[Annotated[str, Field(pattern=r"^[a-f0-9]{64}$", min_length=64, max_length=64)]] = Field(min_length=2, max_length=2)
    rendered_read_pair: bool
    fleet_search_round_trip: bool
    automatic_refresh_verified: bool
    machine_history_sha256: str = Field(pattern=r"^[a-f0-9]{64}$", min_length=64, max_length=64)
    machine_history_rendered: bool
    release_surface_sha256: str = Field(pattern=r"^[a-f0-9]{64}$", min_length=64, max_length=64)
    release_surface_rendered: bool


class RunnerReceiptRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    report: RunnerReceiptReport
    signature: str = Field(pattern=r"^[a-f0-9]{128}$", min_length=128, max_length=128)


@router.post("/live-qualification-runner/read-receipt", include_in_schema=False)
def runner_read_receipt(body: RunnerReceiptRequest, request: Request):
    """The original OIDC runner signs the completed actual browser read pair."""
    from .. import clientflow_machine_browser_identity as identity

    caller = _runner_identity(request)
    return _runner_response(lambda: identity.finalize(caller, body.report.model_dump(), body.signature))
