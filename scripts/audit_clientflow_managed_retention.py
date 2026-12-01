#!/usr/bin/env python3
"""Read-only Phase 69 evidence collection on the Display PostgreSQL host.

This is not a publication, cleanup or promotion executor. A staged archive
directory is evidence of local bytes only, not proof of an independent archive.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone, timedelta
import hashlib
import json
import re
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "backend"))

from sqlalchemy import text  # noqa: E402
from sqlmodel import Session, select  # noqa: E402
from scripts.audit_clientflow_release_retention import inspect_store  # noqa: E402
from service1 import clientflow_managed_rollout as managed  # noqa: E402
from service1.client_presence import load_client_presence  # noqa: E402
from service1.clientflow_managed_release_registry import (  # noqa: E402
    RegistryDenied, load_registry,
)
from service1.clientflow_release_artifacts import _artifact_root  # noqa: E402
from service1.clientflow_release_security_policy import (  # noqa: E402
    ClientFlowReleaseSecurityDenied, read_release_security_policy,
)
from service1.clientflow_releases import load_catalog  # noqa: E402
from service1.clientflow_retention_planning import plan_retention  # noqa: E402
from service1.clientflow_update_models import ClientFlowDeployment  # noqa: E402
from service1.clientflow_managed_rollback_preparation import PreparationDenied  # noqa: E402
from service1.clientflow_managed_rollback_closure import installation_after  # noqa: E402
from service1.clientflow_release_admin_models import ClientFlowReleaseControl  # noqa: E402
from service1.models import Client, EnrollmentToken  # noqa: E402

MAX_CLIENTS = 10000
EVIDENCE_DENIED = (managed.ManagedRolloutDenied, RegistryDenied, ClientFlowReleaseSecurityDenied, PreparationDenied)


def registered_store_observations(store, registry):
    """Match independently hashed TAR bytes to the immutable registration.

    The full TAR digest also binds the embedded candidate digest. Do not copy
    unverified metadata into the planner merely because a filename matches.
    """
    if store["invalid_artifacts"]:
        raise ValueError("Unsafe store")
    rows = store["protected_latest"] + store["older_review_only"]
    if store["approved_count"] != len(rows):
        raise ValueError("Incomplete store inventory")
    registered = {row["snapshot"]["target_release_id"]: row["snapshot"]
                  for row in registry["releases"]}
    result = {}
    for row in rows:
        rid = row["release_id"]
        snapshot = registered.get(rid)
        if snapshot is None or rid in result:
            raise ValueError("Unknown or duplicate store artifact")
        observed = (
            row["version"], row["release_sequence"], row["sha256"],
            row["size_bytes"], row["approval_reference"], row["source_commit"],
        )
        expected = tuple(snapshot[key] for key in (
            "target_version", "target_release_sequence", "bundle_sha256",
            "bundle_size", "release_approval_reference", "source_commit",
        ))
        if observed != expected:
            raise ValueError("Store artifact differs from immutable registration")
        result[rid] = dict(snapshot)
    return result


def installed_observation(session, client, registry, *, now):
    """Resolve the latest durable installation, not merely a version string."""
    if client.deleted_at is not None or client.status != "approved":
        return {"release_id": None, "evidence": "unclassified_registration", "online": None}
    presence = load_client_presence(session, client, now=now).status
    unresolved = {"release_id": None, "evidence": "unresolved", "online": presence.is_online}
    latest_success = session.exec(select(ClientFlowDeployment).where(
        ClientFlowDeployment.client_id == client.id,
        ClientFlowDeployment.state == "succeeded",
    ).order_by(ClientFlowDeployment.requested_at.desc(),
               ClientFlowDeployment.id.desc()).limit(1)).first()
    rollback_snapshot = None
    if latest_success is not None:
        try:
            closed = installation_after(session, latest_success)
        except EVIDENCE_DENIED:
            return unresolved
        rollback_snapshot = closed["snapshot"] if closed is not None else None
        candidate = rollback_snapshot["target_release_id"] if rollback_snapshot is not None else latest_success.target_release_id
    else:
        token = (session.get(EnrollmentToken, client.enrollment_token_id)
                 if client.enrollment_token_id is not None else None)
        candidate = token.fresh_install_release_id if token is not None else None
    record = next((row for row in registry["releases"]
                   if row["snapshot"]["target_release_id"] == candidate), None)
    if record is None:
        return unresolved
    snapshot = record["snapshot"]
    if rollback_snapshot is not None and rollback_snapshot != snapshot:
        return unresolved
    try:
        # Reuse the production authenticated history and recovery gate. It
        # walks the actual tail, so an active/failed recovery cannot be skipped.
        managed.registered_runtime_record(client, snapshot["target_version"], expected=snapshot)
        managed.require_installed_evidence(session, client, snapshot)
    except EVIDENCE_DENIED:
        return unresolved
    if presence.is_online and presence.agent_version != snapshot["target_version"]:
        return {**unresolved, "evidence": "live_version_conflict"}
    return {"release_id": candidate, "evidence": "durable_installation",
            "online": presence.is_online}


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
            if (snapshot is None or rid in records
                    or {k:v for k,v in record.items() if k!="manifest_sha256"} != snapshot
                    or not isinstance(record.get("manifest_sha256"),str)
                    or not re.fullmatch(r"[a-f0-9]{64}",record["manifest_sha256"])):
                raise ValueError("External survey registration differs")
            records[rid]=record
        active, previous, floor = (inventory[k] for k in ("active_release_id","previous_release_id","highest_release_sequence"))
        if (active not in records or (previous is not None and (previous == active or previous not in records))
                or type(floor) is not int or not 0 < floor <= 2147483647
                or floor != max(record["target_release_sequence"] for record in records.values())):
            raise ValueError("External survey high-water differs")
        installed[cid], high_water[cid] = active, floor
    return {"installed": installed, "installed_high_water":high_water,
            "trusted_collection_required":True,"rotation_authorized":False,"deletion_authorized":False}


def review_stable_control(session, registry):
    """Observe either exact current source or already promoted closed target.

    Never weaken the production order gate: require_control_binding is still
    source-only. The target binding is valid for an inventory audit only.
    """
    control = session.exec(select(ClientFlowReleaseControl).where(
        ClientFlowReleaseControl.id == 1)).one_or_none()
    managed.require(control is not None, "Releasekontrol mangler")
    active = registry["active"]
    if control.stable_release_id == active["source_release_id"]:
        return managed.require_control_binding(session, managed.current_policy())
    managed.require(active["enabled"] is False
                    and control.stable_release_id == active["target_release_id"],
                    "Ukendt eller åben standardbinding")
    managed.require_managed_binding(load_catalog(), control)
    return control


def collect_database(session, registry, *, now):
    blockers = []
    # Retention is the current store contract, not an irreversible dependency.
    # An outstanding authorization blocks the whole review below; do not infer
    # a free slot merely from this smaller set of direct catalog/control pins.
    required = set()
    stable = None
    revision = None
    try:
        control = review_stable_control(session, registry)
        stable = control.stable_release_id
        revision = control.revision
        required.add(stable)
    except EVIDENCE_DENIED:
        blockers.append("release_control_unverified")
    try:
        managed.require_quiescent_release_authority(session, now=now)
    except EVIDENCE_DENIED:
        blockers.append("outstanding_release_or_system_authority")
    catalog = load_catalog()
    # Protect all catalog entries, not just the current active release.
    required.update(row["release_id"] for row in catalog["releases"])
    clients = session.exec(select(Client).order_by(Client.id).limit(MAX_CLIENTS + 1)).all()
    if len(clients) > MAX_CLIENTS:
        raise ValueError("Client inventory bound exceeded")
    # Include the trash/legacy registrations until Phase 71 proves retirement.
    observations = {client.id: installed_observation(session, client, registry, now=now)
                    for client in clients}
    return {"clients": observations, "required_artifacts": sorted(required),
            "retained_contract": sorted(registry["retained_release_ids"]),
            "stable_release_id": stable, "control_revision": revision,
            "blockers": blockers, "database_snapshot_complete": True}


def read_database(registry):
    from service1.db import IS_PRODUCTION, engine
    if not IS_PRODUCTION or engine.dialect.name != "postgresql":
        raise RuntimeError("Explicit production PostgreSQL audit required")
    with engine.connect() as conn:
        with conn.begin():
            conn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
            conn.execute(text("SET LOCAL statement_timeout = '15s'"))
            conn.execute(text("SET LOCAL lock_timeout = '2s'"))
            if conn.execute(text("SHOW transaction_read_only")).scalar_one() != "on":
                raise RuntimeError("Read-only transaction required")
            if conn.execute(text("SHOW transaction_isolation")).scalar_one() != "repeatable read":
                raise RuntimeError("Repeatable-read transaction required")
            with Session(bind=conn, autoflush=False) as session:
                return collect_database(session, registry, now=datetime.now(timezone.utc))


def build_report(registry, database, render, staged_archive, security):
    installed = {cid: row["release_id"] for cid, row in database["clients"].items()}
    report = plan_retention(
        registry, installed=installed, verified_render=render,
        verified_archive=staged_archive, required_artifacts=database["required_artifacts"],
        security_policy=security,
        # No cross-store locks, independent remote archive or off-host
        # installation inventory are proven by this observational audit.
        inventory_complete=False,
    )
    report["blockers"] += database["blockers"] + [
        "independent_archive_not_verified", "external_installation_inventory_not_verified",
        "cross_store_execution_locks_not_held",
    ]
    return {
        "mode": "read_only_managed_retention_audit",
        "registry_active": registry["active"],
        "security_revision": security["revision"],
        "database": database,
        "verified_render_ids": sorted(render),
        "verified_staged_archive_ids": sorted(staged_archive),
        "independent_archive_verified": False,
        "plan": report,
        "deletion_authorized": False,
        "publication_authorized": False,
        "deployment_authorized": False,
        "promotion_authorized": False,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--staged-archive", type=Path,
                        help="Optional directory of downloaded, independently hash-checked TAR copies")
    args = parser.parse_args(argv)
    try:
        registry = load_registry()
        security = read_release_security_policy()
        root = _artifact_root()
        render = registered_store_observations(inspect_store(root), registry)
        staged = {}
        if args.staged_archive is not None:
            if args.staged_archive.resolve() == root.resolve():
                raise ValueError("Archive stage must not be the Render store")
            staged = registered_store_observations(inspect_store(args.staged_archive), registry)
        database = read_database(registry)
        report = build_report(registry, database, render, staged, security)
        print(json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False))
        print("PHASE_69_READ_ONLY_INVENTORY=PASS")
        return 0
    except Exception as exc:
        # Avoid emitting database URLs, paths or exception-bound secrets.
        print("PHASE_69_READ_ONLY_INVENTORY=STOP:" + type(exc).__name__, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
