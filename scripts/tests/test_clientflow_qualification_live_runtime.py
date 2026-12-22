from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import json

import pytest

from scripts import clientflow_qualification_live_runtime as live

NOW = datetime(2026, 12, 3, 12, tzinfo=timezone.utc)
BOOT = "11111111-2222-4333-8444-555555555555"
POLICY = SimpleNamespace(target={"target_version": "1.4.5"})


@pytest.fixture
def sample():
    def domain(name, payload):
        return SimpleNamespace(domain=name, is_online=True, observed_state="online",
            agent_version="1.4.5", boot_id=BOOT, status_reported_at=NOW - timedelta(seconds=15),
            status_payload=payload)
    status = domain("status", {"services": {name: "active" for name in live.CRITICAL_UNITS},
        "network_status": "ok", "network_has_connection": True, "ntp_enabled": True,
        "ntp_synchronized": True, "system_timezone": "Europe/Copenhagen",
        "diagnostics_updated_at": NOW.isoformat(), "client_time_utc": NOW.isoformat(),
        "active_network_ip": "private-network-field"})
    display = domain("display", {"runtime": {"schema_version": 1, "state": "running",
        "browser_requested": True, "browser_pid": 123, "browser_fullscreen": "fullscreen",
        "browser_fullscreen_updated_at": NOW.timestamp(), "configuration_revision": 5,
        "configuration_schema_version": 2, "browser_refresh_interval_sec": 900},
        "kiosk_lockdown": {"schema_version": 1, "desired": True, "status": "applied",
                           "enforcement": {"ok": True}}})
    system = domain("system", {"broker_socket": True,
        "ubuntu_update_inventory": {"schema_version": 1, "provider": "apt-cache", "state": "known",
            "error": None, "update_count": 0, "checked_at": NOW.isoformat(),
            "index_checked_at": NOW.isoformat()},
        "firmware": {"provider": "fwupd", "supported": True, "error": None,
                     "update_count": 0, "update_available": False, "checked_at": NOW.isoformat()}})
    presence = SimpleNamespace(status=status, display=display, system=system)
    desired = SimpleNamespace(schema_version=1, revision=5, kiosk_url="https://private.example/",
                              browser_refresh_interval_sec=900)
    return presence, desired


def run(sample):
    return live.evaluate_live_runtime(*sample[:1], POLICY, sample[1], NOW,
                                      NOW - timedelta(minutes=10))


def test_live_runtime_reports_only_allowlisted_observations(sample):
    results = run(sample)
    assert [row["check"] for row in results] == list(live.CHECKS)
    assert all(row["state"] == "PASS" for row in results)
    assert results[1]["evidence"]["actual_screen_content_verified"] is False
    assert results[5]["evidence"]["rendered_content_verified"] is False
    serialized = json.dumps(results)
    assert "private-network-field" not in serialized and "private.example" not in serialized


@pytest.mark.parametrize("change", ["wrong_boot", "old_version", "offline", "stale_durable",
    "before_deployment", "future_report", "missing_boot"])
def test_failed_identity_blocks_dependent_checks(sample, change):
    presence, _ = sample
    domain = presence.display
    if change == "wrong_boot":
        domain.boot_id = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
    elif change == "old_version":
        domain.agent_version = "1.4.4"
    elif change == "offline":
        domain.is_online = False
    elif change == "stale_durable":
        domain.status_reported_at = NOW - timedelta(seconds=121)
        domain.reported_at = NOW  # ephemeral heartbeat must not refresh payload
    elif change == "before_deployment":
        results = live.evaluate_live_runtime(presence, POLICY, sample[1], NOW, NOW)
        assert results[0]["state"] == "FAIL"
        return
    elif change == "future_report":
        domain.status_reported_at = NOW + timedelta(seconds=1)
    else:
        domain.boot_id = None
    results = run(sample)
    assert results[0]["state"] == "FAIL"
    assert all(row["state"] == "NOT_OBSERVED" for row in results[1:])


@pytest.mark.parametrize("index,change", [(1,"fullscreen"), (1,"stale_fullscreen"), (2,"lockdown"),
    (3,"service"), (4,"ntp"), (4,"stale_diagnostics"), (5,"configuration"),
    (6,"unknown_apt"), (6,"firmware_error"), (6,"fake_zero"), (6,"stale_firmware")])
def test_no_false_pass_on_partial_runtime(sample, index, change):
    presence, desired = sample
    status, display, system = (presence.status.status_payload,
        presence.display.status_payload, presence.system.status_payload)
    if change == "fullscreen":
        display["runtime"]["browser_fullscreen"] = "unknown"
    elif change == "stale_fullscreen":
        display["runtime"]["browser_fullscreen_updated_at"] = NOW.timestamp() - 121
    elif change == "lockdown":
        display["kiosk_lockdown"]["enforcement"] = {}
    elif change == "service":
        status["services"].pop(live.CRITICAL_UNITS[0])
    elif change == "ntp":
        status["ntp_synchronized"] = False
    elif change == "stale_diagnostics":
        status["diagnostics_updated_at"] = (NOW - timedelta(seconds=121)).isoformat()
    elif change == "configuration":
        desired.revision += 1
    elif change == "unknown_apt":
        system["ubuntu_update_inventory"]["state"] = "unknown"
    elif change == "firmware_error":
        system["firmware"]["error"] = "unavailable"
    elif change == "fake_zero":
        system["firmware"]["update_count"] = False
    else:
        system["firmware"]["checked_at"] = (NOW - timedelta(hours=7)).isoformat()
    results = run(sample)
    assert results[index]["state"] == "FAIL"
    assert results[0]["state"] == "PASS"


