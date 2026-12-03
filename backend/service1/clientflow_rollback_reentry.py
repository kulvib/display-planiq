"""Forward-update coverage after selected rollback.

The installed sequence may be lower than the durable high-water. A normal
update must advance that high-water, not just the installed version.
A reviewed rollback pair is not a forward compatibility certification.
Every later general successor must explicitly certify the relevant older
sources. This review never grants deployment, rollback, or equality retry.
The distinct exact reinstallation protocol has its own authorization gate.
"""
from .clientflow_managed_release_registry import require, validate_registry


from .clientflow_rollback_pair_policy import reviewed_pairs


def review_reentry(registry, *, security_policy, pairs=None):
    """Compare exact immutable rollback pairs with the active forward edges.

    Pairs originating at the active target need a *later* successor; do not
    imply that the current target can be reinstalled at equal high-water.
    The actual per-client high-water must still be checked on every order.
    """
    validate_registry(registry)
    pairs = reviewed_pairs() if pairs is None else pairs
    require(isinstance(pairs, (set, frozenset)) and len(pairs) <= 1000,
            "Invalid reviewed rollback pair inventory")
    active = registry["active"]
    records = {row["snapshot"]["target_release_id"]: row for row in registry["releases"]}
    incoming = records[active["target_release_id"]]["snapshot"]
    ceiling = incoming["target_release_sequence"]
    floor = security_policy.get("minimum_safe_release_sequence")
    revoked = security_policy.get("revoked_release_ids")
    require(type(floor) is int and floor > 0 and isinstance(revoked, list)
            and all(isinstance(rid, str) for rid in revoked), "Invalid reentry security policy")
    prohibited = set(revoked) | set(registry.get("archived_qualification_ids", []))
    by_digest = {}
    for row in records.values():
        snap = row["snapshot"]
        by_digest.setdefault(snap["bundle_sha256"], []).append(snap)
    edges = {e["source_release_id"] for e in registry["transitions"]
             if e["target_release_id"] == incoming["target_release_id"]
             and e["revision"] == active["revision"]}
    required, missing, future, excluded = set(), set(), set(), set()
    for pair in pairs:
        require(isinstance(pair, tuple) and len(pair) == 2
                and all(isinstance(digest, str) and len(by_digest.get(digest, [])) == 1
                        for digest in pair), "Reviewed rollback pair identity not registered")
        src, dst = (by_digest[digest][0] for digest in pair)
        sid, tid = src["target_release_id"], dst["target_release_id"]
        seq, lower = src["target_release_sequence"], dst["target_release_sequence"]
        require(seq > lower, "Reviewed rollback pair does not downgrade")
        if sid in prohibited or tid in prohibited or lower < floor:
            excluded.add(tid)
            continue
        if seq >= ceiling:
            future.add(tid)
            continue
        required.add(tid)
        # Explicit edge in this exact active revision, never a version range
        # or a historical transition to a different target.
        if tid not in edges or incoming["target_release_id"] in prohibited or ceiling < floor:
            missing.add(tid)
    return {"target_release_id": incoming["target_release_id"],
            "required_sources": sorted(required),
            "missing_sources": sorted(missing),
            "requires_later_successor": sorted(future),
            "policy_excluded_targets": sorted(excluded),
            "deployment_authorized": False, "equal_sequence_retry_authorized": False}


def require_reentry(registry, *, security_policy, pairs=None):
    result = review_reentry(registry, security_policy=security_policy, pairs=pairs)
    require(not result["missing_sources"],
            "General successor lacks explicit forward compatibility for rollback targets")
    return result



