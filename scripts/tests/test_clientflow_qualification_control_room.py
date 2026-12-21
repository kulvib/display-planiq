"""The observer compares actual canonical data without exposing private fields."""
from copy import deepcopy
from types import SimpleNamespace
import pytest

from scripts.clientflow_qualification_control_room import compare_projection, SERVICES


def fixture():
    stamp="2026-12-07T10:00:00+00:00"
    boot="same-boot"
    version="1.4.10"
    status={"uptime_seconds":123,"ubuntu_version":"Ubuntu 26.04",
        "network_status":"ok","network_has_connection":True,
        "active_network_type":"LAN","active_network_interface":"fixture0",
        "active_network_ip":"192.0.2.1",
        "ntp_enabled":True,"ntp_synchronized":True,"system_timezone":"Europe/Copenhagen",
        "diagnostics_updated_at":stamp,"client_time_utc":stamp,
        "services":{unit:"active" for unit in SERVICES.values()}}
    ubuntu={"state":"known","error":None,"update_count":3,
            "checked_at":stamp,"index_checked_at":stamp}
    firmware={"supported":True,"error":None,"update_count":0,
              "checked_at":stamp,"update_available":False}
    desired=SimpleNamespace(kiosk_url="https://private.example/secret",browser_refresh_interval_sec=900)
    presence=SimpleNamespace(status=SimpleNamespace(status_payload=status),
        system=SimpleNamespace(status_payload={"ubuntu_update_inventory":ubuntu,"firmware":firmware}))
    projection={"client_id":9,"client_version":version,"ubuntu_version":status["ubuntu_version"],
        "uptime":"123","browser_fullscreen":"fullscreen","presence":{"is_online":True},
        "kiosk_url":desired.kiosk_url,"browser_refresh_interval_sec":900,
        "ubuntu_update_inventory":deepcopy(ubuntu),"firmware":{**firmware,"stale":False},
        "ubuntu_updates_available":3,
        **{field:status[field] for field in ("active_network_type","active_network_interface","active_network_ip")},
        **{field:"active" for field in SERVICES}}
    for key in ("network_status","network_has_connection","ntp_enabled","ntp_synchronized",
                "system_timezone","diagnostics_updated_at","client_time_utc"):
        projection[key]=status[key]
    for name in ("status","display","system"):
        projection["presence"][name]={"domain":name,"is_online":True,"boot_id":boot,"agent_version":version}
    return projection,presence,desired,{"client_id":9,"version":version,"boot":boot}


def test_exact_projection_returns_only_content_free_support():
    p,presence,desired,kwargs=fixture()
    proof=compare_projection(p,presence,desired,**kwargs)
    assert proof["system_projection_verified"] is True
    assert proof["network_projection_verified"] is True
    assert proof["diagnostics_projection_verified"] is True
    assert proof["configuration_projection_verified"] is True
    assert proof["update_inventory_projection_verified"] is True
    assert proof["browser_ui_verified"] is False
    assert proof["realtime_browser_refresh_verified"] is False
    assert proof["ubuntu_update_count"]==3 and proof["firmware_update_count"]==0
    assert "secret" not in repr(proof) and "192.0.2.1" not in repr(proof)
    assert "fixture0" not in repr(proof) and "LAN" not in repr(proof)


@pytest.mark.parametrize("key,value",[
    ("client_id",10),("client_version","1.4.9"),("uptime","0"),
    ("browser_fullscreen","unknown"),("network_has_connection",False),
    ("ntp_synchronized",False),("diagnostics_updated_at","2026-12-06T10:00:00+00:00"),
    ("service_remote_desktop_status","inactive"),("kiosk_url","https://wrong.example/"),
    ("browser_refresh_interval_sec",901),("ubuntu_updates_available",0),
])
def test_mismatched_runtime_or_projection_fails_closed(key,value):
    p,presence,desired,kwargs=fixture()
    p[key]=value
    with pytest.raises(ValueError):
        compare_projection(p,presence,desired,**kwargs)


def test_wrong_boot_and_stale_inventory_cannot_be_accepted():
    p,presence,desired,kwargs=fixture()
    p["presence"]["system"]["boot_id"]="other"
    with pytest.raises(ValueError):
        compare_projection(p,presence,desired,**kwargs)
    p,presence,desired,kwargs=fixture()
    p["firmware"]["stale"]=True
    with pytest.raises(ValueError):
        compare_projection(p,presence,desired,**kwargs)
    p,presence,desired,kwargs=fixture()
    p["ubuntu_update_inventory"]["state"]="stale"
    with pytest.raises(ValueError):
        compare_projection(p,presence,desired,**kwargs)


