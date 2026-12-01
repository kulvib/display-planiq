#!/usr/bin/env python3
"""Measure historical runtime reproducibility, never grant retention authority."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import platform
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "backend"), str(ROOT / "client/release/lib")]

from scripts.verify_clientflow_managed_archive import (  # noqa: E402
    download, metadata, verify_download, reviewed_1254_archive_registry,
)
from service1.clientflow_managed_release_registry import load_registry  # noqa: E402
from service1.clientflow_retention_archive_reference import (  # noqa: E402
    load_reference, verified_rows, require_fresh_runtime_match,
)
from clientflow_release.local_retention import (  # noqa: E402
    reconstruct_runtime_reference, compare_reconstructed_runtimes, require,
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--historical-1254-review", action="store_true",
                        help="Measure the exact pinned historical review, not live registry authority")
    parser.add_argument("mode", choices=["download", "compare"])
    args = parser.parse_args()
    require(os.geteuid() != 0, "Runtime proof must run unprivileged")
    registry = reviewed_1254_archive_registry() if args.historical_1254_review else load_registry()
    reference = load_reference(registry)
    if args.historical_1254_review:
        print("RUNTIME_REFERENCE_SCOPE=HISTORICAL_1254_NOT_LIVE_AUTHORITY")
    references = verified_rows(registry, reference["verified"])
    selected = sorted(registry["releases"], key=lambda row: row["snapshot"]["target_release_sequence"])
    require(1 <= len(selected) <= 12, "Invalid reconstruction selection")
    if args.mode == "download":
        args.directory.mkdir(mode=0o700, parents=False, exist_ok=False)
        for row in selected:
            snap = row["snapshot"]
            rid = snap["target_release_id"]
            before = metadata(row)
            path = args.directory / (rid + ".tar")
            download(before["asset_id"], path, snap["bundle_size"])
            evidence = verify_download(path, row)
            require(metadata(row) == before and {
                **before, **evidence, "snapshot": snap, "downloaded_bytes_verified": True
            } == references[rid], "Downloaded runtime input differs from reviewed archive")
        print("RUNTIME_RECONSTRUCTION_INPUTS_VERIFIED=PASS")
        return
    require(not os.environ.get("GH_TOKEN") and not os.environ.get("GITHUB_TOKEN"),
            "Reconstruction must not receive archive API credentials")
    require(set(p.name for p in args.directory.iterdir()) ==
            {row["snapshot"]["target_release_id"] + ".tar" for row in selected},
            "Unexpected runtime proof input inventory")
    comparisons = []
    for row in selected:
        rid = row["snapshot"]["target_release_id"]
        path = args.directory / (rid + ".tar")
        first = reconstruct_runtime_reference(path, references[rid], include_file_inventory=True,
                                              include_relocation_evidence=True)
        second = reconstruct_runtime_reference(path, references[rid], include_file_inventory=True,
                                               include_relocation_evidence=True)
        comparison = compare_reconstructed_runtimes(first, second)
        comparisons.append(comparison)
        print(json.dumps(comparison, sort_keys=True), flush=True)
    print(json.dumps({"mode": "read_only_runtime_reconstruction_measurement",
        "platform": platform.platform(), "verified_releases": len(comparisons),
        "all_byte_identical": all(row["byte_identical_in_two_preparations"] for row in comparisons),
        "all_relocation_equivalent": all(row["relocation_equivalent"] for row in comparisons),
        "historical_client_runtime_verified": False, "deletion_authorized": False}, sort_keys=True))
    require(all(row["relocation_equivalent"] for row in comparisons),
            "Unexpected runtime difference beyond verified relocated metadata")
    require_fresh_runtime_match(registry, comparisons)
    print("RUNTIME_PINNED_REFERENCE_MATCH=PASS_NOT_AUTHORIZED")
    print("RUNTIME_RELOCATION_EQUIVALENCE=PASS_NOT_AUTHORIZED")
    print("RUNTIME_RECONSTRUCTION_MEASUREMENT=COMPLETE_NOT_AUTHORIZED")


if __name__ == "__main__":
    main()
