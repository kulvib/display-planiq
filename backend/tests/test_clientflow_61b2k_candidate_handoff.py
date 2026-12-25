"""61B-2K: offline handoff must fail closed, on both sides of manual approval."""
from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import shutil
import sys
from pathlib import Path
import tarfile

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / 'scripts/verify_clientflow_candidate_handoff.py'
sys.path.insert(0, str(ROOT / "scripts"))
spec = importlib.util.spec_from_file_location('clientflow_61b2k_handoff', SCRIPT)
assert spec and spec.loader
handoff_gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(handoff_gate)
SHA = 'a' * 40
EPOCH = 1700000000
TRANSPORT = 'b' * 64
RELEASE = 'clientflow-1.3.45-seq-1246'
CANDIDATE = RELEASE + '-candidate.tar'
INSTALLER = 'clientflow-installer-1.3.45.pyz'


def _save(path: Path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, sort_keys=True, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')


def _hash(data: bytes):
    return hashlib.sha256(data).hexdigest()


def _add_member(tar: tarfile.TarFile, name: str, data: bytes):
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.uid = info.gid = 0
    info.mtime = EPOCH
    info.mode = 0o644
    tar.addfile(info, io.BytesIO(data))


def _reindex(handoff: Path):
    names = {CANDIDATE, INSTALLER, 'clientflow-payload.tar', 'manifest.candidate.json'}
    entries = {n: {'size': (handoff / n).stat().st_size,
                   'sha256': _hash((handoff / n).read_bytes())} for n in sorted(names)}
    (handoff / 'SHA256SUMS').write_text(''.join(f"{entries[n]['sha256']}  {n}\n" for n in sorted(names)))
    record = json.loads((handoff / 'REPRODUCIBILITY.json').read_text())
    record['artifacts'] = {**entries, 'SHA256SUMS': {
        'size': (handoff / 'SHA256SUMS').stat().st_size,
        'sha256': _hash((handoff / 'SHA256SUMS').read_bytes())}}
    _save(handoff / 'REPRODUCIBILITY.json', record)


@pytest.fixture
def scenario(tmp_path: Path):
    repo = tmp_path / 'repo'
    handoff = tmp_path / 'handoff'
    handoff.mkdir()
    (repo / 'client').mkdir(parents=True)
    (repo / 'client/VERSION').write_text('1.3.45\n')
    _save(repo / 'client/release/release-input.json', {
        'release_sequence': 1246, 'runtime_python': '3.13.14',
        'architecture': 'amd64', 'minimum_ubuntu_lts': '26.04'})
    _save(repo / 'client/release/release-build-toolchain.json', {
        'python': '3.13.14', 'pip': '26.1.2', 'setuptools': '83.0.0'})
    for name in (
        'backend/service1/clientflow_release_catalog.json',
        'backend/service1/clientflow_release_catalog_1246_pilot.stage.json',
        'backend/service1/clientflow_pilot_1246_approval.json',
    ):
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / name, path)
    # Keep the historical unsigned-1246 handoff isolated from the active 1247
    # production catalog. This fixture must remain an exact 1246 source state.
    shutil.copy2(
        ROOT / 'backend/service1/clientflow_release_catalog_1246_pilot.stage.json',
        repo / 'backend/service1/clientflow_release_catalog.json',
    )
    _save(repo / 'backend/service1/clientflow_1245_fleet_acceptance.json', {
        'physical_pilot_accepted': False})
    payload = b'this-is-a-synthetic-test-payload'
    installer = b'#!/usr/bin/env python3\n'
    (handoff / 'clientflow-payload.tar').write_bytes(payload)
    (handoff / INSTALLER).write_bytes(installer)
    manifest = {
        'version': '1.3.45', 'release_sequence': 1246, 'release_id': RELEASE,
        'source_date_epoch': EPOCH, 'source': {'commit': SHA, 'dirty': False},
        'deployable': False, 'release_approval': {'reference': None, 'candidate_sha256': None},
        'activation': {'automatic': False, 'requires_manual_approval': True},
        'runtime': {'offline_wheelhouse_complete': True, 'python': '3.13.14'},
        'platform': {'architecture': 'amd64', 'minimum_lts': '26.04'},
        'payload': {'file': 'clientflow-payload.tar', 'size': len(payload), 'sha256': _hash(payload)},
        'fresh_installer': {'file': INSTALLER, 'size': len(installer), 'sha256': _hash(installer)},
    }
    _save(handoff / 'manifest.candidate.json', manifest)
    with tarfile.open(handoff / CANDIDATE, 'w', format=tarfile.PAX_FORMAT) as tar:
        _add_member(tar, 'manifest.json', (handoff / 'manifest.candidate.json').read_bytes())
        _add_member(tar, 'clientflow-payload.tar', payload)
        _add_member(tar, INSTALLER, installer)
    _save(handoff / 'REPRODUCIBILITY.json', {
        'schema_version': 1, 'reproducible': True,
        'release_id': RELEASE, 'version': '1.3.45', 'release_sequence': 1246,
        'source_commit': SHA, 'source_date_epoch': EPOCH,
        'runtime_inputs_transport_sha256': TRANSPORT,
        'build_toolchain': {'python': '3.13.14', 'pip': '26.1.2', 'setuptools': '83.0.0'},
        'artifacts': {}})
    _reindex(handoff)
    return repo, handoff


