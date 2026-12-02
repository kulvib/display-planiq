"""Exercise the actual bounded trust reader and registered reverse edges."""
import hashlib
import io
import json
import tarfile

import pytest

from clientflow_release_format.archive import FileRegion
from clientflow_release_format.rollback_permit import (
    ED25519_SPKI_PREFIX, RollbackPermitError, b64_encode, parse_rollback_trust,
)
from service1.clientflow_managed_release_registry import load_registry, RegistryDenied
from service1.clientflow_rollback_readiness import (
    registered_reverse_edge, read_payload_trust, require_matching_signer,
)


def trust_document():
    public = bytes.fromhex("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
    key = {"key_id": hashlib.sha256(ED25519_SPKI_PREFIX + public).hexdigest()[:32],
           "public_key_b64": b64_encode(public), "min_policy_revision": 2,
           "minimum_safe_release_sequence": 1252}
    return {"schema_version": 1, "enabled": True, "keys": [key]}


def test_current_ordinary_edge_excludes_archived_qualification():
    registry = load_registry()
    active = registry["active"]
    source, target = registered_reverse_edge(registry,
        source_id=active["target_release_id"], target_id=active["source_release_id"])
    assert source["snapshot"]["target_release_id"] == active["target_release_id"]
    assert target["snapshot"]["target_release_id"] == active["source_release_id"]
    for archived in registry["archived_qualification_ids"]:
        with pytest.raises(RegistryDenied):
            registered_reverse_edge(registry, source_id=active["target_release_id"], target_id=archived)
    with pytest.raises(RegistryDenied):
        registered_reverse_edge(registry, source_id=active["source_release_id"], target_id=active["target_release_id"])


@pytest.mark.parametrize("kind", ["valid", "disabled", "duplicate", "oversize", "link", "writable", "missing"])
def test_trust_is_read_from_exact_pinned_payload(tmp_path, kind):
    document = trust_document()
    if kind == "disabled":
        document = {"schema_version": 1, "enabled": False, "keys": []}
    raw = json.dumps(document).encode()
    if kind == "oversize":
        raw += b" " * 4096
    path = tmp_path / "payload.tar"
    with tarfile.open(path, "w") as archive:
        for _ in range(2 if kind == "duplicate" else 0 if kind == "missing" else 1):
            item = tarfile.TarInfo("payload/release/rollback-trust.json")
            item.mode = 0o666 if kind == "writable" else 0o444
            if kind == "link":
                item.type = tarfile.SYMTYPE
                item.linkname = "/etc/passwd"
                archive.addfile(item)
            else:
                item.size = len(raw)
                archive.addfile(item, io.BytesIO(raw))
    with path.open("rb") as handle:
        payload = FileRegion(handle.fileno(), 0, path.stat().st_size)
        if kind in {"valid", "disabled"}:
            assert read_payload_trust(payload, "payload") == document
        else:
            with pytest.raises(RollbackPermitError):
                read_payload_trust(payload, "payload")


def test_matching_signer_does_not_authorize_untrusted_key_or_unsafe_target():
    trust = parse_rollback_trust(json.dumps(trust_document()).encode())
    key = trust["keys"][0]
    args = {"key_id": key["key_id"], "public_key_b64": key["public_key_b64"],
            "policy_revision": 2, "minimum_safe_release_sequence": 1252, "target_sequence": 1252}
    assert require_matching_signer(trust, **args) == key
    for delta in ({"policy_revision": 1}, {"minimum_safe_release_sequence": 1251},
                  {"target_sequence": 1251}, {"key_id": "0"*32}, {"public_key_b64": "other"}):
        with pytest.raises(RollbackPermitError):
            require_matching_signer(trust, **(args | delta))
    with pytest.raises(RollbackPermitError):
        require_matching_signer({"schema_version":1,"enabled":False,"keys":[]}, **args)


def test_shared_parser_rejects_duplicate_and_zero_key():
    with pytest.raises(RollbackPermitError, match="dubleret"):
        parse_rollback_trust(b'{"schema_version":1,"enabled":true,"enabled":false,"keys":[]}')
    trust = trust_document()
    raw = bytes(32)
    trust["keys"][0]["public_key_b64"] = b64_encode(raw)
    trust["keys"][0]["key_id"] = hashlib.sha256(ED25519_SPKI_PREFIX + raw).hexdigest()[:32]
    with pytest.raises(RollbackPermitError):
        parse_rollback_trust(json.dumps(trust).encode())



def test_signer_diagnostic_cannot_enable_signing(monkeypatch):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, PrivateFormat, NoEncryption
    import base64
    from service1.clientflow_rollback_signing import configured_public_identity, sign_permit, RollbackSigningUnavailable
    key = Ed25519PrivateKey.generate()
    monkeypatch.setenv("CLIENTFLOW_SIGNED_ROLLBACK_ENABLED", "false")
    monkeypatch.setenv("CLIENTFLOW_ROLLBACK_SIGNING_KEY_PEM_B64", base64.b64encode(
        key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())).decode("ascii"))
    identity = configured_public_identity()
    assert set(identity) == {"key_id", "public_key_b64"}
    with pytest.raises(RollbackSigningUnavailable):
        sign_permit({})


