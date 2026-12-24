#!/usr/bin/env python3
"""Automatically re-observe the staged next rotation; never activate it."""
from __future__ import annotations

from copy import deepcopy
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

from scripts.verify_clientflow_managed_archive import load_next_rotation_draft
from scripts.clientflow_rotation_startup import (
    reviewed_generalized_transition, reviewed_next_transition, require, verify_reviewed_recovery,
)
from service1.clientflow_rotation_planning import fingerprint


def compile_observation(draft, *, database, promotion, survey, security, available_bytes,
                        deployed_source):
    """Compile fresh dependencies; all inputs must originate in the live observer.

    This pure compiler grants no authority. The startup worker still verifies
    every dependency under its own filesystem/DB locks and independently
    downloads the exact archives. No caller-supplied PASS is persisted.
    """
    require(isinstance(deployed_source, str) and re.fullmatch(r"[a-f0-9]{40}", deployed_source),
            "Exact deployed source required")
    require(database["database_snapshot_complete"] is True and not database["blockers"]
            and database["stable_release_id"] == draft["expected_control"]["stable_release_id"]
            and database["control_revision"] == draft["expected_control"]["revision"]
            and set(database["required_artifacts"]) == {database["stable_release_id"]}
            and set(database["retained_contract"]) == set(draft["old_registry"]["retained_release_ids"]),
            "Database dependencies changed")
    require(promotion["mode"] == "bound" and promotion["database_dependencies_verified"] is True
            and promotion["verified_artifact_store"] is True
            and promotion["control"] == draft["expected_control"]
            and promotion["physical_acceptance_id"] == draft["production_preflight"]["acceptance_id"]
            and promotion["machine_recovery"] == draft["production_preflight"]["machine_recovery"],
            "Promoted acceptance or recovery changed")
    expected = draft["expected_installations"]
    installed = {str(cid): rid for cid, rid in survey["installed"].items()}
    floor = {str(cid): sequence for cid, sequence in survey["installed_high_water"].items()}
    require(installed == expected and floor == draft["expected_high_water"]
            and set(database["clients"]) == set(survey["installed"])
            and all(row["release_id"] == survey["installed"][cid]
                    and row["evidence"] == "durable_installation" and row["online"] is True
                    for cid, row in database["clients"].items()),
            "Authenticated fleet evidence changed")
    require(security == draft["security_policy"], "Release security policy changed")
    from service1.clientflow_rotation_transaction import RESERVE
    incoming = draft["new_registry"]["active"]["target_release_id"]
    size = next(row["snapshot"]["bundle_size"] for row in draft["new_registry"]["releases"]
                if row["snapshot"]["target_release_id"] == incoming)
    require(type(available_bytes) is int and available_bytes >= size + RESERVE,
            "Insufficient staging capacity")
    observed = deepcopy(draft)
    observed["production_preflight"]["deployed_source"] = deployed_source
    _, plan, _, _ = reviewed_generalized_transition(observed)
    _, original_plan, _, _ = reviewed_generalized_transition(draft)
    require(plan == original_plan, "Rotation plan changed")
    return {"mode": "automatic_read_only_next_rotation_observation",
            "runtime_commit": deployed_source,
            "plan_sha256": fingerprint(plan),
            "current_registry_sha256": plan["current_registry_fingerprint"],
            "proposed_registry_sha256": plan["proposed_registry_fingerprint"],
            "stable_release_id": plan["stable_release_id"], "incoming_release_id": incoming,
            "active_store_verified": True, "authenticated_inventory_verified": True,
            "available_bytes": available_bytes, "required_staging_bytes": size + RESERVE,
            "rotation_safety_mode": plan["rotation_safety_mode"], "fresh_archive_revalidated": False,
            "activation_authorized": False, "deployment_authorized": False,
            "database_mutated": False, "artifact_store_mutated": False}


