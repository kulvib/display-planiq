"""Read-only, selected-client projection for the machine browser.

Reuse the ordinary application projection functions and existing independent
comparators. Return only the explicitly allowed display fields, not another
client, a credential, raw runtime payload, kiosk URL, MAC or IP address.
No user is fabricated and no release/physical PASS is generated.
"""
import hashlib
import logging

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


def history_digest(history):
    from .clientflow_machine_browser_identity import canonical
    return hashlib.sha256(canonical(history)).hexdigest()


def observe_history(session, policy, epoch, scope, *, now):
    """Actual authenticated machine install, Server rollback/return, Local rollback/return."""
    from . import clientflow_managed_rollout as managed
    from . import clientflow_machine_install as machine
    from . import clientflow_machine_rollback as rollback
    from . import clientflow_managed_rollback_preparation as prep
    from . import clientflow_managed_rollback_closure as closure
    from .clientflow_rollback_archive_reference import load_reference
    from .models import Client
    from scripts.clientflow_qualification_reentry import observe_cycles

    cid = scope["client_id"]
    target, version = policy.target["target_release_id"], policy.target["target_version"]
    client = session.get(Client, cid)
    require(client is not None and client.id == cid and client.deleted_at is None
            and client.status == "approved" and isinstance(client.name, str)
            and 0 < len(client.name) <= 255)
    require(policy.enabled is False and scope["release_id"] == target
            and scope["source_commit"] == policy.target["source_commit"])
    current = machine.observe_existing_attempt(session, target_id=target, client_id=cid)
    require(current is not None and current["state"] == "already_attempted"
            and current["deployment_state"] == "succeeded" and current["deployment_id"] == epoch.id)
    rows = machine.installation_rows(session, target_id=target, client_id=cid)
    require(len(rows) == 3 and rows[-1].id == epoch.id and len({row.id for row in rows}) == 3)
    updates = []
    for index, row in enumerate(rows):
        binding = machine.bound_order(session, row)
        require(binding is not None and binding["authority"] ==
                (machine.AUTHORITY if index == 0 else machine.REINSTALL_AUTHORITY)
                and row.client_id == cid and row.requested_by_user_id is None
                and row.state == "succeeded" and row.target_release_id == target
                and row.target_version == version and row.observed_release_id == target
                and row.completed_at is not None
                and utc(row.requested_at) <= utc(row.completed_at) <= utc(now)
                and utc(row.state_updated_at) <= utc(now))
        updates.append({"id": row.id, "client_id": cid, "client_name": client.name,
                        "target_release_id": target, "target_version": version,
                        "state": row.state, "observed_release_id": row.observed_release_id,
                        "requested_at": utc(row.requested_at).isoformat(),
                        "completed_at": utc(row.completed_at).isoformat(),
                        "state_updated_at": utc(row.state_updated_at).isoformat()})

    archive = next((row for row in load_reference(managed.load_registry())["verified"]
                    if row["snapshot"] == policy.target), None)
    require(archive is not None)
    cycles = observe_cycles(session, cid, policy, archive)
    require(len(cycles) == 2 and {row["installation_source"] for row in cycles} == {"server", "local"})
    by_source = {row["installation_source"]: row for row in cycles}
    rollbacks = []
    for index, kind in enumerate(("server", "local")):
        proof = by_source[kind]
        require(proof["original_deployment_id"] == rows[index].id
                and proof["reinstall_deployment_id"] == rows[index+1].id)
        operation, body = prep._get(session, cid, proof["rollback_operation_id"])
        doc = body["request"]
        require(rollback.is_machine(doc))
        rollback.validate_document(doc)
        marker = closure._closed_marker(session, operation, body)
        require(operation.id == proof["rollback_operation_id"]
                and operation.deployment_id == rows[index].id
                and doc["actor_user_id"] is None and doc["client_id"] == cid
                and doc["installation_source"] == kind and doc["source"]["target_release_id"] == target
                and marker is not None and utc(rows[index].completed_at) <= utc(marker.received_at)
                <= utc(rows[index+1].requested_at))
        restored = marker.payload["installation"]["snapshot"]["target_release_id"]
        require(restored == doc["target"]["target_release_id"])
        rollbacks.append({"operation_id": operation.id, "client_id": cid, "client_name": client.name,
                          "source_release_id": target, "target_release_id": restored,
                          "installation_source": kind, "state": "succeeded",
                          "observed_release_id": restored,
                          "completed_at": utc(marker.received_at).isoformat()})
    return {"updates": updates, "rollbacks": rollbacks}


