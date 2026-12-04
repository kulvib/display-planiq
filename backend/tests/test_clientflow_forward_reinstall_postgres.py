"""Real PostgreSQL and DPoP route integration for exact forward reinstallation.

Only the isolated local GitHub CI service is used. Historic rollback results
are synthetic but their real append-only closure validators are exercised.
No real client, server TAR or release signing key is accessed. A synthetic
signing key replaces only the artifact trust read, not signature validation.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import base64
from threading import Barrier
from types import SimpleNamespace
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PrivateFormat, NoEncryption
from fastapi import HTTPException, Response
from sqlalchemy import text
from sqlmodel import SQLModel, Session, create_engine, select

from clientflow_release_format.forward_reinstall_permit import parse_envelope
from clientflow_release_format.rollback_permit import canonical_bytes, reason_hash
from service1 import clientflow_forward_reinstall as reinstall
from service1 import clientflow_managed_rollout as managed
from service1 import clientflow_managed_rollback_preparation as prep
from service1 import clientflow_managed_rollback_closure as closure
from service1 import clientflow_managed_rollback_delivery as delivery
from service1 import clientflow_rollback_readiness as readiness
from service1 import clientflow_rollback_signing as signing
from service1.clientflow_rollback_archive_reference import load_reference
from service1.clientflow_local_retention_review import digest
from service1.clientflow_rollback_models import ClientFlowRollbackPermit, ClientFlowRollbackEvent
from service1.clientflow_update_models import (
    ClientFlowDeployment, ClientFlowDeploymentEvent, ClientFlowUpdateCredential, ClientFlowUpdateReplay,
)
from service1.clientflow_release_admin_models import ClientFlowReleaseControl
from service1.client_domain_models import ClientCommand
from service1.models import Client, User
from service1.clientflow_deployments import (
    append_event, authorize_activation, cancel_deployment, create_authorized_deployment,
    report_updater_event, ClientFlowDeploymentConflict, utcnow,
)
from service1.clientflow_update_auth import create_update_credential, issue_update_access_token, normalize_scopes
from service1.clientflow_pilot_1250 import CONFLICTING_FLAGS
from service1.routers.clientflow_update import ForwardReinstallPermitRequest, issue_forward_reinstall_permit
from tests.test_clientflow_release_wave_postgres_63d2 import _isolated_local_ci_url, _fk_tables
from tests.test_clientflow_update_auth_crypto import _key_material, _dpop, _request


@pytest.fixture
def postgres(monkeypatch):
    url = _isolated_local_ci_url()
    schema = "forward_reinstall_ci_" + uuid4().hex[:16]
    admin = create_engine(url)
    with admin.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    base = create_engine(url, pool_size=8, max_overflow=0, pool_timeout=15,
                         connect_args={"options": f"-csearch_path={schema}"})
    engine = base.execution_options(schema_translate_map={None:schema})
    try:
        SQLModel.metadata.create_all(engine, tables=_fk_tables([
            Client, User, ClientCommand, ClientFlowReleaseControl, ClientFlowDeployment,
            ClientFlowDeploymentEvent, ClientFlowUpdateCredential, ClientFlowUpdateReplay,
            ClientFlowRollbackPermit, ClientFlowRollbackEvent,
        ]))
        # Simulate the reviewed open 1255 transition in this isolated CI database.
        # The checked-in live policy remains closed for physical acceptance.
        from service1 import clientflow_managed_release_registry as registry_module
        from scripts.tests.qualification_registry_fixture import reviewed_1255_transition
        from service1 import clientflow_rollback_archive_reference as archive_reference
        _, registry = reviewed_1255_transition()
        # Preserve the actual historical archive loader and digest checks.
        monkeypatch.setattr(archive_reference, "REFERENCE_PATH", archive_reference.PRIOR_REFERENCE_PATH)
        monkeypatch.setattr(archive_reference, "REFERENCE_SHA256", archive_reference.PRIOR_REFERENCE_SHA256)
        # This test exercises the former open 1254 -> 1255 transition, not
        # the current promoted catalogue. Keep the actual authorization gate.
        from pathlib import Path
        from service1 import clientflow_releases as releases
        historical_catalog = Path(__file__).resolve().parents[2] / "backend/service1/clientflow_release_catalog_1254_closed.stage.json"
        import hashlib
        assert hashlib.sha256(historical_catalog.read_bytes()).hexdigest() == "cb3785ea4e347f023f169207496b39f34babb09556880947a8294b11eb108757"
        monkeypatch.setattr(releases, "CATALOG_PATH", historical_catalog)
        releases.load_catalog.cache_clear()
        registry["active"]["enabled"] = True
        from copy import deepcopy
        monkeypatch.setattr(registry_module, "_load", lambda: deepcopy(registry))
        policy = managed.current_policy()
        assert policy.enabled is True
        source, target = policy.source, policy.target
        archive = next(r for r in load_reference(managed.load_registry())["verified"]
                       if r["snapshot"] == target)
        key = Ed25519PrivateKey.generate()
        monkeypatch.setenv("CLIENTFLOW_ROLLBACK_SIGNING_KEY_PEM_B64", base64.b64encode(
            key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())).decode("ascii"))
        monkeypatch.setenv("CLIENTFLOW_MANAGED_ROLLBACK_SIGNING_ENABLED", "true")
        monkeypatch.setenv("CLIENTFLOW_SIGNED_ROLLBACK_ENABLED", "false")
        monkeypatch.setenv("CLIENTFLOW_FRESH_INSTALL_SUSPENDED", "1")
        for flag in CONFLICTING_FLAGS:
            monkeypatch.delenv(flag, raising=False)
        monkeypatch.setattr(reinstall, "REINSTALL_PROTOCOL_RELEASED", True)
        monkeypatch.setattr(managed, "load_client_presence", lambda *_:
            SimpleNamespace(status=SimpleNamespace(is_online=True, agent_version=source["target_version"])))
        identity = signing.configured_public_identity()
        trust = {"schema_version":1,"enabled":True,"keys":[{**identity,
            "min_policy_revision":1,"minimum_safe_release_sequence":1239}]}
        def artifact_trust(record, *, expected_manifest_sha256):
            assert record["snapshot"] == target
            assert expected_manifest_sha256 == archive["manifest_sha256"]
            return trust
        monkeypatch.setattr(readiness, "approved_source_trust", artifact_trust)
        with Session(engine) as session:
            session.add(User(id=1, username="reinstall-ci", email="reinstall-ci@example.invalid",
                hashed_password="ci-only", role="superadmin", is_active=True))
            session.add(ClientFlowReleaseControl(id=1, stable_release_id=source["target_release_id"],
                stable_bundle_sha256=source["bundle_sha256"], revision=policy.revision, updated_at=utcnow()))
            session.commit()
        yield engine, policy, key
    finally:
        from service1 import clientflow_releases as releases
        releases.load_catalog.cache_clear()
        base.dispose()
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def _seed_closed_rollback(session, policy, client_id):
    """Persist the exact historical order, result, permit and closure chain."""
    source, target = policy.source, policy.target
    now = utcnow()
    client = Client(id=client_id, name=f"reinstall-ci-{client_id}", status="approved", ubuntu_version="26.04")
    session.add(client)
    session.flush()
    private, pem, _, jwk, thumbprint = _key_material()
    cred = create_update_credential(session, client_id=client_id, public_key_pem=pem)
    original = ClientFlowDeployment(id=str(uuid4()), client_id=client_id, **target,
        requested_by_user_id=1, requested_at=now-timedelta(hours=1),
        state="succeeded", state_updated_at=now-timedelta(minutes=40), completed_at=now-timedelta(minutes=40),
        observed_release_id=target["target_release_id"], observed_release_sequence=target["target_release_sequence"],
        observed_previous_release_id=source["target_release_id"])
    session.add(original)
    session.flush()
    def event(kind, payload, *, credential_id=cred.id, event_id=None):
        return append_event(session, deployment_id=original.id, event_type=kind,
            credential_id=credential_id, event_id=event_id, payload=payload)
    event("managed_forward_authorized", managed.authorization_payload(policy), credential_id=None)
    event("succeeded", {"observed_release_id":target["target_release_id"],
        "observed_release_sequence":target["target_release_sequence"],
        "observed_previous_release_id":source["target_release_id"]})
    operation = str(uuid4())
    doc = {"schema_version":2, "operation_id":operation, "deployment_id":original.id,
        "client_id":client_id, "credential_id":cred.id, "organization_id":client.organization_id,
        "cancellation_event_id":prep.event_id(prep.CANCELLED, operation),
        "cancellation_ack_event_id":prep.event_id(prep.CANCEL_ACK, operation),
        "closure_event_id":prep.event_id(prep.CLOSED, operation),
        "preparation_event_id":prep.event_id(prep.PREPARED, operation),
        "coordination_id":prep.coordination_id(operation),
        "rollback_authorized":False, "installation_source":"local",
        "source":dict(target), "target":dict(source), "highest_release_sequence":target["target_release_sequence"]}
    request_sha = digest(doc)
    event(prep.REQUESTED, {"request":doc,"request_sha256":request_sha}, event_id=operation)
    terminal_id = str(uuid4())
    result = {"receipt":{"event_id":terminal_id,"outcome":"succeeded"},
        "highest_release_sequence":target["target_release_sequence"],
        "previous_release_id":target["target_release_id"]}
    result_sha = digest(result)
    session.add(ClientFlowRollbackPermit(id=operation, client_id=client_id, credential_id=cred.id,
        admin_id=1, from_release_id=target["target_release_id"], from_sequence=target["target_release_sequence"],
        to_release_id=source["target_release_id"], to_sequence=source["target_release_sequence"],
        release_approval_reference=source["release_approval_reference"], bundle_sha256=source["bundle_sha256"],
        reason_sha256=reason_hash("CI synthetic"), reason="CI synthetic", policy_revision=1,
        signing_key_id="a"*32, signed_envelope="synthetic historical result, not executable",
        issued_at=now-timedelta(minutes=20), expires_at=now-timedelta(minutes=15), state="succeeded", reported_at=now))
    session.flush()
    session.add(ClientFlowRollbackEvent(id=terminal_id, permit_id=operation, client_id=client_id,
        event_type="succeeded", credential_id=cred.id, received_at=now,
        details={"managed":True,"result_sha256":result_sha}))
    shared = {"operation_id":operation,"request_sha256":request_sha,"result_sha256":result_sha}
    event(delivery.RESULT, {**shared,"result":result,"closure_authorized":False},
          event_id=prep.event_id(delivery.RESULT,operation))
    grant = {**shared,"cleanup_state_sha256":"a"*64,"local_cleanup_authorized":True}
    event(closure.CLOSE_GRANT, grant, event_id=prep.event_id(closure.CLOSE_GRANT,operation))
    closed = {**shared,"cleanup_state_sha256":"a"*64,"grant_sha256":digest(grant),
        "local_claim_released":True,"closure_authorized":True,
        "installation":{"snapshot":dict(source),"highest_release_sequence":target["target_release_sequence"],
                        "previous_release_id":target["target_release_id"]}}
    event(closure.CLOSED, closed, event_id=doc["closure_event_id"])
    session.flush()
    assert prep.pending(session, client_id=client_id) is None
    assert closure.installation_after(session, original) == closed["installation"]
    assert closure.historical_summary(session, client)["closure_sha256"] == digest(closed)
    return cred, private, jwk, thumbprint


def _order(session, policy, client_id):
    return create_authorized_deployment(session, client_id=client_id, requested_by_user_id=1,
        **policy.target, allow_downgrade=False, reason="CI exact reinstallation",
        managed_authority=managed.MANAGED_AUTHORITY,
        managed_expected_source_version=policy.source["target_version"], managed_expected_organization_id=None)


def _report(session, row_id, credential_id, event_type, payload=None):
    return report_updater_event(session, deployment_id=row_id, credential_id=credential_id,
        event_id=str(uuid4()), event_type=event_type, payload=payload or {})


def test_authenticated_reinstall_postgres_restart_retry_and_terminal_fence(postgres, monkeypatch):
    engine, policy, signing_key = postgres
    with Session(engine) as session:
        cred, private, jwk, thumbprint = _seed_closed_rollback(session, policy, 3)
        cred_id = cred.id
        # The real production default must deny even a valid closed history.
        monkeypatch.setattr(reinstall, "REINSTALL_PROTOCOL_RELEASED", False)
        session.commit()
        with pytest.raises(ClientFlowDeploymentConflict):
            _order(session, policy, 3)
        session.rollback()
        monkeypatch.setattr(reinstall, "REINSTALL_PROTOCOL_RELEASED", True)
        row = _order(session, policy, 3)
        row_id = row.id
        session.commit()
        binding = reinstall.order_binding(session, row)
        assert binding["update_credential_id"] == cred_id
        token, _ = issue_update_access_token(credential=session.get(ClientFlowUpdateCredential,cred_id),
            client=session.get(Client,3), scopes=normalize_scopes("deployment:report"), dpop_thumbprint=thumbprint)
        read_token, _ = issue_update_access_token(credential=session.get(ClientFlowUpdateCredential,cred_id),
            client=session.get(Client,3), scopes=normalize_scopes("deployment:read"), dpop_thumbprint=thumbprint)
        assert managed.admit_queued_deployment(session, row, cred_id)
        for event_type in ("download_started","bundle_verified","staged"):
            _report(session,row_id,cred_id,event_type)
        authorize_activation(session,deployment_id=row_id,credential_id=cred_id,event_id=str(uuid4()))
        session.commit()

    # Each invocation uses a fresh database session: no process-local issuance
    # state survives the simulated backend restart or dropped HTTP response.
    path = f"/api/clientflow-update/deployments/{row_id}/forward-reinstall-permit"
    def request(token_value):
        return _request("POST",path,{"Authorization":f"DPoP {token_value}",
            "DPoP":_dpop(private,jwk,method="POST",htu=f"https://testserver{path}",access_token=token_value)})
    def issue(req):
        with Session(engine) as session:
            response = Response()
            result = issue_forward_reinstall_permit(row_id, ForwardReinstallPermitRequest(),req,response,session)
            assert response.headers["Cache-Control"] == "no-store"
            return result
    with Session(engine) as session:
        with pytest.raises(ClientFlowDeploymentConflict,match="issuance receipt"):
            _report(session,row_id,cred_id,"health_check_started",{"release_id":policy.target["target_release_id"]})
        session.rollback()
    with pytest.raises(HTTPException) as missing_scope:
        issue(request(read_token))
    assert missing_scope.value.status_code == 401
    with pytest.raises(HTTPException) as no_proof:
        issue(_request("POST",path,{"Authorization":f"DPoP {token}"}))
    assert no_proof.value.status_code == 401

    # Competing authenticated requests are serialized on durable client/order
    # locks. Both can receive a signature, but only one issuance event exists.
    barrier = Barrier(2,timeout=15)
    def competing():
        req = request(token)
        barrier.wait()
        return issue(req)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _:competing(), range(2)))
    for result in results:
        payload, signature = parse_envelope(result["envelope"].encode("ascii"))
        signing_key.public_key().verify(signature,canonical_bytes(payload))
        assert payload["deployment_id"] == row_id
        assert payload["rollback_operation_id"] == binding["rollback_operation_id"]
        assert payload["rollback_closure_sha256"] == binding["rollback_closure_sha256"]
        assert payload["highest_release_sequence"] == policy.target["target_release_sequence"]
    replay_request = request(token)
    issue(replay_request)
    with pytest.raises(HTTPException) as reused:
        issue(replay_request)
    assert reused.value.status_code == 401
    with Session(engine) as session:
        assert len(managed._events(session,row_id,reinstall.ISSUANCE_EVENT)) == 1
        _report(session,row_id,cred_id,"health_check_started",{"release_id":policy.target["target_release_id"]})
        _report(session,row_id,cred_id,"succeeded",{
            "observed_release_id":policy.target["target_release_id"],
            "observed_release_sequence":policy.target["target_release_sequence"],
            "observed_previous_release_id":policy.source["target_release_id"]})
        session.commit()
    with pytest.raises(HTTPException) as terminal:
        issue(request(token))
    assert terminal.value.status_code == 409
    with Session(engine) as session:
        assert session.get(ClientFlowDeployment,row_id).state == "succeeded"
        assert len(managed._events(session,row_id,reinstall.ISSUANCE_EVENT)) == 1
        assert managed.queue_has_capacity(session)


def test_reinstall_queue_100_orders_preserves_capacity_after_reopen(postgres):
    engine, policy, _ = postgres
    orders = []
    with Session(engine) as session:
        for cid in range(1000,1100):
            cred, *_ = _seed_closed_rollback(session,policy,cid)
            row = _order(session,policy,cid)
            orders.append((row.id,cred.id))
            session.commit()
    barrier = Barrier(8,timeout=20)
    def admit(item):
        row_id, cred_id = item
        with Session(engine) as session:
            row = session.get(ClientFlowDeployment,row_id)
            barrier.wait()
            allowed = managed.admit_queued_deployment(session,row,cred_id)
            session.commit()
            return allowed
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(admit,orders[:8]))
    assert sum(results) == managed.MAX_CONCURRENT_DEPLOYMENTS == 4
    with Session(engine) as session:
        active = session.exec(select(ClientFlowDeployment).where(ClientFlowDeployment.completed_at.is_(None))).all()
        assert len(active) == 100
        assert not managed.queue_has_capacity(session)
        assert sum(managed.has_slot(session,row) for row in active) == 4
        waiting = session.get(ClientFlowDeployment,orders[8][0])
        assert not managed.admit_queued_deployment(session,waiting,orders[8][1])
        # Only a valid terminal transition frees a slot, not process reopen.
        admitted_id = orders[results.index(True)][0]
        cancel_deployment(session,deployment_id=admitted_id,reason="CI-only preactivation cancellation")
        session.commit()
    with Session(engine) as session:
        assert managed.queue_has_capacity(session)
        row_id, credential_id = orders[8]
        assert managed.admit_queued_deployment(session,session.get(ClientFlowDeployment,row_id),credential_id)
        session.commit()
    with Session(engine) as session:
        assert not managed.queue_has_capacity(session)
        assert len(session.exec(select(ClientFlowDeployment).where(ClientFlowDeployment.completed_at.is_(None))).all()) == 99
