#!/usr/bin/env python3
"""Independent 1258 archive and long-path reconstruction; no execution authority."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "backend"), str(ROOT / "client/release/lib")]

from scripts.verify_clientflow_managed_archive import (
    api, download, metadata, registered_metadata, require, verify_download, REPOSITORY,
)
from scripts.verify_clientflow_approved_release_asset import (
    verify_historical_approval_run_provenance, verify_successful_main_run,
)
from scripts.verify_clientflow_1257_archive import (
    git, export_reviewed_runtime, historical_comparison, RUNTIME_TREES,
)
from service1.clientflow_managed_release_registry import load_registry
from service1.clientflow_rollback_archive_reference import load_reference
from service1.clientflow_rotation_planning import fingerprint

SOURCE = "10d61ed265b985f124aa9b6b7ce3aebb0323c291"
APPROVAL_SHA = ARCHIVE_SHA = MATRIX_SHA = "2b0617df05d779f80ce88e8588b6a1dc74727b2c"
BUILD_RUN = 47550490076
MATRIX_RUN = 47555214196
APPROVAL_RUN = 47555895826
ARCHIVE_RUN = 47556213611
REGISTRY_SHA = "08feda652ea665a5ab50cbe4b4709e3aba674b57210e63aaca2434ecf7be2b2b"
TARGET = {
    "snapshot": {
        "target_release_id": "clientflow-1.4.8-seq-1258",
        "target_version": "1.4.8",
        "target_release_sequence": 1258,
        "bundle_sha256": "d87969671a26e9be1d9144060717d288bad8a7fc76c86a40860e95141392c824",
        "bundle_size": 224296960,
        "release_approval_reference": "ClientFlow-1.4.8-1258-build65-matrix47555214196-closed",
        "release_candidate_sha256": "53e4f146fcf27a11cb94a4f05b976e19f8eec029360b3da1f93055f2a6749a4f",
        "source_commit": SOURCE,
    },
    "approval": {
        "approval_run_id": APPROVAL_RUN,
        "github_release_tag": "clientflow-1.4.8-1258-approved-transport",
        "installer_sha256": "c2dad2d015f618251066e98c04d3b6614c9f0a5e539f0de2c377dc4bae77a5ab",
    },
}
RID = TARGET["snapshot"]["target_release_id"]
EXPECTED_METADATA = {"github_release_id": 470576195, "asset_id": 837833025,
                     "tag": TARGET["approval"]["github_release_tag"], "approval_run_id": APPROVAL_RUN}
AUTHORITY = ("actual_client_rollback_verified", "direct_forward_certified",
             "registry_write_authorized", "rotation_authorized", "publication_authorized",
             "deployment_authorized", "deletion_authorized", "promotion_authorized")


def require_ancestry():
    head = git("rev-parse", "HEAD")
    git("merge-base", "--is-ancestor", SOURCE, APPROVAL_SHA)
    git("merge-base", "--is-ancestor", APPROVAL_SHA, ARCHIVE_SHA)
    git("merge-base", "--is-ancestor", ARCHIVE_SHA, head)
    git("diff", "--quiet", SOURCE, head, "--", RUNTIME_TREES[1])
    git("diff", "--quiet", SOURCE, "--", RUNTIME_TREES[1])
    return head


def verify_provenance(get=api):
    head = require_ancestry()
    prefix = f"repos/{REPOSITORY}/actions/runs/"
    require(verify_historical_approval_run_provenance(get(prefix + str(APPROVAL_RUN)),
        repository=REPOSITORY, run_id=APPROVAL_RUN, source_sha=SOURCE,
        publication_sha=head, repo=ROOT) == APPROVAL_SHA, "1258 approval dispatch differs")
    for run_id, workflow, sha in (
        (BUILD_RUN, "release-build.yml", SOURCE),
        (MATRIX_RUN, "release-candidate-compatibility.yml", MATRIX_SHA),
        (ARCHIVE_RUN, "release-archive-approved.yml", ARCHIVE_SHA),
    ):
        verify_successful_main_run(get(prefix + str(run_id)), repository=REPOSITORY,
            run_id=run_id, workflow_path=".github/workflows/" + workflow, expected_sha=sha)
    return head


def scope():
    from service1.clientflow_fleet_review_chain import historical_base_for
    registry = historical_base_for(load_registry())
    require(fingerprint(registry) == REGISTRY_SHA and registry["active"] == {
        "enabled": False, "revision": 7, "source_release_id": "clientflow-1.4.5-seq-1255",
        "target_release_id": "clientflow-1.4.7-seq-1257"}, "1258 closed baseline differs")
    ids = registry["retained_release_ids"]
    require(ids == ["clientflow-1.4.5-seq-1255", "clientflow-1.4.6-seq-1256",
                    "clientflow-1.4.7-seq-1257"], "1258 retained baseline differs")
    rows = [r for r in registry["releases"] if r["snapshot"]["target_release_id"] in ids]
    require([r["snapshot"]["target_release_id"] for r in rows] == ids
            and all(r["snapshot"]["target_release_id"] != RID for r in registry["releases"]),
            "1258 archive scope differs")
    refs = {r["snapshot"]["target_release_id"]: r for r in load_reference(registry)["verified"]}
    require(set(ids) <= set(refs), "Prior archive reference missing")
    return rows + [TARGET], refs


def archive_metadata(row, get=api):
    rid = row["snapshot"]["target_release_id"]
    if rid == RID:
        require(row == TARGET, "1258 exact approval differs")
        result = metadata(row, get, approval_workflow_sha=APPROVAL_SHA)
        require(result == EXPECTED_METADATA, "1258 archive metadata differs")
        return result
    return registered_metadata(row, get)


def observe(row, directory, refs, *, get=api, fetch=download):
    snap = row["snapshot"]
    rid = snap["target_release_id"]
    before = archive_metadata(row, get)
    path = directory / (rid + ".tar")
    fetch(before["asset_id"], path, snap["bundle_size"])
    result = {**before, **verify_download(path, row), "snapshot": snap,
              "downloaded_bytes_verified": True}
    require(archive_metadata(row, get) == before, "Archive metadata changed during download")
    if rid != RID:
        require(result == refs[rid], "Prior archive reference differs")
    return result


def download_inputs(directory):
    verify_provenance()
    rows, refs = scope()
    directory.mkdir(mode=0o700, parents=False, exist_ok=False)
    evidence = [observe(row, directory, refs) for row in rows]
    with (directory / "references.json").open("x", encoding="utf-8") as handle:
        json.dump(evidence, handle, sort_keys=True)
    print("APPROVED_1258_ARCHIVES_DOWNLOADED=PASS")


def compare(directory, output):
    require(os.geteuid() != 0 and not os.environ.get("GH_TOKEN")
            and not os.environ.get("GITHUB_TOKEN"), "Require unprivileged credential-free proof")
    head = require_ancestry()
    rows, prior = scope()
    ids = [row["snapshot"]["target_release_id"] for row in rows]
    require(not directory.is_symlink() and directory.is_dir()
            and {p.name for p in directory.iterdir()} == {"references.json", *(rid + ".tar" for rid in ids)}
            and not any(p.is_symlink() or not p.is_file() for p in directory.iterdir()),
            "Unexpected archive input inventory")
    evidence = json.loads((directory / "references.json").read_bytes())
    require(isinstance(evidence, list) and [r["snapshot"]["target_release_id"] for r in evidence] == ids,
            "Incomplete archive evidence")
    comparisons = []
    with tempfile.TemporaryDirectory(prefix="cf-1258-reviewed-runtime-") as work:
        source_root = Path(work)
        export_reviewed_runtime(source_root, source=SOURCE)
        for row, proof in zip(rows, evidence, strict=True):
            snap = row["snapshot"]
            rid = snap["target_release_id"]
            path = directory / (rid + ".tar")
            require(proof["snapshot"] == snap and proof["downloaded_bytes_verified"] is True,
                    "Archive snapshot mismatch")
            if rid == RID:
                require(all(proof.get(key) == value for key, value in EXPECTED_METADATA.items()),
                        "1258 metadata changed")
            else:
                require(proof == prior[rid], "Prior archive reference changed")
            require(all(proof.get(k) == v for k, v in verify_download(path, row).items()),
                    "Independent byte evidence changed")
            result = historical_comparison(source_root, path, proof)
            require(result["relocation_equivalent"] is True
                    and result["pre_relocation_hashes_verified"] is True, "1258 reconstruction failed")
            comparisons.append(result)
            print(json.dumps(result, sort_keys=True), flush=True)
    report = {"schema_version": 1, "mode": "approved_1258_independent_archive_and_reconstruction",
              "reviewed_source": SOURCE, "audit_source": head, "build_run_id": BUILD_RUN,
              "matrix_run_id": MATRIX_RUN, "approval_run_id": APPROVAL_RUN,
              "approval_workflow_sha": APPROVAL_SHA, "archive_run_id": ARCHIVE_RUN,
              "archive_workflow_sha": ARCHIVE_SHA, "verified": evidence,
              "runtime_comparisons": comparisons, "independent_github_bytes_observed": True,
              "long_path_reconstruction_verified": True, **dict.fromkeys(AUTHORITY, False)}
    with output.open("x", encoding="utf-8") as handle:
        json.dump(report, handle, sort_keys=True, indent=2)
        handle.write("\n")
    print(json.dumps(report, sort_keys=True))
    print("APPROVED_1258_ARCHIVE_AND_LONG_PATH_RECONSTRUCTION=PASS_NOT_AUTHORIZED")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["download", "compare"])
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    require(os.geteuid() != 0, "Unprivileged runner required")
    if args.mode == "download":
        download_inputs(args.directory)
    else:
        require(args.output is not None, "Evidence output required")
        compare(args.directory, args.output)


if __name__ == "__main__":
    main()
