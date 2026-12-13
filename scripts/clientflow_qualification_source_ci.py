"""Observe canonical GitHub CI for exact immutable release source bytes.

Only the fixed GitHub API and canonical repository/workflow are accepted.
No write permission, no configurable API origin, and no redirect forwarding.
Fetch outside DB transactions. Missing, stale-attempt or ambiguous data denies
the check; a successful CI run is not physical functional acceptance.
"""
from __future__ import annotations

import json
import os
import re
from urllib.request import HTTPRedirectHandler, Request, build_opener

REPOSITORY = "kulvib/display-planiq"
API = "https://api.github.com/repos/" + REPOSITORY
CORE = frozenset({
    "Backend, migrations and contracts",
    "Frontend contracts and build",
    "Ubuntu 26.04 executable proof scope",
    "Ubuntu 26.04 client host executable contracts",
})
# Exact approved parallel layout. Historical sources retain their original
# six-job contract; a partially present parallel layout is never accepted.
PARALLEL_CORE = CORE | frozenset({
    "Backend core, migrations and Python contracts",
    "Backend browser, operational and fleet proofs",
    "Frontend core, build and browser contracts",
    "Frontend coordinated Livestream browser lifecycle",
    "Frontend native RDP and coordinated Python worker",
    "Frontend Control Room browser and worker proofs",
})
SCOPED = frozenset({
    "Ubuntu 26.04 platform capability proof",
    "Ubuntu 26.04 preclaim recovery proof",
})


class SourceCIDenied(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise SourceCIDenied(reason)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise SourceCIDenied("Unexpected GitHub redirect")


def _get(path):
    require(path.startswith("/actions/"), "Unexpected GitHub API path")
    headers = {"Accept": "application/vnd.github+json",
               "X-GitHub-Api-Version": "2022-11-28",
               "User-Agent": "PlanIQ-ClientFlow-Qualification"}
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = "Bearer " + token
    with build_opener(_NoRedirect()).open(Request(API + path, headers=headers), timeout=10) as response:
        raw = response.read(2_000_001)
    require(len(raw) <= 2_000_000, "GitHub response exceeds bound")
    value = json.loads(raw)
    require(isinstance(value, dict), "GitHub response shape differs")
    return value


def _bounded_rows(value, key):
    rows = value.get(key)
    require(isinstance(rows, list) and type(value.get("total_count")) is int
            and 0 <= value["total_count"] == len(rows) <= 100
            and all(isinstance(row, dict) for row in rows), "Incomplete GitHub inventory")
    return rows


def _positive(value):
    return type(value) is int and value > 0


def _required_core(names):
    names = set(names)
    for required in (CORE, PARALLEL_CORE):
        if names == required | SCOPED:
            return required
    return None


def observe_source_ci(source_commit):
    require(isinstance(source_commit, str) and re.fullmatch(r"[a-f0-9]{40}", source_commit),
            "Exact source commit required")
    runs = _bounded_rows(_get("/actions/workflows/ci.yml/runs?head_sha=" + source_commit
        + "&event=push&branch=main&per_page=100"), "workflow_runs")
    require(bool(runs) and all(_positive(row.get("id")) for row in runs)
            and len({row["id"] for row in runs}) == len(runs), "Canonical CI run missing or ambiguous")
    # Do not search only successful runs or fall back to an older green run.
    run = max(runs, key=lambda row: row["id"])
    run_id, attempt = run["id"], run.get("run_attempt")
    require(run.get("head_sha") == source_commit and run.get("head_branch") == "main"
            and run.get("event") == "push" and run.get("path") == ".github/workflows/ci.yml"
            and run.get("status") == "completed" and run.get("conclusion") == "success"
            and (run.get("repository") or {}).get("full_name") == REPOSITORY
            and (run.get("head_repository") or {}).get("full_name") == REPOSITORY
            and _positive(attempt), "Exact source CI did not pass")
    jobs = _bounded_rows(_get(f"/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100"), "jobs")
    require(all(_positive(row.get("id")) and row.get("run_id") == run_id
                and row.get("run_attempt") == attempt and row.get("head_sha") == source_commit
                and row.get("status") == "completed" and isinstance(row.get("name"), str)
                for row in jobs), "CI job identity differs")
    names = {row["name"]: row for row in jobs}
    required = _required_core(names)
    require(len(names) == len(jobs) and len({row["id"] for row in jobs}) == len(jobs)
            and required is not None, "CI job coverage differs")
    require(all(names[name].get("conclusion") == "success" for name in required)
            and all(names[name].get("conclusion") in {"success", "skipped"} for name in SCOPED),
            "Required CI job did not pass")
    # The required client-host aggregate is the canonical scope gate; scoped
    # jobs are not individually treated as PASS if GitHub skipped them.
    fresh = _get(f"/actions/runs/{run_id}")
    require(all(fresh.get(key) == run.get(key) for key in
                ("id", "head_sha", "run_attempt", "status", "conclusion")),
            "CI attempt changed during verification")
    return {"repository": REPOSITORY, "source_commit": source_commit, "run_id": run_id,
            "run_attempt": attempt, "jobs": [
                {"id": names[name]["id"], "name": name, "conclusion": names[name]["conclusion"]}
                for name in sorted(names)]}


def collect_source_ci(source_commit):
    try:
        return observe_source_ci(source_commit)
    except (ValueError, RuntimeError, OSError, TypeError, AttributeError):
        return None


def matches_source_observation(value, source_commit):
    """Defense in depth for the internal CLI-to-observer handoff.

    This validates shape and release binding, not authenticity. The CLI must
    acquire the observation through collect_source_ci, not from operator JSON.
    """
    if (not isinstance(value, dict) or set(value) != {
            "repository", "source_commit", "run_id", "run_attempt", "jobs"}
            or value["repository"] != REPOSITORY or value["source_commit"] != source_commit
            or not _positive(value["run_id"]) or not _positive(value["run_attempt"])
            or not isinstance(value["jobs"], list)
            or len(value["jobs"]) not in {len(CORE | SCOPED), len(PARALLEL_CORE | SCOPED)}):
        return False
    jobs = value["jobs"]
    if not all(isinstance(row, dict) and set(row) == {"id", "name", "conclusion"}
               and _positive(row["id"]) and isinstance(row["name"], str)
               and isinstance(row["conclusion"], str) for row in jobs):
        return False
    names = {row["name"]: row for row in jobs}
    required = _required_core(names)
    return (len(names) == len(jobs) and len({row["id"] for row in jobs}) == len(jobs)
            and required is not None
            and all(names[name]["conclusion"] == "success" for name in required)
            and all(names[name]["conclusion"] in {"success", "skipped"} for name in SCOPED))
