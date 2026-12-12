"""Durable, non-authorizing receipt for the isolated machine browser surface.

The server checks two exact response body digests against the live lease.
The canonical OIDC runner signs the completed actual Chromium observations.
The journal never stores response bodies, private keys or bearer tokens.
It is supporting evidence, not the ordinary operator browser receipt.
"""
from datetime import datetime
import re

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from sqlmodel import select

from .clientflow_machine_browser_identity import canonical, require, DIGEST, SIGNATURE, COMMIT, RUN_ID
from .clientflow_rd_qualification_binding import utc
from .models import AuditLog

ACTION = "clientflow_machine_browser_isolated_read_v1"
ENTITY = "clientflow_qualification_browser"
DOMAIN = b"clientflow/machine-browser-read-receipt/v1\x00"  # historical journal only
DOMAIN_V2 = b"clientflow/machine-browser-read-receipt/v2\x00"
DOMAIN_V3 = b"clientflow/machine-browser-read-receipt/v3\x00"
DOMAIN_V4 = b"clientflow/machine-browser-read-receipt/v4\x00"
MIN_AUTO_REFRESH_SECONDS = 20
MAX_RECEIPTS_PER_EPOCH = 32
SCOPE_KEYS = {"runtime_commit", "source_commit", "release_id", "client_id", "epoch"}
REPORT_KEYS = {"schema_version", "scope", "run_id", "lease_sha256", "response_sha256",
               "rendered_read_pair", "fleet_search_round_trip"}


def matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def validate_report(report, signature, public_key):
    require(isinstance(report, dict) and type(report.get("schema_version")) is int
            and report["schema_version"] in (1, 2, 3, 4))
    version = report["schema_version"]
    fields = REPORT_KEYS | ({"automatic_refresh_verified"} if version >= 2 else set())
    if version >= 3:
        fields |= {"machine_history_sha256", "machine_history_rendered"}
    if version == 4:
        fields |= {"release_surface_sha256", "release_surface_rendered"}
    require(set(report) == fields
            and (version == 1 or report["automatic_refresh_verified"] is True)
            and (version < 3 or (matches(DIGEST, report["machine_history_sha256"])
                                 and report["machine_history_rendered"] is True))
            and (version < 4 or (matches(DIGEST, report["release_surface_sha256"])
                                 and report["release_surface_rendered"] is True))
            and isinstance(report["scope"], dict) and set(report["scope"]) == SCOPE_KEYS
            and matches(RUN_ID, report["run_id"]) and matches(DIGEST, report["lease_sha256"])
            and isinstance(report["response_sha256"], list) and len(report["response_sha256"]) == 2
            and all(matches(DIGEST, value) for value in report["response_sha256"])
            and report["response_sha256"][0] != report["response_sha256"][1]
            and report["rendered_read_pair"] is True and report["fleet_search_round_trip"] is True
            and matches(SIGNATURE, signature) and matches(DIGEST, public_key))
    scope = report["scope"]
    require(matches(COMMIT, scope["runtime_commit"]) and matches(COMMIT, scope["source_commit"])
            and matches(DIGEST, scope["epoch"]) and type(scope["client_id"]) is int
            and 0 < scope["client_id"] <= 2147483647
            and isinstance(scope["release_id"], str) and len(scope["release_id"]) <= 80
            and re.fullmatch(r"clientflow-[0-9]+\.[0-9]+\.[0-9]+-seq-[1-9][0-9]*", scope["release_id"]))
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_key)).verify(
            bytes.fromhex(signature), {1: DOMAIN, 2: DOMAIN_V2, 3: DOMAIN_V3, 4: DOMAIN_V4}[version] + canonical(report))
    except InvalidSignature:
        require(False)


def _stamp(value):
    require(isinstance(value, str) and 0 < len(value) <= 64)
    stamp = datetime.fromisoformat(value)
    require(stamp.tzinfo is not None)
    return utc(stamp)


def _status_stamp(row):
    from .client_presence import PRESENCE_TIMEOUT_SECONDS
    observed = _stamp(row["sampled_at"])
    reported = _stamp(row["status_reported_at"])
    require(0 <= (observed-reported).total_seconds() <= PRESENCE_TIMEOUT_SECONDS)
    return reported


def read_metadata(response, digest):
    """Server-owned timestamps from the same exact response, not browser input."""
    entry = {"sha256": digest, "sampled_at": response["sampled_at"],
             "status_reported_at": response["projection"]["control"]["presence"]["status"]["status_reported_at"]}
    from .clientflow_machine_browser_projection import history_digest, release_surface_digest
    release = response["projection"]["release"]
    entry["history_sha256"] = history_digest(release["history"])
    entry["release_surface_sha256"] = release_surface_digest(release)
    require(entry["history_sha256"] == release["history_sha256"] and matches(DIGEST, digest)
            and entry["release_surface_sha256"] == release["surface_sha256"])
    _status_stamp(entry)
    return entry


def advances_read(first, last):
    return ((_stamp(last["sampled_at"])-_stamp(first["sampled_at"])).total_seconds()
            >= MIN_AUTO_REFRESH_SECONDS and _status_stamp(last) > _status_stamp(first))


def _validate_reads(reads, report, *, now):
    version = report["schema_version"]
    fields = {"sha256", "sampled_at"} | ({"status_reported_at"} if version >= 2 else set())
    if version >= 3:
        fields.add("history_sha256")
    if version == 4:
        fields.add("release_surface_sha256")
    require(isinstance(reads, list) and len(reads) == 2
            and all(isinstance(row, dict) and set(row) == fields for row in reads)
            and [row["sha256"] for row in reads] == report["response_sha256"])
    first, last = [_stamp(row["sampled_at"]) for row in reads]
    require(first < last <= utc(now) and (utc(now)-first).total_seconds() <= 180)
    if version >= 2:
        require(advances_read(*reads))
    if version >= 3:
        require(all(row["history_sha256"] == report["machine_history_sha256"] for row in reads))
    if version == 4:
        require(all(row["release_surface_sha256"] == report["release_surface_sha256"] for row in reads))


