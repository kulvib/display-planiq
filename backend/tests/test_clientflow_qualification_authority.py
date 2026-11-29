from datetime import datetime
from types import SimpleNamespace
import importlib.util
from pathlib import Path
from dataclasses import replace
from uuid import uuid4

import pytest

from service1 import clientflow_qualification_authority as authority
from service1 import clientflow_managed_rollout as managed


def fixture(monkeypatch):
    from scripts.tests.qualification_registry_fixture import baseline_registry
    monkeypatch.setattr(managed, "load_registry", baseline_registry)
    policy = managed.current_policy()
    candidate = {**policy.target, "target_release_id":"clientflow-1.4.3-seq-1253",
                 "target_release_sequence":1253,"bundle_sha256":"b"*64}
    historical = replace(policy, source=policy.target, target=candidate, revision=policy.revision+1)
    row = SimpleNamespace(id=str(uuid4()), client_id=19, requested_at=datetime(2026, 11, 28, 12),
                          bundle_sha256="b"*64, completed_at=None, state="authorized")
    events = {authority.WINDOW_EVENT:[SimpleNamespace(credential_id=None,
        payload=authority._window_payload(row, "credential-1"))], authority.ARM_EVENT:[]}
    monkeypatch.setattr(managed, "_events", lambda session, deployment, kind: events.get(kind, []))
    monkeypatch.setattr(managed, "has_slot", lambda *a: bool(events.get(managed.SLOT_EVENT)))
    return row, historical, events


def test_default_closed_flag_precedes_registry_or_db_access(monkeypatch):
    monkeypatch.delenv(authority.ENABLE_FLAG, raising=False)
    monkeypatch.setattr(authority, "current_qualification", lambda: pytest.fail("closed flag read registry"))
    with pytest.raises(managed.ManagedRolloutDenied):
        authority.require_enabled_control(None)


def test_armed_requires_same_credential_exact_receipt_and_slot(monkeypatch):
    row, historical, events = fixture(monkeypatch)
    assert not authority.armed(None, row, historical)
    with pytest.raises(managed.ManagedRolloutDenied):
        authority.credential_binding(None, row, "different")
    digest = authority.receipt_digest(authority.receipt(row,historical))
    with pytest.raises(managed.ManagedRolloutDenied):
        authority.arm_payload(row,historical,"c"*64)
    event = SimpleNamespace(credential_id="credential-1", payload=authority.arm_payload(row,historical,digest))
    events[authority.ARM_EVENT] = [event]
    with pytest.raises(managed.ManagedRolloutDenied):
        authority.armed(None,row,historical)
    events[managed.SLOT_EVENT] = [object()]
    assert authority.armed(None,row,historical)
    event.credential_id = "different"
    with pytest.raises(managed.ManagedRolloutDenied):
        authority.armed(None,row,historical)


def test_client_and_backend_receipt_digest_match(monkeypatch):
    row, historical, _ = fixture(monkeypatch)
    path = Path(__file__).resolve().parents[2] / "client/libexec/qualification-health-guard.py"
    spec = importlib.util.spec_from_file_location("qualification_guard_test", path)
    guard = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(guard)
    document = authority.receipt(row,historical)
    assert guard.receipt_digest(document) == authority.receipt_digest(document)


def test_qualification_visibility_requires_arm(monkeypatch):
    row, historical, events = fixture(monkeypatch)
    monkeypatch.setattr(managed,"is_managed",lambda *a:True)
    monkeypatch.setattr(authority,"marker",lambda *a:historical)
    assert not authority.visible_to_updater(None,row,"credential-1")
    digest = authority.receipt_digest(authority.receipt(row,historical))
    events[authority.ARM_EVENT] = [SimpleNamespace(credential_id="credential-1",
        payload=authority.arm_payload(row,historical,digest))]
    events[managed.SLOT_EVENT] = [object()]
    assert authority.visible_to_updater(None,row,"credential-1")
    with pytest.raises(managed.ManagedRolloutDenied):
        authority.visible_to_updater(None,row,"different")
