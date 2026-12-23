from datetime import datetime, timezone
from types import SimpleNamespace
import pytest

from service1 import clientflow_operator_browser_checkpoint as checkpoint
from service1 import clientflow_qualification_media_overlap as overlap


def bindings():
    base = {key: key for key in overlap.SHARED}
    return {**base, "credential_id": "rd"}, {**base, "credential_id": "ls"}


def test_epoch_rejects_mismatched_installation_and_binds_both_credentials():
    rd, ls = bindings()
    digest = checkpoint.epoch_digest(rd, ls, 1)
    assert len(digest) == 64
    for key in overlap.SHARED:
        with pytest.raises(ValueError):
            checkpoint.epoch_digest(rd, {**ls, key: "different"}, 1)
    assert checkpoint.epoch_digest(rd, {**ls, "credential_id": "new"}, 1) != digest
    assert checkpoint.epoch_digest(rd, ls, 2) != digest
    with pytest.raises(ValueError):
        checkpoint.epoch_digest(rd, ls, True)


def test_ordinary_rd_requires_exact_live_tunnel_and_server_receipt(monkeypatch):
    rd, _ = bindings()
    rd.update(client_id=3, token_version=1)
    now = datetime.now(timezone.utc)
    from datetime import timedelta
    row = SimpleNamespace(id="sid", client_id=3, requested_by_user_id=7,
                          status="authorized", disconnected_at=None,
                          expires_at=now+timedelta(seconds=30))
    receipts = {}
    session = SimpleNamespace(get=lambda model, key:
        row if model is checkpoint.RemoteDesktopSession and key == "sid" else receipts.get(key))
    identity = ("sid", "receipt", "rd", 1)
    assert checkpoint.ordinary_rd(session, rd, 7, None, now=now) is None
    assert checkpoint.ordinary_rd(session, rd, 7, identity, now=now) is None
    receipts.update({str(i): SimpleNamespace(id=str(i)) for i in range(10)})
    assert checkpoint.ordinary_rd(session, rd, 7, identity, now=now) is None
    receipts["receipt"] = SimpleNamespace(id="receipt")
    monkeypatch.setattr(checkpoint.rd, "verify",
        lambda *args, **kwargs: {"encrypted_bidirectional_transport_observed": True})
    assert checkpoint.ordinary_rd(session, rd, 7, identity, now=now) == checkpoint.digest(
        ["operator-rd-v1", "sid", "receipt"])
    with pytest.raises(ValueError):
        checkpoint.ordinary_rd(session, rd, 8, identity, now=now)
    with pytest.raises(ValueError):
        checkpoint.ordinary_rd(session, rd, 7, ("sid", "receipt", "other", 1), now=now)
    row.status = "disconnected"
    with pytest.raises(ValueError):
        checkpoint.ordinary_rd(session, rd, 7, identity, now=now)


@pytest.mark.parametrize("endpoint,method", [
    ("live-browser-checkpoint", "GET"),
    ("live-browser-order-receipts", "GET"),
    ("live-browser-receipt", "POST"),
])
def test_checkpoint_is_on_the_production_managed_router_only(endpoint, method):
    from service1.routers import clientflow_release_administration as route
    from service1.auth import (
        get_current_superadmin_user, get_current_superadmin_user_for_io, oauth2_scheme,
    )
    from service1.db import get_session

    path = "/clientflow/release-administration/" + endpoint + "/{client_id}"
    matches = [r for r in route.managed_router.routes if r.path == path]
    assert len(matches) == 1 and matches[0].methods == {method}
    assert not any(r.path == path for r in route.router.routes)

    # The I/O boundary must inherit the canonical superadmin authentication,
    # not replace it; its cached request DB session must be the same one.
    dependencies = {d.call: d for d in matches[0].dependant.dependencies}
    assert {get_current_superadmin_user_for_io, oauth2_scheme} <= dependencies.keys()
    release = dependencies[get_current_superadmin_user_for_io]
    nested = {d.call: d for d in release.dependencies}
    assert {get_current_superadmin_user, get_session} <= nested.keys()
    canonical = {d.call: d for d in nested[get_current_superadmin_user].dependencies}
    assert {oauth2_scheme, get_session} <= canonical.keys()
    assert nested[get_session].use_cache and canonical[get_session].use_cache
    assert nested[get_session].call is canonical[get_session].call is get_session
    assert nested[get_session].scope == canonical[get_session].scope


