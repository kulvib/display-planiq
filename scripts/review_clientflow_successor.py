#!/usr/bin/env python3
"""Compile a pinned, non-authorizing successor review from actual evidence."""
from __future__ import annotations

import argparse
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "backend")]

from service1.clientflow_managed_release_registry import load_registry, release_record, require
from service1.clientflow_rollback_archive_reference import load_reference
from service1.clientflow_rotation_planning import fingerprint
from service1.clientflow_fleet_successor_planning import compile_closed_successor, matrix_sources

EVIDENCE = ROOT / "backend/service1/clientflow_successor_review.stage.json"


def compile_review(*, evidence=None, registry=None, archive_reference=None, catalog=None):
    if evidence is None:
        require(EVIDENCE.is_file() and not EVIDENCE.is_symlink()
                and EVIDENCE.stat().st_size <= 2_000_000, "Missing successor evidence")
        evidence = json.loads(EVIDENCE.read_bytes())
    doc = deepcopy(evidence)
    require(doc["schema_version"] == 1 and doc["repository"] == "kulvib/display-planiq"
            and doc["live_execution_authorized"] is False
            and all(type(doc[k]) is int and doc[k] > 0 for k in (
                "archive_run_id", "archive_job_id", "matrix_run_id", "matrix_job_id")),
            "Invalid non-authorizing review evidence")
    obs, report = doc["preflight"], doc["archive_report"]
    if registry is None:
        registry = load_registry()
        if fingerprint(registry) != obs["registry_fingerprint"]:
            # Replay only an exact immutable predecessor from the reviewed
            # chain. Never use a later live registry as historical evidence.
            from service1.clientflow_fleet_review_chain import reviewed_chain
            matches = [entry["predecessor"] for entry in reviewed_chain()
                       if fingerprint(entry["predecessor"]) == obs["registry_fingerprint"]]
            require(len(matches) == 1, "Unknown historical successor predecessor")
            registry = matches[0]
    else:
        registry = deepcopy(registry)
    require(fingerprint(registry) == obs["registry_fingerprint"]
            and all(obs[k] is False for k in (
                "rotation_authorized", "deployment_authorized", "deletion_authorized")),
            "Observed predecessor differs")
    require(report["independent_github_bytes_observed"] is True
            and report["long_path_reconstruction_verified"] is True
            and report["matrix_run_id"] == doc["matrix_run_id"]
            and all(report[k] is False for k in (
                "actual_client_rollback_verified", "direct_forward_certified",
                "registry_write_authorized", "rotation_authorized", "publication_authorized",
                "deployment_authorized", "deletion_authorized", "promotion_authorized")),
            "Archive report is not non-authorizing evidence")
    refs = (load_reference(registry) if archive_reference is None else archive_reference)["verified"]
    prior = {row["snapshot"]["target_release_id"]: row for row in refs}
    observed = {row["snapshot"]["target_release_id"]: row for row in report["verified"]}
    new_ids = set(observed) - set(prior)
    require(len(new_ids) == 1 and len(observed) == len(report["verified"])
            and set(observed) == set(registry["retained_release_ids"]) | new_ids
            and all(observed[item] == prior[item] for item in registry["retained_release_ids"]),
            "Exact archive report coverage differs")
    incoming = observed[next(iter(new_ids))]
    snap = incoming["snapshot"]
    require(snap["source_commit"] == report["reviewed_source"]
            and snap["target_release_id"] not in prior
            and incoming["approval_run_id"] == report["approval_run_id"],
            "Successor approval provenance differs")
    comparisons = report["runtime_comparisons"]
    require(isinstance(comparisons, list) and len(comparisons) == len(observed)
            and {row["release_id"] for row in comparisons} == set(observed)
            and all(row["bundle_sha256"] == observed[row["release_id"]]["snapshot"]["bundle_sha256"]
                    and row["relocation_equivalent"] is True
                    and row["pre_relocation_hashes_verified"] is True
                    and row["deletion_authorized"] is False for row in comparisons),
            "Runtime reconstruction evidence differs")
    # Approval metadata comes from the immutable approved archive and its
    # recorded canonical build/approval evidence, not a client request.
    approval = doc["candidate_approval"]
    require(approval["approval_run_id"] == incoming["approval_run_id"]
            and approval["github_release_tag"] == incoming["tag"],
            "Successor approval metadata differs")
    sources = matrix_sources(registry, snap, doc["matrix_pairs"], obs["security_policy"])
    require(sources, "No reviewed sources")
    release = deepcopy(release_record(registry, registry["active"]["target_release_id"])["release"])
    release.update(release_id=snap["target_release_id"], revision=snap["target_release_id"],
        version=snap["target_version"], release_sequence=snap["target_release_sequence"],
        min_current_version=release_record(registry, sources[0])["snapshot"]["target_version"],
        max_current_version=release_record(registry, sources[-1])["snapshot"]["target_version"])
    candidate = {"snapshot": snap, "approval": approval, "release": release}
    db = obs["database"]
    db["clients"] = {int(cid): row for cid, row in db["clients"].items()}
    survey = obs["survey"]
    for key in ("installed", "installed_high_water"):
        survey[key] = {int(cid): value for cid, value in survey[key].items()}
    if catalog is None:
        # Archived planning evidence belongs to its original stable catalog.
        # The live general review supplies its actual catalog explicitly.
        raw = (ROOT / "backend/service1/clientflow_release_catalog_1255_closed.stage.json").read_bytes()
        require(hashlib.sha256(raw).hexdigest() == "12a014761926a19b844c4b8f6541cb2b6fd3731ee2517ec38fee5102b006abf4",
                "Original successor catalog changed")
        catalog = json.loads(raw)
    plan = compile_closed_successor(registry, catalog=catalog, control=obs["control"],
        candidate=candidate, archive_rows=refs + [incoming], database=db,
        verified_render=obs["verified_render"], survey=survey,
        security_policy=obs["security_policy"], available_bytes=obs["available_bytes"],
        preparation_pairs=doc["matrix_pairs"])
    return {**plan, "archive_run_id": doc["archive_run_id"], "matrix_run_id": doc["matrix_run_id"],
            "live_preflight_is_historical": True, "fresh_live_execution_observation": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    plan = compile_review()
    if args.output:
        with args.output.open("x", encoding="utf-8") as handle:
            json.dump(plan, handle, sort_keys=True, indent=2)
            handle.write("\n")
    print(json.dumps({key: plan[key] for key in (
        "mode", "before", "after", "incoming", "outgoing", "fleet_count",
        "draft_registry_fingerprint", "proposed_control", "required_staging_bytes",
        "rotation_authorized", "deployment_authorized", "deletion_authorized")}, sort_keys=True))
    print("CLOSED_FLEET_SUCCESSOR_REVIEW=PASS_NOT_AUTHORIZED")


if __name__ == "__main__":
    main()
