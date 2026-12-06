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
LOCAL_REASON = "Automatisk kvalifikation af lokal rollback og geninstallation"
# PR 522 was verified LIVE at c24e54a4ec2645ffb614c3a14101c9c7699ceb4a,
# including its real history-compatible coordinator receipt at
# 2026-12-04T19:30:38Z and authenticated 1256 inventory at 19:30:48Z.
# Enable one exact machine transaction, not general rollback authority.
CREATION_ENABLED = True
# Distinct capability: do not activate any ordinary human rollback flag.
# Only the fixed, authenticated test transaction is eligible.
PROTOCOL_RELEASED = True
SOURCE_SHA = "0b80f61cff95e27f656db86dbcf843340747c0ec3589f61f62abdcfbde593046"
TARGET_SHA = "2b00fdeae09e28fd216f114a6dba53ec02607c63c8af9040e06124b7b2baa57a"


def protocol_enabled():
    from . import clientflow_rollback_signing as signing
    if PROTOCOL_RELEASED is not True or not signing.machine_signing_enabled():
        return False
    try:
        policy = install.current_install_policy()
        install.require_current_scope(policy)
        return install.execution_enabled(policy) is True
    except ValueError:
        return False


def historical_policy(doc):
    """Resolve the exact registered pair independently of live readiness."""
    from .clientflow_managed_release_registry import transition_record
    source, target = doc.get("source"), doc.get("target")
    prep.require(isinstance(source, dict) and isinstance(target, dict),
                 "Machine rollback exact release pair differs")
    rid, lower_id = source.get("target_release_id"), target.get("target_release_id")
    if (lower_id, rid, doc.get("control_revision")) == (install.SOURCE_ID, install.TARGET_ID, install.REVISION):
        prep.require(source.get("bundle_sha256") == SOURCE_SHA
            and target.get("bundle_sha256") == TARGET_SHA, "Machine rollback exact release pair differs")
    elif rid == "clientflow-1.4.7-seq-1257":
        prep.require((lower_id, rid, doc.get("control_revision")) ==
            (install.TARGET_ID, "clientflow-1.4.7-seq-1257", 7), "Machine rollback exact release pair differs")
    try:
        lower, upper = transition_record(managed.load_registry(), source=lower_id,
            target=rid, revision=doc["control_revision"])
        policy = managed.ReleasePolicy(lower["snapshot"], upper["snapshot"], upper["release"],
                                       doc["control_revision"], False)
        install._scope(policy, doc.get("client_id", install.CLIENT_ID))
    except ValueError as exc:
        raise prep.PreparationDenied("Machine rollback exact release pair differs") from exc
    prep.require(source == policy.target and target == policy.source,
                 "Machine rollback exact release pair differs")
    return policy


def client_protocol_enabled(client_id):
    """Cheap denial before touching DB; never an operation authorization."""
    if type(client_id) is not int or client_id <= 0 or not protocol_enabled():
        return False
    try:
        return install.fleet_scope(install.current_install_policy(), client_id) is not None or client_id == install.CLIENT_ID
    except ValueError:
        return False


def operation_enabled(doc):
    if not is_machine(doc):
        return False
    validate_document(doc)
    policy = historical_policy(doc)
    try:
        return protocol_enabled() and policy == install.policy_for_order(policy)
    except ValueError:
        return False