def _verify(scenario):
    repo, handoff = scenario
    return handoff_gate.verify(repo, handoff, source_sha=SHA,
                               candidate_sha256=_hash((handoff / CANDIDATE).read_bytes()),
                               installer_sha256=_hash((handoff / INSTALLER).read_bytes()),
                               runtime_transport_sha256=TRANSPORT)


def test_valid_synthetic_unsigned_handoff_passes_without_approval(scenario):
    result = _verify(scenario)
    assert result['result'] == 'VERIFIED_UNSIGNED_HANDOFF_ONLY'
    assert result['release_id'] == RELEASE
    assert result['release_approved'] is False
    assert result['deployment_authorized'] is False
    assert result['physical_pilot_accepted'] is False


@pytest.mark.parametrize('attack', [
    'extra_file', 'missing_file', 'tampered_payload', 'tampered_manifest',
    'altered_installer', 'wrong_source', 'wrong_transport', 'already_approved',
    'already_deployable', 'auto_activation', 'incomplete_runtime',
    'changed_catalog', 'accepted_pilot', 'duplicate_checksums',
    'symlink_installer', 'rehashed_loose_payload', 'rehashed_manifest_only',
    'embedded_duplicate', 'embedded_symlink', 'unexpected_tar_entry',
    'tampered_reproducibility', 'wrong_epoch', 'wrong_build_toolchain',
])
def test_modified_or_unsafe_handoff_fails_closed(tmp_path, scenario, attack):
    repo, handoff = scenario
    if attack == 'extra_file':
        (handoff / 'extra').write_bytes(b'extra')
    elif attack == 'missing_file':
        (handoff / INSTALLER).unlink()
    elif attack == 'tampered_payload':
        (handoff / 'clientflow-payload.tar').write_bytes(b'changed')
    elif attack == 'altered_installer':
        (handoff / INSTALLER).write_bytes(b'changed')
    elif attack == 'tampered_manifest':
        with (handoff / 'manifest.candidate.json').open('ab') as f: f.write(b' ')
    elif attack == 'wrong_source':
        with pytest.raises(handoff_gate.HandoffError):
            handoff_gate.verify(repo, handoff, source_sha='f' * 40)
        return
    elif attack == 'wrong_transport':
        with pytest.raises(handoff_gate.HandoffError):
            handoff_gate.verify(repo, handoff, source_sha=SHA, runtime_transport_sha256='0'*64)
        return
    elif attack in ('already_approved','already_deployable','auto_activation','incomplete_runtime'):
        path = handoff / 'manifest.candidate.json'
        obj = json.loads(path.read_text())
        if attack == 'already_approved': obj['release_approval']['reference'] = 'test'
        if attack == 'already_deployable': obj['deployable'] = True
        if attack == 'auto_activation': obj['activation']['automatic'] = True
        if attack == 'incomplete_runtime': obj['runtime']['offline_wheelhouse_complete'] = False
        _save(path, obj)
        _reindex(handoff)
    elif attack == 'changed_catalog':
        path = repo / 'backend/service1/clientflow_release_catalog.json'
        obj = json.loads(path.read_text());obj['latest_stable'] = '1.3.45';_save(path,obj)
    elif attack == 'accepted_pilot':
        _save(repo / 'backend/service1/clientflow_1245_fleet_acceptance.json', {'physical_pilot_accepted':True})
    elif attack == 'duplicate_checksums':
        path = handoff / 'SHA256SUMS';path.write_text(path.read_text()+path.read_text().splitlines()[0]+'\n')
        record_path = handoff / 'REPRODUCIBILITY.json'
        record = json.loads(record_path.read_text())
        record['artifacts']['SHA256SUMS'] = {'size': path.stat().st_size, 'sha256': _hash(path.read_bytes())}
        _save(record_path, record)
    elif attack == 'symlink_installer':
        path = handoff / INSTALLER; data = path.read_bytes(); path.unlink(); tmp = tmp_path / 'other';tmp.write_bytes(data); path.symlink_to(tmp)
    elif attack == 'rehashed_loose_payload':
        (handoff / 'clientflow-payload.tar').write_bytes(b'changed and rehashed');_reindex(handoff)
    elif attack == 'rehashed_manifest_only':
        path = handoff / 'manifest.candidate.json';obj=json.loads(path.read_text());obj['release_id']='clientflow-1.3.44-seq-1245';_save(path,obj);_reindex(handoff)
    elif attack in ('embedded_duplicate','embedded_symlink','unexpected_tar_entry'):
        path = handoff / CANDIDATE
        # Append to a valid tar to prove a duplicate/unsafe member cannot be ignored.
        with tarfile.open(path, 'a') as tar:
            if attack == 'embedded_duplicate':
                _add_member(tar, 'manifest.json', b'{}')
            elif attack == 'embedded_symlink':
                info = tarfile.TarInfo('marker'); info.type=tarfile.SYMTYPE;info.linkname='../etc/passwd';tar.addfile(info)
            else:
                _add_member(tar, '../escape', b'bad')
        _reindex(handoff)
    elif attack in ('tampered_reproducibility','wrong_epoch','wrong_build_toolchain'):
        path = handoff / 'REPRODUCIBILITY.json';obj=json.loads(path.read_text())
        if attack=='tampered_reproducibility':obj['reproducible']=False
        if attack=='wrong_epoch':obj['source_date_epoch']+=1
        if attack=='wrong_build_toolchain':obj['build_toolchain']['pip']='1.0'
        _save(path,obj)
    with pytest.raises((handoff_gate.HandoffError, OSError, KeyError, TypeError, ValueError)):
        _verify(scenario)


