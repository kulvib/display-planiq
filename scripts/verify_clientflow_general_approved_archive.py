#!/usr/bin/env python3
"""Independent, non-authorizing successor archive and reconstruction evidence.

The credential-bearing step reads GitHub metadata and exact TAR bytes only.
The isolated reconstruction step never receives credentials or live authority.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "backend"), str(ROOT / "client/release/lib"), str(ROOT / "scripts")]

from scripts import clientflow_general_candidate_contract as general
from scripts import clientflow_automatic_release_continuation as continuation
from scripts import verify_clientflow_approval_matrix as matrix
from scripts.verify_clientflow_managed_archive import (
    download, metadata, registered_metadata, require, verify_download,
)
from scripts.verify_clientflow_1257_archive import export_reviewed_runtime, historical_comparison, git
from scripts.verify_clientflow_1259_archive import AUTHORITY
from service1.clientflow_rotation_planning import fingerprint

CONTEXT = "references.json"


def successful_approval(sha):
    rows = continuation.matching_attempts(continuation.attempt_inventory(continuation.APPROVAL),
                                          continuation.APPROVAL, sha)
    title = "ClientFlow approval " + sha
    successful = [row for row in rows
                  if row.get("status") == "completed" and row.get("conclusion") == "success"]
    require(len(successful) == 1 and len(rows) in (1, 2)
            and all(row["display_title"] == title for row in rows),
            "Ambiguous approval attempts; review required")
    selected = successful[0]
    run_id = selected["id"]
    run = continuation.api(f"actions/runs/{run_id}")
    continuation.require_run(run, run_id=run_id, workflow=continuation.APPROVAL,
                             sha=selected["head_sha"], events={"workflow_dispatch"})
    if len(rows) == 2:
        prior = next(row for row in rows if row["id"] != run_id)
        require(prior["id"] < run_id, "Later approval attempt is ambiguous")
        continuation.require_preapproval_failure(prior["id"], sha, selected["head_sha"])
    require(run.get("display_title") == title, "Approval run source differs")
    return run_id


def approval_dispatch(approval_id, source, head):
    run = continuation.api(f"actions/runs/{approval_id}")
    dispatch = run.get("head_sha")
    continuation.require_run(run, run_id=approval_id, workflow=continuation.APPROVAL,
                             sha=dispatch, events={"workflow_dispatch"})
    require(run.get("display_title") == "ClientFlow approval " + source,
            "Approval source differs")
    git("merge-base", "--is-ancestor", source, dispatch)
    git("merge-base", "--is-ancestor", dispatch, head)
    path = ".github/workflows/" + continuation.APPROVAL
    require(git("rev-parse", dispatch + ":" + path) == git("rev-parse", head + ":" + path),
            "Approval workflow changed; review required")
    return dispatch


def target_row(record, proof, *, sha, approval_id, version, sequence):
    continuation.archive_inputs(record, proof, sha=sha, approval_id=approval_id)
    require(type(approval_id) is int and approval_id > 0
            and type(sequence) is int and sequence >= general.FIRST_GENERAL_SEQUENCE
            and general.VERSION.fullmatch(version), "Invalid successor identity")
    rid = f"clientflow-{version}-seq-{sequence}"
    require(proof["reference"] == continuation.reference(rid, proof["build_id"], proof["matrix"]["run_id"]),
            "Wrong release approval reference")
    return {"snapshot": {"target_release_id": rid, "target_version": version,
            "target_release_sequence": sequence, "bundle_sha256": record["approved_bundle_sha256"],
            "bundle_size": record["approved_bundle_size"], "release_approval_reference": proof["reference"],
            "release_candidate_sha256": proof["candidate"], "source_commit": sha},
            "approval": {"approval_run_id": approval_id,
                         "github_release_tag": f"clientflow-{version}-{sequence}-approved-transport",
                         "installer_sha256": proof["installer"]}}


def scope(registry, target):
    ids = registry["retained_release_ids"]
    rows = [row for row in registry["releases"] if row["snapshot"]["target_release_id"] in ids]
    require(len(ids) == len(rows) == 3 and
            target["snapshot"]["target_release_id"] not in
            {row["snapshot"]["target_release_id"] for row in registry["releases"]},
            "Unexpected retained or incoming archive scope")
    return rows + [target]


def archive_provenance(archive_id, sha):
    require(os.environ.get("GITHUB_REPOSITORY") == continuation.REPO
            and os.environ.get("GITHUB_SHA") == sha and git("rev-parse", "HEAD") == sha,
            "Unexpected audit checkout")
    require(continuation.main_head() == sha, "Main advanced; no automatic audit")
    event_name = os.environ.get("GITHUB_EVENT_NAME")
    if event_name == "workflow_run":
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_bytes())
        require(event.get("action") == "completed"
                and (event.get("repository") or {}).get("full_name") == continuation.REPO,
                "Invalid archive event")
        continuation.require_run(event["workflow_run"], run_id=archive_id,
                                 workflow=continuation.ARCHIVE, sha=sha, events={"workflow_dispatch"})
    else:
        require(event_name == "workflow_dispatch", "Unexpected audit trigger")
    run = continuation.api(f"actions/runs/{archive_id}")
    continuation.require_run(run, run_id=archive_id,
                             workflow=continuation.ARCHIVE, sha=sha, events={"workflow_dispatch"})
    title = run.get("display_title")
    prefix = "ClientFlow archive "
    require(isinstance(title, str) and title.startswith(prefix)
            and continuation.SHA.fullmatch(title[len(prefix):]),
            "Invalid archive source identity")
    source = title[len(prefix):]
    if event_name == "workflow_run":
        require(event["workflow_run"].get("display_title") == title, "Archive event source differs")
    continuation.require_candidate_continuity(ROOT, source, sha)
    for commit in dict.fromkeys((source, sha)):
        continuation.command(sys.executable, "scripts/verify_github_ci_run.py", "--repository", continuation.REPO,
                             "--sha", commit, "--workflow", "ci.yml", "--head-branch", "main")
    return source


def observe(row, directory, refs, *, target_id, sha):
    snap = row["snapshot"]
    rid = snap["target_release_id"]
    def read_metadata():
        return (metadata(row, approval_workflow_sha=sha) if rid == target_id
                else registered_metadata(row))
    before = read_metadata()
    path = directory / (rid + ".tar")
    download(before["asset_id"], path, snap["bundle_size"])
    result = {**before, **verify_download(path, row), "snapshot": snap,
              "downloaded_bytes_verified": True}
    require(read_metadata() == before, "Archive metadata changed during independent download")
    if rid != target_id:
        require(result == refs[rid], "Retained archive differs from immutable reference")
    return result


def write_json(path, data):
    with path.open("x", encoding="utf-8") as handle:
        json.dump(data, handle, sort_keys=True, indent=2)
        handle.write("\n")


def download_inputs(directory, archive_id):
    head = os.environ["GITHUB_SHA"]
    sha = archive_provenance(archive_id, head)
    registry, _, refs = general.general_candidate(ROOT)
    version, inputs = general.identity(ROOT)
    seq = inputs["release_sequence"]
    rid = f"clientflow-{version}-seq-{seq}"
    approval_id = successful_approval(sha)
    approval_sha = approval_dispatch(approval_id, sha, head)
    record, approval_digest, approval_artifact_id = continuation.metadata(
        approval_id, "clientflow-approved-metadata-" + sha, "APPROVAL.json")
    proof = continuation.matrix_proof(sha, rid, version, record["compatibility_matrix"]["run_id"])
    matrix_report, matrix_digest, matrix_artifact_id = continuation.metadata(
        proof["matrix"]["run_id"], "clientflow-candidate-preparation-" + sha, "CANDIDATE_PREPARATION_MATRIX.json")
    require(matrix_digest == proof["matrix"]["report_sha256"]
            and matrix_artifact_id == proof["matrix"]["artifact_id"], "Matrix changed during audit")
    matrix.verify(matrix_report, repo=ROOT, source=sha, candidate=proof["candidate"],
                  build_run_id=proof["build_id"], audit=proof["matrix"]["audit_commit"])
    target = target_row(record, proof, sha=sha, approval_id=approval_id, version=version, sequence=seq)
    rows = scope(registry, target)
    directory.mkdir(mode=0o700, parents=False, exist_ok=False)
    evidence = [observe(row, directory, refs, target_id=rid, sha=approval_sha) for row in rows]
    require(continuation.main_head() == head, "Main advanced during archive audit")
    write_json(directory / CONTEXT, {"schema_version": 1, "source": sha,
        "audit_source": head, "approval_workflow_sha": approval_sha, "archive_workflow_sha": head,
        "registry_fingerprint": fingerprint(registry), "archive_run_id": archive_id,
        "approval_run_id": approval_id, "approval_metadata_sha256": approval_digest,
        "approval_artifact_id": approval_artifact_id, "approval_record": record,
        "proof": proof, "matrix_report": matrix_report, "verified": evidence})
    print("GENERAL_APPROVED_ARCHIVES_DOWNLOADED=PASS")


def compare(directory, output):
    require(os.geteuid() != 0 and not os.environ.get("GH_TOKEN")
            and not os.environ.get("GITHUB_TOKEN"), "Require unprivileged credential-free proof")
    head = git("rev-parse", "HEAD")
    registry, _, prior = general.general_candidate(ROOT)
    version, inputs = general.identity(ROOT)
    seq = inputs["release_sequence"]
    require(directory.is_dir() and not directory.is_symlink()
            and all(p.is_file() and not p.is_symlink() for p in directory.iterdir()),
            "Unsafe archive input inventory")
    context = general.document(directory, CONTEXT)
    sha = context["source"]
    approval_sha = context["approval_workflow_sha"]
    require(context["schema_version"] == 1
            and context["audit_source"] == context["archive_workflow_sha"] == head == os.environ["GITHUB_SHA"]
            and continuation.SHA.fullmatch(sha) and continuation.SHA.fullmatch(approval_sha)
            and context["registry_fingerprint"] == fingerprint(registry),
            "Archive context source or predecessor differs")
    continuation.require_candidate_continuity(ROOT, sha, head)
    git("merge-base", "--is-ancestor", sha, approval_sha)
    git("merge-base", "--is-ancestor", approval_sha, head)
    proof, record = context["proof"], context["approval_record"]
    matrix.verify(context["matrix_report"], repo=ROOT, source=sha, candidate=proof["candidate"],
                  build_run_id=proof["build_id"], audit=proof["matrix"]["audit_commit"])
    target = target_row(record, proof, sha=sha, approval_id=context["approval_run_id"],
                        version=version, sequence=seq)
    rows = scope(registry, target)
    ids = [row["snapshot"]["target_release_id"] for row in rows]
    require({p.name for p in directory.iterdir()} == {CONTEXT, *(rid + ".tar" for rid in ids)},
            "Unexpected archive input coverage")
    evidence = context["verified"]
    require(isinstance(evidence, list) and [p["snapshot"]["target_release_id"] for p in evidence] == ids,
            "Incomplete archive byte evidence")
    comparisons = []
    with tempfile.TemporaryDirectory(prefix="cf-general-reviewed-runtime-") as work:
        source_root = Path(work)
        export_reviewed_runtime(source_root, source=sha)
        for row, observed in zip(rows, evidence, strict=True):
            snap = row["snapshot"]
            rid = snap["target_release_id"]
            path = directory / (rid + ".tar")
            require(observed["snapshot"] == snap and observed["downloaded_bytes_verified"] is True,
                    "Archive snapshot mismatch")
            if rid in prior:
                require(observed == prior[rid], "Retained archive reference changed")
            else:
                require(observed["approval_run_id"] == target["approval"]["approval_run_id"]
                        and observed["tag"] == target["approval"]["github_release_tag"]
                        and all(type(observed[k]) is int and observed[k] > 0
                                for k in ("github_release_id", "asset_id")), "New archive identity differs")
            require(all(observed.get(k) == v for k, v in verify_download(path, row).items()),
                    "Independent byte evidence changed")
            result = historical_comparison(source_root, path, observed)
            require(result["relocation_equivalent"] is True
                    and result["pre_relocation_hashes_verified"] is True, "Runtime reconstruction failed")
            comparisons.append(result)
    report = {"schema_version": 1, "mode": "general_approved_independent_archive_and_reconstruction",
              "reviewed_source": sha, "audit_source": head, "build_run_id": proof["build_id"],
              "matrix_run_id": proof["matrix"]["run_id"], "approval_run_id": context["approval_run_id"],
              "approval_workflow_sha": approval_sha, "archive_run_id": context["archive_run_id"],
              "archive_workflow_sha": head, "registry_fingerprint": fingerprint(registry),
              "candidate_approval": target["approval"], "matrix_binding": proof["matrix"],
              "approval_metadata_sha256": context["approval_metadata_sha256"],
              "approval_artifact_id": context["approval_artifact_id"],
              "matrix_pairs": context["matrix_report"]["pairs"], "verified": evidence,
              "runtime_comparisons": comparisons, "independent_github_bytes_observed": True,
              "long_path_reconstruction_verified": True, **dict.fromkeys(AUTHORITY, False)}
    write_json(output, report)
    print("GENERAL_APPROVED_ARCHIVE_AND_RECONSTRUCTION=PASS_NOT_AUTHORIZED")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("download", "compare"))
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--archive-run-id", type=int)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    require(os.geteuid() != 0, "Unprivileged runner required")
    if args.mode == "download":
        require(type(args.archive_run_id) is int and args.archive_run_id > 0, "Archive run required")
        download_inputs(args.directory, args.archive_run_id)
    else:
        require(args.output is not None, "Evidence output required")
        compare(args.directory, args.output)


if __name__ == "__main__":
    main()
