"""Observe the exact production Control Room hot-read projection.

Server-side support for functional qualification, never browser acceptance.
No synthetic principal, new API, writes, credentials or sensitive values in
the evidence. The caller owns the read-only, repeatable-read transaction.
"""
import logging

from sqlmodel import select
from service1.client_domain_models import ClientCommand, DisplayDesiredConfiguration
from service1.client_presence import load_client_with_presence_rows
from service1.routers.clients import _project_control_room_hot_read
from scripts.clientflow_qualification_live_runtime import (
    CHECKS, evaluate_live_runtime, timestamp, utc,
)

logger = logging.getLogger(__name__)

ACTIVE_NETWORK_FIELDS = ("active_network_type", "active_network_interface", "active_network_ip")

SERVICES = {
    "service_clientflow_status": "clientflow-status-agent.service",
    "service_browser_guard_status": "clientflow-browser-guard.service",
    "service_remote_terminal_status": "clientflow-terminal-agent.service",
    "service_remote_desktop_status": "clientflow-remote-desktop-agent.service",
}


def require(condition):
    if not condition:
        raise ValueError("Control Room projection differs from authenticated runtime")


def _stamp(value):
    return timestamp(value) if isinstance(value,str) else utc(value)


def compare_projection(projected, presence, desired, *, client_id, version, boot):
    """Compare actual response values, not the mere availability of a route."""
    status=presence.status.status_payload
    system=presence.system.status_payload
    public=projected["presence"]
    require(type(projected["client_id"]) is int and projected["client_id"]==client_id
            and public["is_online"] is True)
    for name in ("status","display","system"):
        value=public[name]
        require(value["domain"]==name and value["is_online"] is True
                and value["boot_id"]==boot and value["agent_version"]==version)
    require(projected["client_version"]==version
            and isinstance(projected["ubuntu_version"],str)
            and projected["ubuntu_version"]==status["ubuntu_version"]
            and projected["ubuntu_version"].strip()
            and projected["browser_fullscreen"]=="fullscreen")
    uptime=int(float(status["uptime_seconds"]))
    require(uptime>=0 and projected["uptime"]==str(uptime))
    require(projected["network_status"]==status["network_status"]=="ok"
            and projected["network_has_connection"] is status["network_has_connection"] is True
            and projected["ntp_enabled"] is status["ntp_enabled"] is True
            and projected["ntp_synchronized"] is status["ntp_synchronized"] is True
            and projected["system_timezone"]==status["system_timezone"]
            and _stamp(projected["diagnostics_updated_at"])==timestamp(status["diagnostics_updated_at"])
            and _stamp(projected["client_time_utc"])==timestamp(status["client_time_utc"]))
    # These are the exact three private values rendered in the ordinary
    # Network panel. Never accept fallback Client-row data as fresh telemetry.
    # Only content-free outcomes leave this comparison.
    for field in ACTIVE_NETWORK_FIELDS:
        value = status.get(field)
        require(isinstance(value, str) and 0 < len(value) <= 255
                and bool(value.strip()) and projected.get(field) == value)
    require(all(projected[field]==status["services"][unit]=="active"
                for field,unit in SERVICES.items()))
    require(desired is not None and projected["kiosk_url"]==desired.kiosk_url
            and type(projected["browser_refresh_interval_sec"]) is int
            and projected["browser_refresh_interval_sec"]==desired.browser_refresh_interval_sec)
    ubuntu=projected["ubuntu_update_inventory"]
    firmware=projected["firmware"]
    u_count=system["ubuntu_update_inventory"]["update_count"]
    f_count=system["firmware"]["update_count"]
    require(ubuntu["state"]=="known" and ubuntu["error"] is None
            and type(ubuntu["update_count"]) is int and ubuntu["update_count"]==u_count
            and projected["ubuntu_updates_available"]==u_count
            and _stamp(ubuntu["checked_at"])==_stamp(system["ubuntu_update_inventory"]["checked_at"])
            and _stamp(ubuntu["index_checked_at"])==_stamp(system["ubuntu_update_inventory"]["index_checked_at"])
            and firmware["supported"] is True and firmware["stale"] is False
            and firmware["error"] is None and type(firmware["update_count"]) is int
            and firmware["update_count"]==f_count
            and firmware["update_available"] is (f_count>0)
            and _stamp(firmware["checked_at"])==_stamp(system["firmware"]["checked_at"]))
    # Only content-free outcomes and already-public counts. Never export URL,
    # hostname, network address, machine identifier, raw projection or status.
    return {"system_projection_verified":True,"network_projection_verified":True,
            "diagnostics_projection_verified":True,"configuration_projection_verified":True,
            "update_inventory_projection_verified":True,
            "ubuntu_update_count":u_count,"firmware_update_count":f_count,
            "browser_ui_verified":False,"realtime_browser_refresh_verified":False}