def test_workflows_run_same_strict_handoff_gate_before_attestation_and_manual_approval():
    build = (ROOT / '.github/workflows/release-build.yml').read_text()
    approve = (ROOT / '.github/workflows/release-approve.yml').read_text()
    assert build.count('python scripts/verify_clientflow_candidate_handoff.py') == 2
    assert build.count('--source-preflight-only') == 1
    assert build.index('Require exact candidate handoff source policy before building') < build.index('python scripts/clientflow_build_transport.py')
    assert build.index('--source-preflight-only') < build.index('python scripts/clientflow_build_transport.py') < build.index('python scripts/materialize_clientflow_runtime_inputs.py')
    assert build.index('--source-preflight-only') < build.index('Build unapproved candidate from exact source and epoch')
    assert approve.count('/usr/bin/python3 scripts/verify_clientflow_candidate_handoff.py') == 1
    assert build.index('Verify complete unapproved candidate handoff') < build.index('Attest reproducible candidate provenance')
    assert approve.index('Reverify exact unapproved candidate handoff') < approve.index('Approve exact candidate with canonical source approval gate')
    for content in (build, approve):
        assert '--expected-source-sha' in content
        assert '--handoff "$RUNNER_TEMP/handoff"' in content
        assert not any(action in content[content.rindex('verify_clientflow_candidate_handoff.py'):content.rindex('verify_clientflow_candidate_handoff.py')+150]
                       for action in ('--approve-release', '--publish-release'))
        assert yaml.safe_load(content)['on']['workflow_dispatch']['inputs']
    assert '--source-preflight-only' not in approve
    assert '--source-preflight-only' not in build[build.index('Verify complete unapproved candidate handoff'):]


def test_actual_source_catalog_preserves_stable_1245_and_only_update_only_1248():
    from scripts.tests.qualification_registry_fixture import reviewed_source_identity
    version, sequence = reviewed_source_identity(ROOT)
    assert (ROOT / 'client/VERSION').read_text().strip() == version
    inputs = json.loads((ROOT / 'client/release/release-input.json').read_text())
    assert inputs['release_sequence'] == sequence
    cat = json.loads((ROOT / 'backend/service1/clientflow_release_catalog_1248_pilot.stage.json').read_text())
    assert cat['latest_stable'] == cat['default_install_version'] == '1.3.44'
    assert cat['catalog_sequence'] == 1248
    assert len(cat['releases']) == 3
    assert [entry['release_id'] for entry in cat['releases']] == [
        'clientflow-1.3.44-seq-1245',
        'clientflow-1.3.46-seq-1247',
        'clientflow-1.3.47-seq-1248',
    ]
    assert sum(entry['installable'] is True for entry in cat['releases']) == 1
    assert all(entry['rollback_allowed'] is False for entry in cat['releases'])
    assert cat['releases'][2]['installable'] is False
    assert cat['releases'][2]['install_modes'] == ['in_place_update']
    assert cat['releases'][2]['min_current_version'] == cat['releases'][2]['max_current_version'] == '1.3.46'
    fleet = json.loads((ROOT / 'backend/service1/clientflow_1245_fleet_acceptance.json').read_text())
    assert fleet['physical_pilot_accepted'] is False


def test_current_approved_1248_handoff_accepts_only_exact_pinned_1248_catalog(tmp_path):
    """Regression: exact current 1248 stage may verify 1248 source provenance."""
    repo = tmp_path / "repo"
    paths = [
        'backend/service1/clientflow_release_catalog.json',
        'backend/service1/clientflow_release_catalog_1246_pilot.stage.json',
        'backend/service1/clientflow_pilot_1246_approval.json',
        'backend/service1/clientflow_release_catalog_1247_pilot.stage.json',
        'backend/service1/clientflow_pilot_1247_approval.json',
        'backend/service1/clientflow_release_catalog_1248_pilot.stage.json',
        'backend/service1/clientflow_pilot_1248_approval.json',
    ]
    for name in paths:
        destination = repo / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / (paths[5] if name == paths[0] else name), destination)

    assert handoff_gate._verify_original_catalog(repo, "clientflow-1.3.47-seq-1248", 1248) is None
    active_path = repo / paths[0]
    catalog = json.loads(active_path.read_text())
    catalog['releases'][2]['installable'] = True  # unauthorized promotion
    _save(active_path, catalog)
    with pytest.raises(handoff_gate.HandoffError, match='stable_catalog_changed'):
        handoff_gate._verify_original_catalog(repo, 'clientflow-1.3.47-seq-1248', 1248)

    # A rollback to the valid 1246 pilot catalog is also not a valid base for 1248.
    shutil.copy2(ROOT / paths[1], active_path)
    with pytest.raises(handoff_gate.HandoffError, match='stable_catalog_changed'):
        handoff_gate._verify_original_catalog(repo, 'clientflow-1.3.47-seq-1248', 1248)


