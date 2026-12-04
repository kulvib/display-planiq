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


# Reviewed successor build base, not a release approval. Preserve the earlier
# 1253 predicate for historical source/handoff regression tests.
SUCCESSOR_VERSION = "1.4.4"
SUCCESSOR_SEQUENCE = 1254
SUCCESSOR_ID = "clientflow-1.4.4-seq-1254"
SUCCESSOR_PINS = {
    **PINS,
    "backend/service1/clientflow_release_catalog.json": "5637e0c5de50c0310da4a2b4a3af150156a3903c452acdd5da2883e26e968c9c",
    "backend/service1/clientflow_managed_release_registry.json": "607576b7fa1a10392e7f80886faf9509ead9862210092609b7dc9d52de58b6fa",
    # Include the exact reviewed permanent recovery/controller implementation,
    # not the older immutable 1252 or 1253 controller.
    "client/release/lib/clientflow_release/update_controller.py": "6357dad5ed3ea8f36ee5676e9a340c82b51abfed4529fa1fc6119f4cabb302c1",
    "client/libexec/qualification-health-guard.py": "9472be3c453004a5995293dfed27cc7d9d17d9aaf4058ed4888ab5e695f02156",
    "client/release/rollback-trust.json": "8d193ee28a9b9ca2531f798bf98638c3baba031ad6c565349e3445fb1ac4ebb4",
}


def verify_successor_base(repo: Path):
    for name, digest in SUCCESSOR_PINS.items():
        path = repo / name
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 2_000_000:
            raise ValueError("successor_base_missing")
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError("successor_base_changed")
    registry = json.loads((repo / "backend/service1/clientflow_managed_release_registry.json").read_bytes())
    if registry["active"] != {
        "source_release_id": "clientflow-1.4.1-seq-1251",
        "target_release_id": "clientflow-1.4.2-seq-1252",
        "revision": 3, "enabled": False,
    } or registry["retained_release_ids"] != [
        "clientflow-1.4.0-seq-1250", "clientflow-1.4.1-seq-1251", "clientflow-1.4.2-seq-1252",
    ]:
        raise ValueError("successor_registry_changed")
    if max(row["snapshot"]["target_release_sequence"] for row in registry["releases"]) != 1253:
        raise ValueError("successor_high_water_changed")
    if {"source_release_id": "clientflow-1.4.2-seq-1252",
        "target_release_id": "clientflow-1.4.3-seq-1253",
        "revision": 4} not in registry["transitions"]:
        raise ValueError("historical_qualification_missing")
    return "exact_promoted_closed_1252_base_for_unsigned_1254"

# Ordinary next release. The legacy selector remains closed and all existing
# approved records stay immutable. The new trust bytes must equal the
# separately prepared public trust, never an environment-supplied key.
ORDINARY_VERSION = "1.4.5"
ORDINARY_SEQUENCE = 1255
ORDINARY_ID = "clientflow-1.4.5-seq-1255"
ORDINARY_PINS = {
    "backend/service1/clientflow_release_catalog.json":
        "5637e0c5de50c0310da4a2b4a3af150156a3903c452acdd5da2883e26e968c9c",
    "backend/service1/clientflow_managed_release_registry.json":
        "096271a727fa6ca20753dc5ce2148b63ca7589a894a6f4aa17230ea6c687f8a5",
    "backend/service1/clientflow_1254_successor_approval.json":
        "60bdbee5048af890443d3a26e20c436803bb9c5e2ed0f2cc8338ef44adddc055",
    "backend/service1/clientflow_release_security_policy.json":
        "62a61611734242b6b81ccec25d6027c93545c5ffe95bb18ca6cf431e2d250d90",
    "client/release/rollback-trust.next.json":
        "7b3a3810344e33978b90427702c7fd7e367e062ca943c215679606791c5551cc",
    "client/release/lib/clientflow_release/update_controller.py":
        "25e51130267c9b5b7c0328c63cd1cbcaba2b8e19e7647b8cf589a7385f307f4b",
    "client/release/lib/clientflow_release/transaction.py":
        "d45e8f0a90e1cb4a46ed210db5a372cf015848520722bbb98aca9a06f2e8ee68",
    "client/runtime/clientflow_runtime/stable_system_runtime.py":
        "5acbca0173bdb389086ace3a36bb135be33363756a30ceed2a60d282ce2f189b",
    "client/release/rollback-trust.json":
        "7b3a3810344e33978b90427702c7fd7e367e062ca943c215679606791c5551cc",
}


