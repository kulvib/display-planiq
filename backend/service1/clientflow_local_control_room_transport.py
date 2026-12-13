"""Selected-client private read transport; NOT browser or release proof.

Only the current authenticated Status domain of the reviewed physical
exercise may read its own compared projection, after advertising the
dedicated local browser capability. No hosted OIDC or ordinary user token.
Durable journal stores only lease digest and chronology, never private values.
"""
from datetime import datetime, timedelta
import hashlib
import json
import os
import re
import secrets

from fastapi import HTTPException
from fastapi.responses import JSONResponse
from sqlmodel import Session, select

from . import clientflow_machine_browser_identity as identity
from . import clientflow_machine_browser_projection as projection
from .clientflow_operator_browser_checkpoint import digest
from .clientflow_rd_qualification_binding import utc
from .models import AuditLog
from .shared_domain import require_shared_agent_context

CAPABILITY = "local_control_room_browser_probe"
ACTION = "clientflow_local_control_room_read_v1"
ENTITY = "clientflow_qualification_browser"
LEASE_SECONDS = 180
MIN_REFRESH_SECONDS = 20
COOLDOWN_SECONDS = 300
MAX_ATTEMPTS = 3
MAX_BYTES = 16384
DIGEST = re.compile(r"[a-f0-9]{64}")


def require(ok):
    if not ok:
        raise identity.Denied("Local Control Room read denied")


def stamp(value):
    require(isinstance(value, str) and len(value) <= 64)
    parsed = datetime.fromisoformat(value)
    require(parsed.tzinfo is not None)
    return utc(parsed)


def metadata(response):
    control = response["control"]
    value = {"sampled_at": response["sampled_at"],
             "status_at": control["presence"]["status"]["status_reported_at"],
             "diagnostics_at": control["diagnostics"]["updated_at"],
             "client_time_at": control["diagnostics"]["client_time_utc"]}
    from .client_presence import PRESENCE_TIMEOUT_SECONDS
    observed = stamp(value["sampled_at"])
    require(all(0 <= (observed-stamp(value[k])).total_seconds() <= PRESENCE_TIMEOUT_SECONDS
                for k in ("status_at", "diagnostics_at", "client_time_at")))
    media = response["media"]
    require(isinstance(media, dict) and set(media) == {"generation_id", "generation_state",
            "generation_current", "agent_fresh", "media_recent", "producer_state",
            "last_manifest_at", "last_upload_at", "agent_reported_at", "sequence"}
            and isinstance(media["generation_id"], str)
            and media["generation_state"] == media["producer_state"] == "running"
            and all(media[k] is True for k in ("generation_current", "agent_fresh", "media_recent"))
            and type(media["sequence"]) is int and media["sequence"] >= 0)
    require(stamp(media["last_manifest_at"]) <= stamp(media["last_upload_at"])
            and all(0 <= (observed-stamp(media[k])).total_seconds() <= 45
                    for k in ("last_manifest_at", "last_upload_at"))
            and 0 <= (observed-stamp(media["agent_reported_at"])).total_seconds() <= 120)
    value["media"] = {k: media[k] for k in ("generation_id", "sequence", "last_manifest_at", "last_upload_at")}
    return value


def advances(first, last):
    return ((stamp(last["sampled_at"])-stamp(first["sampled_at"])).total_seconds() >= MIN_REFRESH_SECONDS
            and all(stamp(last[k]) > stamp(first[k])
                    for k in ("status_at", "diagnostics_at", "client_time_at"))
            and first["media"]["generation_id"] == last["media"]["generation_id"]
            and last["media"]["sequence"] > first["media"]["sequence"]
            and stamp(last["media"]["last_manifest_at"]) > stamp(first["media"]["last_manifest_at"])
            and stamp(last["media"]["last_upload_at"]) > stamp(first["media"]["last_upload_at"]))


def verified_media(session, bound, scope, *, now):
    """Compare the ordinary read with independent authenticated publication."""
    from . import clientflow_qualification_media_overlap as overlap
    from .models import Client
    from .routers.clients import _project_livestream_diagnostics
    try:
        witness = overlap.sample(session, bound, now=now)
        if witness is None:
            raise identity.Pending("Live media unavailable")
        client = session.get(Client, scope["client_id"])
        require(client is not None and client.id == scope["client_id"])
        raw = _project_livestream_diagnostics(session, client)
        require(raw["client_id"] == scope["client_id"]
                and raw["generation_current"] is raw["agent_fresh"] is raw["media_recent"] is True
                and raw["generation_state"] == raw["producer_state"] == "running"
                and raw["error_code"] is None
                and utc(raw["last_manifest_at"]) == stamp(witness["manifest_at"])
                and utc(raw["last_upload_at"]) == stamp(witness["upload_at"])
                and type(raw["last_sequence"]) is int and raw["last_sequence"] >= witness["sequence"])
        return {"generation_id": witness["generation_id"], "generation_state": raw["generation_state"],
                "generation_current": raw["generation_current"], "agent_fresh": raw["agent_fresh"],
                "media_recent": raw["media_recent"], "producer_state": raw["producer_state"],
                "last_manifest_at": witness["manifest_at"], "last_upload_at": witness["upload_at"],
                "agent_reported_at": utc(raw["agent_reported_at"]).isoformat(), "sequence": witness["sequence"]}
    except overlap.DENIED as exc:
        raise identity.Pending("Live media diagnostics not corroborated") from exc


