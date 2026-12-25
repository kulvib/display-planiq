"""61B-2G: immutable source/release-candidate readiness without approval."""
from __future__ import annotations

from pathlib import Path
import hashlib
import importlib.util
import json
import shutil
import subprocess
import sys

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / 'scripts/clientflow_61b2g_release_source_gate.py'
spec = importlib.util.spec_from_file_location('release_source_gate_61b2g', SCRIPT)
gate = importlib.util.module_from_spec(spec)
assert spec and spec.loader
# Loading a script via spec_from_file_location does not add its directory to
# sys.path, unlike `python scripts/clientflow_61b2g_release_source_gate.py`.
# Make the sibling 63D-6 catalog contract importable for this isolated test.
script_dir = str(SCRIPT.parent)
sys.path.insert(0, script_dir)
try:
    spec.loader.exec_module(gate)
finally:
    sys.path.remove(script_dir)


def _copy_repository(tmp_path: Path) -> Path:
    root = tmp_path / 'repo'
    manifest = (REPO / 'SHA256SUMS.txt').read_text(encoding='utf-8')
    required = {x.split('  ', 1)[1] for x in manifest.splitlines() if x}
    required.update(('SHA256SUMS.txt', 'scripts/build_clientflow_release.py',
                     '.github/workflows/release-build.yml',
                     '.github/workflows/release-approve.yml'))
    for relative in required:
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO / relative, target)
    from scripts.tests.qualification_registry_fixture import freeze_1254_source_fixture
    freeze_1254_source_fixture(root, restore_closed_catalog=True)
    from scripts.tests.qualification_registry_fixture import pre_1255_registration_bytes
    name = 'backend/service1/clientflow_managed_release_registry.json'
    (root / name).write_bytes(pre_1255_registration_bytes())
    _rehash(root, name)
    return root


def _rehash(root: Path, name: str):
    lines = (root / 'SHA256SUMS.txt').read_text().splitlines()
    replacement = hashlib.sha256((root / name).read_bytes()).hexdigest() + '  ' + name
    lines = [replacement if line.endswith('  ' + name) else line for line in lines]
    (root / 'SHA256SUMS.txt').write_text('\n'.join(lines) + '\n')


def test_closed_historical_1254_is_not_build_eligible(tmp_path):
    report = gate.inspect(_copy_repository(tmp_path))
    assert report['source_verified'] is True
    assert report['version'] == '1.4.4' and report['release_sequence'] == 1254
    assert report['result'] == 'STOP_STABLE_SOURCE_NOT_A_NEW_CANDIDATE'
    assert report['candidate_identity_advanced'] is False
    assert report['deployment_authorized'] is False
    assert report['pilot_accepted'] is False
    assert report['signature_verified'] is False
    assert report['fresh_install_concurrency_proven'] is False


def test_cli_is_readonly_and_requires_explicit_candidate_gate():
    paths = [REPO / 'client/VERSION', REPO / 'client/release/release-input.json',
             REPO / 'SHA256SUMS.txt']
    before = [path.read_bytes() for path in paths]
    base = [sys.executable, str(SCRIPT), '--repo-root', str(REPO)]
    normal = subprocess.run(base, capture_output=True, text=True, check=False)
    source = subprocess.run(base + ['--source-only'], capture_output=True, text=True, check=False)
    assert normal.returncode in (0, 2)  # depends only on canonical source version
    assert normal.returncode == (0 if json.loads(normal.stdout)['candidate_identity_advanced'] else 2)
    assert source.returncode == 0
    assert json.loads(normal.stdout)['release_approved'] is False
    assert [path.read_bytes() for path in paths] == before


