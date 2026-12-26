#!/usr/bin/env python3
"""Conservative scheduled reconciliation of missed technical workflow triggers."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "backend"), str(ROOT / "scripts")]

from scripts import clientflow_central_successor_review as central
from scripts import clientflow_automatic_release_continuation as gate
from scripts import review_clientflow_general_successor as review

CONTINUATION = "release-continuation-automatic.yml"
SUCCESSOR = "release-successor-review.yml"
GRACE = timedelta(minutes=5)
INTENT_FILE = "clientflow-reconcile-intent.json"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def inventory(workflow, events):
    endpoint = (f"repos/{gate.REPO}/actions/workflows/{workflow}/runs"
                "?branch=main&per_page=100")
    pages = json.loads(gate.command("gh", "api", "--paginate", "--slurp", endpoint))
    require(isinstance(pages, list) and pages, "Missing run inventory")
    count = pages[0]["total_count"]
    require(type(count) is int and 0 <= count <= 1000, "Unbounded run inventory")
    rows = []
    for page in pages:
        require(page["total_count"] == count and isinstance(page["workflow_runs"], list),
                "Run inventory changed")
        rows.extend(page["workflow_runs"])
    require(len(rows) == count and len({row["id"] for row in rows}) == count,
            "Incomplete run inventory")
    for row in rows:
        require(type(row.get("id")) is int and row["id"] > 0
                and row.get("path") == ".github/workflows/" + workflow
                and row.get("head_branch") == "main" and row.get("event") in events
                and (row.get("head_repository") or {}).get("full_name") == gate.REPO
                and isinstance(row.get("head_sha"), str) and gate.SHA.fullmatch(row["head_sha"]),
                "Unexpected run inventory row")
    return rows


def ancestor(a, b):
    result = subprocess.run(["git", "merge-base", "--is-ancestor", a, b], cwd=ROOT,
                            capture_output=True, timeout=15, check=False)
    require(result.returncode in (0, 1), "Unknown source ancestry")
    return result.returncode == 0


def in_scope(rows, source, head):
    return [row for row in rows if ancestor(source, row["head_sha"])
            and ancestor(row["head_sha"], head)]


def successful(row, workflow, events):
    gate.require_run(gate.api(f"actions/runs/{row['id']}"), run_id=row["id"],
                     workflow=workflow, sha=row["head_sha"], events=events)
    return row


def selected(rows, workflow, events):
    require(len(rows) <= 1, "Ambiguous stage attempts; review required")
    if not rows:
        return None
    row = rows[0]
    if row["status"] != "completed":
        return False
    require(row["conclusion"] == "success", "Prior stage failed; explicit review required")
    return successful(row, workflow, events)


def old_enough(row, now):
    updated = datetime.fromisoformat(row["updated_at"].replace("Z", "+00:00"))
    require(updated.tzinfo is not None and updated <= now + timedelta(seconds=30),
            "Unexpected stage timestamp")
    return now - updated >= GRACE


def dispatch(workflow, inputs, head, upstream, now):
    require(workflow in {gate.MATRIX, CONTINUATION, review.AUDIT_WORKFLOW, SUCCESSOR},
            "Unexpected reconciliation destination")
    if not old_enough(upstream, now):
        return "WAIT_TRIGGER_GRACE"
    require(gate.main_head() == head, "Main advanced before reconciliation dispatch")
    for key, value in inputs.items():
        require(key in {"build_run_id", "evidence_run_id", "archive_run_id", "archive_audit_run_id"}
                and type(value) is int and value > 0, "Unexpected dispatch input")
    return {"schema_version": 1, "head": head, "workflow": workflow, "inputs": inputs,
            "upstream_run_id": upstream["id"],
            "intent_name": "clientflow-reconcile-intent-" + workflow.removesuffix(".yml") + "-" + str(upstream["id"])}



def continuation_safe(source, head):
    rows = in_scope(inventory(CONTINUATION, {"workflow_run", "workflow_dispatch"}), source, head)
    # A previous ambiguous failure must not be replayed automatically.
    if any(row["status"] != "completed" for row in rows):
        return False
    require(not any(row["conclusion"] != "success" for row in rows),
            "Previous continuation failure requires explicit review")
    return True


def endpoint_ready():
    try:
        # No credential and no observation: only the new route's auth boundary
        # can answer 401. Never transmit evidence from this reconciliation job.
        with build_opener(central.NoRedirect()).open(
                Request(central.ENDPOINT, data=b"", method="POST"), timeout=10):
            raise ValueError("Unauthenticated endpoint unexpectedly responded")
    except HTTPError as exc:
        if exc.code == 401:
            return True
        if exc.code in (404, 429, 502, 503, 504):
            return False
        raise
    except URLError:
        return False


def recovery_matrix(build, matrices, head, now):
    """Advance a verified retry internally. Keep selected()'s False for pending work."""
    require(build["id"] == gate.RECOVERY_BUILD and build["head_sha"] == gate.RECOVERY_SOURCE
            and gate.matrix.git(ROOT, "rev-parse", head + ":" + gate.VERIFIER_PATH) == gate.REVIEWED_VERIFIER,
            "Recovery source differs")
    prior = [row for row in matrices if row["id"] == gate.FAILED_MATRIX]
    later = [row for row in matrices if row["id"] != gate.FAILED_MATRIX]
    require(len(prior) == 1 and len(later) <= 1, "Missing or ambiguous reviewed matrix attempts")
    if later:
        retry = later[0]
        require(retry["id"] > gate.FAILED_MATRIX and retry["head_sha"] != gate.RECOVERY_SOURCE
                and retry["event"] == "workflow_dispatch" and type(retry["run_attempt"]) is int
                and retry["run_attempt"] == 1, "Unexpected recovery matrix")
        result = selected(later, gate.MATRIX, {"workflow_dispatch"})
        if result is False:
            return False
        gate.require_recovered_matrix(gate.RECOVERY_SOURCE, retry["head_sha"], retry["id"],
                                      build["id"], gate.RECOVERY_CANDIDATE)
        return after_matrix(gate.RECOVERY_SOURCE, result, head, now)
    if os.environ.get("GITHUB_EVENT_NAME") != "workflow_dispatch":
        return "WAIT_EXPLICIT_1274_RECOVERY"
    gate.require_failed_matrix()
    gate.require_recovery_build()
    for workflow in (gate.APPROVAL, gate.ARCHIVE):
        require(not gate.existing_attempt(gate.attempt_inventory(workflow), workflow, gate.RECOVERY_SOURCE),
                "Downstream attempt already exists")
    return dispatch(gate.MATRIX, {"build_run_id": build["id"]}, head, prior[0], now)