def test_relay_checkpoint_rejects_foreign_login_client_and_closed_tunnel(monkeypatch):
    from service1.routers import native_rdp_tunnel as relay
    control = SimpleNamespace(credential_id="credential", token_version=2)
    tunnel = relay.NativeRdpTunnel(client_id=3, session_id="sid", tunnel_id="tid",
        user_id=7, browser=SimpleNamespace(), agent=SimpleNamespace(),
        control_channel=control, agent_credential_id="credential",
        agent_token_version=2, managed_request_id="request", observation_attempted=True)
    tunnel.ready.set()
    tunnel.browser_to_agent.record(1)
    tunnel.agent_to_browser.record(1)
    browser = SimpleNamespace(client_id=3,user_id=7,auth_session_binding="binding",
        user_token_version=1,native_rdp_managed_request_id="request",
        native_rdp_managed_ready=True,native_rdp_managed_channel=control,native_idle=None)
    monkeypatch.setattr(relay, "_CLIENT_TUNNELS", {3:"tid"})
    monkeypatch.setattr(relay, "_TUNNELS", {"tid":tunnel})
    monkeypatch.setattr(relay, "BROWSERS", {"sid":browser})
    monkeypatch.setattr(relay, "CONTROL_AGENTS", {3:control})
    assert relay.operator_checkpoint_identity(4,7,"binding",1) is None
    monkeypatch.setattr(relay, "_CLIENT_TUNNELS", {})
    with pytest.raises(ValueError):
        relay.operator_checkpoint_identity(3,7,"binding",1)
    monkeypatch.setattr(relay, "_CLIENT_TUNNELS", {3:"tid"})
    assert relay.operator_checkpoint_identity(3,7,"binding",1) == ("sid","tid","credential",2)
    for user,binding,version in [(8,"binding",1),(7,"other",1),(7,"binding",2)]:
        with pytest.raises(ValueError):
            relay.operator_checkpoint_identity(3,user,binding,version)
    from service1.clientflow_operator_checkpoint_diagnostics import denial_reason
    cases = [
        (tunnel, "agent", None, "relay_sockets"),
        (tunnel, "observation_attempted", False, "relay_traffic"),
        (tunnel.browser_to_agent, "frames", 0, "relay_traffic"),
        (tunnel.agent_to_browser, "frames", 0, "relay_traffic"),
        (tunnel, "control_channel", object(), "relay_control"),
        (control, "credential_id", "foreign", "relay_credential"),
        (control, "token_version", 3, "relay_credential"),
        (browser, "native_rdp_managed_request_id", "foreign", "relay_managed_request"),
        (browser, "native_rdp_managed_ready", False, "relay_managed_channel"),
        (browser, "native_rdp_managed_channel", object(), "relay_managed_channel"),
        (browser, "native_idle", SimpleNamespace(expired=lambda now: True), "relay_idle"),
    ]
    for owner, name, value, reason in cases:
        previous = getattr(owner, name)
        monkeypatch.setattr(owner, name, value)
        with pytest.raises(ValueError) as failed:
            relay.operator_checkpoint_identity(3,7,"binding",1)
        assert denial_reason(failed.value) == reason
        monkeypatch.setattr(owner, name, previous)
        assert relay.operator_checkpoint_identity(3,7,"binding",1) == ("sid","tid","credential",2)
    tunnel.ready.clear()
    with pytest.raises(ValueError) as failed:
        relay.operator_checkpoint_identity(3,7,"binding",1)
    assert denial_reason(failed.value) == "relay_sockets"
    tunnel.ready.set()
    tunnel.closed.set()
    with pytest.raises(ValueError) as failed:
        relay.operator_checkpoint_identity(3,7,"binding",1)
    assert denial_reason(failed.value) == "relay_sockets"

