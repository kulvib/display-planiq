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
from service1.clientflow_qualification_summary import (
    RECOVERY_SCOPE_FIELDS, KIOSK_DIAGNOSTIC_STATES, CALENDAR_GATE,
    CALENDAR_DIAGNOSTIC_STATES, RD_GATE, RD_DIAGNOSTIC_STATES, aggregate_counts, recovery_gate_state,
    UNATTENDED_CANDIDATE_STATES, unattended_browser_candidate,
)


def recovery_observation(report, release):
    """Validate the bounded output of the authenticated recovery verifier.

    This is internal aggregation, not an external proof import. The actual
    journal is independently verified in observe_fleet_qualification.
    """
    row = next(item for item in report["checks"] if item["check"] == "authenticated_recovery")
    state = row["state"]
    inventory = row.get("recovery_inventory")
    proofs = row.get("proofs", [])
    if inventory is None:
        if proofs or state == "PASS":
            raise ValueError("Recovery PASS lacks verified inventory")
        return "unavailable" if state == "FAIL" else "not_observed"
    if (not isinstance(inventory, dict)
            or set(inventory) != {"candidate_count", "rejected_by_stage"}
            or type(inventory["candidate_count"]) is not int
            or not 0 <= inventory["candidate_count"] <= 100
            or not isinstance(inventory["rejected_by_stage"], dict)
            or any(type(n) is not int or n <= 0 for n in inventory["rejected_by_stage"].values())
            or not isinstance(proofs, list)
            or len(proofs) + sum(inventory["rejected_by_stage"].values()) != inventory["candidate_count"]):
        raise ValueError("Invalid recovery inventory")
    if not proofs:
        if state != "FAIL":
            raise ValueError("Missing authenticated recovery proof")
        return "absent"
    if state != "PASS":
        raise ValueError("Unexpected authenticated recovery proof")
    ids = set()
    for proof in proofs:
        if (not isinstance(proof, dict) or set(proof) != {
                "kind", "deployment_id", "client_id", "failed_release_id",
                "failed_bundle_sha256", "restored_release_id", "restored_bundle_sha256",
                "policy_revision"}
                or type(proof["client_id"]) is not int or proof["client_id"] != report["client_id"]
                or not isinstance(proof["deployment_id"], str)
                or not 0 < len(proof["deployment_id"]) <= 36
                or proof["deployment_id"] in ids
                or any(not isinstance(proof[k], str) or not re.fullmatch(r"[a-f0-9]{64}", proof[k])
                       for k in ("failed_bundle_sha256", "restored_bundle_sha256"))
                or type(proof["policy_revision"]) is not int):
            raise ValueError("Invalid authenticated recovery identity")
        kind = proof["kind"]
        if kind == "incoming_failed_update":
            side, revision = "failed", report["policy_revision"]
        elif kind == "outgoing_qualification_restore":
            side, revision = "restored", report["policy_revision"] + 1
        else:
            raise ValueError("Unknown authenticated recovery direction")
        if (proof[side + "_release_id"] != release["target_release_id"]
                or proof[side + "_bundle_sha256"] != release["bundle_sha256"]
                or proof["policy_revision"] != revision):
            raise ValueError("Authenticated recovery differs from exact release")
        ids.add(proof["deployment_id"])
    return "verified"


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
    kiosk = next(row for row in rows if row["check"] == "live_kiosk_runtime_and_fullscreen")
    diagnostic = kiosk.get("diagnostic")
    if diagnostic is not None and (not isinstance(diagnostic, str)
            or KIOSK_DIAGNOSTIC_STATES.get(diagnostic) != kiosk["state"]):
        raise ValueError("Invalid kiosk diagnostic")
    calendar = next(row for row in rows if row["check"] == CALENDAR_GATE)
    calendar_diagnostic = calendar.get("diagnostic")
    if calendar_diagnostic is not None and (not isinstance(calendar_diagnostic, str)
            or CALENDAR_DIAGNOSTIC_STATES.get(calendar_diagnostic) != calendar["state"]):
        raise ValueError("Invalid calendar diagnostic")
    rd = next(row for row in rows if row["check"] == RD_GATE)
    rd_diagnostic = rd.get("diagnostic")
    if rd_diagnostic is not None and (not isinstance(rd_diagnostic, str)
            or RD_DIAGNOSTIC_STATES.get(rd_diagnostic) != rd["state"]):
        raise ValueError("Invalid RD diagnostic")
    return {"release_id": release["target_release_id"], "source_commit": release["source_commit"],
            "checks": {row["check"]: row["state"] for row in rows},
            "kiosk_diagnostic": diagnostic, "calendar_diagnostic": calendar_diagnostic,
            "rd_diagnostic": rd_diagnostic,
            "unattended_browser_candidate": unattended_browser_candidate(rows),
            "recovery_observation": recovery_observation(report, release),
            "blockers": blockers, "all_required_checks_passed": not blockers,
            "promotion_authorized": False, "deployment_authorized": False}




