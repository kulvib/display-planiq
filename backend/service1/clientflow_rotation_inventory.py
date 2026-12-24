"""One-shot authenticated fleet inventory. This is observation, never rotation authority.

Reuse the shared System command claim and completion protocol. A report can
support a reviewed rotation only if the exact fleet, source registry, boot,
credential version and durable installation evidence still match under lock.
No browser-driven fleet polling, new credential domain, migration or deletion endpoint.
The server maintains bounded fresh evidence only during a closed promoted standard.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
import uuid

from sqlmodel import select

from .client_domain_models import ClientCommand, ClientDomainCredential, ClientDomainStatus
from .clientflow_managed_release_registry import load_registry
from .clientflow_rotation_planning import fingerprint
from .models import Client
from .system_control import system_status_has_broker, utcnow
from .realtime_wakeup import queue_wakeup_after_commit, queue_release_admin_wakeup

ACTION = "rotation_inventory"
NAMESPACE = uuid.UUID("c8de9804-9ac7-448b-ac46-ef685c410f93")
MAX_CLIENTS = 1000
TTL_SECONDS = 300
AUTO_REFRESH_AFTER = timedelta(minutes=8)
AUTO_RETRY_AFTER = timedelta(minutes=2)
ROTATION_PREFIX = "rotation-inventory:"
ROLLBACK_PREFIX = "rollback-inventory:"
PAYLOAD_FIELDS = {"survey_id", "registry_fingerprint", "credential_id",
                  "credential_token_version", "organization_id", "boot_id"}


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _uuid(value):
    try:
        require(isinstance(value, str) and str(uuid.UUID(value)) == value, "Invalid survey UUID")
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError("Invalid survey UUID") from exc
    return value


def _hash(value):
    require(isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value),
            "Invalid survey registry fingerprint")
    return value


def command_id(survey_id, client_id):
    return str(uuid.uuid5(NAMESPACE, _uuid(survey_id) + ":" + str(client_id)))


def _aware(value):
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _fleet(session, *, lock=False, schedule=False):
    query = (select(Client.id, Client.status, Client.deleted_at, Client.organization_id,
                    Client.last_boot_id) if schedule else select(Client))
    query = query.order_by(Client.id).limit(MAX_CLIENTS + 1)
    if lock:
        query = query.with_for_update()
    rows = session.exec(query).all()
    require(0 < len(rows) <= MAX_CLIENTS
            and all(row.status == "approved" and row.deleted_at is None for row in rows),
            "Complete approved fleet required")
    return {row.id: row for row in rows}


def _credential_map(session, ids, *, schedule=False):
    query = (select(ClientDomainCredential.id, ClientDomainCredential.client_id,
                    ClientDomainCredential.domain, ClientDomainCredential.revoked_at,
                    ClientDomainCredential.token_version) if schedule else select(ClientDomainCredential))
    rows = session.exec(query.where(
        ClientDomainCredential.client_id.in_(list(ids)),
        ClientDomainCredential.domain == "system",
        ClientDomainCredential.revoked_at.is_(None))).all()
    result = {row.client_id: row for row in rows}
    require(len(result) == len(rows) and set(result) == set(ids),
            "Complete active System credential inventory required")
    return result


def _statuses(session, ids):
    rows = session.exec(select(ClientDomainStatus).where(
        ClientDomainStatus.client_id.in_(list(ids)), ClientDomainStatus.domain == "system")).all()
    return {row.client_id: row for row in rows}


def _binding(client, credential, status, *, survey_id, registry_fingerprint, now):
    require(credential.client_id == client.id and credential.domain == "system"
            and credential.revoked_at is None and type(credential.token_version) is int
            and system_status_has_broker(status)
            and status.credential_id == credential.id
            and type(status.status_payload.get("rotation_inventory_protocol")) is int
            and status.status_payload["rotation_inventory_protocol"] == 1
            and now - timedelta(seconds=120) <= status.reported_at <= now + timedelta(seconds=30)
            and status.boot_id == client.last_boot_id,
            "Current authenticated rotation survey channel required")
    return {"survey_id": _uuid(survey_id), "registry_fingerprint": _hash(registry_fingerprint),
            "credential_id": _uuid(credential.id), "credential_token_version": credential.token_version,
            "organization_id": client.organization_id, "boot_id": _uuid(status.boot_id)}


def _survey_scope_allowed(row, registry):
    # The existing root helper is a read-only observation. Its server-owned
    # command purpose is deliberately not part of the v1 client payload.
    # A rollback observation may run while ordinary ordering is open; it
    # must never be accepted as evidence for a storage rotation.
    if row.idempotency_key == ROLLBACK_PREFIX + row.id:
        return True
    return (row.idempotency_key == ROTATION_PREFIX + row.id
            and registry["active"]["enabled"] is False)


def _rows(session, survey_id, *, schedule=False):
    _uuid(survey_id)
    # Never hydrate the full per-release inventories for a timer decision.
    # Both scheduling passes use column rows, so no ORM identity cached by
    # the advisory pass can mask a concurrent change under the locks.
    query = (select(ClientCommand.id, ClientCommand.client_id, ClientCommand.domain,
                    ClientCommand.command_type, ClientCommand.schema_version, ClientCommand.payload,
                    ClientCommand.status, ClientCommand.expires_at, ClientCommand.requested_at,
                    ClientCommand.completed_at,
                    ClientCommand.result["survey"]["report"]["observed_at"].as_string().label("survey_time"))
             if schedule else select(ClientCommand))
    rows = session.exec(query.where(ClientCommand.domain == "system",
        ClientCommand.command_type == ACTION, ClientCommand.idempotency_key.like(ROTATION_PREFIX + "%"),
        ClientCommand.payload["survey_id"].as_string() == survey_id)
        .order_by(ClientCommand.client_id).limit(MAX_CLIENTS + 1)).all()
    require(len(rows) <= MAX_CLIENTS and len({row.client_id for row in rows}) == len(rows),
            "Ambiguous rotation survey batch")
    return {row.client_id: row for row in rows}


def _observed_at(row):
    if hasattr(row, "survey_time"):
        return datetime.fromisoformat(row.survey_time)
    return datetime.fromisoformat(row.result["survey"]["report"]["observed_at"])


def _public_batch(survey_id, rows, *, now):
    states = {}
    for cid, row in rows.items():
        state = row.status
        if state in {"queued", "claimed"} and row.expires_at <= now:
            state = "expired"
        elif state == "succeeded":
            try:
                observed = _observed_at(row)
                if (observed.tzinfo is None or row.completed_at is None
                        or not _aware(now)-timedelta(minutes=10) <= observed <= _aware(now)+timedelta(seconds=30)
                        or not _aware(now)-timedelta(minutes=10) <= _aware(row.completed_at) <= _aware(now)+timedelta(seconds=30)):
                    state = "expired"
            except (TypeError, ValueError, KeyError, AttributeError):
                state = "failed"
        states[cid] = state
    return {"survey_id": survey_id, "client_count": len(rows),
            "clients": [{"client_id": cid, "state": state} for cid, state in states.items()],
            "all_reported": bool(rows and all(state == "succeeded" for state in states.values())),
            "rotation_authorized": False, "deletion_authorized": False}


def queue_surveys(session, *, survey_id, expected_registry_fingerprint, actor_user_id):
    from .clientflow_managed_rollback_preparation import _actor
    _actor(session, actor_user_id)
    registry = load_registry()
    require(fingerprint(registry) == _hash(expected_registry_fingerprint)
            and registry["active"]["enabled"] is False, "Closed reviewed registry required")
    clients = _fleet(session, lock=True)
    credentials = _credential_map(session, clients)
    return _queue_locked_surveys(session, survey_id=survey_id,
        expected_registry_fingerprint=expected_registry_fingerprint,
        actor_user_id=actor_user_id, clients=clients, credentials=credentials, now=utcnow())


def _queue_locked_surveys(session, *, survey_id, expected_registry_fingerprint,
                          actor_user_id, clients, credentials, now):
    from .clientflow_managed_rollout import require_quiescent_release_authority
    existing = _rows(session, survey_id)
    if existing:
        require(set(existing) == set(clients)
                and all(row.id == command_id(survey_id, cid)
                        and row.payload.get("registry_fingerprint") == expected_registry_fingerprint
                        and row.payload.get("organization_id") == clients[cid].organization_id
                        and row.payload.get("credential_id") == credentials[cid].id
                        and row.payload.get("credential_token_version") == credentials[cid].token_version
                        for cid, row in existing.items()), "Existing rotation survey binding differs")
        return _public_batch(survey_id, existing, now=now)
    require_quiescent_release_authority(session, now=now)
    statuses = _statuses(session, clients)
    # Validate the WHOLE fleet before adding even one command.
    payloads = {cid: _binding(client, credentials[cid], statuses.get(cid),
                survey_id=survey_id, registry_fingerprint=expected_registry_fingerprint, now=now)
                for cid, client in clients.items()}
    for cid, payload in payloads.items():
        identifier = command_id(survey_id, cid)
        row = ClientCommand(id=identifier, client_id=cid, domain="system", command_type=ACTION,
            schema_version=1, payload=payload, idempotency_key=ROTATION_PREFIX + identifier,
            requested_by_user_id=actor_user_id, requested_at=now, available_at=now,
            expires_at=now + timedelta(seconds=TTL_SECONDS), status="queued", max_attempts=3)
        session.add(row)
        existing[cid] = row
        queue_wakeup_after_commit(session, domain="system", client_id=cid)
    session.flush()
    queue_release_admin_wakeup(session)
    return _public_batch(survey_id, existing, now=now)


def _automatic_refresh_due(rows, clients, credentials, *, registry_fingerprint, now):
    """Bound refreshes and retries; a still-running batch is never superseded."""
    if not rows:
        return True
    batch = _public_batch(next(iter(rows.values())).payload["survey_id"], rows, now=now)
    if any(row["state"] in {"queued", "claimed"} for row in batch["clients"]):
        return False
    last_request = max(_aware(row.requested_at) for row in rows.values())
    if _aware(now) - last_request < AUTO_RETRY_AFTER:
        return False
    if not batch["all_reported"] or set(rows) != set(clients):
        return True
    if not all(_request_matches(row, credentials[cid], clients[cid],
                               registry_fingerprint=registry_fingerprint)
               for cid, row in rows.items()):
        return True
    oldest = min(min(_aware(row.completed_at), _aware(_observed_at(row))) for row in rows.values())
    return _aware(now) - oldest >= AUTO_REFRESH_AFTER


def _closed_observation_binding(active, control):
    """Either exact closed source or exact closed promoted target; observation only."""
    if control is None or active["enabled"] is not False:
        return False
    return ((control.stable_release_id == active.get("source_release_id")
             and control.revision == active["revision"])
            or (control.stable_release_id == active["target_release_id"]
                and control.revision == active["revision"] + 1))


def release_changed_since_survey(session, client_id, requested_at):
    """A closed rollback can change installation without a new deployment row."""
    return _history_changed(session, {client_id: requested_at})


def _history_changed(session, requests):
    """At most two indexed existence checks for the entire survey.

    Normally one request timestamp covers the fleet. Keep the precise
    per-client boundary even for a historical batch with mixed timestamps.
    """
    from sqlalchemy import case
    from .clientflow_update_models import ClientFlowDeployment as Deployment, ClientFlowDeploymentEvent as Event
    require(0 < len(requests) <= MAX_CLIENTS, "Invalid release history scope")
    earliest = min(requests.values())
    scope = Deployment.client_id.in_(list(requests))
    def since(column):
        if all(value == earliest for value in requests.values()):
            return column >= earliest
        return (column >= earliest) & (column >= case(requests, value=Deployment.client_id))

    if session.exec(select(Deployment.id).where(
            scope, since(Deployment.requested_at)).limit(1)).first() is not None:
        return True
    # Heartbeats never invalidate inventory. A reconciled retirement does.
    return session.exec(select(Event.id).join(Deployment,
        Deployment.id == Event.deployment_id).where(
        scope, since(Event.received_at), Event.event_type.in_((
            "succeeded", "failed", "cancelled", "rolled_back", "recovery_failed",
            "managed_rollback_preparation_requested", "managed_rollback_execution_closed",
            "managed_rollback_cancellation_acknowledged", "managed_local_retention_reconciled",
        ))).limit(1)).first() is not None


def _schedule_due(session, clients, credentials, pin, now):
    try:
        survey_id = latest_survey_id(session, source_registry_fingerprint=pin)
    except ValueError:
        return True
    rows = _rows(session, survey_id, schedule=True)
    require(bool(rows), "Latest survey batch missing")
    if _automatic_refresh_due(rows, clients, credentials, registry_fingerprint=pin, now=now):
        return True
    if (_aware(now) - max(_aware(row.requested_at) for row in rows.values()) < AUTO_RETRY_AFTER
            or not _public_batch(survey_id, rows, now=now)["all_reported"]):
        return False
    return _history_changed(session, {cid: row.requested_at for cid, row in rows.items()})


def maintain_automatic_surveys(session):
    """Server-owned observation only. No human actor or execution authority.

    All client locks precede the control lock, matching promotion ordering.
    Recheck the latest batch under those locks across concurrent workers.
    Both exact closed source and promoted target may be observed.
    Never schedule on an open policy, an unbound selector, or a busy fleet.
    A transaction rollback on any denial leaves no partial survey.
    """
    from . import clientflow_managed_rollout as managed
    from .clientflow_release_admin_models import ClientFlowReleaseControl
    registry = load_registry()
    active = registry["active"]
    if active["enabled"] is not False:
        return None
    control = session.get(ClientFlowReleaseControl, 1)
    if not _closed_observation_binding(active, control):
        return None
    pin = fingerprint(registry)
    # An unlocked read can only postpone work until the next regular tick.
    # No command, lock, wakeup or accepted evidence on the idle path.
    clients = _fleet(session, schedule=True)
    credentials = _credential_map(session, clients, schedule=True)
    if not _schedule_due(session, clients, credentials, pin, utcnow()):
        return None
    clients = _fleet(session, lock=True, schedule=True)
    control = session.exec(select(ClientFlowReleaseControl).where(
        ClientFlowReleaseControl.id == 1).execution_options(populate_existing=True)
        .with_for_update()).one_or_none()
    require(control is not None, "Release control missing")
    snapshot = managed.require_managed_binding(managed.load_catalog(), control)
    require(_closed_observation_binding(active, control)
            and snapshot["target_release_id"] == control.stable_release_id,
            "Exact closed standard required")
    credentials = _credential_map(session, clients, schedule=True)
    now = utcnow()
    if not _schedule_due(session, clients, credentials, pin, now):
        return None
    return _queue_locked_surveys(session, survey_id=str(uuid.uuid4()),
        expected_registry_fingerprint=pin, actor_user_id=None,
        clients=clients, credentials=credentials, now=now)


def batch_status(session, survey_id):
    rows = _rows(session, survey_id)
    require(bool(rows), "Unknown rotation survey")
    return _public_batch(survey_id, rows, now=utcnow())


def _request_matches(row, credential, client, *, registry_fingerprint):
    payload = row.payload
    return bool(isinstance(payload, dict) and set(payload) == PAYLOAD_FIELDS
        and row.domain == "system" and row.command_type == ACTION and row.schema_version == 1
        and row.client_id == credential.client_id == client.id
        and credential.domain == "system" and credential.revoked_at is None
        and client.status == "approved" and client.deleted_at is None
        and payload["credential_id"] == credential.id
        and type(payload["credential_token_version"]) is int
        and payload["credential_token_version"] == credential.token_version
        and payload["organization_id"] == client.organization_id
        and payload["boot_id"] == client.last_boot_id
        and payload["registry_fingerprint"] == registry_fingerprint
        and row.id == command_id(payload["survey_id"], client.id))


def claim_allowed(session, row, credential):
    try:
        client = session.get(Client, credential.client_id)
        registry = load_registry()
        if client is None or not _survey_scope_allowed(row, registry) or not _request_matches(
                row, credential, client, registry_fingerprint=fingerprint(registry)):
            return False
        status = _statuses(session, [client.id]).get(client.id)
        return row.payload == _binding(client, credential, status, survey_id=row.payload["survey_id"],
            registry_fingerprint=row.payload["registry_fingerprint"], now=utcnow())
    except (ValueError, RuntimeError, OSError, TypeError, KeyError):
        return False


def reconcile_rotation_surveys(registry, database, surveys, *, now):
    """Match independently collected root reports to locked durable history.

    The digest detects inconsistent evidence, not authenticity. The caller
    still owns trusted collection, freshness at execution, and all independent
    archive/restore and maintenance gates. No mutation or authorization here.
    """
    if (database.get("database_snapshot_complete") is not True or database.get("blockers")
            or not isinstance(surveys, dict) or set(surveys) != set(database["clients"])
            or now.tzinfo is None):
        raise ValueError("Incomplete external rotation survey")
    registered = {row["snapshot"]["target_release_id"]: row["snapshot"] for row in registry["releases"]}
    from .clientflow_historical_inventory import load_historical_inventory
    historical = load_historical_inventory()
    if set(historical) & set(registered):
        raise ValueError("Historical inventory overlaps managed registration")
    installed, high_water = {}, {}
    for cid, report in surveys.items():
        durable = database["clients"][cid]
        if (type(cid) is not int or cid <= 0 or durable["evidence"] != "durable_installation"
                or not isinstance(report, dict)
                or set(report) != {"schema_version","client_id","observed_at","inventory","inventory_sha256","deletion_authorized"}
                or type(report["schema_version"]) is not int or report["schema_version"] != 1
                or type(report["client_id"]) is not int or report["client_id"] != cid
                or report["deletion_authorized"] is not False):
            raise ValueError("External survey client binding differs")
        observed = datetime.fromisoformat(report["observed_at"])
        if observed.tzinfo is None or not now-timedelta(minutes=10) <= observed <= now+timedelta(seconds=30):
            raise ValueError("External survey is stale or future dated")
        inventory = report["inventory"]
        if (not isinstance(inventory, dict)
                or set(inventory) != {"active_release_id","previous_release_id","highest_release_sequence","records"}
                or hashlib.sha256(json.dumps(inventory, sort_keys=True, separators=(",",":"),
                                             ensure_ascii=True, allow_nan=False).encode()).hexdigest() != report["inventory_sha256"]
                or inventory["active_release_id"] != durable["release_id"]
                or not isinstance(inventory["records"], list) or not 1 <= len(inventory["records"]) <= 128):
            raise ValueError("External survey installation differs")
        records = {}
        for record in inventory["records"]:
            if not isinstance(record,dict):
                raise ValueError("External survey record differs")
            rid = record.get("target_release_id")
            snapshot = registered.get(rid)
            if snapshot is None and rid in historical:
                # A legacy record can account for an old local directory only.
                # It cannot substitute for either protected installed identity
                # or become a source, target or high-water override.
                legacy = historical[rid]
                if (inventory["active_release_id"] not in registered
                        or rid in {inventory["active_release_id"], inventory["previous_release_id"]}
                        or legacy["snapshot"]["target_release_sequence"] >=
                           registered[inventory["active_release_id"]]["target_release_sequence"]
                        or record.get("manifest_sha256") != legacy["manifest_sha256"]):
                    raise ValueError("Historical inventory is not an eligible protected release")
                snapshot = legacy["snapshot"]
            if (snapshot is None or rid in records
                    or {k:v for k,v in record.items() if k!="manifest_sha256"} != snapshot
                    or not isinstance(record.get("manifest_sha256"),str)
                    or not re.fullmatch(r"[a-f0-9]{64}",record["manifest_sha256"])):
                raise ValueError("External survey registration differs")
            records[rid]=record
        active, previous, floor = (inventory[k] for k in ("active_release_id","previous_release_id","highest_release_sequence"))
        if (active not in registered or active not in records
                or (previous is not None and (previous == active or previous not in records or previous not in registered))
                or type(floor) is not int or not 0 < floor <= 2147483647
                or floor != max(record["target_release_sequence"] for record in records.values())):
            raise ValueError("External survey high-water differs")
        installed[cid], high_water[cid] = active, floor
    return {"installed": installed, "installed_high_water":high_water,
            "trusted_collection_required":True,"rotation_authorized":False,"deletion_authorized":False}


def _validated_report(registry, row, result, *, now):
    payload = row.payload
    require(isinstance(result, dict)
            and set(result) == {"survey_id", "command_id", "registry_fingerprint", "boot_id", "report"}
            and result["survey_id"] == payload["survey_id"] and result["command_id"] == row.id
            and result["registry_fingerprint"] == payload["registry_fingerprint"]
            and result["boot_id"] == payload["boot_id"], "Rotation survey response binding differs")
    report = result["report"]
    require(isinstance(report, dict) and isinstance(report.get("inventory"), dict),
            "Invalid rotation survey response")
    db = {"database_snapshot_complete": True, "blockers": [],
          "clients": {row.client_id: {"release_id": report["inventory"].get("active_release_id"),
                                     "evidence": "durable_installation"}}}
    # This validates structure and registry identity only; the real locked
    # installation observation is separately required at collection time.
    reconcile_rotation_surveys(registry, db, {row.client_id: report}, now=_aware(now))
    observed = datetime.fromisoformat(report["observed_at"])
    require(_aware(row.requested_at) - timedelta(seconds=30) <= observed,
            "Survey observation predates request")
    return report


def authenticated_completion(session, row, credential, result):
    registry = load_registry()
    client = session.get(Client, row.client_id)
    require(client is not None and _survey_scope_allowed(row, registry) and
            _request_matches(row, credential, client, registry_fingerprint=fingerprint(registry)),
            "Rotation survey completion scope changed")
    report = _validated_report(registry, row, result, now=utcnow())
    queue_release_admin_wakeup(session)
    # These are server-owned fields; never accept an agent-provided identity
    # wrapper. The normal shared command completion clears the claim token.
    return {"authenticated_credential_id": credential.id,
            "authenticated_token_version": credential.token_version,
            "survey": {**result, "report": report}}


def latest_batch_status(session, *, source_registry_fingerprint):
    try:
        survey_id = latest_survey_id(session, source_registry_fingerprint=source_registry_fingerprint)
    except ValueError:
        return None
    return batch_status(session, survey_id)


def latest_survey_id(session, *, source_registry_fingerprint):
    """Never select an older convenient success behind a newer failed batch."""
    payload = session.exec(select(ClientCommand.payload).where(ClientCommand.domain == "system",
        ClientCommand.command_type == ACTION, ClientCommand.idempotency_key.like(ROTATION_PREFIX + "%"),
        ClientCommand.payload["registry_fingerprint"].as_string() == _hash(source_registry_fingerprint))
        .order_by(ClientCommand.requested_at.desc(), ClientCommand.id.desc()).limit(1)).first()
    require(isinstance(payload, dict), "Fresh authenticated rotation survey missing")
    return _uuid(payload.get("survey_id"))


def collect_authenticated_survey_reports(session, registry, database, *, survey_id,
                                         source_registry_fingerprint, now):
    """Return exact authenticated root reports and their reconciliation.

    Call under authority locks for mutation, or in one read-only consistent
    transaction for observation. Never accept reports supplied by a browser.
    """
    require(survey_id == latest_survey_id(session,
        source_registry_fingerprint=source_registry_fingerprint),
        "Latest authenticated rotation survey required")
    _hash(source_registry_fingerprint)
    clients = _fleet(session)
    rows = _rows(session, survey_id)
    require(set(rows) == set(clients) == set(database["clients"]),
            "Rotation survey does not cover the complete fleet")
    credentials = _credential_map(session, clients)
    surveys = {}
    for cid, row in rows.items():
        credential = credentials[cid]
        result = row.result
        require(row.idempotency_key == ROTATION_PREFIX + row.id
                and row.status == "succeeded" and row.completed_at is not None
                and _aware(now) - timedelta(minutes=10) <= _aware(row.completed_at) <= _aware(now) + timedelta(seconds=30)
                and row.requested_at <= row.completed_at <= row.expires_at
                and _request_matches(row, credential, clients[cid],
                                     registry_fingerprint=source_registry_fingerprint)
                and isinstance(result, dict) and set(result) == {
                    "authenticated_credential_id", "authenticated_token_version", "survey"}
                and result["authenticated_credential_id"] == credential.id
                and type(result["authenticated_token_version"]) is int
                and result["authenticated_token_version"] == credential.token_version,
                "Rotation survey receipt is missing, stale or no longer authenticated")
        surveys[cid] = _validated_report(registry, row, result["survey"], now=now)
    # A failed deployment can raise the floor even if the active release is unchanged.
    require(not _history_changed(session, {cid: row.requested_at for cid, row in rows.items()}),
            "Deployment history changed after rotation survey request")
    return reconcile_rotation_surveys(registry, database, surveys, now=_aware(now)), surveys


def collect_authenticated_surveys(session, registry, database, *, survey_id,
                                  source_registry_fingerprint, now):
    result, _ = collect_authenticated_survey_reports(session, registry, database,
        survey_id=survey_id, source_registry_fingerprint=source_registry_fingerprint, now=now)
    return result
