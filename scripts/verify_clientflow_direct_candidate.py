#!/usr/bin/env python3
"""Independent exact-artifact preparation evidence; NOT direct-update certification.

Run archived release code only in an unprivileged ephemeral runner, without
credentials. The candidate is never approved, staged into a real client or
activated. A normal deployable=True check must continue denying the candidate.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "backend"), str(ROOT / "client/release/lib"), str(ROOT / "scripts")]

from scripts.verify_clientflow_managed_archive import (  # noqa: E402
    api, download, metadata, require, verify_download,
)
from service1.clientflow_managed_release_registry import load_registry  # noqa: E402
from service1.clientflow_rollback_archive_reference import load_reference  # noqa: E402
from clientflow_release.bundle import open_verified_bundle, extract_verified_payload  # noqa: E402
from clientflow_release.runtime_prepare import prepare_runtime  # noqa: E402
from scripts.verify_clientflow_candidate_handoff import verify as verify_handoff  # noqa: E402

REPOSITORY = "kulvib/display-planiq"
SHA = re.compile(r"[0-9a-f]{40}\Z")
SCOPE = frozenset({1250, 1251, 1252, 1254, 1255, 1256})
REGISTRY = "backend/service1/clientflow_managed_release_registry.json"
POLICY = "backend/service1/clientflow_release_security_policy.json"
# Each process imports the actual archive's release lib, not the current repo.
# Test the old runtime preparation path separately from authorization.
OLD_CODE = r"""
import json
import os
from pathlib import Path
import sys

library, candidate, work, expected_id, expected_sha = sys.argv[1:]
sys.path.insert(0, library)
from clientflow_release import bundle, runtime_artifacts, runtime_prepare, transaction
from clientflow_release_format import constants
for module in (bundle, runtime_artifacts, runtime_prepare, transaction, constants):
    if not Path(module.__file__).resolve().is_relative_to(Path(library).resolve()):
        raise RuntimeError("historical_module_not_loaded_from_archive")
try:
    bundle.verify_bundle(Path(candidate), require_deployable=True,
                         required_install_mode=constants.INSTALL_MODE_UPDATE)
except bundle.BundleError:
    pass
else:
    raise RuntimeError("unsigned_candidate_was_accepted_for_installation")
manifest, payload, size, digest, handle = bundle.open_verified_bundle(
    Path(candidate), require_deployable=False,
    required_install_mode=constants.INSTALL_MODE_UPDATE)
with handle:
    if manifest["deployable"] is not False or manifest["release_id"] != expected_id or digest != expected_sha:
        raise RuntimeError("candidate_identity_changed")
    runtime_artifacts.validate_runtime_artifacts(payload, manifest)
    parent = Path(work)
    extracted = bundle.extract_verified_payload(payload, parent / "payload",
                                                 expected_root=manifest["payload"]["root"])
    payload.assert_unchanged()
    staged = parent / expected_id
    os.replace(extracted, staged)
    transaction._validate_release_tree(staged, manifest)
    runtime_prepare.prepare_runtime(staged, manifest)
    transaction._validate_prepared_release_tree(staged, manifest)
    print("HISTORICAL_PREPARATION_EVIDENCE=" + json.dumps({
        "candidate_sha256": digest, "candidate_size": size,
        "candidate_id": expected_id, "unsigned_install_denied": True,
        "historical_format_verified": True, "historical_runtime_prepared": True,
        "activation_verified": False, "direct_forward_certified": False,
    }, sort_keys=True))
