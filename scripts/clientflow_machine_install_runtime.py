#!/usr/bin/env python3
"""Internal periodic one-attempt admission for the real general release.

Fetch canonical CI outside DB locks; hold the shared verified store handle
and short NOWAIT database authority transaction through durable order commit.
Never create a human attestation or intentionally inject a client fault.
An exact armed, completed incoming recovery may receive one distinct retry
under the same locked authority; all unarmed or repeated failures remain closed.
"""
from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "backend"))

from sqlmodel import Session, select

from service1 import clientflow_machine_install as machine, clientflow_managed_rollout as managed
from service1.clientflow_deployments import create_authorized_deployment
from service1.clientflow_release_artifacts import _artifact_root
from service1.db import engine, IS_PRODUCTION
from scripts.audit_clientflow_managed_retention import registered_store_observations
from scripts.audit_clientflow_release_retention import inspect_store
from scripts.clientflow_qualification_source_ci import collect_source_ci
from scripts.clientflow_rotation_lock_review import lock_authority
from scripts.publish_clientflow_release import _open_secure_directory


class AttemptPending(RuntimeError):
    def __init__(self, phase, cause):
        super().__init__("Machine installation pending")
        self.phase = phase
        self.cause = type(cause).__name__


def select_fleet_install(session, primary):
    """Select a reviewed release exercise or its exact recovery retry, never a fleet rollout."""
    from service1.client_presence import load_client_presence
    from service1 import clientflow_machine_recovery_retry as recovery
    from service1 import clientflow_machine_recovery_exercise as exercise
    from service1.clientflow_fleet_successor_planning import MAX_REVIEW_CLIENTS
    clients = session.exec(select(managed.Client).where(
        managed.Client.status == "approved", managed.Client.deleted_at.is_(None)
    ).order_by(managed.Client.id).limit(MAX_REVIEW_CLIENTS + 1)).all()
    managed.require(len(clients) <= MAX_REVIEW_CLIENTS, "Fleet inventory bound exceeded")
    for client in clients:
        presence = load_client_presence(session, client).status
        if not presence.is_online:
            continue
        try:
            policy = machine.current_install_policy(presence.agent_version)
            machine._scope(policy, client.id)
            if machine.existing_attempt(session, target_id=primary.target["target_release_id"],
                                        client_id=client.id) is not None:
                rows = machine.attempt_rows(session, target_id=primary.target["target_release_id"],
                                            client_id=client.id)
                if recovery.eligible_parent(session, rows, policy) is None:
                    continue
            elif exercise.available_binding(session, policy, client.id) is None:
                continue
            managed.require_client(session, client.id, policy, lock=False)
        except (ValueError, RuntimeError, OSError):
            continue
        return client.id, policy
    return None


