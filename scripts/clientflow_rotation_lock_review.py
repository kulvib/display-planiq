#!/usr/bin/env python3
"""Short, non-mutating PostgreSQL/store lock rehearsal. No live rotation."""
from __future__ import annotations

from contextlib import contextmanager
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
from service1.clientflow_managed_release_registry import (  # noqa: E402
    load_registry, release_record, validate_successor_registry,
)
from service1.clientflow_rotation_planning import fingerprint  # noqa: E402
from service1.clientflow_retention_planning import plan_retention  # noqa: E402
from service1.clientflow_release_security_policy import read_release_security_policy  # noqa: E402
from service1.clientflow_release_admin_models import ClientFlowReleaseControl  # noqa: E402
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


def validate_locked_dependencies(current, proposed, plan, database, verified_archive,
                                 security, external_installations, *, external_high_water=None,
                                 verified_recovery=None):
    """Compare live locked dependencies with the reviewed future inventory.

    The expected final snapshots below are a projection, not an observation of
    local bytes. PersistentRotation separately rehashes the real active,
    staged and parked files. External installation reconciliation must be
    supplied explicitly; this does not prove that operator's survey.
    Generalized plans also bind the independently observed per-client
    high-water values. The historical source-pinned rotation stays unchanged.
    """
    validate_successor_registry(current, proposed)
    if (fingerprint(current) != plan["current_registry_fingerprint"]
            or fingerprint(proposed) != plan["proposed_registry_fingerprint"]
            or set(current["retained_release_ids"]) != set(plan["before"])
            or set(proposed["retained_release_ids"]) != set(plan["after"])
            or database["database_snapshot_complete"] is not True
            or database["blockers"]
            or database["stable_release_id"] != plan["stable_release_id"]
            or database["control_revision"] != plan["control_revision"]):
        raise RuntimeError("Locked dependency baseline changed")
    installed = {cid: row["release_id"] for cid, row in database["clients"].items()}
    if (not isinstance(external_installations, dict) or installed != external_installations
            or any(rid is None for rid in installed.values())
            or any(row["evidence"] != "durable_installation" for row in database["clients"].values())):
        raise RuntimeError("External installation reconciliation differs or unresolved client")
    generalized_fields = {"inventory_complete", "high_water_inventory_sha256", "installation_inventory_sha256"}
    if plan.get("mode") == "review_only_generalized_rotation":
        if (not generalized_fields <= set(plan) or plan["inventory_complete"] is not True
                or plan["blockers"] or not isinstance(external_high_water, dict)
                or set(external_high_water) != set(installed)
                or any(type(cid) is not int or type(value) is not int or not 0 < value <= 2147483647
                       for cid, value in external_high_water.items())
                or fingerprint(installed) != plan["installation_inventory_sha256"]
                or fingerprint(external_high_water) != plan["high_water_inventory_sha256"]):
            raise RuntimeError("Locked generalized inventory or high-water evidence differs")
    elif (plan.get("mode") != "review_only_rotation" or generalized_fields & set(plan)
          or external_high_water is not None):
        raise RuntimeError("Unknown or mixed rotation review contract")
    expected = {rid: release_record(proposed, rid)["snapshot"] for rid in plan["after"]}
    required_archive = set(plan["before"]) | set(plan["after"]) | set(proposed.get("archived_qualification_ids", []))
    if (not required_archive <= set(verified_archive)
            or any(verified_archive[rid] != release_record(proposed, rid)["snapshot"]
                   for rid in required_archive)):
        raise RuntimeError("Independent archive evidence incomplete")
    from service1.clientflow_rotation_planning import qualified_retry_targets
    retry = qualified_retry_targets(current, proposed, installed, external_high_water, verified_recovery)
    if {str(cid): snapshot for cid, snapshot in retry.items()} != plan.get("qualified_retry_targets", {}):
        raise RuntimeError("Locked exact qualification retry evidence differs")
    report = plan_retention(proposed, installed=installed, verified_render=expected,
        verified_archive=verified_archive, required_artifacts=database["required_artifacts"],
        security_policy=security, inventory_complete=True, installed_high_water=external_high_water,
        qualified_retry_targets=retry)
    if report["blockers"] or set(report["proposed_render_ids"]) != set(plan["after"]):
        raise RuntimeError("Locked client dependencies block reviewed rotation")
    return report


def validate_restore_dependencies(current, proposed, plan, database, security):
    """Only restore the exact original store, never admit a new rotation.

    Expired client surveys cannot grant forward publication. Restoring the
    old active names from their independently verified aliases preserves all
    bytes and the original closed control; no new compatibility is inferred.
    """
    validate_successor_registry(current, proposed)
    if (plan.get("mode") != "review_only_generalized_rotation"
            or plan["blockers"]
            or fingerprint(current) != plan["current_registry_fingerprint"]
            or fingerprint(proposed) != plan["proposed_registry_fingerprint"]
            or set(current["retained_release_ids"]) != set(plan["before"])
            or database["database_snapshot_complete"] is not True
            or database["blockers"]
            or database["stable_release_id"] != plan["stable_release_id"]
            or database["control_revision"] != plan["control_revision"]
            or not set(database["required_artifacts"]) <= set(plan["before"])):
        raise RuntimeError("Original closed restore authority differs")
    stable = release_record(current, plan["stable_release_id"])["snapshot"]
    if (stable["target_release_sequence"] < security["minimum_safe_release_sequence"]
            or stable["target_release_id"] in security["revoked_release_ids"]):
        raise RuntimeError("Original stable release no longer safe")
    return {"restore_only": True, "forward_authorized": False, "deletion_authorized": False}


