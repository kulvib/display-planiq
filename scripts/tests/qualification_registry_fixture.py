"""Frozen exact pre-registration source for historical qualification tests."""
import hashlib
import json
from pathlib import Path

BASELINE = Path(__file__).parent / "fixtures/clientflow_69f_prequalification_registry.json"


def baseline_bytes():
    raw = BASELINE.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == "26016fa5188ef86244ddba0d4e3e2dc9bd4252b885eebd7ecb09feab6ef5b1ad"
    return raw


def baseline_registry():
    return json.loads(baseline_bytes())


# The exact production register before 1254 rotation, including pending 1253.
PRE_ROTATION = Path(__file__).resolve().parents[2] / "backend/service1/clientflow_managed_release_registry_1252_closed.stage.json"


def pre_rotation_bytes():
    raw = PRE_ROTATION.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == "607576b7fa1a10392e7f80886faf9509ead9862210092609b7dc9d52de58b6fa"
    return raw


def pre_rotation_registry():
    return json.loads(pre_rotation_bytes())


# Exact reviewed controller from af22ac72d88a85b42ab0addca0c0415151c276ad.
# Test data only: never substitute this for the live controller or repin a build.
def historical_1254_controller_bytes():
    raw = (Path(__file__).parent / "fixtures/clientflow_1254_update_controller.py.txt").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == "6357dad5ed3ea8f36ee5676e9a340c82b51abfed4529fa1fc6119f4cabb302c1"
    return raw

# Frozen 1254 source inputs are test data, not a way to restore live source.
# The byte hashes match the final 1254 main source manifest.
HISTORICAL_1254_INPUTS = {
    "client/VERSION": b"1.4.4\n",
    "client/release/release-input.json": b"{\n  \"schema_version\": 1,\n  \"release_sequence\": 1254,\n  \"minimum_ubuntu_lts\": \"26.04\",\n  \"architecture\": \"amd64\",\n  \"runtime_python\": \"3.13.14\"\n}\n",
    "client/release/rollback-trust.json": b"{\n  \"schema_version\": 1,\n  \"enabled\": false,\n  \"keys\": []\n}\n",
}
HISTORICAL_1254_INPUT_HASHES = {
    "client/VERSION": "d03d8b268b4171328ac2458ce8ca82d69a1fde38469d4e4faae4f8fa8d8a5e35",
    "client/release/release-input.json": "5c90b699abf1bff2ad8b2246b39381495419428bb1a013c6371efb1542efe8c3",
    "client/release/rollback-trust.json": "8d193ee28a9b9ca2531f798bf98638c3baba031ad6c565349e3445fb1ac4ebb4",
}


def historical_1254_input(name):
    raw = HISTORICAL_1254_INPUTS[name]
    assert hashlib.sha256(raw).hexdigest() == HISTORICAL_1254_INPUT_HASHES[name]
    return raw


def closed_1252_catalog_bytes():
    raw = (Path(__file__).resolve().parents[2] / "backend/service1/clientflow_release_catalog_1252_closed.stage.json").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == "5637e0c5de50c0310da4a2b4a3af150156a3903c452acdd5da2883e26e968c9c"
    return raw


def freeze_1254_source_fixture(repo, *, restore_closed_catalog=False):
    """Freeze source identity; restore the 1252 selector only when requested.

    Older preflight fixtures intentionally supply their own historical catalog.
    Only full historical source checkouts need the closed 1252 selector.
    Never rewrite the real source checkout.
    """
    if repo.resolve() == Path(__file__).resolve().parents[2]:
        raise ValueError("Never rewrite the actual source checkout")
    inputs = {name: historical_1254_input(name) for name in HISTORICAL_1254_INPUTS}
    if restore_closed_catalog:
        inputs["backend/service1/clientflow_release_catalog.json"] = closed_1252_catalog_bytes()
    for name, raw in inputs.items():
        path = repo / name
        assert path.is_file() and not path.is_symlink()
        path.write_bytes(raw)
    manifest = repo / "SHA256SUMS.txt"
    if manifest.is_file():
        lines = manifest.read_text(encoding="utf-8").splitlines()
        for name, raw in inputs.items():
            digest = hashlib.sha256(raw).hexdigest()
            assert sum(line.endswith("  " + name) for line in lines) == 1
            lines = [digest + "  " + name if line.endswith("  " + name) else line for line in lines]
        manifest.write_text("\n".join(lines) + "\n", encoding="utf-8")

# Exact source register before the ordinary 1255 approval was registered.
# Historical build eligibility must not be inferred from the live register.
PRE_1255_REGISTRATION = Path(__file__).resolve().parents[2] / "backend/service1/clientflow_managed_release_registry_1254_closed.stage.json"


