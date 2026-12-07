"""Server-owned first installation of an exact closed general release.

No API, no user impersonation, no fault injection, no promotion. The immutable
machine order is recognized independently of the current policy for reporting
and historical installation evidence. A failed attempt is not silently retried.
"""
from __future__ import annotations

from datetime import datetime, timezone
import os
import uuid

from sqlmodel import select

from . import clientflow_managed_rollout as managed
from .clientflow_rotation_planning import fingerprint
from .clientflow_update_models import ClientFlowDeployment, ClientFlowUpdateCredential

# A failed enabling deployment must be able to fall back to a server that
# already understands machine-owned orders, including their recovery reports.
# The exact history-compatible predecessor 3fcad5db7df4fb7bb1601943f168e9ef11ce2cfa
# was verified LIVE on Render, including the actual history-compatible
# coordinator receipt at 2026-12-04T17:31:20Z. New orders may now be created
# under the same exact closed scope. Do not gate existing order recovery on this flag.
MACHINE_INSTALL_EXECUTION_ENABLED = True
# 1257 history is understood even while new correction orders are disabled.
CORRECTION_INSTALL_EXECUTION_ENABLED = True
AUTHORITY = "machine_general_release_install_v1"
REINSTALL_AUTHORITY = "machine_general_release_reinstall_v1"
# The history-compatible signed protocol predecessor was verified live:
# c24e54a4ec2645ffb614c3a14101c9c7699ceb4a, 2026-12-04T19:30:38Z.
REINSTALL_CREATION_ENABLED = True
ORDER_FIELD = "machine_installation"
PROOF_ENV = "DISPLAY_RUNTIME_MACHINE_INSTALL_RETIREMENT_PROOF"
DB_URL = "postgresql:///display?host=/run/display-postgres"
# The first real installation is scoped to the sole designated physical test
# client and the exact completed rotation. Historical scope is immutable.
CLIENT_ID = 3
SOURCE_ID = "clientflow-1.4.5-seq-1255"
TARGET_ID = "clientflow-1.4.6-seq-1256"
REVISION = 6
PLAN = "c9bec64661df14cc3ec43efba2e81b475f78e066b8036a1168c7107f7ac06622"
REGISTRY = "541392831becfc15c55d4d68abdb9c8872a1ad8b5ae835dd443c8e7232985f72"
PREACTIVATION = frozenset({"authorized", "downloading", "verified", "staged"})
OBSERVED_STATES = PREACTIVATION | frozenset({
    "activating", "health_check", "rolling_back", "succeeded", "failed",
    "cancelled", "rolled_back", "recovery_failed",
})


def runtime_ready():
    # The root entrypoint always clears any inherited value, then exports
    # only the proof of its own successful durable retirement verification.
    return os.environ.get(PROOF_ENV) == PLAN and os.environ.get("DATABASE_URL") == DB_URL


def _uuid(value):
    try:
        return isinstance(value, str) and str(uuid.UUID(value)) == value
    except (ValueError, TypeError, AttributeError):
        return False


def _positive(value):
    return type(value) is int and value > 0


def fleet_scope(policy, client_id=CLIENT_ID):
    # Historical orders retain their exact original path and fingerprint.
    if policy.target["target_release_id"] in (TARGET_ID, "clientflow-1.4.7-seq-1257"):
        return None
    from .clientflow_fleet_machine_scope import scope_for
    return scope_for(policy, client_id)


def _scope(policy, client_id):
    general = fleet_scope(policy, client_id)
    if general is not None:
        return general
    managed.require(type(client_id) is int and client_id == CLIENT_ID,
        "Machine installation client differs")
    if (policy.source["target_release_id"], policy.target["target_release_id"], policy.revision) == (
            SOURCE_ID, TARGET_ID, REVISION):
        return {"source": SOURCE_ID, "target": TARGET_ID, "stable": SOURCE_ID,
                "revision": REVISION, "registry": REGISTRY, "plan": PLAN, "correction": False}
    managed.require(policy.target["target_release_id"] == "clientflow-1.4.7-seq-1257",
        "Machine installation scope differs")
    from scripts import clientflow_closed_correction_startup as correction
    from .clientflow_managed_release_registry import release_record
    _, review, plan = correction.reviewed_scope()
    managed.require(policy.source == review["engineering_source"]
        and policy.target == review["incoming"]
        and policy.release == release_record(review["registry_draft"],
            review["incoming"]["target_release_id"])["release"]
        and policy.revision == review["proposed_control"]["revision"],
        "Machine installation scope differs")
    return {"source": policy.source["target_release_id"], "target": policy.target["target_release_id"],
            "stable": review["current_control"]["stable_release_id"], "revision": policy.revision,
            "registry": correction.NEW, "plan": fingerprint(plan), "correction": True}