def test_full_unsigned_1248_handoff_with_exact_active_1248_catalog(scenario):
    """End-to-end reproduction of the gate reached in 1248 release-build CI."""
    repo, handoff = scenario
    for name in (
        'backend/service1/clientflow_release_catalog.json',
        'backend/service1/clientflow_release_catalog_1247_pilot.stage.json',
        'backend/service1/clientflow_pilot_1247_approval.json',
        'backend/service1/clientflow_release_catalog_1248_pilot.stage.json',
        'backend/service1/clientflow_pilot_1248_approval.json',
    ):
        source = 'backend/service1/clientflow_release_catalog_1248_pilot.stage.json' if name.endswith('/clientflow_release_catalog.json') else name
        shutil.copy2(ROOT / source, repo / name)
    (repo / 'client/VERSION').write_text('1.3.47\n')
    source_inputs = json.loads((repo / 'client/release/release-input.json').read_text())
    source_inputs['release_sequence'] = 1248
    _save(repo / 'client/release/release-input.json', source_inputs)

    release_id = 'clientflow-1.3.47-seq-1248'
    candidate = release_id + '-candidate.tar'
    installer = 'clientflow-installer-1.3.47.pyz'
    (handoff / INSTALLER).rename(handoff / installer)
    (handoff / CANDIDATE).unlink()
    manifest_path = handoff / 'manifest.candidate.json'
    manifest = json.loads(manifest_path.read_text())
    manifest.update(version='1.3.47', release_sequence=1248, release_id=release_id)
    manifest['fresh_installer']['file'] = installer
    _save(manifest_path, manifest)
    with tarfile.open(handoff / candidate, 'w', format=tarfile.PAX_FORMAT) as archive:
        for member, blob in (
            ('manifest.json', manifest_path.read_bytes()),
            ('clientflow-payload.tar', (handoff / 'clientflow-payload.tar').read_bytes()),
            (installer, (handoff / installer).read_bytes()),
        ):
            _add_member(archive, member, blob)

    artifact_names = sorted({candidate, installer, 'clientflow-payload.tar', 'manifest.candidate.json'})
    sums = ''.join(f'{_hash((handoff / name).read_bytes())}  {name}\n' for name in artifact_names)
    (handoff / 'SHA256SUMS').write_text(sums)
    record_path = handoff / 'REPRODUCIBILITY.json'
    record = json.loads(record_path.read_text())
    record.update(version='1.3.47', release_sequence=1248, release_id=release_id)
    record['artifacts'] = {
        name: {'size': (handoff / name).stat().st_size, 'sha256': _hash((handoff / name).read_bytes())}
        for name in artifact_names + ['SHA256SUMS']
    }
    _save(record_path, record)

    verified = handoff_gate.verify(
        repo, handoff, source_sha=SHA,
        candidate_sha256=_hash((handoff / candidate).read_bytes()),
        installer_sha256=_hash((handoff / installer).read_bytes()),
        runtime_transport_sha256=TRANSPORT,
    )
    assert verified['result'] == 'VERIFIED_UNSIGNED_HANDOFF_ONLY'
    assert verified['release_id'] == release_id
    assert verified['release_approved'] is False
    assert verified['deployment_authorized'] is False


def test_actual_sealed_successor_source_preflight_does_not_authorize_release(scenario):
    from scripts.tests.qualification_registry_fixture import reviewed_source_identity, registered_source_identity
    version, sequence = reviewed_source_identity(ROOT)
    if (version, sequence) == registered_source_identity(ROOT):
        with pytest.raises(handoff_gate.HandoffError, match='stable_catalog_changed'):
            handoff_gate.source_preflight(ROOT)
    else:
        current = handoff_gate.source_preflight(ROOT)
        assert current['release_id'] == f'clientflow-{version}-seq-{sequence}'
        assert not current['artifact_verified'] and not current['release_approved']
        assert not current['deployment_authorized'] and not current['physical_pilot_accepted']
    repo, _, _, _ = _scenario_closed(scenario, '1.4.8', 1258)
    report = handoff_gate.source_preflight(repo)
    assert report['release_id'] == 'clientflow-1.4.8-seq-1258'
    assert not report['release_approved'] and not report['deployment_authorized']
    for version, sequence in [('1.4.5', 1255), ('1.4.6', 1256), ('1.4.7', 1257), ('1.4.8', 1258)]:
        with pytest.raises(handoff_gate.HandoffError, match='stable_catalog_changed'):
            handoff_gate._verify_original_catalog(ROOT, f"clientflow-{version}-seq-{sequence}", sequence)


