"""Approved archive, actual client history and closed proposal remain distinct."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import yaml
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlmodel import Session, select

from scripts import clientflow_approved_direct as direct
from scripts import clientflow_formal_review as formal
from scripts import clientflow_machine_acceptance as worker
from scripts import review_clientflow_managed_activation as cli
from service1 import clientflow_machine_acceptance as acceptance
from service1.clientflow_rotation_planning import fingerprint
from service1.models import AuditLog

ROOT = Path(__file__).resolve().parents[2]
RUNTIME = "1" * 40
NOW = datetime(2026, 12, 25, 12, tzinfo=timezone.utc)


@pytest.fixture
def case(prior_closed_standard, promoted_1273):
    p = formal.managed.current_policy()
    r = formal.managed.load_registry()
    matrix = acceptance.verified_compatibility(r, p)
    binding = formal.archive_binding(p, r, matrix)
    prior = p.source["target_release_id"]
    target = p.target["target_release_id"]
    fleet = {"stable_release_id": prior, "control_revision": p.revision,
             "retained_contract": list(r["retained_release_ids"]), "required_artifacts": [prior],
             "database_snapshot_complete": True, "blockers": [],
             "clients": {7: {"release_id": target, "evidence": "durable_installation", "online": True}}}
    replay = {"binding_sha256": fingerprint(binding), "runtime": RUNTIME}
    observed = {7: dict(source=matrix["source_ids"][-1], journal_sha256="b"*64, recovery_sha256="c"*64)}
    return dict(policy=p, registry=r, matrix=matrix, fleet=fleet, replay=replay,
                observed=observed, exercise_id=7, admins=1)


def test_all_eligible_archives_and_closed_baseline(case):
    rows, refs, binding = direct.scope()
    assert binding == formal.archive_binding(case["policy"], case["registry"], case["matrix"])
    assert [r["snapshot"]["target_release_id"] for r in rows[:-1]] == binding["sources"]
    assert rows[-1]["snapshot"] == binding["target"]
    assert set(binding["sources"]) <= set(refs)
    assert len(set(binding["sources"]) - set(case["fleet"]["retained_contract"])) > 0
    assert not set(binding["sources"]) & set(case["registry"]["archived_qualification_ids"])
    assert binding["sources"][0] == "clientflow-1.4.0-seq-1250"
    assert case["policy"].source != rows[-2]["snapshot"] or len(rows) < 3


@pytest.mark.parametrize("index", range(22))
def test_no_source_can_be_omitted_or_replaced(case, monkeypatch, index):
    registry = case["registry"]
    if case["policy"].target["target_release_sequence"] == 1273:
        assert len(case["matrix"]["source_ids"]) == 22
    source = case["matrix"]["source_ids"][index]
    registry["transitions"] = [e for e in registry["transitions"]
        if e["source_release_id"] != source or e["revision"] != case["policy"].revision]
    monkeypatch.setattr(direct, "load_registry", lambda: registry)
    with pytest.raises(ValueError):
        direct.scope()


def test_replay_fails_closed_even_after_one_success(tmp_path, monkeypatch, case):
    rows, refs, binding = direct.scope()
    for row in rows:
        direct.historical.path_for(tmp_path, row).touch()
    monkeypatch.setattr(direct, "verify_file", lambda *args: None)
    count = []

    def run(a, b, snap, target):
        count.append(snap)
        if len(count) == 2:
            raise OSError("private diagnostic")
        return {"source": snap}
    monkeypatch.setattr(direct, "exercise", run)
    with pytest.raises(ValueError, match="Missing approved"):
        direct.replay(tmp_path, rows, refs, binding)
    assert count == [r["snapshot"] for r in rows[:-1]]
    (tmp_path / "extra.tar").touch()
    with pytest.raises(ValueError, match="inventory"):
        direct.replay(tmp_path, rows, refs, binding)


def test_production_worker_never_marks_simulation_as_health():
    compile(direct.historical.STAGING_CODE, "<archive>", "exec")
    rows, _, scope = direct.scope()
    for r in rows[:-1]:
        pair = direct.expected_pair(r["snapshot"], scope["target"])
        assert pair["test_bundle_sha256"] == scope["target"]["bundle_sha256"]
        assert pair["unsigned_stage_denied"] is False
        assert pair["activation_verified"] is pair["direct_forward_certified"] is False
        assert all(pair[k] is True for k in direct.CHECKS)


def test_workflow_uses_exact_read_only_main_and_separates_download():
    w = yaml.safe_load((ROOT / ".github/workflows" / formal.WORKFLOW).read_text())
    job = w["jobs"]["replay"]
    assert w["permissions"] == {}
    assert job["permissions"] == {"contents": "read", "actions": "read"}
    assert "github.event.workflow_run.head_sha == github.sha" in job["if"]
    assert "refs/heads/main" in job["if"]
    steps = job["steps"]
    assert tuple(s["name"] for s in steps[1:]) == formal.STEPS
    assert steps[0]["with"]["persist-credentials"] is False
    assert steps[2]["env"]["GH_TOKEN"] and "env" not in steps[4]
    assert steps[3]["with"]["python-version"] == "3.13.16"
    assert "--require-hashes -r backend/requirements.lock.txt" in steps[4]["run"]
    assert steps[4]["run"].endswith("--replay")
    assert steps[5]["with"]["path"].endswith("/approved-direct.json")


def api(binding):
    repo = {"full_name": formal.github.REPOSITORY}
    run = dict(id=19, head_sha=RUNTIME, run_attempt=2, head_branch="main", event="workflow_run",
               repository=repo, head_repository=repo, path=".github/workflows/"+formal.WORKFLOW,
               status="completed", conclusion="success")
    steps = [dict(name=name, status="completed", conclusion="success") for name in formal.STEPS]
    job = dict(id=29, name="Replay approved direct archives", head_sha=RUNTIME, run_id=19,
               run_attempt=2, status="completed", conclusion="success", steps=steps)
    item = dict(id=39, name="approved-direct-2-"+fingerprint(binding), expired=False,
                workflow_run={"id": 19, "head_sha": RUNTIME}, size_in_bytes=1100,
                expires_at="2099-12-25T00:00:00Z", digest="sha256:"+"d"*64)
    return [dict(total_count=1, workflow_runs=[run]), dict(total_count=1, jobs=[job]),
            dict(total_count=1, artifacts=[item]), dict(total_count=1, workflow_runs=[deepcopy(run)])]


@pytest.mark.parametrize("mutation", ["valid", "other_branch", "wrong_repo", "stale", "partial",
    "green_skip", "other_attempt", "substitution", "wrong_run", "expired", "duplicate", "changed",
    "missing", "no_digest", "newer_red"])
def test_workflow_provenance(monkeypatch, mutation):
    binding = {"revision": 23}
    results = api(binding)
    run, job, artifact = results[0]["workflow_runs"][0], results[1]["jobs"][0], results[2]["artifacts"][0]
    if mutation == "other_branch":
        run["head_branch"] = "test"
    elif mutation == "wrong_repo":
        run["repository"] = {"full_name": "other/repo"}
    elif mutation == "stale":
        run["head_sha"] = "c"*40
    elif mutation == "partial":
        results[1]["total_count"] += 1
    elif mutation == "green_skip":
        job["steps"][2]["conclusion"] = "skipped"
    elif mutation == "other_attempt":
        job["run_attempt"] += 1
    elif mutation == "substitution":
        artifact["name"] += "-extra"
    elif mutation == "wrong_run":
        artifact["workflow_run"]["id"] = 17
    elif mutation == "expired":
        artifact["expires_at"] = "2021-12-25T11:00:00Z"
    elif mutation == "duplicate":
        results[2] = dict(total_count=2, artifacts=[artifact, artifact])
    elif mutation == "changed":
        results[-1]["workflow_runs"][0]["run_attempt"] += 1
    elif mutation == "missing":
        results[0] = dict(total_count=0, workflow_runs=[])
    elif mutation == "no_digest":
        artifact["digest"] = ""
    elif mutation == "newer_red":
        results[0] = dict(total_count=2, workflow_runs=[run, dict(run, id=22, conclusion="failure")])
    monkeypatch.setattr(formal.github, "_get", Mock(side_effect=results))
    if mutation == "valid":
        proof = formal.observe_replay(RUNTIME, binding)
        assert proof["binding_sha256"] == fingerprint(binding) and proof["attempt"] == 2
    elif mutation in ("missing", "green_skip", "newer_red"):
        assert formal.observe_replay(RUNTIME, binding) is None
    else:
        with pytest.raises(ValueError):
            formal.observe_replay(RUNTIME, binding)


@pytest.mark.parametrize("change", ["pass", "wrong_client", "wrong_order", "duplicate", "missing",
                                     "stale", "future", "out_of_order", "substituted"])
def test_authenticated_events_must_be_contiguous(change):
    row = SimpleNamespace(id="order", requested_at=NOW-timedelta(seconds=10), completed_at=NOW)
    events = [SimpleNamespace(event_type=k, id=str(i), deployment_id=row.id, credential_id="cred",
                              received_at=NOW-timedelta(seconds=5-i), payload={})
              for i, k in enumerate(formal.EVENTS)]
    if change == "wrong_client":
        events[-1].credential_id = "other"
    elif change == "wrong_order":
        events[2].deployment_id = "other"
    elif change == "duplicate":
        events.append(events[-1])
    elif change == "missing":
        events.pop(2)
    elif change == "stale":
        events[0].received_at = NOW-timedelta(days=1)
    elif change == "future":
        events[-1].received_at = NOW+timedelta(days=1)
    elif change == "out_of_order":
        events[0].received_at = NOW
    elif change == "substituted":
        events[0].event_type = "failed"
    if change == "pass":
        assert formal.event_chain(row, events, "cred", NOW) == formal.event_chain(row, events[::-1], "cred", NOW)
    else:
        with pytest.raises(ValueError):
            formal.event_chain(row, events, "cred", NOW)


@pytest.mark.parametrize("size", [1, 100, 200])
def test_one_live_source_never_certifies_an_entire_fleet(case, size):
    clients = case["fleet"]["clients"]
    for i in range(1, size):
        clients[i+7] = dict(release_id=case["matrix"]["source_ids"][i%len(case["matrix"]["source_ids"])],
                            evidence="durable_installation", online=False)
    r = formal.assess(**case)
    assert r["closed_review_ready"] and not r["promotion_authorized"]
    assert r["authenticated_update_count"] == r["live_recovery_count"] == 1 and r["offline_count"] == size-1
    assert r["isolated_authenticated_update_count"] == r["isolated_authenticated_recovery_count"] == len(r["paths"])
    assert all(row["isolated_authenticated_update"] and row["isolated_authenticated_recovery"] for row in r["paths"])
    assert len(r["missing_authenticated_sources"]) == len(case["matrix"]["source_ids"])-1
    assert not r["direct_forward_certified"] and not r["ordinary_distribution_authorized"]
    assert r["ordinary_distribution_blockers"]


@pytest.mark.parametrize("missing", ["replay", "admin", "order", "recovery", "client", "online"])
def test_closed_review_blocks_missing_proof(case, missing):
    if missing == "replay":
        case["replay"] = None
    elif missing == "admin":
        case["admins"] = 0
    elif missing == "order":
        case["observed"].clear()
    elif missing == "recovery":
        case["observed"][7]["recovery_sha256"] = None
    elif missing == "client":
        case["fleet"]["clients"][8] = dict(release_id=None, evidence="unknown", online=False)
    elif missing == "online":
        case["fleet"]["clients"][7]["online"] = False
    outcome = formal.assess(**case)
    assert outcome["closed_review_blockers"] and not outcome["closed_review_ready"]


@pytest.mark.parametrize("change", ["coverage", "reused", "open", "binding", "overflow"])
def test_mixed_or_expanded_scope_is_denied(case, change):
    if change == "coverage":
        case["matrix"]["source_ids"].pop()
    elif change == "reused":
        case["fleet"]["clients"][8] = case["fleet"]["clients"][7]
        case["observed"][8] = case["observed"][7]
    elif change == "open":
        case["fleet"]["blockers"].append("pending")
    elif change == "binding":
        case["replay"]["binding_sha256"] = "0"*64
    else:
        case["fleet"]["clients"] = dict.fromkeys(range(201), case["fleet"]["clients"][7])
    with pytest.raises(ValueError):
        formal.assess(**case)


def test_original_order_is_the_only_direct_source(monkeypatch, case):
    p = case["policy"]
    edge = formal.managed.active_policies(p)[-1]
    row = SimpleNamespace(id="initial", requested_by_user_id=None, allow_downgrade=False)
    rows = [row, SimpleNamespace(id="server"), SimpleNamespace(id="local")]
    session = Mock()
    monkeypatch.setattr(formal.machine, "installation_rows", lambda *a, **k: rows)
    monkeypatch.setattr(formal, "matches_completed_update", lambda *a, **k: True)
    monkeypatch.setattr(formal.managed, "historical_order_policy", lambda *a: edge)
    monkeypatch.setattr(formal.managed, "require_success_evidence", Mock())
    monkeypatch.setattr(formal, "event_chain", lambda *a: "b"*64)
    binding = {"authority": formal.machine.AUTHORITY, "credential_id": "cred",
               formal.recovery.FIELD: {"failed_deployment_id": "prior", "recovery_journal_sha256": "c"*64}}
    inspect = Mock(return_value=binding)
    monkeypatch.setattr(formal.machine, "bound_order", inspect)
    proof = formal.observed_edge(session, 7, p, NOW)
    inspect.assert_called_once_with(session, row)
    assert proof["source"] == edge.source["target_release_id"]
    assert proof["failed_deployment_id"] == "prior"
    binding["authority"] = formal.machine.REINSTALL_AUTHORITY
    with pytest.raises(ValueError):
        formal.observed_edge(session, 7, p, NOW)
    rows.clear()
    assert formal.observed_edge(session, 7, p, NOW) is None


@pytest.fixture
def inputs(case, monkeypatch):
    p, r = case["policy"], case["registry"]
    monkeypatch.setattr(formal, "collect_database", lambda *a, **k: case["fleet"])
    monkeypatch.setattr(formal, "active_superadmin_count", lambda s: 1)
    original = case["observed"][7]
    original["failed_deployment_id"] = "bound-parent"
    monkeypatch.setattr(formal, "observed_edge", lambda *a: original)
    src = formal.managed.release_record(r, original["source"])["snapshot"]
    restored = dict(kind="incoming_failed_update", client_id=7, deployment_id="bound-parent",
                    failed_release_id=p.target["target_release_id"], failed_bundle_sha256=p.target["bundle_sha256"],
                    restored_release_id=original["source"], restored_bundle_sha256=src["bundle_sha256"],
                    policy_revision=p.revision)
    proposal = acceptance.closed_proposal(r, dict(revision=p.revision, stable_release_id=p.source["target_release_id"],
        stable_bundle_sha256=p.source["bundle_sha256"], fleet_open=False, fresh_install_open=False,
        cutover_enabled=False), p)
    identity = {"scope": {"runtime_commit": RUNTIME, "client_id": 7, "fleet_sha256": fingerprint([7]),
                          "registry_sha256": fingerprint(r), "security_sha256": case["matrix"]["security_sha256"]},
                "compatibility": case["matrix"], "evidence": {"source_ci_sha256": "a"*64,
                    "gate_sources": dict.fromkeys(acceptance.GATES, "test"), "calendar_sha256": "2"*64,
                    "recovery_sha256": "3"*64}, "runtime_ci_sha256": "c"*64}
    return dict(policy=p, registry=r, identity=identity, decision="d"*64, proposal=proposal, replay=case["replay"],
                report={"checks": [dict(check="authenticated_recovery", proofs=[restored])]}, now=NOW)


@pytest.mark.parametrize("field", ["client_id", "deployment_id", "restored_release_id", "failed_release_id",
                                   "policy_revision", "kind", "failed_bundle_sha256", "restored_bundle_sha256"])
def test_other_genuine_recovery_cannot_substitute_for_original_retry(inputs, field):
    inputs["report"]["checks"][0]["proofs"][0][field] = "changed"
    with pytest.raises(ValueError, match="original retry"):
        formal.review(None, **inputs)


@pytest.mark.parametrize("field", ["unchanged", "technical_decision", "review_sha256", "proposal_sha256", "runtime",
                                   "replay", "registry_sha256", "source", "bundle_sha256", "revision", "blocked"])
def test_exact_closed_proposal_only(inputs, field):
    r = formal.review(None, **inputs)
    expected = r["review_sha256"]
    revision = inputs["policy"].revision+1
    if field == "unchanged":
        change = formal.prepare_closed_change(r, expected_review=expected, expected_revision=revision)
        assert change["control"]["revision"] == revision and change["prior_control"]["revision"] == revision-1
        assert change["requires_separate_authorization"] and change["ordinary_distribution_blockers"]
        assert not any(v for k, v in change.items() if k.endswith("_authorized"))
        for key in ("fleet_open", "fresh_install_open", "cutover_enabled"):
            assert change["control"][key] is False
        return
    if field == "revision":
        revision += 1
    elif field == "blocked":
        inputs["replay"] = None
        r = formal.review(None, **inputs)
        expected = r["review_sha256"]
    else:
        r[field] = "0"*64
    with pytest.raises(ValueError):
        formal.prepare_closed_change(r, expected_review=expected, expected_revision=revision)


@pytest.mark.parametrize("args", [["--record-closed-review"], ["--formal-review", "--apply-promotion"],
    ["--formal-review", "--expected-revision", "24"], ["--formal-rev"],
    ["--prepare-closed-change", "--confirm-dependency-review"], ["--apply-promotion", "--expected-review-sha256", "a"*64],
    ["--record-closed-review", "--expected-review-sha256", "a"*64, "--expected-revision", "24"]])
def test_review_flags_cannot_apply_or_write_implicitly(args, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["review", *args])
    with pytest.raises((SystemExit, ValueError)):
        cli.main()


@pytest.mark.parametrize("blocked", [True, False])
def test_read_only_operator_cli(inputs, monkeypatch, capsys, blocked):
    from service1 import db
    if blocked:
        inputs["replay"] = None
    r = formal.review(None, **inputs)
    monkeypatch.setattr(sys, "argv", ["review", "--formal-review"])
    monkeypatch.setattr(cli, "ROOT", Path("/opt/display"))
    monkeypatch.setenv("CLIENTFLOW_RELEASE_ARTIFACT_DIR", str(worker.STORE))
    monkeypatch.setattr(db, "engine", SimpleNamespace(
        dialect=SimpleNamespace(name="postgresql"), url=make_url(worker.machine.DB_URL)))
    run = Mock(return_value=r)
    monkeypatch.setattr(worker, "run", run)
    assert cli.main() == (3 if blocked else 0)
    run.assert_called_once_with(write=False, formal=True)
    lines = capsys.readouterr().out.splitlines()
    assert json.loads(lines[-2]) == r and "PROMOTION_AUTHORIZED=NO" in lines[-1]


def test_atomic_operator_audit_on_disposable_postgres(inputs, monkeypatch, tmp_path):
    from sqlalchemy.schema import CreateTable
    url = make_url(os.environ.get("DATABASE_URL", "sqlite://"))
    if (url.get_backend_name() != "postgresql" or url.host not in ("localhost", "127.0.0.1")
            or url.database != "planiq_ci" or url.query):
        pytest.skip("Only runs against disposable local planiq_ci")
    p = inputs["policy"]
    r = formal.review(None, **inputs)
    engine = create_engine(url, pool_size=2, pool_use_lifo=True, max_overflow=0)
    monkeypatch.setattr(worker, "STORE", tmp_path)
    monkeypatch.setattr(worker.managed, "require_control_binding", Mock())

    def evaluate(reader, **kwargs):
        assert reader.execute(text("SHOW transaction_read_only")).scalar_one() == "on"
        assert not kwargs["write"] and kwargs["formal"]
        return r

    monkeypatch.setattr(worker, "_evaluate", evaluate)
    fd = os.open(tmp_path, os.O_RDONLY)
    try:
        with engine.begin() as conn:
            ddl = str(CreateTable(AuditLog.__table__).compile(dialect=conn.dialect))
            conn.execute(text(ddl.replace("CREATE TABLE", "CREATE TEMP TABLE", 1)))
            conn.execute(text("CREATE TEMP TABLE client (id INTEGER PRIMARY KEY)"))
            conn.execute(text("INSERT INTO client VALUES (7)"))

        def perform(age=0):
            return worker._transaction(engine, policy=p, runtime=RUNTIME, ci={}, runtime_ci={}, write=False,
                formal=True, operator=(r["review_sha256"], p.revision+1), fd=fd, started=time.monotonic()-age)
        with pytest.raises(ValueError, match="Stale decision"):
            perform(150)
        assert perform()["operator_review"] == "recorded"
        assert perform()["operator_review"] == "already_recorded"
        with Session(engine) as session:
            event, = session.exec(select(AuditLog)).all()
            assert event.is_critical and event.actor_user_id is None
            assert not event.details["promotion_authorized"]
            event.details = {**event.details, "promotion_authorized": True}
            session.add(event)
            session.commit()
        with pytest.raises(ValueError, match="Conflicting"):
            perform()
    finally:
        os.close(fd)
        engine.dispose()


@pytest.mark.parametrize("fault", ["wrong_source", "wrong_key", "early_success", "altered_tar", None])
def test_two_authenticated_transfers_and_proofs(case, tmp_path, fault):
    import hashlib
    from scripts.clientflow_isolated_authority import authority, EVENTS
    from scripts.clientflow_isolated_client import Client
    from clientflow_release.update_auth import generate_update_key
    from clientflow_release.updater_transport import UpdaterTransportError

    source = case["policy"].source
    payload = b"small transfer fixture"
    target = dict(case["policy"].target, bundle_sha256=hashlib.sha256(payload).hexdigest(),
                  bundle_size=len(payload))
    final = tmp_path / "approved.tar"
    final.write_bytes(payload)
    with authority(tmp_path, source, target, final) as (exchange, settings):
        config = dict(settings=settings, target=target, operations=exchange.operations, binding=dict(exchange.binding))
        client = Client(config, ROOT / "client/release/lib")
        if fault == "altered_tar":
            final.write_bytes(b"x" * len(payload))
            with pytest.raises(RuntimeError, match="Authenticated download mismatch"):
                client.download(0)
        else:
            assert Path(client.download(0)).read_bytes() == payload
            if fault == "wrong_source":
                client.binding["source"] = target["target_release_id"]
            if fault == "wrong_key":
                generate_update_key(Path(settings["private_key"]))
            if fault:
                with pytest.raises(UpdaterTransportError):
                    client.report("succeeded" if fault == "early_success" else "staged")
            else:
                for index, event in enumerate(EVENTS):
                    if index == 4:
                        assert Path(client.download(1)).read_bytes() == payload
                    client.report(event)
                proof = exchange.evidence()
                assert proof["authenticated_downloads"] == 2 and len(exchange.events) == 7
                assert len(set(exchange.operations)) == 2
                assert settings["credential_id"] not in json.dumps(proof)
                return
        with pytest.raises(ValueError, match="Incomplete isolated"):
            exchange.evidence()


@pytest.mark.parametrize("value", ['null', '{}', '[]', '{"review_sha256":1,"review_sha256":2}', 'x'*1025])
def test_malformed_git_selection_fails_closed(value, tmp_path, monkeypatch):
    from service1 import clientflow_closed_selection as closed
    path = tmp_path / "selection.json"
    monkeypatch.setattr(closed, "FILE", path)
    assert closed.selection() is None
    path.write_text(value)
    with pytest.raises(ValueError):
        closed.selection()


@pytest.mark.parametrize("args", [["--authorize-closed-promotion"], ["--formal-review", "--confirm-closed-promotion"],
    ["--authorize-closed-promotion", "--expected-review-sha256", "a"*64, "--expected-revision", "24",
     "--expected-proposal-sha256", "b"*64], ["--record-closed-review", "--confirm-closed-promotion"]])
def test_authority_cannot_be_inferred(args, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["review", *args])
    with pytest.raises(ValueError):
        cli.main()


def test_closed_commit_is_atomic_and_recoverable(inputs, monkeypatch, tmp_path):
    from sqlalchemy.schema import CreateTable
    from scripts import clientflow_closed_promotion as promotion
    from scripts import audit_clientflow_managed_retention as inventory
    from service1 import clientflow_closed_selection as closed
    from service1 import clientflow_managed_rollout as managed
    from service1.clientflow_closed_correction_transaction import _control_row
    from service1.clientflow_release_admin_models import ClientFlowReleaseControl as Control

    url = make_url(os.environ.get("DATABASE_URL", "sqlite://"))
    if (url.get_backend_name() != "postgresql" or url.host not in ("localhost", "127.0.0.1")
            or url.database != "planiq_ci" or url.query):
        pytest.skip("Only runs against disposable local planiq_ci")
    p = inputs["policy"]
    inputs["replay"]["expires_at"] = (NOW + timedelta(hours=1)).isoformat()
    identity = inputs["identity"]
    identity["proposal_sha256"] = fingerprint(inputs["proposal"])
    inputs["decision"] = fingerprint(identity)
    result = formal.review(None, **inputs)
    label, proposal = result["review_sha256"], result["proposal_sha256"]
    expected = dict(expected_review=label, expected_revision=p.revision+1)
    change = formal.prepare_closed_change(result, **expected)
    before, after = change["prior_control"], change["control"]
    engine = create_engine(url, pool_size=1, max_overflow=0)
    monkeypatch.setattr(closed, "FILE", tmp_path / "selection.json")
    try:
        with engine.begin() as conn:
            for model in (AuditLog, Control, managed.Client):
                ddl = str(CreateTable(model.__table__, include_foreign_key_constraints=[]).compile(dialect=conn.dialect))
                conn.execute(text(ddl.replace("CREATE TABLE", "CREATE TEMP TABLE", 1)))
            conn.execute(Control.__table__.insert().values(id=1, **before, updated_at=NOW.replace(tzinfo=None)))
        with Session(engine) as db, db.begin():
            db.add(managed.Client(id=7, name="qualification", status="approved"))
            initial = formal.record_closed_review(db, result, **expected)
            with pytest.raises(ValueError, match="Prior exact"):
                promotion.authorize(db, result, initial, proposal, now=NOW)
        with Session(engine) as db, db.begin():
            reviewed = formal.record_closed_review(db, result, **expected)
            for digest, at in (("9"*64, NOW), (proposal, NOW+timedelta(days=1))):
                with pytest.raises(ValueError, match="Prior exact"):
                    promotion.authorize(db, result, reviewed, digest, now=at)
            answer = promotion.authorize(db, result, reviewed, proposal, now=NOW)
            assert promotion.authorize(db, result, reviewed, proposal, now=NOW) == answer
            assert _control_row(db.connection()) == before
        selected = answer["selection"]
        closed.FILE.write_text(json.dumps(selected))
        monkeypatch.setattr(managed, "require_managed_interlocks", lambda: None)
        monkeypatch.setattr(managed, "require_quiescent_release_authority", lambda *a, **k: None)
        monkeypatch.setattr(worker, "_identity", lambda *a: identity["scope"])
        monkeypatch.setattr(acceptance, "require_no_human_decision", lambda *a: None)
        observed = dict(release_id=p.target["target_release_id"], online=False, evidence="durable_installation")
        monkeypatch.setattr(inventory, "installed_observation", lambda *a, **k: observed)
        original = SimpleNamespace(is_critical=True, actor_user_id=None, status="success",
            details=dict(identity=identity, identity_sha256=fingerprint(identity), gate_count=33,
                decision="technical_acceptance", promotion_authorized=False, deployment_authorized=False,
                human_attestation_created=False))
        monkeypatch.setattr(acceptance, "previous", lambda *a: original)
        with Session(engine) as db, db.begin(), pytest.raises(ValueError):
            promotion.apply_locked(db, selected, now=NOW)
        monkeypatch.setattr(managed, "load_catalog", lambda: answer["catalog"])
        with Session(engine) as db, db.begin():
            for key in selected:
                with pytest.raises(ValueError):
                    promotion.apply_locked(db, dict(selected, **{key: "0"*64}), now=NOW)
            with pytest.raises(ValueError, match="stale"):
                promotion.apply_locked(db, selected, now=NOW+timedelta(days=1))
            original.details["gate_count"] = 32
            with pytest.raises(ValueError, match="Technical"):
                promotion.apply_locked(db, selected, now=NOW)
            original.details["gate_count"] = 33
            observed["release_id"] = p.source["target_release_id"]
            with pytest.raises(ValueError, match="Fleet"):
                promotion.apply_locked(db, selected, now=NOW)
            observed["release_id"] = p.target["target_release_id"]
        with pytest.raises(RuntimeError, match="lost peer"):
            with engine.begin() as conn:
                with Session(bind=conn, join_transaction_mode="rollback_only") as db:
                    proof = promotion.apply_locked(db, selected, now=NOW)
                    db.commit()
                assert _control_row(conn) == after
                raise RuntimeError("lost peer")
        with Session(engine) as db, db.begin():
            assert _control_row(db.connection()) == before
            assert closed.event(db, p, closed.COMPLETION, label) is None
            assert promotion.apply_locked(db, closed.selection(), now=NOW) == proof
        # A new runtime may suppress duplicate work only with the bound receipt.
        assert worker._already_observed(engine, p, "f"*40) is True
        with Session(engine) as db, db.begin():
            assert promotion.apply_locked(db, selected, now=NOW+timedelta(days=2)) == proof
            assert _control_row(db.connection()) == after
            assert closed.require_observed_control(db, p).revision == p.revision+1
            with pytest.raises(ValueError):
                managed.require_control_binding(db, p)
            assert len(db.exec(select(AuditLog)).all()) == 3
            db.execute(text("DELETE FROM audit_logs WHERE action=:action"), {"action": closed.COMPLETION})
            with pytest.raises(ValueError, match="Missing matching completion"):
                promotion.apply_locked(db, selected, now=NOW)
        with pytest.raises(ValueError, match="Missing exact closed transition"):
            worker._already_observed(engine, p, "f"*40)
    finally:
        engine.dispose()


@pytest.mark.parametrize("gate", acceptance.GATES)
def test_missing_gate_reference_cannot_enter_review(inputs, gate):
    del inputs["identity"]["evidence"]["gate_sources"][gate]
    with pytest.raises(ValueError, match="qualification references"):
        formal.review(None, **inputs)


def test_runtime_probe_observes_process_and_identity(tmp_path):
    from scripts.clientflow_isolated_client import runtime_health
    root = tmp_path / "layout"
    release = root / "releases" / "approved"
    package = release / "release/lib/clientflow_release"
    package.mkdir(parents=True)
    (package / "__init__.py").touch()
    (package / "transaction.py").write_text(
        "from pathlib import Path\nclass Layout:\n"
        "    def __init__(self, path): self.root, self.releases = path, path / 'releases'\n"
        "def _health_check(layout, rid, timeout):\n"
        "    if not (layout.releases / rid / 'ready').exists(): raise ValueError('not ready')\n")
    (release / "ready").touch()
    import venv
    venv.EnvBuilder(with_pip=False).create(release / "runtime")
    site, = (release / "runtime/lib").glob("python*/site-packages")
    (site / "clientflow_runtime.py").write_text("__version__ = '1.0'\n")
    metadata = site / "clientflow_runtime-1.0.dist-info"
    metadata.mkdir()
    (metadata / "METADATA").write_text("Name: clientflow-runtime\nVersion: 1.0\n")
    layout = SimpleNamespace(root=root, active=root / "active")
    layout.active.symlink_to(release)
    assert runtime_health(layout, "approved", "1.0", False)
    assert runtime_health(layout, "approved", "1.0", True) is False
    for rid, version in (("substitute", "1.0"), ("approved", "2.0")):
        with pytest.raises(RuntimeError, match="runtime probe"):
            runtime_health(layout, rid, version, False)
    (release / "ready").unlink()
    with pytest.raises(RuntimeError, match="runtime probe"):
        runtime_health(layout, "approved", "1.0", True)
