from copy import deepcopy
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from scripts import audit_clientflow_managed_retention as audit


def store_row(snapshot):
    return dict(release_id=snapshot["target_release_id"],
                version=snapshot["target_version"],
                release_sequence=snapshot["target_release_sequence"],
                sha256=snapshot["bundle_sha256"], size_bytes=snapshot["bundle_size"],
                approval_reference=snapshot["release_approval_reference"],
                source_commit=snapshot["source_commit"])


def test_store_observation_requires_exact_registered_bytes():
    registry = audit.load_registry()
    snapshot = registry["releases"][0]["snapshot"]
    row = store_row(snapshot)
    store = dict(approved_count=1, protected_latest=[row],
                 older_review_only=[], invalid_artifacts=[])
    assert audit.registered_store_observations(store, registry) == {
        snapshot["target_release_id"]: snapshot}
    for key in ("sha256", "size_bytes", "approval_reference", "source_commit", "release_id"):
        altered = deepcopy(store)
        altered["protected_latest"][0][key] = "wrong"
        with pytest.raises(ValueError):
            audit.registered_store_observations(altered, registry)
    with pytest.raises(ValueError):
        audit.registered_store_observations({**store, "approved_count": 2}, registry)
    with pytest.raises(ValueError):
        audit.registered_store_observations({**store, "invalid_artifacts": ["bad"]}, registry)
    with pytest.raises(ValueError):
        audit.registered_store_observations({**store, "approved_count": 2,
            "older_review_only": [row]}, registry)


def test_offline_durable_evidence_and_live_conflicts(monkeypatch):
    registry = audit.load_registry()
    snapshot = registry["releases"][-1]["snapshot"]
    rid = snapshot["target_release_id"]
    client = SimpleNamespace(id=900, deleted_at=None, status="approved")
    presence = SimpleNamespace(is_online=False, agent_version=None)
    monkeypatch.setattr(audit, "load_client_presence",
                        lambda *a, **k: SimpleNamespace(status=presence))
    monkeypatch.setattr(audit.managed, "registered_runtime_record", lambda *a, **k: None)
    verified = []
    monkeypatch.setattr(audit.managed, "require_installed_evidence",
                        lambda s, c, snap: verified.append(snap))
    session = SimpleNamespace(exec=lambda q: SimpleNamespace(
        first=lambda: SimpleNamespace(target_release_id=rid)))
    now = datetime.now(timezone.utc)
    assert audit.installed_observation(session, client, registry, now=now) == {
        "release_id": rid, "evidence": "durable_installation", "online": False}
    assert verified == [snapshot]
    presence.is_online = True
    presence.agent_version = "9.9.9"
    assert audit.installed_observation(session, client, registry, now=now)["release_id"] is None

    def deny(*args):
        raise audit.managed.ManagedRolloutDenied("unresolved recovery")
    monkeypatch.setattr(audit.managed, "require_installed_evidence", deny)
    presence.agent_version = snapshot["target_version"]
    assert audit.installed_observation(session, client, registry, now=now)["release_id"] is None
    client.deleted_at = now
    assert audit.installed_observation(session, client, registry, now=now)["evidence"] == "unclassified_registration"


def test_mixed_120_client_fleet_never_grants_execution():
    registry = audit.load_registry()
    snapshots = {r["snapshot"]["target_release_id"]: r["snapshot"]
                 for r in registry["releases"]}
    source = registry["active"]["source_release_id"]
    target = registry["active"]["target_release_id"]
    database = {
        "clients": {i: {"release_id": source if i % 2 else target,
                       "evidence": "durable_installation", "online": i % 3 == 0}
                    for i in range(1, 121)},
        "required_artifacts": registry["retained_release_ids"],
        "blockers": ["outstanding_release_or_system_authority"],
        "database_snapshot_complete": True,
    }
    security = {"revision": 1, "minimum_safe_release_sequence": 1, "revoked_release_ids": []}
    report = audit.build_report(registry, database, snapshots, snapshots, security)
    assert len(report["plan"]["client_paths"]) == 120
    assert not report["plan"]["render_removal_candidates"]
    assert not report["plan"]["archive_removal_candidates"]
    assert "outstanding_release_or_system_authority" in report["plan"]["blockers"]
    assert "independent_archive_not_verified" in report["plan"]["blockers"]
    assert not report["independent_archive_verified"]
    assert not any(report[k] for k in ("deletion_authorized", "publication_authorized",
                                       "deployment_authorized", "promotion_authorized"))
    database["clients"][120]["release_id"] = None
    report = audit.build_report(registry, database, snapshots, {}, security)
    assert "client_without_verified_path:120" in report["plan"]["blockers"]

def test_retention_contract_is_not_a_permanent_dependency(monkeypatch):
    registry = audit.load_registry()
    stable = registry["active"]["source_release_id"]
    control = SimpleNamespace(stable_release_id=stable, revision=registry["active"]["revision"])
    monkeypatch.setattr(audit, "review_stable_control", lambda *a: control)
    monkeypatch.setattr(audit.managed, "require_quiescent_release_authority", lambda *a, **k: None)
    monkeypatch.setattr(audit, "load_catalog", lambda: {"releases": [{"release_id": stable}]})
    session = SimpleNamespace(exec=lambda q: SimpleNamespace(all=lambda: []))
    result = audit.collect_database(session, registry, now=datetime.now(timezone.utc))
    assert result["required_artifacts"] == [stable]
    assert set(result["retained_contract"]) == set(registry["retained_release_ids"])
    assert result["stable_release_id"] == stable
    assert result["control_revision"] == registry["active"]["revision"]


def test_audit_recognizes_closed_promoted_control_without_granting_orders(monkeypatch):
    registry = audit.load_registry()
    registry["active"]["enabled"] = False
    target = registry["active"]["target_release_id"]
    control = SimpleNamespace(stable_release_id=target, revision=registry["active"]["revision"] + 1)
    session = SimpleNamespace(exec=lambda q: SimpleNamespace(one_or_none=lambda: control))
    calls = []
    monkeypatch.setattr(audit, "load_catalog", lambda: {"test": "catalog"})
    monkeypatch.setattr(audit.managed, "require_managed_binding", lambda catalog, row: calls.append(row))
    assert audit.review_stable_control(session, registry) is control
    assert calls == [control]
    registry["active"]["enabled"] = True
    with pytest.raises(audit.managed.ManagedRolloutDenied):
        audit.review_stable_control(session, registry)