def current_install_policy(source_version=None):
    primary = managed.current_policy()
    if primary.target["target_release_id"] == "clientflow-1.4.7-seq-1257":
        return managed.policy_for_source("1.4.6", primary)
    if source_version is not None and fleet_scope(primary) is not None:
        return managed.policy_for_source(source_version, primary)
    return primary


def policy_for_order(policy):
    if fleet_scope(policy) is not None:
        return current_install_policy(policy.source["target_version"])
    return current_install_policy()


def execution_enabled(policy):
    scope = _scope(policy, CLIENT_ID)
    if scope.get("fleet"):
        return True  # exact reviewed registry + root receipt still required below
    return CORRECTION_INSTALL_EXECUTION_ENABLED if scope["correction"] else MACHINE_INSTALL_EXECUTION_ENABLED


def require_current_scope(policy):
    scope = _scope(policy, CLIENT_ID)
    if scope.get("fleet"):
        from .clientflow_fleet_machine_scope import PROOF_ENV as FLEET_PROOF_ENV
        ready = (os.environ.get(FLEET_PROOF_ENV) == scope["registry"]
            and os.environ.get("DATABASE_URL") == DB_URL
            and policy in managed.active_policies())
    elif scope["correction"]:
        from scripts import clientflow_closed_correction_startup as correction
        ready = (correction.CORRECTION_EXECUTION_ENABLED is True
            and os.environ.get(correction.PROOF_ENV) == scope["registry"]
            and os.environ.get("DATABASE_URL") == DB_URL)
    else:
        ready = runtime_ready()
    managed.require(ready and policy.enabled is False
        and fingerprint(managed.load_registry()) == scope["registry"],
        "Exact closed runtime retirement proof required")


def validate_binding(binding, deployment, policy, *, reinstall_binding=None):
    from . import clientflow_machine_recovery_retry as recovery
    from . import clientflow_machine_recovery_exercise as exercise
    scope = _scope(policy, deployment.client_id)
    retry = isinstance(binding, dict) and recovery.FIELD in binding
    exercise_order = isinstance(binding, dict) and exercise.FIELD in binding
    managed.require(deployment.requested_by_user_id is None
        and isinstance(binding, dict) and set(binding) == ({
            "authority", "registry_sha256", "rotation_plan_sha256", "client_id",
            "organization_id", "credential_id", "survey_id", "source_commit",
            "ci_run_id", "ci_run_attempt"} | ({recovery.FIELD} if retry else set())
            | ({exercise.FIELD} if exercise_order else set()))
        and binding["authority"] == (AUTHORITY if reinstall_binding is None else REINSTALL_AUTHORITY)
        and binding["registry_sha256"] == scope["registry"] and binding["rotation_plan_sha256"] == scope["plan"]
        and type(binding["client_id"]) is int and binding["client_id"] == deployment.client_id
        and (binding["organization_id"] is None or _positive(binding["organization_id"]))
        and _uuid(binding["credential_id"]) and _uuid(binding["survey_id"])
        and binding["source_commit"] == policy.target["source_commit"]
        and _positive(binding["ci_run_id"]) and _positive(binding["ci_run_attempt"]),
        "Invalid immutable machine installation binding")
    if exercise_order:
        managed.require(not retry and reinstall_binding is None and scope.get("fleet") is True,
                        "Recovery exercise must be the original fleet machine order")
        exercise.validate_binding(binding[exercise.FIELD], deployment, policy)
    if retry:
        managed.require(reinstall_binding is None, "Recovery retry is not selected rollback reinstallation")
        recovery.validate(binding[recovery.FIELD], deployment, policy, fleet=scope.get("fleet") is True)
    if reinstall_binding is not None:
        from . import clientflow_forward_reinstall as reinstall
        exact = reinstall.validate_order_binding(reinstall_binding, policy)
        if scope["correction"]:
            if scope.get("fleet"):
                from .clientflow_fleet_review_chain import reviewed_chain
                review = next(entry["review"] for entry in reviewed_chain()
                              if entry["review"]["draft_registry_fingerprint"] == scope["registry"])
            else:
                from scripts import clientflow_closed_correction_startup as correction
                _, review, _ = correction.reviewed_scope()
            reference = next(row for row in review["archive_reference_draft"]
                             if row["snapshot"] == policy.target)
            managed.require(exact["manifest_sha256"] == reference["manifest_sha256"]
                and exact["source_tree_sha256"] == reference["source_tree_sha256"],
                "Corrected reinstall archive identity differs")
        managed.require(exact["update_credential_id"] == binding["credential_id"]
            and exact["original_deployment_id"] != deployment.id,
            "Machine reinstallation binding differs")
    return binding


