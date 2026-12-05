"""Phase 69 read-only retention planning, not deletion or rollout authority.

Inputs are reviewed registrations and explicit inventory observations. Runtime
integration must establish those observations under the real dependency locks.
A historical installed source is not a package dependency by itself.
"""
from __future__ import annotations

from collections import deque
from collections.abc import Mapping

from .clientflow_managed_release_registry import validate_registry, require


def plan_retention(document, *, installed, verified_render, verified_archive,
                   required_artifacts, security_policy, inventory_complete, installed_high_water=None,
                   qualified_retry_targets=None, closed_correction_source=None,
                   closed_successor_inventory=None):
    """Plan a steady-state inventory and explain blockers; never mutate.

    The registry's current retained list is the actual runtime contract, not
    the proposed future inventory. Edges are reviewed historical compatibility,
    not authority to execute intermediate updates. Only verified destination
    bytes count as a possible update step. Revocation is not bypassed.
    """
    validate_registry(document)
    rows = {r["snapshot"]["target_release_id"]: r for r in document["releases"]}
    require(type(inventory_complete) is bool, "Ugyldigt inventarbevis")
    require(isinstance(installed, Mapping) and len(installed) <= 10000
            and all(type(cid) is int and cid > 0 and
                    (rid is None or isinstance(rid, str)) for cid, rid in installed.items()),
            "Ugyldigt klientinventar")
    if installed_high_water is not None:
        require(isinstance(installed_high_water, Mapping)
                and set(installed_high_water)==set(installed)
                and all(value is None or (type(value) is int and 0<value<=2147483647)
                        for value in installed_high_water.values()),"Ugyldigt high-water inventar")
    require(isinstance(security_policy, dict)
            and type(security_policy.get("minimum_safe_release_sequence")) is int
            and security_policy["minimum_safe_release_sequence"] > 0
            and isinstance(security_policy.get("revoked_release_ids"), list)
            and all(isinstance(rid, str) for rid in security_policy["revoked_release_ids"]),
            "Ugyldig sikkerhedspolitik")

    def verified_ids(observations):
        require(isinstance(observations, Mapping), "Ugyldigt artifact-inventar")
        for rid, snapshot in observations.items():
            require(rid in rows and snapshot == rows[rid]["snapshot"],
                    "Artifact-inventar matcher ikke register")
        return set(observations)

    render = verified_ids(verified_render)
    archive = verified_ids(verified_archive)
    require(isinstance(required_artifacts, (list, tuple, set, frozenset))
            and all(isinstance(rid, str) and rid in rows for rid in required_artifacts),
            "Ukendt aktiv artifact-afhængighed")
    required = set(required_artifacts)
    revoked = set(security_policy["revoked_release_ids"])
    archived = set(document.get("archived_qualification_ids", []))

    def safe(rid):
        return (rid in rows and rid not in revoked and rid not in archived
                and rows[rid]["snapshot"]["target_release_sequence"] >=
                security_policy["minimum_safe_release_sequence"])

    def sequence(rid):
        return rows[rid]["snapshot"]["target_release_sequence"]

    stable = document["active"]["source_release_id"]
    target = document["active"]["target_release_id"]
    required.update((stable, target))
    # This is a review-only route for an exact, previously staged ordinary
    # target after an authenticated outgoing qualification. The caller must
    # re-prove recovery and the installed inventory under authority locks.
    # No floor is lowered and no other edge can use equality.
    retry = {} if qualified_retry_targets is None else qualified_retry_targets
    require(isinstance(retry, Mapping) and set(retry) <= set(installed)
            and (not retry or installed_high_water is not None)
            and all(type(cid) is int and installed[cid] == stable
                    and snapshot == rows[target]["snapshot"]
                    and installed_high_water[cid] == sequence(target)
                    and sequence(stable) < sequence(target)
                    for cid, snapshot in retry.items()), "Invalid exact qualification retry")
    keep_render = set(sorted((rid for rid in rows if safe(rid)),
                             key=sequence, reverse=True)[:3])
    if closed_correction_source is not None:
        # A reviewed correction is not an ordinary latest-three rotation:
        # preserve the closed standard and exact installed source.
        source = closed_correction_source
        protected = {stable, source, target}
        require(document["active"]["enabled"] is False
                and len(protected) == 3 and all(safe(rid) for rid in protected)
                and sequence(stable) < sequence(source) < sequence(target)
                and set(document["retained_release_ids"]) == protected
                and len(installed) == 1 and set(installed.values()) == {source}
                and installed_high_water is not None
                and set(installed_high_water.values()) == {sequence(source)}
                and any(edge == {"source_release_id": source, "target_release_id": target,
                    "revision": document["active"]["revision"]} for edge in document["transitions"])
                and required <= protected,
                "Invalid protected closed correction retention")
        keep_render = protected
    if closed_successor_inventory is not None:
        # A closed successor review may retain a protected stable/predecessor
        # rather than the newest three historical releases. This is projection
        # only; the transaction coordinator must independently verify it.
        require(closed_correction_source is None
                and document["active"]["enabled"] is False
                and isinstance(closed_successor_inventory, (list, tuple))
                and list(closed_successor_inventory) == document["retained_release_ids"]
                and len(closed_successor_inventory) == 3
                and len(set(closed_successor_inventory)) == 3
                and all(safe(rid) for rid in closed_successor_inventory)
                and required <= set(closed_successor_inventory),
                "Invalid closed successor retained inventory")
        keep_render = set(closed_successor_inventory)
    # Never choose a different target or silently remove a protected artifact.
    blockers = []
    if not inventory_complete:
        blockers.append("client_inventory_incomplete")
    if len(keep_render) != 3:
        blockers.append("three_safe_releases_unavailable")
    if not required <= keep_render:
        blockers.append("protected_artifacts_outside_latest_three")
    if not keep_render <= render | archive:
        blockers.append("unverified_destination_artifact")
    if not required <= render | archive:
        blockers.append("required_artifact_unavailable")
    if not safe(target):
        blockers.append("target_not_safe")

    edges = {}
    for edge in document["transitions"]:
        edges.setdefault(edge["source_release_id"], set()).add(edge["target_release_id"])

    def path(source, destinations, floor):
        if not safe(source) or not safe(target):
            return None
        queue = deque([(source,)])
        visited = {source}
        while queue:
            route = queue.popleft()
            if route[-1] == target:
                return list(route)
            for nxt in sorted(edges.get(route[-1], ()), key=sequence, reverse=True):
                if nxt not in visited and nxt in destinations and safe(nxt) and sequence(nxt)>max(floor,sequence(route[-1])):
                    visited.add(nxt)
                    queue.append((*route, nxt))
        return None

    # Archive base is the same three, plus exact protected packages and
    # intermediates genuinely needed by a known installed source.
    # Archive-only qualification evidence is permanently protected from
    # archive removal reviews, but never a fourth ordinary Render package.
    keep_archive = keep_render | required | archived
    available = render | archive
    routes = {}
    for cid, source in sorted(installed.items()):
        if installed_high_water is not None:
            floor=installed_high_water[cid]
            if floor is None or source not in rows or floor<sequence(source):
                blockers.append("client_high_water_unverified:"+str(cid))
                routes[cid]={"source":source,"path":None,"execution_authorized":False}
                continue
        else:
            # Historical review callers have no explicit high-water evidence.
            # Their result remains read-only and cannot authorize deletion.
            floor=sequence(source) if source in rows else 0
        exact_retry = (cid in retry and safe(source) and safe(target)
                       and target in keep_render & available
                       and target in edges.get(source, ()))
        if exact_retry:
            route = [source, target]
        else:
            direct = path(source, keep_render & available, floor)
            route = direct if direct is not None else path(source, available, floor)
        if route is None:
            blockers.append("client_without_verified_path:" + str(cid))
            routes[cid] = {"source": source, "path": None, "execution_authorized": False}
            continue
        keep_archive.update(route[1:])
        routes[cid] = {"source": source, "path": route, "execution_authorized": False}
        if exact_retry:
            routes[cid]["same_approved_target_retry"] = True
    if not keep_archive <= available:
        blockers.append("archive_retention_requires_verified_copy")

    # The existence of bytes in one store is not proof of the required
    # destination copy. Do not propose removing anything until every retained
    # destination is actually verified. Keep publication separate from pruning.
    render_copy = keep_render - render
    archive_copy = keep_archive - archive
    if render_copy:
        blockers.append("render_copy_pending")
    if archive_copy:
        blockers.append("archive_copy_pending")
    publication = []
    for rid in sorted(render_copy, key=sequence):
        publication.append({
            "release_id": rid, "source": "verified_archive" if rid in archive else None,
            "destination": "render", "snapshot": rows[rid]["snapshot"],
            "execution_authorized": False,
        })
    for rid in sorted(archive_copy, key=sequence):
        publication.append({
            "release_id": rid, "source": "verified_render" if rid in render else None,
            "destination": "archive", "snapshot": rows[rid]["snapshot"],
            "execution_authorized": False,
        })

    return {
        "mode": "read_only_planning",
        "target_release_id": target,
        "proposed_render_ids": sorted(keep_render, key=sequence),
        "proposed_archive_ids": sorted(keep_archive, key=sequence),
        "render_removal_candidates": sorted(render - keep_render, key=sequence) if not blockers else [],
        "archive_removal_candidates": sorted(archive - keep_archive, key=sequence) if not blockers else [],
        "archive_copy_required": sorted(archive_copy, key=sequence),
        "render_copy_required": sorted(render_copy, key=sequence),
        "publication_plan": publication,
        "publication_authorized": False,
        "client_paths": routes,
        "blockers": blockers,
        "deletion_authorized": False,
        "deployment_authorized": False,
        "promotion_authorized": False,
    }
