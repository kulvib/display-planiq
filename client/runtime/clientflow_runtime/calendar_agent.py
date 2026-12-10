"""Local Calendar scheduler for canonical Display power/browser transitions."""
from __future__ import annotations

from datetime import datetime, timedelta
import hashlib
import json
import math
import os
import re
from uuid import UUID
from pathlib import Path
import time
from typing import Any

from .atomic import atomic_write_json
from .config import DomainCredential
from .constants import Domain
from .display_local_control import (
    POWER_STATE_PATH,
    calendar_manual_override_created_at,
    clear_calendar_manual_override,
    display_control_lock,
    runtime_action,
    set_display_power,
)
from .logging_utils import configure_logging
from .net import DomainTransport, TransportError, backoff_seconds
from .unix_rpc import RpcError, call

STATE_DIR = Path(os.getenv("CLIENTFLOW_CALENDAR_STATE_DIR", "/var/lib/clientflow/calendar"))
CACHE_PATH = STATE_DIR / "schedule.json"
STATUS_PATH = STATE_DIR / "status.json"
POLL_SECONDS = max(60.0, float(os.getenv("CLIENTFLOW_CALENDAR_POLL_SECONDS", "300")))
EVALUATE_SECONDS = max(5.0, float(os.getenv("CLIENTFLOW_CALENDAR_EVALUATE_SECONDS", "30")))
BOOT_GRACE_SECONDS = max(0.0, float(os.getenv("CLIENTFLOW_CALENDAR_BOOT_GRACE_SECONDS", "90")))
WAKE_REBOOT_DELAY_SECONDS = max(0.0, float(os.getenv("CLIENTFLOW_CALENDAR_WAKE_REBOOT_DELAY_SECONDS", "15")))
WAKE_REBOOT_COOLDOWN_SECONDS = max(0.0, float(os.getenv("CLIENTFLOW_CALENDAR_WAKE_REBOOT_COOLDOWN_SECONDS", "300")))
SCHEDULER_STATE_PATH = STATE_DIR / "scheduler-state.json"
CALENDAR_REBOOT_SOCKET = os.getenv("CLIENTFLOW_CALENDAR_REBOOT_SOCKET", "/run/clientflow/calendar-reboot.sock")
SCHEMA_VERSION = 1
BOOT_ID_PATH = Path("/proc/sys/kernel/random/boot_id")
PROC_STAT_PATH = Path("/proc/stat")
QUALIFICATION_RUNTIME_PATH = Path(os.getenv("CLIENTFLOW_DISPLAY_STATUS_FILE", "/var/lib/clientflow/display-runtime/runtime-status.json"))
QUALIFICATION_BOUNDARY_SECONDS = 180
QUALIFICATION_SLEEP_KEYS = frozenset({"schema_version", "client_id", "credential_id", "revision",
    "boot_id", "boundary_at", "started_at", "power_at", "runtime_at"})
QUALIFICATION_CYCLE_KEYS = frozenset({"schema_version", "sleep", "wake_boundary_at", "requested_at", "accepted_at"})


def _boot_evidence() -> tuple[str | None, float | None]:
    """Read Linux boot identity/time; unknown evidence must never trigger a reboot."""
    try:
        boot_id = BOOT_ID_PATH.read_text(encoding="ascii").strip()
        boot_line = next(line for line in PROC_STAT_PATH.read_text(encoding="ascii").splitlines()
                         if line.startswith("btime "))
        boot_epoch = float(boot_line.split()[1])
        if boot_id and 0 < boot_epoch <= time.time():
            return boot_id, boot_epoch
    except (OSError, ValueError, IndexError, StopIteration):
        pass
    return None, None


def _local_day(epoch: float) -> str:
    return datetime.fromtimestamp(epoch).astimezone().date().isoformat()


def _calendar_reboot_required(state: dict[str, Any], *, now_epoch: float, boot_epoch: float | None) -> bool:
    """One reboot at most per local day, and never after any boot today."""
    if boot_epoch is None or boot_epoch <= 0 or boot_epoch > now_epoch:
        return False
    today = _local_day(now_epoch)
    if _local_day(boot_epoch) == today:
        return False
    if state.get("last_wake_reboot_day") == today:
        return False
    previous = float(state.get("last_wake_reboot_at") or 0)
    if 0 < previous <= now_epoch and now_epoch - previous < WAKE_REBOOT_COOLDOWN_SECONDS:
        return False
    return not (0 < previous <= now_epoch and _local_day(previous) == today)