@pytest.mark.parametrize("case", ["valid", "failed", "wrong_client", "wrong_domain",
    "wrong_result", "old_install", "missing_actor", "pending", "reversed",
    "duplicate", "off", "stale_power", "future_power", "no_attempt", "uncleared_claim", "one_command"])
def test_manual_power_support_is_distinct_from_calendar_and_browser(case):
    from datetime import datetime, timedelta, timezone
    from scripts.clientflow_qualification_control_room import compare_manual_power
    now = datetime(2026,12,12,12,tzinfo=timezone.utc)
    def row(state, seconds):
        return SimpleNamespace(id=state, client_id=42, domain="display",
            command_type="set_display_power", requested_by_user_id=1,
            status="succeeded", payload={"state":state},result={"state":state,"output":"private"},
            requested_at=now-timedelta(seconds=seconds),
            claimed_at=None, claimed_by_credential_id=None, claim_token_hash=None,
            lease_expires_at=None, attempt_count=1,max_attempts=3,
            completed_at=now-timedelta(seconds=seconds-2), expires_at=now,
            error_code=None)
    sleep,wake = row("off",60),row("on",20)
    display={"display_power":{"state":"on","updated_at":(now-timedelta(seconds=19)).timestamp()},
        "runtime":{"display_power":"on"}}
    presence=SimpleNamespace(display=SimpleNamespace(status_payload=display))
    completed_at=now-timedelta(minutes=2)
    rows=[wake,sleep]
    if case=="failed": wake.status="failed"
    elif case=="wrong_client": wake.client_id=43
    elif case=="wrong_domain": wake.domain="system"
    elif case=="wrong_result": wake.result["state"]="off"
    elif case=="old_install": completed_at=now-timedelta(seconds=30)
    elif case=="missing_actor": wake.requested_by_user_id=None
    elif case=="pending": wake.status="queued"
    elif case=="reversed": rows.reverse()
    elif case=="duplicate": wake.id=sleep.id
    elif case=="off": display["runtime"]["display_power"]="off"
    elif case=="stale_power": display["display_power"]["updated_at"]=(now-timedelta(seconds=21)).timestamp()
    elif case=="future_power": display["display_power"]["updated_at"]=(now+timedelta(seconds=1)).timestamp()
    elif case=="no_attempt": wake.attempt_count=0
    elif case=="uncleared_claim": wake.claimed_at=wake.requested_at
    elif case=="one_command": rows.pop()
    proof=compare_manual_power(rows,presence,client_id=42,completed_at=completed_at,now=now)
    if case=="valid":
        assert proof["manual_sleep_command_completed"] and proof["manual_wake_command_completed"]
        assert proof["current_display_on_observed"]
        assert all(proof[k] is False for k in ("calendar_cycle_verified","browser_ui_verified",
            "physical_panel_verified","command_boot_binding_verified"))
        assert "private" not in repr(proof)
    else:
        assert proof is None


@pytest.mark.parametrize("field", ["active_network_type", "active_network_interface", "active_network_ip"])
@pytest.mark.parametrize("damage", ["mismatch", "missing_report", "blank_report", "missing_projection", "non_string", "oversize"])
def test_private_active_network_values_require_current_authenticated_status(field, damage):
    p,presence,desired,kwargs=fixture()
    status=presence.status.status_payload
    if damage=="mismatch": p[field]="different"
    elif damage=="missing_report": status.pop(field)
    elif damage=="blank_report": p[field]=status[field]=" "
    elif damage=="missing_projection": p.pop(field)
    elif damage=="non_string": p[field]=status[field]=123
    elif damage=="oversize": p[field]=status[field]="x"*256
    with pytest.raises(ValueError):
        compare_projection(p,presence,desired,**kwargs)


