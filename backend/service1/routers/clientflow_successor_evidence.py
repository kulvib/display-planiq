"""Read-only, exact-main GitHub OIDC observation; no rollout authority."""
from __future__ import annotations

import os
import re
import threading
import time

import jwt
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from ..db import IS_PRODUCTION

router = APIRouter(prefix="/clientflow/internal", tags=["clientflow-engineering"])
ISSUER = "https://token.actions.githubusercontent.com"
AUDIENCE = "planiq-display-successor-review"
REPOSITORY = "kulvib/display-planiq"
REPOSITORY_ID = "1334135139"
WORKFLOW_REF = REPOSITORY + "/.github/workflows/release-successor-review.yml@refs/heads/main"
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


def _identity(claims, commit):
    return (isinstance(commit, str) and SHA.fullmatch(commit)
            and claims.get("iss") == ISSUER and claims.get("aud") == AUDIENCE
            and claims.get("repository") == REPOSITORY
            and claims.get("repository_id") == REPOSITORY_ID
            and claims.get("ref") == "refs/heads/main"
            and claims.get("workflow_ref") == WORKFLOW_REF
            and claims.get("workflow_sha") == commit
            and claims.get("sha") == commit
            and claims.get("runner_environment") == "github-hosted"
            and claims.get("event_name") in {"workflow_dispatch", "workflow_run"}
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


def verify_identity(token, commit):
    if not isinstance(token, str) or not 0 < len(token) <= MAX_TOKEN:
        raise ValueError("Invalid OIDC token")
    header = jwt.get_unverified_header(token)
    if header.get("alg") != "RS256" or not isinstance(header.get("kid"), str) or not KID.fullmatch(header["kid"]):
        raise ValueError("Invalid OIDC header")
    # Cheap prefilter only. No observation or permission follows from
    # unsigned claims: the signature and all claims are verified below.
    unsigned = jwt.decode(token, options={"verify_signature": False})
    if not _identity(unsigned, commit):
        raise ValueError("Unexpected OIDC identity")
    claims = jwt.decode(token, _key(header["kid"]), algorithms=["RS256"],
                        issuer=ISSUER, audience=AUDIENCE, leeway=5,
                        options={"require": ["iss", "aud", "sub", "exp", "iat", "nbf"]})
    if not _identity(claims, commit):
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
        verify_identity(headers[0][7:], commit)
    except (jwt.PyJWTError, OSError, ValueError, TypeError, KeyError):
        raise HTTPException(status_code=401, detail="Unauthorized") from None
    # Only an authenticated exact deployed workflow can acquire this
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
