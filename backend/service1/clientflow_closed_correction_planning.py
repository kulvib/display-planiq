"""Closed correction planning: preserve stable authority and immutable history.

A review-only draft deliberately cannot be consumed by the ordinary rotation
executor. A new control revision and distinct historical machine scope need
their own reviewed crash-safe execution binding. Never claim direct
compatibility from isolated preparation/activation or archive bytes.
"""
from __future__ import annotations

from copy import deepcopy
from collections.abc import Mapping

from .clientflow_managed_release_registry import (
    validate_registry, validate_successor_registry, require, release_record,
    require_closed_managed_binding, closed_managed_catalog,
)
from .clientflow_retention_archive_reference import verified_rows
from .clientflow_rotation_planning import fingerprint
from .clientflow_retention_planning import plan_retention
from .clientflow_rotation_transaction import RESERVE

MODE = "review_only_closed_correction_v1"
CONTROL_FLAGS = ("cutover_enabled", "fleet_open", "fresh_install_open")
AUTHORITY_FLAGS = ("registry_write_authorized", "control_write_authorized",
                   "rotation_authorized", "publication_authorized",
                   "deployment_authorized", "deletion_authorized",
                   "promotion_authorized", "ordinary_distribution_authorized")


def _control(snapshot, revision):
    return {"stable_release_id": snapshot["target_release_id"],
            "stable_bundle_sha256": snapshot["bundle_sha256"],
            "revision": revision, **dict.fromkeys(CONTROL_FLAGS, False)}


