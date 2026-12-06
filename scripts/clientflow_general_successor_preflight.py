#!/usr/bin/env python3
"""Read-only, fleet-wide predecessor observation; never execution authority."""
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

from scripts.clientflow_general_candidate_contract import reviewed_predecessor, require
from service1.clientflow_rotation_planning import fingerprint

CONTROL_FIELDS = ("stable_release_id", "stable_bundle_sha256", "revision",
                  "cutover_enabled", "fleet_open", "fresh_install_open")
FLAGS = ("rotation_authorized", "deployment_authorized", "deletion_authorized")


def observe(expected_commit):
    from sqlalchemy import text
    from sqlmodel import Session, select
    from service1.db import engine, IS_PRODUCTION
    from service1 import clientflow_managed_rollout as managed
    from service1 import clientflow_machine_install as install
    from service1.clientflow_fleet_successor_planning import MAX_REVIEW_CLIENTS
    from service1.clientflow_managed_release_registry import require_closed_managed_binding
    from service1.clientflow_release_artifacts import _artifact_root
    from service1.clientflow_release_security_policy import read_release_security_policy
    from service1.clientflow_rotation_inventory import (
        collect_authenticated_survey_reports, latest_survey_id,
    )
    from scripts.audit_clientflow_managed_retention import (
        collect_database, registered_store_observations, review_stable_control,
    )
    from scripts.audit_clientflow_release_retention import inspect_store
    from scripts.publish_clientflow_release import _open_secure_directory

    require(ROOT == Path("/opt/display") and IS_PRODUCTION
            and engine.dialect.name == "postgresql"
            and os.environ.get("DATABASE_URL") == install.DB_URL
            and re.fullmatch(r"[a-f0-9]{40}", expected_commit)
            and os.environ.get("RENDER_GIT_COMMIT") == expected_commit,
            "Exact running Render backend required")
    registry, _ = reviewed_predecessor(ROOT)
    require(managed.load_registry() == registry, "Runtime registry differs")
    pin = fingerprint(registry)
    root = _artifact_root()
    require(root == Path("/var/data/clientflow-release-artifacts/store"), "Unexpected artifact store")
    fd = _open_secure_directory(root)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        verified = registered_store_observations(inspect_store(root, require_three=True), registry)
        require(set(verified) == set(registry["retained_release_ids"]), "Retained store differs")
        space = os.fstatvfs(fd)
        available = space.f_bavail * space.f_frsize
        with engine.connect() as conn:
            with conn.begin():
                conn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
                conn.execute(text("SET LOCAL statement_timeout = '30s'"))
                conn.execute(text("SET LOCAL lock_timeout = '2s'"))
                require(conn.execute(text("SHOW transaction_read_only")).scalar_one() == "on"
                        and conn.execute(text("SHOW transaction_isolation")).scalar_one() == "repeatable read",
                        "Consistent read-only transaction required")
                with Session(bind=conn, autoflush=False) as session:
                    managed.require_managed_interlocks()
                    require(os.environ.get("CLIENTFLOW_QUALIFICATION_ENABLED", "0") == "0",
                            "Historical qualification authority must remain closed")
                    # Bound all registrations; do not silently omit unresolved clients.
                    client_ids = session.exec(select(managed.Client.id).order_by(
                        managed.Client.id).limit(MAX_REVIEW_CLIENTS + 1)).all()
                    require(len(client_ids) <= MAX_REVIEW_CLIENTS, "Fleet observation bound exceeded")
                    now = datetime.now(timezone.utc)
                    row = review_stable_control(session, registry)
                    control = {key: getattr(row, key) for key in CONTROL_FIELDS}
                    require_closed_managed_binding(registry, managed.load_catalog(), control)
                    database = collect_database(session, registry, now=now)
                    require(database["database_snapshot_complete"] is True and not database["blockers"]
                            and set(database["clients"]) == set(client_ids), "Incomplete closed fleet")
                    survey_id = latest_survey_id(session, source_registry_fingerprint=pin)
                    survey, reports = collect_authenticated_survey_reports(session, registry, database,
                        survey_id=survey_id, source_registry_fingerprint=pin, now=now)
                    inventory = {cid: {"active": report["inventory"]["active_release_id"],
                        "previous": report["inventory"]["previous_release_id"],
                        "high_water": report["inventory"]["highest_release_sequence"],
                        "retained": len(report["inventory"]["records"])}
                        for cid, report in reports.items()}
                    result = {"observed_at": now.isoformat(), "deployed_source": expected_commit,
                        "registry_fingerprint": pin, "control": control, "database": database,
                        "verified_render": verified, "available_bytes": available,
                        "security_policy": read_release_security_policy(), "survey": survey,
                        "local_inventory": inventory, **dict.fromkeys(FLAGS, False)}
        original, current = os.fstat(fd), root.stat(follow_symlinks=False)
        require((original.st_dev, original.st_ino) == (current.st_dev, current.st_ino),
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
        print("GENERAL_SUCCESSOR_PREFLIGHT=PASS_NOT_AUTHORIZED", file=sys.stderr)
        return 0
    except Exception as exc:
        print("GENERAL_SUCCESSOR_PREFLIGHT=STOP:" + type(exc).__name__, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
