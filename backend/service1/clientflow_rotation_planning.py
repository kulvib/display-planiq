"""Reviewed two-registry rotation and crash reconciliation, without authority.

The current runtime contract and the future retained contract are different
objects. Never interpret a candidate plan as permission to remove active bytes.
"""
from __future__ import annotations

import hashlib
import json

from .clientflow_managed_release_registry import (
    validate_successor_registry, require, release_record,
)
from .clientflow_retention_planning import plan_retention


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True,
        separators=(",", ":")).encode()).hexdigest()


def plan_rotation(current, proposed, *, stable_release_id, control_revision,
                  installed, verified_render, verified_archive, verified_staged,
                  required_artifacts, security_policy, database_blockers,
                  unclassified_archive_tags, inventory_complete=True, installed_high_water=None,
                  qualification_recovery=None):
    validate_successor_registry(current, proposed)
    old = set(current["retained_release_ids"])
    new = set(proposed["retained_release_ids"])
    require(len(old) == len(new) == 3 and len(old - new) == len(new - old) == 1,
            "Rotation requires exactly one outgoing and one incoming release")
    outgoing, incoming = next(iter(old - new)), next(iter(new - old))
    require(stable_release_id == current["active"]["target_release_id"]
            == proposed["active"]["source_release_id"],
            "Previous target must be the reviewed stable successor")
    require(type(control_revision) is int
            and control_revision == current["active"]["revision"] + 1
            == proposed["active"]["revision"], "Unexpected stable control revision")
    require(incoming == proposed["active"]["target_release_id"],
            "Incoming release must be the reviewed target")
    require(stable_release_id in old & new, "Stable release must survive rotation")
    require(release_record(proposed, outgoing)["snapshot"]["target_release_sequence"] ==
            min(release_record(proposed, rid)["snapshot"]["target_release_sequence"] for rid in old),
            "Only the oldest retained release may leave")
    require(release_record(proposed, incoming)["snapshot"]["target_release_sequence"] >
            max(release_record(proposed, rid)["snapshot"]["target_release_sequence"] for rid in old),
            "Rotation must advance the sequence")

    def exact(observed):
        for rid, snap in observed.items():
            require(snap == release_record(proposed, rid)["snapshot"],
                    "Observation differs from reviewed release")
        return set(observed)

    require(exact(verified_render) == old, "Current active store must be exact")
    archive_ids = exact(verified_archive)
    stage_ids = exact(verified_staged)
    required = set(required_artifacts)
    # Plan the desired inventory as a hypothetical final state. A staged TAR
    # is not an active TAR; the two observations are explicitly distinct.
    final_observed = {rid: snap for rid, snap in verified_render.items() if rid in new}
    if incoming in stage_ids:
        final_observed[incoming] = verified_staged[incoming]
    retry = qualified_retry_targets(current, proposed, installed, installed_high_water,
                                    qualification_recovery)
    retention = plan_retention(proposed, installed=installed,
        verified_render=final_observed, verified_archive=verified_archive,
        required_artifacts=required, security_policy=security_policy,
        inventory_complete=inventory_complete, installed_high_water=installed_high_water,
        qualified_retry_targets=retry)
    blockers = list(database_blockers) + retention["blockers"]
    if current["active"]["enabled"]:
        blockers.append("current_policy_not_closed")
    if set(retention["proposed_render_ids"]) != new:
        blockers.append("proposed_registry_does_not_match_retention")
    if outgoing in required:
        blockers.append("outgoing_artifact_required")
    if incoming not in stage_ids:
        blockers.append("incoming_staging_unverified")
    if not old | new <= archive_ids:
        blockers.append("rotation_archive_copies_unverified")
    # Old bytes must survive both the transition and its recovery window.
    # Unknown historical GitHub releases are explicitly preserved.
    archive_preserve = old | new | set(retention["proposed_archive_ids"])
    archive_review = sorted(archive_ids - archive_preserve) if not blockers else []
    return {
        "mode": "review_only_rotation",
        "current_registry_fingerprint": fingerprint(current),
        "proposed_registry_fingerprint": fingerprint(proposed),
        "stable_release_id": stable_release_id,
        "control_revision": control_revision,
        "before": sorted(old), "after": sorted(new),
        "outgoing": outgoing, "incoming": incoming,
        "outgoing_snapshot": release_record(proposed, outgoing)["snapshot"],
        "incoming_snapshot": release_record(proposed, incoming)["snapshot"],
        "rotation_snapshots": {rid: release_record(proposed, rid)["snapshot"]
                               for rid in sorted(old | new)},
        "archive_preserve_ids": sorted(archive_preserve),
        "archive_review_only_ids": archive_review,
        "unclassified_archive_tags_preserved": sorted(set(unclassified_archive_tags)),
        "blockers": sorted(set(blockers)),
        "execution_gates_outstanding": [
            "exclusive_runtime_maintenance", "database_and_store_locks_held",
            "independent_restore_verified", "external_installation_inventory_verified",
            "fresh_archive_revalidation", "reviewed_registry_cutover",
        ],
        "rotation_authorized": False, "deletion_authorized": False,
        "deployment_authorized": False,
        **({"qualified_retry_targets": {str(cid): snap for cid, snap in retry.items()}} if retry else {}),
    }


