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
# Preserve the historical 1257 identity independently of later candidates.
CORRECTED_VERSION = "1.4.7"
CORRECTED_SEQUENCE = 1257
CORRECTED_ID = "clientflow-1.4.7-seq-1257"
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
    if version != CORRECTED_VERSION or inputs != {
        "schema_version": 1, "release_sequence": CORRECTED_SEQUENCE,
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

# Distinct cache-safe successor over the exact registered, closed revision 7.
# No registry, release approval, rollout or signing authority is granted here.
GENERAL_VERSION = "1.4.8"
GENERAL_SEQUENCE = 1258
GENERAL_ID = "clientflow-1.4.8-seq-1258"
CACHE_FIXED_PINS = {
    **CORRECTED_PINS,
    "backend/service1/clientflow_managed_release_registry.json":
        "c67bfeb3b7bb4f6271476eb6737bd1d9dcf7193b4a4529e6a35e9f3ede204468",
    "backend/service1/clientflow_1257_correction_evidence.stage.json":
        "ac8b0c51ca4d720ea9c203f26dc075dfe6bdd914a8994783b7ff28d64f87f63c",
    "backend/service1/clientflow_1257_rollback_archive_reference.stage.json":
        "5666445987d8a4e0472ec61c11907a47f0600588b6e7a6b8f70b76ad23ec7f15",
    "client/release/lib/clientflow_release/transaction.py":
        "95cbc8a9540bea73a7e1e38bd7905a5ef2bc8a569e0f057bcfaa7b6f7dc40e7b",
    "client/libexec/managed-rollback-controller.py":
        "febda69e291b51624633d8d9e314ef60de51d5c3ca7313e14684cdad70772dd0",
    "client/libexec/update-controller":
        "fec4c490cf58e54e1f4e03ea294ac0dbdefff9d30b4c091f6383de2953615491",
    "client/release/bin/clientflow-release-transaction":
        "9de483771c0fcbf60c5dd6aa16d7f02f0518bec1481b5cc6b4075d057bf919da",
    "client/systemd/clientflow-browser-guard.service":
        "53da361eb824bd60b8c16b58817950cc8dce83b83cb1fe75d5fba30103caddbe",
    "client/systemd/clientflow-calendar-reboot-broker.service":
        "03219ee131274f312b368622feab66deafd6b031bb89405e8ba73a0edb3f1ac0",
    "client/systemd/clientflow-calendar.service":
        "86d3af8e3b2d0907b042b1eb142346b27b52a5ecc39f7d19087115c14b5176e1",
    "client/systemd/clientflow-display-agent.service":
        "bea26507d292ef61e73ab3902c3476456e76ea097b1037224524dbb3c08887d5",
    "client/systemd/clientflow-display-input-wake.service":
        "7343c336c5d75adfa4230ae24a497bc328f4c31bd82a85e1ac083dc28481c306",
    "client/systemd/clientflow-display-platform-prepare.service":
        "6e783d28dc8456772e46f431f0e4856eb7005f71acb486bb5e93b3c62c6f1574",
    "client/systemd/clientflow-display-power-broker.service":
        "abdd75aa1b296fb477c3286fa915251120ed345fcdb45ff0c07071f56d0f3651",
    "client/systemd/clientflow-display-runtime.service":
        "356b57e4704602c54b0c86daa0ac1a9b0b6b77f19f9d22999674aab3e05c14ee",
    "client/systemd/clientflow-kiosk-lockdown-broker.service":
        "11092ecc3d7f5788c8c56db57014e55eb7c428857a620361f5edc4fc0c2c3588",
    "client/systemd/clientflow-kiosk-quicksettings-guard.service":
        "1e4f4750a7d966be5eb870a6be48d7598d0724a26bdefad836bf04e46e9b3720",
    "client/systemd/clientflow-kiosk-session-policy.service":
        "25e53a4bad2f1f9ad1d29b203d44637518d1684892c514779717d7afa05d82d1",
    "client/systemd/clientflow-livestream-agent.service":
        "b386845c74eff9770642970bf9b2fbfd050a5261e2ace2a81fba743c717bf162",
    "client/systemd/clientflow-livestream-broker.service":
        "ae11187a43fbbbe876688c82496324c224ed3789abba14d79e95ff187f802296",
    "client/systemd/clientflow-livestream-producer.service":
        "496ae174c0db9d5e9696db828ec948632b7cedf341109569108e3efa0e949a14",
    "client/systemd/clientflow-livestream-uploader.service":
        "e48abd0f2132ae589373fad07d60f3843c72f3e5255cbf267ec24b8d7e0b21ee",
    "client/systemd/clientflow-local-reboot-reporter.service":
        "1fce6317300c2953b0a5f5bf3eafca9c8023a99492156118d05d8ac18f1bc848",
    "client/systemd/clientflow-local-shutdown-reporter.service":
        "d70b1d1d73176fb8959345e89bba6393a829ccff770b755e9892777b01bfc846",
    "client/systemd/clientflow-platform-prepare.service":
        "eb4dbe72d34e9cfd5c0c2ee67d70558ca9f6176f88feadb8392a75c701777d5d",
    "client/systemd/clientflow-post-final-reboot-acceptance.service":
        "7aba045aa74f85109818fece255fbc5282881919e78d7cca4daaf3c6d1b800a8",
    "client/systemd/clientflow-rdp-lifecycle@.service":
        "6202f94e7979496f06290545a8dbe0ddb4425d24b841af83c064a3d6d2b56322",
    "client/systemd/clientflow-rdp-sealer@.service":
        "12ae38748e25e9c21bb28924607cc43cb0c9b3a11210da8b6ddd8ae5f505abc5",
    "client/systemd/clientflow-remote-desktop-agent.service":
        "b18572e0480e4878e86e18600993064f554e3e0e744bcb80ecedb02efc37a548",
    "client/systemd/clientflow-remote-desktop-capture.service":
        "e961c0717516ca6bf1d0efcbeb6c9dbb82b06803e1c7633283f8601c209a9ac7",
    "client/systemd/clientflow-remote-desktop-input-broker.service":
        "61add91dd343049ae0e2d34a54a40e2066066c05f8283594fd4ddf29fde6e3b6",
    "client/systemd/clientflow-root-terminal-broker.service":
        "d4b2c70f2e6f0f010734ee0c4f222d61917dfc29a651163ba8bf0b02ba57917a",
    "client/systemd/clientflow-stable-rollback-promote.service":
        "76fdbccad29ef1a0a4daf478b6377caf3e2451b58acffc544e072c3537bc1ec8",
    "client/systemd/clientflow-standard-terminal-broker.service":
        "4a93a20c537cd5de5c8cab8b997013a1b9404a83b4eee6f575a168a945167460",
    "client/systemd/clientflow-status-agent.service":
        "ab97f4eb91da0cef02d7fb2673224547a985b2f06b93d831fde1630e8efd168f",
    "client/systemd/clientflow-system-agent.service":
        "ac626c3f6e22a05681ac84fd9543d21045ff782a7fc56c34281b7c5d1c8da30e",
    "client/systemd/clientflow-system-broker.service":
        "7808dce7c164e18e503b0fb8a4403bdd63fd749e150922f255a524c22d99db05",
    "client/systemd/clientflow-terminal-agent.service":
        "dfaa4638f477e21de2e9dc16c06235a0d816ef475376578f07bec3a80b873fdb",
    "client/systemd/clientflow-time-integrity.service":
        "957310f8601cc339265c45830e5ff65947bf3e868441aeef308d9e9a8279f371",
    "client/systemd/clientflow-update-controller.service":
        "d4ae574b3eadf5f0804c7e661b4ec372021f05d5f04dd676033f308a60924d56",
    "client/systemd/clientflow-updater.service":
        "6cf423b553182c4e153cf6c61d434d3b3e58a4a1c21e411724bcefaba0118fff",
}


def verify_cache_fixed_base(repo: Path):
    for name, digest in CACHE_FIXED_PINS.items():
        path = repo / name
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 2_000_000:
            raise ValueError("cache_fixed_base_missing")
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError("cache_fixed_base_changed")
    version = (repo / "client/VERSION").read_text(encoding="ascii").strip()
    inputs = json.loads((repo / "client/release/release-input.json").read_bytes())
    if version != GENERAL_VERSION or inputs != {
        "schema_version": 1, "release_sequence": GENERAL_SEQUENCE,
        "minimum_ubuntu_lts": "26.04", "architecture": "amd64",
        "runtime_python": "3.13.14",
    } or type(inputs["release_sequence"]) is not int or type(inputs["schema_version"]) is not int:
        raise ValueError("cache_fixed_source_identity_changed")
    registry = json.loads((repo / "backend/service1/clientflow_managed_release_registry.json").read_bytes())
    if registry["active"] != {
        "source_release_id": "clientflow-1.4.5-seq-1255",
        "target_release_id": CORRECTED_ID, "revision": 7, "enabled": False,
    } or registry["retained_release_ids"] != [
        "clientflow-1.4.5-seq-1255", "clientflow-1.4.6-seq-1256", CORRECTED_ID,
    ] or registry["archived_qualification_ids"] != ["clientflow-1.4.3-seq-1253"]:
        raise ValueError("cache_fixed_registry_changed")
    if max(row["snapshot"]["target_release_sequence"] for row in registry["releases"]) != CORRECTED_SEQUENCE:
        raise ValueError("cache_fixed_high_water_changed")
    predecessor = [row["snapshot"] for row in registry["releases"]
                   if row["snapshot"]["target_release_id"] == CORRECTED_ID]
    if len(predecessor) != 1 or predecessor[0]["bundle_sha256"] != (
        "cddf54a983f54337dc450c5ee43b9f9c99f5635e3dc83347ea085aa9202ec68c"
    ) or predecessor[0]["source_commit"] != "8e533d46b7698abaef57aab485ff2436fd1da780":
        raise ValueError("cache_fixed_predecessor_changed")
    lock = repo / "backend/service1/clientflow_1258_successor_approval.json"
    if lock.exists() or lock.is_symlink():
        raise ValueError("cache_fixed_identity_already_registered")
    return "exact_closed_1255_standard_registered_1257_for_unapproved_1258"


# New unsigned source identity over the exact registered revision 8.
# Historical candidate pins above are never re-written.
SEALED_SUCCESSOR_VERSION = "1.4.9"
SEALED_SUCCESSOR_SEQUENCE = 1259
SEALED_SUCCESSOR_ID = "clientflow-1.4.9-seq-1259"
SEALED_SUCCESSOR_PINS = {
    "backend/service1/clientflow_1251_archive_inventory.json":
        "521b32f00437fcc880fa9b05647b841ac33aee85786548bdb0311a59756d3cbc",
    "backend/service1/clientflow_1254_successor_approval.json":
        "60bdbee5048af890443d3a26e20c436803bb9c5e2ed0f2cc8338ef44adddc055",
    "backend/service1/clientflow_1255_successor_approval.json":
        "18d8cf2183add881b11aadff55adff0db460f73514234cc3b78425cc5f702689",
    "backend/service1/clientflow_1256_successor_approval.json":
        "21ac908949617914876a3b2bfd005439e1026cc4f5d346dd8a20649bcb60555b",
    "backend/service1/clientflow_1257_correction_evidence.stage.json":
        "ac8b0c51ca4d720ea9c203f26dc075dfe6bdd914a8994783b7ff28d64f87f63c",
    "backend/service1/clientflow_1257_rollback_archive_reference.stage.json":
        "5666445987d8a4e0472ec61c11907a47f0600588b6e7a6b8f70b76ad23ec7f15",
    "backend/service1/clientflow_fleet_review_chain.py":
        "343483fd64fe565bcc97a30a320bf7381fe191eac4a828c95688eae641cf96a4",
    "backend/service1/clientflow_managed_release_registry.json":
        "8293f987c318982c4a3f6395385637d2d95e2af2d3800dde3d6f9ef3a4bec5c2",
    "backend/service1/clientflow_pilot_1251_approval.json":
        "2926a9d1bdb1d364616f11c44ef1aba43664e6107379eaa97562b31002cb6038",
    "backend/service1/clientflow_pilot_1252_approval.json":
        "01e63fd2169795fd25379b918d5b23bdef5aeadb100b2f52fc45f7ef728df8fa",
    "backend/service1/clientflow_release_catalog.json":
        "12a014761926a19b844c4b8f6541cb2b6fd3731ee2517ec38fee5102b006abf4",
    "backend/service1/clientflow_release_catalog_1251_closed.stage.json":
        "c3c98d8e30791483d1f5e5ade7a70dc96a732b8b69f7dc7440740c025c2d10a5",
    "backend/service1/clientflow_release_security_policy.json":
        "62a61611734242b6b81ccec25d6027c93545c5ffe95bb18ca6cf431e2d250d90",
    "backend/service1/clientflow_successor_review.stage.json":
        "a0e4a6dca5b0abd8becf33b7c6fe3c84402683cf9905791d4230d32ff21d66e0",
    "client/libexec/managed-rollback-controller.py":
        "febda69e291b51624633d8d9e314ef60de51d5c3ca7313e14684cdad70772dd0",
    "client/libexec/qualification-health-guard.py":
        "9472be3c453004a5995293dfed27cc7d9d17d9aaf4058ed4888ab5e695f02156",
    "client/libexec/update-controller":
        "fec4c490cf58e54e1f4e03ea294ac0dbdefff9d30b4c091f6383de2953615491",
    "client/release/automatic-build-transport.json":
        "f27c09a1c916a9a8e2871fc639a5313401f9eb578f30cffff511c32d690b7c6a",
    "client/release/bin/clientflow-release-transaction":
        "9de483771c0fcbf60c5dd6aa16d7f02f0518bec1481b5cc6b4075d057bf919da",
    "client/release/lib/clientflow_release/local_retention.py":
        "897030970d7713dc1f947873fe10d485fae2b33b895b3dbe7774ec50ee733379",
    "client/release/lib/clientflow_release/managed_rollback_closure.py":
        "be568d361e754be0cba0be5e180e179b787799edae49716d96ade0f57e232fef",
    "client/release/lib/clientflow_release/managed_rollback_preparation.py":
        "0f8128c24530848101fdb0a6bd22eef585e79fff496470841cb5f7a412f1970f",
    "client/release/lib/clientflow_release/runtime_prepare.py":
        "e96adc36b356d1e34d5d9dd55271b38a8ce6208b6ea030fb1faeb8d6a87615ab",
    "client/release/lib/clientflow_release/runtime_record_evidence.py":
        "4a671c62bd16374019f9a1a534ddd9e892633f4721195351e8a23cf841ee08f7",
    "client/release/lib/clientflow_release/transaction.py":
        "38cb6ff2ec280f17cb1d49597d31550f7500961301af92b3bf0b1a84c3944d5f",
    "client/release/lib/clientflow_release/update_controller.py":
        "5b832373451f8d9791c8f8d2300ce6142b8058946e0045bd93850b605a98f800",
    "client/release/rollback-trust.json":
        "7b3a3810344e33978b90427702c7fd7e367e062ca943c215679606791c5551cc",
    "client/release/rollback-trust.next.json":
        "7b3a3810344e33978b90427702c7fd7e367e062ca943c215679606791c5551cc",
    "client/release/runtime-platform-inputs.lock.json":
        "00f91a5bb65845223d5a75e6529f060a8bce8f63134140dd032b3074997d6cad",
    "client/runtime/clientflow_runtime/stable_system_runtime.py":
        "5acbca0173bdb389086ace3a36bb135be33363756a30ceed2a60d282ce2f189b",
    "client/runtime/clientflow_runtime/system_broker.py":
        "b5bae570f1f4b64293f99c7cd934d9efd2faa2aa4bcacf3b5a6f900aceb78e45",
    "client/systemd/clientflow-browser-guard.service":
        "53da361eb824bd60b8c16b58817950cc8dce83b83cb1fe75d5fba30103caddbe",
    "client/systemd/clientflow-calendar-reboot-broker.service":
        "03219ee131274f312b368622feab66deafd6b031bb89405e8ba73a0edb3f1ac0",
    "client/systemd/clientflow-calendar.service":
        "86d3af8e3b2d0907b042b1eb142346b27b52a5ecc39f7d19087115c14b5176e1",
    "client/systemd/clientflow-display-agent.service":
        "bea26507d292ef61e73ab3902c3476456e76ea097b1037224524dbb3c08887d5",
    "client/systemd/clientflow-display-input-wake.service":
        "7343c336c5d75adfa4230ae24a497bc328f4c31bd82a85e1ac083dc28481c306",
    "client/systemd/clientflow-display-platform-prepare.service":
        "6e783d28dc8456772e46f431f0e4856eb7005f71acb486bb5e93b3c62c6f1574",
    "client/systemd/clientflow-display-power-broker.service":
        "abdd75aa1b296fb477c3286fa915251120ed345fcdb45ff0c07071f56d0f3651",
    "client/systemd/clientflow-display-runtime.service":
        "356b57e4704602c54b0c86daa0ac1a9b0b6b77f19f9d22999674aab3e05c14ee",
    "client/systemd/clientflow-kiosk-lockdown-broker.service":
        "11092ecc3d7f5788c8c56db57014e55eb7c428857a620361f5edc4fc0c2c3588",
    "client/systemd/clientflow-kiosk-quicksettings-guard.service":
        "1e4f4750a7d966be5eb870a6be48d7598d0724a26bdefad836bf04e46e9b3720",
    "client/systemd/clientflow-kiosk-session-policy.service":
        "25e53a4bad2f1f9ad1d29b203d44637518d1684892c514779717d7afa05d82d1",
    "client/systemd/clientflow-livestream-agent.service":
        "b386845c74eff9770642970bf9b2fbfd050a5261e2ace2a81fba743c717bf162",
    "client/systemd/clientflow-livestream-broker.service":
        "ae11187a43fbbbe876688c82496324c224ed3789abba14d79e95ff187f802296",
    "client/systemd/clientflow-livestream-producer.service":
        "496ae174c0db9d5e9696db828ec948632b7cedf341109569108e3efa0e949a14",
    "client/systemd/clientflow-livestream-uploader.service":
        "e48abd0f2132ae589373fad07d60f3843c72f3e5255cbf267ec24b8d7e0b21ee",
    "client/systemd/clientflow-local-reboot-reporter.service":
        "1fce6317300c2953b0a5f5bf3eafca9c8023a99492156118d05d8ac18f1bc848",
    "client/systemd/clientflow-local-shutdown-reporter.service":
        "d70b1d1d73176fb8959345e89bba6393a829ccff770b755e9892777b01bfc846",
    "client/systemd/clientflow-platform-prepare.service":
        "eb4dbe72d34e9cfd5c0c2ee67d70558ca9f6176f88feadb8392a75c701777d5d",
    "client/systemd/clientflow-post-final-reboot-acceptance.service":
        "7aba045aa74f85109818fece255fbc5282881919e78d7cca4daaf3c6d1b800a8",
    "client/systemd/clientflow-rdp-lifecycle@.service":
        "6202f94e7979496f06290545a8dbe0ddb4425d24b841af83c064a3d6d2b56322",
    "client/systemd/clientflow-rdp-sealer@.service":
        "12ae38748e25e9c21bb28924607cc43cb0c9b3a11210da8b6ddd8ae5f505abc5",
    "client/systemd/clientflow-remote-desktop-agent.service":
        "b18572e0480e4878e86e18600993064f554e3e0e744bcb80ecedb02efc37a548",
    "client/systemd/clientflow-remote-desktop-capture.service":
        "e961c0717516ca6bf1d0efcbeb6c9dbb82b06803e1c7633283f8601c209a9ac7",
    "client/systemd/clientflow-remote-desktop-input-broker.service":
        "61add91dd343049ae0e2d34a54a40e2066066c05f8283594fd4ddf29fde6e3b6",
    "client/systemd/clientflow-root-terminal-broker.service":
        "d4b2c70f2e6f0f010734ee0c4f222d61917dfc29a651163ba8bf0b02ba57917a",
    "client/systemd/clientflow-stable-rollback-promote.service":
        "76fdbccad29ef1a0a4daf478b6377caf3e2451b58acffc544e072c3537bc1ec8",
    "client/systemd/clientflow-standard-terminal-broker.service":
        "4a93a20c537cd5de5c8cab8b997013a1b9404a83b4eee6f575a168a945167460",
    "client/systemd/clientflow-status-agent.service":
        "ab97f4eb91da0cef02d7fb2673224547a985b2f06b93d831fde1630e8efd168f",
    "client/systemd/clientflow-system-agent.service":
        "ac626c3f6e22a05681ac84fd9543d21045ff782a7fc56c34281b7c5d1c8da30e",
    "client/systemd/clientflow-system-broker.service":
        "37f0eae2a375580bb7e7cb9f728d93e324afb9ca9525ff9e046f1629336a31f2",
    "client/systemd/clientflow-terminal-agent.service":
        "dfaa4638f477e21de2e9dc16c06235a0d816ef475376578f07bec3a80b873fdb",
    "client/systemd/clientflow-time-integrity.service":
        "957310f8601cc339265c45830e5ff65947bf3e868441aeef308d9e9a8279f371",
    "client/systemd/clientflow-update-controller.service":
        "d4ae574b3eadf5f0804c7e661b4ec372021f05d5f04dd676033f308a60924d56",
    "client/systemd/clientflow-updater.service":
        "6cf423b553182c4e153cf6c61d434d3b3e58a4a1c21e411724bcefaba0118fff",
}


def verify_sealed_successor_base(repo: Path):
    for name, digest in SEALED_SUCCESSOR_PINS.items():
        path = repo / name
        if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= 2_000_000:
            raise ValueError("sealed_successor_base_missing")
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError("sealed_successor_base_changed")
    version = (repo / "client/VERSION").read_text(encoding="ascii").strip()
    inputs = json.loads((repo / "client/release/release-input.json").read_bytes())
    if version != SEALED_SUCCESSOR_VERSION or inputs != {
        "schema_version": 1, "release_sequence": SEALED_SUCCESSOR_SEQUENCE,
        "minimum_ubuntu_lts": "26.04", "architecture": "amd64",
        "runtime_python": "3.13.14",
    } or type(inputs["release_sequence"]) is not int or type(inputs["schema_version"]) is not int:
        raise ValueError("sealed_successor_identity_changed")
    registry = json.loads((repo / "backend/service1/clientflow_managed_release_registry.json").read_bytes())
    if registry["active"] != {
        "source_release_id": "clientflow-1.4.5-seq-1255",
        "target_release_id": "clientflow-1.4.8-seq-1258",
        "revision": 8, "enabled": False,
    } or registry["retained_release_ids"] != [
        "clientflow-1.4.5-seq-1255", "clientflow-1.4.7-seq-1257",
        "clientflow-1.4.8-seq-1258",
    ] or registry["archived_qualification_ids"] != ["clientflow-1.4.3-seq-1253"]:
        raise ValueError("sealed_successor_registry_changed")
    if max(row["snapshot"]["target_release_sequence"] for row in registry["releases"]) != 1258:
        raise ValueError("sealed_successor_high_water_changed")
    lock = repo / "backend/service1/clientflow_1259_successor_approval.json"
    if lock.exists() or lock.is_symlink():
        raise ValueError("sealed_successor_identity_already_registered")
    return "exact_closed_revision8_for_unapproved_1259"