def _scenario_closed(scenario, version, seq):
    repo, handoff = scenario
    # Reconstruct the historical pre-1252/1253 build catalog and every pin.
    # Never substitute today's promoted selector or mock the catalog check.
    names = (
        'client/VERSION', 'client/release/release-input.json',
        'client/release/release-build-toolchain.json',
        'backend/service1/clientflow_release_catalog.json',
        'backend/service1/clientflow_release_catalog_1246_pilot.stage.json',
        'backend/service1/clientflow_pilot_1246_approval.json',
        'backend/service1/clientflow_release_catalog_1247_pilot.stage.json',
        'backend/service1/clientflow_pilot_1247_approval.json',
        'backend/service1/clientflow_release_catalog_1248_pilot.stage.json',
        'backend/service1/clientflow_pilot_1248_approval.json',
        'backend/service1/clientflow_release_catalog_1250_closed.stage.json',
        'backend/service1/clientflow_pilot_1250_approval.json',
        'backend/service1/clientflow_release_catalog_1251_closed.stage.json',
        'backend/service1/clientflow_pilot_1251_approval.json',
        'backend/service1/clientflow_1251_archive_inventory.json',
        'backend/service1/clientflow_1245_fleet_acceptance.json',
    )
    for name in names:
        source = 'backend/service1/clientflow_release_catalog_1251_closed.stage.json' if name.endswith('/clientflow_release_catalog.json') else name
        shutil.copy2(ROOT / source, repo / name)
    (repo / 'client/VERSION').write_text(version + '\n')
    input_path = repo / 'client/release/release-input.json'
    inputs = json.loads(input_path.read_text())
    inputs['release_sequence'] = seq
    _save(input_path, inputs)
    if seq == 1253:
        for name in ('backend/service1/clientflow_managed_release_registry.json',
                     'backend/service1/clientflow_pilot_1252_approval.json',
                     'client/release/rollback-trust.json'):
            shutil.copy2(ROOT / name, repo / name)
        from scripts.tests.qualification_registry_fixture import baseline_bytes
        (repo / 'backend/service1/clientflow_managed_release_registry.json').write_bytes(baseline_bytes())
        from scripts.tests.qualification_registry_fixture import historical_1254_input
        (repo / 'client/release/rollback-trust.json').write_bytes(
            historical_1254_input('client/release/rollback-trust.json'))
    if seq == 1254:
        from clientflow_69f_candidate_contract import SUCCESSOR_PINS
        for name in SUCCESSOR_PINS:
            destination = repo / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            source = 'backend/service1/clientflow_release_catalog_1252_closed.stage.json' if name == 'backend/service1/clientflow_release_catalog.json' else name
            shutil.copy2(ROOT / source, destination)
        from scripts.tests.qualification_registry_fixture import pre_rotation_bytes, historical_1254_controller_bytes
        (repo / 'backend/service1/clientflow_managed_release_registry.json').write_bytes(pre_rotation_bytes())
        (repo / 'client/release/lib/clientflow_release/update_controller.py').write_bytes(historical_1254_controller_bytes())
        from scripts.tests.qualification_registry_fixture import historical_1254_input
        (repo / 'client/release/rollback-trust.json').write_bytes(
            historical_1254_input('client/release/rollback-trust.json'))
    if seq == 1255:
        # Use the complete canonical input, not the legacy minimal fixture.
        inputs = json.loads((ROOT / 'client/release/release-input.json').read_bytes())
        inputs['release_sequence'] = seq
        _save(input_path, inputs)
        from clientflow_69f_candidate_contract import ORDINARY_PINS
        # verified_mode also checks the immutable closed-1252 approval.
        for name in (*ORDINARY_PINS, 'backend/service1/clientflow_pilot_1252_approval.json'):
            destination = repo / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            source = ('client/release/rollback-trust.next.json'
                      if name == 'client/release/rollback-trust.json' else
                      'backend/service1/clientflow_release_catalog_1252_closed.stage.json' if name == 'backend/service1/clientflow_release_catalog.json' else name)
            shutil.copy2(ROOT / source, destination)
        from scripts.tests.qualification_registry_fixture import (
            pre_1255_registration_bytes, historical_1255_transaction_bytes, historical_1255_controller_bytes,
        )
        (repo / 'backend/service1/clientflow_managed_release_registry.json').write_bytes(pre_1255_registration_bytes())
        (repo / 'client/release/lib/clientflow_release/transaction.py').write_bytes(
            historical_1255_transaction_bytes())
        (repo / 'client/release/lib/clientflow_release/update_controller.py').write_bytes(
            historical_1255_controller_bytes())
    if seq == 1256:
        from clientflow_69f_candidate_contract import GENERAL_PINS
        for name in (*GENERAL_PINS, 'backend/service1/clientflow_pilot_1252_approval.json',
                     'backend/service1/clientflow_release_catalog_1252_closed.stage.json'):
            destination = repo / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            source = 'backend/service1/clientflow_release_catalog_1254_closed.stage.json' if name == 'backend/service1/clientflow_release_catalog.json' else name
            shutil.copy2(ROOT / source, destination)
        from scripts.tests.qualification_registry_fixture import (
            historical_1256_registry_bytes, historical_1256_1257_transaction_bytes,
            historical_1256_1259_controller_bytes,
        )
        (repo / 'backend/service1/clientflow_managed_release_registry.json').write_bytes(
            historical_1256_registry_bytes())
        (repo / 'client/release/lib/clientflow_release/transaction.py').write_bytes(
            historical_1256_1257_transaction_bytes())
        (repo / 'client/release/lib/clientflow_release/update_controller.py').write_bytes(
            historical_1256_1259_controller_bytes())
        inputs = json.loads((ROOT / 'client/release/release-input.json').read_bytes())
        inputs['release_sequence'] = 1256
        _save(input_path, inputs)
    if seq == 1257:
        from clientflow_69f_candidate_contract import CORRECTED_PINS
        for name in (*CORRECTED_PINS, 'backend/service1/clientflow_pilot_1252_approval.json',
                     'backend/service1/clientflow_release_catalog_1252_closed.stage.json',
                     'backend/service1/clientflow_release_catalog_1254_closed.stage.json',
                     'backend/service1/clientflow_release_catalog_1255_closed.stage.json'):
            destination = repo / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / name, destination)
        from scripts.tests.qualification_registry_fixture import (
            closed_1255_catalog_bytes, historical_1257_build_registry_bytes, historical_1256_1257_transaction_bytes,
            historical_1256_1259_controller_bytes,
        )
        (repo / 'backend/service1/clientflow_release_catalog.json').write_bytes(closed_1255_catalog_bytes())
        (repo / 'backend/service1/clientflow_managed_release_registry.json').write_bytes(
            historical_1257_build_registry_bytes())
        (repo / 'client/release/lib/clientflow_release/transaction.py').write_bytes(
            historical_1256_1257_transaction_bytes())
        (repo / 'client/release/lib/clientflow_release/update_controller.py').write_bytes(
            historical_1256_1259_controller_bytes())
        inputs = json.loads((ROOT / 'client/release/release-input.json').read_bytes())
        inputs['release_sequence'] = 1257
        _save(input_path, inputs)
    if seq == 1258:
        from clientflow_69f_candidate_contract import CACHE_FIXED_PINS
        from scripts.tests.qualification_registry_fixture import historical_1258_source_bytes
        for name in (*CACHE_FIXED_PINS, 'backend/service1/clientflow_pilot_1252_approval.json',
                     'backend/service1/clientflow_release_catalog_1252_closed.stage.json',
                     'backend/service1/clientflow_release_catalog_1254_closed.stage.json',
                     'backend/service1/clientflow_release_catalog_1255_closed.stage.json'):
            destination = repo / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(historical_1258_source_bytes(name))
        input_path.write_bytes(historical_1258_source_bytes('client/release/release-input.json'))
    if seq == 1259:
        from clientflow_69f_candidate_contract import SEALED_SUCCESSOR_PINS
        from scripts.tests.qualification_registry_fixture import historical_1259_source_bytes
        # The handoff also verifies the entire immutable closed-catalog chain.
        for name in (*SEALED_SUCCESSOR_PINS, 'client/VERSION', 'client/release/release-input.json',
                     'backend/service1/clientflow_release_catalog_1252_closed.stage.json',
                     'backend/service1/clientflow_release_catalog_1254_closed.stage.json',
                     'backend/service1/clientflow_release_catalog_1255_closed.stage.json'):
            destination = repo / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(historical_1259_source_bytes(name))
    rid = f'clientflow-{version}-seq-{seq}'
    candidate = rid + '-candidate.tar'
    installer = f'clientflow-installer-{version}.pyz'
    (handoff / INSTALLER).rename(handoff / installer)
    (handoff / CANDIDATE).unlink()
    manifest_path = handoff / 'manifest.candidate.json'
    manifest = json.loads(manifest_path.read_text())
    manifest.update(version=version, release_sequence=seq, release_id=rid)
    manifest['fresh_installer']['file'] = installer
    _save(manifest_path, manifest)
    with tarfile.open(handoff / candidate, 'w', format=tarfile.PAX_FORMAT) as archive:
        for member, blob in (
            ('manifest.json', manifest_path.read_bytes()),
            ('clientflow-payload.tar', (handoff / 'clientflow-payload.tar').read_bytes()),
            (installer, (handoff / installer).read_bytes()),
        ):
            _add_member(archive, member, blob)
    artifacts = sorted({candidate, installer, 'clientflow-payload.tar', 'manifest.candidate.json'})
    (handoff / 'SHA256SUMS').write_text(''.join(
        f'{_hash((handoff / name).read_bytes())}  {name}\n' for name in artifacts))
    record_path = handoff / 'REPRODUCIBILITY.json'
    record = json.loads(record_path.read_text())
    record.update(version=version, release_sequence=seq, release_id=rid)
    record['artifacts'] = {
        name: {'size': (handoff / name).stat().st_size,
               'sha256': _hash((handoff / name).read_bytes())}
        for name in artifacts + ['SHA256SUMS']
    }
    _save(record_path, record)
    return repo, handoff, candidate, installer


