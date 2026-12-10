from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def source(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


def test_calendar_runtime_sources_compile_as_python() -> None:
    for relative in (
        "client/runtime/clientflow_runtime/calendar_agent.py",
        "client/runtime/clientflow_runtime/display_local_control.py",
        "client/runtime/clientflow_runtime/display_agent.py",
        "backend/service1/calendar_control.py",
    ):
        ast.parse(source(relative), filename=relative)


def test_calendar_service_does_not_use_legacy_client_secret_or_live_system_control() -> None:
    calendar = source("client/runtime/clientflow_runtime/calendar_agent.py")
    service = source("client/systemd/clientflow-calendar.service")
    assert "client_secret" not in calendar.lower()
    assert "client-token" not in calendar.lower()
    assert "systemctl" not in calendar.lower()
    assert "LoadCredential=display.json" in service


def test_calendar_wall_clock_evaluation_is_exact_and_off_days_stay_off() -> None:
    import hashlib
    import json
    import sys
    from datetime import datetime

    runtime_root = str(ROOT / "client/runtime")
    if runtime_root not in sys.path:
        sys.path.insert(0, runtime_root)
    from clientflow_runtime import calendar_agent

    seasons = {
        "2026/2027": {
            "2026-08-24": {"status": "on", "onTime": "09:00", "offTime": "20:00"},
            "2026-08-25": {"status": "off"},
        }
    }
    revision = hashlib.sha256(
        json.dumps(seasons, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    plan = calendar_agent._validate_plan(
        {"schema_version": 1, "client_id": 7, "revision": revision, "seasons": seasons},
        client_id=7,
    )

    assert calendar_agent._desired_state(plan, datetime(2026, 8, 24, 8, 59, 59)) == "off"
    assert calendar_agent._desired_state(plan, datetime(2026, 8, 24, 9, 0, 0)) == "on"
    assert calendar_agent._desired_state(plan, datetime(2026, 8, 24, 19, 59, 59)) == "on"
    assert calendar_agent._desired_state(plan, datetime(2026, 8, 24, 20, 0, 0)) == "off"
    assert calendar_agent._desired_state(plan, datetime(2026, 8, 25, 12, 0, 0)) == "off"


def test_calendar_plan_rejects_cross_client_and_revision_tampering() -> None:
    import hashlib
    import json
    import sys

    runtime_root = str(ROOT / "client/runtime")
    if runtime_root not in sys.path:
        sys.path.insert(0, runtime_root)
    from clientflow_runtime import calendar_agent

    seasons = {"2026/2027": {"2026-08-24": {"status": "off"}}}
    revision = hashlib.sha256(
        json.dumps(seasons, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    payload = {"schema_version": 1, "client_id": 7, "revision": revision, "seasons": seasons}

    try:
        calendar_agent._validate_plan(payload, client_id=8)
    except calendar_agent.CalendarPlanError:
        pass
    else:
        raise AssertionError("cross-client calendar payload blev accepteret")

    payload["revision"] = "0" * 64
    try:
        calendar_agent._validate_plan(payload, client_id=7)
    except calendar_agent.CalendarPlanError:
        pass
    else:
        raise AssertionError("tampered calendar revision blev accepteret")



def test_calendar_manual_override_is_boot_scoped_and_timestamped(tmp_path, monkeypatch) -> None:
    import sys

    runtime_root = str(ROOT / "client/runtime")
    if runtime_root not in sys.path:
        sys.path.insert(0, runtime_root)
    from clientflow_runtime import display_local_control

    state_dir = tmp_path / "display-agent"
    boot_id = tmp_path / "boot_id"
    boot_id.write_text("boot-a\n", encoding="ascii")
    monkeypatch.setattr(display_local_control, "AGENT_STATE_DIR", state_dir)
    monkeypatch.setattr(display_local_control, "CALENDAR_OVERRIDE_PATH", state_dir / "calendar-override.json")
    monkeypatch.setattr(display_local_control, "BOOT_ID_PATH", boot_id)

    display_local_control.record_calendar_manual_override("start_browser")
    created_at = display_local_control.calendar_manual_override_created_at()
    assert created_at is not None and created_at > 0
    assert display_local_control.calendar_manual_override_active() is True

    boot_id.write_text("boot-b\n", encoding="ascii")
    assert display_local_control.calendar_manual_override_active() is False
    assert not display_local_control.CALENDAR_OVERRIDE_PATH.exists()


def test_calendar_manual_override_expires_at_next_actual_schedule_boundary() -> None:
    import hashlib
    import json
    import sys
    from datetime import datetime

    runtime_root = str(ROOT / "client/runtime")
    if runtime_root not in sys.path:
        sys.path.insert(0, runtime_root)
    from clientflow_runtime import calendar_agent

    seasons = {
        "2026/2027": {
            "2026-08-24": {"status": "on", "onTime": "09:00", "offTime": "20:00"},
            "2026-08-25": {"status": "off"},
            "2026-08-26": {"status": "on", "onTime": "09:00", "offTime": "20:00"},
        }
    }
    revision = hashlib.sha256(
        json.dumps(seasons, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    plan = calendar_agent._validate_plan(
        {"schema_version": 1, "client_id": 7, "revision": revision, "seasons": seasons},
        client_id=7,
    )

    tz = datetime.now().astimezone().tzinfo
    assert not calendar_agent._calendar_boundary_since(
        plan,
        datetime(2026, 8, 24, 10, 0, tzinfo=tz),
        datetime(2026, 8, 24, 19, 59, 59, tzinfo=tz),
    )
    assert calendar_agent._calendar_boundary_since(
        plan,
        datetime(2026, 8, 24, 10, 0, tzinfo=tz),
        datetime(2026, 8, 24, 20, 0, tzinfo=tz),
    )
    # A manual wake during an OFF day survives that day, but expires at the
    # next real ON boundary even after a Calendar service restart.
    assert not calendar_agent._calendar_boundary_since(
        plan,
        datetime(2026, 8, 25, 12, 0, tzinfo=tz),
        datetime(2026, 8, 26, 8, 59, 59, tzinfo=tz),
    )
    assert calendar_agent._calendar_boundary_since(
        plan,
        datetime(2026, 8, 25, 12, 0, tzinfo=tz),
        datetime(2026, 8, 26, 9, 0, tzinfo=tz),
    )


def test_calendar_realtime_reconciliation_constants_and_persistent_state(tmp_path, monkeypatch) -> None:
    import sys

    runtime_root = str(ROOT / "client/runtime")
    if runtime_root not in sys.path:
        sys.path.insert(0, runtime_root)
    from clientflow_runtime import calendar_agent

    # Push wake is the fast path; a five-minute conditional fetch is the bounded
    # reconciliation fallback so lost wake events self-heal without 15s DB polling.
    assert calendar_agent.POLL_SECONDS == 300.0
    assert hasattr(calendar_agent, "_wait_for_calendar_wake")
    assert calendar_agent.EVALUATE_SECONDS == 30.0
    assert calendar_agent.BOOT_GRACE_SECONDS == 90.0
    assert calendar_agent.WAKE_REBOOT_DELAY_SECONDS == 15.0
    assert calendar_agent.WAKE_REBOOT_COOLDOWN_SECONDS == 300.0

    monkeypatch.setattr(calendar_agent, "SCHEDULER_STATE_PATH", tmp_path / "scheduler-state.json")
    state = calendar_agent._load_scheduler_state()
    assert state["last_schedule_state"] is None
    state["last_schedule_state"] = "off"
    state["last_wake_reboot_at"] = 123.0
    calendar_agent._save_scheduler_state(state)
    restored = calendar_agent._load_scheduler_state()
    assert restored["last_schedule_state"] == "off"
    assert restored["last_wake_reboot_at"] == 123.0


def test_calendar_first_on_is_baseline_off_is_enforced_and_wake_reboots(monkeypatch):
    import sys

    runtime_root = str(ROOT / "client/runtime")
    if runtime_root not in sys.path:
        sys.path.insert(0, runtime_root)
    from clientflow_runtime import calendar_agent

    actions = []
    class _Lock:
        def __enter__(self): return self
        def __exit__(self, *args): return False
    monkeypatch.setattr(calendar_agent, "display_control_lock", lambda: _Lock())
    monkeypatch.setattr(calendar_agent, "set_display_power", lambda state: actions.append(("power", state)))
    monkeypatch.setattr(calendar_agent, "runtime_action", lambda action, payload=None: actions.append((action, payload)))
    monkeypatch.setattr(calendar_agent, "_save_scheduler_state", lambda state: actions.append(("save", dict(state))))
    monkeypatch.setattr(calendar_agent, "_request_calendar_reboot", lambda: actions.append(("reboot", None)))

    now_epoch = 1_700_000_000.0
    boot = [("boot-a", now_epoch - 86400)]
    monkeypatch.setattr(calendar_agent, "_boot_evidence", lambda: boot[0])
    state = {"last_schedule_state": None, "last_wake_reboot_at": 0.0}
    calendar_agent._apply_calendar_state("on", state=state, now_epoch=now_epoch, initial=True)
    assert actions == []

    calendar_agent._apply_calendar_state("off", state=state, now_epoch=now_epoch, initial=True)
    assert actions == [("power", "off")]
    actions.clear()

    state = {"last_schedule_state": "off", "last_wake_reboot_at": 0.0}
    calendar_agent._apply_calendar_state("on", state=state, now_epoch=now_epoch)
    assert [item[0] for item in actions] == ["save", "reboot"]
    assert state["last_wake_reboot_at"] == now_epoch
    assert state["last_wake_reboot_boot_id"] == "boot-a"

    actions.clear()
    # After a confirmed boot on the same local day, no second reboot happens.
    boot[0] = ("boot-b", now_epoch + 2)
    calendar_agent._apply_calendar_state("on", state=state, now_epoch=now_epoch + 60)
    assert actions == [("power", "on"), ("start_browser", {"source": "calendar"})]


def test_calendar_reboot_broker_ignores_session_inhibitors_like_legacy():
    broker = (ROOT / "client/runtime/clientflow_runtime/calendar_reboot_broker.py").read_text(encoding="utf-8")
    assert '["/usr/bin/systemctl", "--no-block", "--check-inhibitors=no", "reboot"]' in broker



def test_calendar_qualification_only_records_real_scheduled_sleep_and_acknowledged_reboot(tmp_path, monkeypatch):
    from contextlib import nullcontext
    from datetime import datetime, timezone
    from clientflow_runtime import calendar_agent as agent
    off = datetime(2026, 12, 10, 20, tzinfo=timezone.utc).timestamp()
    on = datetime(2026, 12, 11, 9, tzinfo=timezone.utc).timestamp()
    # Use the host local wall-clock to construct the actual schedule fixture.
    off_local, on_local = (datetime.fromtimestamp(v).astimezone() for v in (off, on))
    plan = {"client_id": 37, "revision": "a"*64, "seasons": {"fixture": {
        off_local.date().isoformat(): {"status": "on", "onTime": "00:00", "offTime": off_local.strftime("%H:%M")},
        on_local.date().isoformat(): {"status": "on", "onTime": on_local.strftime("%H:%M"), "offTime": "23:59"}}}}
    boot = "12345678-1234-4234-8234-123456789abc"
    credential = "22345678-1234-4234-8234-123456789abc"
    ctx = (plan, credential)
    now = [off+1]
    monkeypatch.setattr(agent.time, "time", lambda: now[0])
    monkeypatch.setattr(agent, "_boot_evidence", lambda: (boot, off-3600))
    monkeypatch.setattr(agent, "calendar_manual_override_created_at", lambda: None)
    monkeypatch.setattr(agent, "display_control_lock", nullcontext)
    monkeypatch.setattr(agent, "SCHEDULER_STATE_PATH", tmp_path/"scheduler.json")
    monkeypatch.setattr(agent, "POWER_STATE_PATH", tmp_path/"power.json")
    monkeypatch.setattr(agent, "QUALIFICATION_RUNTIME_PATH", tmp_path/"runtime.json")
    import json
    def sleep(mode):
        assert mode == "off"
        now[0] += 10
        agent.POWER_STATE_PATH.write_text(json.dumps({"schema_version": 1, "state": "off", "updated_at": now[0]}))
        agent.QUALIFICATION_RUNTIME_PATH.write_text(json.dumps({"schema_version": 1, "state": "stopped",
            "step": "display_sleep_complete", "display_power": "off", "browser_requested": False,
            "browser_pid": None, "browser_fullscreen": "unknown", "browser_fullscreen_updated_at": None,
            "browser_document": None, "updated_at": now[0]}))
    monkeypatch.setattr(agent, "set_display_power", sleep)
    state = {}
    agent._apply_calendar_state("off", state=state, now_epoch=off+1, qualification_context=ctx)
    assert state["qualification_sleep"]["power_at"] == off+11
    now[0] = on+1
    monkeypatch.setattr(agent, "_request_calendar_reboot", lambda: {"reboot_requested": True})
    agent._apply_calendar_state("on", state=state, now_epoch=on+1, qualification_context=ctx)
    assert state["qualification_sleep"] is None
    assert state["qualification_cycle"]["sleep"]["boot_id"] == boot
    assert agent._load_scheduler_state()["qualification_cycle"] == state["qualification_cycle"]


def test_calendar_qualification_rejects_noncanonical_local_journal():
    from clientflow_runtime import calendar_agent as agent
    assert agent._qualification_sleep_record({"schema_version": 1}) is None
    assert agent._qualification_cycle_record({"schema_version": 1, "sleep": {},
        "requested_at": float("nan"), "wake_boundary_at": 1, "accepted_at": 2}) is None
