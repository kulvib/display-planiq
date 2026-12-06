"""Central exact high-water reinstallation authorization.

The ordinary managed order records immutable rollback evidence. The same
client, organization, credential and deployment must re-prove that evidence
at admission, activation and authenticated permit delivery. Keep hard closed
until the new protocol and physical recovery have been accepted.
"""
import re
import time
import uuid

from sqlmodel import select
from clientflow_release_format.forward_reinstall_permit import PURPOSE, validate_payload
from clientflow_release_format.rollback_permit import b64_encode, canonical_bytes
from . import clientflow_managed_rollout as managed

REINSTALL_PROTOCOL_RELEASED = False
ORDER_FIELD = "forward_reinstall"
ISSUANCE_EVENT = "managed_forward_reinstall_issued"
_BINDING_FIELDS = frozenset({"original_deployment_id", "rollback_operation_id",
    "rollback_closure_sha256", "highest_release_sequence", "manifest_sha256",
    "source_tree_sha256", "update_credential_id"})


def review_exact_reentry(session, client, deployment, policy):
    from . import clientflow_managed_rollback_preparation as prep
    from . import clientflow_managed_rollback_closure as closure
    from .clientflow_rollback_archive_reference import load_reference
    from .clientflow_release_security_policy import require_centrally_eligible_release
    from .clientflow_local_retention_review import digest
    from .clientflow_retention_reservation import require_no_pending
    require_no_pending(session, client_id=client.id)
    managed.require(deployment.client_id == client.id and deployment.state == "succeeded"
                    and deployment.completed_at is not None and deployment.allow_downgrade is False,
                    "Exact reinstallation requires original successful deployment")
    historical = managed.historical_order_policy(session, deployment)
    managed.require_success_evidence(session, deployment, historical)
    installation = closure.installation_after(session, deployment)
    summary = closure.historical_summary(session, client)
    managed.require(installation is not None and summary is not None
                    and summary["outcome"] == "succeeded" and summary["installation"] == installation
                    and installation["snapshot"] == policy.source
                    and historical.target == policy.target
                    and installation["highest_release_sequence"] == policy.target["target_release_sequence"]
                    and installation["previous_release_id"] == policy.target["target_release_id"],
                    "Exact reinstallation requires closed rollback from original high-water")
    row, body = prep._get(session, client.id, summary["operation_id"])
    doc = body["request"]
    marker = closure._closed_marker(session, row, body)
    managed.require(row.deployment_id == deployment.id and doc.get("schema_version") == 2
                    and doc["organization_id"] == client.organization_id
                    and doc["source"] == policy.target and doc["target"] == policy.source
                    and marker is not None and digest(marker.payload) == summary["closure_sha256"],
                    "Exact reinstallation closure binding differs")
    registry = managed.load_registry()
    # Do not infer direct compatibility from a rollback edge.
    managed.require(policy in managed.active_policies()
                    and policy.target["target_release_id"] in registry["retained_release_ids"],
                    "Exact reinstallation requires reviewed active forward edge and Server artifact")
    managed.require_transition_security(policy)
    for snap in (policy.source, policy.target):
        require_centrally_eligible_release(release_id=snap["target_release_id"],
                                          release_sequence=snap["target_release_sequence"])
    reference = {r["snapshot"]["target_release_id"]: r for r in load_reference(registry)["verified"]}
    evidence = reference.get(policy.target["target_release_id"])
    managed.require(evidence is not None and evidence["snapshot"] == policy.target,
                    "Exact reinstallation archive differs")
    return {"rollback_operation_id": row.id, "rollback_closure_sha256": summary["closure_sha256"],
            "highest_release_sequence": installation["highest_release_sequence"],
            "manifest_sha256": evidence["manifest_sha256"],
            "source_tree_sha256": evidence["source_tree_sha256"],
            "deployment_authorized": False}


def sign_reinstall_envelope(payload, *, trust, machine_scope=False):
    """Separate purpose, fail closed. The bound issuer supplies exact evidence."""
    from . import clientflow_rollback_signing as signing
    from .clientflow_rollback_readiness import require_matching_signer
    if machine_scope:
        signing._require_machine_payload(payload, reinstall=True)
    elif REINSTALL_PROTOCOL_RELEASED is not True or not signing.managed_signing_enabled():
        raise signing.RollbackSigningUnavailable("Exact reinstallation protocol not released")
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    key, key_id = signing._configured_key()
    raw = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    value = dict(payload, issuer_key_id=key_id)
    validate_payload(value)
    require_matching_signer(trust, key_id=key_id, public_key_b64=b64_encode(raw),
        policy_revision=value["policy_revision"],
        minimum_safe_release_sequence=value["minimum_safe_release_sequence"],
        target_sequence=value["to_sequence"])
    return canonical_bytes({"payload":value, "signature_b64":b64_encode(key.sign(canonical_bytes(value)))})