def private_projection(session, policy, bound, scope, credential, *, now, sequence):
    public, raw, desired, rows = projection.verified_control_projection(
        session, policy, bound, scope, now=now)
    status = rows.get((scope["client_id"], "status"))
    require(status is not None and status.credential_id == credential.id
            and status.boot_id == bound["boot_id"]
            and credential.domain == "status" and credential.client_id == scope["client_id"]
            and credential.revoked_at is None and type(credential.token_version) is int
            and isinstance(status.status_payload, dict) and desired is not None
            and type(desired.revision) is int and desired.revision > 0)
    capability = status.status_payload.get(CAPABILITY)
    if type(capability) is not int or capability != 1:
        raise identity.Pending("Local browser capability unavailable")
    local_scope = {**scope, "epoch": digest(["local-control-room-v2", scope["epoch"],
                                           credential.id, credential.token_version, desired.revision])}
    fields = {k: raw[k] for k in ("active_network_type", "active_network_ip",
                                  "active_network_interface", "kiosk_url")}
    require(all(isinstance(v, str) and bool(v.strip()) and len(v) <= (2048 if k == "kiosk_url" else 255)
                for k, v in fields.items()))
    result = {"schema_version": 2, "scope": local_scope, "sequence": sequence,
              "sampled_at": utc(now).isoformat(), "control": public, "private_fields": fields,
              "media": verified_media(session, bound, scope, now=now),
              "browser_qualification": False, "physical_qualification": False,
              "deployment_authorized": False, "promotion_authorized": False}
    require(len(json.dumps(result, ensure_ascii=False, allow_nan=False).encode("utf-8")) <= MAX_BYTES)
    metadata(result)
    return result


def lease_digest(lease):
    require(isinstance(lease, str) and DIGEST.fullmatch(lease))
    return hashlib.sha256(lease.encode("ascii")).hexdigest()


def journal_rows(session, scope):
    return session.exec(select(AuditLog).where(
        AuditLog.action == ACTION, AuditLog.entity_type == ENTITY,
        AuditLog.entity_id == scope["client_id"],
        AuditLog.details["scope"]["epoch"].as_string() == scope["epoch"]
    ).order_by(AuditLog.id.desc()).limit(MAX_ATTEMPTS * 2 + 1)).all()


def history(rows, scope, now):
    require(len(rows) <= MAX_ATTEMPTS * 2)
    issued, completed = {}, set()
    for row in reversed(rows):
        value = row.details
        require(row.action == ACTION and row.entity_type == ENTITY
                and row.entity_id == scope["client_id"] and row.status == "success"
                and row.actor_user_id is None and row.actor_username is None
                and row.actor_role is None and row.actor_organization_id is None
                and isinstance(value, dict) and value.get("scope") == scope
                and value.get("browser_qualification") is False
                and value.get("physical_qualification") is False
                and value.get("promotion_authorized") is False
                and value.get("deployment_authorized") is False
                and utc(row.created_at) <= utc(now))
        key = value["lease_sha256"]
        require(isinstance(key, str) and DIGEST.fullmatch(key))
        common = {"scope", "lease_sha256", "stage", "first", "browser_qualification",
                  "physical_qualification", "deployment_authorized", "promotion_authorized"}
        if value["stage"] == "issued":
            require(set(value) == common and key not in issued
                    and stamp(value["first"]["sampled_at"]) == utc(row.created_at))
            issued[key] = value["first"]
        else:
            require(value["stage"] == "read_pair" and set(value) == common | {"last"}
                    and key in issued and key not in completed and value["first"] == issued[key]
                    and advances(value["first"], value["last"])
                    and stamp(value["last"]["sampled_at"]) == utc(row.created_at)
                    and utc(row.created_at) < stamp(value["first"]["sampled_at"]) + timedelta(seconds=LEASE_SECONDS))
            completed.add(key)
    require(len(issued) <= MAX_ATTEMPTS and len(completed) <= 1)
    return issued, completed