@pytest.fixture
def scenario_1252(scenario):
    return _scenario_closed(scenario, '1.4.2', 1252)


@pytest.fixture
def scenario_1253(scenario):
    return _scenario_closed(scenario, '1.4.3', 1253)


def test_full_1253_unsigned_handoff_matches_exact_closed_1252_base(scenario_1253):
    repo, handoff, candidate, installer = scenario_1253
    result = handoff_gate.verify(repo, handoff, source_sha=SHA,
        candidate_sha256=_hash((handoff / candidate).read_bytes()),
        installer_sha256=_hash((handoff / installer).read_bytes()),
        runtime_transport_sha256=TRANSPORT)
    assert result['release_id'] == 'clientflow-1.4.3-seq-1253'
    assert result['result'] == 'VERIFIED_UNSIGNED_HANDOFF_ONLY'
    assert result['release_approved'] is False
    assert result['deployment_authorized'] is False
    assert result['physical_pilot_accepted'] is False


@pytest.mark.parametrize('name', [
    'backend/service1/clientflow_managed_release_registry.json',
    'backend/service1/clientflow_pilot_1252_approval.json',
])
def test_1253_handoff_rejects_modified_immutable_base(scenario_1253, name):
    repo, handoff, _, _ = scenario_1253
    path = repo / name
    path.write_bytes(path.read_bytes() + b'\n')
    with pytest.raises(handoff_gate.HandoffError, match='stable_catalog_changed'):
        handoff_gate.source_preflight(repo)
    with pytest.raises(handoff_gate.HandoffError, match='stable_catalog_changed'):
        handoff_gate.verify(repo, handoff, source_sha=SHA)


def test_full_1252_unsigned_handoff_matches_actual_closed_1251(scenario_1252):
    repo, handoff, candidate, installer = scenario_1252
    result = handoff_gate.verify(
        repo, handoff, source_sha=SHA,
        candidate_sha256=_hash((handoff / candidate).read_bytes()),
        installer_sha256=_hash((handoff / installer).read_bytes()),
        runtime_transport_sha256=TRANSPORT)
    assert result['release_id'] == 'clientflow-1.4.2-seq-1252'
    assert result['result'] == 'VERIFIED_UNSIGNED_HANDOFF_ONLY'
    assert result['release_approved'] is False
    assert result['deployment_authorized'] is False
    assert result['physical_pilot_accepted'] is False