def pre_1255_registration_bytes():
    raw = PRE_1255_REGISTRATION.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == "096271a727fa6ca20753dc5ce2148b63ca7589a894a6f4aa17230ea6c687f8a5"
    return raw


def pre_1255_registration_registry():
    return json.loads(pre_1255_registration_bytes())


def reviewed_1255_transition():
    """Frozen operator-reviewed before/after pair; not live authority."""
    path = Path(__file__).resolve().parents[2] / "backend/service1/clientflow_1255_restore_review.json"
    raw = path.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == "b55a3529a9397f79c7250780983a1e76f24eb4f8967c8fc52c9ada0801d095f5"
    review = json.loads(raw)
    assert review["schema_version"] == 2
    return review["old_registry"], review["new_registry"]


# Exact source from approved 1255 source commit 806d3fc2aee7e6ca5b857102abf8012c0965027d.
# Test data only. Preserve the existing historical build and handoff pins.
def historical_1255_transaction_bytes():
    raw = (Path(__file__).parent / "fixtures/clientflow_1255_transaction.py.txt").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == "d45e8f0a90e1cb4a46ed210db5a372cf015848520722bbb98aca9a06f2e8ee68"
    return raw


# Exact 1255 controller from the approved source commit, historical test data.
def historical_1255_controller_bytes():
    raw = (Path(__file__).parent / "fixtures/clientflow_1255_update_controller.py.txt").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == "25e51130267c9b5b7c0328c63cd1cbcaba2b8e19e7647b8cf589a7385f307f4b"
    return raw


# Exact registry bytes from the approved 1256 source commit
# 56f9a530db506ad7186373cd81df1ec99e8253e3. Test-only build inputs.
def historical_1256_registry_bytes():
    raw = (Path(__file__).parent / "fixtures/clientflow_1256_original_registry.json").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == "d65b7c949babdf5fe659439f355859383d0e91136cffc6d5abc80483a9f4a527"
    assert json.loads(raw) == reviewed_1255_transition()[1]
    return raw

# Exact closed revision-6 bytes from the build-64 predecessor, never a
# substitute for the live registered 1257 source or permission to rebuild it.
def historical_1257_build_registry_bytes():
    raw = (Path(__file__).parent / "fixtures/clientflow_69f_1256_closed_registry.json").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == "86169c5b4d152a1ef50d914db77f317a8d2bd84cac73372bf6e19cc932fb9cb2"
    return raw


# Exact previously reviewed bytes retained as test-only fixtures. Both 1256
# and 1257 build contracts pin the same transaction implementation. Do not
# substitute newer source or change historical approval pins.
def historical_1256_1257_transaction_bytes():
    raw = (Path(__file__).parent / "fixtures/clientflow_1256_1257_transaction.py.txt").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == "37a17c2c2074bb28b10ceb20066714cc5d675cbb328dc16881272b9b47149f71"
    return raw


def historical_1256_dispatcher_bytes():
    raw = (Path(__file__).parent / "fixtures/clientflow_1256_rollback_dispatcher.py.txt").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == "8554c02ed1bd02edd867a73b687a442fececf8488ba596e0e0c9eb31b1e80b8d"
    return raw

# Exact controller shared by the independently pinned 1256–1259 builds.
# Verified against approved 1259 source 9b543c4c8753c392f4edadf937457caee6d621ae.
# Test-only bytes; live code may evolve without changing historical approval pins.
def historical_1256_1259_controller_bytes():
    raw = (Path(__file__).parent / "fixtures/clientflow_1256_1259_update_controller.py.txt").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == "5b832373451f8d9791c8f8d2300ce6142b8058946e0045bd93850b605a98f800"
    return raw


def historical_1258_build_registry_bytes():
    """Exact revision-7 build input; never use the registered successor to rebuild it."""
    raw = (Path(__file__).resolve().parents[2] /
           "backend/service1/clientflow_fleet_review_base.json").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == "c67bfeb3b7bb4f6271476eb6737bd1d9dcf7193b4a4529e6a35e9f3ede204468"
    return raw


def closed_1255_catalog_bytes():
    raw = (Path(__file__).resolve().parents[2] / "backend/service1/clientflow_release_catalog_1255_closed.stage.json").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == "12a014761926a19b844c4b8f6541cb2b6fd3731ee2517ec38fee5102b006abf4"
    return raw


