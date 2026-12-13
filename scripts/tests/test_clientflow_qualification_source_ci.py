from copy import deepcopy

import pytest

from scripts import clientflow_qualification_source_ci as ci


SOURCE = "a" * 40


@pytest.fixture
def api(monkeypatch):
    run = {"id": 20, "head_sha": SOURCE, "head_branch": "main", "event": "push",
           "path": ".github/workflows/ci.yml", "status": "completed", "conclusion": "success",
           "run_attempt": 2, "repository": {"full_name": ci.REPOSITORY},
           "head_repository": {"full_name": ci.REPOSITORY}}
    runs = {"total_count": 1, "workflow_runs": [run]}
    jobs = {"total_count": 6, "jobs": [
        {"id": 100 + i, "run_id": 20, "run_attempt": 2, "head_sha": SOURCE,
         "status": "completed", "name": name,
         "conclusion": "success" if name in ci.CORE else "skipped"}
        for i, name in enumerate(sorted(ci.CORE | ci.SCOPED))]}
    fresh = deepcopy(run)
    def get(path):
        if path.startswith("/actions/workflows/ci.yml/runs?"):
            return runs
        if path == "/actions/runs/20/attempts/2/jobs?per_page=100":
            return jobs
        if path == "/actions/runs/20":
            return fresh
        raise AssertionError(path)
    monkeypatch.setattr(ci, "_get", get)
    return run, runs, jobs, fresh


def test_source_ci_reads_exact_attempt_and_preserves_skipped_status(api):
    result = ci.observe_source_ci(SOURCE)
    assert result["source_commit"] == SOURCE and result["run_attempt"] == 2
    assert sum(row["conclusion"] == "success" for row in result["jobs"]) == 4


@pytest.mark.parametrize("change", ["new_failure", "wrong_source", "wrong_repo", "wrong_attempt",
    "missing_job", "skipped_core", "partial_page", "attempt_changed", "duplicate_job"])
def test_source_ci_fails_closed(api, change):
    run, runs, jobs, fresh = api
    if change == "new_failure":
        runs["workflow_runs"].append({**run, "id": 21, "conclusion": "failure"})
        runs["total_count"] += 1
    elif change == "wrong_source":
        run["head_sha"] = "b" * 40
    elif change == "wrong_repo":
        run["head_repository"] = {"full_name": "other/repo"}
    elif change == "wrong_attempt":
        jobs["jobs"][0]["run_attempt"] = 1
    elif change == "missing_job":
        jobs["jobs"].pop()
        jobs["total_count"] -= 1
    elif change == "skipped_core":
        next(row for row in jobs["jobs"] if row["name"] in ci.CORE)["conclusion"] = "skipped"
    elif change == "partial_page":
        jobs["total_count"] += 1
    elif change == "attempt_changed":
        fresh["run_attempt"] = 3
    else:
        jobs["jobs"][1]["id"] = jobs["jobs"][0]["id"]
    assert ci.collect_source_ci(SOURCE) is None

def test_parallel_source_ci_preserves_all_required_lanes(api):
    _, _, jobs, _ = api
    template = jobs["jobs"][0]
    for i, name in enumerate(sorted(ci.PARALLEL_CORE - ci.CORE), 200):
        jobs["jobs"].append({**template, "id": i, "name": name, "conclusion": "success"})
    jobs["total_count"] = len(jobs["jobs"])
    report = ci.observe_source_ci(SOURCE)
    assert ci.matches_source_observation(report, SOURCE)
    assert len(report["jobs"]) == len(ci.PARALLEL_CORE | ci.SCOPED)
    for row in jobs["jobs"]:
        if row["name"] in ci.PARALLEL_CORE - ci.CORE:
            row["conclusion"] = "skipped"
            assert ci.collect_source_ci(SOURCE) is None
            row["conclusion"] = "success"
    jobs["jobs"].pop()
    jobs["total_count"] -= 1
    assert ci.collect_source_ci(SOURCE) is None
    report["jobs"].pop()
    assert not ci.matches_source_observation(report, SOURCE)