def existing_attempt(session, *, target_id=TARGET_ID, client_id=CLIENT_ID):
    # No automatic repeat, even if a failed attempt left a higher local floor.
    return session.exec(select(ClientFlowDeployment.id).where(
        ClientFlowDeployment.client_id == client_id,
        ClientFlowDeployment.target_release_id == target_id).limit(1)).first()


def attempt_rows(session, *, target_id=TARGET_ID, client_id=CLIENT_ID):
    """Raw bounded journal, including the original failed exercise."""
    return session.exec(select(ClientFlowDeployment).where(
        ClientFlowDeployment.client_id == client_id,
        ClientFlowDeployment.target_release_id == target_id
    ).order_by(ClientFlowDeployment.requested_at.asc(),
               ClientFlowDeployment.id.asc()).limit(5)).all()


def installation_rows(session, *, target_id=TARGET_ID, client_id=CLIENT_ID):
    from . import clientflow_machine_recovery_retry as recovery
    return recovery.cycle_rows(session, attempt_rows(session, target_id=target_id, client_id=client_id))


def observe_existing_attempt(session, *, target_id=TARGET_ID, client_id=CLIENT_ID):
    """Report durable history, distinguishing one exact reinstall from retries."""
    from . import clientflow_forward_reinstall as reinstall
    if client_id == CLIENT_ID:
        rows = installation_rows(session) if target_id == TARGET_ID else installation_rows(session, target_id=target_id)
    else:
        rows = installation_rows(session, target_id=target_id, client_id=client_id)
    if not rows:
        return None
    if len(rows) > 3 or any(row.requested_by_user_id is not None for row in rows):
        return {"state": "previous_attempt"}
    first = rows[0]
    original = bound_order(session, first)
    managed.require(original["authority"] == AUTHORITY, "Original machine installation missing")
    row = rows[-1]
    if len(rows) == 3:
        from . import clientflow_machine_local_cycle as local
        from . import clientflow_managed_rollback_preparation as prep
        from . import clientflow_managed_rollback_closure as closure
        policy = managed.historical_order_policy(session, row)
        anchor = rows[1]
        previous = local.require_server_anchor(session, anchor, policy, rows=rows)
        binding = bound_order(session, row)
        exact = reinstall.order_binding(session, row, policy)
        managed.require(binding["authority"] == REINSTALL_AUTHORITY and exact is not None
            and exact["original_deployment_id"] == anchor.id
            and binding["credential_id"] == previous["credential_id"]
            and binding["organization_id"] == previous["organization_id"],
            "Machine local reinstallation history differs")
        op, body = prep._get(session, client_id, exact["rollback_operation_id"])
        marker = closure._closed_marker(session, op, body)
        from .clientflow_local_retention_review import digest
        from . import clientflow_managed_rollback_delivery as delivery
        result = delivery._result(session, op, body)
        managed.require(op.deployment_id == anchor.id
            and op.credential_id == previous["credential_id"] == exact["update_credential_id"]
            and body["request"]["organization_id"] == previous["organization_id"]
            and body["request"]["installation_source"] == "local"
            and body["request"]["target"] == policy.source and body["request"]["source"] == policy.target
            and marker is not None and digest(marker.payload) == exact["rollback_closure_sha256"]
            and result is not None and result.payload["result"]["receipt"]["outcome"] == "succeeded"
            and marker.payload["installation"] == {"snapshot": policy.source,
                "highest_release_sequence": policy.target["target_release_sequence"],
                "previous_release_id": policy.target["target_release_id"]}
            and anchor.completed_at <= op.received_at <= marker.received_at <= row.requested_at,
            "Machine local reinstallation closure differs")
    elif len(rows) == 2:
        binding = bound_order(session, row)
        exact = reinstall.order_binding(session, row)
        managed.require(first.state == "succeeded" and first.completed_at is not None
            and binding["authority"] == REINSTALL_AUTHORITY and exact is not None
            and exact["original_deployment_id"] == first.id
            and binding["credential_id"] == original["credential_id"]
            and binding["organization_id"] == original["organization_id"],
            "Machine reinstallation history differs")
        managed.require_success_evidence(session, first, managed.historical_order_policy(session, first))
    managed.require(_uuid(row.id) and row.state in OBSERVED_STATES,
        "Machine installation state differs")
    if row.state in {"succeeded", "rolled_back"}:
        policy = managed.historical_order_policy(session, row)
        if row.state == "succeeded":
            managed.require_success_evidence(session, row, policy)
            if len(rows) >= 2:
                reinstall.require_issued(session, row, bound_order(session, row)["credential_id"])
        else:
            managed.require_restored_source(session, row, policy)
    return {"state": "already_attempted", "deployment_id": row.id,
            "deployment_state": row.state}


