"""Closed forward qualification planning; never grants deployment authority.

A temporary candidate is not an ordinary retained release. Registration of
its exact future edge preserves authenticated history without changing the
active edge, standard catalogue, or three-package runtime contract.
"""
from __future__ import annotations

from copy import deepcopy
from collections.abc import Mapping

from .clientflow_managed_release_registry import (
    validate_registry, release_record, require, transition_record,
)
from .clientflow_rotation_planning import fingerprint

QUALIFICATION_AUTHORITY = "managed_forward_qualification_v1"
QUALIFICATION_EVENT = "qualification_forward_authorized"


def qualification_order_payload(*, source, target, revision, client_id):
    require(type(client_id) is int and client_id > 0
            and type(revision) is int and revision > 0,
            "Invalid qualification identity")
    return {"authority": QUALIFICATION_AUTHORITY, "client_id": client_id,
            "source": dict(source), "target": dict(target),
            "policy_revision": revision, "purpose": "physical_failure_recovery"}


def propose_qualification(current, *, control, candidate, client_id,
                          database, verified_render, verified_archive,
                          security_policy, free_bytes, reserve_bytes):
    """Plan a fourth package, without publishing it or authorizing its use.

    Observations must later be repeated under real locks. In particular a
    database observation is not external inventory or physical fault proof.
    """
    validate_registry(current)
    active = current["active"]
    require(active["enabled"] is False, "Close ordinary rollout first")
    require(not qualification_pending(current), "Existing qualification must be reconciled first")
    require(len(current["retained_release_ids"]) == 3, "Exact three-package baseline required")
    source = release_record(current, active["target_release_id"])["snapshot"]
    stable = release_record(current, active["source_release_id"])["snapshot"]
    require(isinstance(control, Mapping) and type(control.get("revision")) is int
            and all(control.get(k) is False for k in ("cutover_enabled", "fleet_open", "fresh_install_open")),
            "Closed control required")
    binding = (control.get("stable_release_id"), control.get("stable_bundle_sha256"), control["revision"])
    require(binding in {
        (stable["target_release_id"], stable["bundle_sha256"], active["revision"]),
        (source["target_release_id"], source["bundle_sha256"], active["revision"] + 1),
    }, "Unexpected stable control")
    require(type(client_id) is int and client_id > 0, "Select one physical client")
    require(isinstance(database, Mapping) and database.get("database_snapshot_complete") is True
            and database.get("blockers") == []
            and database.get("stable_release_id") == binding[0]
            and database.get("control_revision") == binding[2]
            and sorted(database.get("retained_contract", [])) == sorted(current["retained_release_ids"]),
            "Incomplete or stale database observation")
    clients = database.get("clients")
    require(isinstance(clients, Mapping) and all(type(cid) is int and cid > 0
            and isinstance(row, Mapping) and row.get("release_id") is not None
            for cid, row in clients.items()), "Unclassified client inventory")
    observation = clients.get(client_id, {})
    require(observation.get("release_id") == source["target_release_id"]
            and observation.get("online") is True
            and observation.get("evidence") == "durable_installation",
            "Selected client has no verified recovery source")
    require(isinstance(candidate, dict) and set(candidate) == {"snapshot", "release", "approval"}
            and isinstance(candidate["snapshot"], dict), "Invalid candidate record")
    target = candidate["snapshot"]
    incoming = target.get("target_release_id")
    old_ids = {row["snapshot"]["target_release_id"] for row in current["releases"]}
    require(isinstance(incoming, str) and incoming not in old_ids
            and type(target.get("target_release_sequence")) is int
            and target["target_release_sequence"] >
                max(row["snapshot"]["target_release_sequence"] for row in current["releases"]),
            "Qualification must advance registered sequence")
    proposed = deepcopy(current)
    proposed["releases"].append(deepcopy(candidate))
    revision = active["revision"] + 1
    edge = {"source_release_id": source["target_release_id"],
            "target_release_id": incoming, "revision": revision}
    proposed["transitions"].append(edge)
    validate_registry(proposed)
    require(isinstance(verified_render, Mapping)
            and set(verified_render) == set(current["retained_release_ids"]),
            "Exact verified retained store required")
    require(isinstance(verified_archive, Mapping) and incoming in verified_archive,
            "Independently verified candidate archive required")
    for copies in (verified_render, verified_archive):
        for rid, snap in copies.items():
            require(snap == release_record(proposed, rid)["snapshot"], "Artifact observation mismatch")
    require(set(verified_render) <= set(verified_archive), "Retained archive copies missing")
    require(isinstance(security_policy, Mapping)
            and type(security_policy.get("minimum_safe_release_sequence")) is int
            and security_policy["minimum_safe_release_sequence"] > 0
            and isinstance(security_policy.get("revoked_release_ids"), list)
            and all(isinstance(rid, str) for rid in security_policy["revoked_release_ids"]),
            "Invalid security policy")
    for snap in (stable, source, target):
        require(snap["target_release_sequence"] >= security_policy["minimum_safe_release_sequence"]
                and snap["target_release_id"] not in security_policy["revoked_release_ids"],
                "Qualification conflicts with release security policy")
    require(type(free_bytes) is int and type(reserve_bytes) is int
            and reserve_bytes > 0 and free_bytes >= target["bundle_size"] + reserve_bytes,
            "Insufficient capacity for candidate without pruning")
    return {
        "mode": "review_only_qualification", "registry": proposed,
        "current_registry_fingerprint": fingerprint(current),
        "proposed_registry_fingerprint": fingerprint(proposed),
        "control_revision": binding[2], "qualification_revision": revision,
        "stable_release_id": binding[0], "client_id": client_id,
        "source": deepcopy(source), "target": deepcopy(target),
        "preserved_release_ids": list(current["retained_release_ids"]),
        "temporary_release_id": incoming, "required_free_bytes": target["bundle_size"] + reserve_bytes,
        "order_evidence": qualification_order_payload(source=source, target=target,
            revision=revision, client_id=client_id),
        "remaining_gates": ["exclusive_staging_and_capacity_recheck",
            "separate_reviewed_qualification_authority", "bounded_physical_fault_window",
            "authenticated_recovery_and_human_acceptance"],
        "registry_write_authorized": False, "publication_authorized": False,
        "deployment_authorized": False, "promotion_authorized": False,
        "rotation_authorized": False, "deletion_authorized": False,
    }


