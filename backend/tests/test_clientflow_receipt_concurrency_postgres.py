"""I408: real PostgreSQL locking via the actual receipt/upload route functions.

Only the isolated local CI database is allowed. Authentication and signed
report validation are exercised by their separate contract tests; the report
producer here is a CI-only transaction probe, never qualification evidence.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import threading
import time
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException, Request, Response
from sqlalchemy import text
from sqlmodel import SQLModel, Session, create_engine

from service1 import auth, db, clientflow_machine_install, livestream_v2, rate_limit
from service1 import clientflow_operator_browser_receipt as receipt
from service1.blocking_transaction import run_blocking_transaction
from service1.models import Client, User
from service1.livestream_v2_models import LivestreamV2Generation
from service1.routers import clientflow_release_administration as release_api
from service1.routers import livestream_v2 as upload_api, native_rdp_tunnel
from service1.system_control import lock_system_client
from tests.test_clientflow_release_wave_postgres_63d2 import _isolated_local_ci_url, _fk_tables


@pytest.fixture
def isolated_postgres():
    url = _isolated_local_ci_url()
    schema = "receipt_i408_ci_" + uuid4().hex[:16]
    admin = create_engine(url)
    base = None
    try:
        with admin.begin() as session:
            session.execute(text(f'CREATE SCHEMA "{schema}"'))
        base = create_engine(
            url, pool_size=5, max_overflow=0, pool_timeout=5,
            connect_args={"options": f"-csearch_path={schema} -cstatement_timeout=6000 -clock_timeout=4000"},
        )
        engine = base.execution_options(schema_translate_map={None: schema})
        SQLModel.metadata.create_all(engine, tables=_fk_tables([Client, User, LivestreamV2Generation]))
        generation = str(uuid4())
        with Session(engine) as session:
            session.add(Client(id=3, name="ci-original", status="approved"))
            session.add(User(id=1, username="ci-receipt", hashed_password="ci-only",
                             email="ci@example.invalid", role="superadmin", is_active=True))
            session.flush()
            session.add(LivestreamV2Generation(id=generation, client_id=3, state="running",
                                              requested_action="start"))
            session.commit()
        yield engine, generation
    finally:
        if base is not None:
            base.dispose()
        try:
            with admin.begin() as session:
                session.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        finally:
            admin.dispose()


def request_for(payload: bytes) -> Request:
    async def receive():
        return {"type": "http.request", "body": payload, "more_body": False}
    return Request({"type": "http", "method": "POST", "path": "/",
                    "headers": [(b"content-length", str(len(payload)).encode())]}, receive)


def configure_routes(monkeypatch, engine, tmp_path):
    monkeypatch.setattr(db, "engine", engine)
    monkeypatch.setattr(db, "IS_PRODUCTION", True)
    monkeypatch.setattr(upload_api, "engine", engine)
    monkeypatch.setenv("DATABASE_URL", clientflow_machine_install.DB_URL)
    monkeypatch.setenv("RENDER_GIT_COMMIT", "a" * 40)
    monkeypatch.setattr(auth, "get_access_token_session_binding", lambda *a: "ci-binding")
    monkeypatch.setattr(auth, "require_active_browser_auth_session_binding", lambda *a, **k: "ci-binding")
    monkeypatch.setattr(rate_limit, "enforce_key_rate_limit", lambda *a, **k: None)
    monkeypatch.setattr(receipt, "key_bytes", lambda: b"x" * 32)
    monkeypatch.setattr(upload_api, "require_agent_token", lambda *a, **k: None)
    monkeypatch.setattr(livestream_v2, "safe_client_dir", lambda _: str(tmp_path))
    monkeypatch.setattr(upload_api, "_upload_reservations", {})
    return User(id=1, username="ci-receipt", hashed_password="ci-only",
                email="ci@example.invalid", role="superadmin", is_active=True)


async def submit_receipt(user):
    return await release_api.live_browser_receipt(
        3, release_api.LiveBrowserReceiptBody(report={}, signature="0" * 128),
        request_for(b"{}"), Response(), user=user, token="ci-only",
    )


def test_lock_contended_upload_receipt_and_health_all_progress(isolated_postgres, monkeypatch, tmp_path):
    from service1.main import health

    engine, generation = isolated_postgres
    user = configure_routes(monkeypatch, engine, tmp_path)
    payload = b"CI-only HLS initialization bytes"
    loop_thread = threading.get_ident()
    upload_entered = threading.Event()
    health_served = threading.Event()
    pids = []
    before = livestream_v2._lock_client
    relay_snapshots = []

    async def scenario():
        loop = asyncio.get_running_loop()
        receipt_locked = asyncio.Event()
        actual_lock_wait = asyncio.Event()

        def watched_upload_lock(session, client_id):
            # Real SQL, not just a timing assumption that a worker is blocked.
            pids.append(session.exec(text("SELECT pg_backend_pid()")).one()[0])
            upload_entered.set()
            return before(session, client_id)

        def record_probe(session, client_id, **kwargs):
            lock_system_client(session, client_id)
            session.get(Client, client_id).name = "ci-committed"
            loop.call_soon_threadsafe(receipt_locked.set)
            assert upload_entered.wait(3), "upload did not enter its actual Client row lock"
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                blockers = session.exec(text("SELECT pg_blocking_pids(:pid)"),
                                        params={"pid": pids[0]}).one()[0]
                if blockers:
                    break
                time.sleep(0.01)
            else:
                raise AssertionError("PostgreSQL never observed actual lock contention")
            loop.call_soon_threadsafe(actual_lock_wait.set)
            assert health_served.wait(3), "event loop blocked while receipt owns Client lock"
            return {"ci_transaction_probe": True}

        def relay_identity(*args):
            assert threading.get_ident() == loop_thread
            relay_snapshots.append(1)
            return ("ci-ordinary-relay",)

        monkeypatch.setattr(livestream_v2, "_lock_client", watched_upload_lock)
        monkeypatch.setattr(receipt, "record", record_probe)
        monkeypatch.setattr(native_rdp_tunnel, "operator_checkpoint_identity", relay_identity)

        # The real /health handler, served by an isolated ASGI app without
        # starting release maintenance, real agents, or application lifespan.
        probe_app = FastAPI()
        probe_app.add_api_route("/health", health, methods=["GET"])
        receipt_task = asyncio.create_task(submit_receipt(user))
        upload_task = None
        try:
            await asyncio.wait_for(receipt_locked.wait(), 4)
            upload_task = asyncio.create_task(upload_api.agent_upload_file(
                3, generation, "init.mp4", request_for(payload), sequence=1,
                sha256=hashlib.sha256(payload).hexdigest(), authorization="ci-only",
            ))
            await asyncio.wait_for(actual_lock_wait.wait(), 4)
            # Exercise the actual ASGI request/response path without introducing
            # an unpinned test-only HTTP dependency into the CI environment.
            messages = []

            async def receive():
                return {"type": "http.request", "body": b"", "more_body": False}

            async def send(message):
                messages.append(message)

            await asyncio.wait_for(probe_app({
                "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
                "method": "GET", "scheme": "http", "path": "/health",
                "raw_path": b"/health", "root_path": "", "query_string": b"",
                "headers": [], "client": ("127.0.0.1", 12345), "server": ("ci", 80),
            }, receive, send), 2)
            assert [m["status"] for m in messages if m["type"] == "http.response.start"] == [200]
            assert json.loads(b"".join(m.get("body", b"") for m in messages
                                       if m["type"] == "http.response.body")) == {"status": "ok"}
            health_served.set()
            observed, uploaded = await asyncio.wait_for(
                asyncio.gather(receipt_task, upload_task), 8)
            assert observed == {"ci_transaction_probe": True}
            assert uploaded["ok"] is True
        finally:
            health_served.set()
            await asyncio.gather(*(t for t in (receipt_task, upload_task) if t is not None),
                                 return_exceptions=True)

    asyncio.run(scenario())
    assert len(relay_snapshots) == 2  # initial AND precommit loop-owned observations
    assert upload_api._upload_reservations == {}
    assert (tmp_path / livestream_v2.generation_media_name(generation, "init.mp4")).read_bytes() == payload
    with Session(engine) as session:
        assert session.get(Client, 3).name == "ci-committed"
        assert session.get(LivestreamV2Generation, generation).last_sequence == 1


@pytest.mark.parametrize("failure", ["changed_relay", "unresponsive_loop"])
def test_precommit_relay_failure_rolls_back(isolated_postgres, monkeypatch, tmp_path, failure):
    engine, _ = isolated_postgres
    user = configure_routes(monkeypatch, engine, tmp_path)
    snapshots = []

    async def scenario():
        loop = asyncio.get_running_loop()

        def record_probe(session, client_id, **kwargs):
            lock_system_client(session, client_id)
            session.get(Client, client_id).name = "must-not-commit"
            if failure == "unresponsive_loop":
                # Intentionally stall the isolated test loop BEFORE the final
                # callback, longer than the server's 2s precommit lock budget.
                loop.call_soon_threadsafe(time.sleep, 2.5)
            return {"ci_transaction_probe": True}

        def relay_identity(*args):
            snapshots.append(1)
            return ("changed" if failure == "changed_relay" and len(snapshots) > 1 else "ci-ordinary-relay",)

        monkeypatch.setattr(receipt, "record", record_probe)
        monkeypatch.setattr(native_rdp_tunnel, "operator_checkpoint_identity", relay_identity)
        with pytest.raises(HTTPException) as error:
            await asyncio.wait_for(submit_receipt(user), 8)
        assert error.value.status_code == 409

    asyncio.run(scenario())
    with Session(engine) as session:
        assert session.get(Client, 3).name == "ci-original"
        # The failed transaction must have released its actual PostgreSQL lock.
        lock_system_client(session, 3)


def test_cancelled_worker_keeps_transaction_owner_until_real_completion():
    """Raw asyncio cancellation (including a second cancel) cannot free capacity."""
    started, release, finished = threading.Event(), threading.Event(), threading.Event()

    def slow_worker():
        started.set()
        try:
            assert release.wait(5)
        finally:
            finished.set()

    async def scenario():
        task = asyncio.create_task(run_blocking_transaction(slow_worker))
        try:
            assert await asyncio.to_thread(started.wait, 2)
            task.cancel()
            await asyncio.sleep(0)
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done() and not finished.is_set()
        finally:
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 5)
        assert finished.is_set()

    asyncio.run(scenario())


def test_native_transport_snapshot_and_real_journal_commit(isolated_postgres, monkeypatch):
    """I411: exercise the exact production worker/record against isolated PG.

    The installation binding is a CI fixture, never a physical attestation.
    Pin a snapshot, force concurrent status change, then require an actual
    committed native-transport receipt after a transient binding denial.
    """
    from datetime import datetime, timedelta, timezone
    from service1 import clientflow_native_rdp_qualification as qualification
    from service1.remote_desktop_v2_models import RemoteDesktopClient, RemoteDesktopCredential
    from service1.remote_desktop_session_models import RemoteDesktopSession, RemoteDesktopSessionEvent

    engine, _ = isolated_postgres
    monkeypatch.setattr(native_rdp_tunnel, "engine", engine)

    with Session(engine) as reader:
        observed_at = native_rdp_tunnel._evidence_snapshot(reader, read_only=True)
        assert observed_at.tzinfo is not None
        assert reader.execute(text("SHOW transaction_isolation")).scalar_one() == "repeatable read"
        assert reader.execute(text("SHOW transaction_read_only")).scalar_one() == "on"
        with Session(engine) as writer:
            writer.get(Client, 3).name = "ci-new-status"
            writer.commit()
        assert reader.get(Client, 3).name == "ci-original"
    with Session(engine) as reader:
        assert reader.get(Client, 3).name == "ci-new-status"

    SQLModel.metadata.create_all(engine, tables=_fk_tables([RemoteDesktopSessionEvent]))
    now = datetime.now(timezone.utc)
    naive = now.replace(tzinfo=None)
    sid, tid, request, credential = (str(uuid4()) for _ in range(4))
    with Session(engine) as writer:
        writer.add(RemoteDesktopClient(id=3, status="approved", created_at=naive))
        writer.flush()
        writer.add(RemoteDesktopCredential(id=credential, client_id=3,
            secret_hash="ci-only", token_version=1, created_at=naive))
        writer.add(RemoteDesktopSession(id=sid, client_id=3, requested_by_user_id=1,
            created_at=naive-timedelta(seconds=2), connected_at=naive-timedelta(seconds=1),
            expires_at=naive+timedelta(minutes=1), status="connected"))
        writer.commit()
    bound = {"client_id": 3, "deployment_id": "ci-deployment", "boot_id": "ci-boot",
        "runtime_commit": "a"*40, "credential_id": credential, "token_version": 1,
        "installation_completed_at": (now-timedelta(minutes=2)).isoformat()}
    data = {"binding": bound, "tunnel_id": tid, "request_id": request,
        "opened_at": (now-timedelta(milliseconds=500)).isoformat(),
        "browser_transport": "wss", "agent_transport": "wss",
        "browser_frames": 69, "browser_bytes": 7054, "agent_frames": 93, "agent_bytes": 571657}
    contexts = []
    def context(session, client_id, *, runtime_commit, now):
        assert session.execute(text("SHOW transaction_isolation")).scalar_one() == "repeatable read"
        assert session.execute(text("SHOW transaction_read_only")).scalar_one() == "off"
        assert session.get(RemoteDesktopCredential, credential).token_version == 1
        assert client_id == 3 and runtime_commit == bound["runtime_commit"]
        contexts.append(now)
        if len(contexts) == 1:
            raise ValueError("Current authenticated same-boot evidence missing")
        return bound
    monkeypatch.setattr(qualification, "context", context)
    assert native_rdp_tunnel._persist_transport(sid, 1, data, datetime.now(timezone.utc)) == "retry"
    with Session(engine) as reader:
        assert reader.get(RemoteDesktopSessionEvent, tid) is None
    captured_at = datetime.now(timezone.utc)
    assert native_rdp_tunnel._persist_transport(sid, 1, data, captured_at) == "recorded"
    with Session(engine) as reader:
        row = reader.get(RemoteDesktopSession, sid)
        proof = reader.get(RemoteDesktopSessionEvent, tid)
        assert proof is not None and proof.event_type == qualification.PROOF
        assert qualification.utc(proof.created_at) == captured_at
        assert qualification.verify(row, proof, bound, now=contexts[-1])[
            "encrypted_bidirectional_transport_observed"] is True
    assert native_rdp_tunnel._persist_transport(sid, 1, data, datetime.now(timezone.utc)) == "denied"
    with Session(engine) as writer:
        row = writer.get(RemoteDesktopSession, sid)
        row.status = "disconnected"
        row.disconnected_at = datetime.now(timezone.utc).replace(tzinfo=None)
        writer.add(row)
        writer.commit()
    retired = dict(data, tunnel_id=str(uuid4()))
    assert native_rdp_tunnel._persist_transport(sid, 1, retired, datetime.now(timezone.utc)) == "denied"
    with Session(engine) as reader:
        assert reader.get(RemoteDesktopSessionEvent, retired["tunnel_id"]) is None


@pytest.mark.parametrize("conflicts", [0, 1, 2])
def test_machine_browser_receipt_client_lock_uses_fresh_postgres_transaction(
        isolated_postgres, monkeypatch, conflicts):
    """I657: actual 40001 from competing Client updates; journal is once-only.

    Reproduce the stale repeatable-read snapshot before the real row lock on
    demand. The production resolver must discard the aborted transaction,
    reacquire the authenticated client's lock and recheck all scope selection
    before its single consumer is entered. No qualification is minted.
    """
    from types import SimpleNamespace
    from sqlmodel import select
    from service1 import (
        clientflow_machine_browser_identity as identity,
        clientflow_machine_recovery_exercise as exercise,
        clientflow_managed_rollout as managed,
        clientflow_qualification_evidence_snapshot as snapshot,
        clientflow_qualification_installation as installation,
        clientflow_native_rdp_qualification as rd,
        clientflow_livestream_browser_qualification as ls,
        clientflow_operator_browser_checkpoint as checkpoint,
    )

    engine, _ = isolated_postgres
    commit = "a" * 40
    policy = SimpleNamespace(enabled=False, revision=1, target={
        "target_release_sequence": exercise.FIRST_SCOPED_SEQUENCE,
        "target_release_id": "ci-release", "source_commit": "b" * 40})
    epoch = SimpleNamespace(id="ci-epoch")
    events, transactions = [], []
    monkeypatch.setattr(db, "engine", engine)
    monkeypatch.setattr(db, "IS_PRODUCTION", True)
    monkeypatch.setenv("DATABASE_URL", clientflow_machine_install.DB_URL)
    monkeypatch.setenv("RENDER_GIT_COMMIT", commit)
    monkeypatch.setattr(snapshot, "read", lambda _: {
        "observed_client_count": 1, "qualification_scope": {"mode": "reviewed_release_exercise"},
        "release_id": "ci-release", "source_commit": "b" * 40})
    monkeypatch.setattr(clientflow_machine_install, "current_install_policy", lambda: policy)

    def choose(session, actual_policy, approved):
        assert actual_policy is policy and approved == {3}
        # In production the authenticated client is locked before the
        # reviewed fleet selection, not after a snapshot-pinning fleet read.
        assert events[-1] == "locked"
        events.append("selected")
        return {3}

    monkeypatch.setattr(exercise, "qualification_clients", choose)
    monkeypatch.setattr(installation, "resolve", lambda *a, **k: (epoch, policy))
    monkeypatch.setattr(managed, "require_quiescent_release_authority", lambda *a, **k: None)
    monkeypatch.setattr(rd, "context", lambda *a, **k: {"deployment_id": epoch.id})
    monkeypatch.setattr(ls, "context", lambda *a, **k: {"deployment_id": epoch.id})
    monkeypatch.setattr(checkpoint, "epoch_digest", lambda *a: "c" * 64)

    def actual_lock(session, client_id):
        assert client_id == 3
        assert session.exec(text("SHOW transaction_isolation")).one()[0] == "repeatable read"
        assert session.exec(text("SHOW transaction_read_only")).one()[0] == "off"
        transactions.append(session)
        n = len(transactions)
        events.append("lock")
        if n <= conflicts:
            # Pin this isolated attempt's snapshot then commit a concurrent
            # change via a genuinely different PostgreSQL connection.
            assert session.exec(select(Client.id).where(Client.id == 3)).one() == 3
            with Session(engine) as writer:
                writer.get(Client, 3).name = f"ci-concurrent-{n}"
                writer.commit()
        lock_system_client(session, client_id)
        events.append("locked")

    monkeypatch.setattr(managed, "lock_system_client", actual_lock)

    def consume():
        with identity.live_scope(commit, journal=True, journal_client_id=3,
                                 journal_expires_at=int(time.time())+30) as (session, _, _, _, scope, _):
            assert scope["client_id"] == 3
            events.append("journal")
            # A CI-only write standing in for the once-only consumer.
            session.get(Client, 3).name = "ci-recorded-once"
            session.flush()

    if conflicts == 2:
        with pytest.raises(identity.Pending):
            consume()
        assert events == ["lock", "lock"]
    else:
        consume()
        assert events == ["lock"] * (conflicts + 1) + ["locked", "selected", "journal"]
    assert len({id(tx) for tx in transactions}) == len(transactions)
    with Session(engine) as session:
        assert session.get(Client, 3).name == ("ci-concurrent-2" if conflicts == 2 else "ci-recorded-once")
        # No aborted or successful attempt may retain the row lock.
        lock_system_client(session, 3)


def test_livestream_completion_ack_requires_real_committed_transaction(isolated_postgres,monkeypatch):
    """A lost HTTP reply after commit is not a second completion.

    Exercise actual PostgreSQL row/viewer writes, rollback, lock and fresh
    transaction reads. The browser proof producer/installation are simulated;
    the separate browser boundary tests exercise their exact validation.
    """
    from datetime import datetime,timedelta,timezone
    from types import SimpleNamespace
    from service1 import clientflow_livestream_browser_qualification as q
    from service1.livestream_v2_models import LivestreamV2Command,LivestreamV2Viewer

    engine,generation=isolated_postgres
    SQLModel.metadata.create_all(engine,tables=_fk_tables([LivestreamV2Command,LivestreamV2Viewer]))
    engine=engine.execution_options(isolation_level="REPEATABLE READ")
    now=datetime.now(timezone.utc)
    naive=now.replace(tzinfo=None)
    jid=str(uuid4())
    bound={"client_id":3,"credential_id":"ci-credential","token_version":1,"runtime_commit":"a"*40}
    credential=SimpleNamespace(id="ci-credential",client_id=3,token_version=1,revoked_at=None)
    claim="ci-test-only-claim"
    names=["hls.js","frame.mjs","proof.mjs","index.m3u8",*(f"segment-{i:09d}.ts" for i in range(3))]
    payload={"binding":bound,"generation_id":generation,"nonce":"a"*64,
        "geometry":{"width":1280,"height":720},"snapshot":{"assets":[q.asset(n,n.encode()) for n in names]}}
    with Session(engine) as session:
        row=LivestreamV2Command(id=jid,client_id=3,command_type=q.COMMAND,state=q.RUNNING,
            attempts=1,payload=payload,created_at=naive-timedelta(seconds=3),
            lease_expires_at=naive+timedelta(seconds=30),claim_token_digest=q.digest(claim.encode("ascii")))
        session.add(row)
        session.add(LivestreamV2Viewer(client_id=3,viewer_id=jid,
            principal_key="machine-qualification:"+jid,source=q.SOURCE,created_at=naive,last_seen_at=naive))
        result={"job_id":jid,"nonce":"a"*64,"generation_id":generation,
            "asset_sha256":q._fingerprint(q._header(row)),"metrics":{
            "width":1280,"height":720,"marker_frames":3,"nonuniform_frames":3,
            "presented_frames":4,"decoded_frames":5,"media_advance_ms":300,"object_fit":"contain"}}
        session.commit()
    monkeypatch.setattr(q,"_completion_ack",q.CompletionAcknowledgment())
    monkeypatch.setattr(q,"_snapshot_media",q.SnapshotMediaCache())
    monkeypatch.setattr(q,"context",lambda *a,**kw:bound)
    monkeypatch.setattr(q,"_require_job_geometry",lambda *a,**kw:None)
    monkeypatch.setattr(q.managed,"require_quiescent_release_authority",lambda *a,**kw:None)
    monkeypatch.setattr(livestream_v2,"explicit_stop_latched",lambda *a:False)
    monkeypatch.setattr(livestream_v2,"active_viewer_count",lambda *a:1)
    monkeypatch.setattr(livestream_v2,"current_generation",
        lambda *a:SimpleNamespace(id=generation,state="running"))
    proof_checks=[]
    monkeypatch.setattr(q,"verify_visual_binding",lambda *a,**kw:proof_checks.append(1))

    # First call reaches the end of validation but the transaction aborts.
    with Session(engine) as session:
        row=session.get(LivestreamV2Command,jid)
        q.finish(session,row,credential,claim,now,result=result)
        session.flush()
        session.rollback()
    with Session(engine) as session:
        row=session.get(LivestreamV2Command,jid)
        assert row.state==q.RUNNING and row.result is None and q._viewer(session,row).ended_at is None
        # The cached ticket from the aborted transaction is NOT evidence;
        # the retried result has to pass full original validation.
        q.finish(session,row,credential,claim,now,result=result)
        session.commit()
    assert len(proof_checks)==2

    # Simulate lost success response, then exact replay in a fresh transaction.
    with Session(engine) as session:
        row=session.get(LivestreamV2Command,jid)
        viewer=q._viewer(session,row)
        proof=row.result
        completed=row.completed_at
        assert row.state==q.VERIFIED and completed==naive and viewer.ended_at==naive
        q.finish(session,row,credential,claim,now+timedelta(seconds=1),result=result)
        assert not session.dirty and not session.new
        assert row.result==proof and row.completed_at==completed and viewer.ended_at==naive
        session.commit()
    assert len(proof_checks)==2


def test_coordinated_receipt_waits_for_real_media_upload(isolated_postgres, monkeypatch, tmp_path):
    """I663: the uploader owns Client first. Prove the wait in PostgreSQL.

    Use a synthetic RD identity and completed exercise. Keep the actual HLS
    writer, viewer journal, browser checks, generation lookup, unique receipt
    check, commit and read-back. No test receipt leaves the disposable schema.
    """
    from concurrent.futures import ThreadPoolExecutor
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace
    from service1 import clientflow_coordinated_viewer as lane
    from service1 import clientflow_qualification_media_overlap as overlap
    from service1.remote_desktop_v2_models import RemoteDesktopClient
    from tests import test_clientflow_coordinated_viewer as fixture

    engine, generation = isolated_postgres
    configure_routes(monkeypatch, engine, tmp_path)
    SQLModel.metadata.create_all(engine, tables=_fk_tables([lane.RemoteDesktopSessionEvent]))
    epoch = datetime.now(timezone.utc) - timedelta(seconds=220)
    sid = fixture.SID
    bound = {key: "synthetic-" + key for key in overlap.SHARED}
    bound.update(client_id=3, credential_id="synthetic-rd", runtime_commit="a"*40,
                 physical_display={"width": 2560, "height": 1080})
    transport = SimpleNamespace(id=str(uuid4()), created_at=epoch)
    retired = epoch + timedelta(seconds=197)
    proof = SimpleNamespace(id=str(uuid4()), created_at=epoch + timedelta(seconds=210),
        details={"transport_retired_at": retired.isoformat(), "result": {"input_completed": {}}})
    binding = {"rd": bound, "livestream": {k: bound[k] for k in overlap.SHARED},
               "tunnel_id": transport.id, "deadline": (epoch + timedelta(seconds=360)).isoformat()}
    value = {"schema_version": 2, "root": fixture.ROOT, "child": fixture.CHILD,
             "restart": fixture.RESTART, "generations": [generation]*3,
             "video_geometry": {"width": 1280, "height": 540}, "short_hidden_ms": 27200,
             "short_hidden_bounds_ms": {"minimum": 27100, "maximum": 27200},
             "long_hidden_ms": 30000, "absolute_ms": 180000}
    naive = epoch.replace(tzinfo=None)
    with Session(engine) as db:
        db.add(RemoteDesktopClient(id=3, status="approved", created_at=naive))
        db.flush()
        db.add(lane.RemoteDesktopSession(id=sid, client_id=3, status="disconnected",
            created_at=naive, expires_at=naive+timedelta(seconds=360),
            disconnected_at=retired.replace(tzinfo=None)))
        db.flush()
        media = db.get(LivestreamV2Generation, generation)
        media.created_at = naive + timedelta(seconds=1)
        media.started_at = naive + timedelta(seconds=2)
        media.last_manifest_at = media.last_upload_at = naive + timedelta(seconds=194)
        media.last_sequence = 194
        for row in fixture.trace():
            if row.event_type in (lane.START, lane.CLOSE):
                row.details["binding"] = binding
            elif row.details["operation"] == "heartbeat":
                row.details["generation_id"] = generation
            db.add(lane.RemoteDesktopSessionEvent(id=str(uuid4()), remote_desktop_session_id=sid,
                created_at=naive+(row.created_at-fixture.NOW), event_type=row.event_type, details=row.details))
        db.commit()

    monkeypatch.setattr(lane.rd, "functional_context", lambda *a, **k: bound)
    monkeypatch.setattr(lane.marker, "context", lambda *a, **k: binding["livestream"])
    monkeypatch.setattr(overlap, "journal", lambda *a, **k: (transport, proof))
    pending = threading.Event()
    entered = []

    def store():
        with Session(engine) as db:
            pid = db.execute(text("SELECT pg_backend_pid()")).scalar_one()
            received = datetime.now(timezone.utc)
            entered.append((pid, received))
            pending.set()
            lane.record_browser_receipt(db, sid, bound, value, now=received)
            db.commit()

    payload = b"synthetic initialization segment"
    with ThreadPoolExecutor(max_workers=1) as pool:
        with Session(engine) as uploader:
            lock_system_client(uploader, 3)
            owner = uploader.execute(text("SELECT pg_backend_pid()")).scalar_one()
            future = pool.submit(store)
            assert pending.wait(3)
            pid, received = entered[0]
            deadline = time.monotonic() + 3
            while owner not in uploader.execute(text("SELECT pg_blocking_pids(:pid)"), {"pid": pid}).scalar_one():
                assert time.monotonic() < deadline, "receipt never waited for uploader"
                time.sleep(0.01)
            livestream_v2.write_hls_file(uploader, client_id=3, generation_id=generation,
                filename="init.mp4", payload=payload, sha256=hashlib.sha256(payload).hexdigest(), sequence=195)
            uploader.commit()
        future.result(timeout=8)

    with Session(engine) as db:
        uploaded = lane.utc(db.get(LivestreamV2Generation, generation).last_upload_at)
        rows = lane.journal(db, sid)
        assert received < uploaded
        with pytest.raises(lane.ReceiptRejected) as denied:
            lane.verify_generation_history(db, value, rows, client_id=3, now=received)
        assert denied.value.stage == "upload_cutoff"
        saved, = lane.events(db, sid, lane.rd.COORDINATED_BROWSER_PROOF)
        assert uploaded <= lane.utc(saved.created_at) <= datetime.now(timezone.utc)
        assert saved.details["receipt"] == value
        windows = {}
        evidence = lane.observe_browser_receipt(db, 3, dict(bound, session_id=sid),
            runtime_commit=bound["runtime_commit"], now=datetime.now(timezone.utc), windows=windows)
        assert evidence["bounded_short_tab_switch_reverified"] is True
        assert evidence["physical_qualification"] is False
        assert windows == {sid: (generation, epoch+timedelta(seconds=82), epoch+timedelta(seconds=181))}
        with pytest.raises(lane.ReceiptRejected) as duplicate:
            lane.record_browser_receipt(db, sid, bound, value, now=datetime.now(timezone.utc))
        assert duplicate.value.stage == "duplicate"
        db.rollback()