def require_creation(session, *, snapshot, client_id, requested_by_user_id,
                     allow_downgrade, expected_source_version,
                     expected_organization_id, machine_context):
    """Only invoked by the internal runtime coordinator under authority locks."""
    from .clientflow_release_artifacts import _artifact_root
    from .clientflow_managed_release_registry import release_record
    from .clientflow_rotation_inventory import (
        latest_survey_id, collect_authenticated_surveys, collect_authenticated_survey_reports,
    )
    from . import clientflow_machine_recovery_retry as recovery
    from scripts.audit_clientflow_managed_retention import collect_database
    from scripts.clientflow_qualification_source_ci import matches_source_observation

    policy = current_install_policy()
    if fleet_scope(policy, client_id) is not None:
        policy = current_install_policy(expected_source_version)
    managed.require(execution_enabled(policy) is True,
        "Machine order creation awaits live history-compatible backend")
    require_current_scope(policy)
    scope = _scope(policy, client_id)
    managed.require(requested_by_user_id is None and allow_downgrade is False
        and expected_source_version == policy.source["target_version"],
        "Machine installation cannot impersonate a human or downgrade")
    managed.require_snapshot(policy, snapshot)
    registry = managed.load_registry()
    fields = {"store_fd", "verified_store", "source_ci"}
    managed.require(isinstance(machine_context, dict)
        and set(machine_context) in (fields, fields | {"recovery_retry_id"}),
        "Internal machine context required")
    retry_id = machine_context.get("recovery_retry_id")
    retry = "recovery_retry_id" in machine_context
    managed.require(not retry or (scope.get("fleet") is True and _uuid(retry_id)),
                    "Exact fleet recovery retry required")
    root = _artifact_root()
    fd = machine_context["store_fd"]
    managed.require(type(fd) is int and fd >= 0, "Invalid verified store handle")
    original, current = os.fstat(fd), root.stat(follow_symlinks=False)
    managed.require((original.st_dev, original.st_ino) == (current.st_dev, current.st_ino)
        and machine_context["verified_store"] == {
            rid: release_record(registry, rid)["snapshot"] for rid in registry["retained_release_ids"]},
        "Exact retained store observation differs")
    ci = machine_context["source_ci"]
    managed.require(matches_source_observation(ci, policy.target["source_commit"]),
        "Exact original release CI required")
    managed.lock_system_client(session, client_id)
    managed.require_control_binding(session, policy, lock=True)
    managed.require_managed_interlocks()
    managed.require(os.environ.get("CLIENTFLOW_QUALIFICATION_ENABLED", "0") == "0",
        "Historical fault injection authority must remain closed")
    now = datetime.now(timezone.utc)
    managed.require_quiescent_release_authority(session, now=now)
    previous = (existing_attempt(session, target_id=scope["target"], client_id=client_id)
        if scope.get("fleet") else existing_attempt(session, target_id=scope["target"])
        if scope["correction"] else existing_attempt(session))
    failed = None
    original_order = None
    retry_binding = None
    exercise_binding = None
    if retry:
        failed = recovery.eligible_parent(session, attempt_rows(
            session, target_id=scope["target"], client_id=client_id), policy)
        managed.require(failed is not None and failed.id == retry_id,
                        "Exact completed armed recovery required for retry")
        retry_binding, original_order = recovery.parent_evidence(session, failed, policy)
    else:
        managed.require(previous is None, "Machine installation already attempted")
        if scope.get("fleet") is True:
            from . import clientflow_machine_recovery_exercise as exercise
            exercise_binding = exercise.available_binding(session, policy, client_id)
            managed.require(exercise_binding is not None,
                "No reviewed release qualification exercise; ordinary updates require an operator order")
    client = managed.require_client(session, client_id, policy)
    managed.require(client.organization_id == expected_organization_id,
        "Machine installation organization changed")
    managed.require(managed.require_source_evidence(session, client, policy) is None,
        "First installation cannot consume a reinstall grant")
    database = collect_database(session, registry, now=now)
    managed.require(database["database_snapshot_complete"] is True and not database["blockers"]
        and database["stable_release_id"] == scope["stable"] and database["control_revision"] == scope["revision"]
        and (scope.get("fleet") or set(database["clients"]) == {CLIENT_ID})
        and database["clients"].get(client_id) == {
            "release_id": scope["source"], "evidence": "durable_installation", "online": True},
        "Exact live test client inventory required")
    survey_id = latest_survey_id(session, source_registry_fingerprint=scope["registry"])
    if retry:
        from .clientflow_rollback_archive_reference import load_reference
        survey, reports = collect_authenticated_survey_reports(session, registry, database,
            survey_id=survey_id, source_registry_fingerprint=scope["registry"], now=now)
        references = {row["snapshot"]["target_release_id"]: row
                      for row in load_reference(registry)["verified"]}
        recovery.require_idle_inventory(reports[client_id], survey,
            failed=failed, policy=policy, references=references)
        managed.require(survey_id != original_order["survey_id"],
                        "Recovery retry cannot reuse the original survey")
    else:
        survey = collect_authenticated_surveys(session, registry, database, survey_id=survey_id,
            source_registry_fingerprint=scope["registry"], now=now)
        managed.require(survey["installed"].get(client_id) == scope["source"]
            and survey["installed_high_water"].get(client_id) == policy.source["target_release_sequence"]
            and (scope.get("fleet") or (set(survey["installed"]) == {CLIENT_ID}
                and set(survey["installed_high_water"]) == {CLIENT_ID})),
            "First installation source or high-water differs")
    credentials = session.exec(select(ClientFlowUpdateCredential.id).where(
        ClientFlowUpdateCredential.client_id == client_id,
        ClientFlowUpdateCredential.revoked_at.is_(None)).limit(2)).all()
    managed.require(len(credentials) == 1, "Unique active Update identity required")
    binding = {"authority": AUTHORITY, "registry_sha256": scope["registry"], "rotation_plan_sha256": scope["plan"],
        "client_id": client_id, "organization_id": client.organization_id,
        "credential_id": credentials[0], "survey_id": survey_id,
        "source_commit": policy.target["source_commit"],
        "ci_run_id": ci["run_id"], "ci_run_attempt": ci["run_attempt"]}
    if retry:
        managed.require(original_order["credential_id"] == credentials[0]
            and original_order["organization_id"] == client.organization_id
            and original_order["registry_sha256"] == scope["registry"]
            and original_order["rotation_plan_sha256"] == scope["plan"],
            "Recovery retry cannot change credential, organization or reviewed scope")
        binding[recovery.FIELD] = retry_binding
    elif scope.get("fleet") is True:
        from . import clientflow_machine_recovery_exercise as exercise
        managed.require(exercise_binding is not None, "Reviewed qualification exercise missing")
        binding[exercise.FIELD] = exercise_binding
    return {**managed.authorization_payload(policy), ORDER_FIELD: binding}


