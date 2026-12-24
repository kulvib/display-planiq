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
    monkeypatch.setattr(local, "result_rows", lambda session, scope: [])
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
        if kwargs.get("journal"):
            assert kwargs["journal_client_id"] == 3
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

    current = NOW + timedelta(seconds=60)
    result = {**{k: True for k in local.RESULT_TRUE}, **{k: False for k in local.RESULT_FALSE},
              "first_projection_sha256": local.digest(sample(1)),
              "last_projection_sha256": local.digest(sample(2, current))}
    lease = local.deliver(None, sample(1), 1, None, now=NOW)["lease"]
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
    for wrong in ("foreign", "expired", "asset", "flags", "duplicate", "projection"):
        session.duplicate = wrong == "duplicate"
        with pytest.raises(identity.Denied):
            local.accept_worker_result(session, SCOPE, "f"*64 if wrong == "foreign" else lease,
                "f"*64 if wrong == "asset" else "e"*64,
                {**result, "physical_qualification": True} if wrong == "flags" else
                {**result, "last_projection_sha256": "f"*64} if wrong == "projection" else result,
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


def test_completed_read_without_result_can_retry_only_within_original_budget(journal, monkeypatch):
    lease = local.deliver(None, sample(1), 1, None, now=NOW)["lease"]
    at = NOW + timedelta(seconds=60)
    local.deliver(None, sample(2, at), 2, lease, now=at)
    with pytest.raises(identity.Pending):
        local.deliver(None, sample(1, at), 1, None, now=at)
    retry = NOW + timedelta(seconds=480)
    lease2 = local.deliver(None, sample(1, retry), 1, None, now=retry)["lease"]
    end = retry + timedelta(seconds=60)
    local.deliver(None, sample(2, end), 2, lease2, now=end)
    monkeypatch.setattr(local, "result_rows", lambda *a: [object()])
    at = NOW + timedelta(seconds=960)
    with pytest.raises(identity.Pending):
        local.deliver(None, sample(1, at), 1, None, now=at)
    monkeypatch.setattr(local, "result_rows", lambda *a: [])
    local.deliver(None, sample(1, at), 1, None, now=at)
    with pytest.raises(identity.Pending):
        at = NOW + timedelta(seconds=1440)
        local.deliver(None, sample(1, at), 1, None, now=at)


def test_durable_worker_receipt_reverified_after_media_stops(journal, monkeypatch):
    from copy import deepcopy
    from service1.livestream_v2_models import LivestreamV2Generation

    first = sample(1)
    end = NOW + timedelta(seconds=60)
    last = sample(2, end)
    lease = local.deliver(None, first, 1, None, now=NOW)["lease"]
    local.deliver(None, last, 2, lease, now=end)
    current = NOW + timedelta(seconds=100)
    result = {**{k: True for k in local.RESULT_TRUE}, **{k: False for k in local.RESULT_FALSE},
              "first_projection_sha256": local.digest(first), "last_projection_sha256": local.digest(last)}
    details = {"scope": SCOPE, "lease_sha256": local.lease_digest(lease), "asset_sha256": "e"*64,
               "first": journal[-1].details["first"], "last": journal[-1].details["last"],
               "result": result, **{k: False for k in local.RESULT_FALSE}}
    row = SimpleNamespace(action=local.RESULT_ACTION, entity_type=local.ENTITY, entity_id=3,
                          status="success", actor_user_id=None, actor_username=None, actor_role=None,
                          actor_organization_id=None, created_at=end+timedelta(seconds=5), details=details)
    generation = SimpleNamespace(id=first["media"]["generation_id"], client_id=3, state="stopped",
        error_code=None, created_at=NOW-timedelta(seconds=5), started_at=NOW-timedelta(seconds=3),
        last_manifest_at=end, last_upload_at=end, last_sequence=2,
        stopped_at=end+timedelta(seconds=1), superseded_at=None)
    def get(model, key):
        assert model is LivestreamV2Generation and key == generation.id
        return generation
    session = SimpleNamespace(get=get)
    def verify(value=row):
        return local.verify_result_row(session, value, SCOPE, now=current,
                                      completed_at=NOW-timedelta(seconds=10), asset_sha256="e"*64)
    proof = verify()
    assert proof["media_history_reverified"] is True and proof["exact_projection_digests_verified"] is True
    assert proof["physical_qualification"] is False
    assert "local_control_receipt_version" not in proof
    versioned = deepcopy(row)
    versioned.details["result"].update(schema_version=2, same_document_verified=True,
        first_domains=dict.fromkeys(local.RESULT_DOMAINS, True),
        last_domains=dict.fromkeys(local.RESULT_DOMAINS, True))
    proof_v2 = verify(versioned)
    assert proof_v2["local_control_receipt_version"] == 2
    assert proof_v2["rendered_domain_pair_receipt_reverified"] is True
    assert proof_v2["same_document_receipt_reverified"] is True
    assert proof_v2["physical_qualification"] is False
    from service1 import clientflow_local_control_room_assets as assets
    from service1 import clientflow_coordinated_viewer as lane
    monkeypatch.setattr(assets, "read_archive", lambda: (b"archive", "e"*64))
    monkeypatch.setattr(local, "current_observation_scope", lambda *a, **k: (
        SCOPE, SimpleNamespace(id="deployment", completed_at=NOW-timedelta(seconds=10)),
        SimpleNamespace(revision=1), {**SCOPE, "boot_id":"boot", "deployment_id":"deployment",
                                      "credential_id":"rd-credential"}))
    monkeypatch.setattr(local, "result_rows", lambda *a: [versioned])
    monkeypatch.setattr(lane, "observe_browser_receipt", lambda *a, **k: pytest.fail("second RD scan"))
    functional = {"session_id": "rd", "deployment_id": "deployment", "boot_id": "boot",
                  "runtime_commit": SCOPE["runtime_commit"], "credential_id": "rd-credential"}
    def join(windows, **changes):
        return local.observe(session, 3, runtime_commit=SCOPE["runtime_commit"], now=current,
                             functional={**functional, **changes}, windows=windows)
    window = (generation.id, NOW-timedelta(seconds=1), end+timedelta(seconds=1))
    for field in functional:
        with pytest.raises(identity.Denied):
            join({"rd":window}, **{field:"different"})
    with pytest.raises(identity.Denied):
        join({"rd":window, "other":window})
    for windows in ({}, {"rd":("wrong",window[1],window[2])},
                    {"rd":(generation.id,window[1],end-timedelta(seconds=1))}):
        assert join(windows)["coordinated_rd_livestream_control_pair_reverified"] is False
    assert join({"rd":window})["coordinated_bounded_tab_switch_reverified"] is True
    assert join({"rd":window})["coordinated_epoch_reverified"] is True
    assert join({"rd":window})["rendered_before_viewer_expiry"] is False
    timely = (generation.id, window[1], versioned.created_at)
    assert join({"rd":timely})["rendered_before_viewer_expiry"] is True
    late = (generation.id, window[1], versioned.created_at - timedelta(microseconds=1))
    assert join({"rd":late})["rendered_before_viewer_expiry"] is False
    monkeypatch.setattr(local, "result_rows", lambda *a: [versioned, versioned])
    with pytest.raises(identity.Denied):
        join({"rd":window})
    versioned.details["result"]["last_domains"]["network"] = False
    with pytest.raises(identity.Denied):
        verify(versioned)
    for field in ("first_projection_sha256", "last_projection_sha256"):
        wrong = deepcopy(row)
        wrong.details["result"][field] = "f"*64
        with pytest.raises(identity.Denied):
            verify(wrong)
    wrong = deepcopy(row)
    wrong.details["scope"] = {**SCOPE, "epoch": "f"*64}
    with pytest.raises(identity.Denied):
        verify(wrong)
    generation.last_sequence = 1
    with pytest.raises(identity.Denied):
        verify()
    generation.last_sequence = 2
    generation.stopped_at = NOW
    with pytest.raises(identity.Denied):
        verify()


def test_control_room_retry_uses_only_current_durable_read_budget(journal,monkeypatch):
    context=(SCOPE,object(),object(),object())
    monkeypatch.setattr(local,"current_observation_scope",lambda *a,**k:context)
    def eligible(now):
        return local.retry_available(None,3,runtime_commit=SCOPE["runtime_commit"],now=now)
    assert eligible(NOW)
    local.deliver(None,sample(1),1,None,now=NOW)
    assert not eligible(NOW+timedelta(seconds=479))
    for i in (1,2):
        at=NOW+timedelta(seconds=480*i)
        assert eligible(at)
        local.deliver(None,sample(1,at),1,None,now=at)
    assert not eligible(NOW+timedelta(seconds=1440))
    journal.clear()
    monkeypatch.setattr(local,"result_rows",lambda *a:[object()])
    assert not eligible(NOW)
    monkeypatch.setattr(local,"current_observation_scope",lambda *a,**k:None)
    assert not eligible(NOW)


def test_versioned_local_worker_requires_exact_domain_and_document_receipts():
    from copy import deepcopy
    legacy = {**{k: True for k in local.RESULT_TRUE}, **{k: False for k in local.RESULT_FALSE},
              **{k: "a"*64 for k in local.RESULT_DIGESTS}}
    result = dict(legacy, schema_version=2, same_document_verified=True,
                  first_domains=dict.fromkeys(local.RESULT_DOMAINS, True),
                  last_domains=dict.fromkeys(local.RESULT_DOMAINS, True))
    assert local.validate_worker_result(legacy) == legacy
    assert local.validate_worker_result(result) == result
    for phase in ("first_domains", "last_domains"):
        for name in local.RESULT_DOMAINS:
            for replacement in (False, 1, None):
                invalid = deepcopy(result)
                invalid[phase][name] = replacement
                with pytest.raises(identity.Denied):
                    local.validate_worker_result(invalid)
    for invalid in (dict(result, schema_version=3), dict(result, schema_version=True),
                    dict(result, same_document_verified=False), dict(result, promotion_authorized=True),
                    {**legacy, "first_domains": result["first_domains"]}):
        with pytest.raises(identity.Denied):
            local.validate_worker_result(invalid)


def test_local_control_room_http_body_preserves_both_worker_versions():
    from copy import deepcopy
    from pydantic import ValidationError
    from service1.routers.shared_domain import LocalControlResultBody

    legacy = {**{k: True for k in local.RESULT_TRUE}, **{k: False for k in local.RESULT_FALSE},
              **{k: "a"*64 for k in local.RESULT_DIGESTS}}
    result = dict(legacy, schema_version=2, same_document_verified=True,
                  first_domains=dict.fromkeys(local.RESULT_DOMAINS, True),
                  last_domains=dict.fromkeys(local.RESULT_DOMAINS, True))

    def decode(payload):
        return LocalControlResultBody.model_validate_json(json.dumps({
            "lease": "1"*64, "asset_sha256": "a"*64, "result": payload})).result

    for valid in (legacy, result):
        decoded = decode(valid)
        assert local.validate_worker_result(decoded) == valid
    invalid = deepcopy(result)
    invalid["first_domains"]["unexpected"] = True
    with pytest.raises(ValidationError):
        decode(invalid)
    invalid = deepcopy(result)
    invalid["last_domains"]["network"] = "true"
    with pytest.raises(ValidationError):
        decode(invalid)
    with pytest.raises(ValidationError):
        decode(dict(result, unexpected=True))
    with pytest.raises(identity.Denied):
        local.validate_worker_result(decode(dict(result, schema_version=True)))


@pytest.mark.parametrize("stage", ["committed", "denied", "commit_failed"])
def test_worker_result_refresh_is_requested_only_after_successful_scope_commit(monkeypatch, stage):
    from contextlib import contextmanager
    from fastapi import HTTPException
    from service1 import db, clientflow_qualification_evidence_snapshot as snapshot

    events = []
    @contextmanager
    def session(*args):
        yield None

    @contextmanager
    def scope(*args, **kwargs):
        assert kwargs["journal"] is True and kwargs["journal_client_id"] == 3
        yield None, None, None, {}, SCOPE, NOW
        if stage == "commit_failed":
            raise RuntimeError("fixture commit failure")
        events.append("committed")

    def accept(*args, **kwargs):
        events.append("validated")
        if stage == "denied":
            raise identity.Denied("fixture denied")

    monkeypatch.setattr(db, "IS_PRODUCTION", True)
    monkeypatch.setenv("RENDER_GIT_COMMIT", SCOPE["runtime_commit"])
    monkeypatch.setattr(local, "Session", session)
    monkeypatch.setattr(local, "require_shared_agent_context", lambda *a, **k: SimpleNamespace(credential=object()))
    monkeypatch.setattr(identity, "live_scope", scope)
    monkeypatch.setattr(local.projection, "verified_control_projection", lambda *a, **k: (None, None, None, {}))
    monkeypatch.setattr(local, "scope_for_status", lambda *a, **k: SCOPE)
    monkeypatch.setattr(local, "accept_worker_result", accept)
    monkeypatch.setattr(snapshot, "request_refresh", lambda: events.append("refresh"))
    result = {**{k: True for k in local.RESULT_TRUE}, **{k: False for k in local.RESULT_FALSE},
              **{k: "a"*64 for k in local.RESULT_DIGESTS}}
    if stage == "committed":
        assert local.http_result(3, "Bearer fixture", "1"*64, "e"*64, result).status_code == 200
        assert events == ["validated", "committed", "refresh"]
    else:
        with pytest.raises(HTTPException) as exc:
            local.http_result(3, "Bearer fixture", "1"*64, "e"*64, result)
        assert exc.value.status_code == (403 if stage == "denied" else 503)
        assert events == ["validated"]


def test_orphaned_control_result_needs_new_generation_live_child_and_cooldown(journal, monkeypatch):
    from service1.routers import remote_desktop_v2 as broker
    end = NOW + timedelta(seconds=60)
    lease = local.deliver(None, sample(1), 1, None, now=NOW)["lease"]
    local.deliver(None, sample(2, end), 2, lease, now=end)
    old = SimpleNamespace(details=journal[-1].details.copy())
    monkeypatch.setattr(local, "result_rows", lambda *args: [old])
    allowed = False
    monkeypatch.setattr(broker, "coordinated_control_read_ready", lambda cid: allowed and cid == 3)

    def start(seconds, generation):
        now = NOW + timedelta(seconds=seconds)
        value = sample(1, now)
        value["media"]["generation_id"] = generation
        return local.deliver(None, value, 1, None, now=now)["lease"]

    with pytest.raises(identity.Pending):
        start(480, "new")
    allowed = True
    with pytest.raises(identity.Pending):
        start(479, "new")
    with pytest.raises(identity.Pending):
        start(480, "fixture-generation")
    assert len(journal) == 2
    assert start(480, "new") != lease
    assert len(journal) == 3
    assert journal[0].details["first"]["media"]["generation_id"] == "fixture-generation"


def test_reject_duplicate_and_unbound_control_retries():
    issued = {"a": {"media": {"generation_id": "first"}}}
    row = SimpleNamespace(details={"lease_sha256": "a", "first": issued["a"]})
    assert local.distinct_attempt([row], issued, {"a"}, "second")
    assert not local.distinct_attempt([row], issued, {"a"}, "first")
    assert not local.distinct_attempt([row, row], issued, {"a"}, "second")
    assert not local.distinct_attempt([row], issued, set(), "second")
    assert not local.distinct_attempt([row], {}, {"a"}, "second")
