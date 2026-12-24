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


def test_schedule_projection_and_history_budget():
    """Use real SQLModel row shapes and JSON extraction without any live database."""
    from sqlalchemy import event, text
    from sqlmodel import Session, create_engine
    from service1.client_domain_models import ClientCommand
    from service1.clientflow_retention_reservation import CLOSED

    engine = create_engine("sqlite://")
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    survey_id, boot, credential = (str(uuid.uuid4()) for _ in range(3))
    pin = "b" * 64
    with engine.begin() as conn:
        for ddl in (
            "CREATE TABLE client(id INTEGER, status TEXT, deleted_at DATETIME, organization_id INTEGER, last_boot_id TEXT)",
            "CREATE TABLE client_domain_credential(id TEXT, client_id INTEGER, domain TEXT, revoked_at DATETIME, token_version INTEGER)",
            "CREATE TABLE clientflow_deployment(id TEXT, client_id INTEGER, requested_at DATETIME)",
            "CREATE TABLE clientflow_deployment_event(id TEXT, deployment_id TEXT, received_at DATETIME, event_type TEXT)",
        ):
            conn.exec_driver_sql(ddl)
        conn.execute(text("INSERT INTO client VALUES (3,'approved',NULL,4,:boot)"), {"boot":boot})
        conn.execute(text("INSERT INTO client_domain_credential VALUES (:cred,3,'system',NULL,1)"), {"cred":credential})
        ClientCommand.__table__.create(conn)
        identifier = inventory.command_id(survey_id, 3)
        at = now - timedelta(minutes=3)
        conn.execute(ClientCommand.__table__.insert().values(
            id=identifier, client_id=3, domain="system", command_type=inventory.ACTION,
            schema_version=1, payload={"survey_id":survey_id, "registry_fingerprint":pin,
                "organization_id":4, "boot_id":boot, "credential_id":credential, "credential_token_version":1},
            idempotency_key=inventory.ROTATION_PREFIX + identifier, status="succeeded",
            requested_at=at, available_at=at, expires_at=now+timedelta(minutes=2), completed_at=at,
            result={"survey":{"report":{"observed_at":at.replace(tzinfo=timezone.utc).isoformat()}}}))
        conn.execute(text("INSERT INTO clientflow_deployment VALUES ('order',3,:at)"),
                     {"at": at - timedelta(hours=1)})
    queries = []
    event.listen(engine, "before_cursor_execute", lambda conn, cur, stmt, *args: queries.append(stmt))
    with Session(engine) as session:
        clients = inventory._fleet(session, schedule=True)
        credentials = inventory._credential_map(session, clients, schedule=True)
        assert not inventory._schedule_due(session, clients, credentials, pin, now)
        assert len(queries) == 6 and not session.identity_map
        assert "secret_hash" not in " ".join(queries)
        session.exec(text("INSERT INTO clientflow_deployment_event VALUES ('event','order',:at,:kind)"),
                     params={"at": at+timedelta(seconds=5), "kind": CLOSED})
        assert inventory._schedule_due(session, clients, credentials, pin, now)
        # One later event must invalidate only the matching client's cutoff.
        for count in (1, 100, 1000):
            requests = {cid: at for cid in range(3, count+3)}
            queries.clear()
            assert inventory._history_changed(session, requests)
            assert len(queries) == 2
        assert not inventory._history_changed(session, {3: now, 4: at})
        assert inventory._history_changed(session, {3: at, 4: now})
    engine.dispose()


def test_idle_does_not_lock_and_racing_schedule_rechecks_under_lock(monkeypatch):
    from service1 import clientflow_managed_rollout as managed
    from unittest.mock import Mock
    control = SimpleNamespace(stable_release_id="target", revision=6)
    session = Mock()
    session.get.return_value = control
    session.exec.return_value.one_or_none.return_value = control
    monkeypatch.setattr(inventory, "load_registry", lambda: {"active":{
        "enabled":False, "target_release_id":"target", "revision":5}})
    monkeypatch.setattr(managed, "load_catalog", lambda: {})
    monkeypatch.setattr(managed, "require_managed_binding", lambda *_: {"target_release_id":"target"})
    locks = []
    def fleet(session, *, lock=False, schedule=False):
        assert schedule
        locks.append(lock)
        return {3:object()}
    monkeypatch.setattr(inventory, "_fleet", fleet)
    creds = Mock(side_effect=[{3:n} for n in range(5)])
    monkeypatch.setattr(inventory, "_credential_map", creds)
    due = Mock(side_effect=[False, True, False, True, True])
    monkeypatch.setattr(inventory, "_schedule_due", due)
    queue = Mock(return_value="queued")
    monkeypatch.setattr(inventory, "_queue_locked_surveys", queue)
    assert inventory.maintain_automatic_surveys(session) is None
    assert locks == [False]
    session.exec.assert_not_called()
    assert inventory.maintain_automatic_surveys(session) is None
    assert locks == [False,False,True]
    assert "FOR UPDATE" in str(session.exec.call_args.args[0])
    queue.assert_not_called()
    assert inventory.maintain_automatic_surveys(session) == "queued"
    queue.assert_called_once()
    assert queue.call_args.kwargs["credentials"] == {3:4}


def test_completed_rotation_only_suppresses_historical_work(monkeypatch):
    from service1 import main
    import subprocess
    import json
    from service1.clientflow_managed_release_registry import load_registry
    from service1.clientflow_fleet_machine_scope import PROOF_ENV
    from service1.clientflow_rotation_planning import fingerprint
    from scripts import clientflow_closed_correction_startup as correction
    from scripts.clientflow_next_rotation_review import runtime_supersession

    registry = load_registry()
    commit = "c" * 40
    monkeypatch.setenv("RENDER_GIT_COMMIT", commit)
    monkeypatch.delenv(correction.PROOF_ENV, raising=False)
    monkeypatch.setenv(PROOF_ENV, fingerprint(registry))
    report = runtime_supersession(registry, commit)
    assert report is not None
    check_file = main.Path.is_file
    monkeypatch.setattr(main.Path, "is_file", lambda path:
        str(path) == "/opt/display/scripts/clientflow_next_rotation_review.py" or check_file(path))
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: SimpleNamespace(
        returncode=0, stdout=json.dumps(report), stderr=""))
    assert main.observe_next_rotation_once() is True
    report["deployment_authorized"] = True
    assert main.observe_next_rotation_once() is False
    report["deployment_authorized"] = False
    monkeypatch.delenv(PROOF_ENV)
    assert main.observe_next_rotation_once() is False
