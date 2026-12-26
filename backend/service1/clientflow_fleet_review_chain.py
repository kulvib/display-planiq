"""Immutable append-only closed fleet review chain, independent of live state.

The base is a frozen historical registration, not a second live registry.
Each future entry is data (review evidence and its digest), never a
version-specific execution branch or a client identity rule.
"""
from __future__ import annotations

from copy import deepcopy
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re

from .clientflow_managed_release_registry import (
    closed_managed_catalog, require, validate_registry,
)
from .clientflow_rotation_planning import fingerprint
from .clientflow_retention_archive_reference import verified_rows

HERE = Path(__file__).resolve().parent
BASE = "clientflow_fleet_review_base.json"
BASE_SHA256 = "c67bfeb3b7bb4f6271476eb6737bd1d9dcf7193b4a4529e6a35e9f3ede204468"
# Append reviewed evidence, never replace an existing entry.
REVIEW_PINS = (
    ("clientflow_successor_review.stage.json",
     "a0e4a6dca5b0abd8becf33b7c6fe3c84402683cf9905791d4230d32ff21d66e0",
     "2026-12-05T19:06:03Z"),
    ("clientflow_successor_1259_review.stage.json",
     "6592a7a8297dd8019d8bcb9e02ebc5ed7aeecc2fbda78c4d965b3acf530ec516",
     "2026-12-06T13:22:00Z"),
    ("clientflow_successor_1260_review.stage.json",
     "87fbccdb042fe4a45a282218d57b7e9ff1131d9f36d61accf6abafe864120cf9",
     "2026-12-07T17:35:01Z"),
    ("clientflow_successor_1261_review.stage.json",
     "791c5ffbb64a6d012d9511419b3ee993e0898603ee30491a3a5da9f1f6283bd0",
     "2026-12-09T16:36:39Z"),
    ("clientflow_successor_1262_review.stage.json",
     "718dfe3a3d9869cac910043712d39e242216a91565d2c8647074324081253c9a",
     "2026-12-10T18:24:17Z"),
    ("clientflow_successor_1263_review.stage.json",
     "9aa973097ad32af3935b5665dc4b73651ae5ba5169522041a704cd55e499eda4",
     "2026-12-11T11:26:21Z"),
    ("clientflow_successor_1264_review.stage.json",
     "9cec7c41576a742bd56247e86bb7b2b24a6e62746b0a50660247640771f94b64",
     "2026-12-11T22:51:48Z"),
    ("clientflow_successor_1265_review.stage.json",
     "d7ebc0473dfd6667382294140279299ee11e3b946861d729498b2b749e50fff3",
     "2026-12-12T15:32:01Z"),
    ("clientflow_successor_1266_review.stage.json",
     "808012def2cdd343bf9772d05e287090eb998786c46315e7d06e97a431f6f8db",
     "2026-12-13T17:29:57Z"),
    ("clientflow_successor_1267_review.stage.json",
     "0e50f0a9a27387ecc03686b3816876500962dbdd12e30e15a553982e2624ad4c",
     "2026-12-14T20:13:26Z"),
    ("clientflow_successor_1268_review.stage.json",
     "c47deb2fc6daa0b038cf40946296052c4d94791200e3f36aec5b83d980341aa9",
     "2026-12-20T09:35:01Z"),
    ("clientflow_successor_1269_review.stage.json",
     "661825943904ece54c5442cb02245ad2d502b4d1574bb1b107aa48d65ce0a20b",
     "2026-12-20T13:50:47Z"),
    ("clientflow_successor_1270_review.stage.json",
     "9c5ccd7984b50c3eb3f1fa9b02d876f770d07bfcb110f4169a9abeb1d011c07e",
     "2026-12-21T17:18:59Z"),
    ("clientflow_successor_1271_review.stage.json",
     "b17ba37272271d9e0fc8930a8b3df45a50df26830416e03ba4b6ff7cbeda54fa",
     "2026-12-22T16:15:22Z"),
    ("clientflow_successor_1272_review.stage.json",
     "4e2c20a1e34b5420b08d8994a5cc062ceca457970ec95c4a70d450b08467b058",
     "2026-12-23T10:13:18Z"),
    ("clientflow_successor_1273_review.stage.json",
     "c708efda1ccc14803bf1511785373995d590d894c65162b8bc813972b98ea82c",
     "2026-12-23T21:22:41Z"),
    ("clientflow_successor_1274_review.stage.json",
     "845cb3912ce48c91cecaeacbb3b55a6c320e093a87af86e069cab341457918d6",
     "2026-12-26T19:49:55Z"),
)


