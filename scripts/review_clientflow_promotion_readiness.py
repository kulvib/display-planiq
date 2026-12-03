#!/usr/bin/env python3
"""Read-only, real local PostgreSQL promotion gate inventory. No attestation."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "backend")]

from sqlalchemy import text
from sqlmodel import Session, select
from service1 import clientflow_managed_rollout as managed
from service1.clientflow_release_admin_models import ClientFlowPhysicalAcceptance
from service1.models import User
from scripts.audit_clientflow_managed_retention import collect_database
from scripts.publish_clientflow_release import _open_secure_directory
from scripts.reconcile_clientflow_1251_store import STORE


def summarize(policy, database, *, target_verified, store_verified,
              active_superadmins, verified_rollbacks, acceptance_count, qualified_restorations=0):
    blockers = list(database["blockers"])
    if policy.enabled:
        blockers.append("current_order_policy_open")
    if database["stable_release_id"] != policy.source["target_release_id"] or database["control_revision"] != policy.revision:
        blockers.append("expected_source_control_not_observed")
    if not target_verified:
        blockers.append("physical_target_provenance_unverified")
    if not store_verified:
        blockers.append("retained_store_unverified")
    if active_superadmins < 1:
        blockers.append("active_superadministrator_unavailable")
    if any(row["release_id"] is None for row in database["clients"].values()):
        blockers.append("unclassified_client_dependencies")
    if not verified_rollbacks and not qualified_restorations:
        blockers.append("signed_target_rollback_not_observed")
    if acceptance_count != 1:
        blockers.append("unique_physical_acceptance_not_observed")
    return {"mode": "read_only_promotion_readiness",
        "target_release_id": policy.target["target_release_id"], "policy_revision": policy.revision,
        "database": database, "physical_target_provenance_verified": target_verified,
        "retained_store_verified": store_verified, "active_superadmin_count": active_superadmins,
        "self_approval_available": active_superadmins >= 1,
        "independent_review_available": active_superadmins >= 2,
        "verified_signed_rollback_count": verified_rollbacks,
        "verified_qualification_restore_count": qualified_restorations,
        "physical_acceptance_count": acceptance_count, "blockers": sorted(set(blockers)),
        "physical_recovery_human_attestation_verified": False,
        "promotion_authorized": False, "rotation_authorized": False, "deletion_authorized": False}


def active_superadmin_count(session):
    # is_superadmin is an instance property, not a mapped database column.
    admins = session.exec(select(User.id).where(User.role == "superadmin",
        User.is_active.is_(True)).limit(1001)).all()
    if len(admins) > 1000:
        raise RuntimeError("Administrator inventory exceeds bound")
    return len(admins)


def observe(session, client_id, *, store_verified):
    policy = managed.current_policy()
    database = collect_database(session, managed.load_registry(), now=datetime.now(timezone.utc))
    target_verified = False
    try:
        managed.require_physical_target(session, client_id, policy)
        target_verified = True
    except (ValueError, RuntimeError, OSError):
        pass
    admin_count = active_superadmin_count(session)
    from service1.clientflow_qualification_evidence import observed_recoveries, require_acceptance_recovery
    proofs = observed_recoveries(session, client_id, policy)
    verified = sum(p["kind"] == "incoming_failed_update" for p in proofs)
    qualified = sum(p["kind"] == "outgoing_qualification_restore" for p in proofs)
    acceptances = session.exec(select(ClientFlowPhysicalAcceptance).where(
        ClientFlowPhysicalAcceptance.release_id == policy.target["target_release_id"],
        ClientFlowPhysicalAcceptance.bundle_sha256 == policy.target["bundle_sha256"]).limit(2)).all()
    bound = 0
    for acceptance in acceptances:
        if acceptance.client_id != client_id or acceptance.decision != "accepted":
            continue
        try:
            require_acceptance_recovery(session, acceptance, policy)
        except (ValueError, RuntimeError, OSError):
            continue
        bound += 1
    report = summarize(policy, database, target_verified=target_verified, store_verified=store_verified,
        active_superadmins=admin_count, verified_rollbacks=verified, acceptance_count=bound,
        qualified_restorations=qualified)
    if len(acceptances) != bound:
        report["blockers"] = sorted(set(report["blockers"] + ["physical_acceptance_recovery_binding_unverified"]))
    return {**report, "physical_acceptance_row_count": len(acceptances), "recovery_proofs": proofs}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--client-id", type=int, required=True)
    parser.add_argument("--read-only", action="store_true", required=True)
    parser.add_argument("--machine-qualification", action="store_true",
                        help="Observe automated general-release requirements without creating a human acceptance")
    args = parser.parse_args()
    managed.require(args.client_id > 0 and ROOT == Path("/opt/display")
        and os.environ.get("CLIENTFLOW_RELEASE_ARTIFACT_DIR") == str(STORE), "Wrong runtime")
    from service1.db import engine
    managed.require(engine.dialect.name == "postgresql" and engine.url.database == "display"
        and engine.url.query.get("host") == "/run/display-postgres"
        and engine.url.host is None, "Wrong local database")
    source_ci = None
    if args.machine_qualification:
        from scripts.clientflow_qualification_source_ci import collect_source_ci
        source_ci = collect_source_ci(managed.current_policy().target["source_commit"])
    fd = _open_secure_directory(STORE)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        verified = False
        try:
            managed.require_store(managed.current_policy())
            verified = True
        except (ValueError, RuntimeError, OSError):
            pass
        with engine.connect() as conn, conn.begin():
            conn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
            conn.execute(text("SET LOCAL statement_timeout = '15s'"))
            conn.execute(text("SET LOCAL lock_timeout = '2s'"))
            managed.require(conn.execute(text("SHOW transaction_read_only")).scalar_one() == "on",
                            "Read-only transaction required")
            with Session(bind=conn, autoflush=False) as session:
                if args.machine_qualification:
                    from scripts.clientflow_automated_qualification import observe_machine_qualification
                    report = observe_machine_qualification(session, args.client_id,
                        expected_runtime_commit=os.environ.get("RENDER_GIT_COMMIT", ""),
                        store_verified=verified, source_ci=source_ci)
                else:
                    report = observe(session, args.client_id, store_verified=verified)
        print(json.dumps(report, indent=2, sort_keys=True))
        print("MACHINE_QUALIFICATION=OBSERVED_NOT_AUTHORIZED" if args.machine_qualification
              else "PROMOTION_READINESS=OBSERVED_NOT_AUTHORIZED")
    finally:
        os.close(fd)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("PROMOTION_READINESS=STOP:" + type(exc).__name__, file=sys.stderr)
        raise SystemExit(2)
