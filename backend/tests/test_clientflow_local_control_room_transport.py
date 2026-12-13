from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import json

import pytest

from service1 import clientflow_local_control_room_transport as local
from service1 import clientflow_machine_browser_identity as identity

NOW = datetime(2026, 12, 13, 11, 0, tzinfo=timezone.utc)
SCOPE = {"runtime_commit": "a"*40, "source_commit": "b"*40,
         "release_id": "clientflow-1.4.15-seq-1265", "client_id": 3, "epoch": "c"*64}


def sample(sequence, now=NOW, measured=None):
    measured = now if measured is None else measured
    return {"scope": SCOPE.copy(), "sequence": sequence, "sampled_at": now.isoformat(),
            "control": {"presence": {"status": {"status_reported_at": measured.isoformat()}},
                        "diagnostics": {"updated_at": measured.isoformat(), "client_time_utc": measured.isoformat()}},
            "private_fields": {"kiosk_url": "private-value", "active_network_ip": "private-ip"},
            "media": {"generation_id": "fixture-generation", "generation_state": "running",
                      "generation_current": True, "agent_fresh": True, "media_recent": True,
                      "producer_state": "running", "sequence": sequence,
                      "last_manifest_at": now.isoformat(), "last_upload_at": now.isoformat(),
                      "agent_reported_at": now.isoformat()}}


@pytest.fixture
def journal(monkeypatch):
    rows = []
    monkeypatch.setattr(local, "journal_rows", lambda session, scope: list(reversed(rows)))
    def record(session, scope, key, first, *, now, last=None):
        value = {"scope": scope, "lease_sha256": key, "stage": "issued" if last is None else "read_pair",
                 "first": first, "browser_qualification": False, "physical_qualification": False,
                 "deployment_authorized": False, "promotion_authorized": False}
        if last is not None:
            value["last"] = last
        rows.append(SimpleNamespace(action=local.ACTION, entity_type=local.ENTITY, entity_id=3,
            status="success", actor_user_id=None, actor_username=None, actor_role=None,
            actor_organization_id=None, created_at=now, details=value))
    monkeypatch.setattr(local, "record", record)
    return rows


def test_read_pair_is_single_use_and_never_journals_private_values(journal):
    first = local.deliver(None, sample(1), 1, None, now=NOW)
    lease = first["lease"]
    assert len(lease) == 64 and journal[0].details["lease_sha256"] == local.lease_digest(lease)
    assert lease not in json.dumps(journal[0].details)
    for seconds in (10, 20, 40):
        now = NOW + timedelta(seconds=seconds)
        with pytest.raises(identity.Pending):
            local.deliver(None, sample(2, now, measured=NOW), 2, lease, now=now)
    now = NOW + timedelta(seconds=60)
    with pytest.raises(identity.Denied):
        local.deliver(None, sample(2, now), 2, "f"*64, now=now)
    result = local.deliver(None, sample(2, now), 2, lease, now=now)
    assert result["projection"]["private_fields"]["kiosk_url"] == "private-value"
    assert [r.details["stage"] for r in journal] == ["issued", "read_pair"]
    encoded = json.dumps([r.details for r in journal])
    assert "private-value" not in encoded and "private-ip" not in encoded and lease not in encoded
    with pytest.raises(identity.Denied):
        local.deliver(None, sample(2, now), 2, lease, now=now)
    with pytest.raises(identity.Pending):
        local.deliver(None, sample(1, now), 1, None, now=now)


def test_durable_attempt_cooldown_and_expiry(journal):
    lease = local.deliver(None, sample(1), 1, None, now=NOW)["lease"]
    now = NOW + timedelta(seconds=180)
    with pytest.raises(identity.Denied):
        local.deliver(None, sample(2, now), 2, lease, now=now)
    with pytest.raises(identity.Pending):
        local.deliver(None, sample(1, now), 1, None, now=now)
    for i in (1, 2):
        now = NOW + timedelta(seconds=480*i)
        local.deliver(None, sample(1, now), 1, None, now=now)
    now = NOW + timedelta(seconds=1440)
    with pytest.raises(identity.Pending):
        local.deliver(None, sample(1, now), 1, None, now=now)
    assert len(journal) == 3


@pytest.mark.parametrize("damage", ["credential", "boot", "capability", "configuration", "private"])
def test_private_projection_requires_exact_authenticated_status_and_capability(monkeypatch, damage):
    public = sample(1)["control"]
    raw = {"active_network_type": "LAN", "active_network_ip": "192.0.2.10",
           "active_network_interface": "eth0", "kiosk_url": "https://example.invalid"}
    status = SimpleNamespace(credential_id="credential", boot_id="boot",
                             status_payload={local.CAPABILITY: 1})
    credential = SimpleNamespace(id="credential", domain="status", client_id=3,
                                 revoked_at=None, token_version=0)
    desired = SimpleNamespace(revision=1)
    monkeypatch.setattr(local, "verified_media", lambda *a, **k: sample(1)["media"])
    if damage == "credential": credential.id = "foreign"
    if damage == "boot": status.boot_id = "foreign"
    if damage == "capability": status.status_payload.clear()
    if damage == "configuration": desired.revision = 0
    if damage == "private": raw["active_network_ip"] = ""
    monkeypatch.setattr(local.projection, "verified_control_projection",
        lambda *a, **k: (public, raw, desired, {(3, "status"): status}))
    with pytest.raises((identity.Pending, identity.Denied)):
        local.private_projection(None, None, {"boot_id": "boot"}, SCOPE, credential, now=NOW, sequence=1)


