"""Central review must remain non-authorizing and append-only."""
from datetime import datetime, timezone
import json
from pathlib import Path

import jwt
import pytest
import yaml
from cryptography.hazmat.primitives.asymmetric import rsa
from starlette.requests import Request
from fastapi import HTTPException

from scripts import clientflow_central_successor_review as central
from scripts import review_clientflow_general_successor as gate
from scripts import clientflow_general_successor_preflight as preflight
from service1.clientflow_fleet_review_chain import reviewed_chain, REVIEW_PINS
from service1.routers import clientflow_successor_evidence as endpoint

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def claims():
    now = int(datetime.now(timezone.utc).timestamp())
    return {"iss": endpoint.ISSUER, "aud": endpoint.AUDIENCE,
            "sub": "repo:" + endpoint.REPOSITORY + ":ref:refs/heads/main",
            "repository": endpoint.REPOSITORY, "repository_id": endpoint.REPOSITORY_ID,
            "ref": "refs/heads/main", "workflow_ref": endpoint.WORKFLOW_REF,
            "sha": "a"*40, "workflow_sha": "a"*40, "runner_environment": "github-hosted",
            "event_name": "workflow_dispatch", "run_id": "123", "iat": now,
            "nbf": now, "exp": now+300}


def signed(key, data):
    return jwt.encode(data, key, algorithm="RS256", headers={"kid": "test-key"})


def test_oidc_signature_and_exact_workflow_required(monkeypatch, key):
    monkeypatch.setattr(endpoint, "_key", lambda kid: key.public_key())
    data = claims()
    assert endpoint.verify_identity(signed(key, data)) == data
    for changes in ({"repository_id": "999"}, {"repository": "other/repo"},
                    {"ref": "refs/heads/feature"}, {"workflow_ref": "other"},
                    {"workflow_sha": "b"*40}, {"event_name": "pull_request"},
                    {"runner_environment": "self-hosted"}, {"aud": "other"},
                    {"exp": data["iat"]+3600}, {"run_id": True}):
        with pytest.raises((ValueError, jwt.PyJWTError)):
            endpoint.verify_identity(signed(key, {**data, **changes}))
    expired = {**data, "iat": data["iat"]-400, "nbf": data["nbf"]-400,
               "exp": data["iat"]-100}
    with pytest.raises(jwt.PyJWTError):
        endpoint.verify_identity(signed(key, expired))
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    with pytest.raises(jwt.PyJWTError):
        endpoint.verify_identity(signed(other, data))


def test_endpoint_only_observes_after_valid_oidc(monkeypatch, key):
    monkeypatch.setattr(endpoint, "IS_PRODUCTION", True)
    monkeypatch.setenv("RENDER_GIT_COMMIT", "b"*40)
    monkeypatch.setattr(endpoint, "_key", lambda kid: key.public_key())
    monkeypatch.setattr(endpoint, "_observe_after", 0.0)
    calls = []
    monkeypatch.setattr(preflight, "observe", lambda commit:
                        calls.append(commit) or {"deployment_authorized": False})
    def request(token):
        return Request({"type": "http", "headers": [(b"authorization", ("Bearer " + token).encode())]})
    with pytest.raises(HTTPException) as bad:
        endpoint.successor_evidence(request("not-a-token"))
    assert bad.value.status_code == 401 and not calls
    response = endpoint.successor_evidence(request(signed(key, claims())))
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    assert json.loads(response.body) == {"deployment_authorized": False}
    assert calls == ["b"*40]
    with pytest.raises(HTTPException) as busy:
        endpoint.successor_evidence(request(signed(key, claims())))
    assert busy.value.status_code == 429 and len(calls) == 1


def test_deployed_producers_require_ancestry_and_equal_blobs(monkeypatch):
    calls = []
    def git(*args):
        calls.append(args)
        return "blob"
    monkeypatch.setattr(gate.archive, "git", git)
    gate.require_deployed_producers("a"*40, "b"*40)
    assert calls[0] == ("merge-base", "--is-ancestor", "a"*40, "b"*40)
    assert len(calls) == 1 + 2*len(gate.PREFLIGHT_PRODUCERS)
    monkeypatch.setattr(gate.archive, "git", lambda *args: args[-1])
    with pytest.raises(ValueError, match="producer differs"):
        gate.require_deployed_producers("a"*40, "b"*40)


def test_audit_head_preserves_immutable_producer(monkeypatch):
    row = {"id": 8, "head_sha": "a"*40, "head_branch": "main",
           "path": ".github/workflows/" + gate.AUDIT_WORKFLOW,
           "event": "workflow_dispatch", "status": "completed", "conclusion": "success",
           "head_repository": {"full_name": gate.continuation.REPO}}
    monkeypatch.setattr(gate.continuation, "api", lambda path: row)
    monkeypatch.setattr(gate.archive, "git", lambda *args: "blob")
    assert gate.audit_head(8, "b"*40) == "a"*40
    monkeypatch.setattr(gate.archive, "git", lambda *args: args[-1])
    with pytest.raises(ValueError, match="producer changed"):
        gate.audit_head(8, "b"*40)


