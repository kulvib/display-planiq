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
    ], "recent_deployments": ["private-history"],
        "client_inventory_complete": True, "active_deployments_complete": True,
        "pending_rollbacks_complete": True, "pending_recoveries_complete": True,
        "recent_rollbacks_verified": True, "active_deployments": [],
        "pending_rollbacks": [], "pending_recoveries": [],
        "rollback_queue": {"complete": True, "rollback_authorized": False,
            "delivery_enabled": False, "observed_at": int(NOW.timestamp()), "entries": []}}
    def load(s, cid, *, now, durable_only):
        assert durable_only is True and now == NOW
        return client, presence, rows
    monkeypatch.setattr(projection, "load_client_with_presence_rows", load)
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
    history = {"updates": [{"client_name": "selected"}], "rollbacks": []}
    monkeypatch.setattr(projection, "observe_history", lambda *a, **k: history)
    return SimpleNamespace(get=lambda *args: None), control, release, calls


def test_scope_and_privacy_of_actual_application_projection(actual):
    session, control, release, calls = actual
    result = projection.observe(session, POLICY, EPOCH, BOUND, SCOPE, now=NOW)
    assert calls == ["control", "release"]
    assert result["control"]["client_id"] == result["release"]["client"]["id"] == 3
    assert result["control"]["client_version"] == control["client_version"]
    assert result["release"]["stable_version"] == release["stable_version"]
    assert result["release"]["history_sha256"] == projection.history_digest(result["release"]["history"])
    assert result["release"]["surface_sha256"] == projection.release_surface_digest(result["release"])
    assert result["release"]["fleet_count"] == 2
    assert result["release"]["active_updates_count"] == result["release"]["active_rollbacks_count"] == 0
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


@pytest.mark.parametrize("damage", [None,"foreign_actor","wrong_authority","wrong_cycle_link","wrong_rollback_actor","wrong_restored","wrong_epoch"])
def test_exact_machine_history_projects_both_real_cycles_without_human_receipts(monkeypatch,damage):
    from service1 import clientflow_managed_rollout as managed
    from service1 import clientflow_machine_install as machine
    from service1 import clientflow_machine_rollback as rollback
    from service1 import clientflow_managed_rollback_preparation as prep
    from service1 import clientflow_managed_rollback_closure as closure
    from service1 import clientflow_rollback_archive_reference as archive
    from scripts import clientflow_qualification_reentry as reentry
    from datetime import timedelta
    target="clientflow-1.4.15-seq-1265"
    scope={**SCOPE,"release_id":target,"source_commit":"b"*40}
    policy=SimpleNamespace(enabled=False,target={"target_release_id":target,
        "target_version":"1.4.15","source_commit":"b"*40})
    base=NOW-timedelta(minutes=20)
    rows=[SimpleNamespace(id=f"install-{i}",client_id=3,requested_by_user_id=None,
        state="succeeded",target_release_id=target,target_version="1.4.15",
        observed_release_id=target,requested_at=base+timedelta(minutes=5*i),
        completed_at=base+timedelta(minutes=5*i+1),
        state_updated_at=base+timedelta(minutes=5*i+1)) for i in range(3)]
    cycles=[{"installation_source":kind,"original_deployment_id":rows[i].id,
        "reinstall_deployment_id":rows[i+1].id,"rollback_operation_id":f"rollback-{kind}"}
        for i,kind in enumerate(("server","local"))]
    docs={}
    for i,kind in enumerate(("server","local")):
        rid=f"rollback-{kind}"
        previous=f"clientflow-1.4.{14-i}-seq-{1264-i}"
        docs[rid]=(SimpleNamespace(id=rid,deployment_id=rows[i].id),
            {"request":{"actor_user_id":None,"client_id":3,"installation_source":kind,
            "source":{"target_release_id":target},"target":{"target_release_id":previous}}},
            SimpleNamespace(received_at=base+timedelta(minutes=5*i+2),
                payload={"installation":{"snapshot":{"target_release_id":previous}}}))
    epoch=rows[-1]
    if damage=="foreign_actor": rows[1].requested_by_user_id=7
    if damage=="wrong_cycle_link": cycles[1]["original_deployment_id"]=rows[0].id
    if damage=="wrong_rollback_actor": docs["rollback-local"][1]["request"]["actor_user_id"]=7
    if damage=="wrong_restored": docs["rollback-local"][2].payload["installation"]["snapshot"]["target_release_id"]=target
    if damage=="wrong_epoch": epoch=rows[1]
    monkeypatch.setattr(machine,"observe_existing_attempt",lambda *a,**k:
        {"state":"already_attempted","deployment_state":"succeeded","deployment_id":rows[-1].id})
    monkeypatch.setattr(machine,"installation_rows",lambda *a,**k:rows)
    monkeypatch.setattr(machine,"bound_order",lambda session,row:
        {"authority":"wrong" if damage=="wrong_authority" else
            machine.AUTHORITY if row is rows[0] else machine.REINSTALL_AUTHORITY})
    monkeypatch.setattr(managed,"load_registry",lambda:{})
    monkeypatch.setattr(archive,"load_reference",lambda _:
        {"verified":[{"snapshot":policy.target}]})
    monkeypatch.setattr(reentry,"observe_cycles",lambda *a:cycles)
    monkeypatch.setattr(prep,"_get",lambda session,cid,rid:docs[rid][:2])
    monkeypatch.setattr(closure,"_closed_marker",lambda session,row,body:docs[row.id][2])
    monkeypatch.setattr(rollback,"is_machine",lambda _:True)
    monkeypatch.setattr(rollback,"validate_document",lambda _:None)
    session=SimpleNamespace(get=lambda *a:SimpleNamespace(id=3,status="approved",deleted_at=None,name="Viborg1"))
    if damage:
        with pytest.raises(ValueError):
            projection.observe_history(session,policy,epoch,scope,now=NOW)
    else:
        history=projection.observe_history(session,policy,epoch,scope,now=NOW)
        assert [x["id"] for x in history["updates"]]==[x.id for x in rows]
        assert [x["installation_source"] for x in history["rollbacks"]]==["server","local"]
        assert all(x["state"]=="succeeded" for x in history["updates"]+history["rollbacks"])
        assert "actor_user_id" not in str(history) and "credential" not in str(history)
        assert len(projection.history_digest(history))==64