@pytest.mark.parametrize("version,wire,interval,expected", [
    ("1.4.5", 2, 900, True),
    ("1.4.5", 2, 120, True),
    ("1.4.5", 2, 0, True),
    ("1.4.5", 1, 900, False),
    ("1.4.5", 3, 900, False),
    ("1.4.5", True, 900, False),
    ("1.4.5", "2", 900, False),
    ("1.3.11", 1, 900, True),
    ("1.3.11", 2, 900, False),
    ("1.3.12", 2, 900, True),
])
def test_configuration_distinguishes_storage_from_wire_schema(sample, version, wire, interval, expected):
    presence, desired = sample
    runtime = presence.display.status_payload["runtime"]
    runtime["configuration_schema_version"] = wire
    runtime["browser_refresh_interval_sec"] = interval
    desired.browser_refresh_interval_sec = interval
    if expected:
        evidence = live._configuration(presence.display.status_payload, desired, version)
        assert evidence["desired_schema_version"] == 1
        assert evidence["runtime_configuration_schema_version"] == wire
        assert evidence["rendered_content_verified"] is False
    else:
        with pytest.raises(ValueError):
            live._configuration(presence.display.status_payload, desired, version)


def test_current_agent_configuration_still_requires_exact_revision_and_interval(sample):
    presence, desired = sample
    runtime = presence.display.status_payload["runtime"]
    runtime["browser_refresh_interval_sec"] = 120
    assert run(sample)[5]["state"] == "FAIL"
    runtime["browser_refresh_interval_sec"] = desired.browser_refresh_interval_sec
    runtime["configuration_revision"] = desired.revision - 1
    assert run(sample)[5]["state"] == "FAIL"


def test_windowed_and_disabled_lockdown_still_block(sample):
    presence, _ = sample
    display = presence.display.status_payload
    display["runtime"]["browser_fullscreen"] = "windowed"
    display["kiosk_lockdown"].update(desired=False, status="disabled")
    results = run(sample)
    assert results[1]["state"] == "FAIL"
    assert results[2]["state"] == "FAIL"
    assert results[5]["state"] == "PASS"


@pytest.mark.parametrize("domain", ["livestream", "remote_desktop", "terminal"])
def test_isolated_identity_exact_boot_and_post_install_freshness(domain):
    completed = NOW - timedelta(minutes=10)
    row = SimpleNamespace(client_id=3, observed_state="online", boot_id=BOOT,
        agent_version="1.4.5", reported_at=NOW - timedelta(seconds=10),
        updated_at=NOW - timedelta(seconds=10), schema_version=1,
        credential_id="private-credential", status_payload={"private": "do-not-export"})
    credential = SimpleNamespace(id="private-credential", client_id=3, domain=domain,
        revoked_at=None, created_at=completed, token_version=1)
    if domain == "livestream":
        row.status_payload[live.LIVESTREAM_STATUS_BINDING] = live.livestream_status_binding(credential)
    arguments = dict(client_id=3, boot=BOOT, version="1.4.5", now=NOW,
                     completed_at=completed, approved=True)
    evidence = live._isolated_identity(domain, row, [credential], **arguments)
    assert evidence["state"] == "PASS" and evidence["functional_test_verified"] is False
    assert "private" not in json.dumps(evidence)
    assert evidence["binding"] == (
        "exact_active_credential_version" if domain == "livestream"
        else "exact_active_credential"
    )
    for field, value in (("boot_id", "wrong"), ("agent_version", "1.4.4"),
                         ("client_id", 9), ("observed_state", "offline"),
                         ("updated_at" if domain == "livestream" else "reported_at",
                          NOW - timedelta(seconds=121))):
        original = getattr(row, field)
        setattr(row, field, value)
        with pytest.raises(ValueError):
            live._isolated_identity(domain, row, [credential], **arguments)
        setattr(row, field, original)
    with pytest.raises(ValueError):
        live._isolated_identity(domain, row, [], **arguments)
    with pytest.raises(ValueError):
        live._isolated_identity(domain, row, [credential, credential], **arguments)
    with pytest.raises(ValueError):
        live._isolated_identity(domain, row, [credential], **{**arguments, "approved": False})
    with pytest.raises(ValueError):
        live._isolated_identity(domain, row, [credential], **{**arguments, "completed_at": NOW})
    credential.revoked_at = NOW
    with pytest.raises(ValueError):
        live._isolated_identity(domain, row, [credential], **arguments)
    credential.revoked_at = None
    if domain != "livestream":
        row.credential_id = "different"
        with pytest.raises(ValueError):
            live._isolated_identity(domain, row, [credential], **arguments)


