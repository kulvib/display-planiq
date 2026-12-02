"""Generate a closed successor proposal from explicit immutable approval inputs.

Neither version ranges nor a newer sequence certify a transition. A caller
must verify the real archive independently; this pure function never admits
an update or writes a registry, catalogue, database or release store.
"""
from __future__ import annotations

from copy import deepcopy

from .clientflow_managed_release_registry import (
    closed_managed_catalog, release_record, require, require_closed_managed_binding,
    validate_registry, validate_successor_registry,
)
from .clientflow_rotation_planning import fingerprint
from .clientflow_retention_planning import plan_retention


def propose_successor(current, *, catalog, control, candidate, certified_sources,
                      security_policy, verified_archive, archive_pending_qualification=None):
    validate_registry(current)
    active = current["active"]
    stable = active["target_release_id"]
    require(active["enabled"] is False, "Close current transition first")
    require(require_closed_managed_binding(current, catalog, control)["target_release_id"] == stable,
            "Current target must be promoted")
    require(len(current["retained_release_ids"]) == 3, "Exact three-package baseline required")
    require(isinstance(candidate, dict) and set(candidate) == {"snapshot", "release", "approval"},
            "Invalid candidate record")
    require(isinstance(candidate["snapshot"], dict), "Invalid candidate snapshot")
    incoming = candidate["snapshot"].get("target_release_id")
    old_ids = {row["snapshot"]["target_release_id"] for row in current["releases"]}
    require(isinstance(incoming, str), "Invalid candidate identity")
    archived = set(current.get("archived_qualification_ids", []))
    require(incoming not in archived, "Archived qualification cannot be reused")
    from .clientflow_qualification_planning import pending_qualification_edges
    pending = pending_qualification_edges(current)
    require(len(pending) <= 1, "Ambiguous pending qualification")
    pending_id = pending[0]["target_release_id"] if pending else None
    require(isinstance(verified_archive, dict), "Verified archive inventory required")
    if pending_id is not None and pending_id != incoming:
        require(archive_pending_qualification == pending_id
                and verified_archive.get(pending_id) == release_record(current, pending_id)["snapshot"],
                "Explicit archived qualification and verified bytes required")
        archived.add(pending_id)
    else:
        require(archive_pending_qualification is None, "Unexpected qualification disposition")
    preregistered = incoming in old_ids
    if preregistered:
        # A reviewed qualification may have appended this exact immutable
        # record and its future edge before standard promotion. No overwrite.
        require(release_record(current, incoming) == candidate
                and incoming not in current["retained_release_ids"]
                and {"source_release_id": stable, "target_release_id": incoming,
                     "revision": control["revision"]} in current["transitions"],
                "Candidate is not the exact preregistered successor")
    require(type(candidate["snapshot"].get("target_release_sequence")) is int
            and candidate["snapshot"]["target_release_sequence"] >
            max(row["snapshot"]["target_release_sequence"] for row in current["releases"]
                if row["snapshot"]["target_release_id"] != incoming),
            "Candidate must advance registered sequence")
    require(isinstance(certified_sources, (list, tuple))
            and all(isinstance(rid, str) and rid in old_ids for rid in certified_sources)
            and len(set(certified_sources)) == len(certified_sources)
            and stable in certified_sources
            and not set(certified_sources) & archived, "Explicit certified stable source required")
    proposed = deepcopy(current)
    if archived:
        proposed["archived_qualification_ids"] = sorted(archived)
    if not preregistered:
        proposed["releases"].append(deepcopy(candidate))
    revision = control["revision"]
    for rid in sorted(certified_sources):
        edge = {"source_release_id": rid, "target_release_id": incoming, "revision": revision}
        if edge not in proposed["transitions"]:
            proposed["transitions"].append(edge)
    proposed["active"] = {"source_release_id": stable, "target_release_id": incoming,
                          "revision": revision, "enabled": False}
    oldest = min(current["retained_release_ids"], key=lambda rid:
                 release_record(current, rid)["snapshot"]["target_release_sequence"])
    require(oldest != stable, "Stable package must survive")
    proposed["retained_release_ids"] = sorted(
        (set(current["retained_release_ids"]) - {oldest}) | {incoming},
        key=lambda rid: release_record(proposed, rid)["snapshot"]["target_release_sequence"])
    validate_successor_registry(current, proposed)
    from .clientflow_rollback_reentry import require_reentry
    reentry = require_reentry(proposed, security_policy=security_policy)
    require(isinstance(verified_archive, dict)
            and verified_archive.get(incoming) == candidate["snapshot"],
            "Candidate archive bytes not independently observed")
    # Validate all observed snapshots, eligibility and latest-three policy,
    # even here where external client and Render observations are unavailable.
    retention = plan_retention(proposed, installed={}, verified_render={},
        verified_archive=verified_archive, required_artifacts=[stable],
        security_policy=security_policy, inventory_complete=False)
    require(archived <= set(verified_archive)
            and set(retention["proposed_render_ids"]) == set(proposed["retained_release_ids"])
            and "target_not_safe" not in retention["blockers"],
            "Candidate conflicts with safety/retention policy")
    expected = closed_managed_catalog(proposed, stable)
    require(expected == catalog, "Successor must preserve the exact stable catalogue")
    require_closed_managed_binding(proposed, expected, control)
    return {"mode": "closed_successor_proposal", "current_fingerprint": fingerprint(current),
            "proposed_fingerprint": fingerprint(proposed), "registry": proposed,
            "catalog": expected, "outgoing": oldest, "incoming": incoming,
            "certified_sources": sorted(certified_sources),
            "rollback_reentry": reentry,
            "archived_qualification_ids": sorted(archived),
            "remaining_review": retention["blockers"],
            "registry_write_authorized": False, "rotation_authorized": False,
            "deployment_authorized": False, "deletion_authorized": False}
