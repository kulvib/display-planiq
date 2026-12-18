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
