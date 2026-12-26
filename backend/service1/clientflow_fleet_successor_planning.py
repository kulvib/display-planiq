"""Version-neutral, non-authorizing successor planning for the managed fleet.

Historical correction plans/receipts are immutable. This planner uses the
same registry, archive and retention validators for future closed reviews.
A successful isolated archive matrix is not physical activation evidence.
"""
from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy

from .clientflow_managed_release_registry import (
    validate_registry, validate_successor_registry, require, release_record,
    require_closed_managed_binding, closed_managed_catalog,
)
from .clientflow_retention_archive_reference import verified_rows
from .clientflow_rotation_planning import fingerprint
from .clientflow_retention_planning import plan_retention
from .clientflow_rotation_transaction import RESERVE

from .clientflow_closed_correction_planning import AUTHORITY_FLAGS

# Bound the complete read-only inventory independently of per-order admission.
# Keep this planner independent of SQLModel and live application imports.
from .clientflow_qualification_summary import MAX_REVIEW_CLIENTS

MODE = "review_only_closed_fleet_successor_v1"
MATRIX_PASS = (
    "historical_format_verified", "historical_runtime_prepared",
    "staging_transaction_verified", "isolated_activation_transaction_verified",
    "isolated_automatic_recovery_verified", "high_water_verified",
    "identity_fixture_preserved", "predecessor_preserved", "idempotency_verified",
    "unsigned_install_denied", "unsigned_stage_denied",
    "wrong_activation_authority_denied", "wrong_hash_denied",
)


def matrix_sources(current, target, pairs, security_policy):
    """Bind provisional routes to actual immutable source/candidate identities."""
    rows = {r["snapshot"]["target_release_id"]: r["snapshot"] for r in current["releases"]}
    require(isinstance(pairs, list) and 1 <= len(pairs) <= len(rows),
            "Missing exact preparation evidence")
    eligible = set()
    for pair in pairs:
        require(isinstance(pair, dict), "Invalid preparation row")
        rid = pair.get("source_release_id")
        require(isinstance(rid, str) and rid in rows and rid not in eligible,
                "Unknown or duplicate preparation source")
        snap = rows[rid]
        require(rid not in current.get("archived_qualification_ids", [])
                and rid not in security_policy["revoked_release_ids"]
                and snap["target_release_sequence"] >= security_policy["minimum_safe_release_sequence"]
                and snap["target_release_sequence"] < target["target_release_sequence"]
                and pair.get("source_bundle_sha256") == snap["bundle_sha256"]
                and pair.get("source_commit") == snap["source_commit"]
                and pair.get("candidate_id") == target["target_release_id"]
                and pair.get("candidate_sha256") == target["release_candidate_sha256"]
                and pair.get("status") == "PASS"
                and pair.get("activation_verified") is False
                and pair.get("direct_forward_certified") is False
                and all(pair.get(k) is True for k in MATRIX_PASS),
                "Preparation source/candidate evidence differs")
        eligible.add(rid)
    return sorted(eligible, key=lambda rid: rows[rid]["target_release_sequence"])