def test_new_unsigned_source_identity_can_pass_only_build_eligibility(tmp_path):
    root = _copy_repository(tmp_path)
    from scripts.tests.qualification_registry_fixture import baseline_bytes
    name = 'backend/service1/clientflow_managed_release_registry.json'
    (root / name).write_bytes(baseline_bytes())
    _rehash(root, name)
    # Reconstruct the exact pre-1253 build source, including its then-active 1251 selector.
    name = 'backend/service1/clientflow_release_catalog.json'
    (root / name).write_bytes((root / 'backend/service1/clientflow_release_catalog_1251_closed.stage.json').read_bytes())
    _rehash(root, name)
    (root / 'client/VERSION').write_text('1.4.3\n')
    _rehash(root, 'client/VERSION')
    release_input = root / 'client/release/release-input.json'
    record = json.loads(release_input.read_text())
    record['release_sequence'] = 1253
    release_input.write_text(json.dumps(record) + '\n')
    _rehash(root, 'client/release/release-input.json')
    result = gate.inspect(root)
    assert result['source_verified'] is True
    assert result['candidate_identity_advanced'] is True
    assert result['result'] == 'READY_FOR_UNSIGNED_CANDIDATE_BUILD'
    assert result['deployment_authorized'] is False
    assert result['release_approved'] is False
    assert result['signature_verified'] is False
    assert result['pilot_accepted'] is False


@pytest.mark.parametrize('version,sequence', [('1.3.44', 1246), ('1.3.45', 1245), ('1.3.45', 1246), ('1.3.46', 1246), ('1.3.43', 1246), ('1.3.47', 1248), ('1.3.48', 1248), ('1.3.48', 1249), ('1.4.0', 1249), ('1.3.48', 1250), ('1.4.0', 1250), ('1.4.0', 1251), ('1.4.1', 1250), ('1.4.1', 1251), ('1.4.1', 1252), ('1.4.2', 1251), ('1.4.2', 1252), ('1.4.2', 1253), ('1.4.3', 1252), ('1.4.3', 1253), ('1.4.4', 1253), ('1.4.5', 1254), ('1.4.5', 1255)])
def test_version_and_sequence_both_must_advance(tmp_path, version, sequence):
    root = _copy_repository(tmp_path)
    (root / 'client/VERSION').write_text(version + '\n')
    _rehash(root, 'client/VERSION')
    target = root / 'client/release/release-input.json'
    record = json.loads(target.read_text())
    record['release_sequence'] = sequence
    target.write_text(json.dumps(record) + '\n')
    _rehash(root, 'client/release/release-input.json')
    report = gate.inspect(root)
    assert report['source_verified'] is True
    assert report['candidate_identity_advanced'] is False
    assert report['result'] == 'STOP_STABLE_SOURCE_NOT_A_NEW_CANDIDATE'


def test_tampering_with_a_source_file_fails_closed(tmp_path):
    root = _copy_repository(tmp_path)
    (root / 'client/libexec/update-maintenance-screen').write_text('untrusted new screen')
    report = gate.inspect(root)
    assert report['source_verified'] is False
    assert report['checks']['complete_sha256_manifest']['pass'] is False
    assert report['result'] == 'SOURCE_INVALID'


def test_duplicate_manifest_entry_fails_closed(tmp_path):
    root = _copy_repository(tmp_path)
    manifest = root / 'SHA256SUMS.txt'
    first = manifest.read_text().splitlines()[0]
    manifest.write_text(manifest.read_text() + first + '\n')
    assert not gate.inspect(root)['checks']['complete_sha256_manifest']['pass']


def test_manifest_path_traversal_fails_closed(tmp_path):
    root = _copy_repository(tmp_path)
    manifest = root / 'SHA256SUMS.txt'
    manifest.write_text(manifest.read_text() + '0' * 64 + '  ../escape\n')
    assert not gate.inspect(root)['checks']['complete_sha256_manifest']['pass']


def test_contract_changed_even_if_manifest_is_rehashed_fails_closed(tmp_path):
    root = _copy_repository(tmp_path)
    file = root / 'client/stable-systemd/planiq-display-maintenance.service'
    file.write_text(file.read_text().replace('NoNewPrivileges=yes', 'NoNewPrivileges=no'))
    _rehash(root, 'client/stable-systemd/planiq-display-maintenance.service')
    report = gate.inspect(root)
    assert report['checks']['complete_sha256_manifest']['pass'] is True
    assert report['checks']['installation_and_maintenance_source_contracts']['pass'] is False
    assert report['result'] == 'SOURCE_INVALID'


