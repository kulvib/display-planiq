"""Separate, exact server-owned rollback authority for the qualification client.

No human reauthentication bypass, generic machine endpoint or new key. The
existing selected-v2 protocol carries a machine binding and null actor.
History is validated even when new execution is closed. No new rollback
may start until the exact reinstallation path is released and reviewed.
"""
from datetime import datetime, timezone
import re
import uuid

from sqlmodel import select
from clientflow_release_format.rollback_permit import reason_hash

from . import clientflow_machine_install as install
from . import clientflow_managed_rollout as managed
from . import clientflow_managed_rollback_preparation as prep
from .clientflow_local_retention_review import digest
from .clientflow_update_models import ClientFlowDeployment, ClientFlowDeploymentEvent

AUTHORITY = "machine_general_release_rollback_v1"
FIELD = "machine_rollback"
REASON = "Automatisk kvalifikation af Server rollback og geninstallation"
# History-compatible baseline: no new operations until runtime, exact pair
# and machine reinstallation admission have been independently verified.
CREATION_ENABLED = False
# Distinct capability: do not activate any ordinary human rollback flag.
# Only the fixed, authenticated test transaction is eligible.
PROTOCOL_RELEASED = True
SOURCE_SHA = "0b80f61cff95e27f656db86dbcf843340747c0ec3589f61f62abdcfbde593046"
TARGET_SHA = "2b00fdeae09e28fd216f114a6dba53ec02607c63c8af9040e06124b7b2baa57a"


def protocol_enabled():
    from . import clientflow_rollback_signing as signing
    return (PROTOCOL_RELEASED is True and install.runtime_ready()
        and signing.machine_signing_enabled())


def client_protocol_enabled(client_id):
    """Cheap denial before touching DB; never an operation authorization."""
    return type(client_id) is int and client_id == install.CLIENT_ID and protocol_enabled()


def operation_enabled(doc):
    if not is_machine(doc):
        return False
    validate_document(doc)
    return protocol_enabled()


def qualification_pair(registry, *, source_id, target_id, ubuntu_version):
    """Review candidate, not an ordinary released pair or a physical PASS."""
    from .clientflow_rollback_readiness import registered_reverse_edge
    from .clientflow_rollback_archive_reference import load_reference
    prep.require(protocol_enabled() and source_id == install.TARGET_ID
        and target_id == install.SOURCE_ID, "Exact machine Server pair required")
    install.require_current_scope(managed.current_policy())
    source, target = registered_reverse_edge(registry, source_id=source_id, target_id=target_id)
    prep.require(source["snapshot"]["bundle_sha256"] == SOURCE_SHA
        and target["snapshot"]["bundle_sha256"] == TARGET_SHA
        and all(ubuntu_version in r["release"]["ubuntu_compatibility"]["certified_versions"]
                for r in (source,target)), "Machine Server pair differs")
    refs = {r["snapshot"]["target_release_id"]:r for r in load_reference(registry)["verified"]}
    prep.require(all(refs[r["snapshot"]["target_release_id"]]["snapshot"] == r["snapshot"]
        for r in (source,target)), "Machine rollback archive differs")
    return source, target, refs


def is_machine(doc):
    return FIELD in doc