def record(session, scope, key, first, *, now, last=None):
    from .audit import add_audit_log
    value = {"scope": scope, "lease_sha256": key, "stage": "issued" if last is None else "read_pair",
             "first": first, "browser_qualification": False, "physical_qualification": False,
             "deployment_authorized": False, "promotion_authorized": False}
    if last is not None:
        value["last"] = last
    row = add_audit_log(session, action=ACTION, entity_type=ENTITY,
                        entity_id=scope["client_id"], details=value)
    row.created_at = utc(now).replace(tzinfo=None)
    session.flush()


def deliver(session, response, sequence, lease, *, now):
    """Call only with the production reviewed client lock held."""
    require(type(sequence) is int and sequence in (1, 2) and response["sequence"] == sequence)
    scope, current = response["scope"], metadata(response)
    issued, completed = history(journal_rows(session, scope), scope, now)
    if sequence == 1:
        require(lease is None)
        if completed or len(issued) >= MAX_ATTEMPTS:
            raise identity.Pending("Local read attempts unavailable")
        if issued:
            newest = max(stamp(v["sampled_at"]) for v in issued.values())
            if utc(now) < newest + timedelta(seconds=LEASE_SECONDS + COOLDOWN_SECONDS):
                raise identity.Pending("Local read cooldown")
        lease = secrets.token_hex(32)
        record(session, scope, lease_digest(lease), current, now=now)
    else:
        key = lease_digest(lease)
        require(key in issued and key not in completed)
        first = issued[key]
        require(utc(now) < stamp(first["sampled_at"]) + timedelta(seconds=LEASE_SECONDS))
        if not advances(first, current):
            raise identity.Pending("Fresh measured telemetry pending")
        record(session, scope, key, first, now=now, last=current)
    return {"lease": lease, "projection": response}


def read(client_id, authorization, sequence, lease, *, commit):
    from .db import engine
    # Reject foreign credentials before the more expensive reviewed scope
    # resolution, then revalidate inside the exact locked transaction.
    with Session(engine) as session:
        require_shared_agent_context(session, authorization, client_id=client_id, domain="status")
    with identity.live_scope(commit, journal=True) as (session, policy, _, bound, scope, now):
        try:
            require(scope["client_id"] == client_id)
            actor = require_shared_agent_context(session, authorization, client_id=client_id, domain="status")
            response = private_projection(session, policy, bound, scope, actor.credential,
                                          now=now, sequence=sequence)
            return deliver(session, response, sequence, lease, now=now)
        except identity.Denied:
            # The shared resolver maps ValueError to Pending. A rejected
            # credential/lease is not retryable evidence lag.
            raise HTTPException(403, "Local qualification denied") from None


def http_read(client_id, authorization, sequence, lease):
    from .db import IS_PRODUCTION
    commit = os.environ.get("RENDER_GIT_COMMIT", "")
    if not IS_PRODUCTION or not identity.COMMIT.fullmatch(commit):
        raise HTTPException(404, "Unavailable")
    try:
        # Validate input before any database operation.
        require(type(client_id) is int and 0 < client_id <= 2147483647
                and type(sequence) is int and sequence in (1, 2))
        if sequence == 1:
            require(lease is None)
        else:
            lease_digest(lease)
        result = read(client_id, authorization, sequence, lease, commit=commit)
    except HTTPException:
        raise
    except identity.Pending:
        raise HTTPException(409, "Local qualification pending") from None
    except identity.Denied:
        raise HTTPException(403, "Local qualification denied") from None
    except Exception:
        raise HTTPException(503, "Local qualification unavailable") from None
    return JSONResponse(result, headers={"Cache-Control": "no-store", "Pragma": "no-cache"})



def http_assets(client_id, authorization, lease):
    """Serve the exact image's isolated build to an active local read lease.

    No public static mount, arbitrary path, ordinary user token or OIDC
    identity. The browser never gets the credential or the lease.
    """
    from .db import IS_PRODUCTION, engine
    from .clientflow_local_control_room_assets import read_archive
    from fastapi.responses import Response

    commit = os.environ.get("RENDER_GIT_COMMIT", "")
    if not IS_PRODUCTION or not identity.COMMIT.fullmatch(commit):
        raise HTTPException(404, "Unavailable")
    try:
        require(type(client_id) is int and 0 < client_id <= 2147483647)
        key = lease_digest(lease)
        with Session(engine) as session:
            require_shared_agent_context(session, authorization, client_id=client_id, domain="status")
        with identity.live_scope(commit) as (session, policy, _, bound, scope, now):
            try:
                require(scope["client_id"] == client_id)
                actor = require_shared_agent_context(session, authorization, client_id=client_id, domain="status")
                response = private_projection(session, policy, bound, scope, actor.credential, now=now, sequence=1)
                issued, completed = history(journal_rows(session, response["scope"]), response["scope"], now)
                require(key in issued and key not in completed
                        and utc(now) < stamp(issued[key]["sampled_at"]) + timedelta(seconds=LEASE_SECONDS))
                raw, sha256 = read_archive()
            except identity.Denied:
                raise HTTPException(403, "Local qualification denied") from None
    except HTTPException:
        raise
    except identity.Pending:
        raise HTTPException(409, "Local qualification pending") from None
    except identity.Denied:
        raise HTTPException(403, "Local qualification denied") from None
    except Exception:
        raise HTTPException(503, "Local qualification unavailable") from None
    return Response(raw, media_type="application/octet-stream", headers={
        "Cache-Control": "no-store", "Pragma": "no-cache",
        "X-Content-Type-Options": "nosniff", "X-ClientFlow-Asset-SHA256": sha256,
        "X-ClientFlow-Runtime-Commit": commit})


