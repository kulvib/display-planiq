"""I667. Fixture observations never reach the live entry point."""
from contextlib import nullcontext
from copy import deepcopy
from datetime import datetime, timezone, timedelta
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlmodel import Session, select

from scripts import clientflow_machine_acceptance as worker
from scripts import clientflow_qualification_source_ci as ci
from service1 import clientflow_machine_acceptance as a
from service1.clientflow_rotation_planning import fingerprint
from service1.models import AuditLog

BOOT = "11111111-2222-4333-8444-555555555555"
RUNTIME = "1" * 40
NOW = datetime(2026, 12, 25, 10, tzinfo=timezone.utc)


def source(commit):
    return {"repository": ci.REPOSITORY, "run_id": 121, "run_attempt": 2, "source_commit": commit,
            "jobs": [{"id": i + 1, "name": name, "conclusion": "success"}
                     for i, name in enumerate(sorted(ci.PARALLEL_CORE | ci.SCOPED))]}


def seal(report):
    report.pop("observation_sha256", None)
    report["observation_sha256"] = fingerprint(report)
    return report


@pytest.fixture
def case(prior_closed_standard, promoted_1273):
    policy = a.managed.current_policy()
    target = policy.target
    epoch = SimpleNamespace(client_id=7, id="installation-1", completed_at=NOW - timedelta(days=1))
    rows = {name: {"check": name, "state": "PASS", "source": "fixture"} for name in a.GATES}
    rows["live_domains_same_boot"]["evidence"] = {"boot_id": BOOT}
    rows["calendar_scheduled_sleep_wake_reboot"]["evidence"] = {
        "boot_id": BOOT, "scheduled_sleep_verified": True, "calendar_reboot_verified": True,
        "kiosk_restored_verified": True, "sleep_at": "2026-12-24T21:00:20+00:00",
        "scheduled_wake_at": "2026-12-25T08:00:00+00:00",
        "reboot_accepted_at": "2026-12-25T08:00:30+00:00", "new_boot_at": "2026-12-25T08:00:45+00:00"}
    rows["exact_release_source_ci"]["evidence"] = source(target["source_commit"])
    rows["authenticated_recovery"].update(
        recovery_inventory={"candidate_count": 1, "rejected_by_stage": {}},
        proofs=[{"kind": "incoming_failed_update", "client_id": 7, "deployment_id": "recovery",
                 "failed_release_id": target["target_release_id"], "failed_bundle_sha256": target["bundle_sha256"],
                 "restored_release_id": policy.source["target_release_id"],
                 "restored_bundle_sha256": policy.source["bundle_sha256"], "policy_revision": policy.revision}])
    report = seal({"schema_version": 1, "mode": "read_only_general_release_machine_qualification",
        "observed_at": NOW.isoformat(), "runtime_commit": RUNTIME, "client_id": 7, "release": dict(target),
        "policy_revision": policy.revision, "checks": list(rows.values()), "blockers": [],
        "technical_checks_passed": True, "all_required_checks_passed": True, "human_attestation_created": False,
        "promotion_authorized": False, "deployment_authorized": False, "deletion_authorized": False,
        "rotation_authorized": False})
    return dict(report=report, policy=policy, epoch=epoch, runtime=RUNTIME, now=NOW,
                ci=source(target["source_commit"]))


def control(policy):
    return dict(stable_release_id=policy.source["target_release_id"],
                stable_bundle_sha256=policy.source["bundle_sha256"], revision=policy.revision,
                cutover_enabled=False, fleet_open=False, fresh_install_open=False)


def test_pinned_matrix_and_real_closed_proposal(case):
    p = case["policy"]
    registry = a.managed.load_registry()
    matrix = a.verified_compatibility(registry, p)
    assert matrix["preparation_count"] == len(registry["releases"]) - len(registry["archived_qualification_ids"]) - 1
    assert matrix["direct_forward_certified"] is False
    assert len(set(matrix["source_ids"])) == matrix["preparation_count"]
    assert a.evidence_binding(**case)["boot_id"] == BOOT
    plan = a.closed_proposal(registry, control(p), p)
    assert not any(v for k, v in plan.items() if k.endswith("_authorized"))
    assert plan["control"] == dict(control(p), revision=p.revision + 1,
        stable_release_id=p.target["target_release_id"], stable_bundle_sha256=p.target["bundle_sha256"])
    assert plan["catalog"]["catalog_sequence"] == p.target["target_release_sequence"]


@pytest.mark.parametrize("flag", ["cutover_enabled", "fleet_open", "fresh_install_open"])
def test_open_control_denied(case, flag):
    p = case["policy"]
    with pytest.raises(ValueError):
        a.closed_proposal(a.managed.load_registry(), dict(control(p), **{flag: True}), p)


