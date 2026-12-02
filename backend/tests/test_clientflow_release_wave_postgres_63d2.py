"""63D-2: real PostgreSQL row locks and atomic wave target consumption.

Only GitHub Actions' disposable local planiq_ci database is allowed. Never
connect to Neon, Render, or a named production database from this test.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import os
from threading import Barrier
from uuid import uuid4

import pytest
pytest.importorskip('sqlmodel')
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlmodel import SQLModel, Session, create_engine, select

from service1 import clientflow_release_wave_transactions as staged
from service1.client_domain_models import ClientCommand, ClientDomainCredential, ClientDomainStatus
from service1.clientflow_release_admin_models import (
    ClientFlowReleaseControl, ClientFlowRolloutWave, ClientFlowRolloutTarget,
    ClientFlowPhysicalAcceptance,
)
from service1.clientflow_update_models import (
    ClientFlowDeployment, ClientFlowDeploymentEvent, ClientFlowUpdateCredential,
)
from service1.models import Client, User

RID = 'clientflow-1.3.45-seq-1246'
SHA = 'a'*64
NOW = datetime(2026,11,18,11,0)
RELEASE = {'release_id':RID, 'version':'1.3.45', 'release_sequence':1246,
           'status':'stable', 'installable':True, 'update_allowed':True,
           'rollback_allowed':False}
ARTIFACT = {'target_release_id':RID, 'bundle_sha256':SHA,
            'bundle_size': 228000000, 'release_approval_reference':'verified-ci-synthetic',
            'release_candidate_sha256':'b'*64, 'source_commit':'c'*40}


def _isolated_local_ci_url():
    if os.environ.get('GITHUB_ACTIONS') != 'true':
        pytest.skip('PostgreSQL row-lock tests run only on GitHub Actions')
    url = os.environ.get('DATABASE_URL', '')
    d = make_url(url)
    if (d.get_backend_name() != 'postgresql' or d.host not in ('127.0.0.1','localhost')
            or d.port != 5432 or d.database != 'planiq_ci'
            or os.environ.get('ENVIRONMENT') != 'development'):
        raise AssertionError('63D2 refuses anything but disposable local CI PostgreSQL')
    return url


def _fk_tables(seed):
    out={m.__table__.key:m.__table__ for m in seed}
    pending=list(out.values())
    while pending:
        t=pending.pop()
        for fk in t.foreign_keys:
            other=fk.column.table
            if other.key not in out:
                out[other.key]=other
                pending.append(other)
    return list(out.values())


@pytest.fixture
def postgres(monkeypatch):
    url=_isolated_local_ci_url()
    schema='release_wave_ci_'+uuid4().hex[:16]
    admin=create_engine(url)
    with admin.begin() as db:
        db.execute(text(f'CREATE SCHEMA "{schema}"'))
    base=create_engine(url, pool_size=5, max_overflow=0, pool_timeout=10,
                       connect_args={'options':f'-csearch_path={schema}'})
    engine=base.execution_options(schema_translate_map={None:schema})
    monkeypatch.setattr(staged,'resolve_release', lambda v: dict(RELEASE))
    monkeypatch.setattr(staged,'deployment_release_snapshot', lambda r: dict(ARTIFACT))
    monkeypatch.setattr(staged,'_system_now', lambda: NOW)
    try:
        tables=_fk_tables([
            User, Client, ClientCommand, ClientDomainCredential, ClientDomainStatus,
            ClientFlowReleaseControl, ClientFlowRolloutWave, ClientFlowRolloutTarget,
            ClientFlowPhysicalAcceptance, ClientFlowDeployment,
            ClientFlowDeploymentEvent, ClientFlowUpdateCredential,
        ])
        SQLModel.metadata.create_all(engine, tables=tables)
        with Session(engine) as session:
            session.add(Client(id=3, name='ci-client3', status='approved'))
            session.flush()
            session.add_all([
                User(id=1, username='release-ci-actor', hashed_password='hash',
                     email='release-ci@example.invalid', role='superadmin', is_active=True),
                User(id=2, username='release-ci-reviewer', hashed_password='hash',
                     email='release-ci-reviewer@example.invalid', role='superadmin', is_active=True),
            ])
            session.flush()
            session.add_all([
                ClientFlowReleaseControl(id=1,stable_release_id=RID,
                    stable_bundle_sha256=SHA,cutover_enabled=True,fleet_open=True,
                    fresh_install_open=False,revision=3,updated_at=NOW),
                ClientFlowRolloutWave(id='95f50b1e-bf33-4d61-8744-92ec8706353d',
                    kind='controlled',state='approved',release_id=RID,
                    bundle_sha256=SHA,source_version='1.3.43',reason='CI-only synthetic',
                    created_by_user_id=1,approved_by_user_id=2,
                    created_at=NOW-timedelta(hours=1),expires_at=NOW+timedelta(hours=1),
                    approved_at=NOW-timedelta(minutes=40),revision=2),
                ClientFlowPhysicalAcceptance(id='28708ed9-6bad-47e6-a85c-55f0a8a35d1c',
                    release_id=RID,bundle_sha256=SHA,client_id=3,actor_user_id=2,
                    decision='accepted',evidence={
                        'physical_pilot_verified': True,'recovery_verified': True,
                    },created_at=NOW-timedelta(minutes=30)),
            ])
            session.flush()
            session.add_all([
                ClientFlowRolloutTarget(id='c40720d0-e041-4c30-89f5-1d9b2e7ca2b1',
                    wave_id='95f50b1e-bf33-4d61-8744-92ec8706353d',
                    client_id=3,state='approved',created_at=NOW-timedelta(hours=1),
                    expires_at=NOW+timedelta(hours=1)),
                ClientDomainCredential(id='89e11ac0-d66c-4de1-9c94-63919425616b',
                    client_id=3, domain='status', secret_hash='ci-only-hash',
                    created_at=NOW-timedelta(days=1)),
            ])
            session.flush()
            session.add(ClientDomainStatus(id='4a3550f5-4f36-4c1e-8b1a-38d6a065ff92',
                client_id=3,domain='status',credential_id='89e11ac0-d66c-4de1-9c94-63919425616b',
                agent_version='1.3.43',observed_state='online',reported_at=NOW-timedelta(seconds=15)))
            session.commit()
        yield engine
    finally:
        base.dispose()
        admin.dispose()
        cleaner=create_engine(url)
        try:
            with cleaner.begin() as db:
                db.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        finally:
            cleaner.dispose()


def test_two_simultaneous_deployment_attempts_only_one_consumes(postgres):
    ready=Barrier(2,timeout=15)
    def attempt():
        with Session(postgres) as session:
            ready.wait()
            try:
                deployment=staged.create_staged_wave_deployment(
                    session,client_id=3,current_version='1.3.43',
                    release=dict(RELEASE),artifact=dict(ARTIFACT),
                    expected_policy_revision=3,expected_wave_revision=2,
                    requested_by_user_id=1,reason='CI concurrent pilot check',
                    now=NOW,legacy_guard=lambda:None)
                session.commit()
                return ('granted',deployment.id)
            except staged.WaveTransactionDenied as exc:
                session.rollback()
                return ('denied',str(exc))
    with ThreadPoolExecutor(max_workers=2) as pool:
        a=pool.submit(attempt)
        b=pool.submit(attempt)
        results=[a.result(timeout=30),b.result(timeout=30)]
    assert sorted(row[0] for row in results)==['denied','granted'],results
    with Session(postgres) as session:
        deployments=session.exec(select(ClientFlowDeployment)).all()
        targets=session.exec(select(ClientFlowRolloutTarget)).all()
        waves=session.exec(select(ClientFlowRolloutWave)).all()
        assert len(deployments)==1
        assert targets[0].state=='consumed'
        assert targets[0].consumed_deployment_id==deployments[0].id
        assert waves[0].state=='running' and waves[0].revision==3


def test_managed_queue_100_clients_real_postgresql(postgres, monkeypatch):
    """Real singleton row lock under 100 competing updater claims.

    Synthetic approved orders, no external artifacts, no real devices.
    Each worker uses a separate session/transaction, including after release.
    """
    from dataclasses import replace
    from datetime import timezone
    from service1 import clientflow_managed_rollout as managed
    from service1.clientflow_closed_standard_1251 import closed_standard_catalog
    from service1.clientflow_pilot_1251 import CONFLICTING_FLAGS
    from service1.clientflow_deployments import append_event, cancel_deployment
    from scripts.tests.qualification_registry_fixture import baseline_registry
    monkeypatch.setattr(managed, "load_registry", baseline_registry)
    policy = replace(managed.current_policy(), enabled=True)
    monkeypatch.setattr(managed, "current_policy", lambda: policy)
    monkeypatch.setattr(managed, "load_catalog", closed_standard_catalog)
    monkeypatch.setenv("CLIENTFLOW_FRESH_INSTALL_SUSPENDED", "1")
    monkeypatch.setenv("CLIENTFLOW_SIGNED_ROLLBACK_ENABLED", "false")
    for flag in CONFLICTING_FLAGS:
        monkeypatch.delenv(flag, raising=False)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    orders = []
    with Session(postgres) as session:
        control = session.get(ClientFlowReleaseControl, 1)
        control.stable_release_id = policy.source["target_release_id"]
        control.stable_bundle_sha256 = policy.source["bundle_sha256"]
        control.revision = policy.revision
        control.cutover_enabled = control.fleet_open = False
        session.add(control)
        for cid in range(1000, 1100):
            credential, status_credential, order = str(uuid4()), str(uuid4()), str(uuid4())
            session.add(Client(id=cid, name=f"queue-ci-{cid}", status="approved", ubuntu_version="26.04"))
            session.flush()
            session.add_all([
                ClientDomainCredential(id=status_credential, client_id=cid, domain="status",
                    secret_hash="ci-only", created_at=now),
                ClientFlowUpdateCredential(id=credential, client_id=cid, key_id=f"queue-ci-{cid}",
                    public_key_pem="fixture-only", created_at=now),
                ClientFlowDeployment(id=str(uuid4()), client_id=cid, **policy.source,
                    requested_at=now-timedelta(hours=2), state_updated_at=now-timedelta(hours=1),
                    completed_at=now-timedelta(hours=1), state="succeeded", allow_downgrade=False,
                    observed_release_id=policy.source["target_release_id"],
                    observed_release_sequence=policy.source["target_release_sequence"]),
                ClientFlowDeployment(id=order, client_id=cid, **policy.target, requested_by_user_id=1,
                    requested_at=now, state_updated_at=now, state="authorized", allow_downgrade=False),
            ])
            session.flush()
            session.add(ClientDomainStatus(id=str(uuid4()), client_id=cid, domain="status",
                credential_id=status_credential, agent_version=policy.source["target_version"],
                observed_state="online", reported_at=now))
            append_event(session, deployment_id=order, event_type="managed_forward_authorized",
                         payload=managed.authorization_payload(policy))
            append_event(session, deployment_id=order, event_type=managed.SCOPE_EVENT,
                         payload={"organization_id": None})
            orders.append((order, credential))
        session.commit()
    def claim(pair):
        with Session(postgres) as session:
            row = session.get(ClientFlowDeployment, pair[0])
            result = managed.admit_queued_deployment(session, row, pair[1])
            session.commit()
            return result
    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(claim, orders))
    assert sum(results) == managed.MAX_CONCURRENT_DEPLOYMENTS == 4
    admitted = [pair for pair, result in zip(orders, results) if result]
    waiting = [pair for pair, result in zip(orders, results) if not result]
    # New sessions still see durable occupancy and idempotent slot ownership.
    assert claim(admitted[0]) is True
    assert claim(waiting[0]) is False
    with Session(postgres) as session:
        cancel_deployment(session, deployment_id=admitted[0][0], reason="CI-only cancellation")
        session.commit()
    assert claim(waiting[0]) is True
    assert claim(waiting[1]) is False
    with Session(postgres) as session:
        events = session.exec(select(ClientFlowDeploymentEvent).where(
            ClientFlowDeploymentEvent.event_type == managed.SLOT_EVENT)).all()
        assert len(events) == 5
        assert len({event.deployment_id for event in events}) == 5


@pytest.mark.parametrize("same_client,same_request,expected", [
    (True, True, 1),
    (True, False, 1),
    (False, True, 1),
    (False, False, 2),
])
def test_managed_rollback_batch_concurrent_receipts(postgres, monkeypatch, same_client, same_request, expected):
    """Real PostgreSQL client/control/actor locks and committed journal receipts.

    Only physical archive and local client proof generation are simulated.
    Exercise the actual batch route in two independent DB transactions.
    """
    from fastapi import HTTPException, Response
    from service1 import clientflow_managed_rollout as managed
    from service1 import clientflow_managed_rollback_preparation as prep
    from service1.clientflow_deployments import append_event, utcnow
    from service1.clientflow_local_retention_review import digest
    from service1.routers import clientflow_release_administration as api

    policy = managed.current_policy()
    anchors = {}
    now = utcnow()
    with Session(postgres) as session:
        control = session.get(ClientFlowReleaseControl, 1)
        control.revision = policy.revision
        control.stable_release_id = policy.source["target_release_id"]
        control.stable_bundle_sha256 = policy.source["bundle_sha256"]
        control.cutover_enabled = control.fleet_open = False
        session.add(control)
        session.add(Client(id=4, name="rollback-ci-client4", status="approved", ubuntu_version="26.04"))
        session.flush()
        for cid in (3, 4):
            did = str(uuid4())
            anchors[cid] = did
            session.add(ClientFlowDeployment(id=did, client_id=cid, **policy.target,
                state="succeeded", requested_at=now, state_updated_at=now, completed_at=now))
        session.commit()

    monkeypatch.setattr(managed, "load_catalog", lambda: {})
    monkeypatch.setattr(managed, "require_managed_binding", lambda catalog, control: policy.source)
    monkeypatch.setattr(api, "_reauth", lambda request, session, user, password:
        (int(user.id), user.hashed_password, user.token_version))
    monkeypatch.setattr(api, "add_audit_log", lambda *args, **kwargs: None)

    def prepare(session, *, client_id, actor_user_id, source_id, target_id):
        op = str(uuid4())
        doc = {"operation_id":op, "client_id":client_id, "organization_id":None,
               "deployment_id":anchors[client_id], "credential_id":None,
               "source":policy.target, "target":policy.source, "rollback_authorized":False,
               "control_revision":policy.revision, "coordination_id":prep.coordination_id(op),
               "preparation_event_id":prep.event_id(prep.PREPARED,op),
               "cancellation_event_id":prep.event_id(prep.CANCELLED,op),
               "cancellation_ack_event_id":prep.event_id(prep.CANCEL_ACK,op),
               "closure_event_id":prep.event_id(prep.CLOSED,op)}
        sha = digest(doc)
        append_event(session, deployment_id=anchors[client_id], event_id=op,
                     event_type=prep.REQUESTED, payload={"request":doc, "request_sha256":sha})
        session.flush()
        return {"request":doc, "request_sha256":sha, "state":"requested", "rollback_authorized":False}

    monkeypatch.setattr(prep, "create", prepare)
    first_id = uuid4()
    second_id = first_id if same_request else uuid4()
    ready = Barrier(2, timeout=15)

    def attempt(cid, rid):
        with Session(postgres) as session:
            session.execute(text("SET LOCAL lock_timeout = '10s'"))
            user = session.get(User, 1)
            body = api.RollbackBatchCreate(request_id=rid, expected_revision=policy.revision,
                organization_scope={"kind":"all"}, password="test-only", confirmed=True,
                targets=[{"client_id":cid, "expected_organization_id":None,
                          "source_id":policy.target["target_release_id"],
                          "target_id":policy.source["target_release_id"]}])
            ready.wait()
            try:
                return ("ok", api.create_rollback_batch(body, None, Response(), session, user))
            except HTTPException as exc:
                assert exc.status_code == 409
                return ("denied", None)

    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(attempt, 3, first_id)
        b = pool.submit(attempt, 3 if same_client else 4, second_id)
        outcomes = [a.result(timeout=30), b.result(timeout=30)]
    successes = [value for state, value in outcomes if state == "ok"]
    if same_client and same_request:
        assert len(successes) == 2 and successes[0] == successes[1]
    else:
        assert len(successes) == expected
    with Session(postgres) as session:
        rows = session.exec(select(ClientFlowDeploymentEvent).where(
            ClientFlowDeploymentEvent.event_type.in_([prep.REQUESTED, api.ROLLBACK_BATCH_RECEIPT]))).all()
        assert len(rows) == expected * 2
        assert sum(row.event_type == prep.REQUESTED for row in rows) == expected
        for result in successes:
            assert api._rollback_batch_receipt(session, result["request_id"], 1) == result
        assert session.get(ClientFlowReleaseControl, 1).revision == policy.revision