def verify_ordinary_base(repo: Path):
    for name, digest in ORDINARY_PINS.items():
        path = repo / name
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 2_000_000:
            raise ValueError("ordinary_base_missing")
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError("ordinary_base_changed")
    version = (repo / "client/VERSION").read_text(encoding="ascii").strip()
    inputs = json.loads((repo / "client/release/release-input.json").read_bytes())
    if version != ORDINARY_VERSION or inputs != {
        "schema_version": 1, "release_sequence": ORDINARY_SEQUENCE,
        "minimum_ubuntu_lts": "26.04", "architecture": "amd64",
        "runtime_python": "3.13.14",
    } or type(inputs["release_sequence"]) is not int or type(inputs["schema_version"]) is not int:
        raise ValueError("ordinary_source_identity_changed")
    registry = json.loads((repo / "backend/service1/clientflow_managed_release_registry.json").read_bytes())
    if registry["active"] != {
        "source_release_id": "clientflow-1.4.2-seq-1252",
        "target_release_id": "clientflow-1.4.4-seq-1254",
        "revision": 4, "enabled": False,
    } or registry["retained_release_ids"] != [
        "clientflow-1.4.1-seq-1251", "clientflow-1.4.2-seq-1252", "clientflow-1.4.4-seq-1254",
    ] or registry["archived_qualification_ids"] != ["clientflow-1.4.3-seq-1253"]:
        raise ValueError("ordinary_registry_changed")
    if max(row["snapshot"]["target_release_sequence"] for row in registry["releases"]) != 1254:
        raise ValueError("ordinary_high_water_changed")
    approval = json.loads((repo / "backend/service1/clientflow_1254_successor_approval.json").read_bytes())
    if [row for row in registry["releases"] if row["snapshot"]["target_release_sequence"] == 1254] != [approval]:
        raise ValueError("ordinary_predecessor_approval_changed")
    return "exact_closed_1254_base_for_unapproved_1255"



# General successor build from the exact registered, closed 1255 transition.
# The current stable catalog remains 1254. This is build eligibility only.
HISTORICAL_GENERAL_VERSION = "1.4.6"
HISTORICAL_GENERAL_SEQUENCE = 1256
HISTORICAL_GENERAL_ID = "clientflow-1.4.6-seq-1256"
GENERAL_PINS = {
    "backend/service1/clientflow_release_catalog.json":
        "cb3785ea4e347f023f169207496b39f34babb09556880947a8294b11eb108757",
    "backend/service1/clientflow_managed_release_registry.json":
        "d65b7c949babdf5fe659439f355859383d0e91136cffc6d5abc80483a9f4a527",
    "backend/service1/clientflow_1254_successor_approval.json":
        "60bdbee5048af890443d3a26e20c436803bb9c5e2ed0f2cc8338ef44adddc055",
    "backend/service1/clientflow_1255_successor_approval.json":
        "18d8cf2183add881b11aadff55adff0db460f73514234cc3b78425cc5f702689",
    "backend/service1/clientflow_release_security_policy.json":
        "62a61611734242b6b81ccec25d6027c93545c5ffe95bb18ca6cf431e2d250d90",
    "client/release/rollback-trust.next.json":
        "7b3a3810344e33978b90427702c7fd7e367e062ca943c215679606791c5551cc",
    "client/release/rollback-trust.json":
        "7b3a3810344e33978b90427702c7fd7e367e062ca943c215679606791c5551cc",
    "client/release/lib/clientflow_release/update_controller.py":
        "5b832373451f8d9791c8f8d2300ce6142b8058946e0045bd93850b605a98f800",
    "client/release/lib/clientflow_release/transaction.py":
        "37a17c2c2074bb28b10ceb20066714cc5d675cbb328dc16881272b9b47149f71",
    "client/runtime/clientflow_runtime/stable_system_runtime.py":
        "5acbca0173bdb389086ace3a36bb135be33363756a30ceed2a60d282ce2f189b",
}


