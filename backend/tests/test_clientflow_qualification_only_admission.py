"""Selection cannot silently distribute an ordinary release to 100 clients."""
from types import SimpleNamespace

import pytest

from scripts import clientflow_machine_install_runtime as runner
from service1 import clientflow_machine_recovery_exercise as exercise
from service1 import clientflow_machine_recovery_retry as recovery
from service1 import client_presence


def test_selection_without_review_never_orders_any_ordinary_client(monkeypatch):
    primary = SimpleNamespace(target={"target_release_id": "release"})
    clients = [SimpleNamespace(id=i) for i in range(1, 101)]
    session = SimpleNamespace(exec=lambda _: SimpleNamespace(all=lambda: clients))
    monkeypatch.setattr(client_presence, "load_client_presence",
        lambda *a: SimpleNamespace(status=SimpleNamespace(is_online=True, agent_version="version")))
    monkeypatch.setattr(runner.machine, "current_install_policy", lambda *a: primary)
    monkeypatch.setattr(runner.machine, "_scope", lambda *a: {})
    monkeypatch.setattr(runner.machine, "existing_attempt", lambda *a, **k: None)
    monkeypatch.setattr(exercise, "available_binding", lambda *a: None)
    monkeypatch.setattr(runner.managed, "require_client",
        lambda *a, **k: pytest.fail("ordinary client reached machine qualification admission"))
    assert runner.select_fleet_install(session, primary) is None
    monkeypatch.setattr(exercise, "available_binding", lambda s, p, cid: {} if cid == 83 else None)
    monkeypatch.setattr(runner.managed, "require_client", lambda *a, **k: None)
    assert runner.select_fleet_install(session, primary) == (83, primary)


def test_only_exact_existing_recovery_can_resume_after_exercise(monkeypatch):
    primary = SimpleNamespace(target={"target_release_id": "release"})
    clients = [SimpleNamespace(id=i) for i in (27, 28)]
    session = SimpleNamespace(exec=lambda _: SimpleNamespace(all=lambda: clients))
    monkeypatch.setattr(client_presence, "load_client_presence",
        lambda *a: SimpleNamespace(status=SimpleNamespace(is_online=True, agent_version="version")))
    monkeypatch.setattr(runner.machine, "current_install_policy", lambda *a: primary)
    monkeypatch.setattr(runner.machine, "_scope", lambda *a: {})
    monkeypatch.setattr(runner.machine, "existing_attempt", lambda *a, **k: object())
    monkeypatch.setattr(runner.machine, "attempt_rows", lambda *a, **k: [k["client_id"]])
    monkeypatch.setattr(recovery, "eligible_parent", lambda s, rows, p: object() if rows == [28] else None)
    monkeypatch.setattr(exercise, "available_binding", lambda *a: pytest.fail("retry created new exercise"))
    monkeypatch.setattr(runner.managed, "require_client", lambda *a, **k: None)
    assert runner.select_fleet_install(session, primary) == (28, primary)
