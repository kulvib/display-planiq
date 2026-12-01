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
RUNTIME_REFERENCE_PATH = Path(__file__).with_name("clientflow_retention_runtime_reference.json")
RUNTIME_REFERENCE_SHA256 = "12585cd98e4e57f98bc4546108a45c1a99190bf22cebfa6fc341dacec3f154c2"
RUNTIME_COMPARISON_SCHEMA = "clientflow-relocated-record-v1"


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


def load_runtime_reference(registry):
    archive = load_reference(registry)
    require(not RUNTIME_REFERENCE_PATH.is_symlink() and RUNTIME_REFERENCE_PATH.is_file()
            and RUNTIME_REFERENCE_PATH.stat().st_size <= 2_000_000, "Runtime reference missing")
    raw = RUNTIME_REFERENCE_PATH.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == RUNTIME_REFERENCE_SHA256, "Runtime reference digest differs")
    document = json.loads(raw)
    require(isinstance(document, dict) and set(document) == {"schema_version", "comparison_schema",
            "repository", "source_commit", "workflow_run_id", "workflow_job_id", "registry_sha256",
            "archive_reference_sha256", "verified"}
            and type(document["schema_version"]) is int and document["schema_version"] == 1
            and document["comparison_schema"] == RUNTIME_COMPARISON_SCHEMA
            and document["repository"] == archive["repository"]
            and document["registry_sha256"] == archive["registry_sha256"]
            and document["archive_reference_sha256"] == REFERENCE_SHA256,
            "Runtime reference authority differs")
    approved = verified_rows(registry, archive["verified"])
    rows = document["verified"]
    require(isinstance(rows, list) and len(rows) == len(approved), "Runtime reference coverage differs")
    seen = set()
    for row in rows:
        require(isinstance(row, dict) and set(row) == {"release_id", "bundle_sha256", "manifest_sha256",
            "source_tree_sha256", "record_path", "relocated_runtime_sha256", "normalized_script_rows",
            "pre_relocation_hashes_verified"}, "Malformed runtime reference")
        rid = row["release_id"]
        require(isinstance(rid, str) and rid in approved and rid not in seen,
                "Runtime reference release differs")
        expected = approved[rid]
        version = expected["snapshot"]["target_version"]
        require(row["bundle_sha256"] == expected["snapshot"]["bundle_sha256"]
                and row["manifest_sha256"] == expected["manifest_sha256"]
                and row["source_tree_sha256"] == expected["source_tree_sha256"]
                and isinstance(row["relocated_runtime_sha256"], str)
                and SHA.fullmatch(row["relocated_runtime_sha256"])
                and type(row["normalized_script_rows"]) is int and row["normalized_script_rows"] == 31
                and row["pre_relocation_hashes_verified"] is True
                and isinstance(row["record_path"], str)
                and re.fullmatch(r"lib/python[0-9]+\.[0-9]+/site-packages/clientflow_runtime-"
                                 + re.escape(version) + r"\.dist-info/RECORD", row["record_path"]),
                "Runtime reference provenance differs")
        seen.add(rid)
    return document


def require_fresh_runtime_match(registry, comparisons):
    reference = load_runtime_reference(registry)
    expected = {row["release_id"]: row for row in reference["verified"]}
    require(isinstance(comparisons, list) and len(comparisons) == len(expected),
            "Runtime reconstruction coverage differs")
    seen = set()
    for item in comparisons:
        rid = item.get("release_id")
        require(isinstance(rid, str) and rid in expected and rid not in seen,
                "Unexpected reconstructed release")
        row = expected[rid]
        require(item.get("bundle_sha256") == row["bundle_sha256"]
                and item.get("relocation_equivalent") is True
                and item.get("pre_relocation_hashes_verified") is True
                and item.get("relocated_runtime_sha256") == row["relocated_runtime_sha256"]
                and item.get("normalized_script_rows") == row["normalized_script_rows"]
                and item.get("different_entry_count") == len(item.get("different_entries", []))
                and set(item.get("different_entries", [])) <= {row["record_path"]}
                and item.get("deletion_authorized") is False,
                "Fresh reconstruction differs from reviewed runtime reference")
        seen.add(rid)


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
    runtime = load_runtime_reference(registry)
    runtime_rows = {row["release_id"]: row for row in runtime["verified"]}
    return {"mode": "reviewed_archive_reference", "repository": reference["repository"],
            "registry_sha256": reference["registry_sha256"], "reference_sha256": REFERENCE_SHA256,
            "observed_at": reference["observed_at"], "workflow_run_id": reference["workflow_run_id"],
            "verified": [rows[rid] for rid in sorted(required)],
            "runtime_reference": {"comparison_schema": runtime["comparison_schema"],
                "reference_sha256": RUNTIME_REFERENCE_SHA256,
                "archive_reference_sha256": REFERENCE_SHA256,
                "registry_sha256": runtime["registry_sha256"],
                "workflow_run_id": runtime["workflow_run_id"],
                "verified": [runtime_rows[rid] for rid in sorted(required)],
                "historical_client_runtime_verified": False, "deletion_authorized": False},
            "live_archive_availability_verified": False, "deletion_authorized": False}