def compile_closed_successor(current, *, catalog, control, candidate, archive_rows,
                             database, verified_render, survey, security_policy,
                             available_bytes, preparation_pairs):
    """Plan a closed successor for the complete observed fleet, never execute.

    Supports both an unpromoted predecessor and a promoted closed standard.
    Known installed versions need exact preparation evidence, not a version
    range. Offline status is recorded, not silently equated to an online
    installation. Missing authenticated evidence blocks destructive rotation.
    """
    validate_registry(current)
    active = current["active"]
    stable = require_closed_managed_binding(current, catalog, control)
    stable_id = stable["target_release_id"]
    require(active["enabled"] is False, "Successor requires closed authority")
    from .clientflow_qualification_planning import qualification_pending
    require(not qualification_pending(current), "Outstanding historical qualification")
    old = current["retained_release_ids"]
    require(len(old) == 3 and stable_id in old
            and isinstance(verified_render, Mapping) and set(verified_render) == set(old)
            and all(verified_render[rid] == release_record(current, rid)["snapshot"] for rid in old),
            "Exact three retained archives required")
    require(isinstance(database, dict) and database.get("database_snapshot_complete") is True
            and database.get("blockers") == []
            and database.get("stable_release_id") == stable_id
            and database.get("control_revision") == control["revision"]
            and sorted(database.get("retained_contract", [])) == sorted(old),
            "Closed database scope differs")
    clients = database.get("clients")
    require(isinstance(clients, Mapping) and len(clients) <= MAX_REVIEW_CLIENTS
            and all(type(cid) is int and cid > 0 and isinstance(row, dict)
                    and row.get("evidence") == "durable_installation"
                    and type(row.get("online")) is bool
                    and isinstance(row.get("release_id"), str)
                    for cid, row in clients.items()), "Incomplete durable fleet inventory")
    installed = {cid: row["release_id"] for cid, row in clients.items()}
    require(isinstance(survey, Mapping) and survey.get("installed") == installed
            and survey.get("trusted_collection_required") is True
            and survey.get("rotation_authorized") is False
            and survey.get("deletion_authorized") is False,
            "Incomplete authenticated fleet inventory")
    floors = survey.get("installed_high_water")
    require(isinstance(floors, Mapping) and set(floors) == set(installed),
            "Incomplete authenticated high-water")
    require(isinstance(candidate, dict) and set(candidate) == {"snapshot", "release", "approval"},
            "Invalid successor record")
    target = candidate["snapshot"]
    rid = target["target_release_id"]
    require(rid not in {r["snapshot"]["target_release_id"] for r in current["releases"]}
            and type(target["target_release_sequence"]) is int
            and target["target_release_sequence"] > max(
                r["snapshot"]["target_release_sequence"] for r in current["releases"]),
            "Successor must be a new higher immutable identity")
    require(type(available_bytes) is int and available_bytes >= target["bundle_size"] + RESERVE,
            "Insufficient staging capacity; no pre-pruning")
    require(isinstance(security_policy, dict)
            and type(security_policy.get("minimum_safe_release_sequence")) is int
            and security_policy["minimum_safe_release_sequence"] > 0
            and isinstance(security_policy.get("revoked_release_ids"), list),
            "Invalid security policy")
    require(target["target_release_sequence"] >= security_policy["minimum_safe_release_sequence"]
            and rid not in security_policy["revoked_release_ids"], "Successor revoked")
    sources = matrix_sources(current, target, preparation_pairs, security_policy)
    require(stable_id in sources and set(installed.values()) <= set(sources),
            "Fleet source lacks exact preparation evidence")
    for cid, installed_id in installed.items():
        sequence = release_record(current, installed_id)["snapshot"]["target_release_sequence"]
        require(type(floors[cid]) is int and sequence <= floors[cid] < target["target_release_sequence"],
                "Client high-water blocks successor")
    dependencies = database.get("required_artifacts")
    require(isinstance(dependencies, list) and stable_id in dependencies
            and all(isinstance(item, str) and item in old for item in dependencies),
            "Unknown active artifact dependency")
    from .clientflow_distribution_route import protected_bridges
    protected = protected_bridges(current) | set(dependencies) | {stable_id, active["target_release_id"], rid}
    require(len(protected) <= 3, "Protected packages exceed server retention")
    def safe_old(item):
        snap = release_record(current, item)["snapshot"]
        return (item not in security_policy["revoked_release_ids"]
                and item not in current.get("archived_qualification_ids", [])
                and snap["target_release_sequence"] >= security_policy["minimum_safe_release_sequence"])
    require(all(safe_old(item) for item in protected - {rid}), "Protected package is unsafe")
    keep = set(protected)
    for item in sorted(old, key=lambda item: release_record(current, item)["snapshot"][
            "target_release_sequence"], reverse=True):
        if len(keep) == 3:
            break
        if safe_old(item):
            keep.add(item)
    require(len(keep) == 3 and len(set(old) - keep) == 1, "Exact successor rotation unavailable")
    draft = deepcopy(current)
    draft["releases"].append(deepcopy(candidate))
    revision = control["revision"] + 1
    edges = [{"source_release_id": item, "target_release_id": rid, "revision": revision}
             for item in sources]
    draft["transitions"].extend(edges)
    draft["active"] = {"source_release_id": stable_id, "target_release_id": rid,
                       "revision": revision, "enabled": False}
    draft["retained_release_ids"] = sorted(keep, key=lambda item:
        release_record(draft, item)["snapshot"]["target_release_sequence"])
    validate_successor_registry(current, draft)
    require(closed_managed_catalog(draft, stable_id) == catalog,
            "Successor may not change closed standard")
    next_control = {**control, "revision": revision}
    require_closed_managed_binding(draft, catalog, next_control)
    archive = verified_rows(draft, archive_rows)
    final = {item: release_record(draft, item)["snapshot"] for item in draft["retained_release_ids"]}
    retention = plan_retention(draft, installed=installed, verified_render=final,
        verified_archive={item: row["snapshot"] for item, row in archive.items()},
        required_artifacts=dependencies, security_policy=security_policy,
        inventory_complete=True, installed_high_water=floors,
        closed_successor_inventory=draft["retained_release_ids"])
    require(not retention["blockers"]
            and retention["proposed_render_ids"] == draft["retained_release_ids"],
            "Projected retention dependencies block successor")
    # Keep permanent archive evidence; never propose GitHub deletion as part
    # of a server store rotation. Final store is a projection, not live proof.
    retention["archive_removal_candidates"] = []
    retention["proposed_archive_ids"] = sorted(archive, key=lambda item:
        release_record(draft, item)["snapshot"]["target_release_sequence"])
    return {"mode": MODE, "old_registry_fingerprint": fingerprint(current),
            "draft_registry_fingerprint": fingerprint(draft), "registry_draft": draft,
            "catalog_unchanged": deepcopy(catalog), "current_control": deepcopy(control),
            "proposed_control": next_control, "incoming": deepcopy(target),
            "outgoing": next(iter(set(old) - keep)), "before": list(old),
            "after": list(draft["retained_release_ids"]),
            "archive_reference_draft": list(archive.values()),
            "archive_preserve_ids": sorted(archive), "projected_retention": retention,
            "projected_retention_only": True, "provisional_closed_edges": edges,
            "fleet_count": len(clients), "online_client_ids": sorted(
                cid for cid, row in clients.items() if row["online"]),
            "offline_client_ids": sorted(cid for cid, row in clients.items() if not row["online"]),
            "required_staging_bytes": target["bundle_size"] + RESERVE,
            "observed_available_bytes": available_bytes,
            "ordinary_certified_sources": [], "direct_forward_certified": False,
            "actual_client_rollback_verified": False, **dict.fromkeys(AUTHORITY_FLAGS, False)}


