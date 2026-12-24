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
    value["projection_sha256"] = digest(response)
    validate_metadata(value)
    return value


def validate_metadata(value):
    require(isinstance(value, dict) and set(value) == {"sampled_at", "status_at", "diagnostics_at",
            "client_time_at", "media", "projection_sha256"}
            and isinstance(value["projection_sha256"], str) and DIGEST.fullmatch(value["projection_sha256"]))
    from .client_presence import PRESENCE_TIMEOUT_SECONDS
    observed = stamp(value["sampled_at"])
    require(all(0 <= (observed-stamp(value[k])).total_seconds() <= PRESENCE_TIMEOUT_SECONDS
                for k in ("status_at", "diagnostics_at", "client_time_at")))
    media = value["media"]
    require(isinstance(media, dict) and set(media) == {"generation_id", "sequence", "last_manifest_at", "last_upload_at"}
            and isinstance(media["generation_id"], str) and 0 < len(media["generation_id"]) <= 128
            and type(media["sequence"]) is int and media["sequence"] >= 0
            and stamp(media["last_manifest_at"]) <= stamp(media["last_upload_at"])
            and all(0 <= (observed-stamp(media[k])).total_seconds() <= 45
                    for k in ("last_manifest_at", "last_upload_at")))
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


def scope_for_status(bound, scope, credential, desired, rows):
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
    return {**scope, "epoch": digest(["local-control-room-v3", scope["epoch"],
                                      credential.id, credential.token_version, desired.revision])}


def private_projection(session, policy, bound, scope, credential, *, now, sequence):
    public, raw, desired, rows = projection.verified_control_projection(
        session, policy, bound, scope, now=now)
    local_scope = scope_for_status(bound, scope, credential, desired, rows)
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
        validate_metadata(value["first"])
        if value["stage"] == "issued":
            require(set(value) == common and key not in issued
                    and stamp(value["first"]["sampled_at"]) == utc(row.created_at)
                    and (not issued or utc(row.created_at) >=
                         max(stamp(v["sampled_at"]) for v in issued.values()) +
                         timedelta(seconds=LEASE_SECONDS + COOLDOWN_SECONDS)))
            issued[key] = value["first"]
        else:
            validate_metadata(value["last"])
            require(value["stage"] == "read_pair" and set(value) == common | {"last"}
                    and key in issued and key not in completed and value["first"] == issued[key]
                    and advances(value["first"], value["last"])
                    and stamp(value["last"]["sampled_at"]) == utc(row.created_at)
                    and utc(row.created_at) < stamp(value["first"]["sampled_at"]) + timedelta(seconds=LEASE_SECONDS))
            completed.add(key)
    require(len(issued) <= MAX_ATTEMPTS and len(completed) <= len(issued))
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
        if len(issued) >= MAX_ATTEMPTS:
            raise identity.Pending("Local read attempts unavailable")
        if issued:
            newest = max(stamp(v["sampled_at"]) for v in issued.values())
            if utc(now) < newest + timedelta(seconds=LEASE_SECONDS + COOLDOWN_SECONDS):
                raise identity.Pending("Local read cooldown")
        if completed:
            previous = result_rows(session, scope)
            if previous:
                # A child can retire without completing its RD restart. A
                # later child must use its own media and its own read pair.
                from .routers.remote_desktop_v2 import coordinated_control_read_ready
                generation = current["media"]["generation_id"]
                if (not coordinated_control_read_ready(scope["client_id"])
                        or not distinct_attempt(previous, issued, completed, generation)):
                    raise identity.Pending("Control Room generation already observed")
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
    with identity.live_scope(commit, journal=True, journal_client_id=client_id) as (session, policy, _, bound, scope, now):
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
RESULT_DOMAINS = {"system", "network", "configuration", "diagnostics", "update_inventory"}
RESULT_V2 = {"schema_version", "first_domains", "last_domains", "same_document_verified"}
RESULT_FALSE = {"browser_qualification", "physical_qualification", "deployment_authorized", "promotion_authorized"}
RESULT_DIGESTS = {"first_projection_sha256", "last_projection_sha256"}