def validate_document(doc):
    """Pure historical identity check; never infer permission from a null actor."""
    from .clientflow_managed_release_registry import transition_record
    from .clientflow_managed_rollback_authority import APPROVAL_TTL
    binding = doc.get(FIELD)
    prep.require(isinstance(binding, dict) and set(binding) == {
        "authority", "rotation_plan_sha256", "first_installation_id", "survey_id"}
        and binding["authority"] == AUTHORITY
        and binding["rotation_plan_sha256"] == install.PLAN
        and install._uuid(binding["first_installation_id"])
        and install._uuid(binding["survey_id"])
        and doc.get("schema_version") == 2 and "actor_user_id" in doc
        and doc["actor_user_id"] is None
        and type(doc.get("client_id")) is int and doc["client_id"] == install.CLIENT_ID
        and install._uuid(doc.get("operation_id")) and install._uuid(doc.get("credential_id"))
        and doc.get("deployment_id") == binding["first_installation_id"]
        and doc.get("survey_id") == binding["survey_id"]
        and doc.get("registry_sha256") == install.REGISTRY
        and doc.get("control_revision") == install.REVISION
        and doc.get("highest_release_sequence") == 1256
        and doc.get("installation_source") == "server"
        and doc.get("reason") == REASON and doc.get("reason_sha256") == reason_hash(REASON)
        and type(doc.get("authorization_at")) is int
        and doc.get("authorization_expires_at") == doc["authorization_at"] + APPROVAL_TTL
        and all(isinstance(doc.get(key), str) and re.fullmatch(r"[a-f0-9]{64}", doc[key])
                for key in ("inventory_sha256", "security_policy_sha256",
                            "target_manifest_sha256", "target_source_tree_sha256")),
        "Machine rollback document differs")
    lower, upper = transition_record(managed.load_registry(), source=install.SOURCE_ID,
        target=install.TARGET_ID, revision=install.REVISION)
    prep.require(doc.get("source") == upper["snapshot"] and doc.get("target") == lower["snapshot"]
        and upper["snapshot"]["bundle_sha256"] == SOURCE_SHA
        and lower["snapshot"]["bundle_sha256"] == TARGET_SHA,
        "Machine rollback exact release pair differs")
    return binding


def require_actor(session, row, doc, actor_user_id):
    """Live pre-sign boundary. Historical reconciliation never calls this."""
    if not is_machine(doc):
        return prep._actor(session, actor_user_id)
    binding = validate_document(doc)
    prep.require(actor_user_id is None and row.deployment_id == binding["first_installation_id"]
        and row.credential_id == doc["credential_id"], "Machine rollback actor or order differs")
    prep.require(operation_enabled(doc), "Machine rollback protocol closed")
    install.require_current_scope(managed.current_policy())
    first = session.get(ClientFlowDeployment, row.deployment_id)
    prep.require(first is not None and first.client_id == install.CLIENT_ID
        and first.state == "succeeded" and first.completed_at is not None
        and first.requested_by_user_id is None, "Original machine installation missing")
    historical = managed.historical_order_policy(session, first)
    installed = install.bound_order(session, first)
    prep.require(installed["authority"] == install.AUTHORITY
        and installed["credential_id"] == doc["credential_id"]
        and installed["organization_id"] == doc["organization_id"],
        "Machine rollback installation identity changed")
    managed.require_success_evidence(session, first, historical)
    return None


def require_approval_identity(doc, approval):
    """Bind the existing approval format to the authenticated order, not a user."""
    if is_machine(doc):
        validate_document(doc)
        prep.require(approval.get("actor_user_id") is None
            and approval.get(FIELD) == doc[FIELD]
            and approval.get("reason") == REASON,
            "Machine rollback approval identity differs")
    else:
        prep.require(FIELD not in approval and type(approval.get("actor_user_id")) is int
            and approval["actor_user_id"] > 0, "Human rollback approval identity differs")