@pytest.mark.parametrize("damage,gate", [
    ("none", None),
    ("stale_durable", "live_domains_same_boot"),
    ("future_durable", "live_domains_same_boot"),
    ("revoked", "live_domains_same_boot"),
    ("wrong_boot", "live_domains_same_boot"),
    ("not_fullscreen", "live_kiosk_runtime_and_fullscreen"),
])
def test_control_room_observe_uses_exact_durable_snapshot(monkeypatch, caplog, damage, gate):
    """I547: a new process-local heartbeat cannot invalidate or renew a snapshot."""
    from datetime import datetime, timedelta
    from service1 import client_presence
    from scripts import clientflow_qualification_control_room as control
    from scripts import clientflow_qualification_live_runtime as live

    projection, source, desired, kwargs = fixture()
    now = datetime.fromisoformat(projection["client_time_utc"])
    boot = "11111111-2222-4333-8444-555555555555"
    version = kwargs["version"]
    client = SimpleNamespace(id=kwargs["client_id"], status="approved", deleted_at=None)
    policy = SimpleNamespace(target={"target_version": version})
    desired.schema_version = live.DISPLAY_DESIRED_SCHEMA
    desired.revision = 5
    status = source.status.status_payload
    status["services"].update({unit: "active" for unit in live.CRITICAL_UNITS})
    display = {"runtime": {
        "schema_version": 1, "state": "running", "browser_requested": True,
        "browser_pid": 123, "browser_fullscreen": "fullscreen",
        "browser_fullscreen_updated_at": now.timestamp(), "configuration_revision": 5,
        "configuration_schema_version": live.DISPLAY_CONFIGURATION_SCHEMA,
        "browser_refresh_interval_sec": desired.browser_refresh_interval_sec,
    }, "kiosk_lockdown": {
        "schema_version": 1, "desired": True, "status": "applied",
        "enforcement": {"ok": True},
    }}
    system = source.system.status_payload
    system["broker_socket"] = True
    system["ubuntu_update_inventory"].update(schema_version=1, provider="apt-cache")
    system["firmware"]["provider"] = "fwupd"

    rows = []
    for domain, payload in (("status", status), ("display", display), ("system", system)):
        projection["presence"][domain]["boot_id"] = boot
        credential = SimpleNamespace(
            id="fixture-" + domain, client_id=client.id, domain=domain, revoked_at=None)
        row = SimpleNamespace(
            client_id=client.id, domain=domain, credential_id=credential.id,
            observed_state="online", reported_at=now - timedelta(seconds=15),
            agent_version=version, boot_id=boot, status_payload=payload)
        rows.append((client, row, credential))
    if damage == "stale_durable":
        rows[0][1].reported_at = now - timedelta(seconds=live.PRESENCE_TIMEOUT_SECONDS + 1)
    elif damage == "future_durable":
        rows[0][1].reported_at = now + timedelta(seconds=1)
    elif damage == "revoked":
        rows[0][2].revoked_at = now
    elif damage == "wrong_boot":
        rows[1][1].boot_id = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
    elif damage == "not_fullscreen":
        display["runtime"]["browser_fullscreen"] = "windowed"

    session = SimpleNamespace(
        exec=lambda _: SimpleNamespace(all=lambda: rows),
        get=lambda *_: desired,
    )
    monkeypatch.setattr(client_presence, "ephemeral_last_seen",
        lambda domain, client_id: now + timedelta(milliseconds=500)
        if domain == "status" and client_id == client.id else None)

    # Ordinary UI presence remains unchanged and is not qualified evidence.
    if damage == "none":
        _, normal, _ = client_presence.load_client_with_presence_rows(
            session, client.id, now=now)
        assert normal.status.reason == "future_reported_at"

    calls = []
    def project(s, c, presence, loaded):
        assert s is session and c is client
        assert set(loaded) == {(client.id, name) for name in ("status", "display", "system")}
        assert all(getattr(presence, name).is_online for name in ("status", "display", "system"))
        calls.append(True)
        return projection

    # Only the external projection and unrelated manual power history are
    # substituted; presence evaluation, all seven live checks and the exact
    # projection comparison are the real production qualification functions.
    monkeypatch.setattr(control, "_project_control_room_hot_read", project)
    monkeypatch.setattr(control, "observe_manual_power", lambda *a, **k: None)
    with caplog.at_level("INFO", logger=control.__name__):
        result = control.observe(
            session, client.id, policy, now=now,
            completed_at=now - timedelta(minutes=10), boot=boot)

    if damage == "none":
        assert calls == [True]
        assert result["system_projection_verified"] is True
        assert result["network_projection_verified"] is True
        assert result["browser_ui_verified"] is False
        assert result["realtime_browser_refresh_verified"] is False
        assert "control_room_live_prerequisite_pending" not in caplog.text
    else:
        assert result is None and not calls
        assert f"control_room_live_prerequisite_pending check={gate} state=FAIL" in caplog.text
        assert "private.example" not in caplog.text and "192.0.2.1" not in caplog.text
