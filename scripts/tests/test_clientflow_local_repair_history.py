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


def staging_fixture():
    state, source, target = fixture()
    sid, tid = source["target_release_id"], target["target_release_id"]
    state.update(active_release_id=sid, previous_release_id=None,
                 activation_intent=None, staged_release_id=tid,
                 highest_release_sequence=1253, installed={sid: {}, tid: {}})
    return state, tid


def test_staging_closure_only_changes_pointer_and_is_resumable():
    state, tid = staging_fixture()
    original = deepcopy(state)
    after, receipt = repair.staging_plan(state, tid, "deployment", 3, "proof", None)
    assert state == original
    assert after == dict(original, staged_release_id=None)
    assert receipt["before_sha256"] == repair.digest(original)
    assert receipt["after_sha256"] == repair.digest(after)
    assert repair.staging_plan(state, tid, "deployment", 3, "proof", receipt) == (after, receipt)
    assert repair.staging_plan(after, tid, "deployment", 3, "proof", receipt) == (after, receipt)
    with pytest.raises(RuntimeError):
        repair.staging_plan(after, tid, "deployment", 3, "proof", None)


@pytest.mark.parametrize("change", [
    {"activation_intent": {}}, {"previous_release_id": "unexpected"},
    {"staged_release_id": "unexpected"}, {"installed": {}},
    {"active_release_id": "clientflow-1.4.3-seq-1253"},
])
def test_staging_closure_rejects_unsafe_state(change):
    state, tid = staging_fixture()
    state.update(change)
    with pytest.raises(RuntimeError):
        repair.staging_plan(state, tid, "deployment", 3, "proof", None)


def test_staging_closure_rejects_changed_receipt_and_history():
    state, tid = staging_fixture()
    after, receipt = repair.staging_plan(state, tid, "deployment", 3, "proof", None)
    with pytest.raises(RuntimeError):
        repair.staging_plan(after, tid, "deployment", 3, "other-proof", receipt)
    after["history"] = []
    with pytest.raises(RuntimeError):
        repair.staging_plan(after, tid, "deployment", 3, "proof", receipt)
