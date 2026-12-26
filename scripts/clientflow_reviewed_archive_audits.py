"""Recheck the three fixed historical 1257-59 audits. No new release authority."""
from scripts.verify_clientflow_managed_archive import (
    ROOT, REPOSITORY, MissingRun, pinned_json, require, registered_metadata,
)
from scripts.verify_clientflow_approved_release_asset import (
    verify_historical_approval_run_provenance, verify_successful_main_run,
)
from service1.clientflow_managed_release_registry import load_registry, release_record
from service1.clientflow_rollback_archive_reference import load_reference

RECEIPTS = "scripts/evidence/clientflow_1257_1259_archive_audits.json"
DIGEST = "267ab754fbf5efd57625964e57aa9f01a447c1442b7071360dcf8723ab9dc120"
JOBS = {1257: 160717313355, 1258: 160717313512, 1259: 160717313067}


def receipt(target):
    doc = pinned_json(ROOT, RECEIPTS, DIGEST)
    sequence = target["snapshot"]["target_release_sequence"]
    require(doc["run_id"] == 51981036482 and doc["repository"] == REPOSITORY
            and doc["workflow"] == ".github/workflows/release-archive-audit.yml"
            and sequence in JOBS, "Unknown historical audit")
    matches = [p for p in doc["observations"] if p["job_id"] == JOBS[sequence]]
    require(len(matches) == 1, "Ambiguous historical audit")
    proof = matches[0]
    registry = load_registry()
    row = release_record(registry, target["snapshot"]["target_release_id"])
    require(target == {"snapshot": row["snapshot"], "approval": row["approval"]}
            and proof["audit_source"] == "3de83a7b49f1b2529fbce9a734ed74ee27a01b32"
            and proof["independent_github_bytes_observed"] is True
            and proof["long_path_reconstruction_verified"] is True
            and all(proof[k] is False for k in ("actual_client_rollback_verified",
                "direct_forward_certified", "publication_authorized", "deletion_authorized",
                "deployment_authorized", "registry_write_authorized", "rotation_authorized",
                "promotion_authorized"))
            and proof["target"]["snapshot"] == row["snapshot"]
            and proof["target"] in load_reference(registry)["verified"],
            "Historical audit differs from pinned registry")
    return proof


def verify_runs(target, head, get, git, *, source, approval, archive, build_run,
                approval_run, archive_run, matrix_run=None, matrix_sha=None):
    proof = receipt(target)
    require((source, approval, archive, build_run, approval_run, archive_run, matrix_run)
            == (proof["reviewed_source"], proof["approval_workflow_sha"], proof["archive_workflow_sha"],
                proof["build_run_id"], proof["approval_run_id"], proof["archive_run_id"],
                proof.get("matrix_run_id")) and matrix_sha == (approval if matrix_run else None),
            "Historical producer identities differ")
    git("merge-base", "--is-ancestor", source, approval)
    git("merge-base", "--is-ancestor", approval, archive)
    git("merge-base", "--is-ancestor", archive, head)
    for commit in (approval, archive):
        require(git("rev-parse", commit + ":.github/workflows/release-approve.yml")
                == "75ff53313cbe13dd6d9b18c3cc95f1edd642b34a", "Historical workflow changed")
    runs = [(approval_run, "release-approve.yml", approval),
            (build_run, "release-build.yml", source),
            (archive_run, "release-archive-approved.yml", archive)]
    if matrix_run:
        runs.append((matrix_run, "release-candidate-compatibility.yml", matrix_sha))
    for run_id, workflow, sha in runs:
        try:
            run = get(f"repos/{REPOSITORY}/actions/runs/{run_id}")
        except MissingRun as exc:
            if exc.args != (run_id,):
                raise
            live = get(f"repos/{REPOSITORY}/actions/workflows/{workflow}")
            require(live.get("path") == ".github/workflows/" + workflow and live.get("state") == "active",
                    "Historical workflow access not established")
            print(f"HISTORICAL_RUN_404={run_id} prior_audit=51981036482 job={proof['job_id']}")
            continue
        if workflow == "release-approve.yml":
            require(verify_historical_approval_run_provenance(run, repository=REPOSITORY,
                    run_id=run_id, source_sha=source, publication_sha=head, repo=ROOT) == approval,
                    "Approval dispatch identity changed")
        else:
            verify_successful_main_run(run, repository=REPOSITORY, run_id=run_id,
                                       workflow_path=".github/workflows/" + workflow, expected_sha=sha)
    return head


def historical_metadata(target, get, approval_sha, read):
    try:
        return read(target, get, approval_workflow_sha=approval_sha)
    except MissingRun as exc:
        proof = receipt(target)
        require(exc.args == (proof["approval_run_id"],) and approval_sha == proof["approval_workflow_sha"],
                "Unexpected missing approval")
        return registered_metadata(target, get)