RESULT_ACTION = "clientflow_local_control_room_worker_result_v1"
RESULT_TRUE = {"rendered_first", "rendered_second", "measured_pair", "cleanup_verified"}
RESULT_FALSE = {"browser_qualification", "physical_qualification", "deployment_authorized", "promotion_authorized"}


def validate_worker_result(result):
    require(isinstance(result, dict) and set(result) == RESULT_TRUE | RESULT_FALSE
            and all(result[k] is True for k in RESULT_TRUE)
            and all(result[k] is False for k in RESULT_FALSE))
    return dict(result)


def accept_worker_result(session, scope, lease, asset_sha256, result, *, now):
    """Corroborated supporting evidence only, not a gate or human receipt."""
    from .audit import add_audit_log
    from .clientflow_local_control_room_assets import read_archive

    validate_worker_result(result)
    key = lease_digest(lease)
    require(isinstance(asset_sha256, str) and DIGEST.fullmatch(asset_sha256))
    rows = journal_rows(session, scope)
    issued, completed = history(rows, scope, now)
    require(key in issued and key in completed
            and utc(now) < stamp(issued[key]["sampled_at"]) + timedelta(seconds=LEASE_SECONDS))
    matches = [row.details for row in rows
               if row.details["stage"] == "read_pair" and row.details["lease_sha256"] == key]
    require(len(matches) == 1)
    existing = session.exec(select(AuditLog.id).where(
        AuditLog.action == RESULT_ACTION, AuditLog.entity_type == ENTITY,
        AuditLog.entity_id == scope["client_id"],
        AuditLog.details["scope"]["epoch"].as_string() == scope["epoch"]).limit(1)).first()
    require(existing is None)
    _, actual_digest = read_archive()
    require(secrets.compare_digest(asset_sha256, actual_digest))
    row = add_audit_log(session, action=RESULT_ACTION, entity_type=ENTITY,
        entity_id=scope["client_id"], details={"scope": scope, "lease_sha256": key,
        "asset_sha256": actual_digest, "first": matches[0]["first"], "last": matches[0]["last"],
        "result": result, "browser_qualification": False, "physical_qualification": False,
        "deployment_authorized": False, "promotion_authorized": False})
    row.created_at = utc(now).replace(tzinfo=None)
    session.flush()


def http_result(client_id, authorization, lease, asset_sha256, result):
    from .db import IS_PRODUCTION, engine

    commit = os.environ.get("RENDER_GIT_COMMIT", "")
    if not IS_PRODUCTION or not identity.COMMIT.fullmatch(commit):
        raise HTTPException(404, "Unavailable")
    try:
        require(type(client_id) is int and 0 < client_id <= 2147483647)
        lease_digest(lease)
        validate_worker_result(result)
        require(isinstance(asset_sha256, str) and DIGEST.fullmatch(asset_sha256))
        with Session(engine) as session:
            require_shared_agent_context(session, authorization, client_id=client_id, domain="status")
        with identity.live_scope(commit, journal=True) as (session, policy, _, bound, scope, now):
            try:
                require(scope["client_id"] == client_id)
                actor = require_shared_agent_context(session, authorization, client_id=client_id, domain="status")
                response = private_projection(session, policy, bound, scope, actor.credential, now=now, sequence=1)
                accept_worker_result(session, response["scope"], lease, asset_sha256, result, now=now)
            except identity.Denied:
                raise HTTPException(403, "Local qualification denied") from None
    except HTTPException:
        raise
    except identity.Pending:
        raise HTTPException(409, "Local qualification pending") from None
    except identity.Denied:
        raise HTTPException(403, "Local qualification denied") from None
    except Exception:
        raise HTTPException(503, "Local qualification unavailable") from None
    return JSONResponse({"recorded": True, **{k: False for k in RESULT_FALSE}},
                        headers={"Cache-Control": "no-store", "Pragma": "no-cache"})
