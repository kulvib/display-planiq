#!/usr/bin/env python3
"""Read-only preflight for a normal future managed release.

No physical acceptance, promotion, publication, deletion, or deployment.
The report separates actual runtime authority from retained store policy.
"""
from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "backend"))

from scripts.audit_clientflow_release_retention import inspect_store  # noqa: E402
from scripts.audit_clientflow_managed_retention import (  # noqa: E402
    read_database, registered_store_observations,
)
from scripts.publish_clientflow_release import _open_secure_directory  # noqa: E402
from service1.clientflow_managed_release_registry import load_registry  # noqa: E402
from service1.clientflow_release_artifacts import _artifact_root  # noqa: E402


def summarize(registry, database, observed, store):
    active = registry["active"]
    blockers = list(database["blockers"])
    if active["enabled"]:
        blockers.append("close_current_order_policy_before_promotion")
    if database["stable_release_id"] != active["target_release_id"]:
        blockers.append("promote_current_target_before_successor_rotation")
    if database["control_revision"] != active["revision"] + 1:
        blockers.append("promoted_control_revision_not_observed")
    if set(observed) != set(registry["retained_release_ids"]):
        blockers.append("active_store_not_exact")
    unknown = sorted(cid for cid, row in database["clients"].items() if row["release_id"] is None)
    if unknown:
        blockers.append("unclassified_client_dependencies")
    # These are mandatory independent execution inputs, not inferred from
    # any manifest or an optimistic local status.
    blockers.extend(("independent_actual_backup_restore_review",
                     "physical_failure_recovery_review",
                     "external_installation_inventory_review",
                     "future_candidate_registration_and_archive_verification",
                     "exclusive_runtime_maintenance_review"))
    return {"mode": "read_only_rotation_readiness",
            "current_policy": active, "database": database,
            "verified_store_ids": sorted(observed),
            "unresolved_client_ids": unknown,
            "disk_available_bytes": store["disk_available_bytes"],
            "disk_total_bytes": store["disk_total_bytes"],
            "max_new_bundle_bytes_with_reserve": store["max_new_bundle_bytes_with_reserve"],
            "blockers": sorted(set(blockers)), "rotation_authorized": False,
            "publication_authorized": False, "deletion_authorized": False,
            "promotion_authorized": False}


def review(root, registry):
    fd = _open_secure_directory(root)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        store = inspect_store(root, require_three=True)
        observed = registered_store_observations(store, registry)
        first = os.fstat(fd)
        database = read_database(registry)
        after = root.stat(follow_symlinks=False)
        if (first.st_dev, first.st_ino) != (after.st_dev, after.st_ino):
            raise RuntimeError("Store identity changed")
        return summarize(registry, database, observed, store)
    finally:
        os.close(fd)


def main():
    if sys.argv[1:] != ["--read-only"]:
        print("Use --read-only; no execution authority.", file=sys.stderr)
        return 2
    try:
        if ROOT != Path("/opt/display") or not Path("/run/display-postgres").is_dir():
            raise RuntimeError("Expected single-node Display runtime")
        result = review(_artifact_root(), load_registry())
        print(json.dumps(result, indent=2, sort_keys=True))
        print("PHASE69_ROTATION_READINESS=OBSERVED_NOT_AUTHORIZED")
        return 0
    except Exception as exc:
        print("PHASE69_ROTATION_READINESS=STOP:" + type(exc).__name__, file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
