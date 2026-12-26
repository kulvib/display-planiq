#!/usr/bin/env python3
"""Central GitHub review and exact append-only PR proposal; never merge/deploy."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "backend"), str(ROOT / "scripts")]

from scripts import review_clientflow_general_successor as gate
from scripts import clientflow_automatic_release_continuation as continuation
from service1.clientflow_fleet_review_chain import REVIEW_PINS
from service1.clientflow_managed_release_registry import REGISTRY_SHA256

AUDIENCE = "planiq-display-successor-review"
ENDPOINT = "https://api.display.planiq.dk/api/clientflow/internal/successor-evidence"
EVIDENCE = "successor-evidence.json"
REGISTRY = gate.general.REGISTRY
REGISTRY_MODULE = "backend/service1/clientflow_managed_release_registry.py"
CHAIN = "backend/service1/clientflow_fleet_review_chain.py"
MANIFEST = "SHA256SUMS.txt"
MAX_JSON = 2_000_000


def require(ok, message):
    if not ok:
        raise ValueError(message)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def read_json(request, *, timeout):
    with build_opener(NoRedirect()).open(request, timeout=timeout) as response:
        require(response.status == 200 and response.headers.get_content_type() == "application/json",
                "Unexpected evidence response")
        raw = response.read(MAX_JSON + 1)
    require(0 < len(raw) <= MAX_JSON, "Evidence response exceeds bound")
    value = json.loads(raw)
    require(isinstance(value, dict), "Invalid evidence response")
    return value


def fetch_observation():
    # The only variable URL is supplied by the trusted GitHub runner itself.
    # No redirect may forward either short-lived bearer credential.
    url = urlsplit(os.environ["ACTIONS_ID_TOKEN_REQUEST_URL"])
    require(url.scheme == "https" and url.hostname and not url.username
            and not url.password and not url.fragment, "Invalid runner token URL")
    query = parse_qsl(url.query, keep_blank_values=True)
    require(not any(k == "audience" for k, _ in query), "Unexpected runner audience")
    request_url = urlunsplit(url._replace(query=urlencode(query + [("audience", AUDIENCE)])))
    runner_token = os.environ["ACTIONS_ID_TOKEN_REQUEST_TOKEN"]
    require(bool(runner_token), "Missing runner credential")
    try:
        token = read_json(Request(request_url, headers={"Authorization": "Bearer " + runner_token,
                                                        "Accept": "application/json"}), timeout=15)["value"]
    except HTTPError as exc:
        print("CENTRAL_REVIEW_OIDC_HTTP_STATUS=" + str(exc.code), flush=True)
        raise
    require(isinstance(token, str) and 0 < len(token) <= 16384, "Invalid OIDC response")
    print("CENTRAL_REVIEW_OIDC_TOKEN=PASS", flush=True)
    try:
        result = read_json(Request(ENDPOINT, data=b"", method="POST",
                                   headers={"Authorization": "Bearer " + token,
                                            "Accept": "application/json"}), timeout=120)
    except HTTPError as exc:
        print("CENTRAL_REVIEW_RENDER_HTTP_STATUS=" + str(exc.code), flush=True)
        raise
    print("CENTRAL_REVIEW_RENDER_OBSERVATION=PASS", flush=True)
    return result


def exact_main():
    head = os.environ["GITHUB_SHA"]
    require(os.environ["GITHUB_REPOSITORY"] == continuation.REPO
            and os.environ["GITHUB_REF"] == "refs/heads/main"
            and continuation.SHA.fullmatch(head)
            and continuation.command("git", "rev-parse", "HEAD").strip() == head
            and continuation.main_head() == head
            and not continuation.command("git", "status", "--porcelain=v1", "--untracked-files=all").strip(),
            "Exact clean current main required")
    return head


def canonical_bytes(doc):
    return (json.dumps(doc, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def replace_once(text, old, new):
    require(text.count(old) == 1, "Exact source anchor differs")
    return text.replace(old, new)


def proposal_files(evidence, plan, *, root=ROOT):
    target = plan["incoming"]
    sequence = target["target_release_sequence"]
    require(type(sequence) is int and sequence > 0 and plan["projected_retention_only"] is True
            and plan["fresh_live_execution_observation"] is False
            and all(plan[k] is False for k in ("rotation_authorized", "deployment_authorized",
                                               "deletion_authorized", "direct_forward_certified")),
            "Proposal cannot authorize execution")
    name = f"clientflow_successor_{sequence}_review.stage.json"
    evidence_path = "backend/service1/" + name
    require(not (root / evidence_path).exists() and not (root / evidence_path).is_symlink()
            and name not in {pin[0] for pin in REVIEW_PINS}, "Review already registered")
    evidence_raw = canonical_bytes(evidence)
    require(0 < len(evidence_raw) <= MAX_JSON, "Review exceeds evidence bound")
    current = (root / REGISTRY).read_bytes()
    require(digest(current) == REGISTRY_SHA256, "Existing registry pin differs")
    new_registry = canonical_bytes(plan["registry_draft"])
    registry_code = replace_once((root / REGISTRY_MODULE).read_text(),
        f'REGISTRY_SHA256 = "{REGISTRY_SHA256}"',
        f'REGISTRY_SHA256 = "{digest(new_registry)}"')
    stamp = datetime.fromisoformat(evidence["preflight"]["observed_at"])
    require(stamp.tzinfo is not None, "Observation timestamp lacks timezone")
    utc = stamp.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    anchor = ")\n\n\ndef pinned_document"
    addition = f'    ("{name}",\n     "{digest(evidence_raw)}",\n     "{utc}"),\n'
    chain = replace_once((root / CHAIN).read_text(), anchor, addition + anchor)
    changes = {evidence_path: evidence_raw, REGISTRY: new_registry,
               REGISTRY_MODULE: registry_code.encode(), CHAIN: chain.encode()}
    entries = {}
    for line in (root / MANIFEST).read_text().splitlines():
        sha, sep, path = line.partition("  ")
        require(sep and continuation.DIGEST.fullmatch(sha) and path not in entries, "Invalid source manifest")
        entries[path] = sha
    for path, raw in changes.items():
        if path == evidence_path:
            require(path not in entries, "Review already pinned")
        else:
            require(entries.get(path) == digest((root / path).read_bytes()), "Existing source digest differs")
        entries[path] = digest(raw)
    changes[MANIFEST] = "".join(f"{sha}  {path}\n" for path, sha in sorted(entries.items())).encode()
    return changes


def revalidate(evidence, audit_id, head):
    obs = dict(evidence["preflight"])
    obs.pop("required_staging_bytes", None)
    obs.pop("reserve_bytes", None)
    gate.require_deployed_producers(obs["deployed_source"], head)
    reviewed, plan = gate.resolve_evidence(audit_id, obs, now=datetime.now(timezone.utc))
    require(canonical_bytes(reviewed) == canonical_bytes(evidence), "Canonical evidence changed")
    gate.validate_preflight(obs, registry=gate.general.document(ROOT, REGISTRY),
                            policy=gate.general.document(ROOT, gate.general.POLICY),
                            now=datetime.now(timezone.utc))
    return plan


class ProposalWriteError(ValueError):
    def __init__(self, status):
        super().__init__("GitHub proposal write failed")
        self.status = status


def api_write(path, data):
    result = subprocess.run(["gh", "api", "--method", "POST",
                             f"repos/{continuation.REPO}/{path}", "--input", "-"],
                            input=json.dumps(data), text=True, capture_output=True,
                            timeout=90, cwd=ROOT, check=False)
    if result.returncode != 0:
        # Only a bounded HTTP status may leave gh stderr; never its body.
        statuses = set(re.findall(r"\(HTTP ([1-5][0-9]{2})\)", result.stderr or ""))
        status = next(iter(statuses)) if len(statuses) == 1 else "unknown"
        print("CENTRAL_REVIEW_GITHUB_HTTP_STATUS=" + status, flush=True)
        raise ProposalWriteError(status)
    return json.loads(result.stdout)


def validate_proposal_tree(changes, plan, head):
    # Replay the new pin and registry using a separate clean process and
    # disposable local worktree. No live database, client or remote write.
    with tempfile.TemporaryDirectory(prefix="cf-successor-") as directory:
        tree = Path(directory) / "tree"
        continuation.command("git", "worktree", "add", "--detach", str(tree), head)
        try:
            for path, raw in changes.items():
                target = tree / path
                require(not target.is_symlink() and target.parent.is_dir(), "Unsafe proposal path")
                target.write_bytes(raw)
            check = (
                "from service1.clientflow_managed_release_registry import load_registry, "
                "validate_closed_managed_catalog; "
                "from service1.clientflow_fleet_review_chain import reviewed_chain; "
                "from service1.clientflow_rotation_planning import fingerprint; "
                "from pathlib import Path; import json, sys; "
                "registry=load_registry(); "
                "assert registry == reviewed_chain()[-1]['review']['registry_draft']; "
                "assert fingerprint(registry) == sys.argv[1]; "
                "assert registry['active']['enabled'] is False; "
                "assert len(registry['retained_release_ids']) == 3; "
                "validate_closed_managed_catalog(registry, "
                "json.loads(Path('backend/service1/clientflow_release_catalog.json').read_bytes()))"
            )
            result = subprocess.run([sys.executable, "-B", "-c", check, plan["draft_registry_fingerprint"]],
                                    cwd=tree, env={"PATH": os.environ.get("PATH", ""),
                                                   "PYTHONPATH": str(tree / "backend"),
                                                   "PYTHONDONTWRITEBYTECODE": "1"},
                                    capture_output=True, timeout=90, check=False)
            require(result.returncode == 0, "Generated registry chain replay failed")
        finally:
            continuation.command("git", "worktree", "remove", "--force", str(tree))


def proposal_stage(stage):
    print("CENTRAL_REVIEW_STAGE=" + stage, flush=True)


def validate_existing_proposal(ref, branch, head, proposed_tree):
    require(ref.get("ref") == "refs/heads/" + branch
            and ref.get("object", {}).get("type") == "commit",
            "Existing proposal is not an exact commit ref")
    sha = ref.get("object", {}).get("sha")
    require(isinstance(sha, str) and continuation.SHA.fullmatch(sha),
            "Existing proposal commit is invalid")
    commit = continuation.api("git/commits/" + sha)
    require(commit.get("sha") == sha
            and commit.get("tree", {}).get("sha") == proposed_tree
            and [parent.get("sha") for parent in commit.get("parents", [])] == [head],
            "Existing proposal is not the exact reviewed immutable tree")
    return sha


def find_existing_pr(branch, proposed_commit, head):
    owner = continuation.REPO.split("/")[0]
    query = urlencode({"state": "all", "head": owner + ":" + branch,
                       "base": "main", "per_page": 100})
    rows = continuation.api("pulls?" + query)
    require(isinstance(rows, list) and len(rows) <= 1,
            "Ambiguous proposal PR inventory")
    if not rows:
        return None
    pr = rows[0]
    require(pr.get("state") == "open" and pr.get("merged_at") is None
            and pr.get("head", {}).get("ref") == branch
            and pr.get("head", {}).get("sha") == proposed_commit
            and (pr.get("head", {}).get("repo") or {}).get("full_name") == continuation.REPO
            and pr.get("base", {}).get("ref") == "main"
            and pr.get("base", {}).get("sha") == head
            and (pr.get("base", {}).get("repo") or {}).get("full_name") == continuation.REPO
            and type(pr.get("number")) is int and pr["number"] > 0,
            "Existing PR is not the exact open reviewed proposal")
    return pr


def publish(evidence, plan, head):
    proposal_stage("proposal_compile")
    changes = proposal_files(evidence, plan)
    validate_proposal_tree(changes, plan, head)
    sequence = plan["incoming"]["target_release_sequence"]
    branch = f"clientflow/reviewed-successor-{sequence}"
    # Reuse only an exact parent/tree match after full fresh evidence
    # revalidation. Never overwrite, force-push, merge or delete.
    proposal_stage("proposal_ref_lookup")
    refs = continuation.api(f"git/matching-refs/heads/{branch}")
    require(isinstance(refs, list), "Unexpected branch inventory")
    existing = [row for row in refs if row.get("ref") == "refs/heads/" + branch]
    require(len(existing) <= 1, "Ambiguous successor proposal ref")
    commit = continuation.api("git/commits/" + head)
    tree = commit.get("tree", {}).get("sha")
    require(commit.get("sha") == head and isinstance(tree, str)
            and continuation.SHA.fullmatch(tree), "Exact base tree unavailable")
    require(continuation.main_head() == head, "Main advanced before proposal")
    proposal_stage("proposal_tree")
    proposed_tree = api_write("git/trees", {"base_tree": tree, "tree": [
        {"path": path, "mode": "100644", "type": "blob", "content": raw.decode("utf-8")}
        for path, raw in sorted(changes.items())]})["sha"]
    require(continuation.SHA.fullmatch(proposed_tree), "Invalid proposed tree")
    if existing:
        proposal_stage("proposal_existing_ref")
        proposed_commit = validate_existing_proposal(existing[0], branch, head, proposed_tree)
    else:
        proposal_stage("proposal_commit")
        proposed_commit = api_write("git/commits", {"message": f"Review closed ClientFlow successor {sequence}",
            "tree": proposed_tree, "parents": [head]})["sha"]
        require(continuation.SHA.fullmatch(proposed_commit), "Invalid proposed commit")
        require(continuation.main_head() == head, "Main advanced before branch creation")
        proposal_stage("proposal_ref_create")
        created = api_write("git/refs", {"ref": "refs/heads/" + branch, "sha": proposed_commit})
        require(created.get("ref") == "refs/heads/" + branch
                and created.get("object", {}).get("sha") == proposed_commit, "Proposal ref differs")
    require(continuation.main_head() == head, "Main advanced before PR creation")
    proposal_stage("proposal_ref_revalidate")
    current = continuation.api("git/ref/heads/" + branch)
    require(validate_existing_proposal(current, branch, head, proposed_tree) == proposed_commit,
            "Proposal ref changed before PR creation")
    proposal_stage("proposal_pr_lookup")
    pr = find_existing_pr(branch, proposed_commit, head)
    if pr is None:
        require(continuation.main_head() == head, "Main advanced before PR creation")
        proposal_stage("proposal_pr_create")
        request = {"title": f"Review closed ClientFlow successor {sequence}",
                   "head": branch, "base": "main", "draft": False,
                   "body": "Generated from canonical archive evidence and a fresh authenticated Render observation. "
                           "Closed registry only. No deployment or promotion authority. "
                           "Require green CI and human review before merge. No automatic merge."}
        try:
            created_pr = api_write("pulls", request)
        except ProposalWriteError as exc:
            if exc.status not in {"403", "422"}:
                raise
            # A competing actor may have opened the exact PR. Do not retry
            # POST, change credentials, widen permissions or rewrite the ref.
            proposal_stage("proposal_pr_recheck")
            require(continuation.main_head() == head, "Main advanced during PR creation")
            current = continuation.api("git/ref/heads/" + branch)
            require(current.get("object", {}).get("sha") == proposed_commit
                    and validate_existing_proposal(current, branch, head, proposed_tree) == proposed_commit,
                    "Proposal changed during PR creation")
            pr = find_existing_pr(branch, proposed_commit, head)
            if pr is None:
                print("SUCCESSOR_REGISTRY_PR=REQUIRED", flush=True)
                print(f"::error::Open the verified branch {branch} at {proposed_commit} "
                      f"against main at {head} after checking for an existing PR. "
                      "Do not replace the commit or merge without green CI.", flush=True)
                raise
        else:
            pr = find_existing_pr(branch, proposed_commit, head)
            require(pr is not None and type(created_pr.get("number")) is int
                    and pr["number"] == created_pr["number"], "Created PR binding differs")
    proposal_stage("proposal_pr_binding")
    require(continuation.main_head() == head, "Main advanced after proposal")
    print("SUCCESSOR_REGISTRY_PR=" + str(pr["number"]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["review", "publish"])
    parser.add_argument("--archive-audit-run-id", type=int, required=True)
    parser.add_argument("--directory", type=Path, required=True)
    args = parser.parse_args()
    require(args.archive_audit_run_id > 0, "Invalid audit run")
    head = exact_main()
    continuation.command(sys.executable, "scripts/verify_github_ci_run.py", "--repository",
                         continuation.REPO, "--sha", head, "--workflow", "ci.yml", "--head-branch", "main")
    if args.mode == "review":
        print("CENTRAL_REVIEW_STAGE=render_observation", flush=True)
        obs = fetch_observation()
        gate.require_deployed_producers(obs["deployed_source"], head)
        evidence, plan = gate.resolve_evidence(args.archive_audit_run_id, obs, now=datetime.now(timezone.utc))
        gate.validate_preflight(obs, registry=gate.general.document(ROOT, REGISTRY),
                                policy=gate.general.document(ROOT, gate.general.POLICY),
                                now=datetime.now(timezone.utc))
        proposal_files(evidence, plan)
        args.directory.mkdir(mode=0o700, parents=False, exist_ok=False)
        (args.directory / EVIDENCE).write_bytes(canonical_bytes(evidence))
        print("CENTRAL_SUCCESSOR_REVIEW=PASS_NOT_AUTHORIZED")
    else:
        print("CENTRAL_REVIEW_STAGE=revalidate_before_pr", flush=True)
        evidence = gate.general.document(args.directory, EVIDENCE)
        plan = revalidate(evidence, args.archive_audit_run_id, head)
        publish(evidence, plan, head)
        print("CENTRAL_SUCCESSOR_PROPOSAL=PASS_NOT_MERGED")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        # Never log OIDC token, network response body, or raw exception.
        print("CENTRAL_SUCCESSOR_REVIEW=BLOCKED:" + type(exc).__name__, file=sys.stderr)
        raise SystemExit(1) from None
