"""Read-only, selected-client projection for the machine browser.

Reuse the ordinary application projection functions and existing independent
comparators. Return only the explicitly allowed display fields, not another
client, a credential, raw runtime payload, kiosk URL, MAC or IP address.
No user is fabricated and no release/physical PASS is generated.
"""
from fastapi.encoders import jsonable_encoder

from .client_domain_models import DisplayDesiredConfiguration
from .client_presence import load_client_with_presence_rows
from .routers.clients import _project_control_room_hot_read
from .clientflow_rd_qualification_binding import utc
from scripts.clientflow_qualification_control_room import (
    compare_projection as compare_control, SERVICES, _stamp,
)
from scripts.clientflow_qualification_release_administration import reader, compare_projection as compare_release


def require(ok):
    if not ok:
        raise ValueError("Verified machine browser projection unavailable")


def observe(session, policy, epoch, bound, scope, *, now):
    cid = scope["client_id"]
    client, presence, rows = load_client_with_presence_rows(session, cid, now=now)
    require(client is not None and client.id == cid and client.deleted_at is None
            and client.status == "approved" and presence is not None)
    desired = session.get(DisplayDesiredConfiguration, cid)
    projected = _project_control_room_hot_read(session, client, presence, rows)
    control = compare_control(projected, presence, desired, client_id=cid,
        version=policy.target["target_version"], boot=bound["boot_id"])
    release = reader(session)()
    verified = compare_release(release, policy, client_id=cid,
        completed_at=epoch.completed_at, now=now)
    require(control is not None and verified is not None)
    selected = [row for row in release["available_clients"] if row["id"] == cid]
    require(len(selected) == 1 and isinstance(selected[0]["name"], str)
            and 0 < len(selected[0]["name"]) <= 255)
    row = selected[0]
    # Do not expose the full fleet, raw release history or source credential.
    # A browser can verify the actual selected-client fleet row and inventory
    # labels; these restricted reads are not the complete operator UI.
    ubuntu = projected["ubuntu_update_inventory"]
    firmware = projected["firmware"]
    public = {"client_id": cid, "client_version": projected["client_version"],
              "ubuntu_version": projected["ubuntu_version"],
              "network_status": projected["network_status"],
              "network_has_connection": projected["network_has_connection"],
              "browser_fullscreen": projected["browser_fullscreen"],
              "system_timezone": projected["system_timezone"],
              "ntp_enabled": projected["ntp_enabled"],
              "ntp_synchronized": projected["ntp_synchronized"],
              "browser_refresh_interval_sec": projected["browser_refresh_interval_sec"],
              "presence": {"is_online": True, "system": {"is_online": True},
                           "status": {"reported_at": projected["presence"]["status"]["reported_at"],
                                      "status_reported_at": utc(presence.status.status_reported_at).isoformat()}},
              "diagnostics": {"uptime": projected["uptime"],
                              "updated_at": _stamp(projected["diagnostics_updated_at"]).isoformat(),
                              "client_time_utc": _stamp(projected["client_time_utc"]).isoformat(),
                              "services": {field: projected[field] for field in SERVICES}},
              "ubuntu_update_inventory": {k: ubuntu[k] for k in ("state", "error", "update_count")},
              "firmware": {k: firmware[k] for k in ("supported", "error", "stale", "update_count", "update_available")}}
    fleet = {"stable_version": release["stable_version"],
             "revision": release["revision"],
             "client": {k: row[k] for k in ("id", "name", "reported_version", "version_reported_at")}}
    return jsonable_encoder({"control": public, "release": fleet})