@pytest.mark.parametrize("change", ["missing", "duplicate", "source", "candidate", "status",
                                    "authority", "archive", "removed_source"])
def test_every_matrix_binding_is_mandatory(case, monkeypatch, change):
    original = a.pinned_document

    def corrupt(*args):
        data = original(*args)
        pairs = data["matrix_pairs"]
        if change == "missing":
            pairs.pop()
        elif change == "duplicate":
            pairs[-1] = pairs[0]
        elif change == "removed_source":
            pairs.pop(0)
        elif change == "archive":
            data["archive_report"]["matrix_run_id"] += 1
        else:
            field = {"source": "source_bundle_sha256", "candidate": "candidate_sha256",
                     "status": "status", "authority": "direct_forward_certified"}[change]
            pairs[0][field] = True if change == "authority" else "invalid"
        data["archive_report"]["matrix_pairs"] = deepcopy(pairs)
        return data

    monkeypatch.setattr(a, "pinned_document", corrupt)
    with pytest.raises(ValueError):
        a.verified_compatibility(a.managed.load_registry(), case["policy"])


@pytest.mark.parametrize("gate", a.GATES)
@pytest.mark.parametrize("state", ["FAIL", "NOT_OBSERVED"])
def test_no_gate_waiver_even_with_forged_total(case, gate, state):
    report = case["report"]
    next(r for r in report["checks"] if r["check"] == gate)["state"] = state
    seal(report)
    with pytest.raises(ValueError):
        a.evidence_binding(**case)


@pytest.mark.parametrize("change", ["client", "runtime", "version", "digest", "revision", "ci",
                                    "recovery", "credential_epoch", "boot", "reboot", "source", "missing",
                                    "duplicate", "promotion_authorized", "deployment_authorized",
                                    "rotation_authorized", "deletion_authorized", "human_attestation_created"])
def test_substitution_denied(case, change):
    r = case["report"]
    if change == "client":
        r["client_id"] = 8
    elif change == "runtime":
        r["runtime_commit"] = "2" * 40
    elif change in ("source", "version"):
        r["release"]["source_commit" if change == "source" else "bundle_sha256"] = "f" * 64
    elif change == "revision":
        r["policy_revision"] += 1
    elif change == "ci":
        case["ci"]["run_attempt"] += 1
    elif change == "recovery":
        next(row for row in r["checks"] if "proofs" in row)["proofs"][0]["client_id"] += 1
    elif change == "credential_epoch":
        case["epoch"].completed_at = NOW - timedelta(minutes=5)
    elif change in ("boot", "reboot"):
        r["checks"][-1]["evidence"]["boot_id" if change == "boot" else "calendar_reboot_verified"] = "wrong"
    elif change == "missing":
        r["checks"].pop()
    elif change == "duplicate":
        r["checks"][0] = r["checks"][1]
    elif change != "digest":
        r[change] = True
    seal(r)
    if change == "digest":
        r["observation_sha256"] = "0"*64
    with pytest.raises(ValueError):
        a.evidence_binding(**case)


@pytest.fixture
def simulated(case, monkeypatch):
    # Simulate the external durable journals only. Actual registry, matrix,
    # proposal, observation validation, persistence and idempotence run here.
    p, epoch = case["policy"], case["epoch"]
    scope = dict(client_id=epoch.client_id, installation_epoch=epoch.id, boot_id=BOOT,
                 runtime_commit=RUNTIME, security_sha256=fingerprint(a.read_release_security_policy()))
    monkeypatch.setattr(worker, "_identity", lambda *args: dict(scope))
    monkeypatch.setattr(worker, "_now", lambda: NOW)
    monkeypatch.setattr(worker, "resolve", lambda *args, **kw: (epoch, p))
    monkeypatch.setattr(worker.managed, "lock_system_client", lambda *args: None)
    monkeypatch.setattr(worker.managed, "require_control_binding",
                        lambda *args, **kw: SimpleNamespace(model_dump=lambda: control(p)))
    monkeypatch.setattr(worker, "observe_fleet_qualification", lambda *args, **kw: [case["report"]])
    monkeypatch.setattr(a, "require_no_human_decision", lambda *args: None)
    return dict(policy=p, runtime=RUNTIME, ci=case["ci"], runtime_ci=source(RUNTIME))