def _rows(session, scope):
    return session.exec(select(AuditLog).where(
        AuditLog.action == ACTION, AuditLog.entity_type == ENTITY,
        AuditLog.entity_id == scope["client_id"],
        AuditLog.details["report"]["scope"]["epoch"].as_string() == scope["epoch"]
    ).order_by(AuditLog.id.desc()).limit(MAX_RECEIPTS_PER_EPOCH + 1)).all()


def verify_row(row, scope, *, now):
    require(row is not None and row.action == ACTION and row.entity_type == ENTITY
            and row.entity_id == scope["client_id"] and row.status == "success"
            and row.actor_user_id is None and row.actor_username is None
            and row.actor_role is None and row.actor_organization_id is None
            and row.target_user_id is None
            and isinstance(row.details, dict)
            and set(row.details) == {"report", "signature", "public_key", "reads",
                                    "authority", "physical_qualification", "promotion_authorized"}
            and row.details["authority"] == "verified_canonical_oidc_ephemeral_runner"
            and row.details["physical_qualification"] is False
            and row.details["promotion_authorized"] is False
            and utc(row.created_at) <= utc(now))
    value = row.details
    validate_report(value["report"], value["signature"], value["public_key"])
    require(value["report"]["scope"] == scope)
    _validate_reads(value["reads"], value["report"], now=row.created_at)
    return {"isolated_browser_read_receipt_verified": True,
            "rendered_read_pair": True, "fleet_search_round_trip": True,
            "browser_qualification": False, "physical_qualification": False,
            "promotion_authorized": False, "deployment_authorized": False,
            **({"isolated_automatic_refresh_verified": True} if value["report"]["schema_version"] >= 2 else {}),
            **({"machine_order_history_rendered_verified": True} if value["report"]["schema_version"] >= 3 else {}),
            **({"machine_release_surface_rendered_verified": True} if value["report"]["schema_version"] == 4 else {})}


def record(session, scope, report, signature, public_key, reads, *, now):
    """Called under the current client lock by the exact completed lease."""
    from .audit import add_audit_log

    validate_report(report, signature, public_key)
    require(report["scope"] == scope)
    _validate_reads(reads, report, now=now)
    rows = _rows(session, scope)
    require(len(rows) <= MAX_RECEIPTS_PER_EPOCH)
    if report["schema_version"] < 4:
        require(len(rows) <= 1)
        if rows:
            return verify_row(rows[0], scope, now=now)
    else:
        digests = set()
        matching = None
        for previous in rows:
            verified = verify_row(previous, scope, now=now)
            prior = previous.details["report"]
            require(verified.get("machine_release_surface_rendered_verified") is True
                    and prior["release_surface_sha256"] not in digests)
            digests.add(prior["release_surface_sha256"])
            if prior["release_surface_sha256"] == report["release_surface_sha256"]:
                require(prior["machine_history_sha256"] == report["machine_history_sha256"])
                matching = verified
        if matching is not None:
            return matching
        require(len(rows) < MAX_RECEIPTS_PER_EPOCH)
    row = add_audit_log(session, action=ACTION, entity_type=ENTITY,
        entity_id=scope["client_id"], details={"report": report, "signature": signature,
            "public_key": public_key, "reads": reads,
            "authority": "verified_canonical_oidc_ephemeral_runner",
            "physical_qualification": False, "promotion_authorized": False})
    row.created_at = utc(now).replace(tzinfo=None)
    result = verify_row(row, scope, now=now)
    session.flush()
    return result


def observe(session, client_id, *, runtime_commit, now):
    """Independent, read-only revalidation of the current epoch's journal."""
    from . import clientflow_native_rdp_qualification as rd
    from . import clientflow_livestream_browser_qualification as ls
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
    rows = _rows(session, scope)
    require(len(rows) <= MAX_RECEIPTS_PER_EPOCH)
    if not rows:
        return None
    newest = verify_row(rows[0], scope, now=now)
    if newest.get("machine_release_surface_rendered_verified") is True:
        from .clientflow_machine_browser_projection import observe_release_surface
        surface = observe_release_surface(session, policy, epoch, scope, now=now)
        digests = set()
        result = None
        for row in rows:
            checked = verify_row(row, scope, now=now)
            report = row.details["report"]
            require(checked.get("machine_release_surface_rendered_verified") is True
                    and report["release_surface_sha256"] not in digests)
            digests.add(report["release_surface_sha256"])
            if report["release_surface_sha256"] == surface["surface_sha256"]:
                require(report["machine_history_sha256"] == surface["history_sha256"])
                result = checked
        if result is None:
            return None
        result.update(runtime_commit=runtime_commit, deployment_id=epoch.id,
                      boot_id=rd_bound["boot_id"], release_id=scope["release_id"],
                      source_commit=scope["source_commit"], client_id=client_id,
                      revision=policy.revision)
        return result
    require(len(rows) == 1)
    result = newest
    if result.get("machine_order_history_rendered_verified") is True:
        from .clientflow_machine_browser_projection import observe_history, history_digest
        require(history_digest(observe_history(session, policy, epoch, scope, now=now))
                == rows[0].details["report"]["machine_history_sha256"])
    return result
