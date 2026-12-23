"""Regression: pool pressure must not hold or block the realtime event loop.

The database is an isolated one-connection SQLite QueuePool; it proves
checkout lifetimes and simultaneous access, not production load capacity.
The exact PostgreSQL/Chromium lanes remain mandatory in CI.
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
import os
from types import SimpleNamespace
from urllib.parse import urlsplit
import uuid

os.environ.setdefault("ENVIRONMENT", "development")
os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("SECRET_KEY", "ci-only-secret-key-with-at-least-thirty-two-characters")
os.environ.setdefault("FRONTEND_URL", "http://localhost:5173")
os.environ.setdefault("CORS_ALLOW_ORIGINS", "http://localhost:5173")

import pytest
from fastapi import Depends, FastAPI, HTTPException, Response
from sqlalchemy import event, text
from sqlalchemy.pool import QueuePool
from sqlmodel import Session, SQLModel, create_engine

from service1 import auth, db
from service1.blocking_transaction import run_blocking_transaction
from service1.models import Client
from service1.routers import livestream_media, livestream_v2, terminal
from service1.terminal_v2_models import TerminalClient, TerminalCredential


async def _asgi_get(app, url):
    """Invoke the real ASGI stack without adding an unlocked HTTP client."""
    parsed = urlsplit(url)
    messages = []
    sent = False

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": b"", "more_body": False}
        return {"type": "http.disconnect"}

    async def send(message):
        messages.append(message)

    await app({
        "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1", "method": "GET", "scheme": "http",
        "path": parsed.path, "raw_path": parsed.path.encode("ascii"),
        "query_string": parsed.query.encode("ascii"), "root_path": "",
        "headers": [(b"host", b"testserver")], "client": ("127.0.0.1", 50000),
        "server": ("testserver", 80),
    }, receive, send)
    starts = [message for message in messages if message["type"] == "http.response.start"]
    bodies = [message for message in messages if message["type"] == "http.response.body"]
    assert len(starts) == 1 and bodies and not bodies[-1].get("more_body", False)
    return starts[0]["status"], json.loads(b"".join(message.get("body", b"") for message in bodies))


@pytest.fixture
def database(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'pool.db'}",
        connect_args={"check_same_thread": False},
        poolclass=QueuePool, pool_size=1, max_overflow=0, pool_timeout=1,
    )
    SQLModel.metadata.create_all(engine)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    credential_id = str(uuid.uuid4())
    with Session(engine) as session:
        session.add_all([
            Client(id=73, name="pool proof", status="approved"),
            TerminalClient(id=73, display_name="pool proof", status="approved", created_at=now),
            TerminalCredential(id=credential_id, client_id=73, secret_hash="test",
                               token_version=5, created_at=now),
        ])
        session.commit()
    yield engine, credential_id
    engine.dispose()


def test_terminal_long_poll_releases_only_checkout_before_relay_wait(database, monkeypatch):
    engine, _ = database
    user = SimpleNamespace(id=11, token_version=7, is_superadmin=True, is_active=True)
    app = FastAPI()
    app.include_router(terminal.router)
    checked = []
    binding = "fixture-binding"

    def get_session():
        with Session(engine) as session:
            yield session

    def current_user(session: Session = Depends(db.get_session)):
        session.execute(text("SELECT 1"))
        return user

    def require_binding(*, token, user, session):
        assert token == "fixture-token" and user.id == 11
        session.execute(text("SELECT 1"))
        return binding

    monkeypatch.setattr(terminal, "_terminal_http_browser_binding", require_binding)
    app.dependency_overrides[db.get_session] = get_session
    app.dependency_overrides[auth.get_current_superadmin_user] = current_user
    app.dependency_overrides[auth.oauth2_scheme] = lambda: "fixture-token"

    async def exercise():
        entered, finish = asyncio.Event(), asyncio.Event()

        class Relay:
            scope = {"kind": "terminal_browser", "client_id": 73, "user_id": 11,
                     "user_token_version": 7, "auth_session_binding": binding}
            closed = False

            async def poll_to_http(self, seconds):
                assert seconds == 5
                checked.append(engine.pool.checkedout())
                entered.set()
                await finish.wait()
                return ["message"]

        relay = Relay()

        async def get_relay(relay_id):
            assert relay_id == "fixture"
            return relay

        monkeypatch.setattr(terminal, "get_relay", get_relay)
        path = "/terminal/browser/73/http/fixture/poll?timeout_seconds=5"
        poll = asyncio.create_task(_asgi_get(app, path))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            assert engine.pool.checkedout() == 0
            # A second domain can use the sole connection while terminal waits.
            def simultaneous_read():
                with Session(engine) as session:
                    return session.get(Client, 73).status
            assert await run_blocking_transaction(simultaneous_read) == "approved"
            assert not poll.done()
        finally:
            finish.set()
            status, body = await asyncio.wait_for(poll, 2)
        assert status == 200 and body["messages"] == ["message"]
        assert checked == [0] and engine.pool.checkedout() == 0
        # A relay owned by another token version still fails closed.
        relay.scope["user_token_version"] = 6
        status, _ = await _asgi_get(app, path)
        assert status == 404
        assert checked == [0] and engine.pool.checkedout() == 0
    asyncio.run(exercise())


def test_independent_io_auth_releases_checkout_and_hls_inventory_guard_uses_one_read(database, monkeypatch):
    engine, _ = database
    monkeypatch.setattr(livestream_media, "engine", engine)
    user = SimpleNamespace(id=11, is_superadmin=True, is_active=True, token_version=7)
    for detach in (auth.get_current_user_or_client_for_io, auth.get_current_superadmin_user_for_io):
        with Session(engine) as session:
            session.execute(text("SELECT 1"))
            assert engine.pool.checkedout() == 1
            assert detach(user, session) is user
            assert engine.pool.checkedout() == 0
    reads = []
    def on_read(_conn, _cursor, sql, _params, _ctx, _many):
        if sql.lstrip().upper().startswith("SELECT"):
            reads.append(sql)
    event.listen(engine, "before_cursor_execute", on_read)
    try:
        # Exact two guard calls from the command route, one inventory lookup.
        livestream_v2._require_active_platform_client(
            livestream_v2._require_browser_control_access(user, "73"))
        assert len(reads) == 1
        assert engine.pool.checkedout() == 0
        with pytest.raises(HTTPException) as denied:
            livestream_media.require_hls_access(
                SimpleNamespace(id=12, is_superadmin=False, is_admin=False,
                                role="viewer", organization_id=-123), "73")
        assert denied.value.status_code == 403
    finally:
        event.remove(engine, "before_cursor_execute", on_read)


@pytest.mark.parametrize("endpoint", ["heartbeat", "status", "command"])
@pytest.mark.parametrize("state,expected", [
    ("disabled", 403), ("deleted", 403), ("missing", 404), ("foreign_org", 403),
])
def test_browser_lifecycle_denial_is_checked_before_domain_work_in_one_read(
    database, monkeypatch, endpoint, state, expected,
):
    engine, _ = database
    monkeypatch.setattr(livestream_media, "engine", engine)
    user = SimpleNamespace(id=11, is_superadmin=True, is_active=True, token_version=7)
    client_id = "73"
    if state in {"disabled", "deleted"}:
        with Session(engine) as session:
            row = session.get(Client, 73)
            if state == "disabled":
                row.status = "disabled"
            else:
                row.deleted_at = datetime.now(timezone.utc).replace(tzinfo=None)
            session.add(row)
            session.commit()
    elif state == "missing":
        client_id = "999"
    else:
        user = SimpleNamespace(id=12, is_superadmin=False, is_admin=False,
                               role="bruger", organization_id=-123)

    def unexpected_domain_session(*args, **kwargs):
        pytest.fail("Denied client must not open a Livestream domain session")
    monkeypatch.setattr(livestream_v2, "Session", unexpected_domain_session)
    reads = []
    def on_read(_conn, _cursor, sql, _params, _ctx, _many):
        if sql.lstrip().upper().startswith("SELECT"):
            reads.append(sql)
    event.listen(engine, "before_cursor_execute", on_read)
    try:
        with pytest.raises(HTTPException) as denied:
            if endpoint == "heartbeat":
                livestream_v2.browser_viewer_heartbeat(
                    client_id, livestream_v2.ViewerHeartbeatBody(viewer_id="fixture"),
                    Response(), user=user, token="fixture",
                )
            elif endpoint == "status":
                livestream_v2.browser_viewer_status(client_id, Response(), user=user)
            else:
                livestream_v2.browser_command(
                    client_id, livestream_v2.BrowserCommandBody(action="livestream_start"),
                    Response(), user=user,
                )
        assert denied.value.status_code == expected
        assert len(reads) == 1
        assert engine.pool.checkedout() == 0
    finally:
        event.remove(engine, "before_cursor_execute", on_read)


def test_pool_contention_does_not_block_loop_and_revocation_is_rechecked(database, monkeypatch):
    engine, credential_id = database
    monkeypatch.setattr(terminal, "engine", engine)
    conn = terminal.DomainClientConnection(
        connection_id="fixture", client_id=73, credential_id=credential_id,
        token_version=5, websocket=None)
    async def exercise():
        with engine.connect() as busy:
            busy.execute(text("SELECT 1"))
            task = asyncio.create_task(run_blocking_transaction(
                terminal._terminal_agent_connection_valid, conn))
            # The real database checkout is pending; loop still runs.
            await asyncio.sleep(.05)
            assert not task.done()
        assert await asyncio.wait_for(task, 2) is True
        with Session(engine) as session:
            row = session.get(TerminalCredential, credential_id)
            row.token_version += 1
            session.add(row)
            session.commit()
        assert await run_blocking_transaction(terminal._terminal_agent_connection_valid, conn) is False
        assert engine.pool.checkedout() == 0
    asyncio.run(exercise())


def test_terminal_session_traffic_is_never_forwarded_to_replacement_agent(monkeypatch):
    old_socket, new_socket, browser_socket = object(), object(), object()
    original = terminal.DomainClientConnection(
        connection_id="original", client_id=73, credential_id="cred",
        token_version=5, websocket=old_socket)
    replacement = terminal.DomainClientConnection(
        connection_id="replacement", client_id=73, credential_id="cred",
        token_version=5, websocket=new_socket)
    registry = {73: original}
    observed = []
    replace_after_first = False

    async def send(socket, payload):
        observed.append((socket, payload["type"]))
        if replace_after_first and socket is old_socket:
            registry[73] = replacement

    monkeypatch.setattr(terminal, "DOMAIN_CLIENTS", registry)
    monkeypatch.setattr(terminal, "_send_json", send)

    async def exercise():
        nonlocal replace_after_first
        monkeypatch.setattr(terminal, "LOCK", asyncio.Lock())
        payload = {"type": "close", "session_id": "original-session"}
        assert not await terminal._send_to_domain_agent(73, payload)
        assert not observed
        assert await terminal._send_to_domain_agent(
            73, payload, expected_connection_id="original")
        registry[73] = replacement
        assert not await terminal._send_to_domain_agent(
            73, payload, expected_connection_id="original")
        assert not await terminal._send_to_domain_agent(
            73, payload, expected_connection=original)
        assert observed == [(old_socket, "close")]

        # A multi-message staged script must never hop to a new agent halfway.
        registry[73] = original
        replace_after_first = True
        browser = SimpleNamespace(client_id=73, agent_session_id="original-session",
                                  agent_connection_id="original", websocket=browser_socket)
        assert not await terminal._stage_script_v2(browser, filename="fixture.sh",
                                                   content_b64="eA==")
        assert observed == [(old_socket, "close"), (old_socket, "input"),
                            (browser_socket, "error")]
        assert registry[73] is replacement

    asyncio.run(exercise())


def test_pool_pressure_snapshot_is_query_free(database, monkeypatch):
    engine, _ = database
    monkeypatch.setattr(db, "engine", engine)
    monkeypatch.setattr(db, "DB_MAX_OVERFLOW", 0)
    with engine.connect():
        assert db.database_pool_pressure() == {
            "capacity": 1, "checked_out": 1, "checked_in": 0, "overflow": 0,
        }
    assert db.database_pool_pressure()["checked_out"] == 0