def test_record_is_separate_idempotent_and_rechecked(simulated, monkeypatch):
    monkeypatch.setattr(worker, "_observer", lambda session, write: nullcontext(session))
    engine = create_engine("sqlite://")
    AuditLog.__table__.create(engine)
    with Session(engine) as session:
        with pytest.raises(ValueError, match="Matching machine"):
            worker._evaluate(session, write=False, **simulated)
        first = worker._evaluate(session, write=True, **simulated)
        assert first["state"] == "recorded"
        assert worker._evaluate(session, write=True, **simulated)["state"] == "already_recorded"
        assert worker._evaluate(session, write=False, **simulated)["decision_sha256"] == first["decision_sha256"]
        rows = session.exec(select(AuditLog)).all()
        assert len(rows) == 1 and rows[0].actor_user_id is None and rows[0].is_critical
        assert rows[0].details["human_attestation_created"] is False
        assert "browser_document" not in json.dumps(rows[0].details)
        monkeypatch.setattr(worker, "observe_fleet_qualification", lambda *a, **k: [])
        with pytest.raises(ValueError):
            worker._evaluate(session, write=False, **simulated)


def test_human_record_blocks_both_directions(case):
    session = Mock()
    session.exec.return_value.first.return_value = "prior-decision"
    with pytest.raises(ValueError):
        a.require_no_human_decision(session, case["policy"].target)


@pytest.mark.parametrize("seconds", [-1, 121])
def test_stale_or_future_decision_rejected(case, seconds):
    with pytest.raises(ValueError, match="Expired"):
        a.record(None, case["policy"], {}, case["report"], write=True, now=NOW+timedelta(seconds=seconds))


def test_no_json_input_or_implicit_write(monkeypatch):
    for args in ([], ["--record", "pass.json"], ["--apply"], ["--record", "--review"]):
        monkeypatch.setattr(sys, "argv", ["worker", *args])
        assert worker.main() == 2


def test_worker_bounded_and_no_raw_failure_in_logs(monkeypatch, caplog):
    monkeypatch.setenv("RENDER_GIT_COMMIT", RUNTIME)
    monkeypatch.setattr(Path, "is_file", lambda self: True)
    def denied(cmd, **kwargs):
        assert cmd[-1] == "--record" and len(cmd) == 4 and kwargs["timeout"] == 150
        return SimpleNamespace(returncode=1, stderr="do-not-emit-sql")
    monkeypatch.setattr(subprocess, "run", denied)
    with caplog.at_level("INFO", logger="uvicorn.error"):
        a.attempt_once()
    assert "machine_acceptance_pending" in caplog.text and "do-not-emit" not in caplog.text


def test_postgres_serialization_and_atomic_rollback(simulated, monkeypatch, tmp_path):
    url = make_url(os.environ.get("DATABASE_URL", "sqlite://"))
    if (url.get_backend_name() != "postgresql" or url.host not in ("localhost", "127.0.0.1")
            or url.database != "planiq_ci" or url.query):
        pytest.skip("Only runs against disposable local planiq_ci")
    # Two independent connections. Only a temporary session-local audit table.
    engine = create_engine(url, pool_size=2, pool_use_lifo=True, max_overflow=0)
    other = create_engine(url)
    monkeypatch.setattr(worker, "STORE", tmp_path)
    fd = os.open(tmp_path, os.O_RDONLY)
    try:
        with engine.begin() as conn:
            from sqlalchemy.schema import CreateTable
            ddl = str(CreateTable(AuditLog.__table__).compile(dialect=conn.dialect))
            conn.execute(text(ddl.replace("CREATE TABLE", "CREATE TEMP TABLE", 1)))
        def run(write=True, age=0):
            return worker._transaction(engine, write=write, fd=fd,
                started=time.monotonic()-age, **simulated)
        with other.begin() as lock:
            lock.execute(text("SELECT pg_advisory_xact_lock(667, 1)"))
            with pytest.raises(ValueError, match="in progress"):
                run()
        with pytest.raises(ValueError, match="Stale decision"):
            run(age=150)
        assert run()["state"] == "recorded"
        assert run()["state"] == run(False)["state"] == "already_recorded"
        with Session(engine) as session:
            assert len(session.exec(select(AuditLog)).all()) == 1
    finally:
        os.close(fd)
        other.dispose()
        engine.dispose()


@pytest.mark.parametrize("size", [1, 100])
def test_exercise_scope_and_credential_rotation(case, monkeypatch, size):
    p, epoch = case["policy"], case["epoch"]
    approved = set(range(7, 7+size))
    monkeypatch.setattr(worker, "qualification_clients", lambda s, policy, clients: clients & {7})
    monkeypatch.setattr(worker.managed, "latest_order", lambda *args: epoch)
    statuses = [(name, BOOT, name+"-credential") for name in ("display", "status", "system")]

    def read(rows):
        session = Mock()
        session.exec.side_effect = [Mock(all=lambda: list(approved)), Mock(all=lambda: rows)]
        return worker._identity(session, p, RUNTIME)

    before = read(statuses)
    assert before["client_id"] == 7
    statuses[0] = ("display", BOOT, "new")
    assert before["credential_set_sha256"] != read(statuses)["credential_set_sha256"]
    statuses[0] = ("display", "another-boot", "new")
    with pytest.raises(ValueError):
        read(statuses)
    approved.clear()
    with pytest.raises(ValueError):
        read(statuses)
    approved.update(range(worker.MAX_REVIEW_CLIENTS+1))
    with pytest.raises(ValueError):
        read(statuses)


