"""Dedicated server-side Ed25519 rollback signing identity; never use update client keys."""
from __future__ import annotations
import base64
import hashlib
import os
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import load_pem_private_key, Encoding, PublicFormat
from clientflow_release_format.rollback_permit import b64_encode, canonical_bytes, validate_payload

class RollbackSigningUnavailable(RuntimeError):
    pass


def enabled() -> bool:
    flag = os.environ.get("CLIENTFLOW_SIGNED_ROLLBACK_ENABLED", "false").strip().lower()
    if flag not in {"true", "false"}:
        raise RollbackSigningUnavailable("Rollback-featureflag er ugyldigt")
    return flag == "true"


def _configured_key():
    # Reading configuration for a diagnostic does not authorize signing.
    raw = os.environ.get("CLIENTFLOW_ROLLBACK_SIGNING_KEY_PEM_B64", "")
    if not 1 <= len(raw) <= 8192:
        raise RollbackSigningUnavailable("Rollback-signeringsnøglen er ikke konfigureret")
    try:
        key = load_pem_private_key(base64.b64decode(raw, validate=True), password=None)
    except (ValueError, TypeError, base64.binascii.Error) as exc:
        raise RollbackSigningUnavailable("Rollback-signeringsnøglen er ugyldig") from exc
    if not isinstance(key, Ed25519PrivateKey):
        raise RollbackSigningUnavailable("Rollback-signeringsnøglen skal være Ed25519")
    der = key.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
    return key, hashlib.sha256(der).hexdigest()[:32]


def _signing_key():
    if not enabled():
        raise RollbackSigningUnavailable("Signeret rollback er ikke aktiveret")
    return _configured_key()


def configured_public_identity() -> dict:
    key, key_id = _configured_key()
    raw = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return {"key_id": key_id, "public_key_b64": b64_encode(raw)}


def sign_permit(payload: dict) -> tuple[str, str]:
    key, key_id = _signing_key()
    payload = dict(payload, issuer_key_id=key_id)
    validate_payload(payload)
    signature = key.sign(canonical_bytes(payload))
    return canonical_bytes({"payload": payload, "signature_b64": b64_encode(signature)}).decode("ascii"), key_id



MANAGED_SIGNING_FLAG = "CLIENTFLOW_MANAGED_ROLLBACK_SIGNING_ENABLED"


def managed_signing_enabled() -> bool:
    # The unmounted legacy issuer must remain disabled even when the new
    # authority is eventually opened. Invalid flag values deny all.
    value = os.environ.get(MANAGED_SIGNING_FLAG, "false").strip().lower()
    if value not in {"true", "false"}:
        raise RollbackSigningUnavailable("Managed rollback-featureflag er ugyldigt")
    return value == "true" and not enabled()


def machine_signing_enabled() -> bool:
    # Keep the legacy issuer closed; only internal exact machine callers use
    # the configured signer when the ordinary managed protocol is closed.
    return not enabled()


def _require_machine_payload(payload, *, reinstall=False):
    from . import clientflow_machine_rollback as machine
    from . import clientflow_machine_install as install
    if not machine.protocol_enabled():
        raise RollbackSigningUnavailable("Exact machine signing protocol not released")
    policy = install.current_install_policy()
    client_id = payload.get("client_id")
    try:
        if install.fleet_scope(policy) is not None:
            from .clientflow_managed_release_registry import release_record
            from . import clientflow_managed_rollout as managed
            lower_id = payload.get("from_release_id" if reinstall else "to_release_id")
            lower = release_record(managed.load_registry(), lower_id)["snapshot"]
            policy = install.current_install_policy(lower["target_version"])
        scope = install._scope(policy, client_id)
        if scope.get("fleet"):
            install.require_current_scope(policy)
    except (ValueError, KeyError, TypeError) as exc:
        raise RollbackSigningUnavailable("Exact machine signing scope differs") from exc
    source, target = (policy.source, policy.target) if reinstall else (policy.target, policy.source)
    expected = (source["target_release_id"], source["target_release_sequence"],
                target["target_release_id"], target["target_release_sequence"], target["bundle_sha256"])
    actual = (payload.get("from_release_id"),payload.get("from_sequence"),
        payload.get("to_release_id"),payload.get("to_sequence"),payload.get("bundle_sha256"))
    if (type(client_id) is not int or client_id <= 0
            or (not scope.get("fleet") and client_id != install.CLIENT_ID)
            or actual != expected):
        raise RollbackSigningUnavailable("Exact machine signing scope differs")


def sign_managed_permit(payload: dict, *, trust: dict, machine_scope=False) -> tuple[str, str]:
    from .clientflow_rollback_readiness import require_matching_signer
    if machine_scope:
        _require_machine_payload(payload)
    elif not managed_signing_enabled():
        raise RollbackSigningUnavailable("Managed rollback-signering er ikke aktiveret")
    key, key_id = _configured_key()
    raw = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    require_matching_signer(trust, key_id=key_id, public_key_b64=b64_encode(raw),
        policy_revision=payload["policy_revision"],
        minimum_safe_release_sequence=payload["minimum_safe_release_sequence"],
        target_sequence=payload["to_sequence"])
    payload = dict(payload, issuer_key_id=key_id)
    validate_payload(payload)
    signature = key.sign(canonical_bytes(payload))
    return canonical_bytes({"payload":payload,"signature_b64":b64_encode(signature)}).decode("ascii"), key_id


def verify_managed_signature(payload: dict, signature: bytes, *, machine_scope=False) -> None:
    from cryptography.exceptions import InvalidSignature
    if machine_scope:
        _require_machine_payload(payload)
    elif not managed_signing_enabled():
        raise RollbackSigningUnavailable("Managed rollback-signering er ikke aktiveret")
    key, key_id = _configured_key()
    if payload["issuer_key_id"] != key_id:
        raise RollbackSigningUnavailable("Managed rollback-signer er ændret")
    try:
        key.public_key().verify(signature, canonical_bytes(payload))
    except InvalidSignature as exc:
        raise RollbackSigningUnavailable("Managed rollback-signatur er ugyldig") from exc