def observe_runtime(*, distribution=False, fresh_client=None):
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
    if fresh_client is not None:
        from service1.clientflow_fresh_qualification import review
        with engine.begin() as conn:
            conn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
            conn.execute(text("SET LOCAL statement_timeout = '10s'"))
            conn.execute(text("SET LOCAL lock_timeout = '2s'"))
            if distribution or conn.execute(text("SHOW transaction_read_only")).scalar_one() != "on":
                raise ValueError("Separate read-only enrollment review required")
            with Session(bind=conn, autoflush=False) as session:
                return dict(review(session, fresh_client, now=datetime.now(timezone.utc)), runtime_commit=deployed)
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
                    scope = None
                    if fleet:
                        clients = set(session.exec(select(managed.Client.id).where(
                            managed.Client.status == "approved", managed.Client.deleted_at.is_(None)
                        ).order_by(managed.Client.id).limit(MAX_REVIEW_CLIENTS + 1)).all())
                        managed.require(len(clients) <= MAX_REVIEW_CLIENTS, "Fleet observation bound exceeded")
                        from service1 import clientflow_machine_recovery_exercise as exercise
                        if policy.target["target_release_sequence"] >= exercise.FIRST_SCOPED_SEQUENCE:
                            scope = {"mode": "reviewed_release_exercise", "approved_fleet_count": len(clients)}
                            clients = exercise.qualification_clients(session, policy, clients)
                    observed_at = datetime.now(timezone.utc)
                    rows, database, read_release_admin = observe_fleet_qualification(
                        session, clients, expected_runtime_commit=deployed, store_verified=True,
                        now=observed_at, source_ci=ci, include_snapshot=True)
                    reports = [summarize(row, runtime_commit=deployed, release=policy.target) for row in rows]
                    from service1.clientflow_operator_order_receipts import observe_historical_coverage
                    browser_readiness = observe_historical_coverage(session, clients, now=observed_at)
                    from service1.clientflow_machine_browser_read_receipt import observe as observe_isolated_read
                    from service1.clientflow_operator_browser_checkpoint import DENIED
                    isolated_reads = dict.fromkeys(("verified", "not_observed", "unavailable"), 0)
                    for cid in clients:
                        try:
                            result = observe_isolated_read(session, cid, runtime_commit=deployed, now=observed_at)
                        except DENIED:
                            isolated_reads["unavailable"] += 1
                        else:
                            isolated_reads["verified" if result is not None else "not_observed"] += 1
                    # A single-client diagnostic remains optional; fleet-wide
                    # authenticated cycle results are included in the aggregate checks.
                    audit = {"database": database}
                    rollback = (observe_rollback(session, next(iter(clients)), policy, registry,
                        verified_store=verified, now=observed_at, audit=audit)
                        if len(clients) == 1 else None)
                    if distribution:
                        from service1.clientflow_distribution import after_promotion, distribution_report
                        if not clients or read_release_admin is None:
                            raise ValueError("Missing monitored client")
                        coverage = after_promotion(session, policy, registry, exercise=clients,
                            audit=audit, rollback=rollback, projection=read_release_admin(), now=observed_at)
        original, current = os.fstat(fd), root.stat(follow_symlinks=False)
        if (original.st_dev, original.st_ino) != (current.st_dev, current.st_ino):
            raise ValueError("Store changed")
        report = {"mode": "automatic_machine_qualification_observation",
                "runtime_commit": deployed, "release_id": policy.target["target_release_id"],
                "source_commit": policy.target["source_commit"], "observed_client_count": len(reports),
                "observed_at": observed_at.isoformat(),
                "operator_browser_readiness": browser_readiness,
                "isolated_browser_read_receipts": isolated_reads,
                "unattended_browser_candidate": {
                    state: sum(r["unattended_browser_candidate"] == state for r in reports)
                    for state in UNATTENDED_CANDIDATE_STATES},
                "checks": {check: {"pass": sum(r["checks"][check] == "PASS" for r in reports),
                                   "fail": sum(r["checks"][check] == "FAIL" for r in reports),
                                   "not_observed": sum(r["checks"][check] == "NOT_OBSERVED" for r in reports)}
                           for check in MACHINE_REQUIRED + FUNCTIONAL_REQUIRED},
                "release_recovery": {state: sum(r["recovery_observation"] == state for r in reports)
                                     for state in RECOVERY_SCOPE_FIELDS},
                "rollback_observation": rollback,
                "promotion_authorized": False, "deployment_authorized": False}
        report["kiosk_diagnostics"] = {reason: sum(r["kiosk_diagnostic"] == reason for r in reports)
            for reason in sorted(KIOSK_DIAGNOSTIC_STATES) if any(r["kiosk_diagnostic"] == reason for r in reports)}
        report["calendar_diagnostics"] = {reason: sum(r["calendar_diagnostic"] == reason for r in reports)
            for reason in sorted(CALENDAR_DIAGNOSTIC_STATES)
            if any(r["calendar_diagnostic"] == reason for r in reports)}
        report["rd_diagnostics"] = {reason: sum(r["rd_diagnostic"] == reason for r in reports)
            for reason in sorted(RD_DIAGNOSTIC_STATES) if any(r["rd_diagnostic"] == reason for r in reports)}
        if scope is not None:
            report["qualification_scope"] = scope
        blockers = {b for r in reports for b in r["blockers"]}
        recovery_state = recovery_gate_state(len(reports), report["checks"]["authenticated_recovery"],
                                             report["release_recovery"])
        if recovery_state == "pass":
            blockers.discard("authenticated_recovery")
        elif reports:
            blockers.add("authenticated_recovery")
        report["blockers"] = sorted(blockers)
        report["all_required_checks_passed"] = bool(reports) and not blockers
        report["qualification_counts"] = aggregate_counts(report)
        if distribution:
            return distribution_report(report, coverage, deployed)
        return report
    finally:
        os.close(fd)


def main():
    fresh = (len(sys.argv) == 3 and sys.argv[1] == "--fresh-review"
             and re.fullmatch(r"[1-9][0-9]{0,8}", sys.argv[2]))
    if not fresh and sys.argv[1:] not in (["--observe-runtime"], ["--distribution-review"]):
        return 2
    try:
        if fresh:
            print(json.dumps(observe_runtime(fresh_client=int(sys.argv[2])), sort_keys=True))
            return 3  # identity alone cannot satisfy qualification
        review = sys.argv[1:] == ["--distribution-review"]
        result = observe_runtime(distribution=True) if review else observe_runtime()
        print(json.dumps(result, sort_keys=True))
        if review and result["blockers"]:
            return 3
        return 0
    except Exception as exc:
        print("MACHINE_QUALIFICATION_OBSERVATION=WAIT:" + type(exc).__name__, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