def test_proposal_preserves_prior_pins_and_writes_only_exact_files(monkeypatch, tmp_path):
    entry = next(item for item in reviewed_chain()
                 if item["review"]["incoming"]["target_release_sequence"] == 1260)
    plan = entry["review"]
    evidence = json.loads((ROOT / "backend/service1/clientflow_successor_1260_review.stage.json").read_bytes())
    prior = tuple(pin for pin in REVIEW_PINS if pin[0] in
                  {"clientflow_successor_review.stage.json", "clientflow_successor_1259_review.stage.json"})
    monkeypatch.setattr(central, "REVIEW_PINS", prior)
    old = central.canonical_bytes(entry["predecessor"])
    old_sha = central.digest(old)
    monkeypatch.setattr(central, "REGISTRY_SHA256", old_sha)
    chain = "REVIEW_PINS = (\n" + "".join(f"    {pin!r},\n" for pin in prior) + ")\n\n\ndef pinned_document(name, sha):\n    pass\n"
    original = {central.REGISTRY: old, central.REGISTRY_MODULE:
                f'REGISTRY_SHA256 = "{old_sha}"\n'.encode(), central.CHAIN: chain.encode()}
    for path, raw in original.items():
        dest = tmp_path / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(raw)
    (tmp_path / central.MANIFEST).write_text("".join(
        f"{central.digest(raw)}  {path}\n" for path, raw in sorted(original.items())))
    changes = central.proposal_files(evidence, plan, root=tmp_path)
    assert set(changes) == {*original, central.MANIFEST,
        "backend/service1/clientflow_successor_1260_review.stage.json"}
    assert json.loads(changes[central.REGISTRY]) == plan["registry_draft"]
    assert json.loads(changes[central.REGISTRY])["active"]["enabled"] is False
    assert len(json.loads(changes[central.REGISTRY])["retained_release_ids"]) == 3
    assert all((tmp_path / path).read_bytes() == raw for path, raw in original.items())
    assert changes == central.proposal_files(evidence, plan, root=tmp_path)
    for pin in prior:
        assert repr(pin) in changes[central.CHAIN].decode()
    for path, raw in changes.items():
        if path != central.MANIFEST:
            assert f"{central.digest(raw)}  {path}\n".encode() in changes[central.MANIFEST]
    with pytest.raises(ValueError, match="authorize"):
        central.proposal_files(evidence, {**plan, "deployment_authorized": True}, root=tmp_path)


def test_workflow_separates_oidc_and_repository_write_authority():
    workflow = yaml.safe_load((ROOT / ".github/workflows/release-successor-review.yml").read_text())
    assert workflow["permissions"] == {}
    jobs = workflow["jobs"]
    assert jobs["review"]["permissions"] == {"contents": "read", "actions": "read", "id-token": "write"}
    assert jobs["proposal"]["permissions"] == {"contents": "write", "actions": "read", "pull-requests": "write"}
    assert jobs["proposal"]["needs"] == "review"
    source = (ROOT / "scripts/clientflow_central_successor_review.py").read_text()
    assert "git/matching-refs/heads/" in source
    assert 'api_write("pulls"' in source
    assert 'api_write("git/refs"' in source
    assert "merge" not in [step.get("name") for step in jobs["proposal"]["steps"]]


def test_canonical_evidence_origin_matches_backend_custom_domain():
    from urllib.parse import urlsplit

    # Historical blueprint is a domain reference, not a live topology export.
    config = yaml.safe_load((ROOT / "render.yaml").read_text())
    domains = [domain for service in config["services"]
               if service.get("name") == "planiq-display-v2-backend"
               for domain in service.get("domains", [])]
    endpoint_url = urlsplit(central.ENDPOINT)
    assert endpoint_url.scheme == "https"
    assert endpoint_url.netloc == "api.display.planiq.dk"
    assert endpoint_url.hostname in domains
    assert endpoint_url.path == "/api/clientflow/internal/successor-evidence"
    assert not endpoint_url.query and not endpoint_url.fragment


def test_observation_uses_canonical_origin_and_separates_http_failures(monkeypatch, capsys):
    from urllib.error import HTTPError

    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_URL", "https://issuer.example/token?api-version=2.0")
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "test-runner-secret")
    calls = []

    def read(request, *, timeout):
        calls.append(request)
        if len(calls) == 1:
            return {"value": "test-oidc-secret"}
        raise HTTPError(request.full_url, 401, "unauthorized", {}, None)

    monkeypatch.setattr(central, "read_json", read)
    with pytest.raises(HTTPError):
        central.fetch_observation()
    assert len(calls) == 2
    assert calls[1].full_url == central.ENDPOINT
    assert calls[1].get_method() == "POST"
    assert calls[1].get_header("Authorization") == "Bearer test-oidc-secret"
    output = capsys.readouterr().out
    assert "CENTRAL_REVIEW_OIDC_TOKEN=PASS" in output
    assert "CENTRAL_REVIEW_RENDER_HTTP_STATUS=401" in output
    assert "secret" not in output
    assert "CENTRAL_REVIEW_RENDER_OBSERVATION=PASS" not in output


