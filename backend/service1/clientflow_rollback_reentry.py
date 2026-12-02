"""Forward-update coverage after selected rollback.

The installed sequence may be lower than the durable high-water. A normal
update must advance that high-water, not just the installed version.
A reviewed rollback pair is not a forward compatibility certification.
Every later general successor must explicitly certify the relevant older
sources. This review never grants deployment, rollback, or equality retry.
"""
from .clientflow_managed_release_registry import require, validate_registry


def reviewed_pairs():
    from .clientflow_selected_rollback import REVIEWED_LOCAL_PAIRS
    from .clientflow_server_rollback_artifact import REVIEWED_SERVER_PAIRS
    return REVIEWED_LOCAL_PAIRS | REVIEWED_SERVER_PAIRS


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