def require_released(*, machine_scope=False):
    from . import clientflow_rollback_signing as signing
    from . import clientflow_machine_rollback as machine
    managed.require(machine.protocol_enabled() if machine_scope else
        (REINSTALL_PROTOCOL_RELEASED is True and signing.managed_signing_enabled()),
        "Exact high-water reinstallation protocol not released")


def _uuid(value):
    try:
        return isinstance(value, str) and str(uuid.UUID(value)) == value
    except (ValueError, TypeError, AttributeError):
        return False


def validate_order_binding(binding, policy):
    managed.require(isinstance(binding, dict) and set(binding) == _BINDING_FIELDS,
                    "Exact reinstallation order binding differs")
    managed.require(all(_uuid(binding[key]) for key in
        ("original_deployment_id", "rollback_operation_id", "update_credential_id"))
        and all(isinstance(binding[key], str) and re.fullmatch(r"[a-f0-9]{64}", binding[key])
            for key in ("rollback_closure_sha256", "manifest_sha256", "source_tree_sha256"))
        and type(binding["highest_release_sequence"]) is int
        and binding["highest_release_sequence"] == policy.target["target_release_sequence"],
        "Exact reinstallation order identity differs")
    return dict(binding)


def review_order(session, client, original, policy):
    """Called only for equal high-water, never for a lower target."""
    from .clientflow_update_models import ClientFlowUpdateCredential
    from . import clientflow_machine_install as install
    from . import clientflow_machine_rollback as machine
    from . import clientflow_managed_rollback_preparation as prep
    machine_scope = getattr(original,"requested_by_user_id",1) is None
    if not machine_scope:
        require_released()
    evidence = review_exact_reentry(session, client, original, policy)
    if machine_scope:
        row, body = prep._get(session,client.id,evidence["rollback_operation_id"])
        machine.validate_document(body["request"])
        managed.require(row.deployment_id == original.id,
            "Machine reinstallation requires original bound rollback")
        if body["request"]["installation_source"] == "local":
            from . import clientflow_machine_local_cycle as local
            local.require_server_anchor(session, original, policy)
        else:
            managed.require(install.bound_order(session,original)["authority"] == install.AUTHORITY,
                "Machine Server reinstallation requires first installation")
        require_released(machine_scope=True)
    credentials = session.exec(select(ClientFlowUpdateCredential.id).where(
        ClientFlowUpdateCredential.client_id == client.id,
        ClientFlowUpdateCredential.revoked_at.is_(None)).limit(2)).all()
    managed.require(len(credentials) == 1, "Exact reinstallation requires one active credential")
    binding = {key: value for key, value in evidence.items() if key != "deployment_authorized"}
    return validate_order_binding({**binding, "original_deployment_id": original.id,
        "update_credential_id": credentials[0]}, policy)


def order_binding(session, deployment, policy=None):
    """Read the exact immutable managed order, not a caller-selected permit."""
    events = managed._events(session, deployment.id, "managed_forward_authorized")
    if len(events) != 1 or not isinstance(events[0].payload, dict):
        return None  # ordinary order validation independently denies malformed orders
    if ORDER_FIELD not in events[0].payload:
        return None
    managed.require(events[0].credential_id is None, "Exact reinstallation order is not server-owned")
    policy = policy or managed.historical_order_policy(session, deployment)
    return validate_order_binding(events[0].payload[ORDER_FIELD], policy)


def require_bound_source(session, deployment, policy, *, client, credential_id, evidence):
    """Check queue admission against the exact order-time rollback history."""
    binding = order_binding(session, deployment, policy)
    managed.require(binding == evidence, "Exact reinstallation source changed since order")
    if binding is not None:
        if getattr(deployment,"requested_by_user_id",1) is None:
            from . import clientflow_machine_install as install
            managed.require(install.bound_order(session,deployment)["authority"] == install.REINSTALL_AUTHORITY,
                "Exact machine reinstallation order required")
            require_released(machine_scope=True)
        else:
            require_released()
        managed.require(binding["update_credential_id"] == credential_id
                        and binding["original_deployment_id"] != deployment.id,
                        "Exact reinstallation credential or deployment differs")
    return binding


def _context(session, deployment, credential_id):
    """Revalidate the same source under the existing client/deployment locks."""
    from .models import Client
    from .clientflow_release_security_policy import read_release_security_policy
    if getattr(deployment,"requested_by_user_id",1) is None:
        from . import clientflow_machine_install as install
        managed.require(install.bound_order(session,deployment)["authority"] == install.REINSTALL_AUTHORITY,
            "Exact machine reinstallation order required")
        require_released(machine_scope=True)
    else:
        require_released()
    policy = managed.historical_order_policy(session, deployment)
    policy = managed.policy_for_source(policy.source["target_version"])
    managed.require_order_evidence(session, deployment, policy)
    managed.require_access(session, deployment)
    managed.require_credential(session, deployment, credential_id)
    client = session.get(Client, deployment.client_id)
    managed.require_scope_binding(session, deployment, client)
    evidence = managed.require_source_evidence(session, client, policy,
        exclude_deployment_id=deployment.id)
    binding = require_bound_source(session, deployment, policy, client=client,
        credential_id=credential_id, evidence=evidence)
    managed.require(binding is not None, "Exact reinstallation order required")
    security = read_release_security_policy()
    return policy, binding, security