@pytest.mark.parametrize("damage", ["active_deployments","pending_rollbacks","pending_recoveries",
    "client_inventory_complete","active_deployments_complete","pending_rollbacks_complete",
    "pending_recoveries_complete","recent_rollbacks_verified"])
def test_release_surface_never_projects_unknown_or_active_inventory_as_closed(actual, damage):
    session, _, release, _ = actual
    release[damage] = [{}] if isinstance(release[damage], list) else False
    with pytest.raises(ValueError):
        projection.observe(session,POLICY,EPOCH,BOUND,SCOPE,now=NOW)


def test_release_surface_digest_binds_catalog_fleet_and_history_not_heartbeat(actual):
    session, _, release, _ = actual
    surface = projection.observe_release_surface(session,POLICY,EPOCH,SCOPE,now=NOW)
    digest = surface["surface_sha256"]
    surface["client"]["version_reported_at"] = "2026-12-12T20:00:00Z"
    assert projection.release_surface_digest(surface) == digest
    for change in ({"fleet_count":3},{"stable_version":"1.4.13"},{"revision":10},
                   {"active_updates_count":1},{"history_sha256":"a"*64}):
        assert projection.release_surface_digest({**surface,**change}) != digest


@pytest.mark.parametrize("damage", [
    None, {"complete": False}, {"rollback_authorized": True},
    {"delivery_enabled": None}, {"delivery_enabled": 0}, {"observed_at": True},
    {"observed_at": 0}, {"observed_at": 9007199254740992},
    {"observed_at": "123"}, {"entries": None}, {"entries": [{}]},
])
def test_machine_release_requires_verified_empty_rollback_queue(actual, damage):
    session, _, release, _ = actual
    if damage is None:
        release.pop("rollback_queue")
    else:
        release["rollback_queue"].update(damage)
    with pytest.raises(ValueError):
        projection.observe_release_surface(session, POLICY, EPOCH, SCOPE, now=NOW)


def test_verified_empty_queue_allows_both_delivery_modes_without_inventing_orders(actual):
    session, _, release, _ = actual
    for enabled in (False, True):
        release["rollback_queue"]["delivery_enabled"] = enabled
        surface = projection.observe_release_surface(session, POLICY, EPOCH, SCOPE, now=NOW)
        assert surface["active_rollbacks_count"] == 0
        assert "rollback_queue" not in surface  # no raw queue or authority exposed

def test_projection_denial_phase_is_visible_without_private_payload(actual, monkeypatch, caplog):
    session, _, _, _ = actual
    caplog.set_level("INFO", logger="uvicorn.error")
    def denied(*a, **k):
        raise ValueError("private diagnostic detail")
    monkeypatch.setattr(projection,"compare_release",denied)
    with pytest.raises(ValueError):
        projection.observe(session,POLICY,EPOCH,BOUND,SCOPE,now=NOW)
    assert "machine_browser_projection_pending phase=release_surface" in caplog.text
    assert "private diagnostic detail" not in caplog.text