@pytest.mark.parametrize('name', [
    'backend/service1/clientflow_release_catalog.json',
    'backend/service1/clientflow_release_catalog_1251_closed.stage.json',
    'backend/service1/clientflow_pilot_1251_approval.json',
    'backend/service1/clientflow_1251_archive_inventory.json',
])
def test_1252_rejects_even_semantically_identical_rewritten_pins(scenario_1252, name):
    repo, handoff, _, _ = scenario_1252
    path = repo / name
    path.write_bytes(path.read_bytes() + b'\n')
    with pytest.raises(handoff_gate.HandoffError, match='stable_catalog_changed'):
        handoff_gate.source_preflight(repo)
    with pytest.raises(handoff_gate.HandoffError, match='stable_catalog_changed'):
        handoff_gate.verify(repo, handoff, source_sha=SHA)


def test_1252_cannot_use_older_valid_catalog(scenario_1252):
    repo, handoff, _, _ = scenario_1252
    shutil.copy2(repo / 'backend/service1/clientflow_release_catalog_1250_closed.stage.json',
                 repo / 'backend/service1/clientflow_release_catalog.json')
    with pytest.raises(handoff_gate.HandoffError, match='stable_catalog_changed'):
        handoff_gate.source_preflight(repo)
    with pytest.raises(handoff_gate.HandoffError, match='stable_catalog_changed'):
        handoff_gate.verify(repo, handoff, source_sha=SHA)


@pytest.mark.parametrize('rid,seq', [
    ('clientflow-1.4.1-seq-1251', 1251),
    ('clientflow-1.4.3-seq-1253', 1253),
    ('clientflow-1.4.2-seq-1253', 1253),
    ('clientflow-1.4.3-seq-1252', 1252),
])
def test_closed_1251_only_allows_exact_1252_successor(scenario_1252, rid, seq):
    repo, _, _, _ = scenario_1252
    with pytest.raises(handoff_gate.HandoffError, match='stable_catalog_changed'):
        handoff_gate._verify_original_catalog(repo, rid, seq)


def test_1252_rejects_changed_payload_after_early_source_preflight(scenario_1252):
    repo, handoff, _, _ = scenario_1252
    assert handoff_gate.source_preflight(repo)['artifact_verified'] is False
    (handoff / 'clientflow-payload.tar').write_bytes(b'tampered after preflight')
    with pytest.raises(handoff_gate.HandoffError, match='reproducibility_artifact_mismatch'):
        handoff_gate.verify(repo, handoff, source_sha=SHA)


@pytest.fixture
def scenario_1254(scenario):
    return _scenario_closed(scenario, '1.4.4', 1254)


def test_full_1254_unsigned_handoff_preserves_closed_standard_and_qualification(scenario_1254):
    repo, handoff, candidate, installer = scenario_1254
    result = handoff_gate.verify(repo, handoff, source_sha=SHA,
        candidate_sha256=_hash((handoff / candidate).read_bytes()),
        installer_sha256=_hash((handoff / installer).read_bytes()),
        runtime_transport_sha256=TRANSPORT)
    assert result['release_id'] == 'clientflow-1.4.4-seq-1254'
    assert result['result'] == 'VERIFIED_UNSIGNED_HANDOFF_ONLY'
    assert not result['release_approved'] and not result['deployment_authorized']


@pytest.mark.parametrize('name', [
    'backend/service1/clientflow_managed_release_registry.json',
    'backend/service1/clientflow_release_catalog.json',
    'client/release/lib/clientflow_release/update_controller.py',
])
def test_1254_handoff_denies_changed_pins(scenario_1254, name):
    repo, handoff, _, _ = scenario_1254
    path = repo / name
    path.write_bytes(path.read_bytes() + b'\n')
    with pytest.raises(handoff_gate.HandoffError, match='stable_catalog_changed'):
        handoff_gate.source_preflight(repo)
    with pytest.raises(handoff_gate.HandoffError, match='stable_catalog_changed'):
        handoff_gate.verify(repo, handoff, source_sha=SHA)


@pytest.mark.parametrize('rid,seq', [
    ('clientflow-1.4.3-seq-1253', 1253),
    ('clientflow-1.4.4-seq-1253', 1253),
    ('clientflow-1.4.5-seq-1255', 1255),
])
def test_closed_1252_only_allows_exact_new_1254(scenario_1254, rid, seq):
    repo, _, _, _ = scenario_1254
    with pytest.raises(handoff_gate.HandoffError, match='stable_catalog_changed'):
        handoff_gate._verify_original_catalog(repo, rid, seq)

@pytest.fixture
def scenario_1255(scenario):
    return _scenario_closed(scenario, '1.4.5', 1255)


def test_ordinary_1255_handoff_is_unapproved_and_preserves_closed_predecessor(scenario_1255):
    repo, handoff, candidate, installer = scenario_1255
    preflight = handoff_gate.source_preflight(repo)
    assert preflight['release_id'] == 'clientflow-1.4.5-seq-1255'
    assert preflight['deployment_authorized'] is False
    report = handoff_gate.verify(repo, handoff, source_sha=SHA,
        candidate_sha256=_hash((handoff / candidate).read_bytes()),
        installer_sha256=_hash((handoff / installer).read_bytes()),
        runtime_transport_sha256=TRANSPORT)
    assert report['result'] == 'VERIFIED_UNSIGNED_HANDOFF_ONLY'
    assert report['release_id'] == preflight['release_id']
    assert not report['release_approved'] and not report['deployment_authorized']


