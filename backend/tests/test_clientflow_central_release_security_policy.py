"""Regression gates for code-reviewed central release safety policy."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from service1 import clientflow_release_security_policy as policy


def _set_policy(monkeypatch, tmp_path, *, floor=1239, revoked=(), revision=1):
    path = tmp_path / "policy.json"
    path.write_text(json.dumps({
        "schema_version": 1,
        "revision": revision,
        "minimum_safe_release_sequence": floor,
        "revoked_release_ids": list(revoked),
    }))
    monkeypatch.setattr(policy, "POLICY_PATH", path)
    return path


def test_default_policy_preserves_existing_pilot():
    policy.require_centrally_eligible_release(
        release_id="clientflow-1.3.38-seq-1239", release_sequence=1239,
    )
    policy.require_centrally_eligible_release(
        release_id="clientflow-1.3.40-seq-1241", release_sequence=1241,
    )


def test_floor_prevents_old_release_and_preserves_new(monkeypatch, tmp_path):
    _set_policy(monkeypatch, tmp_path, floor=1241)
    with pytest.raises(policy.ClientFlowReleaseSecurityDenied, match="minimumssikkerhedssekvens"):
        policy.require_centrally_eligible_release(
            release_id="clientflow-1.3.38-seq-1239", release_sequence=1239,
        )
    policy.require_centrally_eligible_release(
        release_id="clientflow-1.3.40-seq-1241", release_sequence=1241,
    )


def test_revocation_blocks_exact_release_even_above_floor(monkeypatch, tmp_path):
    _set_policy(monkeypatch, tmp_path, revoked=["clientflow-1.3.40-seq-1241"])
    with pytest.raises(policy.ClientFlowReleaseSecurityDenied, match="tilbagekaldt"):
        policy.require_centrally_eligible_release(
            release_id="clientflow-1.3.40-seq-1241", release_sequence=1241,
        )
    policy.require_centrally_eligible_release(
        release_id="clientflow-1.3.38-seq-1239", release_sequence=1239,
    )


@pytest.mark.parametrize("release_id,sequence", [
    ("clientflow-1.3.40-seq-1241", 1239),
    ("clientflow-1.3.40-seq-1241", True),
    ("clientflow-1.3.40-seq-1241", "1241"),
    ("clientflow-1.3.40-seq-0", 0),
    ("clientflow-1.3.40-seq-1241/../../x", 1241),
    ("clientflow-1.3.40-seq-01241", 1241),
    ("clientflow-1.3.40-seq-" + "1" * 200, 1241),
    (None, 1241),
])
def test_identity_mismatch_rejected(release_id, sequence):
    with pytest.raises(policy.ClientFlowReleaseSecurityDenied):
        policy.require_centrally_eligible_release(
            release_id=release_id, release_sequence=sequence,
        )


@pytest.mark.parametrize("invalid", [
    {},
    {"schema_version": 2},
    {"schema_version": True, "revision": 1, "minimum_safe_release_sequence": 1239, "revoked_release_ids": []},
    {"schema_version": 1, "revision": True, "minimum_safe_release_sequence": 1239, "revoked_release_ids": []},
    {"schema_version": 1, "revision": 0, "minimum_safe_release_sequence": 1239, "revoked_release_ids": []},
    {"schema_version": 1, "revision": 1, "minimum_safe_release_sequence": False, "revoked_release_ids": []},
    {"schema_version": 1, "revision": 1, "minimum_safe_release_sequence": 1, "revoked_release_ids": ["bad-id"]},
    {"schema_version": 1, "revision": 1, "minimum_safe_release_sequence": 1, "revoked_release_ids": ["clientflow-1.3.40-seq-1241"] * 2},
    {"schema_version": 1, "revision": 1, "minimum_safe_release_sequence": 1, "revoked_release_ids": [], "bypass": True},
])
def test_invalid_policy_fails_closed(monkeypatch, tmp_path, invalid):
    path = _set_policy(monkeypatch, tmp_path)
    path.write_text(json.dumps(invalid))
    with pytest.raises(policy.ClientFlowReleaseSecurityDenied, match="ugyldig"):
        policy.require_centrally_eligible_release(
            release_id="clientflow-1.3.40-seq-1241", release_sequence=1241,
        )


def test_missing_and_oversize_policy_fail_closed(monkeypatch, tmp_path):
    path = _set_policy(monkeypatch, tmp_path)
    path.unlink()
    with pytest.raises(policy.ClientFlowReleaseSecurityDenied):
        policy.read_release_security_policy()
    path.write_bytes(b"X" * 16385)
    with pytest.raises(policy.ClientFlowReleaseSecurityDenied):
        policy.read_release_security_policy()


def test_revocation_takes_effect_at_each_read_without_restart(monkeypatch, tmp_path):
    path = _set_policy(monkeypatch, tmp_path)
    policy.require_centrally_eligible_release(
        release_id="clientflow-1.3.40-seq-1241", release_sequence=1241,
    )
    path.write_text(json.dumps({"schema_version": 1, "revision": 2,
        "minimum_safe_release_sequence": 1239,
        "revoked_release_ids": ["clientflow-1.3.40-seq-1241"]}))
    with pytest.raises(policy.ClientFlowReleaseSecurityDenied):
        policy.require_centrally_eligible_release(
            release_id="clientflow-1.3.40-seq-1241", release_sequence=1241,
        )


def test_boundary_contracts_wired_into_all_three_stages():
    root = Path(__file__).resolve().parents[2] / "backend/service1"
    for module, boundary in (
        ("clientflow_releases.py", "def resolve_release"),
        ("clientflow_releases.py", "def resolve_fresh_install_release"),
        ("clientflow_artifact_auth.py", "def _require_downloadable"),
        ("clientflow_deployments.py", "def authorize_activation"),
    ):
        source = (root / module).read_text()
        scoped = source.split(boundary, 1)[1].split("\ndef ", 1)[0]
        assert "require_centrally_eligible_release" in scoped, (module, boundary)


def test_preexisting_fresh_install_proofs_cannot_bypass_central_revocation():
    root = Path(__file__).resolve().parents[2] / "backend/service1/routers"
    source = (root / "enrollment.py").read_text()
    for boundary in (
        "def fresh_install_bootstrap",
        "def download_fresh_install_artifact",
        "def _verify_initial_fresh_install_authorization",
    ):
        scoped = source.split(boundary, 1)[1].split("\ndef ", 1)[0]
        assert "_enforce_fresh_install_security" in scoped, boundary


@pytest.fixture
def historical_1243_catalog(monkeypatch):
    """Exercise retired release policy using pinned, non-production catalog bytes.

    Never make a retired release selectable by adding it back to the live
    catalog. Clear the lru_cache both before and after temporarily swapping
    the catalog path so test ordering cannot leak historical authority.
    """
    from service1 import clientflow_releases as releases

    fixture = Path(__file__).resolve().parents[2] / (
        "scripts/tests/fixtures/clientflow_1243_pre_reset_catalog.json"
    )
    assert hashlib.sha256(fixture.read_bytes()).hexdigest() == (
        "fc512eb735b4fc3cc3eda32e3151ea03f598efda128b54b97e81fe8836513668"
    )
    original = releases.CATALOG_PATH
    releases.load_catalog.cache_clear()
    monkeypatch.setattr(releases, "CATALOG_PATH", fixture)
    try:
        yield
    finally:
        monkeypatch.setattr(releases, "CATALOG_PATH", original)
        releases.load_catalog.cache_clear()


def test_revoked_pilot_blocked_by_real_catalog_resolution(monkeypatch, tmp_path, historical_1243_catalog):
    from service1.clientflow_releases import resolve_release

    _set_policy(monkeypatch, tmp_path, revoked=["clientflow-1.3.40-seq-1241"])
    with pytest.raises(policy.ClientFlowReleaseSecurityDenied, match="tilbagekaldt"):
        resolve_release("1.3.40")


def test_floor_blocks_real_fresh_install_catalog_target(monkeypatch, tmp_path, historical_1243_catalog):
    from service1.clientflow_releases import resolve_fresh_install_release

    _set_policy(monkeypatch, tmp_path, floor=1241)
    with pytest.raises(policy.ClientFlowReleaseSecurityDenied, match="minimumssikkerhedssekvens"):
        resolve_fresh_install_release()


def test_later_policy_update_rejects_previously_selectable_target(monkeypatch, tmp_path, historical_1243_catalog):
    from service1.clientflow_releases import resolve_release

    path = _set_policy(monkeypatch, tmp_path)
    assert resolve_release("1.3.40")["release_id"] == "clientflow-1.3.40-seq-1241"
    path.write_text(json.dumps({"schema_version": 1, "revision": 2,
        "minimum_safe_release_sequence": 1239,
        "revoked_release_ids": ["clientflow-1.3.40-seq-1241"]}))
    with pytest.raises(policy.ClientFlowReleaseSecurityDenied):
        resolve_release("1.3.40")


@pytest.fixture(params=[1250, 1251], ids=["historical-1250", "historical-1251"])
def exact_standard_catalog(monkeypatch, request):
    """Preserve historical security regressions with exact historical selector bytes.

    This tests central release resolution, not fresh-install authorization.
    The live admission gate remains closed independently.
    """
    from service1 import clientflow_releases as releases
    from service1.clientflow_pilot_1251 import closed_baseline_catalog
    from service1.clientflow_closed_standard_1251 import closed_standard_catalog

    original = releases.CATALOG_PATH
    seq = request.param
    if seq == 1250:
        path = original.with_name("clientflow_release_catalog_1250_closed.stage.json")
        expected = closed_baseline_catalog()
    else:
        path = original.with_name("clientflow_release_catalog_1251_closed.stage.json")
        expected = closed_standard_catalog()
    releases.load_catalog.cache_clear()
    monkeypatch.setattr(releases, "CATALOG_PATH", path)
    try:
        assert releases.load_catalog() == expected
        yield expected["releases"][0]["release_id"], seq
    finally:
        monkeypatch.setattr(releases, "CATALOG_PATH", original)
        releases.load_catalog.cache_clear()


def test_standard_fresh_install_revocation_blocks_before_download(monkeypatch, tmp_path, exact_standard_catalog):
    from service1.clientflow_releases import resolve_fresh_install_release

    release_id, _ = exact_standard_catalog
    _set_policy(monkeypatch, tmp_path, revoked=[release_id])
    with pytest.raises(policy.ClientFlowReleaseSecurityDenied, match="tilbagekaldt"):
        resolve_fresh_install_release()


def test_standard_fresh_install_minimum_sequence_blocks(monkeypatch, tmp_path, exact_standard_catalog):
    from service1.clientflow_releases import resolve_fresh_install_release

    _, seq = exact_standard_catalog
    _set_policy(monkeypatch, tmp_path, floor=seq + 1)
    with pytest.raises(policy.ClientFlowReleaseSecurityDenied, match="minimumssikkerhedssekvens"):
        resolve_fresh_install_release()


def test_standard_rechecks_security_policy_on_each_fresh_install(monkeypatch, tmp_path, exact_standard_catalog):
    from service1.clientflow_releases import resolve_fresh_install_release

    release_id, _ = exact_standard_catalog
    path = _set_policy(monkeypatch, tmp_path)
    assert resolve_fresh_install_release()["release_id"] == release_id
    path.write_text(json.dumps({
        "schema_version": 1, "revision": 2,
        "minimum_safe_release_sequence": 1239,
        "revoked_release_ids": [release_id],
    }))
    with pytest.raises(policy.ClientFlowReleaseSecurityDenied, match="tilbagekaldt"):
        resolve_fresh_install_release()


def test_promoted_1273_catalog_denies_fresh_install_and_ordinary_update():
    from service1.clientflow_releases import (
        load_catalog, resolve_release, resolve_fresh_install_release, ClientFlowCatalogError,
    )
    load_catalog.cache_clear()
    try:
        assert load_catalog()["catalog_sequence"] == 1273
        with pytest.raises(ClientFlowCatalogError, match="ingen åben nyinstallation"):
            resolve_fresh_install_release()
        with pytest.raises(ClientFlowCatalogError, match="Versionen kan ikke installeres"):
            resolve_release("1.4.23")
        with pytest.raises(ClientFlowCatalogError, match="findes ikke"):
            resolve_release("1.4.2")
    finally:
        load_catalog.cache_clear()
