"""General closed successor planning with real archived evidence and 100 clients."""
from copy import deepcopy
import json
from pathlib import Path

import pytest

from scripts import review_clientflow_successor as review
from service1.clientflow_managed_release_registry import closed_managed_catalog
from service1.clientflow_rollback_archive_reference import load_reference
from service1.clientflow_closed_correction_planning import AUTHORITY_FLAGS

ROOT = Path(__file__).resolve().parents[2]


def inputs():
    from service1.clientflow_fleet_review_chain import base_registry
    registry = base_registry()
    evidence = json.loads(review.EVIDENCE.read_bytes())
    return registry, evidence, load_reference(registry)


def compile(registry, evidence, refs, **kw):
    return review.compile_review(evidence=evidence, registry=registry, archive_reference=refs, **kw)


def test_actual_closed_successor_observation_and_archive():
    registry, evidence, refs = inputs()
    plan = compile(registry, evidence, refs)
    assert plan["before"] == registry["retained_release_ids"]
    assert plan["after"] == ["clientflow-1.4.5-seq-1255",
                            "clientflow-1.4.7-seq-1257", "clientflow-1.4.8-seq-1258"]
    assert plan["outgoing"] == "clientflow-1.4.6-seq-1256"
    assert plan["required_staging_bytes"] == 291405824
    assert plan["proposed_control"]["revision"] == 8
    assert plan["fleet_count"] == 1
    assert len(plan["provisional_closed_edges"]) == 7
    assert plan["registry_draft"]["releases"][:-1] == registry["releases"]
    assert plan["registry_draft"]["transitions"][:len(registry["transitions"])] == registry["transitions"]
    assert plan["archive_reference_draft"][:-1] == refs["verified"]
    assert plan["registry_draft"]["active"]["enabled"] is False
    assert all(plan[key] is False for key in AUTHORITY_FLAGS)
    assert plan["ordinary_certified_sources"] == []
    assert plan["direct_forward_certified"] is False
    assert plan["projected_retention"]["archive_removal_candidates"] == []
    assert plan["fresh_live_execution_observation"] is False


@pytest.mark.parametrize("count", [1, 25, 50, 100])
def test_mixed_version_fleet_without_designated_client(count):
    registry, evidence, refs = inputs()
    obs = evidence["preflight"]
    sources = [p["source_release_id"] for p in evidence["matrix_pairs"]]
    seq = {r["snapshot"]["target_release_id"]: r["snapshot"]["target_release_sequence"]
           for r in registry["releases"]}
    # Synthetic arbitrary client IDs, mixed versions and offline status.
    installed = {str(1000+i): sources[i % len(sources)] for i in range(count)}
    obs["database"]["clients"] = {cid: {"release_id": rid,
        "evidence": "durable_installation", "online": int(cid) % 4 != 0}
        for cid, rid in installed.items()}
    obs["survey"]["installed"] = installed
    obs["survey"]["installed_high_water"] = {cid: seq[rid] for cid, rid in installed.items()}
    plan = compile(registry, evidence, refs)
    assert plan["fleet_count"] == count
    assert len(plan["online_client_ids"]) + len(plan["offline_client_ids"]) == count
    paths = plan["projected_retention"]["client_paths"]
    assert set(paths) == {int(cid) for cid in installed}
    assert all(paths[int(cid)]["path"] == [rid, plan["incoming"]["target_release_id"]]
               and paths[int(cid)]["execution_authorized"] is False for cid, rid in installed.items())
    assert len(plan["after"]) == 3 and not plan["projected_retention"]["blockers"]
    assert all(plan[key] is False for key in AUTHORITY_FLAGS)


@pytest.mark.parametrize("fault", ["missing_client", "unknown_source", "high_water",
    "wrong_digest", "matrix_missing", "matrix_duplicate", "archive_changed",
    "dependency", "capacity", "revoked", "authority"])
def test_invalid_evidence_never_yields_plan(fault):
    registry, evidence, refs = inputs()
    obs = evidence["preflight"]
    if fault == "missing_client":
        obs["survey"]["installed"] = {}
    elif fault == "unknown_source":
        obs["database"]["clients"]["3"]["release_id"] = "unknown"
        obs["survey"]["installed"]["3"] = "unknown"
    elif fault == "high_water":
        obs["survey"]["installed_high_water"]["3"] = 1258
    elif fault == "wrong_digest":
        evidence["matrix_pairs"][-1]["source_bundle_sha256"] = "0"*64
    elif fault == "matrix_missing":
        evidence["matrix_pairs"].pop()
    elif fault == "matrix_duplicate":
        evidence["matrix_pairs"].append(deepcopy(evidence["matrix_pairs"][-1]))
    elif fault == "archive_changed":
        evidence["archive_report"]["verified"][0]["manifest_sha256"] = "0"*64
    elif fault == "dependency":
        obs["database"]["required_artifacts"].append("clientflow-1.4.6-seq-1256")
    elif fault == "capacity":
        obs["available_bytes"] = 291405823
    elif fault == "revoked":
        obs["security_policy"]["revoked_release_ids"] = [obs["control"]["stable_release_id"]]
    elif fault == "authority":
        evidence["archive_report"]["deployment_authorized"] = True
    with pytest.raises(ValueError):
        compile(registry, evidence, refs)


