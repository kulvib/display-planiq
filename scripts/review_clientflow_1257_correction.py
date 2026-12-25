#!/usr/bin/env python3
"""Compile the reviewed 1257 correction; CI observations never authorize execution."""
from __future__ import annotations

import argparse
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "backend")]

from service1.clientflow_closed_correction_planning import compile_closed_correction
from service1.clientflow_managed_release_registry import load_registry, release_record, require
from service1.clientflow_rotation_planning import fingerprint
from service1.clientflow_rollback_archive_reference import load_reference
from scripts.verify_clientflow_1257_archive import TARGET, RID

EVIDENCE = ROOT / "backend/service1/clientflow_1257_correction_evidence.stage.json"
EVIDENCE_SHA256 = "ac8b0c51ca4d720ea9c203f26dc075dfe6bdd914a8994783b7ff28d64f87f63c"
ARCHIVE_AUDIT_SHA = "347f1cfbdef68d6237509c90448c1d31c68550ca"
BASE = "clientflow-1.4.6-seq-1256"
STABLE = "clientflow-1.4.5-seq-1255"


def reviewed_inputs():
    require(EVIDENCE.is_file() and not EVIDENCE.is_symlink() and EVIDENCE.stat().st_size <= 200_000,
            "Missing correction observation")
    raw = EVIDENCE.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == EVIDENCE_SHA256, "Correction observation changed")
    doc = json.loads(raw)
    require(doc["schema_version"] == 1 and doc["mode"] == "historical_review_only"
            and doc["archive_run_id"] == 47516737122 and doc["archive_job_id"] == 145663848159
            and doc["production_smoke_run_id"] == 47517212947
            and doc["live_execution_authorized"] is False
            and doc["archive_report"]["audit_source"] == ARCHIVE_AUDIT_SHA,
            "Correction evidence provenance differs")
    return doc


def compare_archive_evidence(reviewed, observed):
    require(observed.get("mode") == reviewed["mode"]
            and all(observed.get(k) == reviewed[k] for k in (
                "reviewed_source", "build_run_id", "approval_run_id", "approval_workflow_sha",
                "archive_run_id", "archive_workflow_sha", "verified"))
            and observed.get("independent_github_bytes_observed") is True
            and observed.get("long_path_reconstruction_verified") is True
            and all(observed.get(k) is False for k in (
                "actual_client_rollback_verified", "direct_forward_certified", "registry_write_authorized",
                "rotation_authorized", "publication_authorized", "deployment_authorized",
                "deletion_authorized", "promotion_authorized")),
            "Correction archive evidence differs")
    before = reviewed["runtime_comparisons"]
    after = observed.get("runtime_comparisons", [])
    require(isinstance(after, list) and len(before) == len(after) == 3,
            "Incomplete runtime comparison")
    for left, right in zip(before, after, strict=True):
        require(all(right.get(k) == left[k] for k in (
            "release_id", "bundle_sha256", "different_entries", "different_entry_count",
            "normalized_script_rows", "relocated_runtime_sha256"))
            and right.get("relocation_equivalent") is True
            and right.get("pre_relocation_hashes_verified") is True
            and right.get("deletion_authorized") is False,
            "Corrected runtime comparison changed")


def pinned_1256_registry():
    """The immutable predecessor is independent of the currently loaded registry."""
    from scripts.verify_clientflow_managed_archive import (
        pinned_json, NEXT_ROTATION_DRAFT_FILE, NEXT_ROTATION_DRAFT_SHA256,
    )
    old = pinned_json(ROOT, NEXT_ROTATION_DRAFT_FILE, NEXT_ROTATION_DRAFT_SHA256)["new_registry"]
    require(fingerprint(old) == reviewed_inputs()["preflight"]["registry_fingerprint"],
            "Original reviewed registry changed")
    return old


def is_exact_corrective_successor(actual, old):
    """Recognize the exact closed correction only; never infer a wider successor."""
    if actual.get("active", {}).get("target_release_id") != RID:
        return False
    return actual == compile_review(registry=old)["registry_draft"]


def reviewed_1256_registry(actual):
    """Select historic review bytes, not a live operational registry override."""
    from service1.clientflow_fleet_review_chain import historical_base_for
    actual = historical_base_for(actual)
    old = pinned_1256_registry()
    require(actual == old or is_exact_corrective_successor(actual, old),
            "Runtime registry outside exact 1256/1257 review")
    return old