@contextmanager
def locked_rotation_authority(engine, current, proposed, plan, *, verified_archive,
                              external_installations, verify_history=None, external_high_water=None,
                              authenticated_survey_id=None, require_authenticated_survey=False,
                              restore_only=False, retirement_only=False):
    """Read-only-in-effect authority context, nested inside filesystem locks.

    No DML or commit; hold NOWAIT table locks until rollback. The running
    registry must be the exact source-controlled old or new reviewed version.
    This is not permission to call the filesystem engine from a live API.
    """
    with engine.connect() as conn:
        transaction = conn.begin()
        try:
            lock_authority(conn)
            registry = load_registry()
            binding = fingerprint(registry)
            if binding not in (plan["current_registry_fingerprint"], plan["proposed_registry_fingerprint"]):
                raise RuntimeError("Unknown runtime registry")
            if type(restore_only) is not bool or (restore_only and (
                    binding != plan["current_registry_fingerprint"]
                    or authenticated_survey_id is not None or require_authenticated_survey)):
                raise RuntimeError("Restore-only requires original closed registry")
            if ("inventory_protocol" in plan and not restore_only
                    and require_authenticated_survey is not True):
                raise RuntimeError("Legacy rotation requires a fresh authenticated observation")
            if type(retirement_only) is not bool or (retirement_only and (
                    restore_only or binding != plan["proposed_registry_fingerprint"]
                    or plan.get("mode") != "review_only_generalized_rotation"
                    or require_authenticated_survey is not True
                    or (authenticated_survey_id is None
                        and plan.get("rotation_safety_mode") != "artifact_transaction_v1"))):
                raise RuntimeError("Retirement-only requires successor and fresh authenticated survey")
            with Session(bind=conn, autoflush=False) as session:
                database = collect_database(session, registry, now=datetime.now(timezone.utc))
                if type(require_authenticated_survey) is not bool:
                    raise RuntimeError("Invalid authenticated survey requirement")
                if authenticated_survey_id is not None or require_authenticated_survey:
                    if plan.get("mode") != "review_only_generalized_rotation":
                        raise RuntimeError("Authenticated survey requires generalized review")
                    from service1.clientflow_rotation_inventory import collect_authenticated_surveys, latest_survey_id
                    survey_source = (plan["proposed_registry_fingerprint"] if retirement_only
                                     else plan["current_registry_fingerprint"])
                    if "inventory_protocol" in plan:
                        from service1.clientflow_rotation_legacy_inventory import PROTOCOL, collect
                        if plan["inventory_protocol"] != PROTOCOL or not plan.get("qualified_retry_targets"):
                            raise RuntimeError("Unknown legacy rotation inventory protocol")
                        survey = collect(session, registry, database, survey_id=authenticated_survey_id,
                            source_registry_fingerprint=survey_source, now=datetime.now(timezone.utc))
                    else:
                        selected_survey = (authenticated_survey_id if authenticated_survey_id is not None else
                            latest_survey_id(session, source_registry_fingerprint=survey_source))
                        if retirement_only and selected_survey != latest_survey_id(
                                session, source_registry_fingerprint=survey_source):
                            raise RuntimeError("Retirement survey is not the latest successor survey")
                        survey = collect_authenticated_surveys(session, registry, database,
                            survey_id=selected_survey, source_registry_fingerprint=survey_source,
                            now=datetime.now(timezone.utc))
                    if (survey["installed"] != external_installations
                            or survey["installed_high_water"] != external_high_water):
                        raise RuntimeError("Authenticated survey differs from reviewed rotation")
                verified_recovery = None
                if verify_history is not None:
                    if not callable(verify_history):
                        raise RuntimeError("Invalid history verifier")
                    verified_recovery = verify_history(session)
                if plan.get("qualified_retry_targets") and not restore_only:
                    # The prior rollback must still be the latest order, not
                    # an older acceptance behind a newer failed deployment.
                    from service1.clientflow_managed_rollout import latest_order
                    if not isinstance(verified_recovery, dict):
                        raise RuntimeError("Authenticated qualification retry missing")
                    latest = latest_order(session, verified_recovery["client_id"])
                    if latest is None or latest.id != verified_recovery["deployment_id"]:
                        raise RuntimeError("Qualification retry is no longer the latest order")
                if restore_only:
                    validate_restore_dependencies(current, proposed, plan, database,
                                                  read_release_security_policy())
                else:
                    validate_locked_dependencies(current, proposed, plan, database,
                        verified_archive, read_release_security_policy(), external_installations,
                        external_high_water=external_high_water, verified_recovery=verified_recovery)

                def observe():
                    if not transaction.is_active or not conn.in_transaction() or conn.invalidated:
                        raise RuntimeError("Authority lock transaction lost")
                    if fingerprint(load_registry()) != binding:
                        raise RuntimeError("Runtime registry changed")
                    control = session.get(ClientFlowReleaseControl, 1, populate_existing=True)
                    if control is None:
                        raise RuntimeError("Missing stable release control")
                    values = {key: getattr(control, key) for key in ("stable_release_id",
                        "stable_bundle_sha256", "revision", "cutover_enabled", "fleet_open",
                        "fresh_install_open")}
                    return {"registry_fingerprint": binding, "control": values}

                observe()
                yield observe
        finally:
            transaction.rollback()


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
