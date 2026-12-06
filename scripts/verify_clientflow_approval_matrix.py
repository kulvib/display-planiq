#!/usr/bin/env python3
"""Read-only approval prerequisite: exact successful historical preparation matrix.

The matrix is isolated preparation/recovery evidence, not physical qualification.
Never execute candidate or archived code in the credential-bearing lookup step.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import urllib.parse
import urllib.request

SHA = re.compile(r"[0-9a-f]{40}\Z")
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
REPOSITORY = "kulvib/display-planiq"
WORKFLOW = ".github/workflows/release-candidate-compatibility.yml"
PRODUCER = "scripts/verify_clientflow_direct_candidate.py"
REGISTRY = "backend/service1/clientflow_managed_release_registry.json"
POLICY = "backend/service1/clientflow_release_security_policy.json"
TRUE_REPORT = ("all_preparation_passed", "all_staging_passed",
               "all_isolated_activation_recovery_passed",
               "host_health_is_simulated", "test_envelope_destroyed")
FALSE_REPORT = ("complete_support_scope_certified", "direct_forward_certified",
                "approval_authorized", "deployment_authorized", "promotion_authorized")
TRUE_PAIR = ("historical_runtime_prepared", "historical_format_verified", "unsigned_install_denied",
             "staging_transaction_verified", "idempotency_verified", "unsigned_stage_denied",
             "wrong_hash_denied", "predecessor_preserved", "high_water_verified",
             "isolated_activation_transaction_verified", "isolated_automatic_recovery_verified",
             "wrong_activation_authority_denied", "simulated_health_boundary_order_verified",
             "identity_fixture_preserved", "historical_failure_journal_verified")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True,
                          capture_output=True, text=True, timeout=30).stdout.strip()


def api(path):
    request = urllib.request.Request(
        "https://api.github.com/repos/" + REPOSITORY + "/" + path,
        headers={"Accept": "application/vnd.github+json",
                 "Authorization": "Bearer " + os.environ["GITHUB_TOKEN"],
                 "X-GitHub-Api-Version": "2022-11-28"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def resolve(source, repo, *, get=api):
    require(SHA.fullmatch(source) is not None, "Invalid source commit")
    name = "clientflow-candidate-preparation-" + source
    result = get("actions/artifacts?" + urllib.parse.urlencode({"name": name, "per_page": 100}))
    artifacts = result["artifacts"]
    require(type(result["total_count"]) is int and result["total_count"] == len(artifacts) <= 100,
            "Incomplete matrix artifact inventory")
    candidates = []
    for artifact in artifacts:
        if artifact.get("name") != name or artifact.get("expired") is not False:
            continue
        run_id = (artifact.get("workflow_run") or {}).get("id")
        require(type(run_id) is int and run_id > 0 and type(artifact.get("id")) is int
                and artifact["id"] > 0, "Invalid matrix artifact identity")
        run = get("actions/runs/" + str(run_id))
        if (run.get("id") != run_id or run.get("path") != WORKFLOW
                or run.get("head_branch") != "main"
                or run.get("event") not in {"workflow_run", "workflow_dispatch"}
                or run.get("status") != "completed" or run.get("conclusion") != "success"
                or (run.get("head_repository") or {}).get("full_name") != REPOSITORY):
            continue
        audit = run.get("head_sha")
        require(isinstance(audit, str) and SHA.fullmatch(audit), "Invalid matrix audit commit")
        candidates.append((run_id, artifact["id"], audit))
    require(bool(candidates), "No successful canonical matrix artifact")
    run_id, artifact_id, audit = max(candidates)
    require(sum(row[0] == run_id for row in candidates) == 1, "Ambiguous matrix artifact")
    git(repo, "merge-base", "--is-ancestor", source, audit)
    git(repo, "merge-base", "--is-ancestor", audit, "HEAD")
    # Reject an older producer whose workflow or executable matrix contract
    # differs from the trusted approval source. Re-run the reviewed matrix.
    for path in (WORKFLOW, PRODUCER):
        require(git(repo, "rev-parse", audit + ":" + path) == git(repo, "rev-parse", "HEAD:" + path),
                "Matrix producer changed; repeat reviewed compatibility matrix")
    return {"matrix_run_id": run_id, "matrix_artifact_id": artifact_id,
            "matrix_audit_commit": audit}


def expected_scope(repo):
    registry = json.loads((repo / REGISTRY).read_bytes())
    archived = set(registry["archived_qualification_ids"])
    rows = {}
    for entry in registry["releases"]:
        snapshot = entry["snapshot"]
        rid = snapshot["target_release_id"]
        if rid in archived:
            continue
        require(rid not in rows and entry["release"]["status"] == "supported"
                and DIGEST.fullmatch(snapshot["bundle_sha256"])
                and SHA.fullmatch(snapshot["source_commit"]), "Invalid reviewed source inventory")
        rows[rid] = snapshot
    require(bool(rows), "Empty reviewed source scope")
    return rows


def verify(report, *, repo, source, candidate, build_run_id, audit):
    require(SHA.fullmatch(source) and DIGEST.fullmatch(candidate) and SHA.fullmatch(audit)
            and type(build_run_id) is int and build_run_id > 0, "Invalid matrix expectation")
    version = (repo / "client/VERSION").read_text(encoding="ascii").strip()
    seq = json.loads((repo / "client/release/release-input.json").read_bytes())["release_sequence"]
    require(type(seq) is int and seq > 0 and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version),
            "Invalid candidate identity")
    rid = f"clientflow-{version}-seq-{seq}"
    require(type(report.get("schema_version")) is int and report["schema_version"] == 1
            and report.get("kind") == "exact_archive_candidate_preparation"
            and report.get("candidate_source_commit") == source
            and report.get("candidate_release_id") == rid
            and report.get("candidate_sha256") == candidate
            and type(report.get("canonical_build_run_id")) is int
            and report["canonical_build_run_id"] == build_run_id
            and report.get("audit_source_commit") == audit
            and report.get("security_policy_sha256") == hashlib.sha256((repo / POLICY).read_bytes()).hexdigest()
            and all(report.get(k) is True for k in TRUE_REPORT)
            and all(report.get(k) is False for k in FALSE_REPORT),
            "Matrix identity, outcome or scope boundary differs")
    rows = expected_scope(repo)
    pairs = report.get("pairs")
    require(isinstance(pairs, list) and len(pairs) == len(rows), "Incomplete preparation matrix")
    seen = set()
    envelopes = set()
    for pair in pairs:
        sid = pair.get("source_release_id")
        require(sid in rows and sid not in seen, "Unexpected or duplicated source pair")
        snapshot = rows[sid]
        envelope = pair.get("test_bundle_sha256")
        require(pair.get("source_bundle_sha256") == snapshot["bundle_sha256"]
                and pair.get("source_commit") == snapshot["source_commit"]
                and pair.get("candidate_id") == rid and pair.get("candidate_sha256") == candidate
                and pair.get("status") == "PASS"
                and isinstance(envelope, str) and DIGEST.fullmatch(envelope)
                and all(pair.get(k) is True for k in TRUE_PAIR)
                and pair.get("activation_verified") is False
                and pair.get("direct_forward_certified") is False, "Preparation pair denied")
        seen.add(sid)
        envelopes.add(envelope)
    require(seen == set(rows) and len(envelopes) == 1, "Matrix scope or test envelope differs")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("resolve", "verify"))
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--source", required=True)
    parser.add_argument("--candidate")
    parser.add_argument("--build-run-id", type=int)
    parser.add_argument("--audit")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    require(os.environ.get("GITHUB_REPOSITORY") == REPOSITORY, "Unexpected repository")
    if args.mode == "resolve":
        result = resolve(args.source, args.repo)
    else:
        require(git(args.repo, "rev-parse", "HEAD") == args.source, "Candidate checkout differs")
        raw = args.report.read_bytes()
        require(0 < len(raw) <= 1024 * 1024, "Invalid matrix report size")
        verify(json.loads(raw), repo=args.repo, source=args.source, candidate=args.candidate,
               build_run_id=args.build_run_id, audit=args.audit)
        result = {"matrix_report_sha256": hashlib.sha256(raw).hexdigest()}
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as handle:
        for key, value in result.items():
            handle.write(f"{key}={value}\n")
    print("APPROVAL_MATRIX_" + args.mode.upper() + "=PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
