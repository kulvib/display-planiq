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


@pytest.fixture
def recovered(monkeypatch, tmp_path):
    """Use the incident identities with local API responses and a recording dispatcher."""
    gate = reconcile.gate
    source = gate.RECOVERY_SOURCE
    head = "1509cb0009a3e4c59e3d080fbfc69c6f4d8205ae"
    now = datetime.now(timezone.utc)
    rows = {wf: [] for wf in (gate.BUILD, gate.MATRIX, gate.APPROVAL, gate.ARCHIVE,
                              reconcile.CONTINUATION, reconcile.review.AUDIT_WORKFLOW, reconcile.SUCCESSOR)}

    def add(wf, rid, sha, title="", conclusion="success"):
        row = dict(id=rid, head_sha=sha, path=".github/workflows/" + wf, display_title=title,
                   head_branch="main", event="workflow_dispatch", head_repository={"full_name": gate.REPO},
                   run_attempt=1, status="completed" if conclusion else "in_progress", conclusion=conclusion,
                   updated_at=(now-timedelta(minutes=10)).isoformat())
        rows[wf].append(row)
        return row

    add(gate.BUILD, gate.RECOVERY_BUILD, source, "ClientFlow build " + gate.RECOVERY_RID)
    add(gate.MATRIX, gate.FAILED_MATRIX, source, conclusion="failure")
    matrix = add(gate.MATRIX, 51996119365, head)
    commands = []
    validations = []

    def api(path):
        return next(r for items in rows.values() for r in items if path == f"actions/runs/{r['id']}")

    def validate(*args):
        assert args == (source, head, matrix["id"], gate.RECOVERY_BUILD, gate.RECOVERY_CANDIDATE)
        validations.append(args)

    monkeypatch.setattr(reconcile, "inventory", lambda wf, events: rows[wf])
    monkeypatch.setattr(reconcile, "ancestor", lambda a,b: (a,b) != (head,source))
    monkeypatch.setattr(reconcile.central, "exact_main", lambda: head)
    monkeypatch.setattr(gate, "main_head", lambda: head)
    monkeypatch.setattr(gate, "api", api)
    monkeypatch.setattr(gate, "inspect", lambda root: dict(source_verified=True,
                        candidate_identity_advanced=True, version="1.4.24", release_sequence=1274))
    monkeypatch.setattr(gate, "source_preflight", lambda root: {"release_id": gate.RECOVERY_RID})
    monkeypatch.setattr(gate, "require_candidate_continuity", lambda *args: None)
    monkeypatch.setattr(gate, "require_recovered_matrix", validate)
    monkeypatch.setattr(gate.matrix, "git", lambda *args: gate.REVIEWED_VERIFIER)
    monkeypatch.setattr(gate, "artifact_source", lambda rid, prefix: source if rid == matrix["id"] else None)
    monkeypatch.setattr(gate, "attempt_inventory", lambda wf: [
        {"total_count": len(rows[wf]), "workflow_runs": rows[wf]}])
    monkeypatch.setattr(gate, "command", lambda *args: commands.append(args) if args[0] == "gh" else "")
    monkeypatch.setattr(reconcile, "prior_intents", lambda name: [])
    monkeypatch.setenv("GITHUB_RUN_ID", "51998620242")
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output"))
    monkeypatch.setenv("GITHUB_EVENT_NAME", "schedule")
    return add, matrix, tmp_path / reconcile.INTENT_FILE, commands, validations


@pytest.mark.parametrize("event", ["schedule", "workflow_dispatch"])
def test_recovered_matrix_journals_continuation_and_rechecks_before_post(recovered, monkeypatch, event):
    add, matrix, path, commands, validations = recovered
    monkeypatch.setenv("GITHUB_EVENT_NAME", event)
    assert reconcile.prepare(path) == "INTENT_PREPARED"
    record = json.loads(path.read_bytes())
    assert record["workflow"] == reconcile.CONTINUATION
    assert record["inputs"] == {"evidence_run_id": matrix["id"]}
    assert record["intent_name"] == "clientflow-reconcile-intent-release-continuation-automatic-51996119365"
    assert record["upstream_run_id"] == matrix["id"] and not commands
    monkeypatch.setattr(reconcile, "prior_intents", lambda name:
                        [dict(id=81, expired=False, workflow_run={"id": 51998620242})])
    monkeypatch.setattr(reconcile.gate, "metadata", lambda *args: (record, "a"*64, 81))
    assert reconcile.execute(path) == "DISPATCHED:" + reconcile.CONTINUATION
    assert len(validations) == 2 and len(commands) == 1
    assert commands[0][4].endswith("/release-continuation-automatic.yml/dispatches")
    assert commands[0][-1] == "inputs[evidence_run_id]=51996119365"
    assert reconcile.prepare(path) == "PRIOR_DURABLE_INTENT_NO_REDISPATCH"
    add(reconcile.gate.APPROVAL, 51998871811, matrix["head_sha"],
        "ClientFlow approval " + reconcile.gate.RECOVERY_SOURCE, None)
    assert reconcile.execute(path) == "STATE_ADVANCED_NO_DISPATCH"
    assert len(commands) == 1


