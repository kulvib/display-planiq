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
    monkeypatch.setattr(identity, "_verified", None)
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
    lease = result.pop("lease")
    assert lease["max_reads"] == 2 and 0 < lease["expires_at"] - int(time.time()) <= identity.READ_TTL_SECONDS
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


def projection_fixture(now, **values):
    from service1.clientflow_machine_browser_projection import history_digest, release_surface_digest
    history={"updates":[],"rollbacks":[]}
    release={"history":history,"history_sha256":history_digest(history),"client":{"id":3}}
    release["surface_sha256"]=release_surface_digest(release)
    return {**values, "control": {"presence": {"status": {"status_reported_at": now.isoformat()}}},
            "release":release}


def test_projection_reads_are_signed_sequential_bounded_and_epoch_scoped(scope, monkeypatch):
    from contextlib import contextmanager
    from service1 import clientflow_machine_browser_projection as projection
    from datetime import datetime, timezone

    @contextmanager
    def live(commit):
        assert commit == HEAD
        yield None, None, None, None, dict(scope), datetime.now(timezone.utc)

    monkeypatch.setattr(identity, "live_scope", live)
    calls = []
    monkeypatch.setattr(projection, "observe", lambda *args, **kwargs: calls.append(1) or projection_fixture(kwargs["now"], read=True))
    actor = caller()
    key, public = new_key()
    doc = identity.issue(actor, public)
    lease = identity.verify(actor, doc["nonce"], signature(key, doc))["lease"]

    def signed(sequence):
        return key.sign(identity.READ_DOMAIN + identity.canonical(
            {"lease": lease, "scope": SCOPE, "operation": "read_administration", "sequence": sequence})).hex()

    with pytest.raises(identity.Denied):
        identity.read_projection(HEAD, lease["id"], 2, signed(2))
    with pytest.raises(identity.Denied):
        identity.read_projection(HEAD, lease["id"], 1, "0" * 128)
    assert not calls
    value = identity.read_projection(HEAD, lease["id"], 1, signed(1))
    assert value["projection"]["read"] is True and value["schema_version"] == 4 and value["browser_qualification"] is False
    with pytest.raises(identity.Denied):
        identity.read_projection(HEAD, lease["id"], 1, signed(1))
    scope["epoch"] = "d" * 64
    with pytest.raises(identity.Pending):
        identity.read_projection(HEAD, lease["id"], 2, signed(2))
    assert calls == [1] and identity._verified is None


def test_read_endpoint_rejects_normal_user_and_untrusted_origin(monkeypatch):
    monkeypatch.setattr(endpoint, "IS_PRODUCTION", True)
    monkeypatch.setenv("RENDER_GIT_COMMIT", HEAD)
    body = endpoint.RunnerReadRequest(lease_id="a" * 64, sequence=1, signature="b" * 128)
    for headers in ([], [(b"origin", b"https://other.example")],
        [(b"origin", b"https://display.planiq.dk"), (b"cookie", b"refresh_token=test")],
        [(b"origin", b"https://display.planiq.dk"), (b"authorization", b"Bearer test")]):
        with pytest.raises(HTTPException) as denied:
            endpoint.runner_read_administration(body, Request({"type":"http","headers":headers}))
        assert denied.value.status_code == 403