def verify_general_base(repo: Path):
    for name, digest in GENERAL_PINS.items():
        path = repo / name
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 2_000_000:
            raise ValueError("general_base_missing")
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError("general_base_changed")
    version = (repo / "client/VERSION").read_text(encoding="ascii").strip()
    inputs = json.loads((repo / "client/release/release-input.json").read_bytes())
    if version != HISTORICAL_GENERAL_VERSION or inputs != {
        "schema_version": 1, "release_sequence": HISTORICAL_GENERAL_SEQUENCE,
        "minimum_ubuntu_lts": "26.04", "architecture": "amd64",
        "runtime_python": "3.13.14",
    } or type(inputs["release_sequence"]) is not int or type(inputs["schema_version"]) is not int:
        raise ValueError("general_source_identity_changed")
    registry = json.loads((repo / "backend/service1/clientflow_managed_release_registry.json").read_bytes())
    if registry["active"] != {
        "source_release_id": "clientflow-1.4.4-seq-1254",
        "target_release_id": "clientflow-1.4.5-seq-1255",
        "revision": 5, "enabled": False,
    } or registry["retained_release_ids"] != [
        "clientflow-1.4.2-seq-1252", "clientflow-1.4.4-seq-1254", "clientflow-1.4.5-seq-1255",
    ] or registry["archived_qualification_ids"] != ["clientflow-1.4.3-seq-1253"]:
        raise ValueError("general_registry_changed")
    if max(row["snapshot"]["target_release_sequence"] for row in registry["releases"]) != 1255:
        raise ValueError("general_high_water_changed")
    approval = json.loads((repo / "backend/service1/clientflow_1255_successor_approval.json").read_bytes())
    if [row for row in registry["releases"] if row["snapshot"]["target_release_sequence"] == 1255] != [approval]:
        raise ValueError("general_predecessor_approval_changed")
    return "exact_closed_1254_standard_registered_1255_for_unapproved_1256"


