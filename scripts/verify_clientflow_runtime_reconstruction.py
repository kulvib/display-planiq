#!/usr/bin/env python3
"""Measure historical runtime reproducibility, never grant retention authority."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import platform
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "backend"), str(ROOT / "client/release/lib")]

from scripts.verify_clientflow_managed_archive import (  # noqa: E402
    download, registered_metadata, verify_download, reviewed_1254_archive_registry,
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
    parser.add_argument("--server-rollback-path-review",action="store_true",
                        help="Measure the exact retained 1255/1256 long-path reconstruction")
    parser.add_argument("mode", choices=["download", "compare"])
    args = parser.parse_args()
    require(os.geteuid() != 0, "Runtime proof must run unprivileged")
    registry = reviewed_1254_archive_registry() if args.historical_1254_review else load_registry()
    require(not (args.historical_1254_review and args.server_rollback_path_review),
            "Choose exactly one reconstruction scope")
    if args.server_rollback_path_review:
        from scripts.review_clientflow_1257_correction import reviewed_1256_registry
        registry = reviewed_1256_registry(registry)
        from service1.clientflow_rollback_archive_reference import load_reference as rollback_reference
        reference = rollback_reference(registry)
    else:
        reference = load_reference(registry)
    if args.historical_1254_review:
        print("RUNTIME_REFERENCE_SCOPE=HISTORICAL_1254_NOT_LIVE_AUTHORITY")
    references = verified_rows(registry, reference["verified"])
    selected = sorted(registry["releases"], key=lambda row: row["snapshot"]["target_release_sequence"])
    if args.server_rollback_path_review:
        require(registry["active"]["target_release_id"] == "clientflow-1.4.6-seq-1256",
                "Exact long-path review scope required")
        selected = [row for row in selected if row["snapshot"]["target_release_sequence"] in (1255,1256)]
        require(len(selected)==2,"Incomplete long-path review scope")
    require(1 <= len(selected) <= 12, "Invalid reconstruction selection")
    if args.mode == "download":
        args.directory.mkdir(mode=0o700, parents=False, exist_ok=False)
        for row in selected:
            snap = row["snapshot"]
            rid = snap["target_release_id"]
            before = registered_metadata(row)
            path = args.directory / (rid + ".tar")
            download(before["asset_id"], path, snap["bundle_size"])
            evidence = verify_download(path, row)
            require(registered_metadata(row) == before and {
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
        if args.server_rollback_path_review:
            # Exercise the actual distlib long-shebang branch using approved
            # wheel/runtime bytes, without mutating their source payload.
            with tempfile.TemporaryDirectory(prefix="clientflow-deep-rollback-"+("x"*140)+"-") as deep:
                require(len(os.fsencode(deep))>127,"Long-path proof did not exercise the boundary")
                second = reconstruct_runtime_reference(path,references[rid],
                    include_file_inventory=True,include_relocation_evidence=True,
                    workspace_parent=Path(deep))
        else:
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
    if args.server_rollback_path_review:
        print("SERVER_ROLLBACK_LONG_PATH_RECONSTRUCTION=PASS_NOT_AUTHORIZED")
    else:
        require_fresh_runtime_match(registry, comparisons)
        print("RUNTIME_PINNED_REFERENCE_MATCH=PASS_NOT_AUTHORIZED")
    print("RUNTIME_RELOCATION_EQUIVALENCE=PASS_NOT_AUTHORIZED")
    print("RUNTIME_RECONSTRUCTION_MEASUREMENT=COMPLETE_NOT_AUTHORIZED")


if __name__ == "__main__":
    main()