def require_reinstall_creation(session, *, snapshot, client_id, requested_by_user_id,
                              allow_downgrade, expected_source_version,
                              expected_organization_id, machine_context):
    """One exact equal-high-water reinstall, anchored to the closed machine rollback."""
    from . import clientflow_forward_reinstall as reinstall
    from . import clientflow_machine_rollback as rollback
    from . import clientflow_managed_rollback_preparation as prep
    from .clientflow_release_artifacts import _artifact_root
    from .clientflow_managed_release_registry import release_record
    from .clientflow_rotation_inventory import latest_survey_id, collect_authenticated_surveys
    from scripts.audit_clientflow_managed_retention import collect_database
    from scripts.clientflow_qualification_source_ci import matches_source_observation

    managed.require(REINSTALL_CREATION_ENABLED is True, "Machine reinstall creation awaits compatible runtime")
    policy = current_install_policy()
    if fleet_scope(policy, client_id) is not None:
        policy = current_install_policy(expected_source_version)
    require_current_scope(policy)
    scope = _scope(policy, client_id)
    managed.require(execution_enabled(policy), "Machine reinstall creation awaits compatible runtime")
    reinstall.require_released(machine_scope=True)
    managed.require(requested_by_user_id is None and allow_downgrade is False
        and expected_source_version == policy.source["target_version"],
        "Machine reinstall cannot impersonate a human or downgrade")
    managed.require_snapshot(policy, snapshot)
    registry = managed.load_registry()
    managed.require(isinstance(machine_context, dict) and set(machine_context) == {
        "store_fd", "verified_store", "source_ci"}, "Internal machine context required")
    root = _artifact_root()
    fd = machine_context["store_fd"]
    managed.require(type(fd) is int and fd >= 0, "Invalid verified store handle")
    original, current = os.fstat(fd), root.stat(follow_symlinks=False)
    managed.require((original.st_dev, original.st_ino) == (current.st_dev, current.st_ino)
        and machine_context["verified_store"] == {
            rid: release_record(registry, rid)["snapshot"] for rid in registry["retained_release_ids"]},
        "Exact retained store observation differs")
    ci = machine_context["source_ci"]
    managed.require(matches_source_observation(ci, policy.target["source_commit"]),
        "Exact original release CI required")
    managed.lock_system_client(session, client_id)
    managed.require_control_binding(session, policy, lock=True)
    managed.require_managed_interlocks()
    managed.require(os.environ.get("CLIENTFLOW_QUALIFICATION_ENABLED", "0") == "0",
        "Historical fault injection authority must remain closed")
    now = datetime.now(timezone.utc)
    managed.require_quiescent_release_authority(session, now=now)
    rows = (installation_rows(session, target_id=scope["target"], client_id=client_id)
        if scope.get("fleet") else installation_rows(session, target_id=scope["target"])
        if scope["correction"] else installation_rows(session))
    from . import clientflow_machine_local_cycle as local
    local_phase = local.is_reviewed(policy)
    if local_phase:
        # A previously authorized and successfully closed downgrade must be
        # able to return even when NEW local rollback creation is disabled.
        managed.require(len(rows) == 2,
                        "Local machine reinstallation already attempted")
        first = rows[1]
        original_order = local.require_server_anchor(session, first, policy, rows=rows)
    else:
        managed.require(len(rows) == 1 and rows[0].state == "succeeded"
            and rows[0].completed_at is not None, "Exactly one original machine installation required")
        first = rows[0]
        original_order = bound_order(session, first)
        managed.require(original_order["authority"] == AUTHORITY, "Original machine installation differs")
    client = managed.require_client(session, client_id, policy)
    managed.require(client.organization_id == expected_organization_id == original_order["organization_id"],
        "Machine reinstall organization changed")
    exact = reinstall.review_order(session, client, first, policy)
    rollback_row, body = prep._get(session, client_id, exact["rollback_operation_id"])
    doc = body["request"]
    rollback.validate_document(doc)
    managed.require(rollback_row.deployment_id == first.id == exact["original_deployment_id"]
        and doc["installation_source"] == ("local" if local_phase else "server")
        and doc["credential_id"] == original_order["credential_id"] == exact["update_credential_id"],
        "Exact original machine rollback identity required")
    database = collect_database(session, registry, now=now)
    managed.require(database["database_snapshot_complete"] is True and not database["blockers"]
        and database["stable_release_id"] == scope["stable"] and database["control_revision"] == scope["revision"]
        and (scope.get("fleet") or set(database["clients"]) == {CLIENT_ID})
        and database["clients"].get(client_id) == {
            "release_id": scope["source"], "evidence": "durable_installation", "online": True},
        "Exact restored test client inventory required")
    survey_id = latest_survey_id(session, source_registry_fingerprint=scope["registry"])
    survey = collect_authenticated_surveys(session, registry, database, survey_id=survey_id,
        source_registry_fingerprint=scope["registry"], now=now)
    managed.require(survey["installed"].get(client_id) == scope["source"]
        and survey["installed_high_water"].get(client_id) == policy.target["target_release_sequence"]
        and (scope.get("fleet") or (set(survey["installed"]) == {CLIENT_ID}
            and set(survey["installed_high_water"]) == {CLIENT_ID})),
        "Reinstall source or preserved high-water differs")
    from .clientflow_machine_recovery_retry import FIELD as RECOVERY_RETRY_FIELD
    from .clientflow_machine_recovery_exercise import FIELD as RECOVERY_EXERCISE_FIELD
    binding = {**{k: v for k, v in original_order.items()
                  if k not in {RECOVERY_RETRY_FIELD, RECOVERY_EXERCISE_FIELD}},
        "authority": REINSTALL_AUTHORITY, "survey_id": survey_id,
        "ci_run_id": ci["run_id"], "ci_run_attempt": ci["run_attempt"]}
    return {**managed.authorization_payload(policy), ORDER_FIELD: binding,
            reinstall.ORDER_FIELD: exact}