def classify_fleet_binding(review, registry_fingerprint, control):
    """Recognize the three exact closed states; no implicit control mutation."""
    require(review.get("mode") == MODE
            and all(review.get(k) is False for k in AUTHORITY_FLAGS)
            and review.get("projected_retention_only") is True,
            "Expected non-authorizing fleet review")
    old, new = review["old_registry_fingerprint"], review["draft_registry_fingerprint"]
    prior, next_ = review["current_control"], review["proposed_control"]
    flags = ("cutover_enabled", "fleet_open", "fresh_install_open")
    require(old != new and isinstance(control, dict)
            and type(control.get("revision")) is int
            and type(prior.get("revision")) is int
            and next_ == {**prior, "revision": prior["revision"] + 1}
            and all(control.get(k) is False and prior.get(k) is False for k in flags),
            "Unknown or open fleet control")
    if registry_fingerprint == old and control == prior:
        state = "original_closed"
    elif registry_fingerprint == new and control == prior:
        state = "new_registry_control_rebind_pending"
    elif registry_fingerprint == new and control == next_:
        state = "new_registry_closed"
    else:
        raise ValueError("Unrecognized closed fleet binding")
    return {"state": state, "execution_authorized": False, "rebind_authorized": False,
            "ordinary_distribution_authorized": False}