def test_same_boot_gate_includes_all_isolated_domains_without_certifying_functions(monkeypatch, sample):
    presence, desired = sample
    monkeypatch.setattr(live.managed, "require_physical_target", lambda *a: None)
    monkeypatch.setattr(live.managed, "latest_order", lambda *a: SimpleNamespace(completed_at=NOW - timedelta(minutes=10)))
    def durable_presence(*args, **kwargs):
        assert kwargs == {"now": NOW, "durable_only": True}
        return presence
    monkeypatch.setattr(live, "load_client_presence", durable_presence)
    session = SimpleNamespace(get=lambda model, key: (
        SimpleNamespace(status="approved", deleted_at=None) if model is live.Client else desired
    ))
    isolated = [{"domain": domain, "state": "PASS", "functional_test_verified": False}
                for domain in ("livestream", "remote_desktop", "terminal")]
    monkeypatch.setattr(live, "_observe_isolated_domains", lambda *a: isolated)
    checks = live.observe_live_runtime(session, 3, POLICY, NOW)
    assert len(checks) == len(live.CHECKS)
    assert checks[0]["state"] == "PASS"
    assert checks[0]["evidence"]["domains"] == [
        "status", "display", "system", "livestream", "remote_desktop", "terminal",
    ]
    isolated[0]["state"] = "FAIL"
    checks = live.observe_live_runtime(session, 3, POLICY, NOW)
    assert checks[0]["state"] == "FAIL"
    assert all(row["state"] == "PASS" for row in checks[1:])


def test_livestream_status_binding_is_server_owned_and_invalidated_by_rotation():
    from service1.livestream_v2_models import bound_livestream_status_payload
    credential = SimpleNamespace(client_id=3, id="credential-a", token_version=1,
                                 domain="livestream", revoked_at=None)
    supplied = {live.LIVESTREAM_STATUS_BINDING: "forged", "producer": {"state": "running"}}
    payload = bound_livestream_status_payload(supplied, credential, 3)
    assert payload[live.LIVESTREAM_STATUS_BINDING] == live.livestream_status_binding(credential)
    assert supplied[live.LIVESTREAM_STATUS_BINDING] == "forged"
    assert "credential-a" not in json.dumps(payload)
    assert live.LIVESTREAM_STATUS_BINDING not in bound_livestream_status_payload(supplied, None, 3)
    row = SimpleNamespace(client_id=3, observed_state="online", boot_id=BOOT,
        agent_version="1.4.5", updated_at=NOW, status_payload=payload)
    credential.created_at = NOW - timedelta(minutes=5)
    kwargs = dict(client_id=3, boot=BOOT, version="1.4.5", now=NOW,
                  completed_at=credential.created_at, approved=True)
    assert live._isolated_identity("livestream", row, [credential], **kwargs)["state"] == "PASS"
    credential.token_version = 2
    with pytest.raises(ValueError):
        live._isolated_identity("livestream", row, [credential], **kwargs)
    with pytest.raises(ValueError):
        bound_livestream_status_payload(supplied, credential, 9)


def test_livestream_publication_is_correlated_but_not_decoded_frames():
    completed = NOW - timedelta(minutes=5)
    generation = SimpleNamespace(id=BOOT, client_id=3, state="running", error_code=None,
        created_at=NOW - timedelta(minutes=1), started_at=NOW - timedelta(seconds=55),
        last_manifest_at=NOW - timedelta(seconds=5), last_upload_at=NOW - timedelta(seconds=3),
        last_sequence=10)
    producer = {"state": "running", "generation_id": BOOT}
    uploader = {"state": "uploading", "manifest_generation_id": BOOT,
                "manifest_first_sequence": 5, "manifest_last_sequence": 9}
    row = SimpleNamespace(status_payload={"producer": producer, "uploader": uploader})
    kwargs = dict(client_id=3, now=NOW, completed_at=completed)
    evidence = live._livestream_publication(row, [generation], **kwargs)
    assert evidence["state"] == "OBSERVED" and evidence["observed_sequence_range"] == [5, 9]
    assert not evidence["actual_browser_frames_verified"] and not evidence["native_proportions_verified"]
    for target, key, wrong in ((producer, "generation_id", "other"),
                              (uploader, "manifest_last_sequence", 11),
                              (uploader, "state", "idle")):
        original = target[key]
        target[key] = wrong
        with pytest.raises(ValueError):
            live._livestream_publication(row, [generation], **kwargs)
        target[key] = original
    with pytest.raises(ValueError):
        live._livestream_publication(row, [], **kwargs)
    with pytest.raises(ValueError):
        live._livestream_publication(row, [generation, generation], **kwargs)
    generation.last_manifest_at = NOW - timedelta(seconds=46)
    with pytest.raises(ValueError):
        live._livestream_publication(row, [generation], **kwargs)


def test_document_is_support_only_and_requires_fresh_exact_context(sample):
    presence, desired = sample
    runtime = presence.display.status_payload["runtime"]
    runtime["browser_document"] = {"state":"observed","schema_version":1,
        "browser_pid":123,"configuration_revision":5,"observed_at":NOW.timestamp(),
        **dict.fromkeys(("configured_document_match","ready","visible","has_body",
                         "viewport_positive","contentful_paint"),True)}
    evidence = run(sample)[1]["evidence"]["browser_document"]
    assert evidence["configured_document_and_paint_observed"] is True
    assert evidence["actual_screen_content_verified"] is False
    for key,value in (("browser_pid",124),("configuration_revision",4),
                      ("observed_at",NOW.timestamp()-121),("ready",1)):
        original=runtime["browser_document"][key]
        runtime["browser_document"][key]=value
        assert run(sample)[1]["evidence"]["browser_document_state"]=="INVALID"
        runtime["browser_document"][key]=original
    runtime["browser_document"]["contentful_paint"]=False
    assert "browser_document" not in run(sample)[1]["evidence"]