# The sole recovery has already been approved and archived. A later archive
# reader must never become an alternative producer for that signed candidate.
REGISTRATION_READER = "7cb6503d0dc05581d70a940bb4fbe29792dd7829"
REGISTRATION_HEAD = "8510dc51aa87d54a572e2de0a78d8c1bd95dd9fb"
REGISTRATION_PARENT = "1509cb0009a3e4c59e3d080fbfc69c6f4d8205ae"


def awaiting_registration(build, rid, head):
    if (rid != gate.RECOVERY_RID or build["head_sha"] != gate.RECOVERY_SOURCE
            or build["id"] != gate.RECOVERY_BUILD
            or gate.matrix.git(ROOT, "rev-parse", head + ":" + gate.VERIFIER_PATH) != REGISTRATION_READER):
        return False
    # Read-only terminal state. Neither a changed reader nor a branch grants
    # approval. Only suppress a duplicate dispatch for this exact review.
    ref = "heads/clientflow/reviewed-successor-1274"
    row = gate.api("git/ref/" + ref)
    require(row.get("ref") == "refs/" + ref and row["object"]["type"] == "commit"
            and row["object"]["sha"] == REGISTRATION_HEAD
            and ancestor(REGISTRATION_PARENT, head), "Registration branch changed")
    for path in gate.CONTINUITY_PATHS:
        if path != gate.VERIFIER_PATH:
            require(gate.matrix.git(ROOT, "rev-parse", REGISTRATION_PARENT + ":" + path)
                    == gate.matrix.git(ROOT, "rev-parse", head + ":" + path),
                    "Pending registration inputs changed")
    return True


