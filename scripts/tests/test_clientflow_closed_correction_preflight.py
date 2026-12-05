"""Validate exact correction admission observations without simulating live authority."""
from copy import deepcopy

import pytest

from scripts import clientflow_closed_correction_startup as correction
from scripts.clientflow_closed_correction_preflight import require_observations
from scripts.review_clientflow_1257_correction import reviewed_inputs


@pytest.mark.parametrize("change", ["none", "offline", "wrong_source", "wrong_revision",
    "dependency", "archive", "high_water", "capacity", "revoked"])
def test_preflight_observation_requires_exact_closed_scope(change):
    old, review, plan = correction.reviewed_scope()
    observation = reviewed_inputs()["preflight"]
    database = deepcopy(observation["database"])
    database["clients"] = {int(cid): row for cid, row in database["clients"].items()}
    database["retained_contract"] = sorted(database["retained_contract"])
    survey = deepcopy(observation["survey"])
    for key in ("installed", "installed_high_water"):
        survey[key] = {int(cid): value for cid, value in survey[key].items()}
    store = deepcopy(observation["verified_render"])
    security = deepcopy(observation["security_policy"])
    available = observation["available_bytes"]
    if change == "offline":
        database["clients"][3]["online"] = False
    elif change == "wrong_source":
        database["clients"][3]["release_id"] = review["current_control"]["stable_release_id"]
    elif change == "wrong_revision":
        database["control_revision"] += 1
    elif change == "dependency":
        database["required_artifacts"].append(plan["outgoing"])
    elif change == "archive":
        store.pop(plan["outgoing"])
    elif change == "high_water":
        survey["installed_high_water"][3] += 1
    elif change == "capacity":
        available = review["required_staging_bytes"] - 1
    elif change == "revoked":
        security["revoked_release_ids"].append(plan["incoming"])
    kwargs = dict(database=database, verified_store=store, survey=survey,
                  available=available, security=security)
    if change == "none":
        require_observations(old, review, plan, **kwargs)
    else:
        with pytest.raises(RuntimeError):
            require_observations(old, review, plan, **kwargs)
