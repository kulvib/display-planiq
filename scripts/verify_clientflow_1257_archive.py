#!/usr/bin/env python3
"""Read-only exact 1257 archive and corrected-runtime proof, not a registry proposal."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "backend"), str(ROOT / "client/release/lib")]

from scripts.verify_clientflow_managed_archive import (  # noqa: E402
    api, download, metadata, require, verify_download, REPOSITORY,
)
from scripts.verify_clientflow_approved_release_asset import (  # noqa: E402
    verify_historical_approval_run_provenance, verify_successful_main_run,
)
from service1.clientflow_managed_release_registry import load_registry  # noqa: E402
from service1.clientflow_rollback_archive_reference import load_reference  # noqa: E402

SOURCE = "8e533d46b7698abaef57aab485ff2436fd1da780"
APPROVAL_SHA = "17ec9ecd666a9a255ec4b5fc11cd64b9ab7f654c"
ARCHIVE_SHA = "8124e35192bef703d0865ef704d03db550601b8c"
BUILD_RUN = 47425563135
APPROVAL_RUN = 47509207684
ARCHIVE_RUN = 47512393053
TARGET = {
    "snapshot": {
        "target_release_id": "clientflow-1.4.7-seq-1257",
        "target_version": "1.4.7",
        "target_release_sequence": 1257,
        "bundle_sha256": "cddf54a983f54337dc450c5ee43b9f9c99f5635e3dc83347ea085aa9202ec68c",
        "bundle_size": 224286720,
        "release_approval_reference": "ClientFlow-1.4.7-1257-build64-matrix5-closed",
        "release_candidate_sha256": "ec10e40f0462b54a3d695355656b2e64f3c80bbb9d8c8ec352dc707658d511b5",
        "source_commit": SOURCE,
    },
    "approval": {
        "approval_run_id": APPROVAL_RUN,
        "github_release_tag": "clientflow-1.4.7-1257-approved-transport",
        "installer_sha256": "3dda4e7f872c87af474ecb975094d3a4939d5a75f81bb150bcb823fa2e4f0447",
    },
}
EXPECTED_METADATA = {"github_release_id": 470246139, "asset_id": 836339001,
                     "tag": TARGET["approval"]["github_release_tag"], "approval_run_id": APPROVAL_RUN}
RID = TARGET["snapshot"]["target_release_id"]


def git(*args):
    result = subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True,
                            text=True, timeout=30, check=False)
    require(result.returncode == 0, "Reviewed source ancestry or runtime code changed")
    return result.stdout.strip()


RUNTIME_TREES = ("client/release/lib", "backend/clientflow_release_format")


def require_reviewed_ancestry():
    """The audit checkout may advance, but the approved provenance may not."""
    head = git("rev-parse", "HEAD")
    require(git("rev-parse", SOURCE + "^{commit}") == SOURCE,
            "Historical runtime source identity differs")
    git("merge-base", "--is-ancestor", SOURCE, ARCHIVE_SHA)
    git("merge-base", "--is-ancestor", ARCHIVE_SHA, head)
    # Parent-side archive verification still imports the current format code.
    # Keep that code exact; only the runtime implementation is isolated below.
    git("diff", "--quiet", SOURCE, head, "--", RUNTIME_TREES[1])
    git("diff", "--quiet", SOURCE, "--", RUNTIME_TREES[1])
    return head


def _git_bytes(*args):
    result = subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True,
                            timeout=30, check=False)
    require(result.returncode == 0, "Historical runtime Git object unavailable")
    return result.stdout


def export_reviewed_runtime(destination, *, source=None):
    """Export exact regular blobs from the approved source, never HEAD or a live client."""
    require(destination.is_dir() and not destination.is_symlink()
            and not any(destination.iterdir()), "Private empty runtime workspace required")
    source = SOURCE if source is None else source
    require(git("rev-parse", source + "^{commit}") == source,
            "Historical runtime source identity differs")
    listing = _git_bytes("ls-tree", "-r", "-z", "--full-tree", source, "--", *RUNTIME_TREES)
    require(len(listing) <= 1024 * 1024 and listing.endswith(b"\0"),
            "Unexpected historical runtime tree")
    entries = listing[:-1].split(b"\0")
    require(0 < len(entries) <= 1024, "Unexpected historical runtime file count")
    total = 0
    seen = set()
    for entry in entries:
        header, name = entry.split(b"\t", 1)
        mode, kind, oid = header.split(b" ")
        name = name.decode("utf-8")
        path = PurePosixPath(name)
        require(not path.is_absolute() and ".." not in path.parts
                and path.as_posix() == name and name not in seen
                and any(name.startswith(prefix + "/") for prefix in RUNTIME_TREES)
                and mode in (b"100644", b"100755") and kind == b"blob"
                and len(oid) == 40 and all(c in b"0123456789abcdef" for c in oid),
                "Unsafe historical runtime tree entry")
        size = int(git("cat-file", "-s", oid.decode("ascii")))
        require(0 <= size <= 2 * 1024 * 1024, "Oversized historical runtime blob")
        total += size
        require(total <= 32 * 1024 * 1024, "Oversized historical runtime tree")
        raw = _git_bytes("cat-file", "blob", oid.decode("ascii"))
        require(len(raw) == size and hashlib.sha1(
            f"blob {size}\0".encode("ascii") + raw).hexdigest() == oid.decode("ascii"),
            "Historical runtime blob differs")
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as handle:
            handle.write(raw)
        target.chmod(0o500 if mode == b"100755" else 0o400)
        seen.add(name)
    require({p.relative_to(destination).as_posix() for p in destination.rglob("*")
             if p.is_file()} == seen
            and all(any(name.startswith(prefix + "/") for name in seen) for prefix in RUNTIME_TREES),
            "Incomplete historical runtime export")
    return len(seen)


RECONSTRUCTION_WORKER = """
import json
import os
from pathlib import Path
import sys
import tempfile