def pinned_document(name, sha):
    require(isinstance(name, str) and re.fullmatch(r"[a-z0-9_]+(?:\.stage)?\.json", name)
            and isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{64}", sha),
            "Malformed fleet evidence pin")
    path = HERE / name
    require(not path.is_symlink() and path.is_file()
            and 0 < path.stat().st_size <= 2_000_000, "Missing fleet evidence")
    raw = path.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == sha, "Fleet evidence digest differs")
    return json.loads(raw)


@lru_cache(maxsize=1)
def _base_registry():
    return validate_registry(pinned_document(BASE, BASE_SHA256))


def base_registry():
    return deepcopy(_base_registry())


@lru_cache(maxsize=1)
def _reviewed_chain():
    from .clientflow_rollback_archive_reference import (
        _load_reference, CORRECTION_REFERENCE_PATH, CORRECTION_REFERENCE_SHA256,
    )
    from scripts.review_clientflow_successor import compile_review
    current = base_registry()
    reference = _load_reference(current, CORRECTION_REFERENCE_PATH, CORRECTION_REFERENCE_SHA256)
    history = []
    require(0 < len(REVIEW_PINS) <= 500
            and len({pin[0] for pin in REVIEW_PINS}) == len(REVIEW_PINS),
            "Invalid append-only fleet review chain")
    for name, sha, observed_at in REVIEW_PINS:
        evidence = pinned_document(name, sha)
        stable = evidence["preflight"]["control"]["stable_release_id"]
        catalog = closed_managed_catalog(current, stable)
        review = compile_review(evidence=evidence, registry=current,
                                archive_reference=reference, catalog=catalog)
        draft = review["registry_draft"]
        require(review["old_registry_fingerprint"] == fingerprint(current)
                and review["draft_registry_fingerprint"] == fingerprint(draft),
                "Fleet review chain discontinuity")
        report = evidence["archive_report"]
        reference = {"schema_version": 1, "repository": evidence["repository"],
                     "source_commit": report["audit_source"],
                     "workflow_run_id": evidence["archive_run_id"],
                     "workflow_job_id": evidence["archive_job_id"],
                     "observed_at": observed_at,
                     "observed_registry_sha256": fingerprint(current),
                     "verified": review["archive_reference_draft"]}
        verified_rows(draft, reference["verified"])
        history.append({"predecessor": current, "review": review, "reference": reference,
                        "approval_workflow_sha": report["approval_workflow_sha"],
                        "evidence_sha256": sha})
        current = draft
    return tuple(history)


def reviewed_chain():
    return deepcopy(_reviewed_chain())


def _exact_review_entry(registry_sha256):
    # The pinned history is already verified and cached per process. Do not
    # clone every historical registry merely to read one immutable field.
    matches = [entry for entry in _reviewed_chain()
               if entry["review"]["draft_registry_fingerprint"] == registry_sha256]
    require(len(matches) == 1, "Exact fleet review missing or ambiguous")
    return matches[0]


def reviewed_retained_release_ids(registry_sha256):
    """Immutable historical membership only, never current store authority."""
    return frozenset(_exact_review_entry(registry_sha256)
                     ["review"]["registry_draft"]["retained_release_ids"])


def reviewed_entry_for(registry_sha256):
    """Copy only the requested reviewed entry; private history never escapes."""
    return deepcopy(_exact_review_entry(registry_sha256))


def is_chain_extension(registry):
    base = _base_registry()
    rows = registry.get("releases", [])
    return (len(rows) > len(base["releases"])
            and rows[:len(base["releases"])] == base["releases"])


def reference_for(registry):
    if not is_chain_extension(registry):
        return None
    # Retention/control flags cannot change the approved archive identities.
    # An unreviewed extra or changed registration must never use a fallback.
    for entry in _reviewed_chain():
        if registry["releases"] == entry["review"]["registry_draft"]["releases"]:
            reference = deepcopy(entry["reference"])
            verified_rows(registry, reference["verified"])
            return reference
    raise ValueError("Unreviewed fleet archive registrations")


def approval_dispatch_for(row):
    """Match exact reviewed registration and return its approval dispatch."""
    if row["snapshot"]["target_release_sequence"] <= max(
            x["snapshot"]["target_release_sequence"] for x in _base_registry()["releases"]):
        return None
    for entry in _reviewed_chain():
        candidate = entry["review"]["registry_draft"]["releases"][-1]
        if candidate["snapshot"]["target_release_id"] == row["snapshot"]["target_release_id"]:
            require(candidate["snapshot"] == row["snapshot"]
                    and candidate["approval"] == row["approval"],
                    "Fleet archive approval differs")
            return entry["approval_workflow_sha"]
    return None


def historical_base_for(registry):
    """Exact closed descendants may be audited using immutable predecessor inputs."""
    if not is_chain_extension(registry):
        return registry
    for entry in _reviewed_chain():
        if registry == entry["review"]["registry_draft"]:
            return base_registry()
    raise ValueError("Unreviewed closed fleet registry")