def compile_post_rotation_observation(draft, *, database, control, recovery, survey,
                                      security, verified_store, deployed_source):
    """Observe the completed closed successor without treating it as qualified."""
    require(isinstance(deployed_source, str) and re.fullmatch(r"[a-f0-9]{40}", deployed_source),
            "Exact deployed source required")
    _, plan, _, _ = reviewed_generalized_transition(draft)
    registry = draft["new_registry"]
    require(database["database_snapshot_complete"] is True and not database["blockers"]
            and database["stable_release_id"] == plan["stable_release_id"]
            and database["control_revision"] == plan["control_revision"]
            and control == draft["expected_control"]
            and set(database["required_artifacts"]) == {plan["stable_release_id"]}
            and set(database["retained_contract"]) == set(plan["after"])
            and verified_store == {rid: plan["rotation_snapshots"][rid] for rid in plan["after"]},
            "Post-rotation store or database differs")
    require(recovery == draft["production_preflight"]["machine_recovery"]
            and security == draft["security_policy"], "Post-rotation history or security differs")
    require({str(cid): rid for cid, rid in survey["installed"].items()} == draft["expected_installations"]
            and {str(cid): floor for cid, floor in survey["installed_high_water"].items()}
                == draft["expected_high_water"]
            and set(database["clients"]) == set(survey["installed"])
            and all(row["release_id"] == survey["installed"][cid]
                    and row["evidence"] == "durable_installation" and row["online"] is True
                    for cid, row in database["clients"].items()),
            "Post-rotation authenticated inventory differs")
    return {"mode": "automatic_read_only_post_rotation_observation",
            "runtime_commit": deployed_source, "plan_sha256": fingerprint(plan),
            "registry_sha256": fingerprint(registry), "stable_release_id": plan["stable_release_id"],
            "incoming_release_id": plan["incoming"], "active_store_verified": True,
            "authenticated_inventory_verified": True, "activation_authorized": False,
            "deployment_authorized": False, "successor_qualified": False,
            "database_mutated": False, "artifact_store_mutated": False}


class RotationObservationPending(RuntimeError):
    """Non-sensitive machine stage; do not include evidence or exception text."""

    def __init__(self, stage):
        self.stage = stage
        super().__init__(stage)


def superseded_observation(registry, *, runtime_commit, proof, fleet_proof=None):
    """Classify only the historical 1256 observer, never the active store.

    The root entrypoint clears both proof variables before startup and
    exports the fleet fingerprint only after completion, never on restore.
    Reconstruct this decision in the parent as well as the subprocess.
    """
    from scripts import clientflow_closed_correction_startup as correction
    from service1.clientflow_fleet_review_chain import (
        base_registry, is_chain_extension, reviewed_entry_for,
    )
    pin = fingerprint(registry)
    if pin == correction.NEW:
        require(proof == pin and fleet_proof is None, "Exact completed corrective runtime required")
    elif is_chain_extension(registry):
        require(fleet_proof == pin and proof is None and fingerprint(base_registry()) == correction.NEW,
                "Exact completed fleet runtime required")
        entry = reviewed_entry_for(pin)
        review = entry["review"]
        require(review["registry_draft"] == registry and registry["active"]["enabled"] is False
                and review["incoming"]["target_release_id"] == registry["active"]["target_release_id"],
                "Reviewed fleet successor differs")
    else:
        require(fleet_proof is None, "Unexpected fleet proof")
        return None
    _, correction_review, _ = correction.reviewed_scope()
    require(correction_review["registry_draft"] == (registry if pin == correction.NEW else base_registry()),
            "Corrective chain base differs")
    require(isinstance(runtime_commit, str) and re.fullmatch(r"[a-f0-9]{40}", runtime_commit),
            "Exact deployed source required")
    return {"mode": "historical_next_rotation_superseded", "runtime_commit": runtime_commit,
            "registry_sha256": pin,
            "superseded_release_id": correction_review["engineering_source"]["target_release_id"],
            "current_release_id": registry["active"]["target_release_id"],
            "activation_authorized": False, "deployment_authorized": False}


def runtime_supersession(registry, runtime_commit):
    from scripts import clientflow_closed_correction_startup as correction
    from service1.clientflow_fleet_machine_scope import PROOF_ENV as fleet_env
    return superseded_observation(registry, runtime_commit=runtime_commit,
        proof=os.environ.get(correction.PROOF_ENV), fleet_proof=os.environ.get(fleet_env))