def attempt():
    phase = "runtime"
    fd = None
    try:
        managed.require(ROOT == Path("/opt/display") and IS_PRODUCTION
            and engine.dialect.name == "postgresql"
            and os.environ.get("DATABASE_URL") == machine.DB_URL
            and re.fullmatch(r"[a-f0-9]{40}", os.environ.get("RENDER_GIT_COMMIT", "")),
            "Machine installation requires the verified single-node runtime")
        # Existing order observation is read-only and independent of a fresh
        # retirement receipt. Creation still requires the exact startup proof.
        phase = "history"
        policy = machine.current_install_policy()
        target_id = policy.target["target_release_id"]
        fleet = machine.fleet_scope(policy) is not None
        if fleet:
            from service1 import clientflow_machine_recovery_exercise as exercise
            from service1.clientflow_deployments import utcnow
            with Session(engine) as session:
                expired = exercise.expired_unarmed_id(session, target_id, now=utcnow())
            if expired is not None:
                phase = "exercise_expiry"
                with engine.begin() as conn:
                    lock_authority(conn)
                    with Session(bind=conn, autoflush=False) as session:
                        if exercise.reconcile_expired_unarmed(session, expired, now=utcnow()):
                            session.flush()
                            return {"state": "history_compatible_baseline"}
        client_id = machine.CLIENT_ID
        def observe(session):
            if fleet:
                return machine.observe_existing_attempt(session, target_id=target_id, client_id=client_id)
            if target_id == machine.TARGET_ID:
                return machine.observe_existing_attempt(session)
            return machine.observe_existing_attempt(session, target_id=target_id)
        with Session(engine) as session:
            if fleet:
                selected = select_fleet_install(session, policy)
                if selected is None:
                    return {"state": "history_compatible_baseline"}
                client_id, policy = selected
            else:
                previous = observe(session)
                if previous is not None:
                    return previous
        phase = "runtime"
        if not machine.execution_enabled(policy):
            return {"state": "history_compatible_baseline"}
        machine.require_current_scope(policy)
        phase = "source_ci"
        ci = collect_source_ci(policy.target["source_commit"])
        managed.require(ci is not None, "Original source CI unavailable")
        phase = "store"
        registry = managed.load_registry()
        root = _artifact_root()
        managed.require(root == Path("/var/data/clientflow-release-artifacts/store"), "Unexpected store")
        fd = _open_secure_directory(root)
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        verified = registered_store_observations(inspect_store(root, require_three=True), registry)
        phase = "authority_lock"
        with engine.begin() as conn:
            lock_authority(conn)
            phase = "admission"
            with Session(bind=conn, autoflush=False) as session:
                context = {"store_fd": fd, "verified_store": verified, "source_ci": ci}
                if fleet:
                    from service1 import clientflow_machine_recovery_retry as recovery
                    selected = select_fleet_install(session, machine.current_install_policy())
                    managed.require(selected == (client_id, policy), "Fleet installation selection changed")
                    rows = machine.attempt_rows(session, target_id=target_id, client_id=client_id)
                    if rows:
                        parent = recovery.eligible_parent(session, rows, policy)
                        managed.require(parent is not None, "Existing attempt is not an armed recovery")
                        context["recovery_retry_id"] = parent.id
                else:
                    previous = observe(session)
                    if previous is not None:
                        return previous
                client = session.get(managed.Client, client_id)
                managed.require(client is not None, "Installation client missing")
                deployment = create_authorized_deployment(session, client_id=client_id,
                    requested_by_user_id=None, **policy.target, allow_downgrade=False,
                    reason=("Automatisk genoptagelse efter autentificeret kvalifikationsrecovery"
                            if "recovery_retry_id" in context else
                            "Automatisk kvalifikationsinstallation af registreret release"),
                    managed_authority=machine.AUTHORITY,
                    managed_expected_source_version=policy.source["target_version"],
                    managed_expected_organization_id=client.organization_id,
                    machine_context=context)
                session.flush()
                binding = machine.bound_order(session, deployment)
                from service1 import clientflow_machine_recovery_exercise as exercise
                if exercise.FIELD in binding:
                    from service1 import clientflow_qualification_authority as qualification
                    managed.require(qualification.marker(session, deployment) == policy
                        and not managed.has_slot(session, deployment),
                        "Machine recovery exercise must await authenticated root arm")
                else:
                    managed.require_slot(session, deployment)
                result = {"state": "ordered", "deployment_id": deployment.id}
            phase = "commit"
        # Separate connection verifies durability, never retry if the first
        # commit response was lost. The next tick reads the actual order.
        phase = "durable_receipt"
        with Session(engine) as session:
            observed = observe(session)
            managed.require(observed == {"state": "already_attempted",
                "deployment_id": result["deployment_id"], "deployment_state": "authorized"}
                or (isinstance(observed, dict) and observed.get("state") == "already_attempted"
                    and observed.get("deployment_id") == result["deployment_id"]
                    and observed.get("deployment_state") in machine.OBSERVED_STATES),
                "Committed machine order missing")
        return result
    except Exception as exc:
        raise AttemptPending(phase, exc) from exc
    finally:
        if fd is not None:
            os.close(fd)


def main():
    if sys.argv[1:] != ["--attempt-runtime"]:
        return 2
    try:
        print(json.dumps(attempt(), sort_keys=True))
        return 0
    except AttemptPending as exc:
        # Only bounded internal phase and exception class, never exception text.
        print("MACHINE_INSTALLATION=WAIT:" + exc.phase + ":" + exc.cause, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
