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