"""


def require_build_run(run, *, run_id, expected_sha=None):
    sha = run.get("head_sha", "")
    require(type(run_id) is int and run_id > 0 and run.get("id") == run_id
            and isinstance(sha, str) and SHA.fullmatch(sha)
            and (expected_sha is None or sha == expected_sha)
            and run.get("path") == ".github/workflows/release-build.yml"
            and run.get("event") == "workflow_dispatch"
            and run.get("head_branch") == "main"
            and run.get("status") == "completed" and run.get("conclusion") == "success"
            and (run.get("head_repository") or {}).get("full_name") == REPOSITORY,
            "Untrusted canonical build run")
    return sha


def source_rows(registry):
    archived = set(registry["archived_qualification_ids"])
    rows = [r for r in registry["releases"]
            if r["snapshot"]["target_release_id"] not in archived]
    require(len(rows) == len(SCOPE)
            and {r["snapshot"]["target_release_sequence"] for r in rows} == SCOPE
            and all(r["release"]["status"] == "supported" for r in rows),
            "Registered ordinary source scope changed; review required")
    return sorted(rows, key=lambda r: r["snapshot"]["target_release_sequence"])


def scope():
    registry = load_registry()
    rows = source_rows(registry)
    refs = {r["snapshot"]["target_release_id"]: r for r in load_reference(registry)["verified"]}
    require(all(row["snapshot"]["target_release_id"] in refs for row in rows),
            "Missing approved source archive reference")
    return registry, rows, refs


def path_for(directory, row):
    return directory / (row["snapshot"]["target_release_id"] + ".tar")


def download_inputs(directory):
    _, rows, refs = scope()
    directory.mkdir(mode=0o700, parents=False, exist_ok=False)
    for row in rows:
        snap = row["snapshot"]
        before = metadata(row)
        path = path_for(directory, row)
        download(before["asset_id"], path, snap["bundle_size"])
        observed = {**before, **verify_download(path, row), "snapshot": snap,
                    "downloaded_bytes_verified": True}
        require(metadata(row) == before and observed == refs[snap["target_release_id"]],
                "Source archive differs from immutable reference")
    print("DIRECT_CANDIDATE_ARCHIVES_VERIFIED=PASS")


def check_source(candidate_repo, source_sha, registry):
    actual = subprocess.run(["git", "-C", str(candidate_repo), "rev-parse", "HEAD"],
                            check=True, capture_output=True, text=True, timeout=15).stdout.strip()
    require(SHA.fullmatch(source_sha) and actual == source_sha, "Candidate source mismatch")
    require(json.loads((candidate_repo / REGISTRY).read_bytes()) == registry,
            "Candidate source registry differs from reviewed source scope")
    require((candidate_repo / POLICY).read_bytes() == (ROOT / POLICY).read_bytes(),
            "Candidate security policy differs")


def evaluate_one(row, ref, archive, candidate, expected_id, expected_sha):
    snap = row["snapshot"]
    require(verify_download(archive, row) == {
        "source_tree_sha256": ref["source_tree_sha256"],
        "manifest_sha256": ref["manifest_sha256"]}, "Source bytes changed")
    # Use short ordinary staging paths. Long Server-rollback preparation is a
    # separate proof; do not claim it here. No real client state or systemd.
    with tempfile.TemporaryDirectory(prefix="cf-", dir="/tmp") as temp:
        work = Path(temp)
        manifest, payload, size, digest, handle = open_verified_bundle(archive)
        with handle:
            require((size, digest) == (snap["bundle_size"], snap["bundle_sha256"]),
                    "Source inode identity changed")
            source = extract_verified_payload(payload, work / "src",
                                              expected_root=manifest["payload"]["root"])
            payload.assert_unchanged()
        prepare_runtime(source, manifest)
        stage = work / "stage"
        stage.mkdir()
        python = source / "runtime/bin/python"
        proc = subprocess.run(
            [str(python), "-I", "-B", "-c", OLD_CODE, str(source / "release/lib"),
             str(candidate), str(stage), expected_id, expected_sha],
            cwd=work, env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8",
                           "PYTHONDONTWRITEBYTECODE": "1", "PIP_CONFIG_FILE": os.devnull,
                           "PIP_NO_INDEX": "1"},
            capture_output=True, text=True, timeout=900, check=False)
        if proc.returncode:
            # Only the bounded exception type is printed; no credentials or raw
            # subprocess output are persisted. A failed pair remains failed.
            last = proc.stderr.strip().splitlines()[-1:] or [""]
            error_type = last[0].split(":", 1)[0].strip()
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]{0,120}", error_type):
                error_type = "HistoricalPreparationFailed"
            return {"source_release_id": snap["target_release_id"],
                    "source_bundle_sha256": snap["bundle_sha256"],
                    "source_commit": snap["source_commit"],
                    "status": "FAILED", "failure_type": error_type,
                    "direct_forward_certified": False}
        prefix = "HISTORICAL_PREPARATION_EVIDENCE="
        lines = [line[len(prefix):] for line in proc.stdout.splitlines() if line.startswith(prefix)]
        require(len(lines) == 1, "Missing historical execution evidence")
        evidence = json.loads(lines[0])
        require(evidence["candidate_id"] == expected_id
                and evidence["candidate_sha256"] == expected_sha
                and evidence["unsigned_install_denied"] is True
                and evidence["historical_format_verified"] is True
                and evidence["historical_runtime_prepared"] is True
                and evidence["activation_verified"] is False
                and evidence["direct_forward_certified"] is False,
                "Invalid historical execution evidence")
        return {"source_release_id": snap["target_release_id"],
                "source_bundle_sha256": snap["bundle_sha256"],
                "source_commit": snap["source_commit"], "status": "PASS", **evidence}


def compare(directory, candidate_repo, handoff, source_sha, run_id, output):
    require(os.geteuid() != 0 and not os.environ.get("GH_TOKEN")
            and not os.environ.get("GITHUB_TOKEN"), "Require unprivileged credential-free proof")
    registry, rows, refs = scope()
    check_source(candidate_repo, source_sha, registry)
    require(not directory.is_symlink() and directory.is_dir()
            and {p.name for p in directory.iterdir()} == {path_for(directory, row).name for row in rows},
            "Unexpected archive inventory")
    proof = verify_handoff(candidate_repo, handoff, source_sha=source_sha)
    rid = proof["release_id"]
    candidate = handoff / (rid + "-candidate.tar")
    digest = proof["candidate_sha256"]
    require(proof["release_approved"] is False and proof["deployment_authorized"] is False,
            "Unsigned proof required")
    # Revalidate the actual TAR in each old release's subprocess.
    pairs = []
    for row in rows:
        sid = row["snapshot"]["target_release_id"]
        result = evaluate_one(row, refs[sid], path_for(directory, row), candidate, rid, digest)
        pairs.append(result)
        print(json.dumps(result, sort_keys=True), flush=True)
    report = {"schema_version": 1, "kind": "exact_archive_candidate_preparation",
              "candidate_source_commit": source_sha, "candidate_release_id": rid,
              "candidate_sha256": digest, "canonical_build_run_id": run_id,
              "audit_source_commit": os.environ.get("GITHUB_SHA"),
              "security_policy_sha256": hashlib.sha256((ROOT / POLICY).read_bytes()).hexdigest(),
              "environment": platform.platform(), "source_scope": "registered_ordinary_1250_through_1256",
              "pairs": pairs, "all_preparation_passed": all(p["status"] == "PASS" for p in pairs),
              "complete_support_scope_certified": False, "direct_forward_certified": False,
              "approval_authorized": False, "deployment_authorized": False,
              "promotion_authorized": False}
    with output.open("x", encoding="utf-8") as handle:
        json.dump(report, handle, sort_keys=True, indent=2)
        handle.write("\n")
    return report["all_preparation_passed"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["resolve", "download", "compare"])
    parser.add_argument("--directory", type=Path)
    parser.add_argument("--candidate-repo", type=Path)
    parser.add_argument("--handoff", type=Path)
    parser.add_argument("--source-sha")
    parser.add_argument("--run-id", type=int)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    require(os.geteuid() != 0, "Ephemeral unprivileged runner required")
    if args.mode == "resolve":
        require(type(args.run_id) is int and args.run_id > 0, "Invalid build run ID")
        run = api(f"repos/{REPOSITORY}/actions/runs/{args.run_id}")
        sha = require_build_run(run, run_id=args.run_id, expected_sha=args.source_sha)
        with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as handle:
            handle.write(f"sha={sha}\nrun_id={args.run_id}\n")
        return 0
    if args.mode == "download":
        download_inputs(args.directory)
        return 0
    return 0 if compare(args.directory, args.candidate_repo, args.handoff,
                        args.source_sha, args.run_id, args.output) else 1


if __name__ == "__main__":
    raise SystemExit(main())
