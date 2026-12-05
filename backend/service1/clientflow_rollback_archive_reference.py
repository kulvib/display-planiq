"""Independent byte evidence for rollback, distinct from storage retention.

The release inventory is not authority to execute a downgrade. Evidence
binds immutable registrations to CI-downloaded archives. Retention and
rollout state may change without changing an approved release's identity.
New or modified registrations require a newly reviewed reference.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re

from .clientflow_retention_archive_reference import require, verified_rows

REFERENCE_PATH = Path(__file__).with_name("clientflow_rollback_archive_reference.json")
REFERENCE_SHA256 = "c37e0fb1750c5867cb93da8f834ef368788b4d50273da8d55c8a775f721d7307"
CORRECTION_REFERENCE_PATH = Path(__file__).with_name("clientflow_1257_rollback_archive_reference.stage.json")
CORRECTION_REFERENCE_SHA256 = "5666445987d8a4e0472ec61c11907a47f0600588b6e7a6b8f70b76ad23ec7f15"
CORRECTION_REGISTRY_SHA256 = "08feda652ea665a5ab50cbe4b4709e3aba674b57210e63aaca2434ecf7be2b2b"
PRIOR_REFERENCE_PATH = Path(__file__).with_name("clientflow_1255_rollback_archive_reference.stage.json")
PRIOR_REFERENCE_SHA256 = "bee7dfd3b300cfe675bc64e146a90f973f451bfcd101cd144f098f5e885e0a88"


def _load_reference(registry, path, digest):
    require(not path.is_symlink() and path.is_file()
            and path.stat().st_size <= 2_000_000, "Rollback archive reference missing")
    raw = path.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == digest,
            "Rollback archive reference digest differs")
    document = json.loads(raw)
    require(isinstance(document, dict) and set(document) == {
        "schema_version", "repository", "source_commit", "workflow_run_id",
        "workflow_job_id", "observed_at", "observed_registry_sha256", "verified"}
        and type(document["schema_version"]) is int and document["schema_version"] == 1
        and document["repository"] == "kulvib/display-planiq"
        and isinstance(document["source_commit"], str)
        and re.fullmatch(r"[a-f0-9]{40}", document["source_commit"])
        and isinstance(document["observed_registry_sha256"], str)
        and re.fullmatch(r"[a-f0-9]{64}", document["observed_registry_sha256"])
        and all(type(document[key]) is int and document[key] > 0
                for key in ("workflow_run_id", "workflow_job_id"))
        and isinstance(document["observed_at"], str), "Malformed rollback archive reference")
    # Validate all immutable records and approval identities against the live
    # registry, not merely a historical registry digest or a client's claim.
    verified_rows(registry, document["verified"])
    return document


def load_reference(registry):
    from .clientflow_rotation_planning import fingerprint
    if fingerprint(registry) == CORRECTION_REGISTRY_SHA256:
        # Never fallback from a missing/corrupt correction reference.
        return _load_reference(registry, CORRECTION_REFERENCE_PATH, CORRECTION_REFERENCE_SHA256)
    from .clientflow_fleet_review_chain import reference_for
    reviewed = reference_for(registry)
    if reviewed is not None:
        return reviewed
    return _load_reference(registry, REFERENCE_PATH, REFERENCE_SHA256)


def load_prior_1255_reference(registry):
    """Explicit historical comparison only; never fallback from a live error."""
    return _load_reference(registry, PRIOR_REFERENCE_PATH, PRIOR_REFERENCE_SHA256)


def verify_audit_rows(registry, audit, *, expected_ids):
    """CI-only comparison of freshly downloaded archive bytes."""
    expected = {r["snapshot"]["target_release_id"]: r for r in load_reference(registry)["verified"]}
    require(audit.get("repository") == "kulvib/display-planiq"
            and audit.get("independent_github_bytes_observed") is True
            and audit.get("deletion_authorized") is False
            and isinstance(audit.get("verified"), list)
            and set(expected_ids) <= set(expected),
            "Rollback archive audit authority differs")
    observed = audit["verified"]
    require(len(observed) == len(expected_ids)
            and {r["snapshot"]["target_release_id"] for r in observed} == set(expected_ids)
            and all(expected[r["snapshot"]["target_release_id"]] == r for r in observed),
            "Fresh rollback archive bytes differ from reviewed reference")
