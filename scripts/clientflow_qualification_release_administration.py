"""Read-only support from the exact release administration server projection.

Not a browser session, receipt, human attestation or authorization. The
existing superadmin endpoint still owns authentication. No artificial
principal, HTTP request, new route, or persisted result. A lazy snapshot
is shared only inside the caller's single repeatable-read observation.
"""
from functools import lru_cache

from fastapi import HTTPException

from service1.clientflow_rd_qualification_binding import utc
from service1.routers.clientflow_release_administration import _managed_standard_status
from service1.clientflow_releases import load_catalog

DENIED = (HTTPException, ValueError, RuntimeError, OSError, TypeError, KeyError, AttributeError)


def require(ok):
    if not ok:
        raise ValueError("Release administration projection differs")


def reader(session):
    @lru_cache(maxsize=1)
    def read():
        catalog = load_catalog()
        if catalog.get("managed_closed_standard") is not True:
            return None
        projected = _managed_standard_status(session, catalog)
        if projected["stable_release_id"] == projected["managed_rollout"]["target_release_id"]:
            from service1 import clientflow_managed_rollout as managed
            from service1.clientflow_closed_selection import require_observed_control
            control = require_observed_control(session, managed.current_policy())
            require(control.stable_release_id == projected["stable_release_id"]
                    and control.revision == projected["revision"])
        return projected
    return read


def compare_projection(projected, policy, *, client_id, completed_at, now):
    if projected is None:
        return None
    require(type(client_id) is int and client_id > 0 and policy.enabled is False)
    # The control advances on closed promotion. The installed order and its
    # signed browser evidence remain on the original registry revision.
    promoted = projected["stable_release_id"] == policy.target["target_release_id"]
    if promoted:
        require(projected["stable_version"] == policy.target["target_version"])
    require(projected["phase"] == "standard_baseline"
            and projected["managed_catalog"] is True
            and projected["closed_standard_transition_pending"] is False
            and projected["client_inventory_complete"] is True
            and projected["active_deployments_complete"] is True
            and all(projected[key] is False for key in ("cutover_enabled", "fleet_open",
                "authorization_active", "standard_order_review_available",
                "successor_pilot_review_available", "fresh_install_open", "rollback_available"))
            and type(projected["revision"]) is int
            and projected["revision"] == policy.revision + (1 if promoted else 0))
    stable = projected["available_releases"]
    require(isinstance(stable, list) and len(stable) == 1
            and stable[0]["release_id"] == projected["stable_release_id"]
            and stable[0]["version"] == projected["stable_version"]
            and stable[0]["status"] == "stable"
            and stable[0]["deployment_authorized"] is False)
    rollout = projected["managed_rollout"]
    require(rollout["review_available"] is False and rollout["revision"] == policy.revision
            and rollout["target_release_id"] == policy.target["target_release_id"]
            and rollout["target_version"] == policy.target["target_version"])
    inventory = projected["available_clients"]
    require(isinstance(inventory, list) and len(inventory) <= 1000)
    matches = [row for row in inventory if row["id"] == client_id]
    if not matches:
        return None
    require(len(matches) == 1 and type(matches[0]["id"]) is int)
    row = matches[0]
    if row["reported_version"] is None or row["version_reported_at"] is None:
        return None
    require(row["reported_version"] == policy.target["target_version"])
    if utc(row["version_reported_at"]) < utc(completed_at):
        return None
    require(utc(row["version_reported_at"]) <= utc(now))
    if any(item["client_id"] == client_id for item in projected["active_deployments"]):
        return None
    return {"closed_release_projection_verified": True,
            "installed_version_projection_verified": True,
            "current_client_id": client_id, "revision": policy.revision,
            "target_release_id": policy.target["target_release_id"],
            "browser_ui_verified": False, "browser_order_receipt_verified": False,
            "deployment_authorized": False, "promotion_authorized": False}


def machine_browser_proof(receipt, projection, cycles, *, client_id, epoch, policy, boot, runtime_commit):
    """Separate proof of the actual shared read-only Releases presentation.

    Never convert machine orders into ordinary human order receipts. This
    consumer cannot grant execution authority. The current projection and
    both actual closed cycles remain independent prerequisites.
    """
    if not isinstance(receipt, dict) or not isinstance(projection, dict):
        return None
    if not (policy.enabled is False
            and receipt.get("client_id") == client_id
            and receipt.get("runtime_commit") == runtime_commit
            and receipt.get("deployment_id") == epoch.id
            and receipt.get("boot_id") == boot
            and receipt.get("release_id") == policy.target["target_release_id"]
            and receipt.get("source_commit") == policy.target["source_commit"]
            and receipt.get("revision") == policy.revision
            and projection.get("current_client_id") == client_id
            and projection.get("revision") == policy.revision
            and projection.get("target_release_id") == policy.target["target_release_id"]
            and all(projection.get(k) is True for k in (
                "closed_release_projection_verified", "installed_version_projection_verified"))
            and all(receipt.get(k) is True for k in (
                "isolated_browser_read_receipt_verified", "rendered_read_pair",
                "fleet_search_round_trip", "isolated_automatic_refresh_verified",
                "machine_order_history_rendered_verified", "machine_release_surface_rendered_verified"))
            and all(receipt.get(k) is False for k in (
                "browser_qualification", "physical_qualification",
                "promotion_authorized", "deployment_authorized"))
            and len(cycles) == 2 and {row["installation_source"] for row in cycles} == {"server","local"}):
        return None
    return {"projection": projection, "machine_browser": receipt,
            "human_order_receipt_used": False,
            "machine_order_history_verified": True,
            "shared_release_browser_surface_verified": True}