def test_final_receipt_binds_actual_server_responses_and_original_oidc(scope, monkeypatch):
    from contextlib import contextmanager
    from datetime import datetime, timezone, timedelta
    from hashlib import sha256
    from fastapi.responses import JSONResponse
    from service1 import clientflow_machine_browser_projection as projection
    from service1 import clientflow_machine_browser_read_receipt as receipt

    stamps = iter([datetime.now(timezone.utc)-timedelta(seconds=23),
                   datetime.now(timezone.utc)-timedelta(seconds=1),
                   datetime.now(timezone.utc)])
    @contextmanager
    def live(commit, *, journal=False, journal_client_id=None, journal_expires_at=None):
        assert commit == HEAD
        if journal:
            assert journal_client_id == SCOPE["client_id"]
            assert journal_expires_at == lease["expires_at"]
        else:
            assert journal_client_id is journal_expires_at is None
        yield None, None, None, None, dict(scope), next(stamps)

    monkeypatch.setattr(identity, "live_scope", live)
    monkeypatch.setattr(projection, "observe", lambda *args, **kwargs: projection_fixture(kwargs["now"], name="Ærlig øvelse"))
    recorded = []
    monkeypatch.setattr(projection,"observe_release_surface",lambda *a,**k:projection_fixture(kwargs_now())["release"])
    def kwargs_now():
        return datetime.now(timezone.utc)
    monkeypatch.setattr(receipt, "record", lambda *args, **kwargs: recorded.append((args, kwargs)) or
                        {"isolated_automatic_refresh_verified": True,"machine_order_history_rendered_verified":True,
                         "machine_release_surface_rendered_verified":True})
    actor = caller()
    key, public = new_key()
    doc = identity.issue(actor, public)
    lease = identity.verify(actor, doc["nonce"], signature(key, doc))["lease"]

    def read(sequence):
        signed = {"lease":lease,"scope":SCOPE,"operation":"read_administration","sequence":sequence}
        proof = key.sign(identity.READ_DOMAIN+identity.canonical(signed)).hex()
        return identity.read_projection(HEAD,lease["id"],sequence,proof)

    from service1 import clientflow_qualification_evidence_snapshot as snapshot
    cleared = []
    monkeypatch.setattr(snapshot, "clear", lambda: cleared.append(True))
    first = read(1)
    # Reproduce the maintenance pass between the two one-use signed reads.
    assert identity.begin_observer_refresh() is False
    assert not cleared and identity._verified["next_sequence"] == 2
    report = {"schema_version":4,"scope":dict(scope),"run_id":actor["run_id"],
              "lease_sha256":sha256(lease["id"].encode("ascii")).hexdigest(),
              "response_sha256":[sha256(JSONResponse(first).body).hexdigest(),"f"*64],
              "rendered_read_pair":True,"fleet_search_round_trip":True,"automatic_refresh_verified":True,
              "machine_history_rendered":True,"machine_history_sha256":first["projection"]["release"]["history_sha256"],
              "release_surface_rendered":True,"release_surface_sha256":first["projection"]["release"]["surface_sha256"]}

    def finalize(value=report, who=actor):
        sig = key.sign(receipt.DOMAIN_V4+identity.canonical(value)).hex()
        return identity.finalize(who,value,sig)

    with pytest.raises(identity.Denied):
        finalize()
    second = read(2)
    assert identity.begin_observer_refresh() is False and not cleared
    with pytest.raises(identity.Denied):
        finalize()
    report["response_sha256"][1] = sha256(JSONResponse(second).body).hexdigest()
    with pytest.raises(identity.Denied):
        finalize(who={**actor,"token_sha256":"a"*64})
    with pytest.raises(identity.Denied):
        identity.finalize(actor,report,"0"*128)
    assert not recorded
    result = finalize()
    assert identity.begin_observer_refresh() is True and cleared == [True]
    assert len(recorded) == 1
    assert result["isolated_browser_read_receipt_verified"] is True
    assert result["isolated_automatic_refresh_verified"] is True
    assert result["machine_order_history_rendered_verified"] is True
    assert result["machine_release_surface_rendered_verified"] is True
    assert result["browser_qualification"] is result["physical_qualification"] is False
    assert result["promotion_authorized"] is result["deployment_authorized"] is False
    assert len(recorded)==1 and recorded[0][0][2]==report
    with pytest.raises(identity.Denied):
        finalize()
    assert identity._verified is None


@pytest.mark.parametrize("fresh", [False, True])
def test_second_read_requires_elapsed_time_and_new_durable_status(scope, monkeypatch, fresh, caplog):
    from contextlib import contextmanager
    from datetime import datetime, timezone, timedelta
    from service1 import clientflow_machine_browser_projection as projection

    start = datetime.now(timezone.utc)-timedelta(seconds=25)
    end = start+timedelta(seconds=21 if not fresh else 1)
    times = iter((start,end))

    @contextmanager
    def live(commit):
        yield None, None, None, None, dict(scope), next(times)

    monkeypatch.setattr(identity,"live_scope",live)
    monkeypatch.setattr(projection,"observe",lambda *a,**kw:
        projection_fixture(kw["now"] if fresh else start))
    actor=caller()
    key,public=new_key()
    doc=identity.issue(actor,public)
    lease=identity.verify(actor,doc["nonce"],signature(key,doc))["lease"]

    def read(sequence):
        signed={"lease":lease,"scope":scope,"operation":"read_administration","sequence":sequence}
        return identity.read_projection(HEAD,lease["id"],sequence,
            key.sign(identity.READ_DOMAIN+identity.canonical(signed)).hex())

    read(1)
    with caplog.at_level("INFO"), pytest.raises(identity.Pending):
        read(2)
    assert identity._verified is None
    assert "machine_browser_read_pending phase=automatic_refresh_advance sequence=2" in caplog.text


