"""Shared functional identity never substitutes an unrelated historic success."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from service1 import clientflow_qualification_installation as binding
from service1 import clientflow_machine_install as machine
from service1 import clientflow_qualification_evidence as recovery


@pytest.fixture
def setup(monkeypatch, prior_closed_standard):
    now = datetime.now(timezone.utc)
    policy = SimpleNamespace(enabled=False)
    original = SimpleNamespace(id="success", client_id=19, state="succeeded",
                               requested_by_user_id=None, completed_at=now-timedelta(seconds=10))
    epoch = SimpleNamespace(id="restored", client_id=19, state="rolled_back",
                            requested_at=now-timedelta(seconds=5), completed_at=now)
    client = SimpleNamespace(id=19)
    session = SimpleNamespace(exec=lambda _: SimpleNamespace(first=lambda: original),
                              get=lambda *_: client)
    calls = []
    m = binding.managed
    monkeypatch.setattr(m, "latest_order", lambda *_: epoch)
    monkeypatch.setattr(m, "historical_order_policy", lambda s, r: policy)
    monkeypatch.setattr(m, "load_registry", lambda: {})
    monkeypatch.setattr(machine, "policy_for_order", lambda p: p)
    monkeypatch.setattr(machine, "_scope", lambda p, c: {"registry": "exact"})
    monkeypatch.setattr(machine, "fingerprint", lambda _: "exact")
    monkeypatch.setattr(machine, "bound_order", lambda s, r: calls.append(("order", r.id)))
    monkeypatch.setattr(machine, "require_current_scope", lambda p: calls.append(("execution", p)))
    monkeypatch.setattr(m, "require_control_binding", lambda *a: None)
    monkeypatch.setattr(m, "require_transition_security", lambda *a: None)
    monkeypatch.setattr(m, "require_managed_interlocks", lambda *a: None)
    monkeypatch.setattr(m, "require_success_evidence", lambda s, r, p: calls.append(("success", r.id)))
    monkeypatch.setattr(m, "require_physical_target", lambda s, c, p: calls.append(("target", c)))
    monkeypatch.setattr(recovery, "require_restored_target_tail",
                        lambda s, c, r, p: calls.append(("restored", r.id)))
    monkeypatch.setenv("CLIENTFLOW_QUALIFICATION_ENABLED", "0")
    return session, policy, original, epoch, calls


def test_restored_target_reproves_success_and_full_recovery_with_new_epoch(setup):
    session, policy, original, epoch, calls = setup
    assert binding.resolve(session, 19) == (epoch, policy)
    assert calls == [("order", "success"), ("success", "success"),
                     ("restored", "restored"), ("target", 19)]
    assert epoch.state == "rolled_back"
    assert binding.resolve(session, 19, execution=True) == (epoch, policy)
    assert ("execution", policy) in calls


def test_normal_success_preserves_existing_epoch(monkeypatch, setup):
    session, policy, original, _, calls = setup
    monkeypatch.setattr(binding.managed, "latest_order", lambda *_: original)
    assert binding.resolve(session, 19) == (original, policy)
    assert calls == [("order", "success"), ("target", 19)]


@pytest.mark.parametrize("case", ["missing", "foreign", "future", "unverified", "open", "wrong_epoch",
                                 "not_restored", "no_startup_receipt", "fault_authority"])
def test_restored_binding_denies_invalid_or_unverified_history(monkeypatch, setup, case):
    session, policy, original, epoch, calls = setup

    def deny(*_):
        raise ValueError("Independent proof failed")

    if case == "missing":
        session.exec = lambda _: SimpleNamespace(first=lambda: None)
    elif case == "foreign":
        original.client_id = 20
    elif case == "future":
        original.completed_at = epoch.completed_at
    elif case == "unverified":
        monkeypatch.setattr(binding.managed, "require_success_evidence", deny)
    elif case == "open":
        policy.enabled = True
    elif case == "wrong_epoch":
        epoch.state = "recovery_failed"
    elif case == "not_restored":
        monkeypatch.setattr(recovery, "require_restored_target_tail", deny)
    elif case == "no_startup_receipt":
        monkeypatch.setattr(machine, "require_current_scope", deny)
    else:
        monkeypatch.setenv("CLIENTFLOW_QUALIFICATION_ENABLED", "1")
    with pytest.raises(ValueError):
        binding.resolve(session, 19, execution=case == "no_startup_receipt")
    assert ("target", 19) not in calls
