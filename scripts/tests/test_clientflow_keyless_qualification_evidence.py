"""No trust expansion, secret distribution, synthetic PASS or human impersonation."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

import jwt
import pytest
import yaml
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import HTTPException
from starlette.requests import Request

from scripts import clientflow_live_qualification_evidence as runner
from service1 import clientflow_qualification_evidence_snapshot as snapshot
from service1.clientflow_qualification_summary import (
    MACHINE_REQUIRED, FUNCTIONAL_REQUIRED, aggregate_counts,
)
from service1.routers import clientflow_successor_evidence as endpoint

ROOT = Path(__file__).resolve().parents[2]
HEAD = "a" * 40


def report():
    names = MACHINE_REQUIRED + FUNCTIONAL_REQUIRED
    value = {
        "mode": "automatic_machine_qualification_observation",
        "runtime_commit": HEAD, "source_commit": "b" * 40,
        "release_id": "clientflow-1.4.15-seq-1265",
        "observed_at": datetime.now(timezone.utc).isoformat(),
        "observed_client_count": 1,
        "checks": {name: {"pass": 0, "fail": 0, "not_observed": 1} for name in names},
        "blockers": sorted(names), "all_required_checks_passed": False,
        "promotion_authorized": False, "deployment_authorized": False,
        "operator_browser_readiness": {"manual_key": "missing", "historical_orders": {
            name: int(name == "no_verified_receipt_in_scope") for name in snapshot.HISTORY_STATES}},
        "rollback_observation": {"credential": "must-not-export"},
    }
    value["qualification_counts"] = aggregate_counts(value)
    return value


def test_snapshot_exact_scope_and_no_raw_evidence_or_authority():
    value = report()
    projected = snapshot.project(value, commit=HEAD, now=datetime.now(timezone.utc))
    assert projected["qualification_counts"]["gate_counts"] == {"pass": 0, "fail": 0, "not_observed": 33}
    assert "must-not-export" not in json.dumps(projected)
    assert runner.validate(projected, HEAD) == value["qualification_counts"]
    for change in ({"promotion_authorized": True}, {"runtime_commit": "c" * 40},
                   {"observed_at": (datetime.now(timezone.utc) - timedelta(minutes=11)).isoformat()},
                   {"operator_browser_readiness": {"manual_key": "missing", "historical_orders": {}}},
                   {"qualification_counts": {}}):
        with pytest.raises(ValueError):
            snapshot.project({**value, **change}, commit=HEAD, now=datetime.now(timezone.utc))


def test_snapshot_is_invalidated_and_cannot_be_mutated():
    snapshot.clear()
    try:
        assert snapshot.read(HEAD) is None
        snapshot.publish(report(), commit=HEAD)
        assert snapshot.read("c" * 40) is None
        a = snapshot.read(HEAD)
        a["operator_browser_readiness"]["manual_key"] = "invalid"
        assert snapshot.read(HEAD)["operator_browser_readiness"]["manual_key"] == "missing"
        snapshot.clear()
        assert snapshot.read(HEAD) is None
    finally:
        snapshot.clear()


def test_oidc_scopes_are_disjoint_and_exact_deployed_main(monkeypatch):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    monkeypatch.setattr(endpoint, "_key", lambda kid: key.public_key())
    monkeypatch.setattr(endpoint, "IS_PRODUCTION", True)
    monkeypatch.setenv("RENDER_GIT_COMMIT", HEAD)
    now = int(datetime.now(timezone.utc).timestamp())
    claims = {"iss": endpoint.ISSUER, "aud": endpoint.QUALIFICATION_AUDIENCE,
              "sub": "repo:" + endpoint.REPOSITORY + ":ref:refs/heads/main",
              "repository": endpoint.REPOSITORY, "repository_id": endpoint.REPOSITORY_ID,
              "ref": "refs/heads/main", "workflow_ref": endpoint.QUALIFICATION_WORKFLOW_REF,
              "sha": HEAD, "workflow_sha": HEAD, "runner_environment": "github-hosted",
              "event_name": "schedule", "run_id": "123", "iat": now, "nbf": now, "exp": now + 300}

    def sign(value):
        return jwt.encode(value, key, algorithm="RS256", headers={"kid": "test-key"})

    def request(value):
        return Request({"type": "http", "headers": [(b"authorization", ("Bearer " + sign(value)).encode())]})

    assert endpoint.verify_identity(sign(claims), purpose="qualification") == claims
    with pytest.raises((ValueError, jwt.PyJWTError)):
        endpoint.verify_identity(sign(claims))
    for changes in ({"aud": endpoint.AUDIENCE}, {"workflow_ref": endpoint.WORKFLOW_REF},
                    {"ref": "refs/heads/feature"}, {"event_name": "pull_request"},
                    {"runner_environment": "self-hosted"}, {"workflow_sha": "b" * 40}):
        with pytest.raises(HTTPException) as denied:
            endpoint.live_qualification_evidence(request({**claims, **changes}))
        assert denied.value.status_code == 401
    snapshot.clear()
    try:
        with pytest.raises(HTTPException) as pending:
            endpoint.live_qualification_evidence(request(claims))
        assert pending.value.status_code == 409
        snapshot.publish(report(), commit=HEAD)
        response = endpoint.live_qualification_evidence(request(claims))
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert json.loads(response.body)["promotion_authorized"] is False
        with pytest.raises(HTTPException) as mismatch:
            endpoint.live_qualification_evidence(request({**claims, "sha": "c" * 40, "workflow_sha": "c" * 40}))
        assert mismatch.value.status_code == 409
    finally:
        snapshot.clear()


def test_workflow_grants_no_release_or_repository_write_authority():
    workflow = yaml.safe_load((ROOT / ".github/workflows/release-live-qualification.yml").read_text())
    assert workflow["permissions"] == {}
    assert workflow["jobs"]["observe"]["permissions"] == {"contents": "read", "id-token": "write"}
    assert workflow["on"]["schedule"]
    assert runner.AUDIENCE == endpoint.QUALIFICATION_AUDIENCE
    steps = workflow["jobs"]["observe"]["steps"]
    observations = [step for step in steps if step.get("name") == "Preserve non-authorizing qualification observation"]
    reviews = [step for step in steps if step.get("name") == "Preserve non-authorizing calendar impact review"]
    assert len(observations) == len(reviews) == 1
    assert observations[0]["with"]["path"].endswith("/clientflow-live-qualification-evidence.json")
    assert reviews[0]["with"]["path"].endswith("/clientflow-calendar-impact-review.json")
    assert observations[0]["with"]["name"] != reviews[0]["with"]["name"]
    assert reviews[0]["if"] == "steps.evidence.outputs.observed == 'true'"

    derivations = [step for step in steps if step.get("name") == "Derive non-authorizing qualification VM source pins"]
    pins = [step for step in steps if step.get("name") == "Preserve qualification VM source pins"]
    assert len(derivations) == len(pins) == 1
    assert derivations[0]["if"] == pins[0]["if"] == reviews[0]["if"]
    assert '--pin-from-git . --runtime-commit "$GITHUB_SHA"' in derivations[0]["run"]
    assert "--boot-config" not in derivations[0]["run"]
    assert "--recover-pinned-source" not in derivations[0]["run"]
    assert pins[0]["with"]["path"].endswith("/clientflow-qualification-vm-source-pins.json")
    assert pins[0]["with"]["name"] not in (observations[0]["with"]["name"], reviews[0]["with"]["name"])


def test_runner_rejects_mismatched_counts_and_pending(monkeypatch):
    projected = snapshot.project(report(), commit=HEAD, now=datetime.now(timezone.utc))
    altered = deepcopy(projected)
    altered["qualification_counts"]["gate_counts"]["pass"] = 33
    with pytest.raises(ValueError):
        runner.validate(altered, HEAD)
    with pytest.raises(ValueError):
        runner.validate({**projected, "raw_secret": "not-allowed"}, HEAD)
    from urllib.error import HTTPError
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_URL", "https://issuer.example/token")
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "test-token")
    calls = []

    def read(request):
        calls.append(request)
        if len(calls) == 1:
            return {"value": "test-oidc"}
        raise HTTPError(request.full_url, 409, "pending", {}, None)

    monkeypatch.setattr(runner, "read_json", read)
    assert runner.fetch() is None
    assert calls[1].full_url == runner.ENDPOINT
    assert calls[1].get_method() == "POST"


def test_runner_logs_only_validated_aggregate_browser_readiness(monkeypatch, tmp_path, capsys):
    projected = snapshot.project(report(), commit=HEAD, now=datetime.now(timezone.utc))
    monkeypatch.setenv("GITHUB_SHA", HEAD)
    monkeypatch.setenv("GITHUB_REPOSITORY", "kulvib/display-planiq")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "outputs"))
    monkeypatch.setattr(runner, "fetch", lambda: projected)
    assert runner.main() == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 3
    assert lines[0] == "LIVE_QUALIFICATION_EVIDENCE=OBSERVED_NOT_AUTHORIZED"
    assert json.loads(lines[1]) == projected["qualification_counts"]
    prefix = "OPERATOR_BROWSER_READINESS="
    assert lines[2].startswith(prefix)
    assert json.loads(lines[2][len(prefix):]) == projected["operator_browser_readiness"]
    assert "must-not-export" not in "\n".join(lines)
    assert "runtime_commit" not in lines[2]
    assert (tmp_path / "outputs").read_text() == "observed=true\n"
    assert json.loads((tmp_path / "clientflow-live-qualification-evidence.json").read_text()) == projected


def test_unattended_candidate_counts_are_exported_without_promoting_or_accepting_fake_ready():
    from service1.clientflow_qualification_summary import UNATTENDED_CANDIDATE_STATES
    value = report()
    value["unattended_browser_candidate"] = dict.fromkeys(UNATTENDED_CANDIDATE_STATES, 0)
    value["unattended_browser_candidate"]["prerequisites_pending"] = 1
    projected = snapshot.project(value, commit=HEAD, now=datetime.now(timezone.utc))
    assert runner.validate(projected, HEAD)["gate_counts"]["pass"] == 0
    assert projected["unattended_browser_candidate"] == value["unattended_browser_candidate"]
    assert projected["promotion_authorized"] is projected["deployment_authorized"] is False
    projected["unattended_browser_candidate"]["prerequisites_pending"] = 0
    projected["unattended_browser_candidate"]["review_ready"] = 1
    with pytest.raises(ValueError):
        runner.validate(projected, HEAD)