root = Path(sys.argv[1]).resolve(strict=True)
sys.path[:0] = [str(root / "client/release/lib"), str(root / "backend")]
from clientflow_release import local_retention
from clientflow_release import transaction
from clientflow_release import runtime_prepare
from clientflow_release import runtime_record_evidence
from clientflow_release_format import archive

for module in (local_retention, transaction, runtime_prepare, runtime_record_evidence, archive):
    if not Path(module.__file__).resolve().is_relative_to(root):
        raise RuntimeError("Historical module resolved outside reviewed source")
if not sys.flags.isolated or not sys.dont_write_bytecode:
    raise RuntimeError("Historical worker is not isolated")
proof = json.load(sys.stdin)
path = Path(sys.argv[2])
first = local_retention.reconstruct_runtime_reference(path, proof,
    include_file_inventory=True, include_relocation_evidence=True)
with tempfile.TemporaryDirectory(prefix="cf-1257-deep-" + "x" * 140 + "-") as deep:
    if len(os.fsencode(deep)) <= 127:
        raise RuntimeError("Long path boundary not exercised")
    second = local_retention.reconstruct_runtime_reference(path, proof,
        include_file_inventory=True, include_relocation_evidence=True, workspace_parent=Path(deep))
print(json.dumps(local_retention.compare_reconstructed_runtimes(first, second), sort_keys=True))
"""


def historical_comparison(source_root, path, proof):
    # No inherited API credentials, PYTHONPATH, user-site imports or bytecode.
    require(os.geteuid() != 0 and not os.environ.get("GH_TOKEN")
            and not os.environ.get("GITHUB_TOKEN"), "Require unprivileged credential-free proof")
    result = subprocess.run([sys.executable, "-I", "-B", "-c", RECONSTRUCTION_WORKER,
                             str(source_root.resolve(strict=True)), str(path.resolve(strict=True))],
        input=json.dumps(proof), capture_output=True, text=True, timeout=600,
        cwd=source_root, env={"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
                              "LANG": "C.UTF-8", "HOME": str(source_root)}, check=False)
    require(result.returncode == 0, "Historical reconstruction failed: " + result.stderr[-2000:])
    observed = json.loads(result.stdout)
    require(isinstance(observed, dict)
            and observed.get("release_id") == proof["snapshot"]["target_release_id"]
            and observed.get("bundle_sha256") == proof["snapshot"]["bundle_sha256"]
            and observed.get("deletion_authorized") is False,
            "Historical worker returned unexpected evidence")
    return observed


def verify_provenance(get=api):
    head = require_reviewed_ancestry()
    prefix = f"repos/{REPOSITORY}/actions/runs/"
    require(verify_historical_approval_run_provenance(get(prefix + str(APPROVAL_RUN)),
        repository=REPOSITORY, run_id=APPROVAL_RUN, source_sha=SOURCE,
        publication_sha=head, repo=ROOT) == APPROVAL_SHA, "Approval dispatch identity changed")
    for run_id, workflow, sha in (
        (BUILD_RUN, "release-build.yml", SOURCE),
        (ARCHIVE_RUN, "release-archive-approved.yml", ARCHIVE_SHA),
    ):
        verify_successful_main_run(get(prefix + str(run_id)), repository=REPOSITORY,
            run_id=run_id, workflow_path=".github/workflows/" + workflow, expected_sha=sha)
    git("merge-base", "--is-ancestor", APPROVAL_SHA, ARCHIVE_SHA)
    return head


def scope():
    from scripts.review_clientflow_1257_correction import reviewed_1256_registry
    registry = reviewed_1256_registry(load_registry())
    require(registry["active"] == {"enabled": False, "revision": 6,
        "source_release_id": "clientflow-1.4.5-seq-1255",
        "target_release_id": "clientflow-1.4.6-seq-1256"}, "Closed baseline changed; review required")
    require(set(registry["retained_release_ids"]) == {
        "clientflow-1.4.4-seq-1254", "clientflow-1.4.5-seq-1255", "clientflow-1.4.6-seq-1256"},
        "Retained baseline changed; review required")
    require(all(row["snapshot"]["target_release_id"] != RID for row in registry["releases"]),
            "1257 is already registered; use a reviewed successor audit")
    rows = [row for row in registry["releases"] if row["snapshot"]["target_release_sequence"] in (1255, 1256)]
    require(len(rows) == 2, "Missing exact predecessor rows")
    refs = {row["snapshot"]["target_release_id"]: row for row in load_reference(registry)["verified"]}
    return sorted(rows, key=lambda row: row["snapshot"]["target_release_sequence"]) + [TARGET], refs


def observe(row, directory, refs, *, get=api, fetch=download):
    snap = row["snapshot"]
    rid = snap["target_release_id"]
    kwargs = {"approval_workflow_sha": APPROVAL_SHA} if rid == RID else {}
    before = metadata(row, get, **kwargs)
    if rid == RID:
        require(before == EXPECTED_METADATA, "New archive identity differs from observed exact release")
    path = directory / (rid + ".tar")
    fetch(before["asset_id"], path, snap["bundle_size"])
    result = {**before, **verify_download(path, row), "snapshot": snap,
              "downloaded_bytes_verified": True}
    require(metadata(row, get, **kwargs) == before, "Archive metadata changed during download")
    if rid != RID:
        require(result == refs[rid], "Historical archive reference changed")
    return result


def download_inputs(directory):
    verify_provenance()
    rows, refs = scope()
    directory.mkdir(mode=0o700, parents=False, exist_ok=False)
    evidence = [observe(row, directory, refs) for row in rows]
    with (directory / "references.json").open("x", encoding="utf-8") as handle:
        json.dump(evidence, handle, sort_keys=True)
    print("CORRECTED_1257_APPROVED_ARCHIVES_DOWNLOADED=PASS")


def compare(directory, output):
    require(os.geteuid() != 0 and not os.environ.get("GH_TOKEN")
            and not os.environ.get("GITHUB_TOKEN"), "Require unprivileged credential-free proof")
    head = require_reviewed_ancestry()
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
    with tempfile.TemporaryDirectory(prefix="cf-1257-reviewed-runtime-") as work:
        source_root = Path(work)
        export_reviewed_runtime(source_root)
        for row, proof in zip(rows, evidence, strict=True):
            snap = row["snapshot"]
            rid = snap["target_release_id"]
            path = directory / (rid + ".tar")
            require(proof["snapshot"] == snap and proof["downloaded_bytes_verified"] is True,
                    "Archive snapshot mismatch")
            if rid == RID:
                require(all(proof.get(key) == value for key, value in EXPECTED_METADATA.items()),
                        "New archive metadata changed")
            else:
                require(proof == prior[rid], "Historical archive reference changed")
            require(all(proof.get(k) == v for k, v in verify_download(path, row).items()),
                    "Independent byte evidence changed")
            result = historical_comparison(source_root, path, proof)
            require(result["relocation_equivalent"] is True
                    and result["pre_relocation_hashes_verified"] is True, "Corrected reconstruction failed")
            comparisons.append(result)
            print(json.dumps(result, sort_keys=True), flush=True)
    report = {"schema_version": 1, "mode": "corrected_1257_independent_archive_and_reconstruction",
              "reviewed_source": SOURCE, "audit_source": head, "build_run_id": BUILD_RUN,
              "approval_run_id": APPROVAL_RUN, "approval_workflow_sha": APPROVAL_SHA,
              "archive_run_id": ARCHIVE_RUN, "archive_workflow_sha": ARCHIVE_SHA,
              "verified": evidence, "runtime_comparisons": comparisons,
              "independent_github_bytes_observed": True,
              "long_path_reconstruction_verified": True,
              "actual_client_rollback_verified": False, "direct_forward_certified": False,
              "registry_write_authorized": False, "rotation_authorized": False,
              "publication_authorized": False, "deployment_authorized": False,
              "deletion_authorized": False, "promotion_authorized": False}
    with output.open("x", encoding="utf-8") as handle:
        json.dump(report, handle, sort_keys=True, indent=2)
        handle.write("\n")
    print(json.dumps(report, sort_keys=True))
    print("CORRECTED_1257_ARCHIVE_AND_LONG_PATH_RECONSTRUCTION=PASS_NOT_AUTHORIZED")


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
