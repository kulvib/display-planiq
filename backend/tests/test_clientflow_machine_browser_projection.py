from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from service1 import clientflow_machine_browser_projection as projection

NOW = datetime.now(timezone.utc)
SCOPE = {"client_id": 3, "runtime_commit": "a" * 40, "epoch": "c" * 64}
BOUND = {"boot_id": "boot"}
POLICY = SimpleNamespace(target={"target_version": "1.4.15"})
EPOCH = SimpleNamespace(completed_at=NOW)


@pytest.fixture
def actual(monkeypatch):
    client = SimpleNamespace(id=3, status="approved", deleted_at=None)
    presence = SimpleNamespace(status=SimpleNamespace(status_reported_at=NOW))
    rows = object()
    control = {
        "client_version": "1.4.15", "ubuntu_version": "26.04", "network_status": "ok",
        "network_has_connection": True, "browser_fullscreen": "fullscreen",
        "system_timezone": "Europe/Copenhagen", "ntp_enabled": True, "ntp_synchronized": True,
        "browser_refresh_interval_sec": 60, "presence": {"status": {"reported_at": NOW}},
        "uptime": "120", "diagnostics_updated_at": NOW, "client_time_utc": NOW,
        **{field: "active" for field in projection.SERVICES},
        "ubuntu_update_inventory": {"state": "known", "error": None, "update_count": 0, "private": "do-not-export"},
        "firmware": {"supported": True, "error": None, "stale": False, "update_count": 0, "update_available": False},
        "kiosk_url": "private-url", "active_network_ip": "private-ip", "machine_id": "private-machine",
    }
    release = {"stable_version": "1.4.14", "revision": 9, "available_clients": [
        {"id": 3, "name": "selected", "reported_version": "1.4.15", "version_reported_at": NOW,
         "organization_name": "private-organization"},
        {"id": 4, "name": "other-client", "reported_version": "1.4.14", "version_reported_at": NOW},
    ], "recent_deployments": ["private-history"]}
    monkeypatch.setattr(projection, "load_client_with_presence_rows", lambda s, cid, now: (client, presence, rows))
    monkeypatch.setattr(projection, "_project_control_room_hot_read", lambda *args: control)
    monkeypatch.setattr(projection, "reader", lambda s: lambda: release)
    calls = []

    def compare_control(value, observed, desired, **kwargs):
        assert value is control and observed is presence and kwargs["client_id"] == 3
        assert kwargs["boot"] == BOUND["boot_id"]
        calls.append("control")
        return {"verified": True}

    def compare_release(value, policy, **kwargs):
        assert value is release and policy is POLICY and kwargs["client_id"] == 3
        assert kwargs["completed_at"] == EPOCH.completed_at
        calls.append("release")
        return {"verified": True}

    monkeypatch.setattr(projection, "compare_control", compare_control)
    monkeypatch.setattr(projection, "compare_release", compare_release)
    return SimpleNamespace(get=lambda *args: None), control, release, calls


def test_scope_and_privacy_of_actual_application_projection(actual):
    session, control, release, calls = actual
    result = projection.observe(session, POLICY, EPOCH, BOUND, SCOPE, now=NOW)
    assert calls == ["control", "release"]
    assert result["control"]["client_id"] == result["release"]["client"]["id"] == 3
    assert result["control"]["client_version"] == control["client_version"]
    assert result["release"]["stable_version"] == release["stable_version"]
    assert result["control"]["ubuntu_update_inventory"]["update_count"] == 0
    assert result["control"]["presence"]["status"]["status_reported_at"] == NOW.isoformat()
    assert result["control"]["diagnostics"]["services"] == {field:"active" for field in projection.SERVICES}
    for private in ("private-", "other-client", "do-not-export", "kiosk_url", "machine_id"):
        assert private not in str(result)


def test_missing_or_unverified_projection_denies_read(actual, monkeypatch):
    session, _, release, _ = actual
    monkeypatch.setattr(projection, "compare_release", lambda *args, **kwargs: None)
    with pytest.raises(ValueError):
        projection.observe(session, POLICY, EPOCH, BOUND, SCOPE, now=NOW)
    monkeypatch.setattr(projection, "compare_release", lambda *args, **kwargs: {"verified": True})
    release["available_clients"] = [row for row in release["available_clients"] if row["id"] != 3]
    with pytest.raises(ValueError):
        projection.observe(session, POLICY, EPOCH, BOUND, SCOPE, now=NOW)