def test_private_projection_is_separate_and_epoch_binds_status_and_configuration(monkeypatch):
    public = sample(1)["control"]
    raw = {"active_network_type": "LAN", "active_network_ip": "192.0.2.10",
           "active_network_interface": "eth0", "kiosk_url": "https://example.invalid", "secret": "excluded"}
    status = SimpleNamespace(credential_id="credential", boot_id="boot",
                             status_payload={local.CAPABILITY: 1})
    credential = SimpleNamespace(id="credential", domain="status", client_id=3,
                                 revoked_at=None, token_version=0)
    desired = SimpleNamespace(revision=1)
    monkeypatch.setattr(local.projection, "verified_control_projection",
        lambda *a, **k: (public, raw, desired, {(3, "status"): status}))
    monkeypatch.setattr(local, "verified_media", lambda *a, **k: sample(1)["media"])
    first = local.private_projection(None, None, {"boot_id": "boot"}, SCOPE, credential, now=NOW, sequence=1)
    assert set(first["private_fields"]) == {"active_network_type", "active_network_ip", "active_network_interface", "kiosk_url"}
    assert "secret" not in json.dumps(first) and first["browser_qualification"] is False
    desired.revision = 2
    second = local.private_projection(None, None, {"boot_id": "boot"}, SCOPE, credential, now=NOW, sequence=1)
    assert first["scope"]["epoch"] != second["scope"]["epoch"]
    credential.token_version = 1
    third = local.private_projection(None, None, {"boot_id": "boot"}, SCOPE, credential, now=NOW, sequence=1)
    assert second["scope"]["epoch"] != third["scope"]["epoch"]


def test_http_read_keeps_scope_denial_nonretryable(monkeypatch):
    from contextlib import contextmanager
    from fastapi import HTTPException
    from service1 import db

    @contextmanager
    def scope(*args, **kwargs):
        try:
            yield None, None, None, {}, {**SCOPE, "client_id": 4}, NOW
        except (ValueError, RuntimeError) as exc:
            raise identity.Pending("scope pending") from exc

    monkeypatch.setattr(db, "IS_PRODUCTION", True)
    monkeypatch.setenv("RENDER_GIT_COMMIT", SCOPE["runtime_commit"])
    monkeypatch.setattr(local, "Session", lambda *args: scope())
    monkeypatch.setattr(local, "require_shared_agent_context", lambda *args, **kwargs: None)
    monkeypatch.setattr(identity, "live_scope", scope)
    with pytest.raises(HTTPException) as exc:
        local.http_read(3, "Bearer fixture", 1, None)
    assert exc.value.status_code == 403


@pytest.mark.parametrize("stage,expected", [("valid", 200), ("foreign", 403),
    ("completed", 403), ("expired", 403), ("invalid_credential", 401), ("pending", 409)])
def test_mounted_asset_route_requires_live_selected_status_lease(monkeypatch, stage, expected):
    from contextlib import contextmanager
    from fastapi import FastAPI, HTTPException
    from service1 import db, clientflow_local_control_room_assets as assets
    from service1.routers.shared_domain import router
    from test_clientflow_release_admin_61a_http import _ASGITestClient

    lease = "1"*64
    key = local.lease_digest(lease)
    current = NOW + timedelta(seconds=180 if stage == "expired" else 30)
    calls = []

    @contextmanager
    def session(*args):
        yield None

    @contextmanager
    def scope(*args, **kwargs):
        assert not kwargs.get("journal")
        if stage == "pending":
            raise identity.Pending("fixture")
        try:
            yield None, None, None, {}, {**SCOPE, "client_id": 4 if stage == "foreign" else 3}, current
        except (ValueError, RuntimeError) as exc:
            raise identity.Pending("scope pending") from exc

    def authenticate(*args, **kwargs):
        assert kwargs == {"client_id": 3, "domain": "status"}
        calls.append("auth")
        if stage == "invalid_credential":
            raise HTTPException(401, "Denied")
        return SimpleNamespace(credential=object())

    def archive():
        calls.append("archive")
        return b"fixture", "e"*64

    monkeypatch.setattr(db, "IS_PRODUCTION", True)
    monkeypatch.setenv("RENDER_GIT_COMMIT", SCOPE["runtime_commit"])
    monkeypatch.setattr(local, "Session", session)
    monkeypatch.setattr(local, "require_shared_agent_context", authenticate)
    monkeypatch.setattr(identity, "live_scope", scope)
    monkeypatch.setattr(local, "private_projection", lambda *a, **k: {"scope": SCOPE})
    monkeypatch.setattr(local, "journal_rows", lambda *a: [])
    monkeypatch.setattr(local, "history", lambda *a: (
        {key: {"sampled_at": NOW.isoformat()}}, {key} if stage == "completed" else set()))
    monkeypatch.setattr(assets, "read_archive", archive)
    app = FastAPI()
    app.include_router(router, prefix="/api")
    response = _ASGITestClient(app).post("/api/status-agent/clients/3/qualification/control-room/assets",
        headers={"Authorization": "Bearer fixture"}, json={"lease": lease})
    assert response.status_code == expected
    assert "auth" in calls
    if stage == "valid":
        assert response.text == "fixture"
        assert response.headers["X-ClientFlow-Asset-SHA256"] == "e"*64
        assert response.headers["X-ClientFlow-Runtime-Commit"] == SCOPE["runtime_commit"]
        assert response.headers["cache-control"] == "no-store"
        assert calls == ["auth", "auth", "archive"]
    else:
        assert "archive" not in calls
        assert "X-ClientFlow-Asset-SHA256" not in response.headers


