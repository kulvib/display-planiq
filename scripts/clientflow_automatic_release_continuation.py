#!/usr/bin/env python3
"""Dispatch technical approval and archive only, never runtime authority.

Trusted main source, bounded JSON metadata, no candidate execution.
Canonical downstream workflows independently verify the full original bytes.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from clientflow_61b2g_release_source_gate import inspect
from clientflow_63d11_prevent_duplicate_build import verify_remote_inventory
from verify_clientflow_candidate_handoff import source_preflight
import verify_clientflow_approval_matrix as matrix

ROOT = Path(__file__).resolve().parents[1]
REPO = matrix.REPOSITORY
SHA, DIGEST = matrix.SHA, matrix.DIGEST
BUILD = "release-build.yml"
MATRIX = "release-candidate-compatibility.yml"
APPROVAL = "release-approve.yml"
ARCHIVE = "release-archive-approved.yml"
MAX_METADATA = 1024 * 1024

# Candidate bytes and the policy that admits them must not be superseded by
# a later client or release-contract change. Backend-only merges may advance
# the trusted coordinator without changing the immutable candidate source.
CONTINUITY_PATHS = (
    "client", "backend/clientflow_release_format",
    "backend/service1/clientflow_managed_release_registry.json",
    "backend/service1/clientflow_release_catalog.json",
    "backend/service1/clientflow_release_security_policy.json",
    ".github/workflows/release-build.yml",
    "scripts/build_clientflow_release.py",
    "scripts/verify_release_build_toolchain.py",
    "scripts/fetch_clientflow_runtime_inputs.py",
    "scripts/materialize_clientflow_runtime_inputs.py",
    "scripts/verify_clientflow_ubuntu2604_host.py",
    "scripts/verify_clientflow_release_candidate_runtime.py",
    "scripts/clientflow_61b2g_release_source_gate.py",
    "scripts/clientflow_63d11_prevent_duplicate_build.py",
    "scripts/clientflow_general_candidate_contract.py",
    "scripts/verify_clientflow_candidate_handoff.py",
    "scripts/verify_clientflow_reproducible_builds.py",
    "scripts/verify_clientflow_direct_candidate.py",
    "scripts/verify_clientflow_approval_matrix.py",
    "scripts/verify_clientflow_managed_archive.py",
    "scripts/approve_clientflow_release.py",
    "scripts/verify_clientflow_approved_release_asset.py",
    "backend/service1/clientflow_managed_release_registry.py",
    "backend/service1/clientflow_rollback_archive_reference.py",
    "backend/service1/clientflow_fleet_review_chain.py",
)


# I683: one reviewed verifier delta for the already-built, still unsigned 1274.
# All other source objects stay identical, including the registry and policy.
RECOVERY_SOURCE = "1e13357b6ea933aa556e32e25b82b7ded0ba6c6a"
RECOVERY_BUILD = 51990488079
FAILED_MATRIX = 51991646552
RECOVERY_RID = "clientflow-1.4.24-seq-1274"
RECOVERY_CANDIDATE = "dee67a4ee8d28bf27a98775f5ab1a3c7d05b16b962f3b8484f11d78e994596e9"
RECOVERY_INSTALLER = "e587865b1b5f18ddf3b13e3c14cbd39210935f1f73b6770a4bea3ab2b8e7d277"
VERIFIER_PATH = "scripts/verify_clientflow_managed_archive.py"
PREVIOUS_VERIFIER = "e03e52d64eba0a9f7af4a34c8cb15716f6690686"
REVIEWED_VERIFIER = "6ed60661fe36b14a8c9f22c65385c494afe90fc5"


def stage(name):
    # Constant stage labels only; never expose token, command or remote data.
    print("CLIENTFLOW_CONTINUATION_STAGE=" + name, flush=True)


def require_candidate_continuity(repo, source, head):
    require(isinstance(source, str) and SHA.fullmatch(source)
            and isinstance(head, str) and SHA.fullmatch(head)
            and matrix.git(repo, "rev-parse", "HEAD") == head,
            "Untrusted continuation checkout")
    matrix.git(repo, "merge-base", "--is-ancestor", source, head)
    for path in CONTINUITY_PATHS:
        old = matrix.git(repo, "rev-parse", source + ":" + path)
        new = matrix.git(repo, "rev-parse", head + ":" + path)
        require(old == new or (source == RECOVERY_SOURCE and path == VERIFIER_PATH
                               and old == PREVIOUS_VERIFIER and new == REVIEWED_VERIFIER),
                "Candidate inputs or release policy changed")


def artifact_source(run_id, prefix):
    require(type(run_id) is int and run_id > 0
            and prefix in {"clientflow-candidate-preparation-",
                           "clientflow-approved-metadata-"},
            "Invalid source artifact request")
    data = api(f"actions/runs/{run_id}/artifacts?per_page=100")
    items = data["artifacts"]
    require(type(data["total_count"]) is int
            and data["total_count"] == len(items) <= 100,
            "Incomplete source artifact inventory")
    matches = [item for item in items
               if isinstance(item.get("name"), str)
               and item["name"].startswith(prefix)]
    require(len(matches) == 1, "Missing or ambiguous source artifact")
    item = matches[0]
    source = item["name"][len(prefix):]
    require(SHA.fullmatch(source) and item.get("expired") is False
            and type(item.get("id")) is int and item["id"] > 0
            and type(item.get("size_in_bytes")) is int
            and 0 < item["size_in_bytes"] <= MAX_METADATA
            and (item.get("workflow_run") or {}).get("id") == run_id,
            "Invalid source artifact binding")
    return source


def require(ok, message):
    if not ok:
        raise ValueError(message)


def command(*args):
    result = subprocess.run(args, cwd=ROOT, capture_output=True, text=True,
                            timeout=90, check=False)
    require(result.returncode == 0, "github_or_source_command_failed")
    return result.stdout


def api(path):
    return json.loads(command("gh", "api", f"repos/{REPO}/{path}"))


def main_head():
    return api("git/ref/heads/main")["object"]["sha"]


def require_run(run, *, run_id, workflow, sha, events):
    require(type(run_id) is int and run_id > 0 and type(run.get("id")) is int
            and run["id"] == run_id and SHA.fullmatch(sha)
            and run.get("head_sha") == sha and run.get("head_branch") == "main"
            and run.get("path") == ".github/workflows/" + workflow
            and run.get("event") in events and run.get("status") == "completed"
            and run.get("conclusion") == "success"
            and (run.get("head_repository") or {}).get("full_name") == REPO,
            "Untrusted continuation run")


def event_identity(event, sha):
    require(event.get("action") == "completed"
            and (event.get("repository") or {}).get("full_name") == REPO,
            "Untrusted continuation event")
    run = event["workflow_run"]
    path = run.get("path")
    require(path in {".github/workflows/" + MATRIX, ".github/workflows/" + APPROVAL},
            "Unexpected continuation trigger")
    workflow = path.rsplit("/", 1)[1]
    require_run(run, run_id=run["id"], workflow=workflow, sha=sha,
                events={"workflow_run", "workflow_dispatch"} if workflow == MATRIX
                else {"workflow_dispatch"})
    return workflow, run["id"]


def metadata(run_id, name, filename):
    data = api(f"actions/runs/{run_id}/artifacts?per_page=100")
    artifacts = data["artifacts"]
    require(type(data["total_count"]) is int and data["total_count"] == len(artifacts) <= 100,
            "Incomplete artifact inventory")
    matches = [a for a in artifacts if a.get("name") == name]
    require(len(matches) == 1, "Missing or ambiguous metadata artifact")
    item = matches[0]
    require(type(item.get("id")) is int and item["id"] > 0
            and item.get("expired") is False
            and type(item.get("size_in_bytes")) is int
            and 0 < item["size_in_bytes"] <= MAX_METADATA
            and (item.get("workflow_run") or {}).get("id") == run_id,
            "Invalid metadata artifact")
    with tempfile.TemporaryDirectory(prefix="cf-release-metadata-") as directory:
        command("gh", "run", "download", str(run_id), "--repo", REPO,
                "--name", name, "--dir", directory)
        root = Path(directory)
        path = root / filename
        require({p.name for p in root.iterdir()} == {filename}
                and path.is_file() and not path.is_symlink()
                and 0 < path.stat().st_size <= MAX_METADATA,
                "Invalid downloaded metadata")
        raw = path.read_bytes()
        record = json.loads(raw)
        require(isinstance(record, dict), "Invalid metadata object")
        return record, hashlib.sha256(raw).hexdigest(), item["id"]


def build_digests(record, *, sha, rid, version):
    require(type(record.get("schema_version")) is int and record["schema_version"] == 1
            and record.get("reproducible") is True
            and record.get("source_commit") == sha
            and record.get("release_id") == rid and record.get("version") == version,
            "Reproducible metadata identity differs")
    values = []
    for name in (rid + "-candidate.tar", "clientflow-installer-" + version + ".pyz"):
        item = record["artifacts"][name]
        require(type(item.get("size")) is int and item["size"] > 0
                and isinstance(item.get("sha256"), str) and DIGEST.fullmatch(item["sha256"]),
                "Invalid reproducible byte identity")
        values.append(item["sha256"])
    return tuple(values)


def reference(rid, build_id, matrix_id):
    require(re.fullmatch(r"clientflow-[0-9]+\.[0-9]+\.[0-9]+-seq-[1-9][0-9]*", rid)
            and all(type(i) is int and i > 0 for i in (build_id, matrix_id)),
            "Invalid automatic approval reference")
    return f"ClientFlow/{rid}/build-{build_id}/matrix-{matrix_id}"


def matching_attempts(pages, workflow, sha):
    require(isinstance(pages, list) and bool(pages), "Missing dispatch inventory")
    count = pages[0]["total_count"]
    require(type(count) is int and count >= 0, "Invalid dispatch count")
    rows = []
    for page in pages:
        require(page["total_count"] == count and isinstance(page["workflow_runs"], list),
                "Dispatch inventory changed")
        rows.extend(page["workflow_runs"])
    require(len(rows) == count and len({r["id"] for r in rows}) == count,
            "Incomplete dispatch inventory")
    require(workflow in {APPROVAL, ARCHIVE} and SHA.fullmatch(sha),
            "Invalid continuation attempt identity")
    title = ("ClientFlow approval " if workflow == APPROVAL else "ClientFlow archive ") + sha
    for row in rows:
        require(row.get("path") == ".github/workflows/" + workflow
                and row.get("event") == "workflow_dispatch" and row.get("head_branch") == "main"
                and isinstance(row.get("head_sha"), str) and SHA.fullmatch(row["head_sha"])
                and isinstance(row.get("display_title"), str)
                and (row.get("head_repository") or {}).get("full_name") == REPO,
                "Unexpected dispatch inventory row")
    # Include attempts from later workflow commits for this immutable source.
    # An ambiguous failed attempt must never cause an automatic retry.
    return [row for row in rows if row["head_sha"] == sha or row["display_title"] == title]


def existing_attempt(pages, workflow, sha):
    return bool(matching_attempts(pages, workflow, sha))


def attempt_inventory(workflow):
    endpoint = (f"repos/{REPO}/actions/workflows/{workflow}/runs"
                "?event=workflow_dispatch&branch=main&per_page=100")
    return json.loads(command("gh", "api", "--paginate", "--slurp", endpoint))


def require_preapproval_failure(run_id, source, head):
    # Engineering recovery only: exact first attempt, known early lookup
    # failure, no approval execution and no published workflow artifacts.
    run = api(f"actions/runs/{run_id}")
    commit = run.get("head_sha")
    require(type(run_id) is int and run_id > 0 and run.get("id") == run_id
            and isinstance(commit, str) and SHA.fullmatch(commit)
            and run.get("path") == ".github/workflows/" + APPROVAL
            and run.get("head_branch") == "main" and run.get("event") == "workflow_dispatch"
            and (run.get("head_repository") or {}).get("full_name") == REPO
            and run.get("display_title") == "ClientFlow approval " + source
            and run.get("status") == "completed" and run.get("conclusion") == "failure"
            and type(run.get("run_attempt")) is int and run["run_attempt"] == 1,
            "Previous approval is not an exact failed first attempt")
    matrix.git(ROOT, "merge-base", "--is-ancestor", source, commit)
    matrix.git(ROOT, "merge-base", "--is-ancestor", commit, head)
    jobs = api(f"actions/runs/{run_id}/jobs?filter=all&per_page=100")
    require(type(jobs["total_count"]) is int and jobs["total_count"] == len(jobs["jobs"]) == 1,
            "Ambiguous previous approval job inventory")
    job = jobs["jobs"][0]
    require(job.get("name") == "Approve exact reproducible candidate on Ubuntu 26.04"
            and job.get("run_id") == run_id and job.get("status") == "completed"
            and job.get("conclusion") == "failure",
            "Previous approval job differs")
    steps = job["steps"]
    names = [step["name"] for step in steps]
    boundary = "Resolve successful exact-source release-build run"
    skipped = ("Approve exact candidate with canonical source approval gate",
               "Write immutable approval record",
               "Upload approved immutable handoff",
               "Upload exact approval metadata for automatic continuation")
    require(len(names) == len(set(names)) and boundary in names
            and "Require explicit immutable approval inputs" in names
            and all(name in names and names.index(name) > names.index(boundary)
                    for name in skipped), "Previous approval steps differ")
    by_name = {step["name"]: step for step in steps}
    require(by_name["Require explicit immutable approval inputs"]["conclusion"] == "success"
            and by_name[boundary]["conclusion"] == "failure"
            and all(by_name[name].get("status") == "completed"
                    and by_name[name].get("conclusion") == "skipped" for name in skipped)
            and all(step.get("conclusion") == "skipped"
                    or step["name"] == "Complete job"
                    or step["name"].startswith("Post ")
                    for step in steps[names.index(boundary)+1:]),
            "Previous attempt may have acquired approval authority")
    artifacts = api(f"actions/runs/{run_id}/artifacts?per_page=100")
    require(type(artifacts["total_count"]) is int and artifacts["total_count"] == 0
            and artifacts["artifacts"] == [], "Previous approval produced artifacts")


def require_current_approval_attempt(source, head, current_id, recovery_id=None):
    rows = matching_attempts(attempt_inventory(APPROVAL), APPROVAL, source)
    current = [row for row in rows if row["id"] == current_id]
    require(len(current) == 1 and current[0]["head_sha"] == head
            and current[0]["display_title"] == "ClientFlow approval " + source,
            "Current approval inventory differs")
    prior = [row for row in rows if row["id"] != current_id]
    if recovery_id is None:
        require(not prior, "Previous approval requires explicit reviewed recovery")
    else:
        require(len(prior) == 1 and prior[0]["id"] == recovery_id
                and recovery_id < current_id, "Recovery attempt inventory differs")
        require_preapproval_failure(recovery_id, source, head)


def require_failed_matrix():
    """Only the observed pre-comparison failure, with no report or rerun."""
    prefix = f"actions/runs/{FAILED_MATRIX}"
    run = api(prefix)
    require(run.get("id") == FAILED_MATRIX and run.get("head_sha") == RECOVERY_SOURCE
            and run.get("path") == ".github/workflows/" + MATRIX
            and run.get("head_branch") == "main" and run.get("event") == "workflow_dispatch"
            and (run.get("head_repository") or {}).get("full_name") == REPO
            and run.get("status") == "completed" and run.get("conclusion") == "failure"
            and type(run.get("run_attempt")) is int and run["run_attempt"] == 1,
            "Unexpected failed matrix provenance")
    jobs = api(prefix + "/jobs?filter=all&per_page=100")
    require(jobs["total_count"] == len(jobs["jobs"]) == 1, "Ambiguous failed matrix jobs")
    job = jobs["jobs"][0]
    steps = job["steps"]
    require(job.get("id") == 160751045396 and job.get("name") == "verify"
            and job.get("run_id") == FAILED_MATRIX and job.get("status") == "completed"
            and job.get("conclusion") == "failure"
            and [step["conclusion"] for step in steps] == ["success"] * 5 + [
                "failure", "skipped", "success", "success", "success", "success"]
            and [step["name"] for step in steps[4:8]] == [
                "Download exact reproducible unapproved handoff",
                "Download and independently verify approved source archives",
                "Exercise actual historical updater code without credentials",
                "Preserve non-authorizing preparation evidence"],
            "Failure was not confined to historical archive retrieval")
    artifacts = api(prefix + "/artifacts?per_page=100")
    require(artifacts["total_count"] == 0 and artifacts["artifacts"] == [],
            "Failed matrix produced evidence")


def require_recovery_build():
    run = api(f"actions/runs/{RECOVERY_BUILD}")
    require_run(run, run_id=RECOVERY_BUILD, workflow=BUILD, sha=RECOVERY_SOURCE,
                events={"workflow_dispatch"})
    require(run.get("display_title") == "ClientFlow build " + RECOVERY_RID
            and type(run.get("run_attempt")) is int and run["run_attempt"] == 1,
            "Unexpected recovery build")
    result = api(f"actions/runs/{RECOVERY_BUILD}/artifacts?per_page=100")
    items = result["artifacts"]
    require(result["total_count"] == len(items) <= 100, "Incomplete recovery artifacts")
    matches = [a for a in items if a.get("name") == "clientflow-reproducible-unapproved-" + RECOVERY_SOURCE]
    require(len(matches) == 1 and matches[0].get("id") == 17928776054
            and matches[0].get("expired") is False
            and matches[0].get("digest") == "sha256:273e35b2188dbeaebeaef1b77571cb9f80046be878f3d5a96701f88d986a3a90"
            and (matches[0].get("workflow_run") or {}).get("id") == RECOVERY_BUILD,
            "Unapproved handoff changed or expired")
    record, _, artifact_id = metadata(RECOVERY_BUILD, "clientflow-reproducible-metadata-" + RECOVERY_SOURCE,
                                      "REPRODUCIBILITY.json")
    require(artifact_id == 17927913479 and build_digests(
        record, sha=RECOVERY_SOURCE, rid=RECOVERY_RID, version="1.4.24"
    ) == (RECOVERY_CANDIDATE, RECOVERY_INSTALLER), "1274 reproducibility evidence differs")


def require_recovered_matrix(source, audit, run_id, build_id, candidate):
    if source != RECOVERY_SOURCE:
        return
    require(build_id == RECOVERY_BUILD and candidate == RECOVERY_CANDIDATE
            and run_id > FAILED_MATRIX and audit != source
            and matrix.git(ROOT, "rev-parse", audit + ":" + VERIFIER_PATH) == REVIEWED_VERIFIER,
            "1274 requires a new matrix on the reviewed verifier and original build")
    require_failed_matrix()
    require_recovery_build()
    # Automatic workflow_run and manual approval must enforce the same limit
    # even when scheduled reconciliation has not run yet.
    data = api(f"actions/workflows/{MATRIX}/runs?branch=main&per_page=100")
    rows = data["workflow_runs"]
    require(data["total_count"] == len(rows) <= 100
            and sorted(r["id"] for r in rows if r["id"] >= FAILED_MATRIX) == [FAILED_MATRIX, run_id],
            "Unexpected 1274 matrix attempt inventory")
    retry = next(r for r in rows if r["id"] == run_id)
    require_run(retry, run_id=run_id, workflow=MATRIX, sha=audit, events={"workflow_dispatch"})
    require(type(retry.get("run_attempt")) is int and retry["run_attempt"] == 1,
            "Repeated 1274 matrix attempt")


def resolve_build_from_matrix(source, matrix_id, artifact_id, audit, candidate):
    require(isinstance(source, str) and SHA.fullmatch(source)
            and isinstance(candidate, str) and DIGEST.fullmatch(candidate)
            and type(matrix_id) is int and matrix_id > 0
            and type(artifact_id) is int and artifact_id > 0,
            "Invalid matrix build binding")
    require_run(api(f"actions/runs/{matrix_id}"), run_id=matrix_id,
                workflow=MATRIX, sha=audit, events={"workflow_run", "workflow_dispatch"})
    report, _, observed = metadata(matrix_id, "clientflow-candidate-preparation-" + source,
                                   "CANDIDATE_PREPARATION_MATRIX.json")
    require(observed == artifact_id
            and report.get("candidate_source_commit") == source
            and report.get("audit_source_commit") == audit
            and report.get("candidate_sha256") == candidate,
            "Matrix build identity differs")
    build_id = report["canonical_build_run_id"]
    require(type(build_id) is int and build_id > 0, "Invalid exact build run ID")
    require_run(api(f"actions/runs/{build_id}"), run_id=build_id,
                workflow=BUILD, sha=source, events={"workflow_dispatch"})
    require_recovered_matrix(source, audit, matrix_id, build_id, candidate)
    return build_id


def dispatch(workflow, sha, inputs, *, recovery_id=None):
    require(workflow in {APPROVAL, ARCHIVE}, "Unexpected continuation destination")
    source = inputs.get("expected_source_sha", sha)
    require(SHA.fullmatch(source) and SHA.fullmatch(sha), "Invalid dispatch SHA")
    rows = matching_attempts(attempt_inventory(workflow), workflow, source)
    if recovery_id is None:
        if rows:
            return "ALREADY_ATTEMPTED_NO_DISPATCH"
    else:
        require(workflow == APPROVAL and len(rows) == 1
                and rows[0]["id"] == recovery_id, "Recovery attempt inventory differs")
        stage("preapproval_failure_proof")
        require_preapproval_failure(recovery_id, source, sha)
        inputs = {**inputs, "superseded_approval_run_id": recovery_id}
    stage("remote_inventory")
    verify_remote_inventory(REPO, ROOT)
    if main_head() != sha:
        return "STALE_MAIN_NO_DISPATCH"
    args = ["gh", "api", "--method", "POST",
            f"repos/{REPO}/actions/workflows/{workflow}/dispatches", "-f", "ref=main"]
    for key, value in {**inputs, "expected_workflow_sha": sha}.items():
        args += ["-f", f"inputs[{key}]={value}"]
    command(*args)
    return "CANONICAL_" + ("APPROVAL" if workflow == APPROVAL else "ARCHIVE") + "_DISPATCH_ACCEPTED"


def matrix_proof(sha, rid, version, run_id):
    binding = matrix.resolve(sha, ROOT)
    audit = binding["matrix_audit_commit"]
    require(binding["matrix_run_id"] == run_id, "Matrix is not the selected canonical run")
    require_run(api(f"actions/runs/{run_id}"), run_id=run_id, workflow=MATRIX, sha=audit,
                events={"workflow_run", "workflow_dispatch"})
    report, digest, artifact_id = metadata(run_id, "clientflow-candidate-preparation-" + sha,
                                           "CANDIDATE_PREPARATION_MATRIX.json")
    require(artifact_id == binding["matrix_artifact_id"], "Matrix artifact identity changed")
    build_id = report["canonical_build_run_id"]
    require_run(api(f"actions/runs/{build_id}"), run_id=build_id, workflow=BUILD, sha=sha,
                events={"workflow_dispatch"})
    record, _, _ = metadata(build_id, "clientflow-reproducible-metadata-" + sha,
                            "REPRODUCIBILITY.json")
    candidate, installer = build_digests(record, sha=sha, rid=rid, version=version)
    require_recovered_matrix(sha, audit, run_id, build_id, candidate)
    matrix.verify(report, repo=ROOT, source=sha, candidate=candidate, build_run_id=build_id, audit=audit)
    return {"build_id": build_id, "candidate": candidate, "installer": installer,
            "reference": reference(rid, build_id, run_id),
            "matrix": {"run_id": run_id, "artifact_id": artifact_id,
                       "audit_commit": audit, "report_sha256": digest}}


def archive_inputs(record, proof, *, sha, approval_id):
    require(type(record.get("schema_version")) is int and record["schema_version"] == 1
            and record.get("source_commit") == sha
            and type(record.get("release_build_run_id")) is int
            and record["release_build_run_id"] == proof["build_id"]
            and record.get("candidate_sha256") == proof["candidate"]
            and record.get("installer_sha256") == proof["installer"]
            and record.get("approval_reference") == proof["reference"]
            and record.get("compatibility_matrix") == proof["matrix"]
            and type(record.get("approved_bundle_size")) is int and record["approved_bundle_size"] > 0
            and isinstance(record.get("approved_bundle_sha256"), str)
            and DIGEST.fullmatch(record["approved_bundle_sha256"]),
            "Approved metadata differs from verified matrix/build")
    return {"approval_run_id": approval_id, "expected_source_sha": sha,
            "expected_approved_sha256": record["approved_bundle_sha256"],
            "expected_approval_reference": proof["reference"], "confirm_archive": "true"}


def evidence_identity(head):
    event_name = os.environ["GITHUB_EVENT_NAME"]
    if event_name == "workflow_run":
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_bytes())
        audit = event["workflow_run"]["head_sha"]
        workflow, run_id = event_identity(event, audit)
    elif event_name == "workflow_dispatch":
        raw = os.environ.get("EVIDENCE_RUN_ID", "")
        require(os.environ.get("GITHUB_REF") == "refs/heads/main"
                and re.fullmatch(r"[1-9][0-9]{0,18}", raw),
                "Invalid explicit recovery evidence")
        run_id = int(raw)
        run = api(f"actions/runs/{run_id}")
        audit = run.get("head_sha")
        path = run.get("path")
        require(path in {".github/workflows/" + MATRIX, ".github/workflows/" + APPROVAL},
                "Unexpected recovery evidence workflow")
        workflow = path.rsplit("/", 1)[1]
    else:
        raise ValueError("Unexpected continuation event")
    run = api(f"actions/runs/{run_id}")
    require_run(run, run_id=run_id, workflow=workflow, sha=audit,
                events={"workflow_run", "workflow_dispatch"} if workflow == MATRIX
                else {"workflow_dispatch"})
    matrix.git(ROOT, "merge-base", "--is-ancestor", audit, head)
    return workflow, run_id, audit


def run():
    head = os.environ["GITHUB_SHA"]
    stage("trusted_main")
    require(os.environ["GITHUB_REPOSITORY"] == REPO and SHA.fullmatch(head),
            "Unexpected repository or checkout SHA")
    require(command("git", "rev-parse", "HEAD").strip() == head and not command(
        "git", "status", "--porcelain=v1", "--untracked-files=all").strip(), "Untrusted checkout")
    if main_head() != head:
        return "STALE_MAIN_NO_DISPATCH"
    stage("evidence_provenance")
    workflow, run_id, audit = evidence_identity(head)
    stage("candidate_source")
    source = artifact_source(run_id, "clientflow-candidate-preparation-" if workflow == MATRIX
                             else "clientflow-approved-metadata-")
    require_candidate_continuity(ROOT, source, head)
    matrix.git(ROOT, "merge-base", "--is-ancestor", source, audit)
    stage("current_source_gate")
    report = inspect(ROOT)
    require(report["source_verified"], "Source integrity failed")
    if not report["candidate_identity_advanced"]:
        return "NO_NEW_RELEASE_ELIGIBLE_SOURCE"
    version = report["version"]
    rid = f"clientflow-{version}-seq-{report['release_sequence']}"
    require(source_preflight(ROOT)["release_id"] == rid, "Candidate source differs")
    stage("green_ci")
    for sha in dict.fromkeys((head, source)):
        command(sys.executable, "scripts/verify_github_ci_run.py", "--repository", REPO,
                "--sha", sha, "--workflow", "ci.yml", "--head-branch", "main")
    recovery = os.environ.get("RECOVER_APPROVAL_RUN_ID", "")
    if recovery:
        require(workflow == MATRIX and os.environ["GITHUB_EVENT_NAME"] == "workflow_dispatch"
                and re.fullmatch(r"[1-9][0-9]{0,18}", recovery),
                "Explicit approval recovery requires a matrix and manual dispatch")
    recovery_id = int(recovery) if recovery else None
    if workflow == MATRIX:
        stage("matrix_proof")
        proof = matrix_proof(source, rid, version, run_id)
        stage("approval_dispatch")
        return dispatch(APPROVAL, head, {"expected_source_sha": source,
            "expected_candidate_sha256": proof["candidate"], "expected_installer_sha256": proof["installer"],
            "approval_reference": proof["reference"], "approve_release": "true"},
            recovery_id=recovery_id)
    stage("approval_proof")
    # A new producer definition requires a separately reviewed approval.
    approval_path = ".github/workflows/" + APPROVAL
    require(matrix.git(ROOT, "rev-parse", audit + ":" + approval_path)
            == matrix.git(ROOT, "rev-parse", head + ":" + approval_path),
            "Approval producer changed")
    record, _, _ = metadata(run_id, "clientflow-approved-metadata-" + source, "APPROVAL.json")
    proof = matrix_proof(source, rid, version, record["compatibility_matrix"]["run_id"])
    if record.get("approval_reference") != proof["reference"]:
        return "MANUAL_APPROVAL_NO_AUTOMATIC_ARCHIVE"
    stage("archive_dispatch")
    return dispatch(ARCHIVE, head, archive_inputs(record, proof, sha=source, approval_id=run_id))

def main():
    try:
        print("CLIENTFLOW_AUTOMATIC_CONTINUATION=" + run())
        return 0
    except (OSError, ValueError, TypeError, KeyError, AttributeError, subprocess.SubprocessError) as exc:
        print("CLIENTFLOW_AUTOMATIC_CONTINUATION=BLOCKED:" + type(exc).__name__)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
