#!/usr/bin/env python3
"""Read-only live admission observation for the exact closed 1257 correction.

No release order, lock escalation, staging, registry write or database change.
Startup must repeat all execution checks under its own authority locks.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "backend")]

from scripts import clientflow_closed_correction_startup as correction  # noqa: E402
from service1.clientflow_rotation_planning import fingerprint  # noqa: E402


def require_observations(old, review, plan, *, database, verified_store, survey, available, security):
    source = review["engineering_source"]
    client = review["engineering_client_id"]
    correction.require(verified_store == {rid: plan["rotation_snapshots"][rid] for rid in plan["before"]},
                       "Exact existing server store required")
    correction.require(database["database_snapshot_complete"] is True and not database["blockers"]
        and database["stable_release_id"] == review["current_control"]["stable_release_id"]
        and database["control_revision"] == review["current_control"]["revision"]
        and database["retained_contract"] == sorted(old["retained_release_ids"])
        and database["required_artifacts"] == [review["current_control"]["stable_release_id"]]
        and database["clients"] == {client: {"release_id": source["target_release_id"],
            "evidence": "durable_installation", "online": True}}, "Closed database scope differs")
    correction.require(survey["installed"] == {client: source["target_release_id"]}
        and survey["installed_high_water"] == {client: source["target_release_sequence"]}
        and survey["trusted_collection_required"] is True, "Authenticated inventory differs")
    correction.require(type(available) is int and available >= review["required_staging_bytes"],
                       "Insufficient staging space and reserve")
    correction.require(all(snap["target_release_sequence"] >= security["minimum_safe_release_sequence"]
        and rid not in security["revoked_release_ids"] for rid, snap in plan["rotation_snapshots"].items()
        if rid != plan["outgoing"]), "Release security policy differs")


def observe(expected_commit):
    from sqlalchemy import text
    from sqlmodel import Session
    from service1.db import engine, IS_PRODUCTION
    from service1 import clientflow_managed_rollout as managed
    from service1 import clientflow_machine_install as install
    from service1.clientflow_release_artifacts import _artifact_root
    from service1.clientflow_release_security_policy import read_release_security_policy
    from service1.clientflow_rotation_inventory import (
        collect_authenticated_survey_reports, latest_survey_id,
    )
    from service1.clientflow_rollback_archive_reference import load_reference
    from scripts.audit_clientflow_managed_retention import collect_database, registered_store_observations
    from scripts.audit_clientflow_release_retention import inspect_store
    from scripts.clientflow_qualification_source_ci import collect_source_ci, matches_source_observation
    from scripts.publish_clientflow_release import _open_secure_directory

    correction.require(ROOT == Path("/opt/display") and IS_PRODUCTION
        and engine.dialect.name == "postgresql"
        and os.environ.get("DATABASE_URL") == install.DB_URL
        and re.fullmatch(r"[a-f0-9]{40}", expected_commit)
        and os.environ.get("RENDER_GIT_COMMIT") == expected_commit,
        "Exact running Render backend required")
    old, review, plan = correction.reviewed_scope()
    correction.require(managed.load_registry() == old
        and correction.CORRECTION_EXECUTION_ENABLED is False
        and install.CORRECTION_INSTALL_EXECUTION_ENABLED is False,
        "History-compatible closed predecessor required")
    correction.require(load_reference(review["registry_draft"])["verified"] == review["archive_reference_draft"],
                       "Corrective rollback archive reference differs")
    ci = collect_source_ci(review["incoming"]["source_commit"])
    correction.require(matches_source_observation(ci, review["incoming"]["source_commit"]),
                       "Canonical exact release source CI unavailable")
    root = _artifact_root()
    correction.require(root == Path("/var/data/clientflow-release-artifacts/store"), "Unexpected store")
    fd = _open_secure_directory(root)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        verified = registered_store_observations(inspect_store(root, require_three=True), old)
        space = os.fstatvfs(fd)
        available = space.f_bavail * space.f_frsize
        with engine.connect() as conn:
            with conn.begin():
                conn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
                conn.execute(text("SET LOCAL statement_timeout = '30s'"))
                conn.execute(text("SET LOCAL lock_timeout = '2s'"))
                correction.require(conn.execute(text("SHOW transaction_read_only")).scalar_one() == "on",
                                   "Read-only transaction required")
                with Session(bind=conn, autoflush=False) as session:
                    now = datetime.now(timezone.utc)
                    managed.require_managed_interlocks()
                    correction.require(os.environ.get("CLIENTFLOW_QUALIFICATION_ENABLED", "0") == "0",
                                       "Historical qualification must remain closed")
                    database = collect_database(session, old, now=now)
                    sid = latest_survey_id(session, source_registry_fingerprint=correction.OLD)
                    survey, reports = collect_authenticated_survey_reports(session, old, database,
                        survey_id=sid, source_registry_fingerprint=correction.OLD, now=now)
                    require_observations(old, review, plan, database=database, verified_store=verified,
                        survey=survey, available=available, security=read_release_security_policy())
                    inventory = reports[review["engineering_client_id"]]["inventory"]
                    result = {"observed_at": now.isoformat(), "runtime_commit": expected_commit,
                        "registry_sha256": fingerprint(old), "proposed_registry_sha256": correction.NEW,
                        "stable_release_id": database["stable_release_id"],
                        "control_revision": database["control_revision"],
                        "client_id": review["engineering_client_id"],
                        "installed_release_id": inventory["active_release_id"],
                        "high_water": inventory["highest_release_sequence"],
                        "previous_release_id": inventory["previous_release_id"],
                        "retained_local_count": len(inventory["records"]),
                        "verified_server_ids": sorted(verified),
                        "available_bytes": available,
                        "required_staging_bytes": review["required_staging_bytes"],
                        "source_ci_run_id": ci["run_id"],
                        "authenticated_inventory_verified": True,
                        "execution_authorized": False, "ordinary_distribution_authorized": False}
        before, after = os.fstat(fd), root.stat(follow_symlinks=False)
        correction.require((before.st_dev, before.st_ino) == (after.st_dev, after.st_ino),
                           "Store replaced during observation")
        return result
    finally:
        os.close(fd)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected-commit", required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(observe(args.expected_commit), sort_keys=True))
        print("CLOSED_CORRECTION_PREFLIGHT=PASS_NOT_AUTHORIZED")
        return 0
    except Exception as exc:
        print("CLOSED_CORRECTION_PREFLIGHT=STOP:" + type(exc).__name__, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
