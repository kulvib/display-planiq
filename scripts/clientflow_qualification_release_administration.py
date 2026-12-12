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
        return _managed_standard_status(session, catalog)
    return read


def compare_projection(projected, policy, *, client_id, completed_at, now):
    if projected is None:
        return None
    require(type(client_id) is int and client_id > 0 and policy.enabled is False)
    require(projected["phase"] == "standard_baseline"
            and projected["managed_catalog"] is True
            and projected["closed_standard_transition_pending"] is False
            and projected["client_inventory_complete"] is True
            and projected["active_deployments_complete"] is True
            and all(projected[key] is False for key in ("cutover_enabled", "fleet_open",
                "authorization_active", "standard_order_review_available",
                "successor_pilot_review_available", "fresh_install_open", "rollback_available"))
            and projected["revision"] == policy.revision)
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
