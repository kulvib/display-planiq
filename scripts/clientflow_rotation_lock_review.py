#!/usr/bin/env python3
"""Short, non-mutating PostgreSQL/store lock rehearsal. No live rotation."""
from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
import re
import sys
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "backend"))

from sqlalchemy import text  # noqa: E402
from sqlmodel import Session  # noqa: E402
from scripts.audit_clientflow_managed_retention import collect_database  # noqa: E402
from scripts.publish_clientflow_release import _open_secure_directory  # noqa: E402
from scripts.stage_clientflow_managed_publication import inventory  # noqa: E402
from service1.clientflow_managed_release_registry import load_registry  # noqa: E402
from service1.clientflow_release_artifacts import _artifact_root  # noqa: E402

AUTHORITY_TABLES = (
    "client", "organization", "user", "enrollmenttoken",
    "client_enrollment_receipt", "client_system_encryption_key",
    "client_domain_credential", "client_domain_status", "client_command",
    "clientflow_deployment", "clientflow_deployment_event",
    "clientflow_update_credential", "clientflow_update_provisioning_token",
    "clientflow_update_replay", "clientflow_rollback_permit",
    "clientflow_rollback_event", "clientflow_release_control",
    "clientflow_rollout_wave", "clientflow_rollout_target",
    "clientflow_physical_acceptance",
)
IDENT = re.compile(r"[a-z_][a-z_0-9]{0,62}")


def lock_authority(conn, *, schema="public", tables=AUTHORITY_TABLES):
    """Block competing DML/DDL on these relations until transaction rollback.

    NOWAIT avoids queueing behind a live deployment. This is intentionally a
    read-write transaction containing no DML: PostgreSQL read-only mode does
    not permit these table lock modes. Read-only API calls are not fenced;
    exclusive runtime maintenance is a separate required execution gate.
    """
    if conn.dialect.name != "postgresql" or not conn.in_transaction():
        raise RuntimeError("Explicit PostgreSQL transaction required")
    if not IDENT.fullmatch(schema) or not tables or any(not IDENT.fullmatch(t) for t in tables):
        raise ValueError("Invalid lock relation")
    conn.execute(text("SET LOCAL statement_timeout = '15s'"))
    conn.execute(text("SET LOCAL lock_timeout = '1s'"))
    relations = ", ".join(f'"{schema}"."{t}"' for t in sorted(set(tables)))
    conn.execute(text(f"LOCK TABLE {relations} IN SHARE ROW EXCLUSIVE MODE NOWAIT"))


def review(engine, root, registry):
    # Hashing the store can take time: do not hold database locks while hashing.
    # The filesystem flock stays held across the brief DB observation.
    fd = _open_secure_directory(root)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        active = inventory(root, fd, registry)
        with engine.connect() as conn:
            transaction = conn.begin()
            try:
                lock_authority(conn)
                with Session(bind=conn, autoflush=False) as session:
                    database = collect_database(session, registry, now=datetime.now(timezone.utc))
            finally:
                transaction.rollback()
        return {"mode": "non_mutating_lock_rehearsal",
                "authority_relations_locked_during_observation": sorted(AUTHORITY_TABLES),
                "active_store_verified_under_flock": sorted(active),
                "database": database, "locks_released": True,
                "exclusive_runtime_maintenance_verified": False,
                "independent_restore_verified": False,
                "rotation_authorized": False, "deletion_authorized": False}
    finally:
        os.close(fd)


def main():
    # No production invocation is authorized by this source change.
    from service1.db import IS_PRODUCTION, engine
    try:
        if not IS_PRODUCTION or engine.dialect.name != "postgresql":
            raise RuntimeError("Explicit Display PostgreSQL required")
        if sys.argv[1:] != ["--review-locks-only"]:
            raise RuntimeError("Explicit lock rehearsal consent required")
        result = review(engine, _artifact_root(), load_registry())
        print(json.dumps(result, indent=2, sort_keys=True))
        print("PHASE_69_LOCK_REVIEW=PASS")
        return 0
    except Exception as exc:
        print("PHASE_69_LOCK_REVIEW=STOP:" + type(exc).__name__, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
