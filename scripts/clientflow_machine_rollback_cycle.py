#!/usr/bin/env python3
"""Internal periodic one-attempt rollback/reinstall transaction coordinator.

No API, no synthetic recovery, no human actor. Existing journals determine
the next action. Reconciliation remains available when new creation closes.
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
from service1 import clientflow_machine_install as install
from service1 import clientflow_machine_rollback as rollback
from service1 import clientflow_managed_rollout as managed
from service1 import clientflow_managed_rollback_preparation as prep
from service1 import clientflow_managed_rollback_closure as closure
from service1 import clientflow_managed_rollback_delivery as delivery
from service1 import clientflow_forward_reinstall as reinstall
from service1.clientflow_deployments import create_authorized_deployment
from service1.clientflow_release_artifacts import _artifact_root
from service1.db import engine, IS_PRODUCTION
from scripts.audit_clientflow_managed_retention import registered_store_observations
from scripts.audit_clientflow_release_retention import inspect_store
from scripts.clientflow_qualification_source_ci import collect_source_ci
from scripts.clientflow_rotation_lock_review import lock_authority
from scripts.publish_clientflow_release import _open_secure_directory

STATES = frozenset({"waiting_installation","history_compatible_baseline",
    "rollback_ready","rollback_pending","rollback_cancelled","rollback_failed",
    "rollback_wait_client","rollback_wait_expired_client","rollback_wait_cancel_ack",
    "rollback_prepared","rollback_approved","rollback_fenced","rollback_result_recorded",
    "rollback_cleanup_granted","rollback_expired_permit",
    "reinstall_ready","reinstall_pending","reinstall_failed","cycle_complete","unverified"})


def pending_phase(session,row,body):
    """Bounded, non-authorizing substate derived from existing durable markers."""
    from service1.clientflow_managed_rollback_authority import _now
    view = prep._status(session,row,body)
    if view["state"] == "requested":
        return ("rollback_wait_expired_client" if
            _now() >= body["request"]["authorization_expires_at"] else "rollback_wait_client")
    if view["state"] == "cancelled":
        return "rollback_cancelled" if view.get("cancellation_ack") else "rollback_wait_cancel_ack"
    managed.require(view["state"] == "prepared","Unexpected rollback state")
    execution = view.get("execution") or {}
    # Prepared/approved but never issued: expiry is not a signed execution.
    # Preserve the reservation until the original authenticated client returns
    # its cleanup receipt; do not report an expired approval as executable.
    if (_now() >= body["request"]["authorization_expires_at"]
            and execution.get("state") in (None, "approved")):
        from service1.clientflow_rollback_models import ClientFlowRollbackPermit
        from service1 import clientflow_managed_rollback_authority as authority
        if (session.get(ClientFlowRollbackPermit,row.id) is None
                and authority._marker(session,row,body,authority.ISSUED) is None):
            return "rollback_wait_expired_client"
    return {"approved":"rollback_approved","fenced":"rollback_fenced",
        "result_recorded":"rollback_result_recorded","cleanup_granted":"rollback_cleanup_granted",
        "expired_unstarted_review":"rollback_expired_permit"}.get(
        execution.get("state"),"rollback_prepared")


def observe(session, *, client_id=install.CLIENT_ID, policy=None):
    policy = install.current_install_policy() if policy is None else install.policy_for_order(policy)
    scope = install._scope(policy, client_id)
    rows = (install.installation_rows(session, target_id=scope["target"], client_id=client_id)
            if scope.get("fleet") else install.installation_rows(session, target_id=scope["target"])
            if scope["correction"] else install.installation_rows(session))
    if not rows:
        return "waiting_installation"
    observed = (install.observe_existing_attempt(session, target_id=scope["target"], client_id=client_id)
                if scope.get("fleet") else install.observe_existing_attempt(session, target_id=scope["target"])
                if scope["correction"] else install.observe_existing_attempt(session))
    if observed is None or observed.get("state") != "already_attempted":
        return "unverified"
    from service1 import clientflow_machine_local_cycle as local
    local_phase = local.is_reviewed(policy)
    if local_phase:
        if len(rows) < 2:
            return "waiting_installation"
        first = rows[1]
        if first.state != "succeeded" or first.completed_at is None:
            return "waiting_installation"
        local.require_server_anchor(session, first, policy, rows=rows)
        rows = rows[1:]
    else:
        # Keep the first completed Server exercise immutable when a subsequent
        # exact local cycle is present. The full history was verified above.
        rows = rows[:2] if len(rows) == 3 else rows
        first = rows[0]
    if first.state != "succeeded" or first.completed_at is None:
        return "waiting_installation"
    operations = rollback.operation_history(session,first)
    if not operations:
        if len(rows) != 1:
            return "unverified"
        return "rollback_ready" if rollback.CREATION_ENABLED and install.REINSTALL_CREATION_ENABLED and install.execution_enabled(policy) and (not local_phase or local.LOCAL_CREATION_ENABLED) else "history_compatible_baseline"
    row,body = operations[-1]
    doc = body["request"]
    managed.require(doc["installation_source"] == ("local" if local_phase else "server")
        and doc["source"] == policy.target and doc["target"] == policy.source,
        "Machine rollback cycle pair differs")
    cancelled = prep._marker(session,row,body,prep.CANCELLED)
    if cancelled is not None:
        managed.require(len(rows) == 1, "Cancelled rollback cannot reinstall")
        if (len(operations)==1 and rollback.CREATION_ENABLED and install.REINSTALL_CREATION_ENABLED
                and install.execution_enabled(policy) and (not local_phase or local.LOCAL_CREATION_ENABLED)
                and rollback.retry_ack(session,row,body) is not None):
            return "rollback_ready"
        return pending_phase(session,row,body)
    closed = closure._closed_marker(session,row,body)
    if closed is None:
        managed.require(len(rows) == 1, "Unclosed rollback cannot reinstall")
        return pending_phase(session,row,body)
    result = delivery._result(session,row,body)
    if result.payload["result"]["receipt"]["outcome"] != "succeeded":
        managed.require(len(rows) == 1, "Failed rollback cannot reinstall")
        return "rollback_failed"
    managed.require(closed.payload["installation"]["snapshot"] == doc["target"]
        and closed.payload["installation"]["highest_release_sequence"] == policy.target["target_release_sequence"],
        "Closed rollback high-water differs")
    if len(rows) == 1:
        return "reinstall_ready"  # finish an authorized downgrade even if new local creation closed
    latest = rows[-1]
    exact = reinstall.order_binding(session, latest)
    managed.require(exact is not None and exact["rollback_operation_id"] == row.id
        and exact["original_deployment_id"] == first.id,
        "Reinstallation anchor differs")
    if latest.completed_at is None:
        return "reinstall_pending"
    if latest.state != "succeeded":
        return "reinstall_failed"
    from service1.clientflow_rollback_archive_reference import load_reference
    from scripts.clientflow_qualification_reentry import verify_cycle
    policy = managed.historical_order_policy(session,latest)
    archive = next(r for r in load_reference(managed.load_registry())["verified"]
                   if r["snapshot"] == policy.target)
    client = session.get(managed.Client,client_id)
    managed.require(client is not None and verify_cycle(session,client,latest,policy,archive) is not None,
        "Completed machine cycle requires full chronological evidence")
    return "cycle_complete"


def select_fleet_cycle(session, primary):
    """Find an existing verified cycle, or an eligible retained return edge.

    This is release verification, not a pilot distribution or a mandatory
    rollback/reinstall of every client. Never create a different retry behind
    a pending or failed operation.
    """
    from service1.clientflow_update_models import ClientFlowDeployment
    from service1.clientflow_fleet_successor_planning import MAX_REVIEW_CLIENTS
    target = primary.target["target_release_id"]
    rows = session.exec(select(ClientFlowDeployment).where(
        ClientFlowDeployment.target_release_id == target,
        ClientFlowDeployment.requested_by_user_id.is_(None),
        ClientFlowDeployment.state == "succeeded",
    ).order_by(ClientFlowDeployment.client_id, ClientFlowDeployment.requested_at,
               ClientFlowDeployment.id).limit(3 * MAX_REVIEW_CLIENTS + 1)).all()
    managed.require(len(rows) <= 3 * MAX_REVIEW_CLIENTS, "Fleet cycle history bound exceeded")
    retained = set(managed.load_registry()["retained_release_ids"])
    seen = set()
    options = []
    for row in rows:
        if row.client_id in seen:
            continue
        seen.add(row.client_id)
        policy = managed.historical_order_policy(session, row)
        install._scope(policy, row.client_id)
        # A non-retained original source remains eligible for ordinary updates,
        # but do not manufacture a different Server rollback exercise.
        if policy.source["target_release_id"] not in retained:
            continue
        state = observe(session, client_id=row.client_id, policy=policy)
        if state == "cycle_complete":
            from service1 import clientflow_machine_local_cycle as local
            candidates = local.reviewed_policies(policy,
                previous_release_id=policy.source["target_release_id"])
            # Match the exact completed Server edge before selecting a local
            # exercise. An alternate retained predecessor is not a local grant.
            # One reviewed local exercise, no automatic alternate after failure.
            managed.require(len(candidates) <= 1, "Ambiguous machine local cycle")
            if candidates:
                local_policy = candidates[0]
                local_state = observe(session, client_id=row.client_id, policy=local_policy)
                if local_state != "history_compatible_baseline" or local.LOCAL_CREATION_ENABLED:
                    return row.client_id, local_policy, local_state
            return row.client_id, policy, state
        options.append((row.client_id, policy, state))
    for item in options:
        if item[2] not in {"rollback_ready", "reinstall_ready", "waiting_installation",
                          "history_compatible_baseline"}:
            return item  # preserve an existing attempt instead of starting another
    return next((item for item in options if item[2] in {"rollback_ready", "reinstall_ready"}), None)


def local_cycle_policy(policy):
    from service1.clientflow_machine_local_cycle import is_reviewed
    return is_reviewed(policy)


class CyclePending(RuntimeError):
    def __init__(self,phase,cause):
        super().__init__("Machine rollback cycle pending")
        self.phase = phase
        self.cause = type(cause).__name__
        # Report only the bounded PostgreSQL code, not SQL, bind values,
        # driver messages, connection strings or credential data.
        from sqlalchemy.exc import DBAPIError
        if isinstance(cause, DBAPIError):
            code = getattr(cause.orig, "sqlstate", None) or getattr(cause.orig, "pgcode", None)
            if isinstance(code, str) and re.fullmatch(r"[0-9A-Z]{5}", code):
                self.cause += ":sqlstate=" + code


def attempt():
    fd = None
    phase = "runtime"
    try:
        managed.require(ROOT == Path("/opt/display") and IS_PRODUCTION
            and engine.dialect.name == "postgresql"
            and os.environ.get("DATABASE_URL") == install.DB_URL
            and re.fullmatch(r"[a-f0-9]{40}", os.environ.get("RENDER_GIT_COMMIT", "")),
            "Verified single-node runtime required")
        phase = "history"
        primary = install.current_install_policy()
        fleet = install.fleet_scope(primary) is not None
        client_id, policy = install.CLIENT_ID, primary
        with Session(engine) as session:
            if fleet:
                selected = select_fleet_cycle(session, primary)
                if selected is None:
                    return "waiting_installation"
                client_id, policy, state = selected
            else:
                state = observe(session)
        if state not in {"rollback_ready","reinstall_ready"}:
            return state
        if not install.REINSTALL_CREATION_ENABLED:
            return state
        phase = "runtime"
        install.require_current_scope(policy)
        phase = "source_ci"
        ci = collect_source_ci(policy.target["source_commit"])
        from scripts.clientflow_qualification_source_ci import matches_source_observation
        managed.require(matches_source_observation(ci, policy.target["source_commit"]),
            "Exact source CI required")
        phase = "store"
        registry = managed.load_registry()
        root = _artifact_root()
        managed.require(root == Path("/var/data/clientflow-release-artifacts/store"), "Unexpected store")
        fd = _open_secure_directory(root)
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        verified = registered_store_observations(inspect_store(root, require_three=True), registry)
        managed.require(verified == {rid:managed.release_record(registry,rid)["snapshot"]
            for rid in registry["retained_release_ids"]}, "Exact retained store required")
        phase = "authority_lock"
        with engine.begin() as conn:
            lock_authority(conn)
            with Session(bind=conn, autoflush=False) as session:
                if fleet:
                    selected = select_fleet_cycle(session, install.current_install_policy())
                    if selected != (client_id, policy, state):
                        return selected[2] if selected is not None else "waiting_installation"
                elif observe(session) != state:
                    return observe(session)
                if state == "rollback_ready":
                    phase = "rollback_admission"
                    context = {"store_fd":fd,"verified_store":verified,"source_ci":ci}
                    if fleet:
                        rollback.create(session, machine_context=context, client_id=client_id, policy=policy)
                    else:
                        rollback.create(session, machine_context=context)
                else:
                    phase = "reinstall_admission"
                    client = session.get(managed.Client, client_id)
                    managed.require(client is not None, "Reinstallation client missing")
                    create_authorized_deployment(session, client_id=client_id,
                        requested_by_user_id=None, **policy.target, allow_downgrade=False,
                        reason=("Automatisk signeret geninstallation efter lokal rollback"
                            if local_cycle_policy(policy) else
                            "Automatisk signeret geninstallation efter Server rollback"),
                        managed_authority=install.REINSTALL_AUTHORITY,
                        managed_expected_source_version=policy.source["target_version"],
                        managed_expected_organization_id=client.organization_id,
                        machine_context={"store_fd":fd,"verified_store":verified,"source_ci":ci})
                session.flush()
            phase = "commit"
        # Independent transaction: no retry of an already committed operation.
        phase = "durable_receipt"
        with Session(engine) as session:
            return observe(session, client_id=client_id, policy=policy) if fleet else observe(session)
    except Exception as exc:
        raise CyclePending(phase,exc) from exc
    finally:
        if fd is not None:
            os.close(fd)


def main():
    if sys.argv[1:] != ["--attempt-runtime"]:
        return 2
    try:
        state = attempt()
        managed.require(state in STATES, "Unexpected coordinator state")
        print(json.dumps({"state":state},sort_keys=True))
        return 0
    except CyclePending as exc:
        print("MACHINE_ROLLBACK_CYCLE=WAIT:" + exc.phase + ":" + exc.cause,file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
