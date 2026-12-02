"""Distinct signed authority for reinstallation at the exact retained high-water.

Not a rollback permit, not a generic downgrade exception. No runtime imports.
"""
import uuid
from .rollback_permit import (RollbackPermitError, RELEASE_RE, HEX_RE, KEY_RE,
    canonical_bytes, strict_load, b64_decode)

PURPOSE = "planiq.clientflow.forward-reinstall.v1"
FIELDS = frozenset({
    "schema_version", "purpose", "algorithm", "issuer_key_id", "deployment_id",
    "rollback_operation_id", "rollback_closure_sha256", "client_id", "update_credential_id",
    "from_release_id", "from_sequence", "to_release_id", "to_sequence",
    "highest_release_sequence", "bundle_sha256", "manifest_sha256",
    "source_tree_sha256", "release_approval_reference", "policy_revision",
    "minimum_safe_release_sequence", "issued_at", "not_before", "expires_at",
})


def require(condition, reason):
    if not condition:
        raise RollbackPermitError(reason)


def validate_payload(value):
    require(isinstance(value, dict) and set(value) == FIELDS, "Reinstall permit fields differ")
    require(type(value["schema_version"]) is int and value["schema_version"] == 1
            and value["purpose"] == PURPOSE and value["algorithm"] == "Ed25519",
            "Reinstall permit purpose differs")
    for field in ("deployment_id", "rollback_operation_id", "update_credential_id"):
        v = value[field]
        try:
            valid = isinstance(v, str) and str(uuid.UUID(v)) == v
        except ValueError:
            valid = False
        require(valid, "Reinstall permit identity differs")
    require(value["deployment_id"] != value["rollback_operation_id"], "Reinstall deployment must be new")
    for field in ("client_id", "from_sequence", "to_sequence", "highest_release_sequence",
                  "policy_revision", "minimum_safe_release_sequence", "issued_at", "not_before", "expires_at"):
        require(type(value[field]) is int and value[field] > 0, "Reinstall permit number differs")
    for field, seq in (("from_release_id", "from_sequence"), ("to_release_id", "to_sequence")):
        v = value[field]
        match = RELEASE_RE.fullmatch(v) if isinstance(v, str) else None
        require(match is not None and int(match.group(1)) == value[seq], "Reinstall release identity differs")
    require(value["minimum_safe_release_sequence"] <= value["from_sequence"] <
            value["to_sequence"] == value["highest_release_sequence"] <= 2147483647,
            "Reinstall must exactly reach retained high-water")
    for field in ("bundle_sha256", "manifest_sha256", "source_tree_sha256", "rollback_closure_sha256"):
        require(isinstance(value[field], str) and HEX_RE.fullmatch(value[field]), "Reinstall hash differs")
    require(isinstance(value["issuer_key_id"], str) and KEY_RE.fullmatch(value["issuer_key_id"]),
            "Reinstall signer differs")
    approval = value["release_approval_reference"]
    require(isinstance(approval, str) and 1 <= len(approval) <= 200
            and all(ord(c) >= 32 for c in approval), "Reinstall approval differs")
    require(value["issued_at"] == value["not_before"] < value["expires_at"] <= value["issued_at"]+300,
            "Reinstall permit lifetime differs")


def parse_envelope(raw):
    outer = strict_load(raw)
    require(set(outer) == {"payload", "signature_b64"}, "Reinstall envelope differs")
    validate_payload(outer["payload"])
    return outer["payload"], b64_decode(outer["signature_b64"], 64)