@pytest.mark.parametrize("outcome", ["once", "twice", "expired", "post_yield", "disconnect"])
def test_journal_scope_retry_is_prewrite_bounded_and_never_reenters_consumer(monkeypatch, outcome):
    from contextlib import contextmanager
    from sqlalchemy.exc import DBAPIError

    events = []
    tick = [1_000]
    monkeypatch.setattr(identity.time, "time", lambda: tick[0])

    @contextmanager
    def transaction(commit, *, journal, journal_client_id):
        assert (commit, journal, journal_client_id) == (HEAD, True, 3)
        events.append("enter")
        try:
            n = events.count("enter")
            if outcome in {"once", "twice", "expired"} and (n == 1 or outcome == "twice"):
                if outcome == "expired":
                    tick[0] = 1_030
                raise identity._ClientLockConflict("fixture prewrite conflict")
            if outcome == "disconnect":
                raise DBAPIError("select", {}, RuntimeError("fixture"), connection_invalidated=True)
            yield "transaction"
            if outcome == "post_yield":
                raise identity._ClientLockConflict("fixture uncertain commit")
        finally:
            events.append("exit")

    monkeypatch.setattr(identity, "_live_scope_once", transaction)
    def consume():
        with identity.live_scope(HEAD, journal=True, journal_client_id=3,
                                 journal_expires_at=1_030) as txn:
            assert txn == "transaction"
            events.append("journal")

    if outcome == "once":
        consume()
        assert events == ["enter", "exit", "enter", "journal", "exit"]
    else:
        error = DBAPIError if outcome == "disconnect" else identity.Pending
        with pytest.raises(error):
            consume()
        expected = {
            "twice": ["enter", "exit", "enter", "exit"],
            "expired": ["enter", "exit"],
            "post_yield": ["enter", "journal", "exit"],
            "disconnect": ["enter", "exit"],
        }
        assert events == expected[outcome]


@pytest.mark.parametrize("code,invalidated,retryable", [
    ("40001", False, True), ("40001", True, False), ("55P03", False, False),
    ("57014", False, False), ("40P01", False, False), ("08006", False, False),
])
def test_journal_lock_classifies_only_definite_serialization_failure(code, invalidated, retryable):
    from sqlalchemy.exc import DBAPIError
    class DriverError(Exception):
        pgcode = code
    error = DBAPIError("select", {}, DriverError(), connection_invalidated=invalidated)
    def lock(*_):
        raise error
    with pytest.raises(identity._ClientLockConflict if retryable else DBAPIError):
        identity._lock_journal_client(object(), 3, lock)


def test_observation_never_clears_during_challenge_or_transaction(scope, monkeypatch):
    from service1 import clientflow_qualification_evidence_snapshot as snapshot
    from service1 import main
    cleared = []
    monkeypatch.setattr(snapshot, "_refresh_requested", False)
    monkeypatch.setattr(snapshot, "clear", lambda: cleared.append(True))
    with identity._lock:
        main.observe_machine_qualification_once()
        assert snapshot.take_refresh_request() is True
    actor = caller()
    key, public = new_key()
    doc = identity.issue(actor, public)
    main.observe_machine_qualification_once()
    main.observe_machine_qualification_once()
    assert snapshot.take_refresh_request() is True
    assert snapshot.take_refresh_request() is False
    assert cleared == []
    lease = identity.verify(actor, doc["nonce"], signature(key, doc))["lease"]
    monkeypatch.setattr(time, "time", lambda: lease["expires_at"])
    assert identity.begin_observer_refresh() and cleared == [True]


def test_unused_challenge_cannot_hold_expired_snapshot(scope, monkeypatch):
    from service1 import clientflow_qualification_evidence_snapshot as snapshot
    monkeypatch.setattr(snapshot, "_snapshot", object())
    _, public = new_key()
    doc = identity.issue(caller(), public)
    assert identity.begin_observer_refresh() is False
    monkeypatch.setattr(time, "time", lambda: doc["expires_at"])
    assert identity.begin_observer_refresh() and snapshot._snapshot is None
