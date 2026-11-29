from copy import deepcopy
from scripts import clientflow_local_repair as repair
import pytest


def fixture():
    source={"target_release_id":"clientflow-1.4.2-seq-1252"}
    target={"target_release_id":"clientflow-1.4.3-seq-1253","release_approval_reference":"approved"}
    sid,tid=source["target_release_id"],target["target_release_id"]
    state={"history":[
        {"event":"activation_intent_committed","release_id":tid,"previous_release_id":sid,
         "release_approval_reference":"approved"},
        {"event":"automatic_rollback_failed","release_id":tid,"previous_release_id":sid},
        {"event":"automatic_rollback_failed","release_id":tid,"previous_release_id":sid},
        {"event":"rollback_health_verified","failed_release_id":tid,"restored_release_id":sid,
         "resumed_after_recovery_failure":True},
        {"event":"automatic_rollback_completed","failed_release_id":tid,"restored_release_id":sid,
         "resumed_after_recovery_failure":True},
    ]}
    return state,source,target


def test_original_history_remains_unchanged_and_digest_is_deterministic():
    state,source,target=fixture()
    before=deepcopy(state)
    assert repair.local_history(state,source,target) == repair.digest(state["history"])
    assert state == before


@pytest.mark.parametrize("index", [0,1,2,3,4])
def test_missing_required_boundaries_fail_closed(index):
    state,source,target=fixture()
    # One failure is enough; both entries must be removed to erase failure proof.
    if index in {1,2}:
        del state["history"][1:3]
    else:
        del state["history"][index]
    with pytest.raises(RuntimeError):
        repair.local_history(state,source,target)