def review_next_general_release(registry, catalog, *, security_policy, archive_rows,
                                requested_rollback_targets=None, ubuntu_version="26.04", pairs=None):
    """Plan a patch successor; no build, release registration or execution authority.

    By default every eligible historical release is a *candidate* for explicit
    compatibility review. A target's registration or archive is never proof
    that a new release can update from it, or roll back to it. Do not select
    retained artifacts for deletion from this offline projection.
    """
    from .clientflow_managed_release_registry import closed_managed_catalog
    from .clientflow_retention_archive_reference import verified_rows
    validate_registry(registry)
    archive = verified_rows(registry, archive_rows)
    active = registry["active"]
    records = {row["snapshot"]["target_release_id"]: row for row in registry["releases"]}
    latest = max(records.values(), key=lambda row: row["snapshot"]["target_release_sequence"])["snapshot"]
    base = records[active["target_release_id"]]["snapshot"]
    floor = security_policy.get("minimum_safe_release_sequence")
    revoked = security_policy.get("revoked_release_ids")
    require(type(floor) is int and floor > 0 and isinstance(revoked, list)
            and all(isinstance(rid, str) for rid in revoked), "Invalid successor security policy")
    prohibited = set(revoked) | set(registry.get("archived_qualification_ids", []))
    require(isinstance(ubuntu_version, str) and ubuntu_version, "Invalid successor platform")
    major, minor, patch = (int(part) for part in latest["target_version"].split("."))
    next_version = f"{major}.{minor}.{patch+1}"
    next_sequence = latest["target_release_sequence"] + 1
    next_id = f"clientflow-{next_version}-seq-{next_sequence}"
    require(next_id not in records and all(row["snapshot"]["target_version"] != next_version
        for row in records.values()), "Successor identity is not unused")
    blockers = []
    if active["enabled"]:
        blockers.append("current_order_policy_open")
    if catalog != closed_managed_catalog(registry, base["target_release_id"]):
        blockers.append("current_target_not_closed_standard")
    if latest != base:
        blockers.append("unresolved_newer_registered_release")
    if (base["target_release_id"] in prohibited or base["target_release_sequence"] < floor
            or ubuntu_version not in records[base["target_release_id"]]["release"]["ubuntu_compatibility"]["certified_versions"]):
        blockers.append("current_target_not_security_platform_eligible")
    if next_sequence < floor or next_id in prohibited:
        blockers.append("next_identity_not_security_eligible")
    retained = set(registry["retained_release_ids"])
    candidates, excluded = [], []
    for rid, row in sorted(records.items(), key=lambda item:item[1]["snapshot"]["target_release_sequence"]):
        snap = row["snapshot"]
        reason = None
        if rid in prohibited:
            reason = "archived_or_revoked"
        elif snap["target_release_sequence"] < floor:
            reason = "below_security_floor"
        elif ubuntu_version not in row["release"]["ubuntu_compatibility"]["certified_versions"]:
            reason = "platform_not_certified"
        if reason is not None:
            excluded.append({"release_id":rid,"reason":reason})
        else:
            candidates.append({"release_id":rid,"release_sequence":snap["target_release_sequence"],
                "bundle_sha256":snap["bundle_sha256"],"manifest_sha256":archive[rid]["manifest_sha256"],
                "source_tree_sha256":archive[rid]["source_tree_sha256"],
                "server_retained_in_registry":rid in retained,
                "direct_forward_certification_required":True,
                "rollback_pair_review_required":True})
    eligible = {row["release_id"] for row in candidates}
    if requested_rollback_targets is None:
        requested = eligible
    else:
        require(isinstance(requested_rollback_targets,(list,tuple,set,frozenset))
                and len(requested_rollback_targets) <= 500
                and all(isinstance(rid,str) for rid in requested_rollback_targets),
                "Invalid requested successor rollback targets")
        requested = set(requested_rollback_targets)
        require(len(requested) == len(requested_rollback_targets) and requested <= eligible,
                "Requested successor rollback target is not eligible")
    # Already-reviewed rollback destinations cannot be lost in a later
    # successor, even if a new review requests only a subset of old releases.
    prior = review_reentry(registry, security_policy=security_policy, pairs=pairs)
    historical = set(prior["required_sources"]) | set(prior["requires_later_successor"])
    if not historical <= eligible:
        blockers.append("reviewed_rollback_destination_platform_incompatible")
    required = requested | historical | {base["target_release_id"]}
    return {"mode":"read_only_general_successor_plan",
        "current_target":dict(base),"current_revision":active["revision"],
        "proposed_identity":{"release_id":next_id,"version":next_version,"release_sequence":next_sequence},
        "proposed_revision":active["revision"]+1,"ubuntu_version":ubuntu_version,
        "rollback_review_candidates":candidates,"excluded_targets":excluded,
        "requested_rollback_targets":sorted(requested),
        "required_direct_forward_source_ids":sorted(required),
        "previously_reviewed_rollback_destinations":sorted(historical),
        "current_retained_release_ids":list(registry["retained_release_ids"]),
        "minimum_next_retained_release_ids":[base["target_release_id"],next_id],
        "retention_limit":3,"retention_rotation_requires_live_dependency_review":True,
        "source_blockers":sorted(set(blockers)),"source_base_closed":not blockers,
        "physical_acceptance_verified":False,"build_authorized":False,
        "release_approved":False,"deployment_authorized":False,
        "rollback_authorized":False,"deletion_authorized":False}


def require_proposed_general_successor(previous, proposed, catalog, *, security_policy,
                                       archive_rows, requested_rollback_targets=None, ubuntu_version="26.04",
                                       pairs=None):
    """Review exact future registration against the closed predecessor plan.

    The proposed row must already contain immutable build/approval evidence.
    This structural check does not verify TAR bytes, physical acceptance or
    DB/store rotation. Those are separate existing release admission gates.
    """
    from .clientflow_managed_release_registry import validate_successor_registry, release_record
    plan = review_next_general_release(previous,catalog,security_policy=security_policy,
        archive_rows=archive_rows,requested_rollback_targets=requested_rollback_targets,
        ubuntu_version=ubuntu_version,pairs=pairs)
    require(plan["source_base_closed"], "Current general successor base is not closed")
    validate_successor_registry(previous,proposed)
    identity = plan["proposed_identity"]
    next_id = identity["release_id"]
    base_id = plan["current_target"]["target_release_id"]
    expected_active = {"source_release_id":base_id,"target_release_id":next_id,
        "revision":plan["proposed_revision"],"enabled":False}
    require(proposed["active"] == expected_active, "Proposed successor active identity differs")
    old_ids = {row["snapshot"]["target_release_id"] for row in previous["releases"]}
    new_ids = {row["snapshot"]["target_release_id"] for row in proposed["releases"]}
    require(new_ids == old_ids | {next_id}, "Proposed successor must add exactly one new release")
    record = release_record(proposed,next_id)
    snap = record["snapshot"]
    require(snap["target_version"] == identity["version"]
        and snap["target_release_sequence"] == identity["release_sequence"]
        and ubuntu_version in record["release"]["ubuntu_compatibility"]["certified_versions"],
        "Proposed successor version or platform differs")
    edges = [edge for edge in proposed["transitions"] if edge not in previous["transitions"]]
    require(all(edge["target_release_id"] == next_id and edge["revision"] == plan["proposed_revision"]
                for edge in edges), "Unrelated new transition in successor registration")
    required = set(plan["required_direct_forward_source_ids"])
    require({edge["source_release_id"] for edge in edges} == required,
            "Proposed successor lacks exact direct forward compatibility coverage")
    require_reentry(proposed,security_policy=security_policy,pairs=pairs)
    return {**plan,"proposed_registry_structure_verified":True,
            "proposed_retained_release_ids":list(proposed["retained_release_ids"])}
