"""Real source-controlled 1257 activation contract, no synthetic live proof."""
from copy import deepcopy
from pathlib import Path
import pytest

from scripts import clientflow_closed_correction_startup as correction
from service1 import clientflow_machine_install as install, clientflow_managed_rollout as managed
from service1.clientflow_managed_release_registry import (
    load_registry, require_closed_managed_binding, validate_successor_registry,
)
from service1.clientflow_rollback_archive_reference import load_reference
from service1.clientflow_rotation_planning import fingerprint


@pytest.fixture(autouse=True)
def exact_historical_1257_registry(monkeypatch, prior_closed_standard):
    from service1 import clientflow_managed_release_registry as registry
    from service1.clientflow_fleet_review_chain import BASE, BASE_SHA256
    registry._load.cache_clear()
    monkeypatch.setattr(registry, "REGISTRY_PATH", Path(registry.__file__).with_name(BASE))
    monkeypatch.setattr(registry, "REGISTRY_SHA256", BASE_SHA256)
    try:
        assert fingerprint(load_registry()) == correction.NEW
        yield
    finally:
        registry._load.cache_clear()


def test_historical_registry_and_both_reviewed_activation_gates():
    old, review, plan = correction.reviewed_scope()
    actual = load_registry()
    assert fingerprint(actual) == correction.NEW
    assert actual == review["registry_draft"]
    assert validate_successor_registry(old, actual) == actual
    assert actual["releases"][:-1] == old["releases"]
    assert actual["transitions"][:-2] == old["transitions"]
    assert actual["retained_release_ids"] == [
        "clientflow-1.4.5-seq-1255", "clientflow-1.4.6-seq-1256", "clientflow-1.4.7-seq-1257"]
    assert correction.CORRECTION_EXECUTION_ENABLED is True
    assert install.CORRECTION_INSTALL_EXECUTION_ENABLED is True
    primary = managed.current_policy()
    policy = install.current_install_policy()
    assert primary.source["target_release_sequence"] == 1255
    assert policy.source["target_release_sequence"] == 1256
    assert policy.target["target_release_sequence"] == 1257
    assert primary.enabled is policy.enabled is False
    assert primary.revision == policy.revision == 7
    assert install.execution_enabled(policy) is True
    assert install._scope(policy, 3)["plan"] == fingerprint(plan)
    assert require_closed_managed_binding(actual, managed.load_catalog(),
        review["proposed_control"]) == primary.source
    assert load_reference(actual)["verified"][:-1] == load_reference(old)["verified"]
    assert load_reference(actual)["verified"][-1] == review["archive_reference_draft"][-1]
    assert all(review["proposed_control"][k] is False for k in (
        "fresh_install_open", "fleet_open", "cutover_enabled"))


def test_installation_requires_correct_root_startup_proof(monkeypatch):
    policy = install.current_install_policy()
    monkeypatch.setenv("DATABASE_URL", install.DB_URL)
    monkeypatch.delenv(correction.PROOF_ENV, raising=False)
    with pytest.raises(ValueError):
        install.require_current_scope(policy)
    monkeypatch.setenv(correction.PROOF_ENV, correction.OLD)
    with pytest.raises(ValueError):
        install.require_current_scope(policy)
    # This unit test exercises the proof consumer, not a real root receipt.
    monkeypatch.setenv(correction.PROOF_ENV, correction.NEW)
    install.require_current_scope(policy)
    monkeypatch.setenv("DATABASE_URL", "sqlite://")
    with pytest.raises(ValueError):
        install.require_current_scope(policy)
    with pytest.raises(ValueError):
        install._scope(policy, 4)
    with pytest.raises(ValueError):
        install._scope(managed.current_policy(), 3)


def test_open_or_changed_registry_never_matches_exact_machine_scope(monkeypatch):
    policy = install.current_install_policy()
    actual = load_registry()
    monkeypatch.setenv("DATABASE_URL", install.DB_URL)
    monkeypatch.setenv(correction.PROOF_ENV, correction.NEW)
    for altered in ({**actual, "active": {**actual["active"], "enabled": True}},
                    {**actual, "retained_release_ids": actual["retained_release_ids"][:-1]}):
        monkeypatch.setattr(managed, "load_registry", lambda: deepcopy(altered))
        with pytest.raises(ValueError):
            install.require_current_scope(policy)