def test_approval_workflow_cannot_silently_weaken(tmp_path):
    root = _copy_repository(tmp_path)
    file = root / '.github/workflows/release-approve.yml'
    file.write_text(file.read_text().replace('test "$APPROVE_RELEASE" = "true"', 'test "$APPROVE_RELEASE" = "false"'))
    report = gate.inspect(root)
    assert report['checks']['release_provenance_and_manual_approval_contracts']['pass'] is False
    assert report['result'] == 'SOURCE_INVALID'


def test_source_root_must_be_absolute(tmp_path):
    with pytest.raises(ValueError, match='absolute'):
        gate.inspect(Path('relative'))


def test_preclaim_host_apt_lock_is_mandatory_even_with_updated_source_hashes(tmp_path):
    root = _copy_repository(tmp_path)
    target = root / 'client/release/lib/clientflow_release/cli.py'
    original = target.read_text(encoding='utf-8')
    assert 'with install_coordinator.preclaim_host_guard(' in original
    target.write_text(original.replace('with install_coordinator.preclaim_host_guard(',
                                       'with install_coordinator.DISABLED_preclaim_host_guard('), encoding='utf-8')
    _rehash(root, 'client/release/lib/clientflow_release/cli.py')
    report = gate.inspect(root)
    assert report['checks']['complete_sha256_manifest']['pass'] is True
    assert report['checks']['installation_and_maintenance_source_contracts']['pass'] is False
    assert report['source_verified'] is False
    assert report['result'] == 'SOURCE_INVALID'


def test_approved_1250_lock_cannot_change_even_with_rehash(tmp_path):
    root = _copy_repository(tmp_path)
    name = 'backend/service1/clientflow_pilot_1250_approval.json'
    lock = root / name
    data = json.loads(lock.read_text())
    data['source_commit'] = 'f' * 40
    lock.write_text(json.dumps(data))
    _rehash(root, name)
    report = gate.inspect(root)
    assert report['checks']['complete_sha256_manifest']['pass'] is True
    assert report['checks']['unchanged_approved_1250_lock']['pass'] is False
    assert report['source_verified'] is False


@pytest.mark.parametrize('name', [
    'backend/service1/clientflow_pilot_1251_approval.json',
    'backend/service1/clientflow_1251_archive_inventory.json',
    'backend/service1/clientflow_release_catalog_1251_closed.stage.json',
])
def test_approved_1251_recovery_inputs_cannot_change_even_with_rehash(tmp_path, name):
    root = _copy_repository(tmp_path)
    path = root / name
    # Change bytes without changing the parsed JSON object.
    path.write_bytes(path.read_bytes() + b'\n')
    _rehash(root, name)
    report = gate.inspect(root)
    assert report['checks']['complete_sha256_manifest']['pass'] is True
    assert report['checks']['unchanged_approved_1251_lock']['pass'] is False
    assert report['source_verified'] is False
    assert report['candidate_identity_advanced'] is False


def test_new_candidate_requires_exact_closed_1251_active_catalog(tmp_path):
    root = _copy_repository(tmp_path)
    name = 'backend/service1/clientflow_release_catalog.json'
    (root / name).write_bytes((root / 'backend/service1/clientflow_release_catalog_1250_closed.stage.json').read_bytes())
    _rehash(root, name)
    report = gate.inspect(root)
    assert report['source_verified'] is True
    assert report['candidate_identity_advanced'] is False
    assert report['deployment_authorized'] is False


@pytest.mark.parametrize('name', [
    'backend/service1/clientflow_pilot_1252_approval.json',
    'backend/service1/clientflow_managed_release_registry.json',
    'client/release/rollback-trust.json',
])
def test_1253_candidate_denies_modified_base_even_when_rehashed(tmp_path, name):
    root = _copy_repository(tmp_path)
    path = root / name
    value = json.loads(path.read_text())
    if name.endswith('rollback-trust.json'):
        value['enabled'] = True
        path.write_text(json.dumps(value))
    else:
        path.write_bytes(path.read_bytes() + b'\n')
    _rehash(root, name)
    report = gate.inspect(root)
    assert report['candidate_identity_advanced'] is False
    assert report['deployment_authorized'] is False


