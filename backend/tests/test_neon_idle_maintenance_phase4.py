"""Phase 4: idle Neon wakeups and atomic refresh-token retention.

The cleanup tests exercise the production function against real SQLAlchemy/
SQLModel SQLite statements, including transaction rollback and request counts.
No PostgreSQL service or production credentials are required.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
from unittest.mock import patch

os.environ.setdefault("ENVIRONMENT", "development")
os.environ.setdefault("SECRET_KEY", "ci-only-secret-key-with-at-least-thirty-two-characters")
os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("FRONTEND_URL", "http://localhost:5173")
os.environ.setdefault("CORS_ALLOW_ORIGINS", "http://localhost:5173")

from sqlalchemy import event
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, create_engine, select

from service1 import main
from service1.models import RefreshToken


def _test_engine():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    RefreshToken.__table__.create(engine)
    return engine


def _row(*, key: str, expires_days: int = 2, session_days: int | None = None,
         revoked_days: int | None = None) -> RefreshToken:
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    return RefreshToken(
        user_id=1,
        token_hash=key * 64,
        expires_at=now + timedelta(days=expires_days),
        session_expires_at=None if session_days is None else now + timedelta(days=session_days),
        revoked_at=None if revoked_days is None else now + timedelta(days=revoked_days),
    )


def test_refresh_cleanup_single_statement_preserves_all_retention_predicates() -> None:
    engine = _test_engine()
    tokens = [
        _row(key="a", expires_days=-9),
        _row(key="b", session_days=-9),
        _row(key="c", revoked_days=-9),
        _row(key="d", expires_days=-9, session_days=-10, revoked_days=-11),
        _row(key="e", expires_days=-6),
        _row(key="f", revoked_days=-6),
        _row(key="g", session_days=-6),
        _row(key="h"),
    ]
    with Session(engine) as session:
        session.add_all(tokens)
        session.commit()

    statements = []

    def capture(_conn, _cursor, statement, _parameters, _context, _executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", capture)
    try:
        with patch.object(main, "engine", engine), patch.object(main, "REFRESH_TOKEN_RETENTION_DAYS", 7):
            assert main.cleanup_expired_refresh_tokens_once() == 4
            assert len(statements) == 1
            assert statements[0].lstrip().upper().startswith("DELETE FROM REFRESH_TOKENS")
            assert "RETURNING" in statements[0].upper()
            statements.clear()
            assert main.cleanup_expired_refresh_tokens_once() == 0
            assert len(statements) == 1
    finally:
        event.remove(engine, "before_cursor_execute", capture)

    with Session(engine) as session:
        surviving_hashes = {token.token_hash for token in session.exec(select(RefreshToken)).all()}
    assert surviving_hashes == {key * 64 for key in ("e", "f", "g", "h")}
    engine.dispose()


def test_refresh_cleanup_failed_commit_rolls_back_deletion() -> None:
    engine = _test_engine()
    with Session(engine) as session:
        session.add(_row(key="x", expires_days=-9))
        session.commit()

    class FailedCommitSession(Session):
        def commit(self):
            raise RuntimeError("simulated commit failure")

    with (
        patch.object(main, "engine", engine),
        patch.object(main, "Session", FailedCommitSession),
        patch.object(main, "REFRESH_TOKEN_RETENTION_DAYS", 7),
    ):
        assert main.cleanup_expired_refresh_tokens_once() == 0

    with Session(engine) as session:
        assert len(session.exec(select(RefreshToken)).all()) == 1
    engine.dispose()


def _qualification_maintenance_events(monkeypatch, *, notifications=(), during_observer=()):
    """Exercise the actual serial maintenance loop with isolated notifications."""
    import asyncio
    import pytest
    from service1 import clientflow_qualification_evidence_snapshot as snapshot
    from service1.routers import remote_desktop_v2, terminal

    # Other receipt tests legitimately request a refresh in this process.
    # A test of a fresh scheduler cannot depend on their execution order.
    monkeypatch.setattr(snapshot, "_refresh_requested", False)
    events = []
    scans = 0

    async def sleep(seconds):
        nonlocal scans
        assert seconds == 60
        scans += 1
        if scans == 6:
            raise asyncio.CancelledError
        if scans in notifications:
            snapshot.request_refresh()
            snapshot.request_refresh()

    async def thread(fn):
        return fn()

    def observe():
        events.append(("qualification", scans))
        if scans in during_observer:
            snapshot.request_refresh()

    async def terminal_tick():
        events.append(("terminal", scans))

    async def file_tick():
        events.append(("file", scans))

    monkeypatch.setattr(terminal, "terminal_qualification_tick", terminal_tick)
    monkeypatch.setattr(remote_desktop_v2, "file_qualification_tick", file_tick)
    monkeypatch.setattr(main.asyncio, "sleep", sleep)
    monkeypatch.setattr(main.asyncio, "to_thread", thread)
    monkeypatch.setattr(main, "maintain_release_inventory_once", lambda: events.append(("inventory", scans)))
    monkeypatch.setattr(main, "observe_next_rotation_once", lambda: events.append(("postcheck", scans)) or False)
    monkeypatch.setattr(main, "attempt_machine_install_once", lambda: events.append(("installation", scans)))
    monkeypatch.setattr(main, "attempt_machine_rollback_cycle_once", lambda: events.append(("rollback_cycle", scans)))
    monkeypatch.setattr(main, "observe_machine_qualification_once", observe)
    workload = asyncio.Lock()
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(main.release_inventory_maintenance_loop(workload))
    assert not workload.locked()
    assert [scan for kind, scan in events if kind == "inventory"] == [1, 2, 3, 4, 5]
    assert [scan for kind, scan in events if kind == "terminal"] == [1, 2, 3, 4, 5]
    assert [scan for kind, scan in events if kind == "file"] == [1, 2, 3, 4, 5]
    assert [scan for kind, scan in events if kind == "postcheck"] == [2, 5]
    assert [scan for kind, scan in events if kind == "installation"] == [2, 5]
    assert [scan for kind, scan in events if kind == "rollback_cycle"] == [2, 5]
    return [scan for kind, scan in events if kind == "qualification"]


def test_qualification_observation_is_independent_of_historical_postcheck(monkeypatch):
    """A failed historical inventory match must not starve live observations."""
    assert _qualification_maintenance_events(monkeypatch) == [2, 5]


def test_qualification_observation_refresh_does_not_accelerate_release_mutations(monkeypatch):
    """Duplicate signals coalesce; a signal on a periodic pass does not double-run."""
    assert _qualification_maintenance_events(monkeypatch, notifications=(1, 2, 4)) == [1, 2, 4, 5]


def test_qualification_observation_refresh_requested_during_observer_is_retained(monkeypatch):
    """A new committed receipt arriving during the observation reaches the next pass."""
    assert _qualification_maintenance_events(monkeypatch, during_observer=(2,)) == [2, 3, 5]


def test_machine_outcome_observer_remains_visible_without_new_creation_proof(monkeypatch, caplog):
    """Missing startup proof must not conceal an already committed outcome."""
    import logging
    import json
    import subprocess
    from types import SimpleNamespace
    from service1 import clientflow_machine_install as machine

    monkeypatch.setenv("DATABASE_URL", machine.DB_URL)
    monkeypatch.setenv("RENDER_GIT_COMMIT", "a" * 40)
    monkeypatch.delenv(machine.PROOF_ENV, raising=False)
    monkeypatch.setattr(main.Path, "is_file", lambda self: True)
    calls = []
    deployment_id = "00000000-0000-4000-8000-000000000003"

    def run(args, **kwargs):
        calls.append(args)
        return SimpleNamespace(returncode=0, stdout=json.dumps({
            "state": "already_attempted", "deployment_id": deployment_id,
            "deployment_state": "rolled_back"}), stderr="")

    monkeypatch.setattr(subprocess, "run", run)
    with caplog.at_level(logging.INFO, logger="uvicorn.error"):
        main.attempt_machine_install_once()
    assert len(calls) == 1
    assert "machine_installation_state" in caplog.text
    assert "state=rolled_back" in caplog.text
    monkeypatch.setenv("DATABASE_URL", "sqlite://")
    main.attempt_machine_install_once()
    assert len(calls) == 1


def test_machine_runtime_without_retirement_proof_is_history_only(monkeypatch):
    from contextlib import nullcontext
    from pathlib import Path
    from types import SimpleNamespace
    import pytest
    from scripts import clientflow_machine_install_runtime as runtime
    from service1 import clientflow_machine_install as machine

    monkeypatch.setattr(runtime, "ROOT", Path("/opt/display"))
    monkeypatch.setattr(runtime, "IS_PRODUCTION", True)
    monkeypatch.setattr(runtime, "engine", SimpleNamespace(
        dialect=SimpleNamespace(name="postgresql")))
    monkeypatch.setenv("DATABASE_URL", machine.DB_URL)
    monkeypatch.setenv("RENDER_GIT_COMMIT", "a" * 40)
    monkeypatch.delenv(machine.PROOF_ENV, raising=False)
    monkeypatch.setattr(runtime, "Session", lambda *a, **k: nullcontext(object()))
    monkeypatch.setattr(runtime, "collect_source_ci",
                        lambda *a: pytest.fail("unproven creation attempted source CI"))
    monkeypatch.setattr(runtime, "create_authorized_deployment",
                        lambda *a, **k: pytest.fail("unproven creation attempted an order"))
    observed = {"state": "already_attempted",
                "deployment_id": "00000000-0000-4000-8000-000000000003",
                "deployment_state": "rolled_back"}
    monkeypatch.setattr(machine, "observe_existing_attempt", lambda *a: observed)
    assert runtime.attempt() == observed
    monkeypatch.setattr(machine, "observe_existing_attempt", lambda *a: None)
    with pytest.raises(runtime.AttemptPending) as exc:
        runtime.attempt()
    assert exc.value.phase == "runtime"


def test_qualification_logs_bounded_rollback_candidates_without_script_import(monkeypatch, caplog):
    import json
    import logging
    import subprocess
    from types import SimpleNamespace
    monkeypatch.setenv("RENDER_GIT_COMMIT", "a" * 40)
    monkeypatch.setattr(main.Path, "is_file", lambda self: True)
    report = {"mode":"automatic_machine_qualification_observation",
        "runtime_commit":"a"*40, "release_id":"clientflow-1.4.6-seq-1256",
        "promotion_authorized":False,"deployment_authorized":False,
        "blockers":["selected_server_rollback"],
        "rollback_observation":{"state":"observed","rollback_authorized":False,
            "reinstall_authorized":False,"candidates":[{"sequence":1255,
            "source":"server","local_reported":True,"blockers":["source_protocol_closed"]}]}}
    from service1.clientflow_qualification_summary import MACHINE_REQUIRED, FUNCTIONAL_REQUIRED
    names = MACHINE_REQUIRED + FUNCTIONAL_REQUIRED
    report["observed_client_count"] = 1
    report["checks"] = {name: {"pass": 1, "fail": 0, "not_observed": 0} for name in names}
    report["checks"]["selected_server_rollback"] = {"pass": 0, "fail": 0, "not_observed": 1}
    report["all_required_checks_passed"] = False
    expected_counts = {"pass": len(names)-1, "fail": 0, "not_observed": 1}
    report["qualification_counts"] = {"observed_clients": 1, "required_gates": len(names),
        "gate_counts": dict(expected_counts), "client_check_counts": dict(expected_counts)}
    import builtins
    original_import = builtins.__import__

    def no_runtime_script_import(name, *args, **kwargs):
        assert name != "scripts" and not name.startswith("scripts.")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_runtime_script_import)
    monkeypatch.setattr(subprocess,"run",lambda *a,**k:SimpleNamespace(
        returncode=0,stdout=json.dumps(report),stderr=""))
    with caplog.at_level(logging.INFO,logger="uvicorn.error"):
        main.observe_machine_qualification_once()
        assert "machine_qualification_observation runtime=" in caplog.text
        assert f"gates_pass={len(names)-1} gates_fail=0 gates_not_observed=1" in caplog.text
        assert "machine_rollback_observation" in caplog.text
        assert "1255:server:source_protocol_closed" in caplog.text
        caplog.clear()
        report["rollback_observation"]["candidates"][0]["blockers"] = ["untrusted text"]
        main.observe_machine_qualification_once()
        assert "machine_qualification_observation" in caplog.text
        assert "machine_rollback_observation" not in caplog.text
        assert "untrusted text" not in caplog.text
        caplog.clear()
        report["qualification_counts"]["gate_counts"]["pass"] += 1
        main.observe_machine_qualification_once()
        assert "machine_qualification_observation runtime=" not in caplog.text
        assert "machine_rollback_observation" not in caplog.text
        caplog.clear()
        report.pop("checks")
        main.observe_machine_qualification_once()
        assert "machine_qualification_observation_pending" in caplog.text
        assert "machine_rollback_observation" not in caplog.text


def test_rollback_cycle_history_compatible_baseline_no_mutation(monkeypatch):
    from types import SimpleNamespace
    from scripts import clientflow_machine_rollback_cycle as cycle
    first = SimpleNamespace(id="fixture",state="succeeded",completed_at=object())
    monkeypatch.setattr(cycle.install,"installation_rows",lambda s:[first])
    monkeypatch.setattr(cycle.install,"observe_existing_attempt",lambda s:{"state":"already_attempted"})
    session = SimpleNamespace(exec=lambda q:SimpleNamespace(all=lambda:[]))
    monkeypatch.setattr(cycle.rollback,"CREATION_ENABLED",False)
    monkeypatch.setattr(cycle.install,"REINSTALL_CREATION_ENABLED",False)
    assert cycle.observe(session) == "history_compatible_baseline"
    monkeypatch.setattr(cycle.rollback,"CREATION_ENABLED",True)
    assert cycle.observe(session) == "history_compatible_baseline"
    monkeypatch.setattr(cycle.install,"REINSTALL_CREATION_ENABLED",True)
    assert cycle.observe(session) == "rollback_ready"
    first.state = "failed"
    assert cycle.observe(session) == "waiting_installation"


def test_machine_cycle_pending_log_has_bounded_phase(monkeypatch,caplog):
    import logging
    import subprocess
    from types import SimpleNamespace
    from service1 import clientflow_machine_install as install
    monkeypatch.setenv("DATABASE_URL",install.DB_URL)
    monkeypatch.setenv("RENDER_GIT_COMMIT","a"*40)
    monkeypatch.setattr(main.Path,"is_file",lambda self:True)
    with caplog.at_level(logging.INFO,logger="uvicorn.error"):
        monkeypatch.setattr(subprocess,"run",lambda *a,**k:SimpleNamespace(
            returncode=1,stdout="",stderr="MACHINE_ROLLBACK_CYCLE=WAIT:rollback_admission:PreparationDenied"))
        main.attempt_machine_rollback_cycle_once()
        assert "reason=rollback_admission:PreparationDenied" in caplog.text
        caplog.clear()
        monkeypatch.setattr(subprocess,"run",lambda *a,**k:SimpleNamespace(
            returncode=1,stdout="",stderr="MACHINE_ROLLBACK_CYCLE=WAIT:rollback_admission:untrusted text"))
        main.attempt_machine_rollback_cycle_once()
        assert "reason=unverified" in caplog.text
        assert "untrusted text" not in caplog.text


def test_machine_cycle_reports_requested_expiry_and_issued_phases(monkeypatch):
    from scripts import clientflow_machine_rollback_cycle as cycle
    from service1 import clientflow_managed_rollback_authority as authority
    body={"request":{"authorization_expires_at":600}}
    monkeypatch.setattr(authority,"_now",lambda:599)
    monkeypatch.setattr(cycle.prep,"_status",lambda *a:{"state":"requested"})
    assert cycle.pending_phase(None,None,body)=="rollback_wait_client"
    monkeypatch.setattr(authority,"_now",lambda:600)
    assert cycle.pending_phase(None,None,body)=="rollback_wait_expired_client"
    monkeypatch.setattr(cycle.prep,"_status",lambda *a:{"state":"cancelled"})
    assert cycle.pending_phase(None,None,body)=="rollback_wait_cancel_ack"
    monkeypatch.setattr(cycle.prep,"_status",lambda *a:{"state":"cancelled","cancellation_ack":{"fixture":True}})
    assert cycle.pending_phase(None,None,body)=="rollback_cancelled"
    monkeypatch.setattr(authority,"_now",lambda:599)
    for phase in ("approved","fenced","result_recorded","cleanup_granted"):
        monkeypatch.setattr(cycle.prep,"_status",lambda *a:{"state":"prepared","execution":{"state":phase}})
        assert cycle.pending_phase(None,None,body)=="rollback_"+phase
    from types import SimpleNamespace
    session = SimpleNamespace(get=lambda *a:None)
    row = SimpleNamespace(id="operation")
    monkeypatch.setattr(authority,"_now",lambda:600)
    monkeypatch.setattr(authority,"_marker",lambda *a:None)
    monkeypatch.setattr(cycle.prep,"_status",lambda *a:{"state":"prepared","execution":{"state":"approved"}})
    assert cycle.pending_phase(session,row,body)=="rollback_wait_expired_client"
    monkeypatch.setattr(cycle.prep,"_status",lambda *a:{"state":"prepared","execution":{"state":"fenced"}})
    assert cycle.pending_phase(session,row,body)=="rollback_fenced"


def test_completed_rotation_only_suppresses_historical_work(monkeypatch):
    from types import SimpleNamespace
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
    monkeypatch.setattr(main.Path, "is_file", lambda self: True)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: SimpleNamespace(
        returncode=0, stdout=json.dumps(report), stderr=""))
    assert main.observe_next_rotation_once() is True
    report["deployment_authorized"] = True
    assert main.observe_next_rotation_once() is False
    report["deployment_authorized"] = False
    monkeypatch.delenv(PROOF_ENV)
    assert main.observe_next_rotation_once() is False


def test_rollback_log_rechecks_each_result_and_repeats_periodically(monkeypatch):
    import pytest
    from service1 import clientflow_machine_rollback_summary as summary
    from unittest.mock import Mock
    log = Mock()
    clock = [1]
    monkeypatch.setattr(summary, "_last", None)
    monkeypatch.setattr(summary, "monotonic", lambda: clock[0])
    candidate = {"sequence": 1272, "source": "server", "local_reported": False, "blockers": []}
    report = {"state": "observed", "candidates": [candidate],
              "rollback_authorized": False, "reinstall_authorized": False}
    def show():
        summary.log_observation(log, "c" * 40, "clientflow-1.4.23-seq-1273", report)

    show()
    show()
    assert log.info.call_count == 1
    report["rollback_authorized"] = True
    with pytest.raises(ValueError):
        show()
    report["rollback_authorized"] = False
    candidate["local_reported"] = True
    show()
    assert log.info.call_count == 2 and log.info.call_args.args[-1] == 1
    clock[0] += 1800
    show()
    assert log.info.call_count == 3
    candidate["blockers"].append("signer_not_verified")
    show()
    assert log.info.call_count == 4


def test_database_outage_rolls_back_before_inventory_retry(monkeypatch):
    from unittest.mock import Mock, MagicMock
    from sqlalchemy.exc import OperationalError
    from service1 import clientflow_rotation_inventory as inventory

    sessions = [MagicMock(), MagicMock()]
    for session in sessions:
        session.__enter__.return_value = session
    monkeypatch.setattr(main, "Session", Mock(side_effect=sessions))
    schedule = Mock(side_effect=[OperationalError("unavailable", {}, OSError()), {"clients": []}])
    monkeypatch.setattr(inventory, "maintain_automatic_surveys", schedule)
    main.maintain_release_inventory_once()
    sessions[0].rollback.assert_called_once()
    sessions[0].commit.assert_not_called()
    sessions[0].__exit__.assert_called_once()
    assert schedule.call_count == 1
    main.maintain_release_inventory_once()
    sessions[1].commit.assert_called_once()
    assert schedule.call_count == 2