def advance(head, rid, now):
    build = selected([row for row in inventory(gate.BUILD, {"workflow_dispatch"})
                      if row.get("display_title") == "ClientFlow build " + rid],
                     gate.BUILD, {"workflow_dispatch"})
    if not build:
        return "WAIT_CANONICAL_BUILD"
    if awaiting_registration(build, rid, head):
        return "WAIT_REVIEWED_REGISTRATION_NO_DISPATCH"
    source = build["head_sha"]
    gate.require_candidate_continuity(ROOT, source, head)
    matrix_events = {"workflow_run", "workflow_dispatch"}
    matrices = in_scope(inventory(gate.MATRIX, matrix_events), source, head)
    if rid == gate.RECOVERY_RID and source == gate.RECOVERY_SOURCE:
        result = recovery_matrix(build, matrices, head, now)
        return "WAIT_MATRIX" if result is False else result
    matrix = selected(matrices, gate.MATRIX, matrix_events)
    if matrix is None:
        return dispatch(gate.MATRIX, {"build_run_id": build["id"]}, head, build, now)
    if matrix is False:
        return "WAIT_MATRIX"
    return after_matrix(source, matrix, head, now)


def after_matrix(source, matrix, head, now):
    """Both ordinary and recovered evidence must pass the same downstream checks."""
    matrix_events = {"workflow_run", "workflow_dispatch"}
    require(gate.artifact_source(matrix["id"], "clientflow-candidate-preparation-") == source,
            "Matrix artifact is not bound to current candidate")

    approval_rows = gate.matching_attempts(gate.attempt_inventory(gate.APPROVAL), gate.APPROVAL, source)
    if not approval_rows:
        if not continuation_safe(source, head):
            return "WAIT_CONTINUATION"
        return dispatch(CONTINUATION, {"evidence_run_id": matrix["id"]}, head, matrix, now)
    if any(row["status"] != "completed" for row in approval_rows):
        return "WAIT_APPROVAL"
    # This function independently admits the single documented early failure
    # only if exactly one later approval actually succeeded.
    approval_id = review.archive.successful_approval(source)
    approval = next(row for row in approval_rows if row["id"] == approval_id)
    archive_rows = gate.matching_attempts(gate.attempt_inventory(gate.ARCHIVE), gate.ARCHIVE, source)
    archived = selected(archive_rows, gate.ARCHIVE, {"workflow_dispatch"})
    if archived is None:
        if not continuation_safe(source, head):
            return "WAIT_CONTINUATION"
        return dispatch(CONTINUATION, {"evidence_run_id": approval_id}, head, approval, now)
    if archived is False:
        return "WAIT_ARCHIVE"

    audits = in_scope(inventory(review.AUDIT_WORKFLOW, matrix_events), archived["head_sha"], head)
    audit = selected(audits, review.AUDIT_WORKFLOW, matrix_events)
    if audit is None:
        require(archived["head_sha"] == head, "Archive audit requires exact current producer")
        return dispatch(review.AUDIT_WORKFLOW, {"archive_run_id": archived["id"]}, head, archived, now)
    if audit is False:
        return "WAIT_ARCHIVE_AUDIT"
    audit_sha = review.audit_head(audit["id"], head)
    report, _, _ = gate.metadata(audit["id"], "clientflow-general-approved-archive-" + audit_sha,
                                  "GENERAL_APPROVED_ARCHIVE_EVIDENCE.json")
    require(report.get("reviewed_source") == source and report.get("archive_run_id") == archived["id"],
            "Archive audit differs from current candidate")
    review_runs = [row for row in inventory(SUCCESSOR, matrix_events)
                   if row.get("display_title") == f"ClientFlow successor review {audit['id']}"]
    if review_runs:
        return "REVIEW_ALREADY_ATTEMPTED_NO_DISPATCH"
    if not endpoint_ready():
        return "WAIT_REVIEW_ENDPOINT"
    return dispatch(SUCCESSOR, {"archive_audit_run_id": audit["id"]}, head, audit, now)