def test_promoted_closed_standard_uses_same_successor_planner():
    registry, evidence, refs = inputs()
    obs = evidence["preflight"]
    stable = registry["active"]["target_release_id"]
    snap = obs["verified_render"][stable]
    obs["control"].update(stable_release_id=stable, stable_bundle_sha256=snap["bundle_sha256"],
                          revision=registry["active"]["revision"] + 1)
    obs["database"].update(stable_release_id=stable, required_artifacts=[stable],
                           control_revision=obs["control"]["revision"])
    plan = compile(registry, evidence, refs, catalog=closed_managed_catalog(registry, stable))
    assert plan["after"] == ["clientflow-1.4.6-seq-1256", stable, plan["incoming"]["target_release_id"]]
    assert plan["proposed_control"]["revision"] == obs["control"]["revision"] + 1
    assert plan["registry_draft"]["active"]["source_release_id"] == stable
    assert plan["registry_draft"]["active"]["enabled"] is False


def test_legacy_and_fleet_planners_coexist_without_database_imports():
    import subprocess
    import sys

    # A fresh interpreter blocks SQL/ORM dependencies rather than relying
    # on the test process's already loaded application modules.
    code = """
import sys
import importlib.abc

class DenyDatabaseImports(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in {'sqlmodel', 'sqlalchemy'}:
            raise AssertionError('Pure review imported database dependency: ' + fullname)

sys.meta_path.insert(0, DenyDatabaseImports())
from service1.clientflow_successor_planning import propose_successor
from service1.clientflow_fleet_successor_planning import compile_closed_successor
assert callable(propose_successor) and callable(compile_closed_successor)
"""
    import os
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(str(p) for p in (
        ROOT / "backend", ROOT / "client/release/lib", ROOT))
    subprocess.run([sys.executable, "-B", "-c", code], cwd=ROOT, env=env,
                   check=True, timeout=30)


def live_inputs():
    from service1.clientflow_managed_release_registry import release_record
    registry, evidence, refs = inputs()
    plan = compile(registry, evidence, refs)
    obs = evidence["preflight"]
    sources = [p["source_release_id"] for p in evidence["matrix_pairs"]]
    installed = {1000+i: sources[i % len(sources)] for i in range(100)}
    db = deepcopy(obs["database"])
    db["clients"] = {cid: {"evidence": "durable_installation", "release_id": rid,
                          "online": cid % 4 != 0} for cid, rid in installed.items()}
    survey = {"installed": installed, "installed_high_water": {
        cid: release_record(registry, rid)["snapshot"]["target_release_sequence"]
        for cid, rid in installed.items()}, "trusted_collection_required": True,
        "rotation_authorized": False, "deletion_authorized": False}
    archive = {row["snapshot"]["target_release_id"]: row["snapshot"]
               for row in evidence["archive_report"]["verified"]}
    return registry, plan, dict(database=db, survey=survey, verified_archive=archive,
        security_policy=obs["security_policy"], available_bytes=obs["available_bytes"])


def test_fresh_fleet_dependencies_allow_changed_complete_authenticated_inventory():
    from service1.clientflow_fleet_successor_planning import validate_live_fleet_dependencies
    registry, plan, kw = live_inputs()
    assert plan["fleet_count"] == 1
    result = validate_live_fleet_dependencies(registry, plan, **kw)
    assert result["fleet_count"] == 100
    assert result["fresh_dependencies_verified"] is True
    assert result["retained_ids"] == plan["after"]
    assert result["rotation_authorized"] is result["deployment_authorized"] is False


@pytest.mark.parametrize("fault", ["incomplete", "missing_report", "stale_revision",
    "dependency", "digest", "high_water", "unknown_source", "revoked", "capacity", "authority"])
def test_fresh_fleet_dependency_changes_fail_closed(fault):
    from service1.clientflow_fleet_successor_planning import validate_live_fleet_dependencies
    registry, plan, kw = live_inputs()
    if fault == "incomplete":
        kw["database"]["database_snapshot_complete"] = False
    elif fault == "missing_report":
        kw["survey"]["installed"].pop(1000)
    elif fault == "stale_revision":
        kw["database"]["control_revision"] -= 1
    elif fault == "dependency":
        kw["database"]["required_artifacts"].append(plan["outgoing"])
    elif fault == "digest":
        kw["verified_archive"][plan["outgoing"]] = {**kw["verified_archive"][plan["outgoing"]],
                                                  "bundle_sha256": "0"*64}
    elif fault == "high_water":
        kw["survey"]["installed_high_water"][1000] = plan["incoming"]["target_release_sequence"]
    elif fault == "unknown_source":
        kw["database"]["clients"][1000]["release_id"] = "unknown"
        kw["survey"]["installed"][1000] = "unknown"
    elif fault == "revoked":
        kw["security_policy"]["revoked_release_ids"] = [kw["survey"]["installed"][1000]]
    elif fault == "capacity":
        kw["available_bytes"] = plan["required_staging_bytes"] - 1
    elif fault == "authority":
        plan["rotation_authorized"] = True
    with pytest.raises(ValueError):
        validate_live_fleet_dependencies(registry, plan, **kw)