@pytest.mark.parametrize('name', [
    'backend/service1/clientflow_release_catalog.json',
    'backend/service1/clientflow_managed_release_registry.json',
    'client/release/lib/clientflow_release/update_controller.py',
    'client/libexec/qualification-health-guard.py',
])
def test_1254_rejects_rehashed_reviewed_base_or_controller(tmp_path, name):
    root = _copy_repository(tmp_path)
    path = root / name
    path.write_bytes(path.read_bytes() + b'\n')
    _rehash(root, name)
    report = gate.inspect(root)
    assert report['candidate_identity_advanced'] is False
    assert report['deployment_authorized'] is False


def test_historical_exact_1254_build_base_remains_valid_but_current_source_does_not(tmp_path):
    from scripts.tests.qualification_registry_fixture import pre_rotation_bytes, historical_1254_controller_bytes
    root = _copy_repository(tmp_path)
    name = 'backend/service1/clientflow_managed_release_registry.json'
    (root / name).write_bytes(pre_rotation_bytes())
    _rehash(root, name)
    controller = 'client/release/lib/clientflow_release/update_controller.py'
    (root / controller).write_bytes(historical_1254_controller_bytes())
    _rehash(root, controller)
    historical = gate.inspect(root)
    assert historical['source_verified'] and historical['candidate_identity_advanced']
    assert historical['result'] == 'READY_FOR_UNSIGNED_CANDIDATE_BUILD'
    assert not historical['deployment_authorized']
    # Current candidate eligibility is independently checked below.

def _stage_ordinary_source(root):
    from scripts.tests.qualification_registry_fixture import historical_1255_transaction_bytes, historical_1255_controller_bytes
    controller = 'client/release/lib/clientflow_release/update_controller.py'
    (root / controller).write_bytes(historical_1255_controller_bytes())
    _rehash(root, controller)
    transaction = 'client/release/lib/clientflow_release/transaction.py'
    (root / transaction).write_bytes(historical_1255_transaction_bytes())
    _rehash(root, transaction)
    (root / 'client/VERSION').write_text('1.4.5\n')
    _rehash(root, 'client/VERSION')
    name = 'client/release/release-input.json'
    data = json.loads((root / name).read_bytes())
    data['release_sequence'] = 1255
    (root / name).write_text(json.dumps(data) + '\n')
    _rehash(root, name)
    name = 'client/release/rollback-trust.json'
    (root / name).write_bytes((root / 'client/release/rollback-trust.next.json').read_bytes())
    _rehash(root, name)


def test_ordinary_1255_source_requires_exact_closed_predecessor_and_public_trust(tmp_path):
    root = _copy_repository(tmp_path)
    _stage_ordinary_source(root)
    report = gate.inspect(root)
    assert report['source_verified'], report['checks']
    assert report['candidate_identity_advanced'] is True
    assert report['result'] == 'READY_FOR_UNSIGNED_CANDIDATE_BUILD'
    assert report['release_approved'] is False
    assert report['deployment_authorized'] is False
    assert report['signature_verified'] is False


@pytest.mark.parametrize('name', [
    'backend/service1/clientflow_managed_release_registry.json',
    'backend/service1/clientflow_1254_successor_approval.json',
    'backend/service1/clientflow_release_security_policy.json',
    'client/release/rollback-trust.next.json',
    'client/release/rollback-trust.json',
    'client/release/lib/clientflow_release/update_controller.py',
    'client/release/lib/clientflow_release/transaction.py',
    'client/runtime/clientflow_runtime/stable_system_runtime.py',
])
def test_ordinary_1255_rejects_rehashed_reviewed_source_changes(tmp_path, name):
    root = _copy_repository(tmp_path)
    _stage_ordinary_source(root)
    path = root / name
    path.write_bytes(path.read_bytes() + b'\n')
    _rehash(root, name)
    report = gate.inspect(root)
    assert report['checks']['complete_sha256_manifest']['pass']
    assert not report['candidate_identity_advanced']
    assert not report['deployment_authorized']

