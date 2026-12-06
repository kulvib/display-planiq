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


def existing_attempt(pages, workflow, sha):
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
    for row in rows:
        require(row.get("path") == ".github/workflows/" + workflow
                and row.get("event") == "workflow_dispatch" and row.get("head_branch") == "main"
                and row.get("head_sha") == sha
                and (row.get("head_repository") or {}).get("full_name") == REPO,
                "Unexpected dispatch inventory row")
    return bool(rows)


def dispatch(workflow, sha, inputs):
    require(workflow in {APPROVAL, ARCHIVE}, "Unexpected continuation destination")
    endpoint = (f"repos/{REPO}/actions/workflows/{workflow}/runs"
                f"?event=workflow_dispatch&branch=main&head_sha={sha}&per_page=100")
    pages = json.loads(command("gh", "api", "--paginate", "--slurp", endpoint))
    if existing_attempt(pages, workflow, sha):
        return "ALREADY_ATTEMPTED_NO_DISPATCH"
    if main_head() != sha:
        return "STALE_MAIN_NO_DISPATCH"
    args = ["gh", "api", "--method", "POST",
            f"repos/{REPO}/actions/workflows/{workflow}/dispatches", "-f", "ref=main"]
    for key, value in inputs.items():
        args += ["-f", f"inputs[{key}]={value}"]
    command(*args)
    return "CANONICAL_" + ("APPROVAL" if workflow == APPROVAL else "ARCHIVE") + "_DISPATCH_ACCEPTED"


def matrix_proof(sha, rid, version, run_id):
    require_run(api(f"actions/runs/{run_id}"), run_id=run_id, workflow=MATRIX, sha=sha,
                events={"workflow_run", "workflow_dispatch"})
    binding = matrix.resolve(sha, ROOT)
    require(binding["matrix_run_id"] == run_id and binding["matrix_audit_commit"] == sha,
            "Matrix is not the selected canonical run")
    report, digest, artifact_id = metadata(run_id, "clientflow-candidate-preparation-" + sha,
                                           "CANDIDATE_PREPARATION_MATRIX.json")
    require(artifact_id == binding["matrix_artifact_id"], "Matrix artifact identity changed")
    build_id = report["canonical_build_run_id"]
    require_run(api(f"actions/runs/{build_id}"), run_id=build_id, workflow=BUILD, sha=sha,
                events={"workflow_dispatch"})
    record, _, _ = metadata(build_id, "clientflow-reproducible-metadata-" + sha,
                            "REPRODUCIBILITY.json")
    candidate, installer = build_digests(record, sha=sha, rid=rid, version=version)
    matrix.verify(report, repo=ROOT, source=sha, candidate=candidate, build_run_id=build_id, audit=sha)
    return {"build_id": build_id, "candidate": candidate, "installer": installer,
            "reference": reference(rid, build_id, run_id),
            "matrix": {"run_id": run_id, "artifact_id": artifact_id,
                       "audit_commit": sha, "report_sha256": digest}}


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


def run():
    sha = os.environ["GITHUB_SHA"]
    require(os.environ["GITHUB_REPOSITORY"] == REPO and os.environ["GITHUB_EVENT_NAME"] == "workflow_run",
            "Unexpected repository or event")
    workflow, run_id = event_identity(json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_bytes()), sha)
    require(command("git", "rev-parse", "HEAD").strip() == sha and not command(
        "git", "status", "--porcelain=v1", "--untracked-files=all").strip(), "Untrusted checkout")
    if main_head() != sha:
        return "STALE_MAIN_NO_DISPATCH"
    report = inspect(ROOT)
    require(report["source_verified"], "Source integrity failed")
    if not report["candidate_identity_advanced"]:
        return "NO_NEW_RELEASE_ELIGIBLE_SOURCE"
    version = report["version"]
    rid = f"clientflow-{version}-seq-{report['release_sequence']}"
    require(source_preflight(ROOT)["release_id"] == rid, "Candidate source differs")
    command(sys.executable, "scripts/verify_github_ci_run.py", "--repository", REPO,
            "--sha", sha, "--workflow", "ci.yml", "--head-branch", "main")
    verify_remote_inventory(REPO, ROOT)
    if workflow == MATRIX:
        proof = matrix_proof(sha, rid, version, run_id)
        return dispatch(APPROVAL, sha, {"expected_source_sha": sha,
            "expected_candidate_sha256": proof["candidate"], "expected_installer_sha256": proof["installer"],
            "approval_reference": proof["reference"], "approve_release": "true"})
    require_run(api(f"actions/runs/{run_id}"), run_id=run_id, workflow=APPROVAL, sha=sha,
                events={"workflow_dispatch"})
    record, _, _ = metadata(run_id, "clientflow-approved-metadata-" + sha, "APPROVAL.json")
    proof = matrix_proof(sha, rid, version, record["compatibility_matrix"]["run_id"])
    if record.get("approval_reference") != proof["reference"]:
        return "MANUAL_APPROVAL_NO_AUTOMATIC_ARCHIVE"
    return dispatch(ARCHIVE, sha, archive_inputs(record, proof, sha=sha, approval_id=run_id))


def main():
    try:
        print("CLIENTFLOW_AUTOMATIC_CONTINUATION=" + run())
        return 0
    except (OSError, ValueError, TypeError, KeyError, AttributeError, subprocess.SubprocessError) as exc:
        print("CLIENTFLOW_AUTOMATIC_CONTINUATION=BLOCKED:" + type(exc).__name__)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