def validate_worker_result(result):
    legacy = RESULT_TRUE | RESULT_FALSE | RESULT_DIGESTS
    require(isinstance(result, dict) and set(result) in (legacy, legacy | RESULT_V2)
            and all(result[k] is True for k in RESULT_TRUE)
            and all(result[k] is False for k in RESULT_FALSE)
            and all(isinstance(result[k], str) and DIGEST.fullmatch(result[k]) for k in RESULT_DIGESTS))
    if "schema_version" in result:
        require(type(result["schema_version"]) is int and result["schema_version"] == 2
                and result["same_document_verified"] is True)
        for key in ("first_domains", "last_domains"):
            domains = result[key]
            require(isinstance(domains, dict) and set(domains) == RESULT_DOMAINS
                    and all(v is True for v in domains.values()))
    return dict(result)


def result_rows(session, scope):
    return session.exec(select(AuditLog).where(
        AuditLog.action == RESULT_ACTION, AuditLog.entity_type == ENTITY,
        AuditLog.entity_id == scope["client_id"],
        AuditLog.details["scope"]["epoch"].as_string() == scope["epoch"]
    ).order_by(AuditLog.id.desc()).limit(MAX_ATTEMPTS + 1)).all()


def distinct_attempt(rows, issued, completed, generation):
    """Only previously completed leases for different generations may coexist."""
    if len(rows) >= MAX_ATTEMPTS:
        return False
    keys = set()
    seen = {generation}
    for row in rows:
        details = getattr(row, "details", None)
        if not isinstance(details, dict):
            return False
        key = details.get("lease_sha256")
        if (not isinstance(key, str) or key not in completed or key in keys
                or key not in issued or details.get("first") != issued[key]):
            return False
        previous = issued[key]["media"]["generation_id"]
        if previous in seen:
            return False
        keys.add(key)
        seen.add(previous)
    return True


def verify_result_pair(result, first, last):
    validate_worker_result(result)
    validate_metadata(first)
    validate_metadata(last)
    require(advances(first, last)
            and secrets.compare_digest(result["first_projection_sha256"], first["projection_sha256"])
            and secrets.compare_digest(result["last_projection_sha256"], last["projection_sha256"]))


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
    verify_result_pair(result, matches[0]["first"], matches[0]["last"])
    require(stamp(matches[0]["last"]["sampled_at"]) <= utc(now))
    existing = session.exec(select(AuditLog.id).where(
        AuditLog.action == RESULT_ACTION, AuditLog.entity_type == ENTITY,
        AuditLog.entity_id == scope["client_id"],
        AuditLog.details["scope"]["epoch"].as_string() == scope["epoch"],
        (AuditLog.details["lease_sha256"].as_string() == key) |
        (AuditLog.details["first"]["media"]["generation_id"].as_string() ==
         issued[key]["media"]["generation_id"])).limit(1)).first()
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
        with identity.live_scope(commit, journal=True, journal_client_id=client_id) as (session, policy, _, bound, scope, now):
            try:
                require(scope["client_id"] == client_id)
                actor = require_shared_agent_context(session, authorization, client_id=client_id, domain="status")
                # The browser has already retired. Media may legitimately
                # stop after its second verified read; do not demand a new
                # live generation to accept the completed, bounded receipt.
                _, _, desired, rows = projection.verified_control_projection(
                    session, policy, bound, scope, now=now)
                local_scope = scope_for_status(bound, scope, actor.credential, desired, rows)
                accept_worker_result(session, local_scope, lease, asset_sha256, result, now=now)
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
    # The scope transaction has committed. Refresh through the existing
    # coalesced observer, never while a receipt is uncommitted.
    from .clientflow_qualification_evidence_snapshot import request_refresh
    request_refresh()
    return JSONResponse({"recorded": True, **{k: False for k in RESULT_FALSE}},
                        headers={"Cache-Control": "no-store", "Pragma": "no-cache"})