def test_actual_browser_surface_requires_exact_same_fullscreen_epoch_and_geometry(sample):
    presence, desired = sample
    runtime = presence.display.status_payload["runtime"]
    surface = {"sample_width":128,"sample_height":72,"viewport_width":1920,
               "viewport_height":1080,"nonuniform":True}
    doc = {"state":"observed","schema_version":2,"browser_pid":123,
        "configuration_revision":5,"observed_at":NOW.timestamp(),
        **dict.fromkeys(("configured_document_match","ready","visible","has_body",
                         "viewport_positive","contentful_paint"),True), "surface":surface}
    runtime["browser_document"] = doc
    result = run(sample)[1]["evidence"]["browser_document"]
    assert result["surface"]["browser_compositor_pixels_verified"] is True
    assert result["surface"]["physical_monitor_verified"] is False
    assert not result["actual_screen_content_verified"]
    for key, wrong in (("sample_width",64),("sample_height",True),("viewport_width",0),("nonuniform",1)):
        prior = surface[key]
        surface[key] = wrong
        assert run(sample)[1]["evidence"]["browser_document_state"] == "INVALID"
        surface[key] = prior
    surface["nonuniform"] = False
    assert "surface" not in run(sample)[1]["evidence"]["browser_document"]
    surface["nonuniform"] = True
    doc["observed_at"] -= 1
    assert run(sample)[1]["evidence"]["browser_document_state"] == "INVALID"
    doc["observed_at"] += 1
    runtime["browser_fullscreen"] = "windowed"
    assert run(sample)[1]["diagnostic"] == "fullscreen_windowed"


@pytest.mark.parametrize("changes,reason", [
    ({"state":"starting"},"runtime_not_running"),
    ({"browser_requested":False},"browser_not_requested"),
    ({"browser_pid":None},"browser_pid_missing"),
    ({"browser_fullscreen_updated_at":None},"fullscreen_timestamp_invalid"),
    ({"browser_fullscreen_updated_at":NOW.timestamp()-121},"fullscreen_timestamp_stale"),
    ({"browser_fullscreen":"unknown"},"fullscreen_unknown"),
    ({"browser_fullscreen":"private arbitrary error"},"fullscreen_state_invalid"),
])
def test_kiosk_failure_reason_is_bounded_and_content_free(sample, changes, reason):
    runtime = sample[0].display.status_payload["runtime"]
    runtime.update(changes)
    row = run(sample)[1]
    assert row["state"] == "FAIL" and row["diagnostic"] == reason
    assert "private arbitrary error" not in json.dumps(row)



def sleep_payload(sample):
    display = sample[0].display.status_payload
    stamp = (NOW - timedelta(minutes=5)).timestamp()
    display["display_power"] = {"schema_version": 1, "state": "off", "updated_at": stamp}
    display["runtime"].update(state="stopped", step="display_sleep_complete",
        display_power="off", browser_requested=False, browser_pid=None,
        browser_fullscreen="unknown", browser_fullscreen_updated_at=None,
        browser_document=None, updated_at=stamp+0.5)
    return display


def test_completed_display_sleep_is_pending_not_pass_or_failure(sample):
    sleep_payload(sample)
    rows = run(sample)
    assert rows[1] == {"check": live.CHECKS[1], "state": "NOT_OBSERVED",
        "source": "authenticated_live_runtime", "diagnostic": "planned_display_sleep"}
    assert all(row["state"] == "PASS" for i,row in enumerate(rows) if i != 1)


@pytest.mark.parametrize("section,key,value", [
    ("runtime","step","chrome_closed_manual"),
    ("runtime","state","failed"),
    ("runtime","display_power","on"),
    ("runtime","browser_requested",0),
    ("runtime","browser_pid",123),
    ("runtime","browser_fullscreen","fullscreen"),
    ("runtime","browser_fullscreen_updated_at",NOW.timestamp()),
    ("runtime","browser_document",{}),
    ("runtime","updated_at",NOW.timestamp()-400),
    ("runtime","updated_at",NOW.timestamp()+61),
    ("display_power","schema_version",True),
    ("display_power","state","on"),
    ("display_power","updated_at",NOW.timestamp()-601),
    ("display_power","updated_at",float("nan")),
])
def test_unconfirmed_or_inconsistent_sleep_remains_failure(sample,section,key,value):
    display = sleep_payload(sample)
    display[section][key] = value
    row = run(sample)[1]
    assert row["state"] == "FAIL" and row["diagnostic"] == "runtime_not_running"


