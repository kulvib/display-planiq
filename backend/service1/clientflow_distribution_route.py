"""Plan retained, strictly forward delivery for pre-seal predecessors.

Planning never admits a deployment. Each hop needs independent approval,
a current installation and a fresh reservation. Never issue the second
deployment from an unverified claim that the first completed.
"""

from .clientflow_distribution import matrix
from .clientflow_distribution_seals import MISSING, review_matrix, checked_record
from .clientflow_managed_release_registry import require
from .clientflow_rotation_planning import fingerprint

INTERMEDIATE = "clientflow-1.4.5-seq-1255"


def retained_route(plan, sid):
    require(
        plan == matrix()
        and review_matrix(plan).get(sid) == MISSING
        and INTERMEDIATE in plan.retained
        and plan.target_id in plan.retained
        and len(plan.retained) == 3,
        "Unreviewed predecessor or missing retained release",
    )
    source, via, target = plan.sources[sid], plan.sources[INTERMEDIATE], plan.target
    require(
        source["target_release_sequence"]
        < via["target_release_sequence"]
        == 1255
        < target["target_release_sequence"]
        and checked_record(via)["writes_preparation_seal"] is True
        and checked_record(target)["writes_preparation_seal"] is True,
        "Unsupported staging implementation",
    )
    return dict(
        source=source,
        via=via,
        target=target,
        revision=plan.revision,
        registry_sha256=plan.registry_sha256,
        security_sha256=plan.security_sha256,
    )


def next_hop(route, installed, *, active, highest, staged, busy):
    expected = retained_route(matrix(), route["source"]["target_release_id"])
    require(
        fingerprint(route) == fingerprint(expected)
        and staged is None
        and busy is False
        and type(highest) is int
        and highest == installed["target_release_sequence"]
        and active == installed["target_release_id"],
        "Inconsistent deployment state",
    )
    for previous, following in (("source", "via"), ("via", "target")):
        if fingerprint(installed) == fingerprint(route[previous]):
            return route[following].copy()
    raise ValueError("Source differs from retained route")


def registered_path(plan, sid):
    """Compile the one monotone path through retained media, without granting an order."""
    require(plan == matrix() and sid in plan.sources, "Unreviewed source")
    missing = review_matrix(plan)[sid]
    if missing == MISSING:
        route = retained_route(plan, sid)
        return [route["source"], route["via"], route["target"]]
    require(missing is None and plan.target_id in plan.retained, "Unsupported path")
    return [plan.sources[sid], plan.target]


def select_transition(plan, sid, installed, *, active, highest, staged, busy, permanent, pending):
    """Select one leg only. Recompute from the durable installation at each boundary.

    The caller must independently verify a successful order before advancing
    from the bridge. No release is ever evicted to make a plan fit.
    """
    path = registered_path(plan, sid)
    index = next((i for i, snap in enumerate(path) if snap["target_release_id"] == active), None)
    require(
        index is not None
        and index < len(path) - 1
        and fingerprint(installed) == fingerprint(path[index])
        and type(highest) is int
        and highest == installed["target_release_sequence"]
        and staged is None
        and busy is False
        and pending is False
        and isinstance(permanent, dict)
        and 1 <= len(permanent) < 3,
        "Unsettled transition or full inventory",
    )
    known = {**plan.sources, plan.target_id: plan.target}
    for rid, digest in permanent.items():
        require(
            rid in known
            and known[rid]["bundle_sha256"] == digest
            and known[rid]["target_release_sequence"] <= highest,
            "Unverified local installation",
        )
    require(
        all(row["target_release_id"] in permanent for row in path[: index + 1]),
        "Missing rollback predecessor",
    )
    following = path[index + 1]
    require(
        following["target_release_id"] in plan.retained
        and following["target_release_sequence"] > highest
        and len(permanent) + len(path) - index - 1 <= 3,
        "No retained capacity for the entire route",
    )
    return following.copy()


def protected_bridges(current):
    """Use the locked predecessor even when the process has loaded the successor."""
    from .clientflow_distribution import compile_matrix
    from .clientflow_distribution_seals import REVIEWED_TARGETS
    from .clientflow_release_security_policy import read_release_security_policy

    if current["active"]["target_release_id"] not in REVIEWED_TARGETS:
        return set()
    # review_matrix binds both input fingerprints to the exact reviewed set.
    # retained_route() is for the running matrix and must not be used here.
    plan = compile_matrix(current, read_release_security_policy())
    coverage = review_matrix(plan)
    require(
        INTERMEDIATE in plan.retained
        and coverage[INTERMEDIATE] is None
        and sum(reason == MISSING for reason in coverage.values()) == 4
        and all(
            plan.sources[sid]["target_release_sequence"]
            < plan.sources[INTERMEDIATE]["target_release_sequence"]
            < plan.target["target_release_sequence"]
            for sid, reason in coverage.items()
            if reason == MISSING
        ),
        "Required intermediate is unavailable",
    )
    return {INTERMEDIATE}