def bound_order(session, deployment):
    """Historical validation is independent of the runtime retirement gate."""
    policy = managed.historical_order_policy(session, deployment)
    rows = managed._events(session, deployment.id, "managed_forward_authorized")
    from . import clientflow_forward_reinstall as reinstall
    binding = validate_binding(rows[0].payload.get(ORDER_FIELD), deployment, policy,
        reinstall_binding=rows[0].payload.get(reinstall.ORDER_FIELD))
    from . import clientflow_machine_recovery_retry as recovery
    if recovery.FIELD in binding:
        recovery.require_parent(session, deployment, policy, binding)
    return binding


def require_bound_credential(session, deployment, credential_id):
    binding = bound_order(session, deployment)
    managed.require(binding["credential_id"] == credential_id,
        "Machine installation Update identity changed")


def require_access(session, deployment):
    policy = managed.historical_order_policy(session, deployment)
    binding = bound_order(session, deployment)
    current = policy_for_order(policy)
    require_current_scope(current)
    from . import clientflow_forward_reinstall as reinstall
    exact = reinstall.order_binding(session, deployment, policy)
    allowed_states = PREACTIVATION if exact is None else PREACTIVATION | {"activating"}
    managed.require(policy == current
        and deployment.completed_at is None and deployment.state in allowed_states,
        "Machine installation is not an active authorized installation")
    managed.require_control_binding(session, policy)
    managed.require_managed_interlocks()
    from . import clientflow_machine_recovery_exercise as exercise
    if exercise.FIELD in binding:
        from . import clientflow_qualification_authority as qualification
        managed.require(qualification.marker(session, deployment) == policy,
                        "Machine recovery exercise marker missing")
        qualification.require_access(session, deployment, policy)
    managed.require_slot(session, deployment)
    managed.require_scope_binding(session, deployment)
    client = session.get(managed.Client, deployment.client_id)
    managed.require(client.organization_id == binding["organization_id"],
        "Machine installation organization changed")
    credential = session.get(ClientFlowUpdateCredential, binding["credential_id"])
    managed.require(credential is not None and credential.client_id == deployment.client_id
        and credential.revoked_at is None, "Machine installation credential revoked")
    evidence = managed.require_source_evidence(session, client, policy,
        exclude_deployment_id=deployment.id)
    if exact is None:
        managed.require(evidence is None, "Machine installation source changed")
    else:
        reinstall.require_bound_source(session, deployment, policy, client=client,
            credential_id=binding["credential_id"], evidence=evidence)
    managed.require(os.environ.get("CLIENTFLOW_QUALIFICATION_ENABLED", "0") == "0",
        "Historical fault injection authority must remain closed")


def visible_to_updater(session, deployment, credential_id):
    require_bound_credential(session, deployment, credential_id)
    if deployment.completed_at is not None:
        return False
    if deployment.state in PREACTIVATION:
        from . import clientflow_machine_recovery_exercise as exercise
        from . import clientflow_qualification_authority as qualification
        binding = bound_order(session, deployment)
        if exercise.FIELD in binding:
            policy = qualification.marker(session, deployment)
            managed.require(policy is not None, "Machine recovery exercise marker missing")
            if not qualification.armed(session, deployment, policy):
                return False
        require_access(session, deployment)
    # Once activating, recovery and reporting must not depend on a live
    # readiness flag, a fresh survey, CI availability or the current policy.
    return True
