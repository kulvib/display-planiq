"""Bounded fleet planning shared by the audit and order checks. No new polling."""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone

from .clientflow_managed_release_registry import require
from .clientflow_qualification_summary import MAX_REVIEW_CLIENTS

# Expiry is for a never-admitted request only. An owned slot or a recovery
# journal must never be freed by a timer.
QUEUE_WINDOW = timedelta(hours=24)
MAX_ACTIVE = 4
PERMANENT = 3


def utc(stamp):
    require(type(stamp) is datetime, "Missing server timestamp")
    return stamp.replace(tzinfo=timezone.utc) if stamp.tzinfo is None else stamp.astimezone(timezone.utc)


def expired(requested_at, now):
    age = utc(now) - utc(requested_at)
    require(age >= timedelta(0), "Future order timestamp")
    return age >= QUEUE_WINDOW


def preview_fleet(plan, clients, *, verified_sources, active, selected, now):
    """Inputs come from the server. Selection pins the original tenant and release.

    Returns the queue in deterministic order without creating a deployment.
    Independent client and singleton locks remain mandatory on admission.
    """
    require(
        0 < len(selected) <= MAX_REVIEW_CLIENTS
        and len(clients) <= MAX_REVIEW_CLIENTS
        and all(type(cid) is int and cid > 0 for cid in clients)
        and all(type(cid) is int and cid in clients for cid in selected)
        and set(verified_sources) <= set(plan.sources)
        and set(active) <= set(clients)
        and len(active) <= MAX_ACTIVE,
        "Ambiguous scope",
    )
    from .clientflow_distribution_seals import review_matrix

    preparation = review_matrix(plan)
    slots = MAX_ACTIVE - len(active)
    result = {}
    for cid in sorted(selected, key=lambda i: (utc(selected[i]["requested_at"]), i)):
        current = clients[cid]
        order = selected[cid]
        source = current["release_id"]
        org = current["organization_id"]
        if (
            (org is not None and (type(org) is not int or org <= 0))
            or type(org) is not type(order["organization_id"])
            or org != order["organization_id"]
        ):
            state = "organization_changed"
        elif cid in active:
            state = "in_progress"
        elif expired(order["requested_at"], now):
            state = "expired"
        elif current["evidence"] != "durable_installation" or type(current["online"]) is not bool:
            state = "unverified"
        elif source == plan.target_id:
            state = "already_current"
        elif source != order["release_id"] or source not in plan.sources:
            state = "source_changed"
        elif current["busy"] is not False:
            state = "conflict"
        elif preparation[source]:
            state = preparation[source]
        elif source not in verified_sources:
            state = "unverified_edge"
        elif current["online"] is False:
            state = "waiting_offline"
        elif slots:
            state = "revalidate"
            slots -= 1
        else:
            state = "waiting_capacity"
        result[cid] = state
    return {"clients": result, "counts": dict(Counter(result.values())), "deployment_authorized": False}


def retention(plan, *, active, previous, inventory, protected, complete):
    """Compute candidates only. Never prune ambiguous, unsigned or in-use local data."""
    known = {**plan.sources, plan.target_id: plan.target}
    pinned = {active, *protected}
    if previous is not None:
        pinned.add(previous)
    blockers = []
    if (
        complete is not True
        or active == previous
        or (previous is None and set(inventory) != {active})
        or not pinned <= inventory.keys()
        or any(
            rid not in known or known[rid]["bundle_sha256"] != digest for rid, digest in inventory.items()
        )
    ):
        blockers.append("incomplete_or_unknown_inventory")
    if len(pinned) > PERMANENT:
        blockers.append("protected_dependency_overflow")
    keep = set(inventory)
    if not blockers:
        keep = set(pinned)
        for rid in sorted(inventory, key=lambda k: known[k]["target_release_sequence"], reverse=True):
            if len(keep) == PERMANENT:
                break
            keep.add(rid)
    return {
        "keep": sorted(keep),
        "review_candidates": sorted(inventory.keys() - keep),
        "blockers": blockers,
        "deletion_authorized": False,
    }


def rollback_route(plan, target_id, *, verified_server, verified_local):
    """A missing or corrupt retained package must never fall back to local."""
    require(target_id in plan.sources, "Unknown rollback destination")
    source = "server" if target_id in plan.retained else "local"
    store = verified_server if source == "server" else verified_local
    expected = plan.sources[target_id]["bundle_sha256"]
    require(store.get(target_id) == expected, "Exact rollback bytes unavailable")
    return source


def order_window(session, deployment, *, now):
    """Called under both locks and only after credential and slot checks."""
    require(
        deployment.state == "authorized"
        and deployment.completed_at is None
        and type(deployment.requested_by_user_id) is int
        and deployment.requested_by_user_id > 0,
        "Queue expiry outside ordinary user scope",
    )
    if not expired(deployment.requested_at, now):
        return True
    from .clientflow_deployments import cancel_deployment

    cancel_deployment(
        session, deployment_id=deployment.id, reason="Den ubegyndte opdatering udløb efter 24 timer."
    )
    return False


def server_rotation(plan, required):
    """Preview the next slot under the current exact three-release contract."""
    from .clientflow_rollback_pair_policy import REVIEWED_SERVER_PAIRS

    snapshots = {**plan.sources, plan.target_id: plan.target}
    require(
        len(plan.retained) == PERMANENT
        and plan.target_id in plan.retained
        and plan.retained <= snapshots.keys()
        and set(required) <= plan.retained,
        "Incomplete server inventory",
    )
    ordered = sorted(plan.retained, key=lambda rid: snapshots[rid]["target_release_sequence"])
    require(ordered[-1] == plan.target_id, "Current target is not the newest retained release")
    hashes = {snapshots[rid]["bundle_sha256"]: rid for rid in ordered}
    dependencies = {
        hashes[dest] for active, dest in REVIEWED_SERVER_PAIRS if active in hashes and dest in hashes
    }
    pinned = {plan.target_id, *required, *dependencies}
    return dict(
        permanent_limit=PERMANENT,
        retained=ordered,
        protected=sorted(pinned),
        oldest_required=ordered[0] in pinned,
        rotation_authorized=False,
        deletion_authorized=False,
    )