def test_sealed_successor_is_unsigned_build_only_and_historical_source_still_is(tmp_path):
    report = gate.inspect(REPO)
    assert report['source_verified'], report['checks']
    from scripts.tests.qualification_registry_fixture import reviewed_source_identity, registered_source_identity
    actual = reviewed_source_identity(REPO)
    advanced = actual != registered_source_identity(REPO)
    assert (report['version'], report['release_sequence']) == actual
    assert report['candidate_identity_advanced'] is advanced
    assert report['result'] == ('READY_FOR_UNSIGNED_CANDIDATE_BUILD' if advanced
                                else 'STOP_STABLE_SOURCE_NOT_A_NEW_CANDIDATE')
    sealed = _copy_repository(tmp_path / 'sealed')
    _stage_sealed_successor(sealed)
    assert gate.inspect(sealed)['candidate_identity_advanced'] is True
    assert not report['release_approved'] and not report['deployment_authorized']
    root = _copy_repository(tmp_path)
    _stage_cache_fixed_source(root)
    report = gate.inspect(root)
    assert report['source_verified'], report['checks']
    assert report['candidate_identity_advanced'] is True
    assert report['result'] == 'READY_FOR_UNSIGNED_CANDIDATE_BUILD'
    for name in ('release_approved', 'deployment_authorized', 'signature_verified',
                 'pilot_accepted', 'fresh_install_concurrency_proven'):
        assert report[name] is False



def _stage_general_source(root):
    from clientflow_69f_candidate_contract import GENERAL_PINS
    from scripts.tests.qualification_registry_fixture import (
        historical_1256_registry_bytes, historical_1256_1257_transaction_bytes,
        historical_1256_1259_controller_bytes,
    )
    for name in (*GENERAL_PINS, 'client/VERSION', 'client/release/release-input.json'):
        source = 'backend/service1/clientflow_release_catalog_1254_closed.stage.json' if name == 'backend/service1/clientflow_release_catalog.json' else name
        raw = (historical_1256_registry_bytes()
               if name == 'backend/service1/clientflow_managed_release_registry.json'
               else historical_1256_1257_transaction_bytes()
               if name == 'client/release/lib/clientflow_release/transaction.py'
               else historical_1256_1259_controller_bytes()
               if name == 'client/release/lib/clientflow_release/update_controller.py'
               else (REPO / source).read_bytes())
        (root / name).write_bytes(raw)
        _rehash(root, name)
    # Reconstruct the exact historical identity, not today's source identity.
    (root / 'client/VERSION').write_text('1.4.6\n')
    _rehash(root, 'client/VERSION')
    input_path = root / 'client/release/release-input.json'
    inputs = json.loads(input_path.read_bytes())
    inputs['release_sequence'] = 1256
    input_path.write_text(json.dumps(inputs) + '\n')
    _rehash(root, 'client/release/release-input.json')


def test_registered_1255_cannot_be_rebuilt_from_new_source(tmp_path):
    root = _copy_repository(tmp_path)
    _stage_general_source(root)
    (root / 'client/VERSION').write_text('1.4.5\n')
    _rehash(root, 'client/VERSION')
    path = root / 'client/release/release-input.json'
    inputs = json.loads(path.read_bytes())
    inputs['release_sequence'] = 1255
    path.write_text(json.dumps(inputs) + '\n')
    _rehash(root, 'client/release/release-input.json')
    report = gate.inspect(root)
    assert report['source_verified'] and not report['candidate_identity_advanced']
    assert not report['release_approved'] and not report['deployment_authorized']


@pytest.mark.parametrize('name', [
    'backend/service1/clientflow_managed_release_registry.json',
    'backend/service1/clientflow_1255_successor_approval.json',
    'client/release/rollback-trust.json',
    'client/release/lib/clientflow_release/update_controller.py',
])
def test_general_candidate_rejects_rehashed_pin_changes(tmp_path, name):
    root = _copy_repository(tmp_path)
    _stage_general_source(root)
    path = root / name
    path.write_bytes(path.read_bytes() + b'\n')
    _rehash(root, name)
    report = gate.inspect(root)
    assert not report['candidate_identity_advanced']
    assert not report['deployment_authorized']


def test_original_1256_build_base_remains_verifiable_only_in_historical_fixture(tmp_path):
    root = _copy_repository(tmp_path)
    _stage_general_source(root)
    report = gate.inspect(root)
    assert report['source_verified'] and report['candidate_identity_advanced']
    assert report['result'] == 'READY_FOR_UNSIGNED_CANDIDATE_BUILD'
    assert not report['release_approved'] and not report['deployment_authorized']