def compare_manual_power(rows, presence, *, client_id, completed_at, now):
    """Server-authenticated command completion support, not physical or UI PASS.

    The canonical shared command completion clears all claim fields,
    including claimed_at, but preserves attempt_count.
    Do not infer the command's original boot or credential from current
    presence. Never certify a calendar boundary from a manual action.
    """
    if len(rows) != 2:
        return None
    wake, sleep = rows
    for row, expected in ((sleep, "off"), (wake, "on")):
        if (row.client_id != client_id or row.domain != "display"
                or row.command_type != "set_display_power"
                or type(row.requested_by_user_id) is not int
                or row.requested_by_user_id <= 0
                or row.status != "succeeded"
                or not isinstance(row.payload, dict) or row.payload.get("state") != expected
                or not isinstance(row.result, dict) or row.result.get("state") != expected
                or row.completed_at is None or row.claimed_at is not None
                or row.claimed_by_credential_id is not None or row.claim_token_hash is not None
                or row.lease_expires_at is not None
                or type(row.attempt_count) is not int or type(row.max_attempts) is not int
                or not 1 <= row.attempt_count <= row.max_attempts <= 10
                or row.error_code is not None
                or not utc(completed_at) <= utc(row.requested_at)
                    <= utc(row.completed_at) <= min(utc(row.expires_at), utc(now))):
            return None
    if sleep.id == wake.id or utc(sleep.completed_at) > utc(wake.requested_at):
        return None
    display = presence.display.status_payload
    power, runtime = display.get("display_power"), display.get("runtime")
    if not isinstance(power, dict) or not isinstance(runtime, dict):
        return None
    if power.get("state") != "on" or runtime.get("display_power") != "on":
        return None
    stamp = power.get("updated_at")
    # Local power record is a separate observation; it must be from the
    # installation epoch and not older than the Wake request.
    if type(stamp) not in (int, float):
        return None
    from math import isfinite
    if not isfinite(stamp) or not utc(wake.requested_at).timestamp() <= stamp <= utc(now).timestamp():
        return None
    return {"manual_sleep_command_completed": True, "manual_wake_command_completed": True,
            "current_display_on_observed": True, "command_boot_binding_verified": False,
            "physical_panel_verified": False, "browser_ui_verified": False,
            "calendar_cycle_verified": False}


def observe_manual_power(session, client_id, presence, *, completed_at, now):
    # Read the newest two commands, including pending and failed ones. Never
    # search backwards for convenient successes or issue another power order.
    rows = session.exec(select(ClientCommand).where(
        ClientCommand.client_id == client_id, ClientCommand.domain == "display",
        ClientCommand.command_type == "set_display_power",
        ClientCommand.requested_at >= utc(completed_at).replace(tzinfo=None),
    ).order_by(ClientCommand.requested_at.desc(), ClientCommand.id.desc()).limit(2)).all()
    return compare_manual_power(rows, presence, client_id=client_id,
                                completed_at=completed_at, now=now)


def observe(session, client_id, policy, *, now, completed_at, boot):
    # The checkpoint's repeatable-read snapshot and observation clock are
    # fixed. A later process-local heartbeat carries no durable payload and
    # must neither invalidate nor refresh this authenticated observation.
    client,presence,rows=load_client_with_presence_rows(
        session,client_id,now=now,durable_only=True)
    require(client is not None and client.id==client_id
            and client.deleted_at is None and client.status=="approved"
            and presence is not None)
    desired=session.get(DisplayDesiredConfiguration,client_id)
    live=evaluate_live_runtime(presence,policy,desired,now,completed_at)
    for row in live:
        if row["state"] != "PASS":
            # Never log payloads, private network values or arbitrary
            # diagnostic text. Report only the first failing canonical gate.
            check, state = row.get("check"), row.get("state")
            check = check if type(check) is str and check in CHECKS else "unknown"
            state = state if type(state) is str and state in ("FAIL", "NOT_OBSERVED") else "unknown"
            target = logger if logger.isEnabledFor(logging.INFO) else logging.getLogger("uvicorn.error")
            target.info("control_room_live_prerequisite_pending check=%s state=%s", check, state)
            return None
    require(live[0]["evidence"]["boot_id"]==boot)
    # This function is the same projection invoked after normal authorization
    # by GET /clients/{id}/chrome-status. No HTTP principal is fabricated.
    projected=_project_control_room_hot_read(session,client,presence,rows)
    proof = compare_projection(projected,presence,desired,client_id=client_id,
                              version=policy.target["target_version"],boot=boot)
    manual = observe_manual_power(session, client_id, presence, completed_at=completed_at, now=now)
    if manual is not None:
        proof["manual_display_power_support"] = manual
    return proof
