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
AUTHORITY = "machine_general_release_install_v1"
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


def _scope(policy, client_id):
    managed.require(type(client_id) is int and client_id == CLIENT_ID
        and policy.source["target_release_id"] == SOURCE_ID
        and policy.target["target_release_id"] == TARGET_ID
        and policy.revision == REVISION,
        "Machine installation scope differs")


def require_current_scope(policy):
    _scope(policy, CLIENT_ID)
    managed.require(runtime_ready() and policy.enabled is False
        and fingerprint(managed.load_registry()) == REGISTRY,
        "Exact closed runtime retirement proof required")


def validate_binding(binding, deployment, policy):
    _scope(policy, deployment.client_id)
    managed.require(deployment.requested_by_user_id is None
        and isinstance(binding, dict) and set(binding) == {
            "authority", "registry_sha256", "rotation_plan_sha256", "client_id",
            "organization_id", "credential_id", "survey_id", "source_commit",
            "ci_run_id", "ci_run_attempt"}
        and binding["authority"] == AUTHORITY
        and binding["registry_sha256"] == REGISTRY and binding["rotation_plan_sha256"] == PLAN
        and type(binding["client_id"]) is int and binding["client_id"] == deployment.client_id
        and (binding["organization_id"] is None or _positive(binding["organization_id"]))
        and _uuid(binding["credential_id"]) and _uuid(binding["survey_id"])
        and binding["source_commit"] == policy.target["source_commit"]
        and _positive(binding["ci_run_id"]) and _positive(binding["ci_run_attempt"]),
        "Invalid immutable machine installation binding")
    return binding


def existing_attempt(session):
    # No automatic repeat, even if a failed attempt left a higher local floor.
    return session.exec(select(ClientFlowDeployment.id).where(
        ClientFlowDeployment.client_id == CLIENT_ID,
        ClientFlowDeployment.target_release_id == TARGET_ID).limit(1)).first()


def observe_existing_attempt(session):
    """Report the actual durable result, not a new order or functional PASS."""
    rows = session.exec(select(ClientFlowDeployment).where(
        ClientFlowDeployment.client_id == CLIENT_ID,
        ClientFlowDeployment.target_release_id == TARGET_ID
    ).order_by(ClientFlowDeployment.requested_at.desc(),
               ClientFlowDeployment.id.desc()).limit(2)).all()
    if not rows:
        return None
    if len(rows) != 1 or rows[0].requested_by_user_id is not None:
        return {"state": "previous_attempt"}
    row = rows[0]
    bound_order(session, row)
    managed.require(_uuid(row.id) and row.state in OBSERVED_STATES,
        "Machine installation state differs")
    if row.state in {"succeeded", "rolled_back"}:
        policy = managed.historical_order_policy(session, row)
        if row.state == "succeeded":
            managed.require_success_evidence(session, row, policy)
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
    from .clientflow_rotation_inventory import latest_survey_id, collect_authenticated_surveys
    from scripts.audit_clientflow_managed_retention import collect_database
    from scripts.clientflow_qualification_source_ci import matches_source_observation

    managed.require(MACHINE_INSTALL_EXECUTION_ENABLED is True,
        "Machine order creation awaits live history-compatible backend")
    policy = managed.current_policy()
    require_current_scope(policy)
    _scope(policy, client_id)
    managed.require(requested_by_user_id is None and allow_downgrade is False
        and expected_source_version == policy.source["target_version"],
        "Machine installation cannot impersonate a human or downgrade")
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
    managed.require(existing_attempt(session) is None, "Machine installation already attempted")
    client = managed.require_client(session, client_id, policy)
    managed.require(client.organization_id == expected_organization_id,
        "Machine installation organization changed")
    managed.require(managed.require_source_evidence(session, client, policy) is None,
        "First installation cannot consume a reinstall grant")
    database = collect_database(session, registry, now=now)
    managed.require(database["database_snapshot_complete"] is True and not database["blockers"]
        and database["stable_release_id"] == SOURCE_ID and database["control_revision"] == REVISION
        and set(database["clients"]) == {CLIENT_ID}
        and database["clients"][CLIENT_ID] == {
            "release_id": SOURCE_ID, "evidence": "durable_installation", "online": True},
        "Exact live test client inventory required")
    survey_id = latest_survey_id(session, source_registry_fingerprint=REGISTRY)
    survey = collect_authenticated_surveys(session, registry, database, survey_id=survey_id,
        source_registry_fingerprint=REGISTRY, now=now)
    managed.require(survey["installed"] == {CLIENT_ID: SOURCE_ID}
        and survey["installed_high_water"] == {CLIENT_ID: policy.source["target_release_sequence"]},
        "First installation source or high-water differs")
    credentials = session.exec(select(ClientFlowUpdateCredential.id).where(
        ClientFlowUpdateCredential.client_id == client_id,
        ClientFlowUpdateCredential.revoked_at.is_(None)).limit(2)).all()
    managed.require(len(credentials) == 1, "Unique active Update identity required")
    binding = {"authority": AUTHORITY, "registry_sha256": REGISTRY, "rotation_plan_sha256": PLAN,
        "client_id": client_id, "organization_id": client.organization_id,
        "credential_id": credentials[0], "survey_id": survey_id,
        "source_commit": policy.target["source_commit"],
        "ci_run_id": ci["run_id"], "ci_run_attempt": ci["run_attempt"]}
    return {**managed.authorization_payload(policy), ORDER_FIELD: binding}


def bound_order(session, deployment):
    """Historical validation is independent of the runtime retirement gate."""
    policy = managed.historical_order_policy(session, deployment)
    rows = managed._events(session, deployment.id, "managed_forward_authorized")
    return validate_binding(rows[0].payload.get(ORDER_FIELD), deployment, policy)


def require_bound_credential(session, deployment, credential_id):
    binding = bound_order(session, deployment)
    managed.require(binding["credential_id"] == credential_id,
        "Machine installation Update identity changed")


def require_access(session, deployment):
    policy = managed.historical_order_policy(session, deployment)
    binding = bound_order(session, deployment)
    require_current_scope(managed.current_policy())
    managed.require(policy == managed.current_policy()
        and deployment.completed_at is None and deployment.state in PREACTIVATION,
        "Machine installation is not an active first installation")
    managed.require_control_binding(session, policy)
    managed.require_managed_interlocks()
    managed.require_slot(session, deployment)
    managed.require_scope_binding(session, deployment)
    client = session.get(managed.Client, deployment.client_id)
    managed.require(client.organization_id == binding["organization_id"],
        "Machine installation organization changed")
    credential = session.get(ClientFlowUpdateCredential, binding["credential_id"])
    managed.require(credential is not None and credential.client_id == deployment.client_id
        and credential.revoked_at is None, "Machine installation credential revoked")
    managed.require(managed.require_source_evidence(session, client, policy,
        exclude_deployment_id=deployment.id) is None, "Machine installation source changed")
    managed.require(os.environ.get("CLIENTFLOW_QUALIFICATION_ENABLED", "0") == "0",
        "Historical fault injection authority must remain closed")


def visible_to_updater(session, deployment, credential_id):
    require_bound_credential(session, deployment, credential_id)
    if deployment.completed_at is not None:
        return False
    if deployment.state in PREACTIVATION:
        require_access(session, deployment)
    # Once activating, recovery and reporting must not depend on a live
    # readiness flag, a fresh survey, CI availability or the current policy.
    return True