def test_worker_result_requires_completed_current_lease_exact_asset_and_no_duplicate(journal, monkeypatch):
    from service1 import audit, clientflow_local_control_room_assets as assets

    result = {**{k: True for k in local.RESULT_TRUE}, **{k: False for k in local.RESULT_FALSE}}
    lease = local.deliver(None, sample(1), 1, None, now=NOW)["lease"]
    current = NOW + timedelta(seconds=60)
    records = []

    class Session:
        duplicate = False
        def exec(self, statement):
            return SimpleNamespace(first=lambda: 1 if self.duplicate else None)
        def flush(self):
            pass

    session = Session()
    monkeypatch.setattr(assets, "read_archive", lambda: (b"fixture", "e"*64))
    def add(db, **kwargs):
        records.append(kwargs)
        return SimpleNamespace(created_at=None)
    monkeypatch.setattr(audit, "add_audit_log", add)
    with pytest.raises(identity.Denied):
        local.accept_worker_result(session, SCOPE, lease, "e"*64, result, now=current)
    local.deliver(None, sample(2, current), 2, lease, now=current)
    for wrong in ("foreign", "expired", "asset", "flags", "duplicate"):
        session.duplicate = wrong == "duplicate"
        with pytest.raises(identity.Denied):
            local.accept_worker_result(session, SCOPE, "f"*64 if wrong == "foreign" else lease,
                "f"*64 if wrong == "asset" else "e"*64,
                {**result, "physical_qualification": True} if wrong == "flags" else result,
                now=NOW+timedelta(seconds=180) if wrong == "expired" else current)
    session.duplicate = False
    local.accept_worker_result(session, SCOPE, lease, "e"*64, result, now=current)
    assert len(records) == 1
    assert records[0]["action"] == local.RESULT_ACTION
    details = records[0]["details"]
    assert details["lease_sha256"] == local.lease_digest(lease)
    assert details["browser_qualification"] is False
    assert details["physical_qualification"] is False
    assert "private-value" not in json.dumps(details) and lease not in json.dumps(details)


def test_measured_pair_requires_same_advancing_media_generation(journal):
    lease = local.deliver(None, sample(1), 1, None, now=NOW)["lease"]
    now = NOW + timedelta(seconds=60)
    for changes in ({"generation_id": "foreign"}, {"sequence": 1}):
        last = sample(2, now)
        last["media"].update(changes)
        with pytest.raises(identity.Pending):
            local.deliver(None, last, 2, lease, now=now)
    last = sample(2, now)
    last["media"]["media_recent"] = False
    with pytest.raises(identity.Denied):
        local.deliver(None, last, 2, lease, now=now)
    local.deliver(None, sample(2, now), 2, lease, now=now)
    assert len(journal) == 2


def test_media_projection_uses_same_read_and_independent_publication(monkeypatch):
    from service1 import clientflow_qualification_media_overlap as overlap
    from service1.routers import clients

    raw = {"client_id": 3, "generation_current": True, "agent_fresh": True,
           "media_recent": True, "generation_state": "running", "producer_state": "running",
           "error_code": None, "last_manifest_at": NOW, "last_upload_at": NOW,
           "agent_reported_at": NOW, "last_sequence": 7}
    witness = {"generation_id": "fixture-generation", "manifest_at": NOW.isoformat(),
               "upload_at": NOW.isoformat(), "sequence": 6}
    session = SimpleNamespace(get=lambda *a: SimpleNamespace(id=3))
    monkeypatch.setattr(overlap, "sample", lambda *a, **k: witness)
    monkeypatch.setattr(clients, "_project_livestream_diagnostics", lambda *a: raw)
    observed = local.verified_media(session, {}, SCOPE, now=NOW)
    assert observed["sequence"] == 6 and observed["generation_id"] == witness["generation_id"]
    raw["last_sequence"] = 5
    with pytest.raises(identity.Pending):
        local.verified_media(session, {}, SCOPE, now=NOW)