def _stage_corrected_source(root):
    from clientflow_69f_candidate_contract import CORRECTED_PINS
    from scripts.tests.qualification_registry_fixture import (
        closed_1255_catalog_bytes, historical_1257_build_registry_bytes, historical_1256_1257_transaction_bytes,
        historical_1256_1259_controller_bytes,
    )
    for name in (*CORRECTED_PINS, 'client/VERSION', 'client/release/release-input.json'):
        raw = (closed_1255_catalog_bytes()
               if name == 'backend/service1/clientflow_release_catalog.json'
               else historical_1257_build_registry_bytes()
               if name == 'backend/service1/clientflow_managed_release_registry.json'
               else historical_1256_1257_transaction_bytes()
               if name == 'client/release/lib/clientflow_release/transaction.py'
               else historical_1256_1259_controller_bytes()
               if name == 'client/release/lib/clientflow_release/update_controller.py'
               else (REPO / name).read_bytes())
        (root / name).write_bytes(raw)
        _rehash(root, name)
    # Restore the historical identity, not today's 1258 identity.
    (root / 'client/VERSION').write_text('1.4.7\n')
    _rehash(root, 'client/VERSION')
    input_path = root / 'client/release/release-input.json'
    inputs = json.loads(input_path.read_bytes())
    inputs['release_sequence'] = 1257
    input_path.write_text(json.dumps(inputs) + '\n')
    _rehash(root, 'client/release/release-input.json')


def test_historical_corrected_candidate_build_eligible_only(tmp_path):
    root = _copy_repository(tmp_path)
    _stage_corrected_source(root)
    report = gate.inspect(root)
    assert report['source_verified'] and report['candidate_identity_advanced']
    assert report['result'] == 'READY_FOR_UNSIGNED_CANDIDATE_BUILD'
    assert not report['release_approved'] and not report['deployment_authorized']


def test_registered_1256_cannot_be_rebuilt_from_corrected_source(tmp_path):
    root = _copy_repository(tmp_path)
    _stage_corrected_source(root)
    (root / 'client/VERSION').write_text('1.4.6\n')
    _rehash(root, 'client/VERSION')
    input_path = root / 'client/release/release-input.json'
    inputs = json.loads(input_path.read_bytes())
    inputs['release_sequence'] = 1256
    input_path.write_text(json.dumps(inputs) + '\n')
    _rehash(root, 'client/release/release-input.json')
    report = gate.inspect(root)
    assert report['source_verified'] and not report['candidate_identity_advanced']
    assert not report['release_approved'] and not report['deployment_authorized']


@pytest.mark.parametrize('name', [
    'backend/service1/clientflow_managed_release_registry.json',
    'backend/service1/clientflow_1256_successor_approval.json',
    'client/release/lib/clientflow_release/runtime_prepare.py',
    'client/release/lib/clientflow_release/runtime_record_evidence.py',
    'client/release/lib/clientflow_release/managed_rollback_preparation.py',
    'client/release/rollback-trust.json',
])
def test_corrected_candidate_rejects_rehashed_pin_changes(tmp_path, name):
    root = _copy_repository(tmp_path)
    _stage_corrected_source(root)
    assert gate.inspect(root)['candidate_identity_advanced']
    path = root / name
    path.write_bytes(path.read_bytes() + b'\n')
    _rehash(root, name)
    report = gate.inspect(root)
    assert report['checks']['complete_sha256_manifest']['pass']
    assert not report['candidate_identity_advanced']
    assert not report['deployment_authorized']


def test_corrected_candidate_rejects_existing_approval_lock(tmp_path):
    root = _copy_repository(tmp_path)
    _stage_corrected_source(root)
    assert gate.inspect(root)['candidate_identity_advanced']
    (root / 'backend/service1/clientflow_1257_successor_approval.json').write_text('{}')
    assert not gate.inspect(root)['candidate_identity_advanced']

def _stage_cache_fixed_source(root):
    from clientflow_69f_candidate_contract import CACHE_FIXED_PINS
    from scripts.tests.qualification_registry_fixture import historical_1258_source_bytes
    for name in (*CACHE_FIXED_PINS, 'client/VERSION', 'client/release/release-input.json'):
        raw = historical_1258_source_bytes(name)
        (root / name).write_bytes(raw)
        _rehash(root, name)