@pytest.mark.parametrize("case,expected",[
    ("valid",200), ("no_token",401), ("canonical_denied",403), ("ordinary",403), ("revoked",401),
    ("read_write",409), ("relay_changed",409), ("relay_not_ready",409),
    ("projection_denied",409), ("database_error",409), ("non_production",503),
])
def test_mounted_checkpoint_http_admission_and_transaction(case, expected, monkeypatch, caplog):
    """Exercise the actual HTTP handler; substitute only external IO in CI."""
    from contextlib import nullcontext
    from fastapi import Depends, FastAPI, HTTPException
    from sqlalchemy.exc import SQLAlchemyError
    import logging
    caplog.set_level(logging.INFO, logger="service1.clientflow_operator_checkpoint_diagnostics")
    from service1 import auth, db, rate_limit
    from service1.clientflow_machine_install import DB_URL
    from service1.routers import clientflow_release_administration as route
    from service1.routers import native_rdp_tunnel as relay
    from tests.test_clientflow_release_admin_61a_http import _ASGITestClient

    app = FastAPI()
    app.include_router(route.managed_router, prefix="/api")
    actor = SimpleNamespace(id=7, is_superadmin=case!="ordinary",
                            is_active=True, token_version=1)
    auth_sessions = []
    def auth_session():
        resource = SimpleNamespace(closed=False)
        def close():
            resource.closed = True
        resource.close = close
        auth_sessions.append(resource)
        yield resource
    def canonical_user(session=Depends(db.get_session)):
        assert auth_sessions == [session] and not session.closed
        if case == "canonical_denied":
            raise HTTPException(403, "Canonical superadmin denied")
        return actor
    app.dependency_overrides[db.get_session] = auth_session
    app.dependency_overrides[auth.get_current_superadmin_user] = canonical_user
    monkeypatch.setattr(db, "IS_PRODUCTION", case!="non_production")
    monkeypatch.setenv("DATABASE_URL", DB_URL)
    monkeypatch.setenv("RENDER_GIT_COMMIT", "a"*40)
    monkeypatch.setattr(rate_limit, "enforce_key_rate_limit", lambda **kwargs: None)
    monkeypatch.setattr(auth, "get_access_token_session_binding", lambda *args: "b"*64)
    def revalidate(*args, **kwargs):
        if case=="revoked":
            raise HTTPException(401, "Session expired")
        return "b"*64
    monkeypatch.setattr(auth, "require_active_browser_auth_session_binding", revalidate)
    sql = []
    def execute(statement):
        sql.append(str(statement))
        if case=="database_error":
            raise SQLAlchemyError("secret SQL fixture")
        return SimpleNamespace(scalar_one=lambda: "off" if case=="read_write" else "on")
    connection = SimpleNamespace(begin=lambda: nullcontext(), execute=execute)
    def connect():
        # A separate transaction must not acquire its connection until the
        # shared request authentication session has returned its checkout.
        assert len(auth_sessions) == 1 and auth_sessions[0].closed
        return nullcontext(connection)
    monkeypatch.setattr(db, "engine", SimpleNamespace(
        dialect=SimpleNamespace(name="postgresql"),
        connect=connect))
    session = SimpleNamespace(get=lambda *args: actor)
    monkeypatch.setattr(route, "Session", lambda **kwargs: nullcontext(session))
    identities = iter([None, ("sid","tid","cred",1) if case=="relay_changed" else None])
    def identity(*args):
        if case=="relay_not_ready":
            raise ValueError("Native relay control channel differs")
        return next(identities)
    monkeypatch.setattr(relay, "operator_checkpoint_identity", identity)
    observed = []
    def observe(session, client_id, **kwargs):
        observed.append((client_id, kwargs))
        if case=="projection_denied":
            kwargs["trace"].mark("control_projection")
            raise ValueError("private projection fixture")
        return {"physical_qualification": False, "promotion_authorized": False,
                "deployment_authorized": False}
    monkeypatch.setattr(checkpoint, "observe", observe)
    client = _ASGITestClient(app)
    path = "/api/clientflow/release-administration/live-browser-checkpoint/3"
    headers = {} if case=="no_token" else {"Authorization":"Bearer test-only-token"}
    response = client.get(path, headers=headers)
    assert response.status_code == expected
    assert bool(observed) == (case in {"valid","relay_changed","projection_denied"})
    if case == "canonical_denied":
        assert sql == []
    denials = [row.getMessage() for row in caplog.records
               if row.getMessage().startswith("operator_browser_checkpoint_denied ")]
    reasons = {
        "read_write": ("snapshot_configure", "snapshot_not_read_only"),
        "relay_changed": ("relay_after", "relay_replaced"),
        "relay_not_ready": ("relay_before", "relay_control"),
        "projection_denied": ("control_projection", "validation_denied"),
        "database_error": ("snapshot_configure", "database_unavailable"),
    }
    if case in reasons:
        phase, reason = reasons[case]
        assert len(denials) == 1
        assert denials[0].startswith(f"operator_browser_checkpoint_denied phase={phase} reason={reason} ")
        assert response.json() == {"detail": "Live-kvalifikationens aktuelle evidens mangler"}
        assert "fixture" not in denials[0]
    else:
        assert not denials
    if case=="valid":
        assert sql == ["SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY",
                       "SET LOCAL statement_timeout = '10s'",
                       "SET LOCAL lock_timeout = '2s'", "SHOW transaction_read_only"]
        assert observed[0][0] == 3 and observed[0][1]["user_id"] == 7
        assert observed[0][1]["auth_binding"] == "b"*64
        assert observed[0][1]["relay"] is None
        assert set(response.json().values()) == {False}
    assert client.post(path, headers=headers, json={}).status_code == 405


