"""Resolve immutable fleet machine order identity independently of live readiness."""
from __future__ import annotations

from functools import lru_cache

from .clientflow_fleet_review_chain import reviewed_chain
from .clientflow_managed_release_registry import transition_record
from .clientflow_rotation_planning import fingerprint
from .clientflow_closed_correction_transaction import filesystem_plan

PROOF_ENV = "DISPLAY_RUNTIME_FLEET_SUCCESSOR_PROOF"


@lru_cache(maxsize=1)
def _reviewed_targets():
    # The source-controlled review chain already validates pinned bytes once
    # per process. Keep a private copy indexed by immutable target identity.
    # Never cache a caller policy, client ID, live registry or database result.
    targets = {}
    for entry in reviewed_chain():
        target = entry["review"]["incoming"]["target_release_id"]
        if target in targets:
            raise ValueError("Ambiguous reviewed fleet machine target")
        targets[target] = entry
    return targets


@lru_cache(maxsize=500)
def _reviewed_plan_digest(target):
    # Only a known reviewed target may reach this function. Compile and
    # validate the original filesystem plan before caching its exact digest.
    # All registered source edges for the target share this immutable plan.
    entry = _reviewed_targets()[target]
    return fingerprint(filesystem_plan(entry["predecessor"], entry["review"]))


def scope_for(policy, client_id):
    """No client-ID allowlist and no inferred version-range compatibility."""
    target_id = policy.target["target_release_id"]
    entry = _reviewed_targets().get(target_id)
    if entry is None:
        return None
    if type(client_id) is not int or client_id <= 0 or policy.enabled is not False:
        raise ValueError("Invalid closed fleet machine scope")
    review = entry["review"]
    draft = review["registry_draft"]
    source, target = transition_record(draft,
        source=policy.source["target_release_id"], target=target_id,
        revision=policy.revision)
    # Revalidate the complete caller-provided identity every time, including
    # on a cache hit. The returned scope is new; private evidence never escapes.
    if (policy.revision != draft["active"]["revision"]
            or source["snapshot"] != policy.source or target["snapshot"] != policy.target
            or target["release"] != policy.release):
        raise ValueError("Exact reviewed fleet machine edge differs")
    return {"source": policy.source["target_release_id"], "target": target_id,
            "stable": review["current_control"]["stable_release_id"], "revision": policy.revision,
            "registry": review["draft_registry_fingerprint"], "plan": _reviewed_plan_digest(target_id),
            "correction": True, "fleet": True}
