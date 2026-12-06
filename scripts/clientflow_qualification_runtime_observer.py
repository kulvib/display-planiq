#!/usr/bin/env python3
"""Periodic, read-only qualification observation, never admission or promotion."""
from __future__ import annotations

from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "backend"))

from scripts.clientflow_automated_qualification import (
    FUNCTIONAL_REQUIRED, MACHINE_REQUIRED, observe_fleet_qualification,
)
from scripts.clientflow_qualification_source_ci import collect_source_ci
from service1.clientflow_rotation_planning import fingerprint


def summarize(report, *, runtime_commit, release):
    """Expose only bounded check identities and states; no credentials or user data."""
    expected = MACHINE_REQUIRED + FUNCTIONAL_REQUIRED
    rows = report["checks"]
    if (report["runtime_commit"] != runtime_commit or report["release"] != release
            or tuple(row["check"] for row in rows) != expected
            or any(row["state"] not in {"PASS", "FAIL", "NOT_OBSERVED"} for row in rows)
            or any(report[key] is not False for key in ("human_attestation_created",
                "promotion_authorized", "deployment_authorized", "rotation_authorized", "deletion_authorized"))):
        raise ValueError("Invalid qualification observation")
    blockers = [row["check"] for row in rows if row["state"] != "PASS"]
    if blockers != report["blockers"] or report["all_required_checks_passed"] is not (not blockers):
        raise ValueError("Qualification blocker inventory differs")
    return {"release_id": release["target_release_id"], "source_commit": release["source_commit"],
            "checks": {row["check"]: row["state"] for row in rows},
            "blockers": blockers, "all_required_checks_passed": not blockers,
            "promotion_authorized": False, "deployment_authorized": False}


def aggregate_counts(report):
    """Validate full fleet coverage before reporting gate or client counts.

    A gate passes only when every observed client passed it. An empty fleet
    never passes. Failure takes precedence over missing evidence for a gate.
    These are diagnostic counts, not a promotion or deployment grant.
    """
    from service1.clientflow_fleet_successor_planning import MAX_REVIEW_CLIENTS
    expected = MACHINE_REQUIRED + FUNCTIONAL_REQUIRED
    count = report["observed_client_count"]
    checks = report["checks"]
    if (type(count) is not int or not 0 <= count <= MAX_REVIEW_CLIENTS
            or not isinstance(checks, dict) or set(checks) != set(expected)
            or report["promotion_authorized"] is not False
            or report["deployment_authorized"] is not False):
        raise ValueError("Invalid fleet qualification coverage")
    totals = dict.fromkeys(("pass", "fail", "not_observed"), 0)
    gates = dict.fromkeys(totals, 0)
    blockers = []
    for name in expected:
        row = checks[name]
        if (not isinstance(row, dict) or set(row) != set(totals)
                or any(type(v) is not int or not 0 <= v <= count for v in row.values())
                or sum(row.values()) != count):
            raise ValueError("Invalid qualification check counts")
        for state in totals:
            totals[state] += row[state]
        state = ("fail" if row["fail"] else
                 "pass" if count and row["pass"] == count else "not_observed")
        gates[state] += 1
        if count and state != "pass":
            blockers.append(name)
    if (report["blockers"] != sorted(blockers)
            or report["all_required_checks_passed"] is not
                (count > 0 and gates["pass"] == len(expected))):
        raise ValueError("Fleet blocker or completion counts differ")
    return {"observed_clients": count, "required_gates": len(expected),
            "gate_counts": gates, "client_check_counts": totals}