# Corrected ordinary candidate: build eligibility only, over the exact closed
# 1255 selector and registered 1256. Historical 1256 build pins stay unchanged.
# GENERAL_VERSION/SEQUENCE are the shared current source-stage test identity.
GENERAL_VERSION = "1.4.7"
GENERAL_SEQUENCE = 1257
GENERAL_ID = "clientflow-1.4.7-seq-1257"
CORRECTED_PINS = {
    "backend/service1/clientflow_release_catalog.json":
        "12a014761926a19b844c4b8f6541cb2b6fd3731ee2517ec38fee5102b006abf4",
    "backend/service1/clientflow_managed_release_registry.json":
        "86169c5b4d152a1ef50d914db77f317a8d2bd84cac73372bf6e19cc932fb9cb2",
    "backend/service1/clientflow_1254_successor_approval.json":
        "60bdbee5048af890443d3a26e20c436803bb9c5e2ed0f2cc8338ef44adddc055",
    "backend/service1/clientflow_1255_successor_approval.json":
        "18d8cf2183add881b11aadff55adff0db460f73514234cc3b78425cc5f702689",
    "backend/service1/clientflow_1256_successor_approval.json":
        "21ac908949617914876a3b2bfd005439e1026cc4f5d346dd8a20649bcb60555b",
    "backend/service1/clientflow_release_security_policy.json":
        "62a61611734242b6b81ccec25d6027c93545c5ffe95bb18ca6cf431e2d250d90",
    "client/release/rollback-trust.next.json":
        "7b3a3810344e33978b90427702c7fd7e367e062ca943c215679606791c5551cc",
    "client/release/rollback-trust.json":
        "7b3a3810344e33978b90427702c7fd7e367e062ca943c215679606791c5551cc",
    "client/release/lib/clientflow_release/update_controller.py":
        "5b832373451f8d9791c8f8d2300ce6142b8058946e0045bd93850b605a98f800",
    "client/release/lib/clientflow_release/transaction.py":
        "37a17c2c2074bb28b10ceb20066714cc5d675cbb328dc16881272b9b47149f71",
    "client/runtime/clientflow_runtime/stable_system_runtime.py":
        "5acbca0173bdb389086ace3a36bb135be33363756a30ceed2a60d282ce2f189b",
    "client/release/lib/clientflow_release/managed_rollback_preparation.py":
        "0f8128c24530848101fdb0a6bd22eef585e79fff496470841cb5f7a412f1970f",
    "client/release/lib/clientflow_release/runtime_prepare.py":
        "e96adc36b356d1e34d5d9dd55271b38a8ce6208b6ea030fb1faeb8d6a87615ab",
    "client/release/lib/clientflow_release/runtime_record_evidence.py":
        "4a671c62bd16374019f9a1a534ddd9e892633f4721195351e8a23cf841ee08f7",
    "client/release/lib/clientflow_release/local_retention.py":
        "897030970d7713dc1f947873fe10d485fae2b33b895b3dbe7774ec50ee733379",
}


def verify_corrected_base(repo: Path):
    for name, digest in CORRECTED_PINS.items():
        path = repo / name
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 2_000_000:
            raise ValueError("corrected_base_missing")
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError("corrected_base_changed")
    version = (repo / "client/VERSION").read_text(encoding="ascii").strip()
    inputs = json.loads((repo / "client/release/release-input.json").read_bytes())
    if version != GENERAL_VERSION or inputs != {
        "schema_version": 1, "release_sequence": GENERAL_SEQUENCE,
        "minimum_ubuntu_lts": "26.04", "architecture": "amd64",
        "runtime_python": "3.13.14",
    } or type(inputs["release_sequence"]) is not int or type(inputs["schema_version"]) is not int:
        raise ValueError("corrected_source_identity_changed")
    registry = json.loads((repo / "backend/service1/clientflow_managed_release_registry.json").read_bytes())
    if registry["active"] != {
        "source_release_id": "clientflow-1.4.5-seq-1255",
        "target_release_id": "clientflow-1.4.6-seq-1256",
        "revision": 6, "enabled": False,
    } or registry["retained_release_ids"] != [
        "clientflow-1.4.4-seq-1254", "clientflow-1.4.5-seq-1255", "clientflow-1.4.6-seq-1256",
    ] or registry["archived_qualification_ids"] != ["clientflow-1.4.3-seq-1253"]:
        raise ValueError("corrected_registry_changed")
    if max(row["snapshot"]["target_release_sequence"] for row in registry["releases"]) != 1256:
        raise ValueError("corrected_high_water_changed")
    approval = json.loads((repo / "backend/service1/clientflow_1256_successor_approval.json").read_bytes())
    if [row for row in registry["releases"] if row["snapshot"]["target_release_sequence"] == 1256] != [approval]:
        raise ValueError("corrected_predecessor_approval_changed")
    lock = repo / "backend/service1/clientflow_1257_successor_approval.json"
    if lock.exists() or lock.is_symlink():
        raise ValueError("corrected_identity_already_registered")
    return "exact_closed_1255_standard_registered_1256_for_unapproved_1257"
