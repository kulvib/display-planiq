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
            "private_fields": {"kiosk_url": "private-value", "active_network_ip": "private-ip"}}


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
    first = local.private_projection(None, None, {"boot_id": "boot"}, SCOPE, credential, now=NOW, sequence=1)
    assert set(first["private_fields"]) == {"active_network_type", "active_network_ip", "active_network_interface", "kiosk_url"}
    assert "secret" not in json.dumps(first) and first["browser_qualification"] is False
    desired.revision = 2
    second = local.private_projection(None, None, {"boot_id": "boot"}, SCOPE, credential, now=NOW, sequence=1)
    assert first["scope"]["epoch"] != second["scope"]["epoch"]
    credential.token_version = 1
    third = local.private_projection(None, None, {"boot_id": "boot"}, SCOPE, credential, now=NOW, sequence=1)
    assert second["scope"]["epoch"] != third["scope"]["epoch"]