def verify_result_row(session, row, scope, *, now, completed_at, asset_sha256, read_history=None):
    """Independently re-read the server-owned read pair and media history."""
    from .livestream_v2_models import LivestreamV2Generation

    value = row.details
    require(row.action == RESULT_ACTION and row.entity_type == ENTITY
            and row.entity_id == scope["client_id"] and row.status == "success"
            and row.actor_user_id is None and row.actor_username is None
            and row.actor_role is None and row.actor_organization_id is None
            and isinstance(value, dict) and set(value) == {"scope", "lease_sha256", "asset_sha256",
                    "first", "last", "result", *RESULT_FALSE}
            and value["scope"] == scope and all(value[k] is False for k in RESULT_FALSE)
            and isinstance(value["lease_sha256"], str) and DIGEST.fullmatch(value["lease_sha256"])
            and isinstance(value["asset_sha256"], str)
            and secrets.compare_digest(value["asset_sha256"], asset_sha256))
    if read_history is None:
        rows = journal_rows(session, scope)
        issued, completed = history(rows, scope, now)
    else:
        rows, issued, completed = read_history
    key = value["lease_sha256"]
    require(key in issued and key in completed and value["first"] == issued[key])
    pair = [r.details for r in rows if r.details["stage"] == "read_pair"
            and r.details["lease_sha256"] == key]
    require(len(pair) == 1 and pair[0]["first"] == value["first"] and pair[0]["last"] == value["last"])
    first, last = value["first"], value["last"]
    verify_result_pair(value["result"], first, last)
    require(utc(completed_at) <= stamp(first["sampled_at"]) < stamp(last["sampled_at"])
            <= utc(row.created_at) <= utc(now)
            and utc(row.created_at) < stamp(first["sampled_at"]) + timedelta(seconds=LEASE_SECONDS))
    # Publication may be retired now. Require its durable server generation
    # to corroborate both already sampled manifest checkpoints.
    a, b = first["media"], last["media"]
    generation = session.get(LivestreamV2Generation, a["generation_id"])
    if generation is None:
        return None
    require(generation.id == a["generation_id"] == b["generation_id"]
            and generation.client_id == scope["client_id"]
            and generation.state in {"running", "stopping", "stopped", "superseded"}
            and generation.error_code is None
            and utc(completed_at) <= utc(generation.created_at) <= utc(generation.started_at)
            <= stamp(a["last_manifest_at"]) <= stamp(b["last_manifest_at"])
            <= utc(generation.last_manifest_at) <= utc(generation.last_upload_at) <= utc(now)
            and stamp(b["last_upload_at"]) <= utc(generation.last_upload_at)
            and type(generation.last_sequence) is int and generation.last_sequence >= b["sequence"]
            and all(t is None or stamp(last["sampled_at"]) <= utc(t) <= utc(now)
                    for t in (generation.stopped_at, generation.superseded_at)))
    verified = {"local_control_read_pair_reverified": True, "local_control_worker_result_reverified": True,
            "exact_projection_digests_verified": True, "media_history_reverified": True,
            "client_id": scope["client_id"], "release_id": scope["release_id"],
            "runtime_commit": scope["runtime_commit"], **{k: False for k in RESULT_FALSE}}
    if value["result"].get("schema_version") == 2:
        # The exact archive and both projection digests have been checked.
        # This is a reverified worker receipt, not a server-side DOM claim.
        verified.update(local_control_receipt_version=2,
                        rendered_domain_pair_receipt_reverified=True,
                        same_document_receipt_reverified=True)
    return verified


def current_observation_scope(session, client_id, *, runtime_commit, now):
    """Resolve the current authenticated private read epoch without live media."""
    from . import clientflow_native_rdp_qualification as rd
    from . import clientflow_livestream_browser_qualification as ls
    from .client_domain_models import ClientDomainCredential
    from .clientflow_qualification_installation import resolve
    from .clientflow_operator_browser_checkpoint import epoch_digest

    rd_bound = rd.context(session, client_id, runtime_commit=runtime_commit, now=now)
    ls_bound = ls.context(session, client_id, runtime_commit=runtime_commit, now=now)
    if rd_bound is None or ls_bound is None:
        return None
    epoch, policy = resolve(session, client_id)
    require(rd_bound["deployment_id"] == epoch.id and policy.enabled is False)
    scope = {"runtime_commit": runtime_commit, "release_id": policy.target["target_release_id"],
             "source_commit": policy.target["source_commit"], "client_id": client_id,
             "epoch": epoch_digest(rd_bound, ls_bound, policy.revision)}
    _, _, desired, status_rows = projection.verified_control_projection(
        session, policy, rd_bound, scope, now=now)
    status = status_rows.get((client_id, "status"))
    if status is None or not isinstance(status.status_payload, dict) or status.status_payload.get(CAPABILITY) != 1:
        return None
    credential = session.get(ClientDomainCredential, status.credential_id)
    require(credential is not None)
    local_scope = scope_for_status(rd_bound, scope, credential, desired, status_rows)
    return local_scope, epoch, policy, rd_bound