def compile_closed_correction(current, *, catalog, control, candidate, archive_rows,
                              database, verified_render, survey, security_policy,
                              available_bytes, designated_test_client):
    """Compile the exact corrective retained contract, never publish it.

    Inputs are reviewed observations, not proof that their locks are still
    held. The original source remains stable; the failed-to-qualify target
    remains installed/retained and becomes the exact engineering source.
    Only that physical test client may later receive a separately authorized
    engineering order. All draft edges are closed and provisional; a stable
    catalogue binding is not evidence that the stable source can update.
    """
    validate_registry(current)
    active = current["active"]
    stable_id, source_id = active["source_release_id"], active["target_release_id"]
    stable = release_record(current, stable_id)["snapshot"]
    source = release_record(current, source_id)["snapshot"]
    require(active["enabled"] is False
            and control == _control(stable, active["revision"])
            and type(control["revision"]) is int
            and all(control[k] is False for k in CONTROL_FLAGS)
            and require_closed_managed_binding(current, catalog, control) == stable,
            "Correction requires the original unpromoted closed standard")
    from .clientflow_qualification_planning import qualification_pending
    require(not qualification_pending(current), "Outstanding future qualification")
    old = current["retained_release_ids"]
    require(len(old) == 3 and stable_id in old and source_id in old,
            "Exact three retained packages required")
    require(type(designated_test_client) is int and designated_test_client > 0
            and database.get("database_snapshot_complete") is True
            and database.get("blockers") == []
            and database.get("stable_release_id") == stable_id
            and type(database.get("control_revision")) is int
            and database["control_revision"] == active["revision"]
            and sorted(database.get("retained_contract", [])) == sorted(old)
            and database.get("clients") == {designated_test_client: {
                "evidence": "durable_installation", "online": True, "release_id": source_id}},
            "Exact quiescent authenticated test-client database scope required")
    require(isinstance(survey, Mapping)
            and survey.get("installed") == {designated_test_client: source_id}
            and survey.get("installed_high_water") == {designated_test_client: source["target_release_sequence"]}
            and survey.get("trusted_collection_required") is True
            and survey.get("rotation_authorized") is False
            and survey.get("deletion_authorized") is False,
            "Authenticated source or high-water differs")
    require(isinstance(verified_render, Mapping) and set(verified_render) == set(old)
            and all(verified_render[rid] == release_record(current, rid)["snapshot"] for rid in old),
            "Exact retained store bytes required")
    require(isinstance(candidate, dict) and set(candidate) == {"snapshot", "release", "approval"},
            "Invalid candidate record")
    target = candidate["snapshot"]
    incoming = target["target_release_id"]
    require(incoming not in {row["snapshot"]["target_release_id"] for row in current["releases"]}
            and type(target["target_release_sequence"]) is int
            and target["target_release_sequence"] >
                max(row["snapshot"]["target_release_sequence"] for row in current["releases"]),
            "Corrected identity must be unused and advance the high-water")
    require(type(available_bytes) is int and available_bytes >= target["bundle_size"] + RESERVE,
            "Insufficient staging capacity; no pre-pruning")
    removable = set(old) - {stable_id, source_id}
    require(len(removable) == 1
            and isinstance(database.get("required_artifacts"), list)
            and set(database["required_artifacts"]) == {stable_id},
            "Protected artifact or unknown dependency blocks correction")
    outgoing = next(iter(removable))
    require(isinstance(security_policy, dict)
            and type(security_policy.get("minimum_safe_release_sequence")) is int
            and security_policy["minimum_safe_release_sequence"] > 0
            and isinstance(security_policy.get("revoked_release_ids"), list),
            "Invalid security policy")
    require(all(snap["target_release_sequence"] >= security_policy["minimum_safe_release_sequence"]
                and snap["target_release_id"] not in security_policy["revoked_release_ids"]
                and snap["target_release_id"] not in current.get("archived_qualification_ids", [])
                for snap in (stable, source, target)), "Correction conflicts with security policy")

    draft = deepcopy(current)
    draft["releases"].append(deepcopy(candidate))
    revision = active["revision"] + 1
    # The primary edge is needed for closed catalogue/control structure only.
    # It does NOT certify ordinary stable-source compatibility. The secondary
    # edge is a proposed closed engineering route from the installed source.
    edges = [{"source_release_id": rid, "target_release_id": incoming, "revision": revision}
             for rid in (stable_id, source_id)]
    draft["transitions"].extend(edges)
    draft["active"] = {**edges[0], "enabled": False}
    draft["retained_release_ids"] = sorted((set(old) - {outgoing}) | {incoming},
        key=lambda rid: release_record(draft, rid)["snapshot"]["target_release_sequence"])
    validate_successor_registry(current, draft)
    require(closed_managed_catalog(draft, stable_id) == catalog,
            "Correction cannot change the stable catalogue")
    new_control = _control(stable, revision)
    require_closed_managed_binding(draft, catalog, new_control)
    archive = verified_rows(draft, archive_rows)
    final = {rid: release_record(draft, rid)["snapshot"] for rid in draft["retained_release_ids"]}
    archive_snapshots = {rid: row["snapshot"] for rid, row in archive.items()}
    retention = plan_retention(draft, installed=survey["installed"], verified_render=final,
        verified_archive=archive_snapshots, required_artifacts=database["required_artifacts"],
        security_policy=security_policy, inventory_complete=True,
        installed_high_water=survey["installed_high_water"],
        closed_correction_source=source_id)
    require(not retention["blockers"]
            and retention["proposed_render_ids"] == draft["retained_release_ids"],
            "Projected retention dependencies block correction")
    return {"mode": MODE, "old_registry_fingerprint": fingerprint(current),
            "draft_registry_fingerprint": fingerprint(draft), "registry_draft": draft,
            "catalog_unchanged": deepcopy(catalog), "current_control": deepcopy(control),
            "proposed_control": new_control, "engineering_client_id": designated_test_client,
            "engineering_source": source, "incoming": target, "outgoing": outgoing,
            "before": list(old), "after": list(draft["retained_release_ids"]),
            "archive_reference_draft": [deepcopy(row) for row in archive.values()],
            "archive_preserve_ids": sorted(archive),
            "projected_retention": retention, "projected_retention_only": True,
            "required_staging_bytes": target["bundle_size"] + RESERVE,
            "observed_available_bytes": available_bytes,
            "provisional_closed_edges": edges, "ordinary_certified_sources": [],
            "direct_forward_certified": False, "actual_client_rollback_verified": False,
            "remaining_gates": [
                "distinct_history_compatible_machine_scope",
                "crash_safe_closed_control_revision_rebind",
                "fresh_authenticated_inventory_and_archive_under_execution_locks",
                "durable_rotation_and_recovery_receipt",
                "physical_install_rollback_reinstall_and_functional_evidence",
                "full_ordinary_compatibility_and_release_authority",
            ], **dict.fromkeys(AUTHORITY_FLAGS, False)}


def classify_binding(plan, registry_fingerprint, control):
    """Recognize only reviewed closed registry/control pairs, without authority.

    The registry cutover and revision rebind are distinct durable events.
    New registry with old closed control is an explicitly blocked intermediate.
    Old registry with new control is never silently treated as restored.
    """
    require(plan.get("mode") == MODE and all(plan.get(k) is False for k in AUTHORITY_FLAGS),
            "Expected non-authorizing correction plan")
    old, new = plan["old_registry_fingerprint"], plan["draft_registry_fingerprint"]
    require(old != new and isinstance(control, dict) and type(control.get("revision")) is int
            and all(control.get(k) is False for k in CONTROL_FLAGS),
            "Unknown or open correction control")
    if registry_fingerprint == old and control == plan["current_control"]:
        state = "original_closed"
    elif registry_fingerprint == new and control == plan["current_control"]:
        state = "new_registry_control_rebind_pending"
    elif registry_fingerprint == new and control == plan["proposed_control"]:
        state = "new_registry_closed"
    else:
        raise ValueError("Unrecognized closed correction binding")
    return {"state": state, "execution_authorized": False, "rebind_authorized": False,
            "ordinary_distribution_authorized": False}