def test_exact_existing_proposal_requires_parent_tree_and_commit_ref(monkeypatch):
    head, tree, sha = "a"*40, "b"*40, "c"*40
    branch = "clientflow/reviewed-successor-1267"
    ref = {"ref": "refs/heads/" + branch, "object": {"type": "commit", "sha": sha}}
    row = {"sha": sha, "tree": {"sha": tree}, "parents": [{"sha": head}]}
    monkeypatch.setattr(central.continuation, "api", lambda path: row)
    assert central.validate_existing_proposal(ref, branch, head, tree) == sha
    with pytest.raises(ValueError):
        central.validate_existing_proposal(ref, branch, head, "d"*40)
    row["parents"] = [{"sha": "d"*40}]
    with pytest.raises(ValueError):
        central.validate_existing_proposal(ref, branch, head, tree)


@pytest.mark.parametrize("outcome", ["created", "403", "422", "racing", "moved", "wrong_repo", "500"])
def test_publisher_recovers_missing_pr_without_ref_rewrite(monkeypatch, capsys, outcome):
    head, base_tree, tree, sha = "a"*40, "b"*40, "c"*40, "d"*40
    branch = "clientflow/reviewed-successor-1267"
    ref = {"ref": "refs/heads/" + branch, "object": {"type": "commit", "sha": sha}}
    pr = {"number": 123, "state": "open", "merged_at": None,
          "head": {"ref": branch, "sha": sha, "repo": {"full_name": central.continuation.REPO}},
          "base": {"ref": "main", "sha": head, "repo": {"full_name": central.continuation.REPO}}}
    present = []
    calls = []
    def api(path):
        if path.startswith("git/matching-refs/"):
            return [ref]
        if path == "git/commits/" + head:
            return {"sha": head, "tree": {"sha": base_tree}}
        if path == "git/commits/" + sha:
            return {"sha": sha, "tree": {"sha": tree}, "parents": [{"sha": head}]}
        if path.startswith("git/ref/heads/"):
            return ref
        if path.startswith("pulls?"):
            return present
        raise AssertionError(path)
    def write(path, data):
        calls.append(path)
        if path == "git/trees":
            return {"sha": tree}
        if path == "pulls":
            if outcome in {"403", "422", "500"}:
                raise central.ProposalWriteError(outcome)
            if outcome == "moved":
                ref["object"]["sha"] = "e"*40
                raise central.ProposalWriteError("403")
            present.append(pr)
            if outcome == "wrong_repo":
                pr["head"]["repo"]["full_name"] = "other/repo"
            if outcome == "racing":
                raise central.ProposalWriteError("403")
            return pr
        raise AssertionError("Unexpected ref or commit mutation")
    monkeypatch.setattr(central, "proposal_files", lambda evidence, plan: {"fixture": b"data"})
    monkeypatch.setattr(central, "validate_proposal_tree", lambda *args: None)
    monkeypatch.setattr(central.continuation, "api", api)
    monkeypatch.setattr(central.continuation, "main_head", lambda: head)
    monkeypatch.setattr(central, "api_write", write)
    plan = {"incoming": {"target_release_sequence": 1267}}
    if outcome not in {"created", "racing"}:
        with pytest.raises(ValueError):
            central.publish({}, plan, head)
        assert calls == ["git/trees", "pulls"]
        output = capsys.readouterr().out
        assert ("SUCCESSOR_REGISTRY_PR=REQUIRED" in output) == (outcome in {"403", "422"})
        assert "SUCCESSOR_REGISTRY_PR=123" not in output
        if outcome == "403":
            assert branch in output and sha in output and head in output
            present.append(pr)
            calls.clear()
            central.publish({}, plan, head)
            assert calls == ["git/trees"]
            assert "SUCCESSOR_REGISTRY_PR=123" in capsys.readouterr().out
        return
    central.publish({}, plan, head)
    assert calls == ["git/trees", "pulls"]
    calls.clear()
    central.publish({}, plan, head)
    assert calls == ["git/trees"]
    assert capsys.readouterr().out.count("SUCCESSOR_REGISTRY_PR=123") == 2
    pr["state"] = "closed"
    with pytest.raises(ValueError):
        central.publish({}, plan, head)


def test_github_write_failure_logs_only_safe_status(monkeypatch, capsys):
    from types import SimpleNamespace
    monkeypatch.setattr(central.subprocess, "run", lambda *a, **k:
        SimpleNamespace(returncode=1, stderr="private-response (HTTP 403)", stdout="private-body"))
    with pytest.raises(ValueError):
        central.api_write("pulls", {})
    output = capsys.readouterr().out
    assert "CENTRAL_REVIEW_GITHUB_HTTP_STATUS=403" in output
    assert "private" not in output