def retry_available(session, client_id, *, runtime_commit, now, window=None):
    """Only allow a missing result with an actual eligible durable read budget."""
    current=current_observation_scope(session,client_id,runtime_commit=runtime_commit,now=now)
    if current is None:
        return False
    scope,_,_,_=current
    rows=result_rows(session,scope)
    if rows and window is None:
        return False
    issued,completed=history(journal_rows(session,scope),scope,now)
    if rows and not distinct_attempt(rows, issued, completed, window[0]):
        return False
    return len(issued)<MAX_ATTEMPTS and (not issued or utc(now)>=
        max(stamp(v["sampled_at"]) for v in issued.values())+
        timedelta(seconds=LEASE_SECONDS+COOLDOWN_SECONDS))


def observe(session, client_id, *, runtime_commit, now, functional=None, windows=None):
    """Read-only current-epoch supporting evidence, no snapshot recursion."""
    from .clientflow_local_control_room_assets import read_archive
    current=current_observation_scope(session,client_id,runtime_commit=runtime_commit,now=now)
    if current is None:
        return None
    local_scope,epoch,policy,rd_bound=current
    rows = result_rows(session, local_scope)
    require(len(rows) <= MAX_ATTEMPTS)
    if not rows:
        return None
    from . import clientflow_coordinated_viewer as coordinated
    window = None
    if functional is not None:
        if windows is None:
            windows = {}
            coordinated.observe_browser_receipt(session, client_id, functional,
                runtime_commit=runtime_commit, now=now, windows=windows)
        # Match the independent private read to the exact RD installation
        # and credential before joining on the resumed media interval.
        if windows:
            require(set(windows) == {functional["session_id"]}
                    and rd_bound["client_id"] == client_id == local_scope["client_id"]
                    and functional["deployment_id"] == epoch.id == rd_bound["deployment_id"]
                    and functional["runtime_commit"] == runtime_commit == rd_bound["runtime_commit"]
                    and functional["boot_id"] == rd_bound["boot_id"]
                    and functional["credential_id"] == rd_bound["credential_id"]
                    and rd_bound["release_id"] == local_scope["release_id"])
            window = windows[functional["session_id"]]
    _, sha = read_archive()
    journal = journal_rows(session, local_scope)
    issued, completed = history(journal, local_scope, now)
    # Verify all retained rows. Never search backwards for convenient
    # evidence or combine a newer RD run with an older browser session.
    seen_keys, seen_generations = set(), set()
    selected = None
    for index, row in enumerate(rows):
        verified = verify_result_row(session, row, local_scope, now=now,
            completed_at=epoch.completed_at, asset_sha256=sha,
            read_history=(journal, issued, completed))
        value = row.details
        key = value["lease_sha256"]
        first, last = value["first"], value["last"]
        generation = first["media"]["generation_id"]
        require(key not in seen_keys and generation not in seen_generations)
        seen_keys.add(key)
        seen_generations.add(generation)
        if index or verified is None:
            continue
        selected = verified
        verified.update(deployment_id=epoch.id, boot_id=rd_bound["boot_id"], revision=policy.revision,
                        source_commit=local_scope["source_commit"])
        if functional is not None:
            linked = coordinated.contains_pair(window, first, last)
            verified["coordinated_rd_livestream_control_pair_reverified"] = linked
            if verified.get("local_control_receipt_version") == 2:
                verified["coordinated_bounded_tab_switch_reverified"] = linked
                verified["coordinated_epoch_reverified"] = window is not None
                # Both renderings and browser cleanup precede the verified
                # worker result. A late submission cannot prove this window.
                verified["rendered_before_viewer_expiry"] = linked and utc(row.created_at) <= window[2]
    return selected
