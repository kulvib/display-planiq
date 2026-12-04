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
                          bundle_sha256="b"*64, completed_at=None, state="authorized",
                          requested_by_user_id=1)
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


def test_incoming_mode_reuses_exact_retained_edge_and_restricts_client(monkeypatch):
    from copy import deepcopy
    from service1.clientflow_managed_release_registry import RegistryDenied
    from service1.clientflow_qualification_planning import registered_incoming_qualification
    from scripts.tests.qualification_registry_fixture import pre_1255_registration_registry
    registry = pre_1255_registration_registry()
    registry["active"]["enabled"] = False
    monkeypatch.setattr(managed, "load_registry", lambda: deepcopy(registry))
    monkeypatch.setenv(authority.MODE_FLAG, "incoming")
    monkeypatch.delenv(authority.CLIENT_FLAG, raising=False)
    with pytest.raises(managed.ManagedRolloutDenied, match="Explicit incoming"):
        authority.current_qualification()
    for raw in ("0", "03", "-3", "3 ", "9999999999"):
        monkeypatch.setenv(authority.CLIENT_FLAG, raw)
        with pytest.raises(managed.ManagedRolloutDenied):
            authority.current_qualification()
    monkeypatch.setenv(authority.CLIENT_FLAG, "3")
    primary, policy = authority.current_qualification()
    assert primary == policy and not policy.enabled
    assert policy.target["target_release_id"] in registry["retained_release_ids"]
    assert policy.source["target_release_id"] in registry["retained_release_ids"]
    authority.require_qualification_client(3)
    for wrong in (True, "3", 4):
        with pytest.raises(managed.ManagedRolloutDenied):
            authority.require_qualification_client(wrong)
    registry["active"]["enabled"] = True
    with pytest.raises(RegistryDenied):
        registered_incoming_qualification(registry)
    registry["active"]["enabled"] = False
    monkeypatch.setenv(authority.MODE_FLAG, "unexpected")
    with pytest.raises(managed.ManagedRolloutDenied):
        authority.current_qualification()


def test_incoming_rejects_pending_outgoing_qualification():
    from scripts.tests.qualification_registry_fixture import pre_rotation_registry
    from service1.clientflow_managed_release_registry import RegistryDenied
    from service1.clientflow_qualification_planning import registered_incoming_qualification
    with pytest.raises(RegistryDenied, match="Existing qualification"):
        registered_incoming_qualification(pre_rotation_registry())


def test_incoming_artifact_reuses_retained_path_not_private_publication(monkeypatch):
    from copy import deepcopy
    from service1 import clientflow_qualification_artifact as artifacts
    from scripts.tests.qualification_registry_fixture import pre_1255_registration_registry
    registry = pre_1255_registration_registry()
    registry["active"]["enabled"] = False
    monkeypatch.setenv(authority.MODE_FLAG, "incoming")
    monkeypatch.setenv(authority.CLIENT_FLAG, "3")
    monkeypatch.setattr(artifacts, "load_registry", lambda: deepcopy(registry))
    _, target, _ = artifacts.registered_incoming_qualification(registry)
    calls = []
    sentinel = object()
    monkeypatch.setattr(artifacts, "_open_retained_qualification",
                        lambda row: calls.append(row) or sentinel)
    assert artifacts.open_qualification_artifact(target["snapshot"]) is sentinel
    assert calls == [target]
    with pytest.raises(artifacts.ClientFlowReleaseArtifactError):
        artifacts.open_qualification_artifact({**target["snapshot"], "bundle_sha256": "0"*64})
    assert calls == [target]


def test_historical_pending_1255_cannot_open_incoming_recovery_mode(monkeypatch):
    from service1.clientflow_managed_release_registry import RegistryDenied
    from service1.clientflow_qualification_planning import registered_incoming_qualification, registered_qualification
    from scripts.tests.qualification_registry_fixture import reviewed_1255_transition
    registry, _ = reviewed_1255_transition()
    monkeypatch.delenv(authority.ENABLE_FLAG, raising=False)
    monkeypatch.setenv(authority.MODE_FLAG, "incoming")
    monkeypatch.setenv(authority.CLIENT_FLAG, "3")
    with pytest.raises(RegistryDenied, match="Existing qualification"):
        registered_incoming_qualification(registry)
    src, dst, revision = registered_qualification(registry)
    assert src["snapshot"]["target_release_sequence"] == 1254
    assert dst["snapshot"]["target_release_sequence"] == 1255 and revision == 5
    assert not registry["active"]["enabled"]



def test_live_rotated_1255_ordinary_policy_excludes_qualification(monkeypatch):
    from service1.clientflow_managed_release_registry import load_registry, RegistryDenied
    from service1.clientflow_qualification_planning import registered_qualification, registered_incoming_qualification
    registry = load_registry()
    assert registry["active"]["enabled"] is False
    registry["active"]["enabled"] = True  # Explicit historical open-policy denial.
    for lookup in (registered_qualification, registered_incoming_qualification):
        with pytest.raises(RegistryDenied, match="Ordinary order policy must be closed"):
            lookup(registry)
    # The frozen closed review is still valid for historical edge lookup.
    from scripts.tests.qualification_registry_fixture import reviewed_1255_transition
    _, closed = reviewed_1255_transition()
    with pytest.raises(RegistryDenied, match="Exactly one reviewed qualification"):
        registered_qualification(closed)
    src, dst, revision = registered_incoming_qualification(closed)
    assert (src["snapshot"]["target_release_sequence"], dst["snapshot"]["target_release_sequence"], revision) == (1254, 1255, 5)
    # A pure retained-edge lookup is not permission to run a qualification.
    monkeypatch.setenv(authority.MODE_FLAG, "incoming")
    monkeypatch.setenv(authority.CLIENT_FLAG, "3")
    monkeypatch.setenv(authority.ENABLE_FLAG, "0")
    with pytest.raises(managed.ManagedRolloutDenied, match="Releasekvalificering er lukket"):
        authority.require_enabled_control(None)


def test_machine_visibility_dispatch_requires_credential_and_never_uses_human_arm(monkeypatch):
    from service1 import clientflow_machine_install as machine

    row = SimpleNamespace(requested_by_user_id=None)
    calls = []
    monkeypatch.setattr(managed, "is_managed", lambda *a: True)
    monkeypatch.setattr(authority, "marker",
                        lambda *a: pytest.fail("machine order entered human qualification"))

    def require_credential(session, deployment, credential_id):
        assert deployment is row
        calls.append(("credential", credential_id))
        managed.require(credential_id == "bound", "credential mismatch")

    def machine_visible(session, deployment, credential_id):
        assert deployment is row
        calls.append(("machine", credential_id))
        return False

    monkeypatch.setattr(managed, "require_credential", require_credential)
    monkeypatch.setattr(machine, "visible_to_updater", machine_visible)
    assert authority.visible_to_updater(None, row, "bound") is False
    assert calls == [("credential", "bound"), ("machine", "bound")]
    calls.clear()
    with pytest.raises(managed.ManagedRolloutDenied, match="credential mismatch"):
        authority.visible_to_updater(None, row, "wrong")
    assert calls == [("credential", "wrong")]
