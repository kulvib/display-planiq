"""Reviewed archive reference from successful independent CI download.

This source-controlled observation is not live availability, a signature,
or execution authority. Reverify exact archive bytes in CI. Do not fetch
GitHub on routine updater requests or accept archive evidence from clients.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re

from .clientflow_managed_release_registry import validate_registry

REFERENCE_PATH = Path(__file__).with_name("clientflow_retention_archive_reference.json")
REFERENCE_SHA256 = "e8db56c593b3adf833eb3f28324d1e6dfd52de13029f89939c6b778cf7411530"
SHA = re.compile(r"[a-f0-9]{64}")


class ArchiveReferenceDenied(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise ArchiveReferenceDenied(reason)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=True, allow_nan=False).encode()).hexdigest()


def verified_rows(registry, rows):
    validate_registry(registry)
    registered = {row["snapshot"]["target_release_id"]: row for row in registry["releases"]}
    require(isinstance(rows, list) and len(rows) == len(registered), "Archive reference coverage differs")
    output = {}
    for row in rows:
        require(isinstance(row, dict) and set(row) == {"approval_run_id", "asset_id",
                "downloaded_bytes_verified", "github_release_id", "manifest_sha256",
                "snapshot", "source_tree_sha256", "tag"} and isinstance(row["snapshot"], dict),
                "Malformed archive reference row")
        rid = row["snapshot"].get("target_release_id")
        require(isinstance(rid, str) and rid in registered and rid not in output,
                "Archive reference release differs")
        expected = registered[rid]
        require(row["snapshot"] == expected["snapshot"]
                and row["approval_run_id"] == expected["approval"]["approval_run_id"]
                and row["tag"] == expected["approval"]["github_release_tag"]
                and row["downloaded_bytes_verified"] is True
                and all(type(row[key]) is int and row[key] > 0
                        for key in ("asset_id", "github_release_id", "approval_run_id"))
                and all(isinstance(row[key], str) and SHA.fullmatch(row[key])
                        for key in ("manifest_sha256", "source_tree_sha256")),
                "Archive reference provenance differs")
        output[rid] = deepcopy(row)
    require(len({row["asset_id"] for row in output.values()}) == len(registered),
            "Duplicate archive reference asset")
    return output


def load_reference(registry):
    require(not REFERENCE_PATH.is_symlink() and REFERENCE_PATH.is_file()
            and REFERENCE_PATH.stat().st_size <= 2_000_000, "Archive reference missing")
    raw = REFERENCE_PATH.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == REFERENCE_SHA256, "Archive reference digest differs")
    document = json.loads(raw)
    require(isinstance(document, dict) and set(document) == {"schema_version", "repository",
            "source_commit", "workflow_run_id", "workflow_job_id", "observed_at",
            "source_registry_fingerprint", "registry_sha256", "verified"}
            and type(document["schema_version"]) is int and document["schema_version"] == 1
            and document["repository"] == "kulvib/display-planiq"
            and document["registry_sha256"] == digest(registry), "Archive reference registry differs")
    verified_rows(registry, document["verified"])
    return document


def require_fresh_ci_match(registry, audit):
    """Called only by independent CI after the actual archive downloads."""
    reference = load_reference(registry)
    require(audit.get("mode") == "read_only_github_archive_verification"
            and audit.get("repository") == reference["repository"]
            and audit.get("independent_github_bytes_observed") is True
            and audit.get("deletion_authorized") is False
            and verified_rows(registry, audit.get("verified")) ==
                verified_rows(registry, reference["verified"]),
            "Fresh CI archive bytes differ from reviewed reference")


def preflight_reference(registry, inventory, required_ids):
    reference = load_reference(registry)
    rows = verified_rows(registry, reference["verified"])
    required = set(required_ids)
    require(len(required) == 3 and required <= set(rows), "Exact three-release reference required")
    observed = {row["target_release_id"]: row for row in inventory.model_dump()["records"]}
    require(required <= set(observed), "Archive reference inventory incomplete")
    for rid in required:
        require(observed[rid]["manifest_sha256"] == rows[rid]["manifest_sha256"]
                and {key: value for key, value in observed[rid].items() if key != "manifest_sha256"}
                    == rows[rid]["snapshot"], "Local inventory differs from archive reference")
    return {"mode": "reviewed_archive_reference", "repository": reference["repository"],
            "registry_sha256": reference["registry_sha256"], "reference_sha256": REFERENCE_SHA256,
            "observed_at": reference["observed_at"], "workflow_run_id": reference["workflow_run_id"],
            "verified": [rows[rid] for rid in sorted(required)],
            "live_archive_availability_verified": False, "deletion_authorized": False}