def test_registered_1257_not_rebuildable_from_cache_fixed_base(tmp_path):
    root = _copy_repository(tmp_path)
    _stage_cache_fixed_source(root)
    (root / 'client/VERSION').write_text('1.4.7\n')
    _rehash(root, 'client/VERSION')
    path = root / 'client/release/release-input.json'
    inputs = json.loads(path.read_bytes())
    inputs['release_sequence'] = 1257
    path.write_text(json.dumps(inputs) + '\n')
    _rehash(root, 'client/release/release-input.json')
    report = gate.inspect(root)
    assert report['source_verified'] and not report['candidate_identity_advanced']
    assert not report['release_approved'] and not report['deployment_authorized']


@pytest.mark.parametrize('name', [
    'backend/service1/clientflow_managed_release_registry.json',
    'backend/service1/clientflow_1257_correction_evidence.stage.json',
    'client/libexec/update-controller',
    'client/systemd/clientflow-update-controller.service',
    'client/systemd/clientflow-system-broker.service',
    'client/release/lib/clientflow_release/transaction.py',
])
def test_cache_fixed_candidate_rejects_rehashed_pin_changes(tmp_path, name):
    root = _copy_repository(tmp_path)
    _stage_cache_fixed_source(root)
    assert gate.inspect(root)['candidate_identity_advanced']
    path = root / name
    path.write_bytes(path.read_bytes() + b'\n')
    _rehash(root, name)
    report = gate.inspect(root)
    assert report['checks']['complete_sha256_manifest']['pass']
    assert not report['candidate_identity_advanced']
    assert not report['deployment_authorized']


def test_cache_fixed_candidate_rejects_existing_approval_lock(tmp_path):
    root = _copy_repository(tmp_path)
    _stage_cache_fixed_source(root)
    assert gate.inspect(root)['candidate_identity_advanced']
    (root / 'backend/service1/clientflow_1258_successor_approval.json').write_text('{}')
    assert not gate.inspect(root)['candidate_identity_advanced']


def _stage_sealed_successor(root):
    from clientflow_69f_candidate_contract import SEALED_SUCCESSOR_PINS
    from scripts.tests.qualification_registry_fixture import historical_1259_source_bytes
    for name in (*SEALED_SUCCESSOR_PINS, 'client/VERSION', 'client/release/release-input.json'):
        (root / name).write_bytes(historical_1259_source_bytes(name))
        _rehash(root, name)


@pytest.mark.parametrize('name', [
    'backend/service1/clientflow_managed_release_registry.json',
    'client/release/lib/clientflow_release/transaction.py',
    'client/release/lib/clientflow_release/managed_rollback_closure.py',
    'client/runtime/clientflow_runtime/system_broker.py',
    'client/systemd/clientflow-system-broker.service',
])
def test_sealed_successor_rejects_rehashed_pin_changes(tmp_path, name):
    root = _copy_repository(tmp_path)
    _stage_sealed_successor(root)
    assert gate.inspect(root)['candidate_identity_advanced']
    path = root / name
    path.write_bytes(path.read_bytes() + b'\n')
    _rehash(root, name)
    report = gate.inspect(root)
    assert report['checks']['complete_sha256_manifest']['pass']
    assert not report['candidate_identity_advanced']
    assert not report['deployment_authorized']


def test_sealed_successor_refuses_registered_identity_or_approval_lock(tmp_path):
    root = _copy_repository(tmp_path)
    _stage_sealed_successor(root)
    assert gate.inspect(root)['candidate_identity_advanced']
    lock = root / 'backend/service1/clientflow_1259_successor_approval.json'
    lock.write_text('{}')
    assert not gate.inspect(root)['candidate_identity_advanced']
    lock.unlink()
    from scripts.tests.qualification_registry_fixture import historical_1258_source_bytes
    for name in ('client/VERSION', 'client/release/release-input.json'):
        (root / name).write_bytes(historical_1258_source_bytes(name))
        _rehash(root, name)
    assert not gate.inspect(root)['candidate_identity_advanced']