@pytest.mark.parametrize("case,expected",[
    ("valid",200),("no_token",401),("ordinary",403),("revoked",401),
    ("read_write",409),("non_production",503),("unconfigured",503),("key_changed",409),
])
def test_order_history_http_is_bounded_read_only_and_actor_scoped(case,expected,monkeypatch):
    from contextlib import nullcontext
    from fastapi import FastAPI,HTTPException
    from service1 import auth,db,rate_limit,clientflow_qualification_installation
    from service1 import clientflow_operator_browser_receipt as receipt
    from service1 import clientflow_operator_order_receipts as orders
    from service1.clientflow_machine_install import DB_URL
    from service1.routers import clientflow_release_administration as route
    from tests.test_clientflow_release_admin_61a_http import _ASGITestClient

    app=FastAPI()
    app.include_router(route.managed_router,prefix="/api")
    actor=SimpleNamespace(id=7,is_superadmin=case!="ordinary",is_active=True,token_version=1)
    app.dependency_overrides[auth.get_current_superadmin_user]=lambda:actor
    monkeypatch.setattr(db,"IS_PRODUCTION",case!="non_production")
    monkeypatch.setenv("DATABASE_URL",DB_URL)
    monkeypatch.setenv("RENDER_GIT_COMMIT","a"*40)
    keys = iter([bytes(32), b"x"*32]) if case=="key_changed" else None
    monkeypatch.setattr(receipt,"key_bytes",lambda:next(keys) if keys is not None else
                        None if case=="unconfigured" else bytes(32))
    monkeypatch.setattr(rate_limit,"enforce_key_rate_limit",lambda **kwargs:None)
    monkeypatch.setattr(auth,"get_access_token_session_binding",lambda *args:"b"*64)
    def revalidate(*args,**kwargs):
        if case=="revoked":
            raise HTTPException(401,"Session expired")
        return "b"*64
    monkeypatch.setattr(auth,"require_active_browser_auth_session_binding",revalidate)
    sql=[]
    def execute(statement):
        sql.append(str(statement))
        return SimpleNamespace(scalar_one=lambda:"off" if case=="read_write" else "on")
    connection=SimpleNamespace(begin=lambda:nullcontext(),execute=execute)
    monkeypatch.setattr(db,"engine",SimpleNamespace(dialect=SimpleNamespace(name="postgresql"),
        connect=lambda:nullcontext(connection)))
    session=SimpleNamespace(get=lambda *args:actor)
    monkeypatch.setattr(route,"Session",lambda **kwargs:nullcontext(session))
    monkeypatch.setattr(clientflow_qualification_installation,"resolve",lambda *args:None)
    seen=[]
    def discover(session,client_id,actor_id,**kwargs):
        seen.append((client_id,actor_id))
        return {"client_id":client_id,"actor_id":actor_id,"locators":dict.fromkeys(orders.KINDS),
                "promotion_authorized":False,"deployment_authorized":False}
    monkeypatch.setattr(orders,"discover",discover)
    client=_ASGITestClient(app)
    path="/api/clientflow/release-administration/live-browser-order-receipts/3"
    headers={} if case=="no_token" else {"Authorization":"Bearer test-only-token"}
    response=client.get(path,headers=headers)
    assert response.status_code==expected
    assert seen==([(3,7)] if case in {"valid","key_changed"} else [])
    if case=="valid":
        import hashlib
        assert response.headers["X-ClientFlow-Operator-Key-Id"]==hashlib.sha256(bytes(32)).hexdigest()
        assert response.headers["X-ClientFlow-Runtime-Commit"]=="a"*40
        assert sql==["SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY",
            "SET LOCAL statement_timeout = '10s'","SET LOCAL lock_timeout = '2s'","SHOW transaction_read_only"]
        assert response.json()["locators"]==dict.fromkeys(orders.KINDS)
    else:
        assert "X-ClientFlow-Operator-Key-Id" not in response.headers
        assert "X-ClientFlow-Runtime-Commit" not in response.headers
    assert client.post(path,headers=headers,json={}).status_code==405