def decision():
    head = central.exact_main()
    report = gate.inspect(ROOT)
    require(report["source_verified"], "Source integrity failed")
    if not report["candidate_identity_advanced"]:
        return "NO_NEW_CANDIDATE"
    gate.command(sys.executable, "scripts/verify_github_ci_run.py", "--repository", gate.REPO,
                 "--sha", head, "--workflow", "ci.yml", "--head-branch", "main")
    rid = f"clientflow-{report['version']}-seq-{report['release_sequence']}"
    require(gate.source_preflight(ROOT)["release_id"] == rid, "Candidate identity differs")
    return advance(head, rid, datetime.now(timezone.utc))


def prior_intents(name):
    data = gate.api(f"actions/artifacts?name={name}&per_page=100")
    items = data["artifacts"]
    require(type(data["total_count"]) is int and data["total_count"] == len(items) <= 100
            and all(row.get("name") == name for row in items),
            "Incomplete intent inventory")
    return items


def prepare(path):
    plan = decision()
    if isinstance(plan, str):
        return plan
    if prior_intents(plan["intent_name"]):
        return "PRIOR_DURABLE_INTENT_NO_REDISPATCH"
    record = {**plan, "reconciliation_run_id": int(os.environ["GITHUB_RUN_ID"])}
    with path.open("xb") as handle:
        handle.write(central.canonical_bytes(record))
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as handle:
        handle.write("intent_name=" + plan["intent_name"] + "\n")
    return "INTENT_PREPARED"


def execute(path):
    record = json.loads(path.read_bytes())
    run_id = int(os.environ["GITHUB_RUN_ID"])
    require(type(record.get("reconciliation_run_id")) is int
            and record["reconciliation_run_id"] == run_id, "Intent run differs")
    plan = decision()
    if not isinstance(plan, dict):
        return "STATE_ADVANCED_NO_DISPATCH"
    require(record == {**plan, "reconciliation_run_id": run_id}, "Intent changed before execution")
    items = prior_intents(plan["intent_name"])
    require(len(items) == 1 and not items[0]["expired"]
            and (items[0].get("workflow_run") or {}).get("id") == run_id,
            "Durable intent binding differs")
    uploaded, _, artifact_id = gate.metadata(run_id, plan["intent_name"], INTENT_FILE)
    require(uploaded == record and artifact_id == items[0]["id"], "Durable intent bytes differ")
    require(gate.main_head() == plan["head"], "Main advanced after intent")
    args = ["gh", "api", "--method", "POST",
            f"repos/{gate.REPO}/actions/workflows/{plan['workflow']}/dispatches", "-f", "ref=main"]
    for key, value in plan["inputs"].items():
        args += ["-f", f"inputs[{key}]={value}"]
    gate.command(*args)
    return "DISPATCHED:" + plan["workflow"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["prepare", "execute"])
    parser.add_argument("--intent", type=Path, required=True)
    args = parser.parse_args()
    require(args.intent.name == INTENT_FILE, "Unexpected intent path")
    return prepare(args.intent) if args.mode == "prepare" else execute(args.intent)


if __name__ == "__main__":
    try:
        print("CLIENTFLOW_RECONCILE=" + main())
    except Exception as exc:
        print("CLIENTFLOW_RECONCILE=BLOCKED:" + type(exc).__name__, file=sys.stderr)
        raise SystemExit(1) from None