def qualified_retry_targets(current, proposed, installed, high_water, proof):
    """Derive one exact equal-floor route from an outgoing recovery proof.

    A caller-provided proof is a planning input only. Startup re-proves it
    from the accepted recovery and latest authenticated deployment under lock.
    An incoming rollback, another candidate, another client or a higher floor
    never qualifies. Historical plans without a proof retain their exact shape.
    """
    if high_water is None or not isinstance(proof, dict) or proof.get("kind") != "outgoing_qualification_restore":
        return {}
    cid = proof.get("client_id")
    if type(cid) is not int or cid not in installed or cid not in high_water:
        return {}
    source_id = proposed["active"]["source_release_id"]
    target_id = proposed["active"]["target_release_id"]
    source = release_record(proposed, source_id)["snapshot"]
    target = release_record(proposed, target_id)["snapshot"]
    if (installed[cid] != source_id or high_water[cid] != target["target_release_sequence"]
            or source_id != current["active"]["target_release_id"]
            or current["active"]["enabled"] is not False
            or proof.get("restored_release_id") != source_id
            or proof.get("restored_bundle_sha256") != source["bundle_sha256"]
            or proof.get("failed_release_id") != target_id
            or proof.get("failed_bundle_sha256") != target["bundle_sha256"]
            or type(proof.get("policy_revision")) is not int
            or proof["policy_revision"] != proposed["active"]["revision"]
            or type(proof.get("deployment_id")) is not str
            or not proof["deployment_id"]):
        return {}
    # Only the already registered private candidate and immutable edge can
    # be promoted into an ordinary equal-floor retry.
    from .clientflow_qualification_planning import registered_qualification
    try:
        old_source, old_target, revision = registered_qualification(current)
    except ValueError:
        return {}
    if (old_source["snapshot"] != source or old_target["snapshot"] != target
            or revision != proof["policy_revision"]):
        return {}
    return {cid: target}


def reconcile_rotation(plan, *, active, staged, parked, registry_fingerprint):
    """Recognize only exact before/intermediate/after states; never mutate.

    The outgoing bytes remain in a verified private parking area until a
    separate later retention decision. Registry cutover is not inferred from
    filesystem names. An unknown state requires investigation, not rollback.
    """
    before, after = set(plan["before"]), set(plan["after"])
    outgoing, incoming = plan["outgoing"], plan["incoming"]
    require(before - after == {outgoing} and after - before == {incoming}
            and len(before) == len(after) == 3, "Invalid rotation plan")
    require(set(staged) <= {incoming} and set(parked) <= {outgoing},
            "Unexpected staged or parked identity")
    for copies, rid, snap in ((staged, incoming, plan["incoming_snapshot"]),
                              (parked, outgoing, plan["outgoing_snapshot"])):
        require(rid not in copies or copies[rid] == snap, "Recovery bytes differ")
    # All active bytes, including common releases, must have been verified by
    # the caller against the registry before passing the observed ID set.
    active = set(active)
    old_binding = registry_fingerprint == plan["current_registry_fingerprint"]
    new_binding = registry_fingerprint == plan["proposed_registry_fingerprint"]
    require(old_binding or new_binding, "Unknown runtime registry")
    state, next_review = "unrecognized", "manual_investigation"
    if active == before and old_binding:
        if outgoing in parked and incoming in staged:
            state, next_review = "outgoing_parked", "review_remove_active_link"
        elif not parked and incoming in staged:
            state, next_review = "ready", "review_park_outgoing"
        elif not parked and not staged:
            state, next_review = "not_staged", "review_stage_incoming"
    elif active == before & after and old_binding and outgoing in parked and incoming in staged:
        state, next_review = "active_slot_empty", "review_publish_or_restore_parked"
    elif active == after and outgoing in parked and incoming in staged:
        state, next_review = (("published_pending_registry", "review_registry_cutover")
                              if old_binding else ("registry_switched", "review_final_acceptance"))
    return {"state": state, "next_review": next_review,
            "preserve_parked_bytes": True, "execution_authorized": False}



def review_generalized_rotation(current,proposed,*,inventory_complete,installed_high_water,**observations):
    """General future-release planning; no fixed sequence or live mutations.

    Require explicit per-client high-water observations, including unknown
    observations (None). The historical startup transaction remains pinned.
    The returned plan is NOT authorization to rotate or delete files.
    """
    require(type(inventory_complete) is bool and installed_high_water is not None,
            "Explicit installation and high-water evidence required")
    plan=plan_rotation(current,proposed,inventory_complete=inventory_complete,
                       installed_high_water=installed_high_water,**observations)
    return {**plan,"mode":"review_only_generalized_rotation","inventory_complete":inventory_complete,
            "high_water_inventory_sha256":fingerprint(installed_high_water),
            "installation_inventory_sha256":fingerprint(observations["installed"])}