def observe_runtime():
    from sqlalchemy import text
    from sqlmodel import Session
    from service1.db import engine, IS_PRODUCTION
    from service1 import clientflow_managed_rollout as managed
    from service1.clientflow_release_artifacts import _artifact_root
    from service1.clientflow_release_security_policy import read_release_security_policy
    from service1.clientflow_rotation_inventory import latest_survey_id, collect_authenticated_surveys
    from scripts.publish_clientflow_release import _open_secure_directory
    from scripts.audit_clientflow_release_retention import inspect_store
    from scripts.audit_clientflow_managed_retention import collect_database, registered_store_observations

    deployed = os.environ.get("RENDER_GIT_COMMIT", "")
    require(ROOT == Path("/opt/display") and IS_PRODUCTION and engine.dialect.name == "postgresql"
            and Path("/run/display-postgres").is_dir()
            and re.fullmatch(r"[a-f0-9]{40}", deployed), "Expected deployed single-node runtime")
    try:
        registry = managed.load_registry()
        superseded = runtime_supersession(registry, deployed)
        if superseded is not None:
            return superseded
        draft, _ = load_next_rotation_draft()
        pinned, _, _, _ = reviewed_next_transition()
        require(pinned == {**draft, "activation_enabled": True}, "Restore-only startup pin differs")
        post_rotation = registry == draft["new_registry"]
        require(post_rotation or registry == draft["old_registry"], "Unknown rotation registry")
    except Exception as exc:
        raise RotationObservationPending("source_pin") from exc
    try:
        root = _artifact_root()
        require(root == Path("/var/data/clientflow-release-artifacts/store"), "Unexpected active store")
        fd = _open_secure_directory(root)
    except Exception as exc:
        raise RotationObservationPending("store_open") from exc
    stage = "store_lock"
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        stage = "store_bytes"
        verified = registered_store_observations(inspect_store(root, require_three=True), registry)
        require(set(verified) == set(registry["retained_release_ids"]), "Active store differs")
        stage = "database_snapshot"
        with engine.connect() as conn:
            with conn.begin():
                conn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
                conn.execute(text("SET LOCAL statement_timeout = '30s'"))
                conn.execute(text("SET LOCAL lock_timeout = '2s'"))
                require(conn.execute(text("SHOW transaction_read_only")).scalar_one() == "on",
                        "Read-only transaction required")
                with Session(bind=conn, autoflush=False) as session:
                    now = datetime.now(timezone.utc)
                    database = collect_database(session, registry, now=now)
                    stage = "promotion_history"
                    if post_rotation:
                        from service1.clientflow_release_admin_models import ClientFlowReleaseControl
                        row = session.get(ClientFlowReleaseControl, 1)
                        require(row is not None, "Missing closed control")
                        control = {key: getattr(row, key) for key in draft["expected_control"]}
                        recovery = verify_reviewed_recovery(session, pinned)
                    else:
                        promotion = managed.review_promotion(session, now=now, lock=False)
                    stage = "authenticated_inventory"
                    survey_id = latest_survey_id(session, source_registry_fingerprint=fingerprint(registry))
                    survey = collect_authenticated_surveys(session, registry, database, survey_id=survey_id,
                        source_registry_fingerprint=fingerprint(registry), now=datetime.now(timezone.utc))
                    stage = "rotation_dependencies"
                    space = os.fstatvfs(fd)
                    if post_rotation:
                        result = compile_post_rotation_observation(draft, database=database,
                            control=control, recovery=recovery, survey=survey, security=read_release_security_policy(),
                            verified_store=verified, deployed_source=deployed)
                    else:
                        result = compile_observation(draft, database=database, promotion=promotion, survey=survey,
                            security=read_release_security_policy(), available_bytes=space.f_bavail * space.f_frsize,
                            deployed_source=deployed)
        stage = "store_identity"
        first, after = os.fstat(fd), root.stat(follow_symlinks=False)
        require((first.st_dev, first.st_ino) == (after.st_dev, after.st_ino), "Store changed during observation")
        return result
    except Exception as exc:
        raise RotationObservationPending(stage) from exc
    finally:
        os.close(fd)


def main():
    if sys.argv[1:] != ["--observe-runtime"]:
        return 2
    try:
        result = observe_runtime()
        print(json.dumps(result, sort_keys=True))
        return 0
    except RotationObservationPending as exc:
        print("NEXT_ROTATION_OBSERVATION=WAIT:" + exc.stage, file=sys.stderr)
        return 1
    except Exception as exc:
        print("NEXT_ROTATION_OBSERVATION=STOP:" + type(exc).__name__, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