@pytest.mark.parametrize("count", [1, 25, 50, 100])
def test_reviewed_1259_successor_preserves_history_and_mixed_fleet(count):
    from service1.clientflow_fleet_review_chain import reviewed_chain
    from service1.clientflow_managed_release_registry import load_registry
    chain = reviewed_chain()
    assert len(chain) >= 2
    entry = chain[1]
    registry = entry["predecessor"]
    evidence = json.loads((ROOT / "backend/service1/clientflow_successor_1259_review.stage.json").read_bytes())
    obs = evidence["preflight"]
    sources = [p["source_release_id"] for p in evidence["matrix_pairs"]]
    seq = {r["snapshot"]["target_release_id"]: r["snapshot"]["target_release_sequence"]
           for r in registry["releases"]}
    installed = {str(1000+i): sources[i % len(sources)] for i in range(count)}
    obs["database"]["clients"] = {cid: {"release_id": rid,
        "evidence": "durable_installation", "online": int(cid) % 4 != 0}
        for cid, rid in installed.items()}
    obs["survey"]["installed"] = installed
    obs["survey"]["installed_high_water"] = {cid: seq[rid] for cid, rid in installed.items()}
    plan = compile(registry, evidence, chain[0]["reference"])
    assert plan["registry_draft"] == entry["review"]["registry_draft"]
    assert load_registry() == chain[-1]["review"]["registry_draft"]
    assert len(plan["provisional_closed_edges"]) == 8
    assert plan["fleet_count"] == count
    assert plan["after"] == ["clientflow-1.4.5-seq-1255",
        "clientflow-1.4.8-seq-1258", "clientflow-1.4.9-seq-1259"]
    assert plan["outgoing"] == "clientflow-1.4.7-seq-1257"
    assert plan["archive_reference_draft"][:-1] == chain[0]["reference"]["verified"]
    assert all(plan[key] is False for key in AUTHORITY_FLAGS)
    assert plan["projected_retention"]["archive_removal_candidates"] == []


@pytest.mark.parametrize("count", [1, 10, 50, 100])
def test_reviewed_1260_successor_preserves_exact_history_and_fleet(count):
    from service1.clientflow_fleet_review_chain import reviewed_chain
    chain = reviewed_chain()
    entry = next(item for item in chain if item["review"]["incoming"]["target_release_sequence"] == 1260)
    prior = next(item for item in chain if item["review"]["incoming"]["target_release_sequence"] == 1259)
    registry = entry["predecessor"]
    evidence = json.loads((ROOT / "backend/service1/clientflow_successor_1260_review.stage.json").read_bytes())
    original = compile(registry, evidence, prior["reference"])
    assert original["draft_registry_fingerprint"] == "2b8045fce7c876657d3f319ef27149103c3b0e760cf268ce31fea25764787b16"
    assert original["old_registry_fingerprint"] == "e43dcad40c91c552bbb39d390b5e51e1b75f7719a9fcc9d6e41b56d140ce74f4"
    assert original["after"] == ["clientflow-1.4.5-seq-1255",
        "clientflow-1.4.9-seq-1259", "clientflow-1.4.10-seq-1260"]
    assert original["outgoing"] == "clientflow-1.4.8-seq-1258"
    assert original["required_staging_bytes"] == 291457024
    assert original["proposed_control"]["revision"] == 10
    assert original["fleet_count"] == 1
    assert original["registry_draft"] == entry["review"]["registry_draft"]
    assert original["archive_reference_draft"][:-1] == prior["reference"]["verified"]
    assert len(original["provisional_closed_edges"]) == 9
    obs = evidence["preflight"]
    sources = [p["source_release_id"] for p in evidence["matrix_pairs"]]
    seq = {r["snapshot"]["target_release_id"]: r["snapshot"]["target_release_sequence"]
           for r in registry["releases"]}
    installed = {str(1000+i): sources[i % len(sources)] for i in range(count)}
    obs["database"]["clients"] = {cid: {"release_id": rid,
        "evidence": "durable_installation", "online": int(cid) % 4 != 0}
        for cid, rid in installed.items()}
    obs["survey"]["installed"] = installed
    obs["survey"]["installed_high_water"] = {cid: seq[rid] for cid, rid in installed.items()}
    plan = compile(registry, evidence, prior["reference"])
    assert plan["registry_draft"] == original["registry_draft"]
    assert plan["fleet_count"] == count
    assert plan["projected_retention"]["archive_removal_candidates"] == []
    assert all(plan[key] is False for key in AUTHORITY_FLAGS)
    assert plan["ordinary_certified_sources"] == []
    assert plan["direct_forward_certified"] is False
    assert plan["actual_client_rollback_verified"] is False
