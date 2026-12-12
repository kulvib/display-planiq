import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from fastapi import HTTPException
from starlette.requests import Request

from service1 import clientflow_machine_browser_identity as identity
from service1.routers import clientflow_successor_evidence as endpoint

HEAD = "a" * 40
SCOPE = {"runtime_commit": HEAD, "source_commit": "b" * 40,
         "release_id": "clientflow-1.4.15-seq-1265", "client_id": 3, "epoch": "c" * 64}


@pytest.fixture
def scope(monkeypatch):
    monkeypatch.setattr(identity, "_pending", None)
    monkeypatch.setattr(identity, "current_scope", lambda commit: dict(SCOPE))
    return dict(SCOPE)


def caller(token="token"):
    return identity.caller({"sha": HEAD, "run_id": "123", "exp": int(time.time()) + 300}, token)


def new_key():
    key = Ed25519PrivateKey.generate()
    return key, key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw).hex()


def signature(key, doc):
    return key.sign(identity.DOMAIN + identity.canonical(doc)).hex()


def test_key_is_single_use_and_never_grants_human_or_release_authority(scope):
    actor = caller()
    key, public = new_key()
    doc = identity.issue(actor, public)
    assert doc["scope"] == scope
    assert doc["public_key"] == public
    assert 0 < doc["expires_at"] - int(time.time()) <= identity.TTL_SECONDS
    assert "token_sha256" not in doc
    with pytest.raises(identity.Busy):
        identity.issue(actor, public)
    with pytest.raises(identity.Denied):
        identity.verify({**actor, "token_sha256": "f" * 64}, doc["nonce"], signature(key, doc))
    result = identity.verify(actor, doc["nonce"], signature(key, doc))
    assert result == {"schema_version": 1, "scope": scope, "key_possession_verified": True,
                      "human_session_created": False, "browser_qualification": False,
                      "deployment_authorized": False, "promotion_authorized": False}
    with pytest.raises(identity.Denied):
        identity.verify(actor, doc["nonce"], signature(key, doc))


def test_wrong_key_consumed_and_epoch_change_never_verifies(scope, monkeypatch):
    actor = caller()
    key, public = new_key()
    other, _ = new_key()
    doc = identity.issue(actor, public)
    with pytest.raises(identity.Denied):
        identity.verify(actor, doc["nonce"], signature(other, doc))
    with pytest.raises(identity.Denied):
        identity.verify(actor, doc["nonce"], signature(key, doc))
    doc = identity.issue(actor, public)
    monkeypatch.setattr(identity, "current_scope", lambda commit: {**scope, "epoch": "d" * 64})
    with pytest.raises(identity.Pending):
        identity.verify(actor, doc["nonce"], signature(key, doc))
    assert identity._pending is None


def test_expired_challenge_denied(scope, monkeypatch):
    now = int(time.time())
    monkeypatch.setattr(identity.time, "time", lambda: now)
    actor = caller()
    key, public = new_key()
    doc = identity.issue(actor, public)
    monkeypatch.setattr(identity.time, "time", lambda: doc["expires_at"])
    with pytest.raises(identity.Denied):
        identity.verify(actor, doc["nonce"], signature(key, doc))
    assert identity._pending is None


def test_dedicated_oidc_scope_only_and_no_caller_selected_client(scope, monkeypatch):
    signing = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    monkeypatch.setattr(endpoint, "_key", lambda kid: signing.public_key())
    monkeypatch.setattr(endpoint, "IS_PRODUCTION", True)
    monkeypatch.setenv("RENDER_GIT_COMMIT", HEAD)
    now = int(time.time())
    claims = {"iss": endpoint.ISSUER, "aud": endpoint.RUNNER_AUDIENCE,
              "sub": "repo:" + endpoint.REPOSITORY + ":ref:refs/heads/main",
              "repository": endpoint.REPOSITORY, "repository_id": endpoint.REPOSITORY_ID,
              "ref": "refs/heads/main", "workflow_ref": endpoint.QUALIFICATION_WORKFLOW_REF,
              "sha": HEAD, "workflow_sha": HEAD, "runner_environment": "github-hosted",
              "event_name": "schedule", "run_id": "123", "iat": now, "nbf": now, "exp": now + 300}

    def request(value):
        token = jwt.encode(value, signing, algorithm="RS256", headers={"kid": "test-key"})
        return Request({"type": "http", "headers": [(b"authorization", ("Bearer " + token).encode())]})

    key, public = new_key()
    body = endpoint.RunnerKeyRequest(public_key=public)
    for change in ({"aud": endpoint.AUDIENCE}, {"aud": endpoint.QUALIFICATION_AUDIENCE},
                   {"workflow_ref": endpoint.WORKFLOW_REF}, {"ref": "refs/heads/feature"}):
        with pytest.raises(HTTPException) as denied:
            endpoint.runner_challenge(body, request({**claims, **change}))
        assert denied.value.status_code == 401
    with pytest.raises(HTTPException) as mismatched:
        endpoint.runner_challenge(body, request({**claims, "sha": "d" * 40, "workflow_sha": "d" * 40}))
    assert mismatched.value.status_code == 409
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        endpoint.RunnerKeyRequest(public_key=public, client_id=3)
    response = endpoint.runner_challenge(body, request(claims))
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    import json
    doc = json.loads(response.body)
    proof = endpoint.RunnerProofRequest(nonce=doc["nonce"], signature=signature(key, doc))
    verified = endpoint.runner_verify(proof, request(claims))
    assert json.loads(verified.body)["key_possession_verified"] is True