def observe_runtime():
    from sqlalchemy import text
    from sqlmodel import Session, select
    from service1.db import engine, IS_PRODUCTION
    from service1 import clientflow_managed_rollout as managed
    from service1 import clientflow_machine_install as machine
    from scripts import clientflow_closed_correction_startup as correction
    from service1.clientflow_release_artifacts import _artifact_root
    from scripts.clientflow_rotation_startup import reviewed_next_transition
    from scripts.publish_clientflow_release import _open_secure_directory
    from scripts.audit_clientflow_release_retention import inspect_store
    from scripts.audit_clientflow_managed_retention import registered_store_observations
    from scripts.clientflow_machine_rollback_observation import observe as observe_rollback

    deployed = os.environ.get("RENDER_GIT_COMMIT", "")
    if (ROOT != Path("/opt/display") or not IS_PRODUCTION or engine.dialect.name != "postgresql"
            or not Path("/run/display-postgres").is_dir() or not re.fullmatch(r"[a-f0-9]{40}", deployed)):
        raise ValueError("Unexpected qualification runtime")
    registry = managed.load_registry()
    from service1.clientflow_fleet_review_chain import reviewed_chain, is_chain_extension
    from service1.clientflow_closed_correction_transaction import filesystem_plan
    from service1.clientflow_fleet_successor_planning import MAX_REVIEW_CLIENTS
    fleet = is_chain_extension(registry)
    if fleet:
        entries = [item for item in reviewed_chain() if item["review"]["registry_draft"] == registry]
        if len(entries) != 1:
            raise ValueError("No exact closed fleet review")
        entry = entries[0]
        plan = filesystem_plan(entry["predecessor"], entry["review"])
        clients = None  # actual DB inventory is selected inside the read-only transaction
    elif fingerprint(registry) == correction.NEW:
        _, review, plan = correction.reviewed_scope()
        if registry != review["registry_draft"]:
            raise ValueError("Corrective registry differs")
        clients = {review["engineering_client_id"]}
    else:
        reviewed = reviewed_next_transition()
        if reviewed is None:
            raise ValueError("No current exact release review")
        _, plan, _, clients = reviewed
    policy = machine.current_install_policy()
    if (fingerprint(registry) != plan["proposed_registry_fingerprint"]
            or policy.enabled is not False or policy.target["target_release_id"] != plan["incoming"]):
        raise ValueError("No closed successor")
    # Fetch exact source CI outside the database transaction and artifact lock.
    ci = collect_source_ci(policy.target["source_commit"])
    root = _artifact_root()
    if root != Path("/var/data/clientflow-release-artifacts/store"):
        raise ValueError("Unexpected release store")
    fd = _open_secure_directory(root)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        verified = registered_store_observations(inspect_store(root, require_three=True), registry)
        if verified != {rid: plan["rotation_snapshots"][rid] for rid in plan["after"]}:
            raise ValueError("Exact store missing")
        with engine.connect() as conn:
            with conn.begin():
                conn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
                conn.execute(text("SET LOCAL statement_timeout = '30s'"))
                conn.execute(text("SET LOCAL lock_timeout = '2s'"))
                if conn.execute(text("SHOW transaction_read_only")).scalar_one() != "on":
                    raise ValueError("Read-only transaction required")
                with Session(bind=conn, autoflush=False) as session:
                    if fleet:
                        clients = set(session.exec(select(managed.Client.id).where(
                            managed.Client.status == "approved", managed.Client.deleted_at.is_(None)
                        ).order_by(managed.Client.id).limit(MAX_REVIEW_CLIENTS + 1)).all())
                        managed.require(len(clients) <= MAX_REVIEW_CLIENTS, "Fleet observation bound exceeded")
                    observed_at = datetime.now(timezone.utc)
                    reports = [summarize(report, runtime_commit=deployed, release=policy.target)
                        for report in observe_fleet_qualification(session, clients,
                            expected_runtime_commit=deployed, store_verified=True,
                            now=observed_at, source_ci=ci)]
                    # A single-client diagnostic remains optional; fleet-wide
                    # authenticated cycle results are included in the aggregate checks.
                    rollback = (observe_rollback(session, next(iter(clients)), policy, registry,
                        verified_store=verified, now=observed_at)
                        if len(clients) == 1 else None)
        original, current = os.fstat(fd), root.stat(follow_symlinks=False)
        if (original.st_dev, original.st_ino) != (current.st_dev, current.st_ino):
            raise ValueError("Store changed")
        report = {"mode": "automatic_machine_qualification_observation",
                "runtime_commit": deployed, "release_id": policy.target["target_release_id"],
                "source_commit": policy.target["source_commit"], "observed_client_count": len(reports),
                "checks": {check: {"pass": sum(r["checks"][check] == "PASS" for r in reports),
                                   "fail": sum(r["checks"][check] == "FAIL" for r in reports),
                                   "not_observed": sum(r["checks"][check] == "NOT_OBSERVED" for r in reports)}
                           for check in MACHINE_REQUIRED + FUNCTIONAL_REQUIRED},
                "blockers": sorted({b for r in reports for b in r["blockers"]}),
                "rollback_observation": rollback,
                "all_required_checks_passed": bool(reports) and all(r["all_required_checks_passed"] for r in reports),
                "promotion_authorized": False, "deployment_authorized": False}
        report["qualification_counts"] = aggregate_counts(report)
        return report
    finally:
        os.close(fd)


def main():
    if sys.argv[1:] != ["--observe-runtime"]:
        return 2
    try:
        print(json.dumps(observe_runtime(), sort_keys=True))
        return 0
    except Exception as exc:
        print("MACHINE_QUALIFICATION_OBSERVATION=WAIT:" + type(exc).__name__, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
