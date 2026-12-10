#!/usr/bin/env python3
"""Replay pinned, previously verified historical inventory receipts with fresh archive bytes.

Actions run records are not a permanent archive. Historical inventory only:
never use this path for managed release approval, compatibility or authority.
"""
from pathlib import Path
import json
import re
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "backend")]

from scripts import verify_clientflow_managed_archive as archive  # noqa: E402
from service1.clientflow_historical_inventory import load_historical_inventory  # noqa: E402

RECEIPT_PATH = "scripts/evidence/clientflow_historical_archive_receipts_20261209.json"
RECEIPT_SHA256 = "200f76a44e51e5b0a095650646117c872c7baa8c17ab974df31c918a9941742d"
DENIED_AUTHORITY = ("deletion_authorized", "deployment_authorized",
                    "publication_authorized", "registry_write_authorized", "rotation_authorized")


def receipts(root=ROOT):
    doc = archive.pinned_json(root, RECEIPT_PATH, RECEIPT_SHA256)
    archive.require(set(doc) == {"schema_version", "repository", "source_commit", "workflow",
                                "run_id", "job_id", "observed_at", "report"}
                    and doc["schema_version"] == 1 and doc["repository"] == archive.REPOSITORY
                    and doc["workflow"] == ".github/workflows/release-archive-audit.yml"
                    and doc["source_commit"] == "bcf6534972c9a2278fc3c00f03423210d127d684"
                    and doc["run_id"] == 48351818970 and doc["job_id"] == 148474159415,
                    "Historical receipt provenance differs")
    report = doc["report"]
    archive.require(set(report) == {*DENIED_AUTHORITY, "mode", "verified"}
                    and report["mode"] == "read_only_historical_inventory_archive"
                    and all(report[key] is False for key in DENIED_AUTHORITY),
                    "Historical receipt must not authorize execution")
    rows = load_historical_inventory(root / "backend/service1/clientflow_historical_inventory_review.json")
    archive.require(isinstance(report["verified"], list) and len(report["verified"]) == len(rows),
                    "Historical receipt inventory differs")
    result = {}
    for rid, proof in zip(rows, report["verified"], strict=True):
        row = rows[rid]
        archive.require(set(proof) == {"approval_run_id", "asset_id", "downloaded_bytes_verified",
                                      "github_release_id", "manifest_sha256", "snapshot",
                                      "source_tree_sha256", "tag"}
                        and proof["snapshot"] == row["snapshot"]
                        and proof["approval_run_id"] == row["approval"]["approval_run_id"]
                        and proof["tag"] == row["approval"]["github_release_tag"]
                        and proof["manifest_sha256"] == row["manifest_sha256"]
                        and proof["downloaded_bytes_verified"] is True
                        and re.fullmatch(r"[a-f0-9]{64}", proof["source_tree_sha256"])
                        and all(type(proof[k]) is int and proof[k] > 0
                                for k in ("asset_id", "github_release_id")),
                        "Historical receipt identity differs")
        result[rid] = (row, proof)
    return result


def current_archive_identity(row, proof, get):
    snap = row["snapshot"]
    tag = proof["tag"]
    prefix = f"repos/{archive.REPOSITORY}"
    release = get(f"{prefix}/releases/tags/{tag}")
    archive.require(release.get("draft") is False
                    and release.get("id") == proof["github_release_id"],
                    "Historical GitHub release identity changed")
    asset = archive.verify_release(release, expected_tag=tag,
        expected_asset_name=f"clientflow-approved-{snap['target_version']}-{snap['target_release_sequence']}.tar",
        expected_source_sha=snap["source_commit"], expected_sha256=snap["bundle_sha256"],
        expected_size=snap["bundle_size"])
    archive.require(asset["asset_id"] == proof["asset_id"], "Historical asset identity changed")
    ref = get(f"{prefix}/git/ref/tags/{tag}")
    archive.require(ref.get("ref") == f"refs/tags/{tag}"
                    and ref.get("object", {}).get("type") == "commit"
                    and ref["object"].get("sha") == snap["source_commit"],
                    "Historical tag identity changed")
    return asset["asset_id"]


def review(root=ROOT, *, get=archive.api, fetch=archive.download):
    verified = []
    with tempfile.TemporaryDirectory(prefix="clientflow-historical-receipts-") as directory:
        for rid, (row, proof) in receipts(root).items():
            print("HISTORICAL_ARCHIVE_VERIFY=" + rid, flush=True)
            asset = current_archive_identity(row, proof, get)
            path = Path(directory) / (rid + ".tar")
            try:
                fetch(asset, path, row["snapshot"]["bundle_size"])
                actual = archive.verify_download(path, row)
                archive.require(actual == {key: proof[key] for key in
                                          ("source_tree_sha256", "manifest_sha256")},
                                "Fresh archive differs from historical receipt")
                archive.require(current_archive_identity(row, proof, get) == asset,
                                "Historical archive identity changed during verification")
                verified.append({**proof, "approval_provenance": "pinned_prior_successful_audit",
                                 "fresh_archive_bytes_verified": True})
            finally:
                path.unlink(missing_ok=True)
    return {"mode": "read_only_historical_inventory_receipt_replay", "verified": verified,
            **dict.fromkeys(DENIED_AUTHORITY, False)}


def main():
    try:
        print(json.dumps(review(), indent=2, sort_keys=True))
        print("PHASE_69_HISTORICAL_ARCHIVE_RECEIPTS=PASS")
        return 0
    except Exception as exc:
        # Never disclose raw subprocess or API responses.
        print("PHASE_69_HISTORICAL_ARCHIVE_RECEIPTS=STOP:" + type(exc).__name__, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
