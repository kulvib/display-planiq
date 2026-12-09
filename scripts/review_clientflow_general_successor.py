#!/usr/bin/env python3
"""Compile a closed review from canonical GitHub evidence and live observation.

No registry write, Render mutation, Git push, or rollout authority.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "backend"), str(ROOT / "client/release/lib"), str(ROOT / "scripts")]

from scripts import clientflow_general_candidate_contract as general
from scripts import clientflow_automatic_release_continuation as continuation
from scripts import verify_clientflow_general_approved_archive as archive
from scripts import clientflow_general_successor_preflight as preflight
from scripts.review_clientflow_successor import compile_review
from service1.clientflow_rotation_planning import fingerprint
from service1.clientflow_rotation_transaction import RESERVE

AUDIT_WORKFLOW = "release-general-archive-audit.yml"
AUDIT_JOB = "Independently verify exact approved archive and retained predecessors"
# An older successful audit may be consumed only with identical reviewed
# producer and archive verification inputs. Never substitute the main SHA
# for its actual execution identity.
AUDIT_PRODUCERS = (
    ".github/workflows/release-general-archive-audit.yml",
    ".github/workflows/release-archive-approved.yml",
    "scripts/verify_clientflow_general_approved_archive.py",
    "scripts/clientflow_automatic_release_continuation.py",
    "scripts/verify_clientflow_1257_archive.py",
    "scripts/verify_clientflow_1259_archive.py",
    "scripts/verify_clientflow_github_archive_metadata.py",
    "scripts/verify_clientflow_managed_archive.py",
    "scripts/verify_clientflow_approved_release_asset.py",
)

PREFLIGHT_PRODUCERS = (
    "backend/service1/routers/clientflow_successor_evidence.py",
    "scripts/clientflow_general_successor_preflight.py",
    "backend/service1/clientflow_rotation_inventory.py",
    "backend/service1/clientflow_managed_rollout.py",
    "backend/service1/clientflow_machine_install.py",
    "scripts/audit_clientflow_managed_retention.py",
    "scripts/audit_clientflow_release_retention.py",
    "scripts/publish_clientflow_release.py",
    "backend/service1/clientflow_release_security_policy.py",
    "backend/service1/clientflow_release_artifacts.py",
    "backend/service1/clientflow_fleet_review_chain.py",
    "backend/service1/clientflow_fleet_successor_planning.py",
    "backend/service1/clientflow_managed_release_registry.py",
    "scripts/clientflow_general_candidate_contract.py",
    "scripts/review_clientflow_successor.py",
)


def deployed_has_endpoint(deployed):
    import subprocess
    result = subprocess.run(["git", "cat-file", "-e", deployed + ":" + PREFLIGHT_PRODUCERS[0]],
                            cwd=ROOT, capture_output=True, timeout=15, check=False)
    return result.returncode == 0


def audit_head(run_id, head):
    run = continuation.api(f"actions/runs/{run_id}")
    audit = run.get("head_sha")
    require(isinstance(audit, str) and continuation.SHA.fullmatch(audit),
            "Invalid audit source")
    continuation.require_run(run, run_id=run_id, workflow=AUDIT_WORKFLOW, sha=audit,
        events={"workflow_run", "workflow_dispatch"})
    archive.git("merge-base", "--is-ancestor", audit, head)
    for path in AUDIT_PRODUCERS:
        require(archive.git("rev-parse", audit + ":" + path)
                == archive.git("rev-parse", head + ":" + path),
                "Archive audit producer changed; repeat reviewed audit")
    return audit


def require(ok, message):
    if not ok:
        raise ValueError(message)


def successful_job(run_id, name):
    payload = continuation.api(f"actions/runs/{run_id}/jobs?per_page=100")
    jobs = payload["jobs"]
    require(type(payload["total_count"]) is int and payload["total_count"] == len(jobs) == 1,
            "Incomplete canonical job inventory")
    job = jobs[0]
    require(job.get("name") == name and type(job.get("id")) is int and job["id"] > 0
            and type(job.get("run_id")) is int and job["run_id"] == run_id
            and job.get("status") == "completed" and job.get("conclusion") == "success",
            "Canonical proof job did not succeed")
    return job["id"]


def validate_preflight(obs, *, registry, policy, now):
    require(set(obs) == {"observed_at", "deployed_source", "registry_fingerprint", "control",
                        "database", "verified_render", "available_bytes", "security_policy",
                        "survey", "local_inventory", *preflight.FLAGS},
            "Unexpected observation schema")
    observed = datetime.fromisoformat(obs["observed_at"])
    require(observed.tzinfo is not None and now.tzinfo is not None
            and now - timedelta(minutes=10) <= observed <= now + timedelta(seconds=30),
            "Predecessor observation stale or future dated")
    require(continuation.SHA.fullmatch(obs["deployed_source"])
            and obs["registry_fingerprint"] == fingerprint(registry)
            and general.canonical(obs["security_policy"]) == general.canonical(policy)
            and all(obs[key] is False for key in preflight.FLAGS),
            "Predecessor observation binding differs")
    require(type(obs["available_bytes"]) is int and obs["available_bytes"] >= 0,
            "Invalid observed store capacity")


def resolve_evidence(archive_audit_run_id, observation, *, now):
    sha = archive.git("rev-parse", "HEAD")
    require(continuation.SHA.fullmatch(sha) and continuation.main_head() == sha,
            "Exact current main checkout required")
    require(not archive.git("status", "--porcelain=v1", "--untracked-files=no"), "Dirty reviewed source")
    registry, _, refs = general.general_candidate(ROOT)
    validate_preflight(observation, registry=registry, policy=general.document(ROOT, general.POLICY), now=now)
    deployed = observation["deployed_source"]
    archive.git("merge-base", "--is-ancestor", deployed, sha)
    archive.git("diff", "--quiet", deployed, sha, "--", general.REGISTRY, general.CATALOG, general.POLICY)
    # Central OIDC observations may come from an unchanged deployed
    # predecessor, not necessarily the latest client-only source commit.
    # Compare every directly involved observation producer. The legacy
    # offline CLI retains its historical observation compatibility.
    if observation.get("deployed_source") != sha and deployed_has_endpoint(deployed):
        for path in PREFLIGHT_PRODUCERS:
            require(archive.git("rev-parse", deployed + ":" + path)
                    == archive.git("rev-parse", sha + ":" + path),
                    "Deployed observation producer differs; deploy reviewed source")

    audit = audit_head(archive_audit_run_id, sha)
    archive_job = successful_job(archive_audit_run_id, AUDIT_JOB)
    report, report_digest, report_artifact_id = continuation.metadata(
        archive_audit_run_id, "clientflow-general-approved-archive-" + audit,
        "GENERAL_APPROVED_ARCHIVE_EVIDENCE.json")
    source = report.get("reviewed_source")
    require(report.get("mode") == "general_approved_independent_archive_and_reconstruction"
            and isinstance(source, str) and continuation.SHA.fullmatch(source)
            and report.get("audit_source") == report.get("archive_workflow_sha") == audit
            and report.get("registry_fingerprint") == fingerprint(registry)
            and report.get("independent_github_bytes_observed") is True
            and report.get("long_path_reconstruction_verified") is True
            and all(report.get(key) is False for key in archive.AUTHORITY), "Archive scope differs")
    continuation.require_candidate_continuity(ROOT, source, sha)
    archive.git("merge-base", "--is-ancestor", source, audit)
    archive_id = report["archive_run_id"]
    archive_run = continuation.api(f"actions/runs/{archive_id}")
    continuation.require_run(archive_run,
        run_id=archive_id, workflow=continuation.ARCHIVE, sha=audit, events={"workflow_dispatch"})
    require(archive_run.get("display_title") == "ClientFlow archive " + source,
            "Archive source differs")
    approval_id = archive.successful_approval(source)
    approval_sha = archive.approval_dispatch(approval_id, source, sha)
    require(report["approval_run_id"] == approval_id
            and report["approval_workflow_sha"] == approval_sha, "Approval run differs")
    record, digest, artifact_id = continuation.metadata(
        approval_id, "clientflow-approved-metadata-" + source, "APPROVAL.json")
    require(report["approval_metadata_sha256"] == digest
            and report["approval_artifact_id"] == artifact_id, "Approval metadata changed")
    version, inputs = general.identity(ROOT)
    seq = inputs["release_sequence"]
    rid = f"clientflow-{version}-seq-{seq}"
    matrix_id = report["matrix_run_id"]
    proof = continuation.matrix_proof(source, rid, version, matrix_id)
    matrix_job = successful_job(matrix_id, "verify")
    matrix_report, matrix_digest, matrix_artifact_id = continuation.metadata(
        matrix_id, "clientflow-candidate-preparation-" + source, "CANDIDATE_PREPARATION_MATRIX.json")
    require(report["matrix_binding"] == proof["matrix"]
            and report["build_run_id"] == proof["build_id"]
            and matrix_digest == proof["matrix"]["report_sha256"]
            and matrix_artifact_id == proof["matrix"]["artifact_id"]
            and general.canonical(report["matrix_pairs"]) == general.canonical(matrix_report["pairs"]),
            "Original matrix differs")
    target = archive.target_row(record, proof, sha=source, approval_id=approval_id, version=version, sequence=seq)
    incoming = [row for row in report["verified"] if row["snapshot"]["target_release_id"] == rid]
    require(len(incoming) == 1 and incoming[0]["snapshot"] == target["snapshot"]
            and report["candidate_approval"] == target["approval"], "Incoming archive differs")
    obs = {**observation, "required_staging_bytes": target["snapshot"]["bundle_size"] + RESERVE,
           "reserve_bytes": RESERVE}
    evidence = {"schema_version": 1, "repository": continuation.REPO,
        "archive_run_id": archive_audit_run_id, "archive_job_id": archive_job,
        "archive_run_head": audit, "archive_artifact_id": report_artifact_id,
        "archive_report_sha256": report_digest, "matrix_run_id": matrix_id,
        "matrix_job_id": matrix_job, "matrix_run_head": proof["matrix"]["audit_commit"], "archive_report": report,
        "matrix_pairs": matrix_report["pairs"], "candidate_approval": target["approval"],
        "preflight": obs, "live_execution_authorized": False}
    plan = compile_review(evidence=evidence, registry=registry,
                          archive_reference={"verified": list(refs.values())},
                          catalog=general.document(ROOT, general.CATALOG))
    require(plan["projected_retention_only"] is True
            and plan["fresh_live_execution_observation"] is False
            and plan["actual_client_rollback_verified"] is False
            and plan["direct_forward_certified"] is False, "Successor authority differs")
    require(continuation.main_head() == sha, "Main advanced during review")
    return evidence, plan


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive-audit-run-id", type=int, required=True)
    parser.add_argument("--preflight", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    require(args.archive_audit_run_id > 0, "Invalid archive audit run")
    observation = general.document(args.preflight.parent, args.preflight.name)
    evidence, plan = resolve_evidence(args.archive_audit_run_id, observation, now=datetime.now(timezone.utc))
    archive.write_json(args.output, evidence)
    print(json.dumps({key: plan[key] for key in (
        "old_registry_fingerprint", "draft_registry_fingerprint", "before", "after",
        "fleet_count", "required_staging_bytes", "observed_available_bytes",
        "projected_retention_only", "fresh_live_execution_observation")}, sort_keys=True))
    print("GENERAL_SUCCESSOR_REVIEW=PASS_NOT_AUTHORIZED")


if __name__ == "__main__":
    main()