def registered_qualification(current):
    """Exactly one reviewed future edge; never infer a candidate from a version."""
    validate_registry(current)
    active = current["active"]
    require(active["enabled"] is False, "Ordinary order policy must be closed")
    edges = pending_qualification_edges(current)
    require(len(edges) == 1, "Exactly one reviewed qualification edge required")
    edge = edges[0]
    source = release_record(current, edge["source_release_id"])
    target = release_record(current, edge["target_release_id"])
    require(target["snapshot"]["target_release_sequence"] >
            max(release_record(current, rid)["snapshot"]["target_release_sequence"]
                for rid in current["retained_release_ids"]),
            "Qualification candidate must be newer than retained releases")
    return source, target, edge["revision"]


def pending_qualification_edges(current):
    """Reviewable future edges, excluding explicitly archived qualifications."""
    validate_registry(current)
    active = current["active"]
    excluded = set(current["retained_release_ids"]) | set(current.get("archived_qualification_ids", []))
    return [edge for edge in current["transitions"]
            if edge["source_release_id"] == active["target_release_id"]
            and edge["revision"] == active["revision"] + 1
            and edge["target_release_id"] not in excluded]


def qualification_pending(current):
    """A pre-registered future qualification is a separate backup/rotation hold."""
    return bool(pending_qualification_edges(current))


def registered_incoming_qualification(current):
    """Reuse the actual next ordinary package; never register a disposable one.

    A closed exact active edge is required. An outstanding outgoing exercise
    must be reconciled, not silently switched to the incoming mode.
    """
    validate_registry(current)
    active = current["active"]
    require(active["enabled"] is False, "Ordinary order policy must be closed")
    require(not qualification_pending(current), "Existing qualification must be reconciled first")
    source, target = transition_record(current, source=active["source_release_id"],
        target=active["target_release_id"], revision=active["revision"])
    return source, target, active["revision"]