def test_wrong_runtime_or_ci_never_writes(simulated, monkeypatch):
    monkeypatch.delenv("RENDER_GIT_COMMIT", raising=False)
    for write in (False, True):
        with pytest.raises(ValueError, match="Wrong acceptance runtime"):
            worker.run(write=write)
        with pytest.raises(ValueError, match="runtime CI"):
            worker._evaluate(None, write=write, **dict(simulated, runtime_ci=source("2" * 40)))


def test_cli_read_only_and_exclusive(monkeypatch, capsys):
    from scripts import review_clientflow_managed_activation as cli
    from service1 import db
    monkeypatch.setattr(cli, "ROOT", Path("/opt/display"))
    monkeypatch.setenv("CLIENTFLOW_RELEASE_ARTIFACT_DIR", str(worker.STORE))
    monkeypatch.setattr(db, "engine", SimpleNamespace(
        dialect=SimpleNamespace(name="postgresql"), url=make_url(worker.machine.DB_URL)))
    review = Mock(return_value={"promotion_authorized": False})
    monkeypatch.setattr(worker, "run", review)
    monkeypatch.setattr(sys, "argv", ["cli", "--machine-promotion"])
    assert cli.main() == 0
    assert "VERIFIED_ONLY" in capsys.readouterr().out
    sys.argv.append("--apply-promotion")
    with pytest.raises(SystemExit):
        cli.main()
    review.assert_called_once_with(write=False)


def test_ci_rerun_does_not_duplicate_or_mask_changed_evidence(simulated, monkeypatch):
    monkeypatch.setattr(worker, "_observer", lambda session, write: nullcontext(session))
    engine = create_engine("sqlite://")
    AuditLog.__table__.create(engine)
    with Session(engine) as session:
        first = worker._evaluate(session, write=True, **simulated)
        simulated["runtime_ci"]["run_attempt"] += 1
        again = worker._evaluate(session, write=False, **simulated)
        assert again["decision_sha256"] == first["decision_sha256"]
        row = session.exec(select(AuditLog)).one()
        row.details["identity"]["evidence"]["recovery_sha256"] = "0"*64
        with pytest.raises(ValueError, match="Conflicting"):
            worker._evaluate(session, write=True, **simulated)


def test_worker_rechecks_both_commits_and_exact_retention(case, tmp_path, monkeypatch):
    from service1 import db
    from scripts import audit_clientflow_release_retention as inventory
    p = case["policy"]
    monkeypatch.setattr(db, "IS_PRODUCTION", True)
    monkeypatch.setattr(db, "engine", SimpleNamespace(
        dialect=SimpleNamespace(name="postgresql"), url=make_url(worker.machine.DB_URL)))
    monkeypatch.setenv("DATABASE_URL", worker.machine.DB_URL)
    monkeypatch.setenv("RENDER_GIT_COMMIT", RUNTIME)
    monkeypatch.setattr(worker, "ROOT", Path("/opt/display"))
    monkeypatch.setattr(worker, "STORE", tmp_path)
    monkeypatch.setattr(worker, "_artifact_root", lambda: tmp_path)
    monkeypatch.setattr(worker, "_open_secure_directory", lambda path: os.open(path, os.O_RDONLY))
    monkeypatch.setattr(worker, "_already_observed", lambda *args: True)
    calls = []
    monkeypatch.setattr(worker, "observe_source_ci", lambda sha: calls.append(sha) or source(sha))
    registry = a.managed.load_registry()
    rows = []
    for rid in registry["retained_release_ids"]:
        snap = a.managed.release_record(registry, rid)["snapshot"]
        rows.append(dict(release_id=rid, version=snap["target_version"],
            release_sequence=snap["target_release_sequence"], size_bytes=snap["bundle_size"],
            sha256=snap["bundle_sha256"], source_commit=snap["source_commit"],
            approval_reference=snap["release_approval_reference"]))
    monkeypatch.setattr(inventory, "inspect_store", lambda root, require_three: {
        "invalid_artifacts": [], "approved_count": len(rows),
        "protected_latest": rows, "older_review_only": []})
    decision = Mock(return_value={"state": "already_recorded"})
    monkeypatch.setattr(worker, "_transaction", decision)
    assert worker.run(write=True)["state"] == "unchanged"
    assert not calls and not decision.called
    assert worker.run(write=False)["state"] == "already_recorded"
    assert calls == [p.target["source_commit"], RUNTIME]
    assert decision.call_args.kwargs["write"] is False
    rows.pop()
    with pytest.raises(ValueError):
        worker.run(write=False)
    assert decision.call_count == 1
