#!/usr/bin/env python3
"""Read-only operator/CI entry point for the production archive transport."""
from __future__ import annotations

import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from service1.clientflow_managed_release_registry import load_registry  # noqa: E402
from service1.clientflow_retention_archive_reference import digest  # noqa: E402
from service1.clientflow_retention_live_archive import verify_live_archive  # noqa: E402


def main():
    registry = load_registry()
    ids = registry["retained_release_ids"]
    observation = verify_live_archive(registry, ids)
    print(json.dumps(observation.current_report(registry_sha256=digest(registry), required_ids=ids),
                     sort_keys=True))
    print("SERVER_LIVE_ARCHIVE_BYTES=PASS_NOT_AUTHORIZED")


if __name__ == "__main__":
    main()