def test_sleep_cannot_override_stale_identity_or_supply_wake_pass(sample):
    display = sleep_payload(sample)
    presence = sample[0]
    presence.display.status_reported_at = NOW-timedelta(seconds=live.PRESENCE_TIMEOUT_SECONDS+1)
    rows = run(sample)
    assert rows[0]["state"]=="FAIL" and rows[1]["state"]=="NOT_OBSERVED"
    assert "diagnostic" not in rows[1]
    presence.display.status_reported_at = NOW
    display["display_power"]["state"]="on"
    display["runtime"].update(state="running",step="display_wake_complete",
        display_power="on",browser_requested=True,browser_pid=456)
    assert run(sample)[1]["state"]=="FAIL"
    display["runtime"].update(browser_fullscreen="fullscreen",
        browser_fullscreen_updated_at=NOW.timestamp())
    assert run(sample)[1]["state"]=="PASS"
    assert "browser_document" not in run(sample)[1]["evidence"]


@pytest.mark.parametrize("change",["valid","missing","stale","future","before_install","bool","invalid_geometry","extra"])
def test_functional_geometry_is_independent_and_fresh_without_changing_legacy_gate(sample,change):
    display=sample[0].display.status_payload
    value={"schema_version":1,"width":2560,"height":1080,"observed_at":NOW.timestamp()}
    if change!="missing":
        display["physical_display_geometry"]=value
    if change=="stale": value["observed_at"]-=121
    elif change=="future": value["observed_at"]+=61
    elif change=="before_install": value["observed_at"]-=601
    elif change=="bool": value["width"]=True
    elif change=="invalid_geometry": value.update(width=8192,height=8192)
    elif change=="extra": value["monitor_serial"]="not allowed"
    row=run(sample)[1]
    assert row["state"]=="PASS"
    assert row["evidence"].get("physical_display_geometry")==(
        {"width":2560,"height":1080} if change=="valid" else None)


def test_display_agent_exports_only_actual_single_monitor_current_mode(monkeypatch):
    from clientflow_runtime import display_agent
    row={"schema_version":1,"action":"detect","ok":True,"error":None,"connected_count":1,
         "output":"HDMI","updated_at":NOW.timestamp(),"outputs":[{"output":"HDMI","connected":True,
             "current_width":2560,"current_height":1080,"serial":"private","width":3840,"height":2160}]}
    monkeypatch.setattr(display_agent,"_read_object",lambda *a:row)
    assert display_agent._physical_geometry()=={"schema_version":1,"width":2560,"height":1080,
                                                "observed_at":NOW.timestamp()}
    row["outputs"][0]["current_width"]=None
    assert display_agent._physical_geometry() is None
    row["outputs"][0]["current_width"]=2560
    row["connected_count"]=2
    assert display_agent._physical_geometry() is None


def test_geometry_checkpoint_does_not_change_display_or_wake_sleep(monkeypatch):
    from contextlib import contextmanager
    from clientflow_runtime import display_agent as agent
    clock=[100.]
    runtime={"state":"running","browser_requested":True,"display_power":"on"}
    calls=[]
    @contextmanager
    def lock(*,blocking):
        assert blocking is False
        yield
    monkeypatch.setattr(agent,"display_control_lock",lock)
    monkeypatch.setattr(agent.time,"monotonic",lambda:clock[0])
    monkeypatch.setattr(agent,"_read_object",lambda _:runtime)
    monkeypatch.setattr(agent,"_physical_geometry",lambda:None)
    monkeypatch.setattr(agent,"call",lambda *a,**k:calls.append((a,k)))
    checkpoint=agent.GeometryCheckpoint()
    checkpoint.refresh()
    assert calls==[((agent.RUNTIME_SOCKET,{"action":"detect_resolution"}),{"timeout":8})]
    clock[0]+=29
    checkpoint.refresh()
    assert len(calls)==1
    clock[0]+=31
    runtime.update(state="stopped",display_power="off",browser_requested=False)
    checkpoint.refresh()
    assert len(calls)==1
    runtime.update(state="running",display_power="on",browser_requested=True)
    checkpoint.refresh()
    assert len(calls)==2



@pytest.fixture
def calendar_cycle_sample():
    now = datetime(2026, 12, 11, 10, tzinfo=timezone.utc)
    off = datetime(2026, 12, 10, 19, tzinfo=timezone.utc).timestamp()
    on = datetime(2026, 12, 11, 7, tzinfo=timezone.utc).timestamp()
    old_boot = "22222222-2222-4333-8444-555555555555"
    credential = SimpleNamespace(id="33333333-2222-4333-8444-555555555555",
        client_id=37, domain="display", revoked_at=None,
        created_at=datetime.fromtimestamp(off-3600, timezone.utc))
    plan = {"client_id": 37, "revision": "a"*64, "seasons": {"fixture": {
        "2026-12-10": {"status": "on", "onTime": "08:00", "offTime": "20:00"},
        "2026-12-11": {"status": "on", "onTime": "08:00", "offTime": "20:00"}}}}
    sleep = {"schema_version": 1, "client_id": 37, "credential_id": credential.id,
        "revision": plan["revision"], "boot_id": old_boot, "boundary_at": off,
        "started_at": off+1, "power_at": off+11, "runtime_at": off+12}
    cycle = {"schema_version": 1, "sleep": sleep, "wake_boundary_at": on,
        "requested_at": on+1, "accepted_at": on+17}
    daily = {"schema_version": 1, "day": "2026-12-11", "request_day": "2026-12-11",
        "scheduled_today": True, "requested_at": on+1, "request_boot_id": old_boot, "error": None}
    calendar = {"schema_version": 1, "state": "running", "schedule_state": "on",
        "error": None, "manual_override": False, "calendar_revision": plan["revision"],
        "updated_at": now.timestamp()-10, "last_fetch_at": now.timestamp()-100,
        "daily_reboot": daily, "qualification_cycle": cycle,
        "qualification_boot": {"boot_id": BOOT, "boot_at": on+25}}
    reported = now-timedelta(seconds=5)
    status = SimpleNamespace(boot_id=BOOT, status_reported_at=reported,
        status_payload={"uptime_seconds": reported.timestamp()-on-25,
            "system_timezone": "Europe/Copenhagen", "services": {"clientflow-calendar.service": "active"}})
    display = SimpleNamespace(status_payload={"calendar": calendar,
        "display_power": {"schema_version": 1, "state": "on", "updated_at": on+120},
        "runtime": {"display_power": "on"}})
    presence = SimpleNamespace(status=status, display=display)
    completed = datetime.fromtimestamp(off-1800, timezone.utc)
    return presence, plan, credential, now, completed