def compile_review(*, fresh_report=None, registry=None, archive_reference=None, catalog=None):
    doc = reviewed_inputs()
    observation = doc["preflight"]
    from service1.clientflow_fleet_review_chain import historical_base_for
    live = historical_base_for(load_registry()) if registry is None else None
    registry = pinned_1256_registry() if registry is None else deepcopy(registry)
    require(fingerprint(registry) == observation["registry_fingerprint"],
            "Original reviewed registry changed")
    reviewed = doc["archive_report"]
    compare_archive_evidence(reviewed, reviewed if fresh_report is None else fresh_report)
    from service1.clientflow_retention_archive_reference import verified_rows
    refs = (load_reference(registry) if archive_reference is None else archive_reference)["verified"]
    verified_rows(registry, refs)
    prior = {row["snapshot"]["target_release_id"]: row for row in refs}
    observed = {row["snapshot"]["target_release_id"]: row for row in reviewed["verified"]}
    require(set(observed) == {STABLE, BASE, RID}
            and observed[STABLE] == prior[STABLE] and observed[BASE] == prior[BASE]
            and observed[RID]["snapshot"] == TARGET["snapshot"],
            "Independent archive row differs")
    # Policy range is a proposed closed engineering binding, not ordinary
    # compatibility certification. Platform constraints match the frozen
    # 1257 release-input and executable Ubuntu 26.04 build proof.
    candidate = deepcopy(TARGET)
    source = release_record(registry, BASE)["release"]
    candidate["release"] = {**source, "release_id": RID, "revision": RID,
        "version": "1.4.7", "release_sequence": 1257,
        "min_current_version": "1.4.5", "max_current_version": "1.4.6"}
    db = deepcopy(observation["database"])
    db["clients"] = {int(cid): value for cid, value in db["clients"].items()}
    survey = deepcopy(observation["survey"])
    for key in ("installed", "installed_high_water"):
        survey[key] = {int(cid): value for cid, value in survey[key].items()}
    if catalog is None:
        # This compiler replays only the immutable 1256 -> 1257 correction.
        raw = (ROOT / "backend/service1/clientflow_release_catalog_1255_closed.stage.json").read_bytes()
        require(hashlib.sha256(raw).hexdigest() == "12a014761926a19b844c4b8f6541cb2b6fd3731ee2517ec38fee5102b006abf4",
                "Original correction catalog changed")
        catalog = json.loads(raw)
    plan = compile_closed_correction(registry, catalog=catalog, control=observation["control"],
        candidate=candidate, archive_rows=refs + [observed[RID]], database=db,
        verified_render=observation["verified_render"], survey=survey,
        security_policy=observation["security_policy"], available_bytes=observation["available_bytes"],
        designated_test_client=3)
    require(plan["required_staging_bytes"] == 291395584
            and plan["outgoing"] == "clientflow-1.4.4-seq-1254"
            and plan["after"] == [STABLE, BASE, RID],
            "Exact correction retention differs")
    require(live is None or live in (registry, plan["registry_draft"]),
            "Runtime registry outside exact correction review")
    return {**plan, "archive_run_id": doc["archive_run_id"],
            "archive_job_id": doc["archive_job_id"],
            "live_preflight_is_historical": True, "fresh_live_execution_observation": False,
            "local_inventory_preserved_in_review": observation["local_inventory"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fresh-archive-report", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    fresh = json.loads(args.fresh_archive_report.read_bytes()) if args.fresh_archive_report else None
    plan = compile_review(fresh_report=fresh)
    if args.output:
        with args.output.open("x", encoding="utf-8") as handle:
            json.dump(plan, handle, sort_keys=True, indent=2)
            handle.write("\n")
    print(json.dumps({"mode": plan["mode"], "before": plan["before"], "after": plan["after"],
        "current_control": plan["current_control"], "proposed_control": plan["proposed_control"],
        "draft_registry_fingerprint": plan["draft_registry_fingerprint"],
        "required_staging_bytes": plan["required_staging_bytes"],
        "live_preflight_is_historical": True, "rotation_authorized": False,
        "deployment_authorized": False}, sort_keys=True))
    print("CLOSED_CORRECTION_1257_REVIEW=PASS_NOT_AUTHORIZED")


if __name__ == "__main__":
    main()
