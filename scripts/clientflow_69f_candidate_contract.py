"""Exact offline build eligibility for the first forward qualification candidate.

This is not a registry registration, approval, activation or promotion. Keep
the currently closed 1251 standard and immutable 1252 installed target until
the physical recovery and formal acceptance are actually completed.
"""
from pathlib import Path
import hashlib
import json

CANDIDATE_VERSION = "1.4.3"
CANDIDATE_SEQUENCE = 1253
CANDIDATE_ID = "clientflow-1.4.3-seq-1253"
PINS = {
    "backend/service1/clientflow_release_catalog.json": "c3c98d8e30791483d1f5e5ade7a70dc96a732b8b69f7dc7440740c025c2d10a5",
    "backend/service1/clientflow_release_catalog_1251_closed.stage.json": "c3c98d8e30791483d1f5e5ade7a70dc96a732b8b69f7dc7440740c025c2d10a5",
    "backend/service1/clientflow_pilot_1251_approval.json": "2926a9d1bdb1d364616f11c44ef1aba43664e6107379eaa97562b31002cb6038",
    "backend/service1/clientflow_1251_archive_inventory.json": "521b32f00437fcc880fa9b05647b841ac33aee85786548bdb0311a59756d3cbc",
    "backend/service1/clientflow_pilot_1252_approval.json": "01e63fd2169795fd25379b918d5b23bdef5aeadb100b2f52fc45f7ef728df8fa",
    "backend/service1/clientflow_managed_release_registry.json": "26016fa5188ef86244ddba0d4e3e2dc9bd4252b885eebd7ecb09feab6ef5b1ad",
}


def verify_candidate_base(repo: Path):
    for name, digest in PINS.items():
        path = repo / name
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 2_000_000:
            raise ValueError("qualification_base_missing")
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError("qualification_base_changed")
    registry = json.loads((repo / "backend/service1/clientflow_managed_release_registry.json").read_bytes())
    if registry["active"] != {
        "source_release_id": "clientflow-1.4.1-seq-1251",
        "target_release_id": "clientflow-1.4.2-seq-1252",
        "revision": 3, "enabled": False,
    } or registry["retained_release_ids"] != [
        "clientflow-1.4.0-seq-1250", "clientflow-1.4.1-seq-1251", "clientflow-1.4.2-seq-1252",
    ]:
        raise ValueError("qualification_base_changed")
    if any(row["snapshot"]["target_release_sequence"] >= CANDIDATE_SEQUENCE for row in registry["releases"]):
        raise ValueError("qualification_identity_already_registered")
    trust = repo / "client/release/rollback-trust.json"
    if trust.is_symlink() or not trust.is_file() or trust.stat().st_size > 16384:
        raise ValueError("qualification_rollback_trust_changed")
    if json.loads(trust.read_bytes()) != {"schema_version": 1, "enabled": False, "keys": []}:
        raise ValueError("qualification_rollback_trust_changed")
    return "exact_closed_1252_base_for_unsigned_1253"