@pytest.mark.parametrize("change", ["valid", "missing", "same_boot", "override",
    "old_installation", "preinstallation_fetch", "old_credential", "wrong_client", "wrong_credential", "revoked",
    "wrong_plan", "prior_revision", "invalid_revision", "prior_revision_wrong_credential",
    "prior_revision_bad_chronology", "prior_revision_wrong_client",
    "stale", "malformed", "nan", "wrong_boundary", "wrong_uptime",
    "wrong_boot", "late_boot", "manual_reboot", "reboot_error", "power_off",
    "calendar_inactive", "sleep", "boot_grace"])
def test_calendar_physical_gate_independently_rechecks_exact_schedule_and_boot(calendar_cycle_sample, change):
    presence, plan, credential, now, completed = calendar_cycle_sample
    calendar = presence.display.status_payload["calendar"]
    cycle = calendar["qualification_cycle"]
    sleep = cycle["sleep"]
    if change == "missing": calendar["qualification_cycle"] = None
    if change == "same_boot":
        calendar["qualification_boot"]["boot_id"] = presence.status.boot_id = sleep["boot_id"]
    if change == "override": calendar["manual_override"] = True
    if change == "old_installation":
        # Isolate a prior-installation sleep with a fresh post-installation
        # calendar fetch and status, so the historical-cycle guard is exercised.
        completed = datetime.fromtimestamp(sleep["runtime_at"]+1, timezone.utc)
    if change == "preinstallation_fetch":
        # A recent fetch is still invalid if it precedes the installation.
        completed = now-timedelta(minutes=1)
    if change == "old_credential": credential.created_at = now-timedelta(minutes=1)
    if change == "wrong_client": sleep["client_id"] = 38
    if change == "wrong_credential": sleep["credential_id"] = BOOT
    if change == "revoked": credential.revoked_at = now
    if change == "wrong_plan": plan["revision"] = "b"*64
    if change.startswith("prior_revision"):
        plan["revision"] = calendar["calendar_revision"] = "b"*64
    if change == "invalid_revision": sleep["revision"] = "invalid"
    if change == "prior_revision_wrong_credential": sleep["credential_id"] = BOOT
    if change == "prior_revision_wrong_client": sleep["client_id"] = 38
    if change == "prior_revision_bad_chronology": cycle["accepted_at"] = cycle["requested_at"]-1
    if change == "stale": calendar["updated_at"] -= 300
    if change == "malformed": cycle["arbitrary"] = True
    if change == "nan": cycle["accepted_at"] = float("nan")
    if change == "wrong_boundary": sleep["boundary_at"] -= 60
    if change == "wrong_uptime": presence.status.status_payload["uptime_seconds"] += 600
    if change == "wrong_boot": calendar["qualification_boot"]["boot_id"] = credential.id
    if change == "late_boot": calendar["qualification_boot"]["boot_at"] += 600
    if change == "manual_reboot": calendar["daily_reboot"]["request_boot_id"] = credential.id
    if change == "reboot_error": calendar["daily_reboot"]["error"] = "reboot_not_observed"
    if change == "power_off": presence.display.status_payload["display_power"]["state"] = "off"
    if change == "calendar_inactive": presence.status.status_payload["services"]["clientflow-calendar.service"] = "inactive"
    if change == "sleep": calendar["schedule_state"] = "off"
    if change == "boot_grace": calendar["state"] = "boot_grace"
    diagnostic = {}
    def verify():
        return live.verify_calendar_cycle(presence, plan, credential, client_id=37,
            now=now, completed_at=completed, diagnostics=diagnostic)
    if change == "valid":
        proof = verify()
        assert proof["scheduled_sleep_verified"] is True
        assert proof["calendar_reboot_verified"] is True
        assert proof["kiosk_restored_verified"] is True
        assert credential.id not in json.dumps(proof)
        assert not diagnostic
    elif change in {"missing", "same_boot", "override", "old_installation", "old_credential", "sleep", "boot_grace",
                    "wrong_plan", "prior_revision"}:
        assert verify() is None
        reasons = {"missing": "calendar_cycle_missing", "same_boot": "calendar_reboot_not_yet_observed",
            "override": "calendar_manual_override", "old_installation": "calendar_prior_installation_or_credential",
            "old_credential": "calendar_prior_installation_or_credential", "sleep": "calendar_scheduled_off",
            "boot_grace": "calendar_boot_grace", "wrong_plan": "calendar_plan_delivery_pending",
            "prior_revision": "calendar_prior_schedule_revision"}
        assert diagnostic == {"diagnostic": reasons[change]}
    else:
        with pytest.raises(ValueError):
            verify()



