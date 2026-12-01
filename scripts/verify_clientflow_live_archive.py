#!/usr/bin/env python3
"""Read-only operator/CI entry point for the production archive transport."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "backend")]

from scripts.verify_clientflow_managed_archive import reviewed_1254_archive_registry  # noqa: E402

from service1.clientflow_managed_release_registry import load_registry  # noqa: E402
from service1.clientflow_retention_archive_reference import digest  # noqa: E402
from service1.clientflow_retention_live_archive import verify_live_archive  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--historical-1254-review", action="store_true",
                        help="Exercise server transport on the exact historical reference only")
    args = parser.parse_args()
    registry = reviewed_1254_archive_registry() if args.historical_1254_review else load_registry()
    ids = registry["retained_release_ids"]
    if args.historical_1254_review:
        print("SERVER_ARCHIVE_REFERENCE_SCOPE=HISTORICAL_1254_NOT_LIVE_AUTHORITY")
    observation = verify_live_archive(registry, ids)
    print(json.dumps(observation.current_report(registry_sha256=digest(registry), required_ids=ids),
                     sort_keys=True))
    print("SERVER_LIVE_ARCHIVE_BYTES=PASS_NOT_AUTHORIZED")


if __name__ == "__main__":
    main()
