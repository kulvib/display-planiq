"""Automatic observation scheduling cannot grant execution authority."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import uuid

from service1 import clientflow_rotation_inventory as inventory


def row(now, *, state="succeeded", age=60, completed_age=None):
    observed = now - timedelta(seconds=age)
    completed = now - timedelta(seconds=completed_age if completed_age is not None else age)
    return SimpleNamespace(status=state, requested_at=observed-timedelta(seconds=10),
        completed_at=completed, expires_at=observed+timedelta(seconds=290),
        payload={"survey_id":str(uuid.uuid4())},
        result={"survey":{"report":{"observed_at":observed.isoformat()}}})


def due(rows, now):
    return inventory._automatic_refresh_due(rows,{3:object()},{3:object()},
        registry_fingerprint="a"*64,now=now)


def test_automatic_inventory_is_bounded_and_refreshes_before_expiry(monkeypatch):
    now = datetime.now(timezone.utc)
    monkeypatch.setattr(inventory,"_request_matches",lambda *a,**kw:True)
    assert due({},now)
    assert not due({3:row(now)},now)
    assert not due({3:row(now,age=479)},now)
    assert due({3:row(now,age=480)},now)
    assert not due({3:row(now,state="queued",age=200)},now)
    assert not due({3:row(now,state="failed",age=20)},now)
    assert due({3:row(now,state="failed",age=130)},now)


def test_automatic_inventory_does_not_reuse_changed_binding(monkeypatch):
    now = datetime.now(timezone.utc)
    monkeypatch.setattr(inventory,"_request_matches",lambda *a,**kw:False)
    assert due({3:row(now,age=130)},now)


def test_automatic_inventory_never_orders_open_or_unpromoted_policy(monkeypatch):
    monkeypatch.setattr(inventory,"load_registry",lambda:{
        "active":{"enabled":True}})
    assert inventory.maintain_automatic_surveys(object()) is None
    monkeypatch.setattr(inventory,"load_registry",lambda:{
        "active":{"enabled":False,"target_release_id":"target","revision":5}})
    session=SimpleNamespace(get=lambda *a:SimpleNamespace(stable_release_id="source",revision=5))
    assert inventory.maintain_automatic_surveys(session) is None


def test_automatic_inventory_recognizes_exact_closed_source_and_promoted_target():
    active = {"source_release_id": "source", "target_release_id": "target",
              "revision": 6, "enabled": False}
    for release_id, revision in (("source", 6), ("target", 7)):
        assert inventory._closed_observation_binding(
            active, SimpleNamespace(stable_release_id=release_id, revision=revision))
    for release_id, revision in (("source", 7), ("target", 6), ("unknown", 6)):
        assert not inventory._closed_observation_binding(
            active, SimpleNamespace(stable_release_id=release_id, revision=revision))
    assert not inventory._closed_observation_binding(
        {**active, "enabled": True}, SimpleNamespace(stable_release_id="source", revision=6))


def test_release_event_invalidates_inventory_without_new_deployment():
    """Both insertion of a new deployment and a later closed rollback invalidate."""
    now = datetime.now(timezone.utc)
    for results, expected, count in (([object()],True,1),([None,object()],True,2),([None,None],False,2)):
        queries = []
        values = iter(results)
        def execute(query):
            queries.append(str(query))
            return SimpleNamespace(first=lambda:next(values))
        assert inventory.release_changed_since_survey(SimpleNamespace(exec=execute),3,now) is expected
        assert len(queries) == count
        if count == 2:
            assert "clientflow_deployment_event" in queries[1]
            assert "received_at" in queries[1]


def test_authenticated_collector_does_not_fall_back_to_old_batch(monkeypatch):
    import pytest
    monkeypatch.setattr(inventory, "latest_survey_id", lambda *a, **k: "newest")
    with pytest.raises(ValueError, match="Latest authenticated"):
        inventory.collect_authenticated_survey_reports(None, {}, {}, survey_id="old",
            source_registry_fingerprint="a"*64, now=datetime.now(timezone.utc))
