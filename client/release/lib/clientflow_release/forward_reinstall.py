"""Offline verification of distinct high-water reinstallation authorization.

No mutation and no standalone activation authority. Future controller must
persist one-shot consumption under the exact deployment lock and resume
only that durable transaction. This verifier never relaxes stage_bundle.
"""
from clientflow_release_format.forward_reinstall_permit import parse_envelope, require
from clientflow_release_format.rollback_permit import b64_decode
from . import rollback_verifier as verifier
from .filesystem import load_secure_json
from .local_retention import _bounded_source_tree, _manifest
from . import transaction as txn
from .forward_reinstall_closure import require_closed_receipt


def verify_reinstall(layout, state, *, deployment_id, permit_file, expected_target,
                     expected_bundle_sha256, expected_approval):
    require(permit_file.is_absolute(), "Reinstall permit must be root-protected absolute file")
    raw = verifier._regular_file(permit_file, max_bytes=8192, forbidden=0o077)
    return _verify_raw(layout, state, raw=raw, deployment_id=deployment_id,
        expected_target=expected_target, expected_bundle_sha256=expected_bundle_sha256,
        expected_approval=expected_approval)


def _verify_raw(layout, state, *, raw, deployment_id, expected_target,
                expected_bundle_sha256, expected_approval, resume=False):
    payload, signature = parse_envelope(raw)
    src, dst = payload["from_release_id"], payload["to_release_id"]
    identity = load_secure_json(layout.path("/etc/clientflow/update/credential.json"), max_bytes=4096)
    require(type(identity.get("client_id")) is int and payload["client_id"] == identity["client_id"]
            and payload["update_credential_id"] == identity.get("credential_id")
            and payload["deployment_id"] == deployment_id
            and dst == expected_target and payload["bundle_sha256"] == expected_bundle_sha256
            and payload["release_approval_reference"] == expected_approval,
            "Reinstall identity or expected deployment differs")
    intent = state.get("activation_intent")
    if resume:
        require(state.get("forward_reinstall_activation") == {
                    "deployment_id":deployment_id, "envelope":raw.decode("ascii")}
                and isinstance(intent, dict)
                and intent.get("release_id") == dst and intent.get("previous_release_id") == src
                and intent.get("release_approval_reference") == expected_approval
                and intent.get("manual_rollback_permit_id") is None
                and state.get("staged_release_id") == dst,
                "Reinstall resume requires exact atomically consumed intent")
    else:
        now = verifier._time_verified(layout)
        require(payload["not_before"] <= now < payload["expires_at"], "Reinstall permit expired")
        require(intent is None, "Reinstall must not adopt another activation intent")
    installed = state.get("installed", {})
    source, target = installed.get(src), installed.get(dst)
    require(state.get("active_release_id") == src
            and txn._read_active_release_id(layout) in ({src,dst} if resume else {src})
            and state.get("previous_release_id") == dst
            and state.get("highest_release_sequence") == payload["highest_release_sequence"]
            and state.get("retention_intent") is None
            and state.get("staged_release_id") in (None, dst)
            and state.get("used_rollback_permits", {}).get(payload["rollback_operation_id"]) == src
            and not state.get("rollback_reports", {})
            and isinstance(source, dict) and isinstance(target, dict)
            and source.get("release_sequence") == payload["from_sequence"]
            and target.get("release_sequence") == payload["to_sequence"]
            and target.get("bundle_sha256") == payload["bundle_sha256"]
            and target.get("manifest_sha256") == payload["manifest_sha256"]
            and target.get("release_approval_reference") == expected_approval,
            "Reinstall local rollback history or package differs")
    require_closed_receipt(layout, payload)
    root = layout.releases / dst
    import os
    manifest = _manifest(root, target, dst, owner=os.geteuid())
    txn._validate_prepared_release_tree(root, manifest)
    require(_bounded_source_tree(root) == payload["source_tree_sha256"], "Reinstall source tree differs")
    txn._verify_prepared_runtime_seal(root, target)
    # Trust is inherited from the previously active, retained higher release
    # that authorized the selected rollback, not from an older unsigned target.
    # The exact prior installation, closure and sealed tree were checked above.
    from .local_retention import _trusted
    _trusted(root, owner=os.geteuid(), directory=True)
    _trusted(root / "release", owner=os.geteuid(), directory=True)
    trust = verifier._trust(layout, dst)
    key = next((k for k in trust["keys"] if k["key_id"] == payload["issuer_key_id"]), None)
    require(trust["enabled"] and key is not None, "Reinstall signer not pinned")
    verifier._verify_signature(payload, signature, b64_decode(key["public_key_b64"], 32))
    require(payload["policy_revision"] >= key["min_policy_revision"]
            and payload["minimum_safe_release_sequence"] >= key["minimum_safe_release_sequence"],
            "Reinstall violates pinned policy")
    return payload