def qualification_pair(registry, *, source_id, target_id, ubuntu_version, installation_source="server"):
    """Review candidate, not an ordinary released pair or a physical PASS."""
    from .clientflow_rollback_readiness import registered_reverse_edge
    from .clientflow_rollback_archive_reference import load_reference
    policy = install.current_install_policy()
    if install.fleet_scope(policy) is not None:
        from .clientflow_managed_release_registry import release_record
        policy = install.current_install_policy(release_record(registry, target_id)["snapshot"]["target_version"])
    scope = install._scope(policy, install.CLIENT_ID)
    prep.require(protocol_enabled() and source_id == scope["target"]
        and target_id == scope["source"], "Exact machine Server pair required")
    install.require_current_scope(policy)
    if installation_source == "local":
        from . import clientflow_machine_local_cycle as local
        from .clientflow_managed_release_registry import release_record
        from .clientflow_release_security_policy import require_centrally_eligible_release
        prep.require(local.is_reviewed(policy), "Exact reviewed machine local pair required")
        source, target = release_record(registry, source_id), release_record(registry, target_id)
        prep.require(source_id in registry["retained_release_ids"]
            and target_id not in registry["retained_release_ids"]
            and not {source_id, target_id} & set(registry.get("archived_qualification_ids", [])),
            "Local pair must be outside Server retention")
        for snap in (source["snapshot"], target["snapshot"]):
            require_centrally_eligible_release(release_id=snap["target_release_id"],
                                               release_sequence=snap["target_release_sequence"])
    else:
        prep.require(installation_source == "server", "Unknown machine rollback source")
        source, target = registered_reverse_edge(registry, source_id=source_id, target_id=target_id)
    prep.require(source["snapshot"] == policy.target
        and target["snapshot"] == policy.source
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
    from .clientflow_managed_rollback_authority import APPROVAL_TTL
    policy = historical_policy(doc)
    scope = install._scope(policy, doc.get("client_id"))
    from . import clientflow_machine_local_cycle as local
    local_phase = doc.get("installation_source") == "local"
    if local_phase:
        prep.require(scope.get("fleet") and local.is_reviewed(policy), "Unreviewed machine local pair")
    else:
        prep.require(not local.is_reviewed(policy), "Local-only reviewed pair cannot be Server")
    reason = LOCAL_REASON if local_phase else REASON
    binding = doc.get(FIELD)
    prep.require(isinstance(binding, dict) and set(binding) == {
        "authority", "rotation_plan_sha256", "first_installation_id", "survey_id"}
        and binding["authority"] == AUTHORITY
        and binding["rotation_plan_sha256"] == scope["plan"]
        and install._uuid(binding["first_installation_id"])
        and install._uuid(binding["survey_id"])
        and doc.get("schema_version") == 2 and "actor_user_id" in doc
        and doc["actor_user_id"] is None
        and type(doc.get("client_id")) is int and doc["client_id"] > 0
        and (scope.get("fleet") or doc["client_id"] == install.CLIENT_ID)
        and install._uuid(doc.get("operation_id")) and install._uuid(doc.get("credential_id"))
        and doc.get("deployment_id") == binding["first_installation_id"]
        and doc.get("survey_id") == binding["survey_id"]
        and doc.get("registry_sha256") == scope["registry"]
        and doc.get("control_revision") == scope["revision"]
        and doc.get("highest_release_sequence") == policy.target["target_release_sequence"]
        and doc.get("installation_source") in {"server", "local"}
        and doc.get("reason") == reason and doc.get("reason_sha256") == reason_hash(reason)
        and type(doc.get("authorization_at")) is int
        and doc.get("authorization_expires_at") == doc["authorization_at"] + APPROVAL_TTL
        and all(isinstance(doc.get(key), str) and re.fullmatch(r"[a-f0-9]{64}", doc[key])
                for key in ("inventory_sha256", "security_policy_sha256",
                            "target_manifest_sha256", "target_source_tree_sha256")),
        "Machine rollback document differs")
    if scope["correction"]:
        from .clientflow_rollback_archive_reference import load_reference
        reference = next(r for r in load_reference(managed.load_registry())["verified"]
                         if r["snapshot"] == policy.source)
        prep.require(doc["target_manifest_sha256"] == reference["manifest_sha256"]
            and doc["target_source_tree_sha256"] == reference["source_tree_sha256"],
            "Machine rollback archive identity differs")
    return binding


def require_actor(session, row, doc, actor_user_id):
    """Live pre-sign boundary. Historical reconciliation never calls this."""
    if not is_machine(doc):
        return prep._actor(session, actor_user_id)
    binding = validate_document(doc)
    prep.require(actor_user_id is None and row.deployment_id == binding["first_installation_id"]
        and row.credential_id == doc["credential_id"], "Machine rollback actor or order differs")
    prep.require(operation_enabled(doc), "Machine rollback protocol closed")
    install.require_current_scope(install.policy_for_order(historical_policy(doc)))
    first = session.get(ClientFlowDeployment, row.deployment_id)
    prep.require(first is not None and first.client_id == doc["client_id"]
        and first.state == "succeeded" and first.completed_at is not None
        and first.requested_by_user_id is None, "Original machine installation missing")
    historical = managed.historical_order_policy(session, first)
    installed = install.bound_order(session, first)
    if doc["installation_source"] == "local":
        from . import clientflow_machine_local_cycle as local
        local.require_server_anchor(session, first, historical_policy(doc))
    else:
        prep.require(historical == historical_policy(doc) and installed["authority"] == install.AUTHORITY,
                     "Machine Server installation identity differs")
    prep.require(installed["credential_id"] == doc["credential_id"]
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
            and approval.get("reason") == doc["reason"],
            "Machine rollback approval identity differs")
    else:
        prep.require(FIELD not in approval and type(approval.get("actor_user_id")) is int
            and approval["actor_user_id"] > 0, "Human rollback approval identity differs")


def require_verified_context(registry, policy, context):
    """The same pinned store and exact CI proof are required in both directions."""
    import os
    from .clientflow_release_artifacts import _artifact_root
    from .clientflow_managed_release_registry import release_record
    from scripts.clientflow_qualification_source_ci import matches_source_observation
    prep.require(isinstance(context,dict) and set(context) == {
        "store_fd","verified_store","source_ci"}, "Internal verified rollback context required")
    fd = context["store_fd"]
    prep.require(type(fd) is int and fd >= 0, "Invalid rollback store handle")
    original, current = os.fstat(fd), _artifact_root().stat(follow_symlinks=False)
    prep.require((original.st_dev,original.st_ino) == (current.st_dev,current.st_ino)
        and context["verified_store"] == {
            rid:release_record(registry,rid)["snapshot"] for rid in registry["retained_release_ids"]},
        "Exact retained rollback store differs")
    prep.require(matches_source_observation(context["source_ci"],policy.target["source_commit"]),
        "Exact original release CI required before rollback")


def require_reentry_preflight(registry, policy, source, target, refs, report, *, installation_source="server"):
    """Before any downgrade, verify the registered return edge and both signer floors."""
    from .clientflow_rollback_readiness import approved_source_trust, require_matching_signer
    from .clientflow_rollback_signing import configured_public_identity
    from .clientflow_release_security_policy import read_release_security_policy
    from . import clientflow_selected_rollback as selected
    scope = install._scope(policy, install.CLIENT_ID)
    prep.require(source["snapshot"] == policy.target and target["snapshot"] == policy.source
        and policy in managed.active_policies()
        and scope["target"] in registry["retained_release_ids"]
        and ((installation_source == "server" and scope["source"] in registry["retained_release_ids"])
             or (installation_source == "local" and scope["source"] not in registry["retained_release_ids"])),
        "Exact registered reinstallation edge required")
    records = {r["target_release_id"]:r for r in report["inventory"]["records"]}
    observed = records.get(scope["target"])
    prep.require(observed is not None
        and {k:v for k,v in observed.items() if k != "manifest_sha256"} == policy.target
        and observed["manifest_sha256"] == refs[scope["target"]]["manifest_sha256"],
        "Authenticated installed source manifest differs from archive")
    if installation_source == "local":
        from . import clientflow_machine_local_cycle as local
        lower = records.get(scope["source"])
        prep.require(local.is_reviewed(policy) and lower is not None
            and {k:v for k,v in lower.items() if k != "manifest_sha256"} == policy.source
            and lower["manifest_sha256"] == refs[scope["source"]]["manifest_sha256"],
            "Authenticated local target manifest differs from archive")
    selected.require_source(registry,target,installation_source)
    selected.require_source(registry,source,"server")
    security = read_release_security_policy()
    trust = approved_source_trust(source,expected_manifest_sha256=refs[scope["target"]]["manifest_sha256"])
    identity = configured_public_identity()
    for sequence in (policy.source["target_release_sequence"], policy.target["target_release_sequence"]):
        require_matching_signer(trust,**identity,policy_revision=security["revision"],
            minimum_safe_release_sequence=security["minimum_safe_release_sequence"],target_sequence=sequence)
    return security


MAX_REQUESTS = 2


def retry_ack(session,row,body):
    """Retry only an expired, never-fenced request with authenticated cleanup.

    Preparation and approval alone grant no execution authority. Preserve the
    exact chronological evidence and reject every issued permit, fence, result
    or closure, even when it is expired. A fresh survey and original Update
    identity are required by the existing creation path.
    """
    from . import clientflow_managed_rollback_authority as authority
    from . import clientflow_managed_rollback_delivery as delivery
    from . import clientflow_managed_rollback_closure as closure
    from . import clientflow_selected_rollback as selected
    from .clientflow_rollback_models import ClientFlowRollbackPermit
    doc = body["request"]
    validate_document(doc)
    cancelled = prep._marker(session,row,body,prep.CANCELLED)
    if cancelled is None or not selected.valid_expiry_cancellation(doc,cancelled.payload):
        return None
    if (authority._marker(session,row,body,authority.ISSUED) is not None
            or session.get(ClientFlowRollbackPermit,row.id) is not None
            or delivery._result(session,row,body) is not None
            or closure._closed_marker(session,row,body) is not None):
        return None
    prepared = prep._marker(session,row,body,prep.PREPARED)
    approved = authority._marker(session,row,body,authority.APPROVED)
    if prepared is not None:
        prep.require(prepared.received_at <= cancelled.received_at,
                     "Preparation must precede expiry cancellation")
    if approved is not None:
        prep.require(prepared is not None
            and prepared.received_at <= approved.received_at <= cancelled.received_at
            and approved.payload["proof_sha256"] == prepared.payload["proof_sha256"],
            "Approval must bind the preparation before expiry cancellation")
    return prep.cancellation_ack(session,row,body,cancelled)


def operation_history(session,first):
    """Bounded, exact chronological history; no other actor or rollback pair."""
    rows = session.exec(select(ClientFlowDeploymentEvent).where(
        ClientFlowDeploymentEvent.deployment_id == first.id,
        ClientFlowDeploymentEvent.event_type == prep.REQUESTED).order_by(
        ClientFlowDeploymentEvent.received_at.asc(),ClientFlowDeploymentEvent.id.asc()
        ).limit(MAX_REQUESTS+1)).all()
    prep.require(len(rows)<=MAX_REQUESTS,"Machine rollback retry bound exceeded")
    history = [(row,prep._view(row)) for row in rows]
    for row,body in history:
        doc = body["request"]
        validate_document(doc)
        prep.require(row.deployment_id == first.id and row.credential_id == doc["credential_id"],
                     "Machine rollback operation differs")
    if len(history)==2:
        older,old_body = history[0]
        newer,new_body = history[1]
        ack = retry_ack(session,older,old_body)
        prep.require(ack is not None and ack.received_at <= newer.received_at
            and older.credential_id == newer.credential_id
            and old_body["request"]["organization_id"] == new_body["request"]["organization_id"]
            and old_body["request"]["survey_id"] != new_body["request"]["survey_id"],
            "Machine retry requires prior unstarted authenticated cleanup and new survey")
    return history


def create(session, *, machine_context=None, client_id=install.CLIENT_ID, policy=None):
    """Internal one-attempt admission; caller holds locked store and DB authority.

    There is deliberately no HTTP entrypoint. Both directions must be
    admitted by the same immutable store, policy and authenticated history.
    """
    from . import clientflow_selected_rollback as selected
    from . import clientflow_forward_reinstall as reinstall
    from .clientflow_managed_rollback_authority import APPROVAL_TTL, _now
    from .clientflow_rotation_inventory import latest_survey_id, collect_authenticated_survey_reports
    from .clientflow_deployments import append_event
    from .clientflow_retention_reservation import require_no_pending
    from scripts.audit_clientflow_managed_retention import collect_database

    prep.require(CREATION_ENABLED is True, "Machine rollback creation awaits compatible runtime")
    policy = install.current_install_policy() if policy is None else install.policy_for_order(policy)
    scope = install._scope(policy, client_id)
    install.require_current_scope(policy)
    prep.require(install.execution_enabled(policy), "Machine rollback creation awaits compatible runtime")
    reinstall.require_released(machine_scope=True)
    prep.require(install.REINSTALL_CREATION_ENABLED is True,
        "Machine reinstall admission must be released before rollback")
    prep.require(protocol_enabled(), "Machine Server protocol closed")
    registry = managed.load_registry()
    require_verified_context(registry,policy,machine_context)
    managed.require_managed_interlocks()
    prep.lock_system_client(session, client_id)
    client, credential = prep._identity(session, client_id)
    control, stable = prep._control(session)
    prep.require(stable["target_release_id"] == scope["stable"] and control.revision == policy.revision,
        "Exact closed release control required")
    require_no_pending(session, client_id=client.id)
    now = datetime.now(timezone.utc)
    managed.require_quiescent_release_authority(session, now=now)
    database = collect_database(session, registry, now=now)
    prep.require(database["database_snapshot_complete"] is True and not database["blockers"]
        and (scope.get("fleet") or set(database["clients"]) == {client.id})
        and database["clients"].get(client.id) == {"release_id":scope["target"],
            "evidence":"durable_installation","online":True}, "Exact installed client required")
    latest = managed.latest_order(session, client.id)
    observed = (install.observe_existing_attempt(session, target_id=scope["target"], client_id=client_id)
                if scope.get("fleet") else install.observe_existing_attempt(session, target_id=scope["target"])
                if scope["correction"] else install.observe_existing_attempt(session))
    prep.require(latest is not None and observed is not None
        and observed.get("deployment_id") == latest.id
        and observed.get("deployment_state") == "succeeded", "Original machine success required")
    from . import clientflow_machine_local_cycle as local
    local_phase = local.is_reviewed(policy)
    installation_source = "local" if local_phase else "server"
    reason = LOCAL_REASON if local_phase else REASON
    if local_phase:
        prep.require(local.LOCAL_CREATION_ENABLED is True, "Machine local creation awaits compatible runtime")
        rows = install.installation_rows(session, target_id=scope["target"], client_id=client_id)
        prep.require(len(rows) == 2, "Local cycle may not repeat")
        local.require_server_anchor(session, latest, policy, rows=rows)
    else:
        prep.require(install.bound_order(session, latest)["authority"] == install.AUTHORITY,
                     "Machine Server rollback requires first installation")
    history = operation_history(session,latest)
    prep.require(not history or (len(history)==1 and retry_ack(session,*history[0]) is not None),
        "Rollback already attempted or not safely retryable")
    pin = scope["registry"]
    sid = latest_survey_id(session, source_registry_fingerprint=pin)
    if history:
        prior_row,prior_body = history[0]
        prep.require(sid != prior_body["request"]["survey_id"]
            and prior_row.credential_id == credential.id
            and prior_body["request"]["organization_id"] == client.organization_id,
            "Machine retry requires fresh survey and original Update identity")
    observed_inventory, reports = collect_authenticated_survey_reports(session, registry, database,
        survey_id=sid, source_registry_fingerprint=pin, now=now)
    prep.require(observed_inventory["installed"].get(client.id) == scope["target"]
        and observed_inventory["installed_high_water"].get(client.id) == policy.target["target_release_sequence"]
        and (scope.get("fleet") or (set(observed_inventory["installed"]) == {client.id}
            and set(observed_inventory["installed_high_water"]) == {client.id})),
        "Exact rollback high-water required")
    report = reports[client.id]
    source, target, refs = qualification_pair(registry, source_id=scope["target"],
        target_id=scope["source"], ubuntu_version=client.ubuntu_version,
        **({"installation_source": "local"} if local_phase else {}))
    security = require_reentry_preflight(registry,policy,source,target,refs,report,
        **({"installation_source": "local"} if local_phase else {}))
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
        "installation_source":installation_source, "survey_id":sid, "inventory_sha256":report["inventory_sha256"],
        "highest_release_sequence":policy.target["target_release_sequence"], "reason":reason, "reason_sha256":reason_hash(reason),
        "authorization_at":stamp, "authorization_expires_at":stamp+APPROVAL_TTL,
        "target_manifest_sha256":refs[scope["source"]]["manifest_sha256"],
        "target_source_tree_sha256":refs[scope["source"]]["source_tree_sha256"],
        FIELD:{"authority":AUTHORITY,"rotation_plan_sha256":scope["plan"],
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