def test_rollback_preview_without_approved_client_is_never_authority():
    from service1.clientflow_rollback_readiness import review_managed_rollback
    class Session:
        def get(self, model, key):
            return None
    result = review_managed_rollback(Session(), client_id=3)
    assert result["checks"] == [{"id":"approved_client","verified":False}]
    assert result["source"] is None and result["target"] is None
    assert result["rollback_authorized"] is False
    assert result["local_predecessor_verified"] is False
    assert result["execution_claim_verified"] is False



def test_managed_signer_is_separate_from_legacy_flag(monkeypatch):
    from service1.clientflow_rollback_signing import managed_signing_enabled, MANAGED_SIGNING_FLAG
    monkeypatch.setenv("CLIENTFLOW_SIGNED_ROLLBACK_ENABLED", "false")
    monkeypatch.delenv(MANAGED_SIGNING_FLAG, raising=False)
    assert managed_signing_enabled() is False
    monkeypatch.setenv(MANAGED_SIGNING_FLAG, "true")
    assert managed_signing_enabled() is True
    monkeypatch.setenv("CLIENTFLOW_SIGNED_ROLLBACK_ENABLED", "true")
    assert managed_signing_enabled() is False


@pytest.mark.parametrize("match", [True, False])
def test_source_trust_checks_reported_manifest_on_same_verified_handle(monkeypatch, tmp_path, match):
    monkeypatch.setenv("CLIENTFLOW_RELEASE_ARTIFACT_DIR", str(tmp_path))
    from types import SimpleNamespace
    from service1 import clientflow_rollback_readiness as readiness
    from service1.clientflow_local_retention_review import digest
    from service1.clientflow_managed_release_registry import release_record
    registry = load_registry()
    record = release_record(registry, registry["active"]["target_release_id"])
    snap = record["snapshot"]
    # The real path guard runs before our synthetic archive verifier.
    # Supply a regular, nonempty, non-writable-to-group/others fixture.
    artifact_path = tmp_path / (snap["target_release_id"] + ".tar")
    artifact_path.write_bytes(b"fixture")
    artifact_path.chmod(0o600)
    manifest = {"payload": {"root": "payload"}}
    payload = object()
    handle = io.BytesIO(b"fixture")
    calls = []
    def open_once(path, **kwargs):
        assert path == artifact_path and path.read_bytes() == b"fixture"
        calls.append("open")
        return manifest, payload, snap["bundle_size"], snap["bundle_sha256"], handle
    monkeypatch.setattr(readiness, "open_verified_bundle_structure", open_once)
    monkeypatch.setattr(readiness, "_validate_open_artifact_file", lambda h: None)
    monkeypatch.setattr(readiness, "_artifact_from_verified_bundle", lambda *args, **kwargs: SimpleNamespace(
        release_id=snap["target_release_id"], version=snap["target_version"],
        release_sequence=snap["target_release_sequence"], bundle_size=snap["bundle_size"],
        bundle_sha256=snap["bundle_sha256"], approval_reference=snap["release_approval_reference"],
        candidate_sha256=snap["release_candidate_sha256"], source_commit=snap["source_commit"]))
    def trust(region, root):
        assert region is payload and root == "payload" and not handle.closed
        calls.append("trust")
        return trust_document()
    monkeypatch.setattr(readiness, "read_payload_trust", trust)
    if match:
        assert readiness.approved_source_trust(record, expected_manifest_sha256=digest(manifest)) == trust_document()
        assert calls == ["open", "trust"]
    else:
        with pytest.raises(RegistryDenied):
            readiness.approved_source_trust(record, expected_manifest_sha256="0"*64)
        assert calls == ["open"]
    assert handle.closed
