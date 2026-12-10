"""Display command agent. It has no System or other-domain control path."""
from __future__ import annotations

import json
import os
import logging
import math
import time
from pathlib import Path
from typing import Any

from .command_agent import CommandContext, CommandRejected, QueueAgent
from .display_countdown_bridge import CountdownStatusBridge, _countdown_token
from .config import DomainCredential
from .constants import Domain
from .display_local_control import (
    POWER_STATE_PATH,
    RUNTIME_SOCKET,
    display_control_lock,
    record_calendar_manual_override,
    runtime_action,
    set_display_power,
)
from .net import DomainTransport
from .status import report_status
from .unix_rpc import RpcError, call

STATUS_PATH = Path(os.getenv("CLIENTFLOW_DISPLAY_STATUS_FILE", "/var/lib/clientflow/display-runtime/runtime-status.json"))
RESOLUTION_STATUS_PATH = STATUS_PATH.with_name("display-resolution.json")
CALENDAR_STATUS_PATH = Path(os.getenv("CLIENTFLOW_CALENDAR_STATUS_FILE", "/var/lib/clientflow/calendar/status.json"))
KIOSK_LOCKDOWN_SOCKET = os.getenv("CLIENTFLOW_KIOSK_LOCKDOWN_SOCKET", "/run/clientflow/kiosk-lockdown.sock")


def _handle(context: CommandContext) -> dict[str, Any]:
    try:
        with display_control_lock():
            if context.command_type == "set_display_power":
                state = str(context.payload.get("state") or "")
                if state not in {"on", "off"}:
                    raise CommandRejected("invalid_display_power", "state skal være on eller off")
                result = set_display_power(state)
                record_calendar_manual_override(context.command_type)
                return result
            if context.command_type == "set_kiosk_lockdown":
                enabled = context.payload.get("enabled")
                if not isinstance(enabled, bool):
                    raise CommandRejected("invalid_kiosk_lockdown", "enabled skal være boolean")
                return call(KIOSK_LOCKDOWN_SOCKET, {"schema_version": 1, "action": "set_kiosk_lockdown", "enabled": enabled}, timeout=90)
            if context.command_type in {"apply_configuration", "start_browser", "stop_browser", "reset_browser", "detect_resolution", "apply_resolution"}:
                result = runtime_action(
                    context.command_type,
                    payload=(
                        context.payload
                        if context.command_type in {"apply_configuration", "apply_resolution"}
                        else context.payload if context.command_type == "detect_resolution"
                        else {"source": "backend"}
                    ),
                )
                if context.command_type in {"start_browser", "stop_browser", "reset_browser"}:
                    record_calendar_manual_override(context.command_type)
                return result
    except RpcError as exc:
        raise CommandRejected("display_broker_error", str(exc), retryable=True) from exc
    raise CommandRejected("unsupported_display_command", "Displaykommandoen er ikke implementeret")


def _read_object(path: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def _lockdown_status() -> dict[str, Any]:
    try:
        return call(KIOSK_LOCKDOWN_SOCKET, {"schema_version": 1, "action": "status_kiosk_lockdown"}, timeout=5)
    except (OSError, RpcError) as exc:
        return {"schema_version": 1, "status": "unknown", "message": str(exc)[:300], "desired": None}


def _physical_geometry():
    """Only numeric current Mutter mode; never preferred modes or EDID data."""
    row = _read_object(RESOLUTION_STATUS_PATH)
    if (not isinstance(row, dict) or type(row.get("schema_version")) is not int
            or row["schema_version"] != 1 or row.get("action") != "detect"
            or row.get("ok") is not True or row.get("error") is not None
            or type(row.get("connected_count")) is not int or row["connected_count"] != 1):
        return None
    outputs = row.get("outputs")
    if not isinstance(outputs, list) or len(outputs) != 1 or not isinstance(outputs[0], dict):
        return None
    output = outputs[0]
    width, height = output.get("current_width"), output.get("current_height")
    stamp = row.get("updated_at")
    if (output.get("connected") is not True or not output.get("output")
            or output["output"] != row.get("output")
            or not all(type(v) is int and 16 <= v <= 8192 for v in (width, height))
            or width * height > 32*1024*1024
            or type(stamp) not in (int, float) or not math.isfinite(stamp)
            or not 0 < stamp < 253402300799):
        return None
    return {"schema_version": 1, "width": width, "height": height, "observed_at": stamp}


def _status() -> dict[str, Any]:
    return {
        "runtime": _read_object(STATUS_PATH),
        "physical_display_geometry": _physical_geometry(),
        "display_power": _read_object(POWER_STATE_PATH),
        "calendar": _read_object(CALENDAR_STATUS_PATH),
        "kiosk_lockdown": _lockdown_status(),
    }


class GeometryCheckpoint:
    """Refresh the read-only Mutter measurement, never change the display mode."""
    def __init__(self):
        self.last_attempt=None

    def refresh(self):
        now=time.monotonic()
        if self.last_attempt is not None and now-self.last_attempt<30:
            return
        runtime=_read_object(STATUS_PATH)
        if (not isinstance(runtime,dict) or runtime.get("state")!="running"
                or runtime.get("browser_requested") is not True or runtime.get("display_power")=="off"):
            return
        geometry=_physical_geometry()
        if geometry is not None and 0<=time.time()-geometry["observed_at"]<40:
            return
        self.last_attempt=now
        try:
            with display_control_lock(blocking=False):
                runtime=_read_object(STATUS_PATH)
                if (isinstance(runtime,dict) and runtime.get("state")=="running"
                        and runtime.get("browser_requested") is True
                        and runtime.get("display_power")!="off"):
                    call(RUNTIME_SOCKET,{"action":"detect_resolution"},timeout=8)
        except (OSError,RpcError):
            return

    def status(self):
        self.refresh()
        return _status()


def _send_countdown_transition(transport: DomainTransport, phase: str, token: str) -> None:
    """Send the current state only, never an obsolete countdown snapshot."""
    payload = _status()
    runtime = payload.get("runtime")
    if not isinstance(runtime, dict):
        return
    if phase == "started":
        if _countdown_token(runtime, now=time.time()) != token:
            return
    elif phase == "finished":
        if str(runtime.get("state") or "").lower() == "countdown":
            return
    else:
        return
    report_status(transport, observed_state="online", payload=payload)


def main() -> int:
    credential = DomainCredential.load(Domain.DISPLAY)
    transport = DomainTransport(credential)
    # Read-only local polling; network writes only on countdown boundaries.
    bridge = CountdownStatusBridge(
        STATUS_PATH,
        lambda phase, token: _send_countdown_transition(transport, phase, token),
        logger=logging.getLogger("clientflow.display.agent"),
    )
    bridge.start()
    try:
        QueueAgent(
            transport,
            _handle,
            status_payload=GeometryCheckpoint().status,
            report_status_after_command=True,
            piggyback_status_on_claim=True,
        ).run_forever()
    finally:
        bridge.close()
    return 0
