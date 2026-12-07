"""Observe the exact production Control Room hot-read projection.

Server-side support for functional qualification, never browser acceptance.
No synthetic principal, new API, writes, credentials or sensitive values in
the evidence. The caller owns the read-only, repeatable-read transaction.
"""
from service1.client_domain_models import DisplayDesiredConfiguration
from service1.client_presence import load_client_with_presence_rows
from service1.routers.clients import _project_control_room_hot_read
from scripts.clientflow_qualification_live_runtime import (
    evaluate_live_runtime, timestamp, utc,
)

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


def observe(session, client_id, policy, *, now, completed_at, boot):
    client,presence,rows=load_client_with_presence_rows(session,client_id,now=now)
    require(client is not None and client.id==client_id
            and client.deleted_at is None and client.status=="approved"
            and presence is not None)
    desired=session.get(DisplayDesiredConfiguration,client_id)
    live=evaluate_live_runtime(presence,policy,desired,now,completed_at)
    if any(row["state"]!="PASS" for row in live):
        return None
    require(live[0]["evidence"]["boot_id"]==boot)
    # This function is the same projection invoked after normal authorization
    # by GET /clients/{id}/chrome-status. No HTTP principal is fabricated.
    projected=_project_control_room_hot_read(session,client,presence,rows)
    return compare_projection(projected,presence,desired,client_id=client_id,
                              version=policy.target["target_version"],boot=boot)