@pytest.mark.parametrize("case,state,reason", [
    ("valid", "PASS", None),
    ("prerequisite", "NOT_OBSERVED", "calendar_live_prerequisites_pending"),
    ("surface", "NOT_OBSERVED", "calendar_kiosk_surface_pending"),
    ("no_status", "NOT_OBSERVED", "calendar_status_missing"),
    ("no_cycle", "NOT_OBSERVED", "calendar_cycle_missing"),
    ("no_credential", "NOT_OBSERVED", "calendar_credential_missing"),
    ("previous_install", "NOT_OBSERVED", "calendar_prior_installation_or_credential"),
    ("plan_delivery_pending", "NOT_OBSERVED", "calendar_plan_delivery_pending"),
    ("previous_revision", "NOT_OBSERVED", "calendar_prior_schedule_revision"),
    ("invalid", "FAIL", "calendar_evidence_invalid"),
])
def test_calendar_observer_reports_bounded_phase_without_new_orders(
        monkeypatch, calendar_cycle_sample, case, state, reason):
    presence, plan, credential, now, completed = calendar_cycle_sample
    calendar = presence.display.status_payload["calendar"]
    checks = [{"state": "PASS"} for _ in live.CHECKS]
    checks[1]["evidence"] = {"browser_document": {"surface": {
        "browser_compositor_pixels_verified": True}}}
    if case == "prerequisite":
        checks[0]["state"] = "FAIL"
    elif case == "surface":
        checks[1].pop("evidence")
    elif case == "no_status":
        presence.display.status_payload.pop("calendar")
    elif case == "no_cycle":
        calendar["qualification_cycle"] = None
    elif case == "no_credential":
        credential = None
    elif case == "previous_install":
        completed = datetime.fromtimestamp(calendar["qualification_cycle"]["sleep"]["runtime_at"]+1, timezone.utc)
    elif case == "plan_delivery_pending":
        plan["revision"] = "b"*64
    elif case == "previous_revision":
        plan["revision"] = calendar["calendar_revision"] = "b"*64
    elif case == "invalid":
        calendar["qualification_cycle"]["unexpected"] = "private"
    session = SimpleNamespace(exec=lambda *a: SimpleNamespace(one_or_none=lambda: credential))
    monkeypatch.setattr(live, "build_display_calendar_delivery", lambda *a, **k: plan)
    result = live._observe_calendar(session, SimpleNamespace(id=37), presence, checks, now, completed)
    assert result["state"] == state
    assert result.get("diagnostic") == reason
    assert ("evidence" in result) is (state == "PASS")
    assert "private" not in json.dumps(result)



def test_new_calendar_cycle_must_match_changed_schedule_before_pass(calendar_cycle_sample):
    presence, plan, credential, now, completed = calendar_cycle_sample
    calendar = presence.display.status_payload["calendar"]
    cycle = calendar["qualification_cycle"]
    sleep = cycle["sleep"]
    plan["revision"] = calendar["calendar_revision"] = "b"*64
    plan["seasons"]["fixture"]["2026-12-10"]["offTime"] = "22:00"

    def verify():
        diagnostic = {}
        proof = live.verify_calendar_cycle(presence, plan, credential, client_id=37,
            now=now, completed_at=completed, diagnostics=diagnostic)
        return proof, diagnostic

    assert verify() == (None, {"diagnostic": "calendar_prior_schedule_revision"})
    # Replacing a revision string alone cannot supply new scheduled evidence.
    sleep["revision"] = plan["revision"]
    with pytest.raises(ValueError):
        verify()
    # A genuinely matching new sleep cycle can be evaluated normally.
    for field in ("boundary_at", "started_at", "power_at", "runtime_at"):
        sleep[field] += 7200
    proof, diagnostic = verify()
    assert proof["scheduled_sleep_verified"] is True
    assert proof["calendar_reboot_verified"] is True
    assert proof["schedule_revision"] == plan["revision"]
    assert not diagnostic


def test_calendar_revision_pending_reasons_are_bounded_and_non_authorizing():
    from service1.clientflow_qualification_summary import calendar_diagnostic_counts
    reasons = {"calendar_plan_delivery_pending": 1, "calendar_prior_schedule_revision": 1}
    assert calendar_diagnostic_counts(reasons, count=2,
        row={"not_observed": 2, "fail": 0}) == reasons
    with pytest.raises(ValueError):
        calendar_diagnostic_counts(reasons, count=2, row={"not_observed": 1, "fail": 1})