def _trusted_signer(policy, binding, security):
    from .clientflow_rollback_readiness import approved_source_trust, require_matching_signer
    from .clientflow_rollback_signing import configured_public_identity
    from .clientflow_managed_release_registry import release_record
    # The previously activated higher release authorized the selected rollback.
    # Older immutable targets may not contain any signing trust at all.
    record = release_record(managed.load_registry(), policy.target["target_release_id"])
    managed.require(record["snapshot"] == policy.target, "Exact reinstallation trust release differs")
    trust = approved_source_trust(record, expected_manifest_sha256=binding["manifest_sha256"])
    require_matching_signer(trust, **configured_public_identity(),
        policy_revision=security["revision"],
        minimum_safe_release_sequence=security["minimum_safe_release_sequence"],
        target_sequence=policy.target["target_release_sequence"])
    return trust


def require_activation_ready(session, deployment, credential_id):
    """Do not cross STAGED -> ACTIVATING if the exact signer cannot authorize."""
    if order_binding(session, deployment) is None:
        return
    policy, binding, security = _context(session, deployment, credential_id)
    _trusted_signer(policy, binding, security)


def require_issued(session, deployment, credential_id):
    binding = order_binding(session, deployment)
    if binding is None:
        return
    rows = managed._events(session, deployment.id, ISSUANCE_EVENT)
    managed.require(len(rows) == 1 and rows[0].credential_id == credential_id
        and binding["update_credential_id"] == credential_id
        and rows[0].payload == {"binding": binding},
        "Exact reinstallation issuance receipt missing")


def issue_for_deployment(session, *, client_id, credential_id, deployment_id):
    """Authenticated, retryable issuance; no new deployment or rollback authority.

    The first issuance receipt is committed before the HTTP response. Retries
    re-prove the same order and may renew the short lifetime without creating
    a second order or a second durable receipt. Local atomic consumption is
    the one-shot activation boundary, not the HTTP response.
    """
    from .clientflow_deployments import append_event, deployment_for_update
    from .system_control import lock_system_client
    from . import clientflow_machine_rollback as machine
    if not machine.client_protocol_enabled(client_id):
        require_released()
    lock_system_client(session, client_id)
    deployment = deployment_for_update(session, deployment_id)
    session.refresh(deployment)
    managed.require(deployment.client_id == client_id and deployment.state == "activating"
                    and deployment.completed_at is None and deployment.allow_downgrade is False,
                    "Exact reinstallation requires active authorized deployment")
    policy, binding, security = _context(session, deployment, credential_id)
    starts = managed._events(session, deployment.id, "activation_started")
    managed.require(len(starts) == 1 and starts[0].credential_id == credential_id
                    and starts[0].payload == {"previous_state": "staged"},
                    "Exact reinstallation activation proof differs")
    trust = _trusted_signer(policy, binding, security)
    now = int(time.time())
    source, target = policy.source, policy.target
    value = {"schema_version": 1, "purpose": PURPOSE, "algorithm": "Ed25519",
        "deployment_id": deployment.id, "client_id": client_id,
        "update_credential_id": credential_id,
        "rollback_operation_id": binding["rollback_operation_id"],
        "rollback_closure_sha256": binding["rollback_closure_sha256"],
        "from_release_id": source["target_release_id"], "from_sequence": source["target_release_sequence"],
        "to_release_id": target["target_release_id"], "to_sequence": target["target_release_sequence"],
        "highest_release_sequence": binding["highest_release_sequence"],
        "bundle_sha256": target["bundle_sha256"], "manifest_sha256": binding["manifest_sha256"],
        "source_tree_sha256": binding["source_tree_sha256"],
        "release_approval_reference": target["release_approval_reference"],
        "policy_revision": security["revision"],
        "minimum_safe_release_sequence": security["minimum_safe_release_sequence"],
        "issued_at": now, "not_before": now, "expires_at": now + 300}
    if deployment.requested_by_user_id is None:
        envelope = sign_reinstall_envelope(value, trust=trust, machine_scope=True)
    else:
        envelope = sign_reinstall_envelope(value, trust=trust)
    rows = managed._events(session, deployment.id, ISSUANCE_EVENT)
    if rows:
        require_issued(session, deployment, credential_id)
    else:
        append_event(session, deployment_id=deployment.id, credential_id=credential_id,
                     event_type=ISSUANCE_EVENT, payload={"binding": binding})
        session.flush()
    return {"envelope": envelope.decode("ascii")}
