"""The trigger fallback must journal before dispatch and never retry uncertainty."""
from datetime import datetime, timedelta, timezone
import json

import pytest
import yaml

from scripts import clientflow_release_reconcile as reconcile


def test_half_hourly_fallback_and_manual_recovery_share_one_serialized_main_job():
    path = reconcile.ROOT / ".github/workflows/release-reconcile.yml"
    workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert workflow["on"] == {"schedule": [{"cron": "17,47 * * * *"}], "workflow_dispatch": None}
    assert workflow["concurrency"] == {
        "group": "clientflow-technical-reconciliation", "cancel-in-progress": False,
    }
    assert set(workflow["jobs"]) == {"reconcile"}
    job = workflow["jobs"]["reconcile"]
    assert job["if"] == "github.ref == 'refs/heads/main'"
    assert job["permissions"] == {"contents": "read", "actions": "write"}
    checkout, plan, journal, execute = job["steps"]
    assert checkout["with"]["ref"] == "${{ github.sha }}"
    assert plan["id"] == "plan" and "clientflow_release_reconcile.py prepare " in plan["run"]
    assert journal["if"] == execute["if"] == "steps.plan.outputs.intent_name != ''"
    assert journal["uses"].startswith("actions/upload-artifact@")
    assert journal["with"]["if-no-files-found"] == "error"
    assert journal["with"]["retention-days"] == 90
    assert "clientflow_release_reconcile.py execute " in execute["run"]


def test_idle_check_verifies_source_without_stage_queries_or_intent(monkeypatch, tmp_path):
    head = "a" * 40
    path = tmp_path / reconcile.INTENT_FILE
    report = {"source_verified": True, "candidate_identity_advanced": False}
    monkeypatch.setattr(reconcile.central, "exact_main", lambda: head)
    monkeypatch.setattr(reconcile.gate, "inspect", lambda root: report)
    monkeypatch.setattr(reconcile.gate, "command", lambda *args: pytest.fail("unexpected CI check"))
    monkeypatch.setattr(reconcile.gate, "api", lambda *args: pytest.fail("unexpected stage query"))
    assert reconcile.prepare(path) == "NO_NEW_CANDIDATE"
    assert not path.exists()
    report["source_verified"] = False
    with pytest.raises(ValueError, match="Source integrity failed"):
        reconcile.prepare(path)
    assert not path.exists()


@pytest.mark.parametrize("elapsed_minutes", [5, 6])
def test_dispatch_decision_is_read_only_until_grace_and_exact_head(monkeypatch, elapsed_minutes):
    head = "a"*40
    now = datetime.now(timezone.utc)
    upstream = {"id": 8, "updated_at": (now-timedelta(minutes=1)).isoformat()}
    monkeypatch.setattr(reconcile.gate, "main_head", lambda: head)
    assert reconcile.dispatch(reconcile.gate.MATRIX, {"build_run_id": 8}, head, upstream, now) == "WAIT_TRIGGER_GRACE"
    upstream["updated_at"] = (now-timedelta(minutes=5) + timedelta(seconds=1)).isoformat()
    assert reconcile.dispatch(reconcile.gate.MATRIX, {"build_run_id": 8}, head, upstream, now) == "WAIT_TRIGGER_GRACE"
    upstream["updated_at"] = (now-timedelta(minutes=elapsed_minutes)).isoformat()
    result = reconcile.dispatch(reconcile.gate.MATRIX, {"build_run_id": 8}, head, upstream, now)
    assert result["inputs"] == {"build_run_id": 8}
    assert result["intent_name"] == "clientflow-reconcile-intent-release-candidate-compatibility-8"
    monkeypatch.setattr(reconcile.gate, "main_head", lambda: "b"*40)
    with pytest.raises(ValueError, match="Main advanced"):
        reconcile.dispatch(reconcile.gate.MATRIX, {"build_run_id": 8}, head, upstream, now)


def test_failed_or_ambiguous_stage_never_retried(monkeypatch):
    row = {"status": "completed", "conclusion": "failure"}
    assert reconcile.selected([], reconcile.gate.MATRIX, {"workflow_dispatch"}) is None
    assert reconcile.selected([{"status": "queued"}], reconcile.gate.MATRIX, {"workflow_dispatch"}) is False
    with pytest.raises(ValueError, match="Prior stage failed"):
        reconcile.selected([row], reconcile.gate.MATRIX, {"workflow_dispatch"})
    with pytest.raises(ValueError, match="Ambiguous"):
        reconcile.selected([row, row], reconcile.gate.MATRIX, {"workflow_dispatch"})


def test_intent_must_exist_remotely_before_dispatch(monkeypatch, tmp_path):
    head = "a"*40
    plan = {"schema_version": 1, "head": head, "workflow": reconcile.gate.MATRIX,
            "inputs": {"build_run_id": 8}, "upstream_run_id": 8,
            "intent_name": "clientflow-reconcile-intent-release-candidate-compatibility-8"}
    path = tmp_path / reconcile.INTENT_FILE
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_RUN_ID", "9")
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setattr(reconcile, "decision", lambda: plan)
    monkeypatch.setattr(reconcile, "prior_intents", lambda name: [])
    monkeypatch.setattr(reconcile.gate, "main_head", lambda: head)
    commands = []
    monkeypatch.setattr(reconcile.gate, "command", lambda *args: commands.append(args) or "")
    assert reconcile.prepare(path) == "INTENT_PREPARED"
    record = json.loads(path.read_bytes())
    assert record["reconciliation_run_id"] == 9
    assert output.read_text() == "intent_name=" + plan["intent_name"] + "\n"
    assert not commands
    with pytest.raises(ValueError, match="Durable intent binding"):
        reconcile.execute(path)
    monkeypatch.setattr(reconcile, "prior_intents", lambda name:
                        [{"id": 10, "expired": False, "workflow_run": {"id": 9}}])
    assert reconcile.prepare(tmp_path / "new.json") == "PRIOR_DURABLE_INTENT_NO_REDISPATCH"
    monkeypatch.setattr(reconcile.gate, "metadata", lambda *args: (record, "b"*64, 10))
    assert reconcile.execute(path) == "DISPATCHED:" + reconcile.gate.MATRIX
    assert len(commands) == 1 and "inputs[build_run_id]=8" in commands[0]
    monkeypatch.setattr(reconcile, "decision", lambda: "WAIT_MATRIX")
    assert reconcile.execute(path) == "STATE_ADVANCED_NO_DISPATCH"
    assert len(commands) == 1
