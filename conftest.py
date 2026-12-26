"""Explicit historical 1256 test scope; never imported by the application.

These existing suites exercise the closed revision-6 policy or earlier
frozen release history. New tests and all other suites use the real
source-controlled registry. No test is skipped or changed to accept a failure.
"""
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent
HISTORICAL = frozenset((
    "backend/tests/test_clientflow_1253_qualification_registration.py",
    "backend/tests/test_clientflow_closed_correction_planning.py",
    "backend/tests/test_clientflow_forward_reinstall_permit.py",
    "backend/tests/test_clientflow_managed_rollout.py",
    "backend/tests/test_clientflow_next_general_release.py",
    "backend/tests/test_clientflow_qualification_authority.py",
    "backend/tests/test_clientflow_qualification_evidence.py",
    "backend/tests/test_clientflow_retention_live_archive.py",
    "backend/tests/test_clientflow_rollback_archive_reference.py",
    "backend/tests/test_clientflow_rollback_inventory.py",
    "backend/tests/test_clientflow_rollback_readiness.py",
    "backend/tests/test_clientflow_selected_rollback.py",
    "backend/tests/test_neon_idle_maintenance_phase4.py",
    "scripts/tests/test_clientflow_1255_rotation_review.py",
    "scripts/tests/test_clientflow_automated_qualification.py",
    "scripts/tests/test_clientflow_managed_archive.py",
    "scripts/tests/test_clientflow_managed_retention_audit.py",
    "scripts/tests/test_clientflow_next_rotation_review.py",
    "scripts/tests/test_clientflow_qualification_reentry.py",
    "scripts/tests/test_clientflow_qualification_runtime_observer.py",
    "scripts/tests/test_clientflow_release_retention_cleanup.py",
    "scripts/tests/test_clientflow_rollback_dispatch_archive.py",
    "scripts/tests/test_clientflow_rotation_readiness.py",
    "scripts/tests/test_clientflow_rotation_startup.py",
))


@pytest.fixture
def promoted_1273(monkeypatch):
    """Pin only scenarios whose original 1273 inputs must remain reproducible."""
    from service1 import clientflow_managed_release_registry as registry
    from service1.clientflow_closed_selection import PROMOTED_REGISTRY
    from service1.clientflow_fleet_review_chain import reviewed_entry_for
    from service1.clientflow_rotation_planning import fingerprint

    old = reviewed_entry_for(PROMOTED_REGISTRY)["review"]["registry_draft"]
    assert fingerprint(old) == PROMOTED_REGISTRY and old["active"]["revision"] == 23
    monkeypatch.setattr(registry, "_load", lambda: old)
    return old


@pytest.fixture
def candidate_1274_repo(promoted_1273, tmp_path):
    """Replay the pre-registration contract with the genuine reviewed predecessor."""
    import json
    from scripts import clientflow_general_candidate_contract as contract

    repo = tmp_path / "candidate"
    for path in (contract.INPUT, "client/VERSION", contract.RUNTIME_LOCK, contract.REGISTRY,
                 contract.CATALOG, contract.POLICY):
        out = repo / path
        out.parent.mkdir(parents=True, exist_ok=True)
        if path == contract.REGISTRY:
            out.write_text(json.dumps(promoted_1273))
        else:
            out.write_bytes((ROOT / path).read_bytes())
    return repo


@pytest.fixture
def prior_closed_standard(monkeypatch, tmp_path):
    """Archived source for tests that exercise the pre-promotion state."""
    import hashlib
    from service1 import clientflow_closed_selection as closed, clientflow_releases as releases

    old = ROOT / "backend/service1/clientflow_release_catalog_1255_closed.stage.json"
    assert hashlib.sha256(old.read_bytes()).hexdigest() == "12a014761926a19b844c4b8f6541cb2b6fd3731ee2517ec38fee5102b006abf4"
    # Share one LIFO undo stack with the promotion test. A nested context
    # would restore FILE before the test undoes its second override.
    monkeypatch.setattr(releases, "CATALOG_PATH", old)
    monkeypatch.setattr(closed, "FILE", tmp_path / "pre-promotion-no-selection.json")
    releases.load_catalog.cache_clear()
    try:
        yield
    finally:
        releases.load_catalog.cache_clear()


@pytest.fixture(autouse=True)
def exact_historical_1256_registry(request, monkeypatch):
    if request.node.path.relative_to(ROOT).as_posix() not in HISTORICAL:
        yield
        return
    request.getfixturevalue("prior_closed_standard")
    from service1 import clientflow_managed_release_registry as registry
    from service1.clientflow_rotation_planning import fingerprint
    old = ROOT / "scripts/tests/fixtures/clientflow_69f_1256_closed_registry.json"
    cached_loader = registry._load
    cached_loader.cache_clear()
    with monkeypatch.context() as scoped:
        scoped.setattr(registry, "REGISTRY_PATH", old)
        scoped.setattr(registry, "REGISTRY_SHA256", "86169c5b4d152a1ef50d914db77f317a8d2bd84cac73372bf6e19cc932fb9cb2")
        try:
            assert fingerprint(registry.load_registry()) == "541392831becfc15c55d4d68abdb9c8872a1ad8b5ae835dd443c8e7232985f72"
            yield
        finally:
            cached_loader.cache_clear()
