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
    session = SimpleNamespace(get=lambda *args: row)
    identity = ("sid", "receipt", "rd", 1)
    monkeypatch.setattr(checkpoint, "events", lambda *args: [])
    assert checkpoint.ordinary_rd(session, rd, 7, None, now=now) is None
    assert checkpoint.ordinary_rd(session, rd, 7, identity, now=now) is None
    monkeypatch.setattr(checkpoint, "events", lambda *args: [SimpleNamespace(id="old")])
    assert checkpoint.ordinary_rd(session, rd, 7, identity, now=now) is None
    monkeypatch.setattr(checkpoint, "events", lambda *args: [SimpleNamespace(id="receipt")])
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


def test_checkpoint_is_on_the_production_managed_router_only():
    from service1.routers import clientflow_release_administration as route
    from service1.auth import get_current_superadmin_user, oauth2_scheme
    path = "/clientflow/release-administration/live-browser-checkpoint/{client_id}"
    matches = [r for r in route.managed_router.routes if r.path == path]
    assert len(matches) == 1 and matches[0].methods == {"GET"}
    assert not any(r.path == path for r in route.router.routes)
    dependencies = {d.call for d in matches[0].dependant.dependencies}
    assert {get_current_superadmin_user, oauth2_scheme} <= dependencies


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
    assert relay.operator_checkpoint_identity(3,7,"binding",1) == ("sid","tid","credential",2)
    for user,binding,version in [(8,"binding",1),(7,"other",1),(7,"binding",2)]:
        with pytest.raises(ValueError):
            relay.operator_checkpoint_identity(3,user,binding,version)
    tunnel.closed.set()
    with pytest.raises(ValueError):
        relay.operator_checkpoint_identity(3,7,"binding",1)