def release_surface_digest(release):
    # Exclude only the advancing version-report timestamp. All displayed
    # stable metadata and the complete selected machine history are bound.
    from .clientflow_machine_browser_identity import canonical
    stable = {key: value for key, value in release.items()
              if key not in {"surface_sha256", "client"}}
    stable["client"] = {key: value for key, value in release["client"].items()
                        if key != "version_reported_at"}
    return hashlib.sha256(canonical(stable)).hexdigest()


def observe_release_surface(session, policy, epoch, scope, *, now, projected=None):
    """Read the actual closed Releases surface and verified machine order chain.

    The machine sees the selected client's row and aggregate fleet counts,
    never another client's name, credentials or pending order payload.
    A nonempty or unknown active inventory cannot be projected as empty.
    """
    cid = scope["client_id"]
    release = reader(session)() if projected is None else projected
    require(compare_release(release, policy, client_id=cid,
        completed_at=epoch.completed_at, now=now) is not None)
    require(release["client_inventory_complete"] is True
            and release["active_deployments_complete"] is True
            and release["pending_rollbacks_complete"] is True
            and release["pending_recoveries_complete"] is True
            and release["recent_rollbacks_verified"] is True)
    for field in ("active_deployments", "pending_rollbacks", "pending_recoveries"):
        require(isinstance(release[field], list) and not release[field])
    # Match the ordinary activeRollbackHistory/validateRollbackQueue
    # empty-reservation contract. An empty reservation list alone cannot
    # establish a verified queue; unknown or contradictory status must not
    # be rendered as "Ingen aktive rollbacks".
    queue = release.get("rollback_queue")
    require(isinstance(queue, dict) and queue.get("complete") is True
            and queue.get("rollback_authorized") is False
            and type(queue.get("delivery_enabled")) is bool
            and type(queue.get("observed_at")) is int
            and 0 < queue["observed_at"] <= 9007199254740991
            and isinstance(queue.get("entries"), list) and not queue["entries"])
    inventory = release["available_clients"]
    require(isinstance(inventory, list) and 1 <= len(inventory) <= 1000
            and len({row["id"] for row in inventory}) == len(inventory))
    selected = [row for row in inventory if row["id"] == cid]
    require(len(selected) == 1 and isinstance(selected[0]["name"], str)
            and 0 < len(selected[0]["name"]) <= 255)
    row = selected[0]
    history = observe_history(session, policy, epoch, scope, now=now)
    require(all(item["client_name"] == row["name"] for item in history["updates"] + history["rollbacks"]))
    fleet = {"history": history, "history_sha256": history_digest(history),
             "stable_version": release["stable_version"], "revision": release["revision"],
             "fleet_count": len(inventory), "active_updates_count": len(release["active_deployments"]),
             "active_rollbacks_count": len(release["pending_rollbacks"]),
             "pending_recoveries_count": len(release["pending_recoveries"]),
             "client": {k: row[k] for k in ("id", "name", "reported_version", "version_reported_at")}}
    fleet = jsonable_encoder(fleet)
    fleet["surface_sha256"] = release_surface_digest(fleet)
    return fleet


def verified_control_projection(session, policy, bound, scope, *, now):
    cid = scope["client_id"]
    # A heartbeat after this repeatable-read snapshot is not the selected
    # status payload and cannot either renew or invalidate its evidence.
    # Ordinary operator hot reads retain their existing ephemeral semantics.
    client, presence, rows = load_client_with_presence_rows(
        session, cid, now=now, durable_only=True)
    require(client is not None and client.id == cid and client.deleted_at is None
            and client.status == "approved" and presence is not None)
    desired = session.get(DisplayDesiredConfiguration, cid)
    projected = _project_control_room_hot_read(session, client, presence, rows)
    control = compare_control(projected, presence, desired, client_id=cid,
        version=policy.target["target_version"], boot=bound["boot_id"])
    require(control is not None)
    # The caller selects the explicit public or private projection below.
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
    return jsonable_encoder(public), projected, desired, rows


def observe(session, policy, epoch, bound, scope, *, now):
    # Fixed content-free diagnostic phases for the browser read's generic
    # HTTP denial; never log projected values or credential/identity fields.
    phase="control_projection"
    try:
        public, _, _, _ = verified_control_projection(session, policy, bound, scope, now=now)
        phase="release_surface"
        fleet = observe_release_surface(session, policy, epoch, scope, now=now)
        phase="response_encoding"
        return jsonable_encoder({"control": public, "release": fleet})
    except (ValueError,RuntimeError,OSError,TypeError,KeyError,AttributeError):
        logging.getLogger("uvicorn.error").info("machine_browser_projection_pending phase=%s",phase)
        raise
