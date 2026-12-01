"""Pinned legacy provenance for inventory reconciliation only.

These are not managed releases, compatibility edges, retention or rollback
authority. The independent archive workflow verifies approved TAR bytes and
the canonical manifest digest against the historical root observation.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re

PATH = Path(__file__).with_name("clientflow_historical_inventory_review.json")
SHA256 = "eef8230b0f1270070beccd8a0e42992b837626500129aaae8e5824a3353e31c2"
EXPECTED_SEQUENCES = (1244, 1246, 1247, 1248)


def load_historical_inventory(path=None):
    path = PATH if path is None else Path(path)
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 64 * 1024:
        raise ValueError("Historical inventory review missing")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != SHA256:
        raise ValueError("Historical inventory review digest differs")
    document = json.loads(raw)
    if (set(document) != {"schema_version", "purpose", "records"}
            or type(document["schema_version"]) is not int or document["schema_version"] != 1
            or document["purpose"] != "historical_inventory_only"
            or not isinstance(document["records"], list)):
        raise ValueError("Invalid historical inventory review")
    rows = document["records"]
    if tuple(row["snapshot"]["target_release_sequence"] for row in rows) != EXPECTED_SEQUENCES:
        raise ValueError("Historical inventory scope differs")
    result = {}
    for row in rows:
        snap = row["snapshot"]
        rid = snap["target_release_id"]
        if (set(row) != {"snapshot", "approval", "manifest_sha256"}
                or rid in result
                or rid != f"clientflow-{snap['target_version']}-seq-{snap['target_release_sequence']}"
                or not re.fullmatch(r"[a-f0-9]{64}", row["manifest_sha256"])):
            raise ValueError("Historical inventory identity differs")
        result[rid] = row
    return result