def historical_1258_source_bytes(name):
    """Return exact historical build inputs, never substitute newer pinned bytes."""
    if name == "backend/service1/clientflow_release_catalog.json":
        return closed_1255_catalog_bytes()
    if name == "client/VERSION":
        return b"1.4.8\n"
    if name == "client/release/release-input.json":
        return b"{\n  \"schema_version\": 1,\n  \"release_sequence\": 1258,\n  \"minimum_ubuntu_lts\": \"26.04\",\n  \"architecture\": \"amd64\",\n  \"runtime_python\": \"3.13.14\"\n}\n"
    if name == "backend/service1/clientflow_managed_release_registry.json":
        return historical_1258_build_registry_bytes()
    if name == "client/release/lib/clientflow_release/update_controller.py":
        return historical_1256_1259_controller_bytes()
    if name == "client/release/lib/clientflow_release/transaction.py":
        raw = (Path(__file__).parent / "fixtures/clientflow_1258_transaction.py.txt").read_bytes()
        assert hashlib.sha256(raw).hexdigest() == "95cbc8a9540bea73a7e1e38bd7905a5ef2bc8a569e0f057bcfaa7b6f7dc40e7b"
        return raw
    if name == "client/systemd/clientflow-system-broker.service":
        # Exact bytes from approved 1258 source 10d61ed265b985f124aa9b6b7ce3aebb0323c291.
        raw = (Path(__file__).parent / "fixtures/clientflow_1258_system_broker.service.txt").read_bytes()
        assert hashlib.sha256(raw).hexdigest() == "7808dce7c164e18e503b0fb8a4403bdd63fd749e150922f255a524c22d99db05"
        return raw
    return (Path(__file__).resolve().parents[2] / name).read_bytes()


def historical_1259_source_bytes(name):
    """Read exact pinned revision-8 build inputs; no substitution of revision 9."""
    if name == "backend/service1/clientflow_release_catalog.json":
        return closed_1255_catalog_bytes()
    if name == "client/VERSION":
        raw = b"1.4.9\n"
        assert hashlib.sha256(raw).hexdigest() == "c7ec5b917108bf8f2189f99515c56d2437598fa77f6e65f0cb72e9e1de693d56"
        return raw
    if name == "client/release/release-input.json":
        raw = b"{\n  \"schema_version\": 1,\n  \"release_sequence\": 1259,\n  \"minimum_ubuntu_lts\": \"26.04\",\n  \"architecture\": \"amd64\",\n  \"runtime_python\": \"3.13.14\"\n}\n"
        assert hashlib.sha256(raw).hexdigest() == "630a400e98f540ba12f5558d10f4722e22c05f5f0a32c72b183514ad5d264360"
        return raw
    from scripts.clientflow_69f_candidate_contract import SEALED_SUCCESSOR_PINS
    root = Path(__file__).resolve().parents[2]
    fixtures = Path(__file__).parent / "fixtures"
    special = {
        "backend/service1/clientflow_managed_release_registry.json": "clientflow_1259_build_registry.json",
        "backend/service1/clientflow_fleet_review_chain.py": "clientflow_1259_build_review_chain.py.txt",
        "client/release/lib/clientflow_release/update_controller.py": "clientflow_1256_1259_update_controller.py.txt",
        "client/release/runtime-platform-inputs.lock.json": "clientflow_1259_runtime_platform_inputs.lock.json",
        "client/release/automatic-build-transport.json": "clientflow_1259_automatic_build_transport.json",
    }
    raw = (fixtures / special[name] if name in special else root / name).read_bytes()
    if name in SEALED_SUCCESSOR_PINS:
        assert hashlib.sha256(raw).hexdigest() == SEALED_SUCCESSOR_PINS[name]
    return raw


def registered_source_identity(root):
    """Exact highest registered identity from the reviewed registry, not client/VERSION."""
    from scripts import clientflow_general_candidate_contract as gate
    from service1.clientflow_fleet_review_chain import reviewed_chain

    registry = gate.document(root, gate.REGISTRY)
    assert registry == reviewed_chain()[-1]["review"]["registry_draft"]
    highest = max(registry["releases"], key=lambda row: row["snapshot"]["target_release_sequence"])["snapshot"]
    assert highest["target_release_sequence"] >= 1259
    return highest["target_version"], highest["target_release_sequence"]


def reviewed_source_identity(root):
    """Test actual source against registered history or the exact general candidate gate."""
    from scripts import clientflow_general_candidate_contract as gate

    version, inputs = gate.identity(root)
    observed = version, inputs["release_sequence"]
    registered = registered_source_identity(root)
    if observed != registered:
        assert observed[1] == registered[1] + 1
        assert tuple(map(int, observed[0].split("."))) > tuple(map(int, registered[0].split(".")))
        gate.general_candidate(root)
    return observed


def stage_registered_source_identity(root, destination):
    """Test-only negative fixture: select the exact registered identity."""
    from scripts import clientflow_general_candidate_contract as gate

    version, sequence = registered_source_identity(root)
    for name in (gate.REGISTRY, gate.CATALOG, gate.POLICY, gate.RUNTIME_LOCK):
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((root / name).read_bytes())
    inputs = gate.document(root, gate.INPUT)
    inputs["release_sequence"] = sequence
    target = destination / gate.INPUT
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(inputs))
    (destination / "client/VERSION").write_text(version + "\n")