def create(session):
    """Internal one-attempt admission; caller holds locked store and DB authority.

    The exact old pair remains closed until both sides of the transaction
    have been qualified. There is deliberately no HTTP entrypoint.
    """
    from . import clientflow_selected_rollback as selected
    from . import clientflow_forward_reinstall as reinstall
    from .clientflow_managed_rollback_authority import APPROVAL_TTL, _now
    from .clientflow_release_security_policy import read_release_security_policy
    from .clientflow_rollback_readiness import approved_source_trust, require_matching_signer
    from .clientflow_rollback_signing import configured_public_identity
    from .clientflow_rotation_inventory import latest_survey_id, collect_authenticated_survey_reports
    from .clientflow_deployments import append_event
    from .clientflow_retention_reservation import require_no_pending
    from scripts.audit_clientflow_managed_retention import collect_database

    prep.require(CREATION_ENABLED is True, "Machine rollback creation awaits compatible runtime")
    policy = managed.current_policy()
    install.require_current_scope(policy)
    reinstall.require_released(machine_scope=True)
    prep.require(install.REINSTALL_CREATION_ENABLED is True,
        "Machine reinstall admission must be released before rollback")
    prep.require(protocol_enabled(), "Machine Server protocol closed")
    prep.lock_system_client(session, install.CLIENT_ID)
    client, credential = prep._identity(session, install.CLIENT_ID)
    control, stable = prep._control(session)
    prep.require(stable == policy.source and control.revision == policy.revision,
        "Exact closed release control required")
    require_no_pending(session, client_id=client.id)
    now = datetime.now(timezone.utc)
    managed.require_quiescent_release_authority(session, now=now)
    registry = managed.load_registry()
    database = collect_database(session, registry, now=now)
    prep.require(database["database_snapshot_complete"] is True and not database["blockers"]
        and database["clients"] == {client.id: {"release_id":install.TARGET_ID,
            "evidence":"durable_installation","online":True}}, "Exact installed test fleet required")
    latest = managed.latest_order(session, client.id)
    observed = install.observe_existing_attempt(session)
    prep.require(latest is not None and observed is not None
        and observed.get("deployment_id") == latest.id
        and observed.get("deployment_state") == "succeeded", "Original machine success required")
    prep.require(session.exec(select(ClientFlowDeploymentEvent.id).where(
        ClientFlowDeploymentEvent.deployment_id == latest.id,
        ClientFlowDeploymentEvent.event_type == prep.REQUESTED).limit(1)).first() is None,
        "Rollback already attempted")
    pin = install.REGISTRY
    sid = latest_survey_id(session, source_registry_fingerprint=pin)
    observed_inventory, reports = collect_authenticated_survey_reports(session, registry, database,
        survey_id=sid, source_registry_fingerprint=pin, now=now)
    prep.require(observed_inventory["installed"] == {client.id:install.TARGET_ID}
        and observed_inventory["installed_high_water"] == {client.id:1256},
        "Exact rollback high-water required")
    report = reports[client.id]
    source, target, refs = qualification_pair(registry, source_id=install.TARGET_ID,
        target_id=install.SOURCE_ID, ubuntu_version=client.ubuntu_version)
    selected.require_source(registry, target, "server")
    security = read_release_security_policy()
    trust = approved_source_trust(source, expected_manifest_sha256=refs[install.TARGET_ID]["manifest_sha256"])
    require_matching_signer(trust, **configured_public_identity(), policy_revision=security["revision"],
        minimum_safe_release_sequence=security["minimum_safe_release_sequence"], target_sequence=1255)
    opid = str(uuid.uuid4())
    stamp = _now()
    doc = {"schema_version":2, "operation_id":opid, "client_id":client.id,
        "organization_id":client.organization_id, "credential_id":credential.id,
        "deployment_id":latest.id, "actor_user_id":None,
        "source":source["snapshot"], "target":target["snapshot"], "control_revision":control.revision,
        "registry_sha256":pin, "security_policy_sha256":digest(security),
        "coordination_id":prep.coordination_id(opid),
        "preparation_event_id":prep.event_id(prep.PREPARED,opid),
        "cancellation_event_id":prep.event_id(prep.CANCELLED,opid),
        "cancellation_ack_event_id":prep.event_id(prep.CANCEL_ACK,opid),
        "closure_event_id":prep.event_id(prep.CLOSED,opid), "rollback_authorized":False,
        "installation_source":"server", "survey_id":sid, "inventory_sha256":report["inventory_sha256"],
        "highest_release_sequence":1256, "reason":REASON, "reason_sha256":reason_hash(REASON),
        "authorization_at":stamp, "authorization_expires_at":stamp+APPROVAL_TTL,
        "target_manifest_sha256":refs[install.SOURCE_ID]["manifest_sha256"],
        "target_source_tree_sha256":refs[install.SOURCE_ID]["source_tree_sha256"],
        FIELD:{"authority":AUTHORITY,"rotation_plan_sha256":install.PLAN,
               "first_installation_id":latest.id,"survey_id":sid}}
    validate_document(doc)
    installed = install.bound_order(session, latest)
    prep.require(installed["credential_id"] == credential.id
        and installed["organization_id"] == client.organization_id, "Original Update identity required")
    selected.require_anchor(session, latest, doc)
    body = {"request":doc,"request_sha256":digest(doc)}
    row = append_event(session,deployment_id=latest.id,credential_id=credential.id,
        event_type=prep.REQUESTED,event_id=opid,payload=body)
    session.flush()
    return prep._status(session,row,body)