def validate_live_fleet_dependencies(current, review, *, database, survey,
                                     verified_archive, security_policy, available_bytes):
    """Revalidate current fleet under caller-owned locks, not the staged survey.

    The caller must collect a fresh authenticated complete survey and rehash
    the current/next server archives. This checks the observed dependency
    contract; it does not hold those locks or confer execution permission.
    Client IDs and even installed versions may change since review provided
    every current source has a prepared direct edge and a valid high-water.
    """
    validate_registry(current)
    draft = review["registry_draft"]
    validate_successor_registry(current, draft)
    require(review.get("mode") == MODE and all(review.get(k) is False for k in AUTHORITY_FLAGS)
            and fingerprint(current) == review["old_registry_fingerprint"]
            and fingerprint(draft) == review["draft_registry_fingerprint"]
            and review.get("projected_retention_only") is True,
            "Fleet review binding differs")
    prior = review["current_control"]
    stable = prior["stable_release_id"]
    require_closed_managed_binding(current, review["catalog_unchanged"], prior)
    require_closed_managed_binding(draft, review["catalog_unchanged"], review["proposed_control"])
    before, after = set(current["retained_release_ids"]), set(draft["retained_release_ids"])
    from .clientflow_distribution_route import protected_bridges
    require(protected_bridges(current) <= before & after, "Required preparation bridge removed")
    require(isinstance(database, Mapping) and database.get("database_snapshot_complete") is True
            and database.get("blockers") == []
            and database.get("stable_release_id") == stable
            and type(database.get("control_revision")) is int
            and database["control_revision"] == prior["revision"]
            and sorted(database.get("retained_contract", [])) == sorted(before),
            "Locked fleet dependency baseline differs")
    clients = database.get("clients")
    require(isinstance(clients, Mapping) and len(clients) <= MAX_REVIEW_CLIENTS
            and all(type(cid) is int and cid > 0 and isinstance(row, dict)
                    and row.get("evidence") == "durable_installation"
                    and type(row.get("online")) is bool
                    and isinstance(row.get("release_id"), str)
                    for cid, row in clients.items()), "Incomplete durable fleet inventory")
    installed = {cid: row["release_id"] for cid, row in clients.items()}
    require(isinstance(survey, Mapping) and survey.get("installed") == installed
            and survey.get("trusted_collection_required") is True
            and survey.get("rotation_authorized") is False
            and survey.get("deletion_authorized") is False,
            "Incomplete authenticated fleet inventory")
    floors = survey.get("installed_high_water")
    require(isinstance(floors, Mapping) and set(floors) == set(installed),
            "Incomplete authenticated high-water")
    target = review["incoming"]
    require(target == release_record(draft, draft["active"]["target_release_id"])["snapshot"],
            "Fleet incoming identity differs")
    require(draft["transitions"] == current["transitions"] + review["provisional_closed_edges"]
            and all(edge["target_release_id"] == target["target_release_id"]
                    and edge["revision"] == draft["active"]["revision"]
                    for edge in review["provisional_closed_edges"]),
            "Fleet prepared edge scope differs")
    sources = {edge["source_release_id"] for edge in review["provisional_closed_edges"]}
    require(stable in sources and set(installed.values()) <= sources,
            "Fleet source lacks prepared direct edge")
    for cid, source in installed.items():
        sequence = release_record(current, source)["snapshot"]["target_release_sequence"]
        require(type(floors[cid]) is int and sequence <= floors[cid] < target["target_release_sequence"],
                "Client high-water blocks successor")
    dependencies = database.get("required_artifacts")
    require(isinstance(dependencies, list) and stable in dependencies
            and all(isinstance(item, str) and item in before & after for item in dependencies),
            "Protected artifact dependency changed")
    require(type(available_bytes) is int and available_bytes >= target["bundle_size"] + RESERVE,
            "Insufficient staging capacity; no pre-pruning")
    require(isinstance(security_policy, dict)
            and type(security_policy.get("minimum_safe_release_sequence")) is int
            and security_policy["minimum_safe_release_sequence"] > 0
            and isinstance(security_policy.get("revoked_release_ids"), list),
            "Invalid security policy")
    archive = verified_rows(draft, review["archive_reference_draft"])
    require(isinstance(verified_archive, Mapping) and set(verified_archive) == before | after
            and all(snapshot == archive[rid]["snapshot"] for rid, snapshot in verified_archive.items()),
            "Fresh independent archive scope differs")
    # Only independently rehashed bytes count as final-store destinations.
    # Older archive references remain immutable and are never deleted here.
    final = {rid: verified_archive[rid] for rid in after}
    retention = plan_retention(draft, installed=installed, verified_render=final,
        verified_archive={rid: row["snapshot"] for rid, row in archive.items()},
        required_artifacts=dependencies, security_policy=security_policy,
        inventory_complete=True, installed_high_water=floors,
        closed_successor_inventory=draft["retained_release_ids"])
    require(not retention["blockers"]
            and all(route["path"] == [installed[cid], target["target_release_id"]]
                    for cid, route in retention["client_paths"].items()),
            "Locked fleet retention dependencies block successor")
    return {"fleet_count": len(installed), "installation_inventory_sha256": fingerprint(installed),
            "high_water_inventory_sha256": fingerprint(floors),
            "retained_ids": review["after"], "fresh_dependencies_verified": True,
            "rotation_authorized": False, "deletion_authorized": False,
            "deployment_authorized": False}
