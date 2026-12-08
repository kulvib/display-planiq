#!/usr/bin/env python3
"""Dispatch only the unsigned canonical build from an exact successful main CI.

No approval, signing, publication or deployment authority. No PR artifacts or
caches. An ambiguous dispatch fails closed; do not retry it automatically.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import urlparse

from clientflow_61b2g_release_source_gate import inspect
from clientflow_63d11_prevent_duplicate_build import verify, verify_remote_inventory
from verify_clientflow_candidate_handoff import source_preflight

ROOT = Path(__file__).resolve().parents[1]
SHA = re.compile(r"[0-9a-f]{40}\Z")
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
IDENTITY = re.compile(r"clientflow-[0-9]+\.[0-9]+\.[0-9]+-seq-[1-9][0-9]*\Z")
WORKFLOW = "release-build.yml"


def stage(name):
    # Fixed labels only: never print remote output or credentials.
    print("CLIENTFLOW_BUILD_STAGE=" + name, flush=True)


def require_event(event: dict, repository: str, sha: str) -> None:
    run = event["workflow_run"]
    if (not SHA.fullmatch(sha)
            or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository)
            or event.get("action") != "completed"
            or event["repository"]["full_name"] != repository
            or run["head_repository"]["full_name"] != repository
            or run["head_sha"] != sha
            or run["head_branch"] != "main"
            or run["path"] != ".github/workflows/ci.yml"
            or run["event"] != "push"
            or run["status"] != "completed"
            or run["conclusion"] != "success"
            or type(run["id"]) is not int or run["id"] <= 0):
        raise ValueError("untrusted_ci_event")


def transport(root: Path, repository: str) -> tuple[str, str]:
    lock = root / "client/release/runtime-platform-inputs.lock.json"
    pin = root / "client/release/automatic-build-transport.json"
    for path in (lock, pin):
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 1_000_000:
            raise ValueError("unsafe_transport_binding")
    record = json.loads(pin.read_bytes())
    if (set(record) != {"schema_version", "platform_lock_sha256", "runtime_inputs_url",
                        "runtime_inputs_sha256", "verified_build_run_id"}
            or type(record["schema_version"]) is not int or record["schema_version"] != 1
            or type(record["verified_build_run_id"]) is not int or record["verified_build_run_id"] <= 0
            or record["platform_lock_sha256"] != hashlib.sha256(lock.read_bytes()).hexdigest()):
        raise ValueError("transport_lock_changed")
    url, digest = record["runtime_inputs_url"], record["runtime_inputs_sha256"]
    parsed = urlparse(url)
    prefix = f"/{repository}/releases/download/"
    if (parsed.scheme != "https" or parsed.netloc != "github.com"
            or not parsed.path.startswith(prefix) or parsed.params or parsed.query or parsed.fragment
            or not re.fullmatch(r"runtime-inputs-[0-9]+-[0-9a-f]{40}-transport/"
                                r"clientflow-runtime-inputs-python-[0-9.]+-amd64-[0-9]+-[0-9a-f]{40}\.tar",
                                parsed.path[len(prefix):])
            or not DIGEST.fullmatch(digest)):
        raise ValueError("invalid_transport_binding")
    return url, digest


def existing_attempt(pages: list, sha: str, release_id: str) -> bool:
    if not SHA.fullmatch(sha) or not IDENTITY.fullmatch(release_id):
        raise ValueError("invalid_build_identity")
    if not isinstance(pages, list) or not pages:
        raise ValueError("invalid_run_inventory")
    count = pages[0]["total_count"]
    if type(count) is not int or count < 0:
        raise ValueError("invalid_run_count")
    runs = []
    for page in pages:
        if page["total_count"] != count or not isinstance(page["workflow_runs"], list):
            raise ValueError("run_inventory_changed")
        runs.extend(page["workflow_runs"])
    ids = {run["id"] for run in runs}
    if len(runs) != count or len(ids) != count:
        raise ValueError("incomplete_or_duplicate_run_inventory")
    for run in runs:
        if (run["path"] != ".github/workflows/release-build.yml"
                or run["event"] != "workflow_dispatch" or run["head_branch"] != "main"
                or not SHA.fullmatch(run["head_sha"]) or not isinstance(run["display_title"], str)):
            raise ValueError("unexpected_build_run")
    return any(run["head_sha"] == sha or run["display_title"] == f"ClientFlow build {release_id}"
               for run in runs)


def command(*args: str) -> str:
    result = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, timeout=90, check=False)
    if result.returncode:
        raise ValueError("github_or_source_command_failed")
    return result.stdout


def main_head(repository: str) -> str:
    return json.loads(command("gh", "api", f"repos/{repository}/git/ref/heads/main"))["object"]["sha"]


def run() -> str:
    repository, sha = os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_SHA"]
    stage("trusted_event")
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_bytes())
    require_event(event, repository, sha)
    if os.environ.get("GITHUB_EVENT_NAME") != "workflow_run":
        raise ValueError("unexpected_event")
    if command("git", "rev-parse", "HEAD").strip() != sha or command(
            "git", "status", "--porcelain=v1", "--untracked-files=all").strip():
        raise ValueError("checkout_not_exact_clean_source")
    if main_head(repository) != sha:
        return "STALE_MAIN_NO_DISPATCH"
    # inspect validates the whole tracked integrity manifest and historic pins.
    stage("source_integrity")
    report = inspect(ROOT)
    if not report["source_verified"]:
        print("CLIENTFLOW_BUILD_SOURCE_CHECKS_FAILED=" + ",".join(
            key for key, result in report.get("checks", {}).items()
            if result.get("pass") is False), flush=True)
        raise ValueError("source_integrity_failed")
    if not report["candidate_identity_advanced"]:
        return "NO_NEW_BUILD_ELIGIBLE_SOURCE"
    release_id = f"clientflow-{report['version']}-seq-{report['release_sequence']}"
    stage("source_identity")
    if not IDENTITY.fullmatch(release_id) or source_preflight(ROOT)["release_id"] != release_id:
        raise ValueError("source_handoff_identity_mismatch")
    stage("green_ci")
    command(sys.executable, "scripts/verify_github_ci_run.py", "--repository", repository,
            "--sha", sha, "--workflow", "ci.yml", "--head-branch", "main")
    # Observe a previously admitted attempt before transport and unpublished
    # inventory checks. This is a no-op, not new build or release authority.
    stage("attempt_inventory")
    endpoint = f"repos/{repository}/actions/workflows/{WORKFLOW}/runs?event=workflow_dispatch&branch=main&per_page=100"
    pages = json.loads(command("gh", "api", "--paginate", "--slurp", endpoint))
    if existing_attempt(pages, sha, release_id):
        return "BUILD_ALREADY_ATTEMPTED_NO_DISPATCH"
    stage("new_build_eligibility")
    verify(sha, ROOT)
    stage("transport")
    url, digest = transport(ROOT, repository)
    stage("remote_inventory")
    verify_remote_inventory(repository, ROOT)
    # Recheck main immediately before dispatch; the build independently checks
    # its actual workflow-dispatch SHA, so even a concurrent merge fails shut.
    if main_head(repository) != sha:
        return "STALE_MAIN_NO_DISPATCH"
    stage("build_dispatch")
    command("gh", "api", "--method", "POST",
            f"repos/{repository}/actions/workflows/{WORKFLOW}/dispatches",
            "-f", "ref=main", "-f", f"inputs[expected_source_sha]={sha}",
            "-f", f"inputs[runtime_inputs_url]={url}",
            "-f", f"inputs[runtime_inputs_sha256]={digest}",
            "-f", f"inputs[automatic_release_id]={release_id}")
    return "CANONICAL_UNSIGNED_BUILD_DISPATCH_ACCEPTED"


def main() -> int:
    try:
        print("CLIENTFLOW_AUTOMATIC_BUILD=" + run())
        return 0
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as exc:
        # Never expose credentials, command arguments, or raw remote output.
        print("CLIENTFLOW_AUTOMATIC_BUILD=BLOCKED:" + type(exc).__name__)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
