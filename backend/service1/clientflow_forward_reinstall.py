"""Read-only central eligibility and isolated signing boundary for exact reentry.

No route or deployment admission calls this module yet. Reinstallation is
hard closed until the new client protocol and durable consumption/recovery
have been independently accepted.
"""
from clientflow_release_format.forward_reinstall_permit import validate_payload, canonical_bytes
from clientflow_release_format.rollback_permit import b64_encode
from . import clientflow_managed_rollout as managed

REINSTALL_PROTOCOL_RELEASED = False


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
    evidence = reference[policy.target["target_release_id"]]
    managed.require(evidence["snapshot"] == policy.target, "Exact reinstallation archive differs")
    return {"rollback_operation_id": row.id, "rollback_closure_sha256": summary["closure_sha256"],
            "highest_release_sequence": installation["highest_release_sequence"],
            "manifest_sha256": evidence["manifest_sha256"],
            "source_tree_sha256": evidence["source_tree_sha256"],
            "deployment_authorized": False}


def sign_reinstall_envelope(payload, *, trust):
    """Separate purpose, fail closed. Only a future bound issuer may call."""
    from . import clientflow_rollback_signing as signing
    from .clientflow_rollback_readiness import require_matching_signer
    if REINSTALL_PROTOCOL_RELEASED is not True or not signing.managed_signing_enabled():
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