@pytest.mark.parametrize("damage", [None, "future", "stale", "wrong_boot", "revoked"])
def test_execution_reads_choose_clock_after_durable_samples_without_loosening_identity(monkeypatch, sample, damage):
    presence, desired = sample
    completed=NOW-timedelta(minutes=10)
    observed=NOW+timedelta(seconds=2)
    reported=NOW+timedelta(seconds=1)
    events=[]
    monkeypatch.setattr(live.managed,"require_physical_target",lambda *a:None)
    monkeypatch.setattr(live.managed,"latest_order",lambda *a:SimpleNamespace(completed_at=completed))
    def durable_presence(*args, **kwargs):
        assert kwargs=={"now":None,"durable_only":True}
        events.append("shared_read")
        presence.status.status_reported_at=reported
        return presence
    monkeypatch.setattr(live,"load_client_presence",durable_presence)
    session=SimpleNamespace(get=lambda model,key: (
        SimpleNamespace(status="approved",deleted_at=None) if model is live.Client else desired))
    def isolated_samples(*args):
        events.append("isolated_read")
        for domain in ("livestream","remote_desktop","terminal"):
            credential=SimpleNamespace(id="fixture",client_id=3,domain=domain,
                revoked_at=None,created_at=completed,token_version=1)
            row=SimpleNamespace(client_id=3,observed_state="online",boot_id=BOOT,
                agent_version="1.4.5",reported_at=reported,updated_at=reported,
                schema_version=1,credential_id="fixture",status_payload={})
            if domain=="livestream":
                row.status_payload[live.LIVESTREAM_STATUS_BINDING]=live.livestream_status_binding(credential)
                # Reproduce a DB update after the request clock but before the
                # observation clock. Genuine future/stale/wrong identity still denies.
                if damage=="future": row.updated_at=observed+timedelta(seconds=1)
                if damage=="stale": row.updated_at=observed-timedelta(seconds=121)
                if damage=="wrong_boot": row.boot_id="wrong"
                if damage=="revoked": credential.revoked_at=NOW
            yield domain,(row,[credential],True,[])
    monkeypatch.setattr(live,"_isolated_domain_samples",isolated_samples)
    def clock():
        assert events==["isolated_read","shared_read"]
        return observed
    monkeypatch.setattr(live,"_execution_observation_time",clock)
    checks=live.observe_live_runtime(session,3,POLICY,NOW,execution_observation=True)
    assert checks[0]["state"]==("PASS" if damage is None else "FAIL")
    assert checks[0]["evidence"]["isolated_domains"][0]["state"]==("PASS" if damage is None else "FAIL")
    assert checks[0]["evidence"]["isolated_domains"][0]["functional_test_verified"] is False


@pytest.mark.parametrize("execution,damage,accepted", [
    (True,None,True),(False,None,False),(True,"future",False),
    (True,"stale",False),(True,"boot",False),(True,"credential",False)])
def test_rd_binding_uses_execution_observation_clock_without_relaxing_identity(
        monkeypatch,sample,execution,damage,accepted):
    from service1 import clientflow_rd_qualification_binding as rd

    presence,desired=sample
    completed=NOW-timedelta(minutes=10)
    observed=NOW+timedelta(seconds=2)
    reported=NOW+timedelta(seconds=1)
    policy=SimpleNamespace(target={**POLICY.target,
        "target_release_id":"fixture-release","bundle_sha256":"b"*64})
    order=SimpleNamespace(id="fixture-order",completed_at=completed)
    status=SimpleNamespace(status_payload={"visual":1},credential_id="fixture",
        boot_id=BOOT,agent_version="1.4.5")
    credential=SimpleNamespace(id="fixture",token_version=1)
    if damage=="credential":
        status.credential_id="different"
    if damage=="boot":
        status.boot_id="different"

    def durable_presence(*args,**kwargs):
        assert kwargs=={"now":None if execution else NOW,"durable_only":True}
        presence.status.status_reported_at=(
            observed+timedelta(seconds=1) if damage=="future" else
            observed-timedelta(seconds=121) if damage=="stale" else reported)
        return presence

    monkeypatch.setattr(rd,"resolve",lambda *a,**kw:(order,policy))
    monkeypatch.setattr(live.managed,"require_physical_target",lambda *a:None)
    monkeypatch.setattr(live.managed,"latest_order",lambda *a:order)
    monkeypatch.setattr(live,"load_client_presence",durable_presence)
    monkeypatch.setattr(live,"_isolated_domain_samples",lambda *a:[])
    monkeypatch.setattr(live,"_observe_isolated_domains",lambda *a,**kw:[])
    monkeypatch.setattr(live,"_observe_calendar",lambda *a,**kw:None)
    monkeypatch.setattr(live,"_execution_observation_time",lambda:observed)
    session=SimpleNamespace(
        get=lambda model,key: desired if model is live.DisplayDesiredConfiguration
            else SimpleNamespace(status="approved",deleted_at=None),
        exec=lambda *_:SimpleNamespace(one_or_none=lambda:status,all=lambda:[credential]))

    def observe():
        return rd.binding(session,3,runtime_commit="a"*40,now=NOW,
            execution=execution,capability="visual")

    if accepted:
        bound=observe()
        assert bound["boot_id"]==BOOT and bound["credential_id"]=="fixture"
        assert bound["installation_completed_at"]==completed.isoformat()
    else:
        with pytest.raises(ValueError):
            observe()