def test_recovery_still_rejects_mismatched_artifact_and_respects_grace(recovered, monkeypatch):
    _, matrix, path, commands, _ = recovered
    matrix["status"], matrix["conclusion"] = "in_progress", None
    assert reconcile.prepare(path) == "WAIT_MATRIX"
    matrix["status"], matrix["conclusion"] = "completed", "success"
    matrix["updated_at"] = datetime.now(timezone.utc).isoformat()
    assert reconcile.prepare(path) == "WAIT_TRIGGER_GRACE"
    monkeypatch.setattr(reconcile.gate, "artifact_source", lambda *args: "0"*40)
    with pytest.raises(ValueError, match="Matrix artifact"):
        reconcile.prepare(path)
    assert not path.exists() and not commands


def test_recovered_matrix_follows_approval_archive_and_single_successor(recovered, monkeypatch):
    add, matrix, path, commands, _ = recovered
    gate = reconcile.gate
    source, head = gate.RECOVERY_SOURCE, matrix["head_sha"]
    approval = add(gate.APPROVAL, 51998871811, head, "ClientFlow approval " + source)
    monkeypatch.setattr(reconcile.review.archive, "successful_approval", lambda sha: approval["id"])
    assert reconcile.decision()["inputs"] == {"evidence_run_id": approval["id"]}
    archive = add(gate.ARCHIVE, 51999176423, head, "ClientFlow archive " + source)
    assert reconcile.decision()["inputs"] == {"archive_run_id": archive["id"]}
    audit = add(reconcile.review.AUDIT_WORKFLOW, 99, head)
    monkeypatch.setattr(reconcile.review, "audit_head", lambda *args: head)
    monkeypatch.setattr(gate, "metadata", lambda *args: (
        dict(reviewed_source=source, archive_run_id=archive["id"]), "b"*64, 100))
    monkeypatch.setattr(reconcile, "endpoint_ready", lambda: True)
    assert reconcile.decision()["inputs"] == {"archive_audit_run_id": audit["id"]}
    add(reconcile.SUCCESSOR, 101, head, "ClientFlow successor review 99")
    assert reconcile.prepare(path) == "REVIEW_ALREADY_ATTEMPTED_NO_DISPATCH"
    assert not path.exists() and not commands


def test_registered_branch_suppresses_dispatch_only_for_exact_inputs(recovered, monkeypatch):
    _, _, path, commands, validations = recovered
    gate = reconcile.gate
    ref = {"ref": "refs/heads/clientflow/reviewed-successor-1274",
           "object": {"type": "commit", "sha": reconcile.REGISTRATION_HEAD}}
    original = gate.api
    monkeypatch.setattr(gate, "api", lambda p: ref if p == "git/ref/heads/clientflow/reviewed-successor-1274"
                        else original(p))
    monkeypatch.setattr(gate.matrix, "git", lambda *args: reconcile.REGISTRATION_READER)
    assert reconcile.prepare(path) == "WAIT_REVIEWED_REGISTRATION_NO_DISPATCH"
    ref["object"]["sha"] = "c"*40
    with pytest.raises(ValueError, match="Registration branch"):
        reconcile.prepare(path)
    ref["object"]["sha"] = reconcile.REGISTRATION_HEAD
    monkeypatch.setattr(reconcile.central, "exact_main", lambda: "d"*40)
    monkeypatch.setattr(gate.matrix, "git", lambda *args:
                        "e"*40 if args[-1] == "d"*40 + ":client" else reconcile.REGISTRATION_READER)
    with pytest.raises(ValueError, match="registration inputs"):
        reconcile.prepare(path)
    assert not path.exists() and not commands and not validations