def test_pending_media_diagnostics_are_content_free():
    assert checkpoint._media_pending_reason(ValueError("Generation media evidence incomplete")) == "media_publication_incomplete"
    assert checkpoint._media_pending_reason(ValueError("Producer and uploader do not corroborate published media")) == "media_agent_corroboration_missing"
    assert checkpoint._media_pending_reason(ValueError("untrusted-sensitive-detail")) == "media_validation_denied"


@pytest.mark.parametrize("case,phase,reason", [
    ("rd_missing", "rd_binding", "rd_binding_missing"),
    ("ls_missing", "ls_binding", "ls_binding_missing"),
    ("admin_missing", "release_projection", "release_projection_missing"),
    ("control_missing", "control_projection", "control_projection_missing"),
    ("valid", None, None),
])
def test_actual_observation_trace_preserves_independent_projection_gates(case, phase, reason, monkeypatch, caplog):
    import logging
    from service1.clientflow_operator_checkpoint_diagnostics import CheckpointTrace
    from scripts import clientflow_qualification_control_room as control
    from scripts import clientflow_qualification_release_administration as admin
    caplog.set_level(logging.INFO, logger="service1.clientflow_operator_checkpoint_diagnostics")
    rd, ls = bindings()
    rd["client_id"] = ls["client_id"] = 3
    now = datetime.now(timezone.utc)
    epoch = SimpleNamespace(id=rd["deployment_id"], completed_at=now)
    policy = SimpleNamespace(revision=1, enabled=False)
    monkeypatch.setattr(checkpoint, "resolve", lambda *args: (epoch, policy))
    monkeypatch.setattr(checkpoint.rd, "context", lambda *args, **kwargs: None if case=="rd_missing" else rd)
    monkeypatch.setattr(checkpoint.ls, "context", lambda *args, **kwargs: None if case=="ls_missing" else ls)
    monkeypatch.setattr(admin, "reader", lambda *args: lambda: {})
    monkeypatch.setattr(admin, "compare_projection", lambda *args, **kwargs: None if case=="admin_missing" else {})
    monkeypatch.setattr(control, "observe", lambda *args, **kwargs: None if case=="control_missing" else {})
    trace = CheckpointTrace()
    def observe():
        return checkpoint.observe(object(), 3, user_id=7, auth_binding="b"*64,
            runtime_commit="a"*40, now=now, relay=None, trace=trace)
    if case=="valid":
        actual = observe()
        assert actual["rd_present"] is False and actual["rd"] is None
        assert actual["control_room_projection_verified"] is True
        assert actual["release_administration_projection_verified"] is True
        assert not actual["physical_qualification"] and not actual["promotion_authorized"]
        assert not actual["deployment_authorized"]
        assert "trace" not in actual
    else:
        with pytest.raises(ValueError) as failed:
            observe()
        trace.denied(failed.value)
        assert any(row.getMessage().startswith(
            f"operator_browser_checkpoint_denied phase={phase} reason={reason} ")
                   for row in caplog.records)