@pytest.mark.parametrize('name', [
    'backend/service1/clientflow_managed_release_registry.json',
    'backend/service1/clientflow_1254_successor_approval.json',
    'backend/service1/clientflow_release_security_policy.json',
    'client/release/rollback-trust.json',
    'client/release/rollback-trust.next.json',
])
def test_ordinary_1255_handoff_denies_changed_pins(scenario_1255, name):
    repo, handoff, _, _ = scenario_1255
    path = repo / name
    path.write_bytes(path.read_bytes() + b'\n')
    with pytest.raises(handoff_gate.HandoffError, match='stable_catalog_changed'):
        handoff_gate.source_preflight(repo)
    with pytest.raises(handoff_gate.HandoffError, match='stable_catalog_changed'):
        handoff_gate.verify(repo, handoff, source_sha=SHA)



def test_general_1256_full_unsigned_handoff_and_exact_base(scenario):
    repo, handoff, candidate, installer = _scenario_closed(scenario, '1.4.6', 1256)
    report = handoff_gate.verify(repo, handoff, source_sha=SHA,
        candidate_sha256=_hash((handoff / candidate).read_bytes()),
        installer_sha256=_hash((handoff / installer).read_bytes()),
        runtime_transport_sha256=TRANSPORT)
    assert report['release_id'] == 'clientflow-1.4.6-seq-1256'
    assert report['result'] == 'VERIFIED_UNSIGNED_HANDOFF_ONLY'
    assert not report['release_approved'] and not report['deployment_authorized']
    path = repo / 'backend/service1/clientflow_managed_release_registry.json'
    path.write_bytes(path.read_bytes() + b'\n')
    with pytest.raises(handoff_gate.HandoffError, match='stable_catalog_changed'):
        handoff_gate.verify(repo, handoff, source_sha=SHA)


def test_corrected_1257_full_unsigned_handoff_and_exact_base(scenario):
    repo, handoff, candidate, installer = _scenario_closed(scenario, '1.4.7', 1257)
    report = handoff_gate.verify(repo, handoff, source_sha=SHA,
        candidate_sha256=_hash((handoff / candidate).read_bytes()),
        installer_sha256=_hash((handoff / installer).read_bytes()),
        runtime_transport_sha256=TRANSPORT)
    assert report['release_id'] == 'clientflow-1.4.7-seq-1257'
    assert report['result'] == 'VERIFIED_UNSIGNED_HANDOFF_ONLY'
    assert not report['release_approved'] and not report['deployment_authorized']
    path = repo / 'client/release/lib/clientflow_release/runtime_prepare.py'
    path.write_bytes(path.read_bytes() + b'\n')
    with pytest.raises(handoff_gate.HandoffError, match='stable_catalog_changed'):
        handoff_gate.verify(repo, handoff, source_sha=SHA)

def test_cache_fixed_1258_full_unsigned_handoff_and_exact_base(scenario):
    repo, handoff, candidate, installer = _scenario_closed(scenario, '1.4.8', 1258)
    report = handoff_gate.verify(repo, handoff, source_sha=SHA,
        candidate_sha256=_hash((handoff / candidate).read_bytes()),
        installer_sha256=_hash((handoff / installer).read_bytes()),
        runtime_transport_sha256=TRANSPORT)
    assert report['release_id'] == 'clientflow-1.4.8-seq-1258'
    assert report['result'] == 'VERIFIED_UNSIGNED_HANDOFF_ONLY'
    assert not report['release_approved'] and not report['deployment_authorized']
    path = repo / 'client/libexec/update-controller'
    path.write_bytes(path.read_bytes() + b'\n')
    with pytest.raises(handoff_gate.HandoffError, match='stable_catalog_changed'):
        handoff_gate.verify(repo, handoff, source_sha=SHA)


def test_sealed_successor_1259_full_unsigned_handoff_and_exact_base(scenario):
    repo, handoff, candidate, installer = _scenario_closed(scenario, '1.4.9', 1259)
    report = handoff_gate.verify(repo, handoff, source_sha=SHA,
        candidate_sha256=_hash((handoff / candidate).read_bytes()),
        installer_sha256=_hash((handoff / installer).read_bytes()),
        runtime_transport_sha256=TRANSPORT)
    assert report['release_id'] == 'clientflow-1.4.9-seq-1259'
    assert report['result'] == 'VERIFIED_UNSIGNED_HANDOFF_ONLY'
    assert not report['release_approved'] and not report['deployment_authorized']
    assert report['physical_pilot_accepted'] is False
    path = repo / 'client/release/lib/clientflow_release/managed_rollback_closure.py'
    path.write_bytes(path.read_bytes() + b'\n')
    with pytest.raises(handoff_gate.HandoffError, match='stable_catalog_changed'):
        handoff_gate.verify(repo, handoff, source_sha=SHA)


def test_sealed_successor_handoff_rejects_reused_approved_identity(scenario):
    repo, handoff, _, _ = _scenario_closed(scenario, '1.4.9', 1259)
    # Prove this fixture passes before injecting the approval lock.
    assert handoff_gate.source_preflight(repo)['release_id'] == 'clientflow-1.4.9-seq-1259'
    assert handoff_gate.verify(repo, handoff, source_sha=SHA)['result'] == 'VERIFIED_UNSIGNED_HANDOFF_ONLY'
    lock = repo / 'backend/service1/clientflow_1259_successor_approval.json'
    lock.write_text('{}')
    with pytest.raises(handoff_gate.HandoffError, match='stable_catalog_changed'):
        handoff_gate.source_preflight(repo)
    with pytest.raises(handoff_gate.HandoffError, match='stable_catalog_changed'):
        handoff_gate.verify(repo, handoff, source_sha=SHA)