class CalendarPlanError(RuntimeError):
    pass


def _canonical_revision(seasons: dict[str, Any]) -> str:
    encoded = json.dumps(
        seasons,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _parse_hhmm(value: Any) -> tuple[int, int]:
    raw = str(value or "").strip()
    parts = raw.split(":")
    if len(parts) != 2 or not all(part.isdigit() for part in parts):
        raise CalendarPlanError("Kalendertid skal være HH:MM")
    hour, minute = int(parts[0]), int(parts[1])
    if not 0 <= hour <= 23 or not 0 <= minute <= 59:
        raise CalendarPlanError("Kalendertid er uden for gyldigt interval")
    return hour, minute


def _normalize_entry(value: Any) -> dict[str, str]:
    if not isinstance(value, dict):
        raise CalendarPlanError("Kalenderdag skal være et objekt")
    status = str(value.get("status") or "").strip().lower()
    if status == "off":
        return {"status": "off"}
    if status != "on":
        raise CalendarPlanError("Kalenderdagens status skal være on eller off")
    on_time = str(value.get("onTime") or "").strip()
    off_time = str(value.get("offTime") or "").strip()
    on_parts = _parse_hhmm(on_time)
    off_parts = _parse_hhmm(off_time)
    if on_parts > off_parts:
        raise CalendarPlanError("Tænd-tid skal være før sluk-tid")
    return {"status": "on", "onTime": on_time, "offTime": off_time}


def _validate_plan(payload: dict[str, Any], *, client_id: int) -> dict[str, Any]:
    if int(payload.get("schema_version") or 0) != SCHEMA_VERSION:
        raise CalendarPlanError("Calendar schema_version understøttes ikke")
    if int(payload.get("client_id") or 0) != client_id:
        raise CalendarPlanError("Calendar payload er bundet til en anden klient")
    seasons_raw = payload.get("seasons")
    if not isinstance(seasons_raw, dict) or not seasons_raw:
        raise CalendarPlanError("Calendar payload mangler sæsoner")
    seasons: dict[str, dict[str, dict[str, str]]] = {}
    for season, days_raw in seasons_raw.items():
        if not isinstance(season, str) or not isinstance(days_raw, dict):
            raise CalendarPlanError("Calendar sæsonformat er ugyldigt")
        days: dict[str, dict[str, str]] = {}
        for raw_date, entry in days_raw.items():
            date_key = str(raw_date)[:10]
            try:
                datetime.strptime(date_key, "%Y-%m-%d")
            except ValueError as exc:
                raise CalendarPlanError("Calendar indeholder ugyldig dato") from exc
            days[date_key] = _normalize_entry(entry)
        seasons[season] = days
    revision = str(payload.get("revision") or "").strip().lower()
    if not revision or revision != _canonical_revision(seasons):
        raise CalendarPlanError("Calendar revision matcher ikke payload")
    return {
        "schema_version": SCHEMA_VERSION,
        "client_id": client_id,
        "revision": revision,
        "seasons": seasons,
    }


def _read_cache(*, client_id: int) -> dict[str, Any] | None:
    try:
        raw = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        return None
    if not isinstance(raw, dict):
        return None
    try:
        return _validate_plan(raw, client_id=client_id)
    except (CalendarPlanError, TypeError, ValueError):
        return None


def _fetch_plan(transport: DomainTransport) -> dict[str, Any]:
    """Backward-compatible unconditional Calendar fetch."""
    client_id = transport.credential.client_id
    payload = transport.json_request(
        "GET",
        f"/api/display-agent/clients/{client_id}/calendar",
    )
    plan = _validate_plan(payload, client_id=client_id)
    atomic_write_json(CACHE_PATH, plan, mode=0o600)
    return plan


def _fetch_plan_conditional(
    transport: DomainTransport,
    *,
    current_plan: dict[str, Any] | None,
    etag: str | None,
) -> tuple[dict[str, Any], str | None, bool]:
    """Fetch Calendar bytes only when the backend validator changed.

    A 304 keeps the already validated local plan and avoids reading/transferring
    CalendarMarking.markings from PostgreSQL.  After restart ``etag`` is empty,
    so the first request remains a normal full snapshot and re-establishes the
    validator without weakening the offline cache contract.
    """
    client_id = transport.credential.client_id
    headers = {"If-None-Match": etag} if etag else None
    response = transport.request(
        "GET",
        f"/api/display-agent/clients/{client_id}/calendar",
        headers=headers,
        expected=(200, 304),
    )
    response_etag = str(response.headers.get("etag") or "").strip() or etag
    if response.status_code == 304:
        if current_plan is None:
            raise CalendarPlanError("Backend returnerede 304 uden en lokal Calendar cache")
        return current_plan, response_etag, False

    try:
        payload = response.json()
    except (ValueError, json.JSONDecodeError) as exc:
        raise TransportError("Backend returnerede ugyldig Calendar JSON", retryable=False) from exc
    plan = _validate_plan(payload, client_id=client_id)
    atomic_write_json(CACHE_PATH, plan, mode=0o600)
    return plan, response_etag, True




def _wait_for_calendar_wake(
    transport: DomainTransport,
    *,
    generation: int,
    timeout_seconds: float,
) -> tuple[int, bool]:
    """Wait on the DB-free Display wake channel for calendar/config invalidation.

    The same wake generation is shared with durable Display commands. A false
    positive only causes a conditional ETag Calendar fetch; correctness remains
    anchored in the existing HTTP snapshot and periodic reconciliation.
    """
    timeout = max(1, min(30, int(round(timeout_seconds))))
    client_id = transport.credential.client_id
    payload = transport.json_request(
        "GET",
        f"/api/display-agent/clients/{client_id}/commands/wait?after={int(generation)}&timeout_seconds={timeout}",
        timeout=float(timeout + 5),
    )
    next_generation = max(int(generation), int(payload.get("generation") or 0))
    return next_generation, next_generation > int(generation)

def _entry_for_today(plan: dict[str, Any], now: datetime) -> dict[str, str]:
    today = now.date().isoformat()
    for days in plan.get("seasons", {}).values():
        if today in days:
            return dict(days[today])
    raise CalendarPlanError(f"Calendar cache mangler dato {today}")


def _desired_state(plan: dict[str, Any], now: datetime) -> str:
    entry = _entry_for_today(plan, now)
    if entry.get("status") == "off":
        return "off"
    on_hour, on_minute = _parse_hhmm(entry.get("onTime"))
    off_hour, off_minute = _parse_hhmm(entry.get("offTime"))
    start = now.replace(hour=on_hour, minute=on_minute, second=0, microsecond=0)
    end = now.replace(hour=off_hour, minute=off_minute, second=0, microsecond=0)
    return "on" if start <= now < end else "off"




def _calendar_boundary_since(plan: dict[str, Any], since: datetime, now: datetime) -> bool:
    """Return true when an ON/OFF wall-clock boundary occurred after ``since``.

    This makes a manual Display override survive a Calendar service restart but
    never longer than the next actual schedule boundary in the current boot.
    """
    if since >= now:
        return False
    day = since.date()
    end_day = now.date()
    while day <= end_day:
        date_key = day.isoformat()
        entry: dict[str, str] | None = None
        for days in plan.get("seasons", {}).values():
            if date_key in days:
                entry = dict(days[date_key])
                break
        if entry and entry.get("status") == "on":
            on_hour, on_minute = _parse_hhmm(entry.get("onTime"))
            off_hour, off_minute = _parse_hhmm(entry.get("offTime"))
            if (on_hour, on_minute) < (off_hour, off_minute):
                for hour, minute in ((on_hour, on_minute), (off_hour, off_minute)):
                    boundary = datetime(
                        day.year,
                        day.month,
                        day.day,
                        hour,
                        minute,
                        tzinfo=now.tzinfo,
                    )
                    if since < boundary <= now:
                        return True
        day += timedelta(days=1)
    return False


def _qualification_stamp(value):
    return type(value) in (int, float) and math.isfinite(value) and 0 < value < 253402300799


def _qualification_uuid(value):
    try:
        return isinstance(value, str) and str(UUID(value)) == value
    except (ValueError, TypeError, AttributeError):
        return False


def _qualification_sleep_record(value):
    if (not isinstance(value, dict) or set(value) != QUALIFICATION_SLEEP_KEYS
            or type(value["schema_version"]) is not int or value["schema_version"] != 1
            or type(value["client_id"]) is not int or value["client_id"] <= 0
            or not _qualification_uuid(value["credential_id"])
            or not _qualification_uuid(value["boot_id"])
            or not isinstance(value["revision"], str) or not re.fullmatch(r"[a-f0-9]{64}", value["revision"])
            or not all(_qualification_stamp(value[k]) for k in ("boundary_at", "started_at", "power_at", "runtime_at"))
            or not 0 <= value["started_at"]-value["boundary_at"] <= QUALIFICATION_BOUNDARY_SECONDS
            or not value["started_at"] <= value["power_at"] <= value["runtime_at"] <= value["started_at"]+120):
        return None
    return dict(value)


def _qualification_cycle_record(value):
    if (not isinstance(value, dict) or set(value) != QUALIFICATION_CYCLE_KEYS
            or type(value["schema_version"]) is not int or value["schema_version"] != 1
            or not all(_qualification_stamp(value[k]) for k in ("wake_boundary_at", "requested_at", "accepted_at"))):
        return None
    sleep = _qualification_sleep_record(value["sleep"])
    if (sleep is None or not sleep["runtime_at"] < value["wake_boundary_at"] <= value["requested_at"]
            or not 0 <= value["requested_at"]-value["wake_boundary_at"] <= QUALIFICATION_BOUNDARY_SECONDS
            or not 0 <= value["accepted_at"]-value["requested_at"] <= 120):
        return None
    return {**value, "sleep": sleep}


def _qualification_boundary(plan, now_epoch, desired):
    # Qualification observes only an actual wall-clock boundary in the
    # already-authorized plan, not an edit, startup enforcement or manual action.
    try:
        now = datetime.fromtimestamp(now_epoch).astimezone()
        entry = _entry_for_today(plan, now)
        if entry.get("status") != "on":
            return None
        start = _parse_hhmm(entry.get("onTime"))
        end = _parse_hhmm(entry.get("offTime"))
        if start >= end:
            return None
        hour, minute = start if desired == "on" else end
        boundary = now.replace(hour=hour, minute=minute, second=0, microsecond=0).timestamp()
        if 0 <= now_epoch-boundary <= QUALIFICATION_BOUNDARY_SECONDS and _desired_state(plan, now) == desired:
            return boundary
    except (CalendarPlanError, ValueError, TypeError, OSError, OverflowError):
        pass
    return None


def _qualification_sleep_stamps():
    # The existing power broker and Display runtime must independently agree
    # on completed sleep. No raw runtime payload or kiosk URL is retained.
    try:
        with POWER_STATE_PATH.open("rb") as stream:
            power = json.loads(stream.read(65536))
        with QUALIFICATION_RUNTIME_PATH.open("rb") as stream:
            runtime = json.loads(stream.read(65536))
        if (not isinstance(power, dict) or not isinstance(runtime, dict)
                or type(power.get("schema_version")) is not int or power["schema_version"] != 1
                or type(runtime.get("schema_version")) is not int or runtime["schema_version"] != 1
                or power.get("state") != "off" or runtime.get("display_power") != "off"
                or runtime.get("state") != "stopped" or runtime.get("step") != "display_sleep_complete"
                or runtime.get("browser_requested") is not False
                or runtime["browser_pid"] is not None or runtime.get("browser_fullscreen") != "unknown"
                or runtime["browser_fullscreen_updated_at"] is not None
                or runtime["browser_document"] is not None):
            return None
        p, r = power.get("updated_at"), runtime.get("updated_at")
        if all(_qualification_stamp(v) for v in (p, r)) and p <= r <= time.time()+1:
            return p, r
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return None


def _capture_qualification_sleep(context, now_epoch):
    if context is None:
        return None
    plan, credential_id = context
    boundary = _qualification_boundary(plan, now_epoch, "off")
    stamps = _qualification_sleep_stamps()
    boot_id, _ = _boot_evidence()
    if boundary is None or stamps is None or calendar_manual_override_created_at() is not None:
        return None
    return _qualification_sleep_record({"schema_version": 1, "client_id": plan["client_id"],
        "credential_id": credential_id, "revision": plan["revision"], "boot_id": boot_id,
        "boundary_at": boundary, "started_at": now_epoch, "power_at": stamps[0], "runtime_at": stamps[1]})


def _prepare_qualification_wake(context, state, now_epoch, boot_id):
    sleep = _qualification_sleep_record(state.get("qualification_sleep"))
    # Consume the pending sleep at the next wake, never reuse it on a later
    # reboot. Persisted accepted evidence is separate.
    state["qualification_sleep"] = None
    if context is None or sleep is None:
        return None
    plan, credential_id = context
    boundary = _qualification_boundary(plan, now_epoch, "on")
    with display_control_lock():
        stamps = _qualification_sleep_stamps()
        overridden = calendar_manual_override_created_at() is not None
    if (boundary is None or overridden or stamps is None or stamps[0] != sleep["power_at"]
            or sleep["runtime_at"] > stamps[1] or sleep["runtime_at"] >= boundary
            or sleep["boot_id"] != boot_id or sleep["client_id"] != plan["client_id"]
            or sleep["credential_id"] != credential_id or sleep["revision"] != plan["revision"]):
        return None
    return {"schema_version": 1, "sleep": sleep, "wake_boundary_at": boundary, "requested_at": now_epoch}


def _load_scheduler_state() -> dict[str, Any]:
    try:
        value = json.loads(SCHEDULER_STATE_PATH.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        value = {}
    if not isinstance(value, dict):
        value = {}
    last = str(value.get("last_schedule_state") or "").strip().lower()
    if last not in {"on", "off"}:
        last = None
    try:
        last_reboot = float(value.get("last_wake_reboot_at") or 0.0)
    except (TypeError, ValueError):
        last_reboot = 0.0
    return {
        "schema_version": 1,
        "last_schedule_state": last,
        "last_schedule_applied_at": value.get("last_schedule_applied_at"),
        "last_wake_reboot_at": max(0.0, last_reboot),
        "last_wake_reboot_day": str(value.get("last_wake_reboot_day") or "")[:10],
        "last_wake_reboot_boot_id": str(value.get("last_wake_reboot_boot_id") or "")[:128],
        "last_wake_reboot_error": str(value.get("last_wake_reboot_error") or "")[:100],
        "post_reboot_ready_boot_id": str(value.get("post_reboot_ready_boot_id") or "")[:128],
        "qualification_sleep": _qualification_sleep_record(value.get("qualification_sleep")),
        "qualification_cycle": _qualification_cycle_record(value.get("qualification_cycle")),
    }


def _save_scheduler_state(state: dict[str, Any]) -> None:
    atomic_write_json(SCHEDULER_STATE_PATH, state, mode=0o600)


def _request_calendar_reboot() -> dict[str, Any]:
    if WAKE_REBOOT_DELAY_SECONDS:
        time.sleep(WAKE_REBOOT_DELAY_SECONDS)
    return call(CALENDAR_REBOOT_SOCKET, {"schema_version": 1, "action": "reboot"}, timeout=10.0)


def _apply_calendar_state(
    desired: str,
    *,
    state: dict[str, Any],
    now_epoch: float,
    initial: bool = False,
    startup_off_enforcement: bool = False,
    qualification_context=None,
) -> None:
    if desired == "off":
        # display_local_control owns the exact legacy sleep sequence:
        # stop browser -> 10 second countdown -> display off.
        with display_control_lock():
            set_display_power("off")
            if qualification_context is not None:
                try:
                    state["qualification_sleep"] = _capture_qualification_sleep(qualification_context, now_epoch)
                except (OSError, ValueError, TypeError, KeyError, RuntimeError):
                    # An unavailable proof must not change the completed power action.
                    state["qualification_sleep"] = None
        return
    if desired != "on":
        raise CalendarPlanError("Ukendt calendar desired state")
    if initial:
        # First known ON after activation/service initialization is a baseline,
        # not an OFF->ON calendar wake.  This avoids an approval-time reboot.
        return
    boot_id, boot_epoch = _boot_evidence()
    if not _calendar_reboot_required(state, now_epoch=now_epoch, boot_epoch=boot_epoch):
        if qualification_context is not None:
            state["qualification_sleep"] = None
        # A reboot already occurred today, or its evidence is unavailable.
        # Keep the display available rather than risking a reboot loop.
        with display_control_lock():
            set_display_power("on")
            runtime_action("start_browser", payload={"source": "calendar"})
        return
    # Persist the request before crossing the boot boundary. No browser or
    # physical display wake until the following boot has been observed.
    state["last_wake_reboot_at"] = now_epoch
    state["last_wake_reboot_day"] = _local_day(now_epoch)
    state["last_wake_reboot_boot_id"] = boot_id
    state["last_wake_reboot_error"] = ""
    try:
        wake = _prepare_qualification_wake(qualification_context, state, now_epoch, boot_id)
    except (OSError, ValueError, TypeError, KeyError, RuntimeError):
        wake = None
    if qualification_context is not None:
        state["qualification_cycle"] = None
    _save_scheduler_state(state)
    try:
        receipt = _request_calendar_reboot()
    except (RpcError, OSError, RuntimeError, ValueError):
        state["last_wake_reboot_error"] = "reboot_request_failed"
        _save_scheduler_state(state)
        # Never retry the same day's reboot after an ambiguous request.
        with display_control_lock():
            set_display_power("on")
            runtime_action("start_browser", payload={"source": "calendar"})
        raise
    if wake is not None and receipt == {"reboot_requested": True}:
        state["qualification_cycle"] = _qualification_cycle_record({**wake, "accepted_at": time.time()})
        if state["qualification_cycle"] is not None:
            try:
                _save_scheduler_state(state)
            except OSError:
                # The canonical reboot was already accepted. Never turn a
                # failed optional qualification receipt write into a retry or
                # physical wake on the outgoing boot.
                state["qualification_cycle"] = None



def _needs_post_reboot_reconciliation(
    scheduler: dict[str, Any], *, desired: str, previous: str | None,
    now_epoch: float, current_boot_id: str | None,
) -> bool:
    """Restore the browser once after a reboot accepted before state was saved."""
    if desired != "on" or previous != "on" or not current_boot_id:
        return False
    if scheduler.get("last_wake_reboot_day") != _local_day(now_epoch):
        return False
    previous_boot = scheduler.get("last_wake_reboot_boot_id")
    return bool(previous_boot and current_boot_id != previous_boot and
                current_boot_id != scheduler.get("post_reboot_ready_boot_id"))


def _calendar_preview(plan: dict[str, Any], now: datetime | None = None) -> dict[str, Any]:
    current = (now or datetime.now().astimezone()).date()
    rows: list[dict[str, str]] = []
    for offset in range(7):
        day = current + timedelta(days=offset)
        key = day.isoformat()
        entry = None
        for days in plan.get("seasons", {}).values():
            if key in days:
                entry = dict(days[key])
                break
        if not entry:
            rows.append({"date": key, "status": "missing"})
        elif entry.get("status") == "off":
            rows.append({"date": key, "status": "off"})
        else:
            rows.append({
                "date": key,
                "status": "on",
                "onTime": str(entry.get("onTime") or "")[:5],
                "offTime": str(entry.get("offTime") or "")[:5],
            })
    return {"schema_version": 1, "days": rows}


def _publish_calendar_preview(plan: dict[str, Any], logger) -> None:
    try:
        runtime_action("set_calendar_preview", payload=_calendar_preview(plan))
    except (RpcError, OSError, RuntimeError, ValueError):
        logger.warning("calendar_preview_publish_failed", extra={"event": "local_gui"})


def _timezone_label(now: datetime) -> str:
    zone = now.astimezone().tzinfo
    return str(zone) if zone is not None else "unknown"


def _write_status(
    *,
    state: str,
    plan: dict[str, Any] | None,
    desired: str | None,
    last_fetch_at: float | None,
    last_transition_at: float | None,
    error: str | None,
    manual_override: bool = False,
) -> None:
    now = datetime.now().astimezone()
    scheduler = _load_scheduler_state()
    try:
        scheduled_today = _entry_for_today(plan, now).get("status") == "on" if plan else None
    except CalendarPlanError:
        scheduled_today = None
    cycle = _qualification_cycle_record(scheduler.get("qualification_cycle"))
    boot_id, boot_at = _boot_evidence() if cycle is not None else (None, None)
    daily_reboot = {
        "schema_version": 1,
        "day": now.date().isoformat(),
        "scheduled_today": scheduled_today,
        "request_day": scheduler.get("last_wake_reboot_day"),
        "requested_at": scheduler.get("last_wake_reboot_at"),
        "request_boot_id": scheduler.get("last_wake_reboot_boot_id"),
        "error": scheduler.get("last_wake_reboot_error") or None,
    }
    atomic_write_json(
        STATUS_PATH,
        {
            "schema_version": 1,
            "state": state,
            "schedule_state": desired or "unknown",
            "calendar_revision": plan.get("revision") if plan else None,
            "local_timezone": _timezone_label(now),
            "last_fetch_at": last_fetch_at,
            "last_transition_at": last_transition_at,
            "updated_at": time.time(),
            "manual_override": bool(manual_override),
            "daily_reboot": daily_reboot,
            "qualification_cycle": cycle,
            "qualification_boot": {"boot_id": boot_id, "boot_at": boot_at} if cycle is not None else None,
            "error": (error or "")[:500] or None,
        },
        mode=0o600,
    )


def main() -> int:
    logger = configure_logging("clientflow.calendar")
    credential = DomainCredential.load(Domain.DISPLAY)
    transport = DomainTransport(credential)
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    plan = _read_cache(client_id=credential.client_id)
    if plan is not None:
        _publish_calendar_preview(plan, logger)
    scheduler = _load_scheduler_state()
    last_fetch_at: float | None = None
    last_transition_at: float | None = None
    calendar_etag: str | None = None
    next_fetch = 0.0
    fetch_attempt = 0
    service_started_mono = time.monotonic()
    startup_calendar_state_enforced = False
    wake_generation = 0

    while True:
        now_mono = time.monotonic()
        error: str | None = None
        try:
            if now_mono >= next_fetch:
                try:
                    plan, calendar_etag, changed = _fetch_plan_conditional(
                        transport,
                        current_plan=plan,
                        etag=calendar_etag,
                    )
                    if changed:
                        _publish_calendar_preview(plan, logger)
                    last_fetch_at = time.time()
                    fetch_attempt = 0
                    next_fetch = now_mono + POLL_SECONDS
                except (TransportError, CalendarPlanError, TypeError, ValueError) as exc:
                    error = f"calendar_fetch_failed: {exc}"
                    logger.warning("calendar_fetch_failed", extra={"event": "calendar_fetch_failed"})
                    next_fetch = now_mono + backoff_seconds(fetch_attempt)
                    fetch_attempt += 1

            if plan is None:
                _write_status(
                    state="degraded", plan=None, desired=None, last_fetch_at=last_fetch_at,
                    last_transition_at=last_transition_at, error=error or "Ingen gyldig cached calendar",
                )
                try:
                    wake_generation, woke = _wait_for_calendar_wake(
                        transport, generation=wake_generation, timeout_seconds=EVALUATE_SECONDS
                    )
                    if woke:
                        next_fetch = 0.0
                except TransportError:
                    time.sleep(EVALUATE_SECONDS)
                continue

            elapsed = time.monotonic() - service_started_mono
            if elapsed < BOOT_GRACE_SECONDS:
                _write_status(
                    state="boot_grace", plan=plan, desired=None, last_fetch_at=last_fetch_at,
                    last_transition_at=last_transition_at, error=error,
                )
                wait_seconds = min(EVALUATE_SECONDS, max(1.0, BOOT_GRACE_SECONDS - elapsed))
                try:
                    wake_generation, woke = _wait_for_calendar_wake(
                        transport, generation=wake_generation, timeout_seconds=wait_seconds
                    )
                    if woke:
                        next_fetch = 0.0
                except TransportError:
                    time.sleep(wait_seconds)
                continue

            now_local = datetime.now().astimezone()
            desired = _desired_state(plan, now_local)
            override_created_at = calendar_manual_override_created_at()
            manual_override = override_created_at is not None
            if manual_override:
                # A manual power/browser action invalidates pending/accepted
                # calendar proof, even when the next boundary clears the override.
                if scheduler.get("qualification_sleep") is not None or scheduler.get("qualification_cycle") is not None:
                    scheduler["qualification_sleep"] = None
                    scheduler["qualification_cycle"] = None
                    _save_scheduler_state(scheduler)
                override_local = datetime.fromtimestamp(override_created_at).astimezone()
                if _calendar_boundary_since(plan, override_local, now_local):
                    clear_calendar_manual_override()
                    manual_override = False

            last_schedule_state = scheduler.get("last_schedule_state")
            changed = False
            if not manual_override:
                # One-time startup OFF enforcement closes the legacy boot hole:
                # Chrome may have started during boot even when persisted state is OFF.
                if (
                    not startup_calendar_state_enforced
                    and desired == "off"
                    and last_schedule_state == "off"
                ):
                    _apply_calendar_state(
                        "off", state=scheduler, now_epoch=time.time(), startup_off_enforcement=True
                    )
                    startup_calendar_state_enforced = True
                    changed = True
                elif last_schedule_state not in {"on", "off"}:
                    _apply_calendar_state(desired, state=scheduler, now_epoch=time.time(), initial=True)
                    startup_calendar_state_enforced = True
                    changed = True
                elif (
                    not startup_calendar_state_enforced and
                    _needs_post_reboot_reconciliation(
                        scheduler, desired=desired, previous=last_schedule_state,
                        now_epoch=time.time(), current_boot_id=_boot_evidence()[0],
                    )
                ):
                    # The broker may have returned before systemd shut down,
                    # so 'on' can be persisted before the reboot. Reconcile
                    # the fresh boot exactly once, not on every service restart.
                    _apply_calendar_state("on", state=scheduler, now_epoch=time.time())
                    scheduler["post_reboot_ready_boot_id"] = _boot_evidence()[0]
                    startup_calendar_state_enforced = True
                    changed = True
                elif desired != last_schedule_state:
                    _apply_calendar_state(desired, state=scheduler, now_epoch=time.time(),
                        qualification_context=(plan, credential.credential_id))
                    startup_calendar_state_enforced = True
                    changed = True
                else:
                    startup_calendar_state_enforced = True

            if changed:
                scheduler["last_schedule_state"] = desired
                scheduler["last_schedule_applied_at"] = time.time()
                _save_scheduler_state(scheduler)
                last_transition_at = time.time()
                logger.info("calendar_transition_applied", extra={"event": desired})

            # A queued reboot may be rejected by systemd after the broker's
            # --no-block response. Recover the kiosk after a bounded timeout,
            # without issuing a second reboot for the same local day.
            attempt_at = float(scheduler.get("last_wake_reboot_at") or 0)
            requested_boot = scheduler.get("last_wake_reboot_boot_id")
            current_boot, _ = _boot_evidence()
            if (desired == "on" and not manual_override and
                    scheduler.get("last_wake_reboot_day") == _local_day(time.time()) and
                    requested_boot and current_boot == requested_boot and
                    attempt_at > 0 and time.time() - attempt_at >= 120 and
                    scheduler.get("last_wake_reboot_error") != "reboot_not_observed"):
                scheduler["last_wake_reboot_error"] = "reboot_not_observed"
                _save_scheduler_state(scheduler)
                with display_control_lock():
                    set_display_power("on")
                    runtime_action("start_browser", payload={"source": "calendar"})

            _write_status(
                state="running", plan=plan, desired=desired, last_fetch_at=last_fetch_at,
                last_transition_at=last_transition_at, error=error, manual_override=manual_override,
            )
            try:
                wake_generation, woke = _wait_for_calendar_wake(
                    transport, generation=wake_generation, timeout_seconds=EVALUATE_SECONDS
                )
                if woke:
                    next_fetch = 0.0
            except TransportError:
                time.sleep(EVALUATE_SECONDS)
        except (RpcError, OSError, RuntimeError, ValueError) as exc:
            error = f"calendar_transition_failed: {exc}"
            _write_status(
                state="degraded", plan=plan, desired=None, last_fetch_at=last_fetch_at,
                last_transition_at=last_transition_at, error=error,
            )
            logger.exception("calendar_transition_failed", extra={"event": "calendar"})
            time.sleep(EVALUATE_SECONDS)
        except KeyboardInterrupt:
            return 0

