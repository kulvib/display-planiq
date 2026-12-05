"""Resolve immutable fleet machine order identity independently of live readiness."""
from __future__ import annotations

from .clientflow_fleet_review_chain import reviewed_chain
from .clientflow_managed_release_registry import transition_record
from .clientflow_rotation_planning import fingerprint
from .clientflow_closed_correction_transaction import filesystem_plan

PROOF_ENV = "DISPLAY_RUNTIME_FLEET_SUCCESSOR_PROOF"


def scope_for(policy, client_id):
    """No client-ID allowlist and no inferred version-range compatibility."""
    for entry in reviewed_chain():
        review = entry["review"]
        if policy.target["target_release_id"] != review["incoming"]["target_release_id"]:
            continue
        if type(client_id) is not int or client_id <= 0 or policy.enabled is not False:
            raise ValueError("Invalid closed fleet machine scope")
        draft = review["registry_draft"]
        source, target = transition_record(draft,
            source=policy.source["target_release_id"], target=policy.target["target_release_id"],
            revision=policy.revision)
        if (policy.revision != draft["active"]["revision"]
                or source["snapshot"] != policy.source or target["snapshot"] != policy.target
                or target["release"] != policy.release):
            raise ValueError("Exact reviewed fleet machine edge differs")
        plan = filesystem_plan(entry["predecessor"], review)
        return {"source": policy.source["target_release_id"], "target": policy.target["target_release_id"],
                "stable": review["current_control"]["stable_release_id"], "revision": policy.revision,
                "registry": review["draft_registry_fingerprint"], "plan": fingerprint(plan),
                "correction": True, "fleet": True}
    return None
