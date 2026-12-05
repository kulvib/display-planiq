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
    monkeypatch.setattr(audit,"installation_after",lambda *a:None)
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


def test_audit_uses_verified_rollback_installation_not_latest_forward_target(monkeypatch):
    registry = audit.load_registry()
    rows = {r["snapshot"]["target_release_id"]:r["snapshot"] for r in registry["releases"]}
    source,target=(rows[registry["active"][k]] for k in ("source_release_id","target_release_id"))
    client=SimpleNamespace(id=900,deleted_at=None,status="approved")
    presence=SimpleNamespace(is_online=True,agent_version=source["target_version"])
    monkeypatch.setattr(audit,"load_client_presence",lambda *a,**k:SimpleNamespace(status=presence))
    monkeypatch.setattr(audit,"installation_after",lambda *a:{"snapshot":source,"highest_release_sequence":target["target_release_sequence"]})
    monkeypatch.setattr(audit.managed,"registered_runtime_record",lambda *a,**k:None)
    verified=[]
    monkeypatch.setattr(audit.managed,"require_installed_evidence",lambda s,c,snap:verified.append(snap))
    session=SimpleNamespace(exec=lambda q:SimpleNamespace(first=lambda:SimpleNamespace(target_release_id=target["target_release_id"])))
    now=datetime.now(timezone.utc)
    assert audit.installed_observation(session,client,registry,now=now)["release_id"]==source["target_release_id"]
    assert verified==[source]
    def deny(*a):
        raise audit.PreparationDenied("Unresolved rollback")
    monkeypatch.setattr(audit,"installation_after",deny)
    assert audit.installed_observation(session,client,registry,now=now)["release_id"] is None


def test_reconcile_surveys_preserves_high_water_above_active_and_denies_incomplete():
    import hashlib,json
    registry=audit.load_registry()
    rows={r["snapshot"]["target_release_id"]:r["snapshot"] for r in registry["releases"]}
    source,target=(rows[registry["active"][k]] for k in ("source_release_id","target_release_id"))
    now=datetime.now(timezone.utc)
    database={"database_snapshot_complete":True,"blockers":[],
              "clients":{3:{"release_id":source["target_release_id"],"evidence":"durable_installation"}}}
    inv={"active_release_id":source["target_release_id"],"previous_release_id":target["target_release_id"],
         "highest_release_sequence":target["target_release_sequence"],
         "records":[{**snap,"manifest_sha256":"a"*64} for snap in (source,target)]}
    def report(value):
        return {"schema_version":1,"client_id":3,"observed_at":now.isoformat(),"inventory":value,
                "inventory_sha256":hashlib.sha256(json.dumps(value,sort_keys=True,separators=(",",":")).encode()).hexdigest(),
                "deletion_authorized":False}
    from service1.clientflow_rotation_inventory import reconcile_rotation_surveys
    result=reconcile_rotation_surveys(registry,database,{3:report(inv)},now=now)
    assert result["installed"]=={3:source["target_release_id"]}
    assert result["installed_high_water"]=={3:target["target_release_sequence"]}
    assert not result["rotation_authorized"] and result["trusted_collection_required"]
    for bad in ({}, {3:report({**inv,"highest_release_sequence":source["target_release_sequence"]})},
                {3:{**report(inv),"observed_at":"2000-01-01T00:00:00+00:00"}},
                {3:{**report(inv),"client_id":4}}, {3:{**report(inv),"inventory_sha256":"b"*64}}):
        with pytest.raises(ValueError):
            reconcile_rotation_surveys(registry,database,bad,now=now)

@pytest.mark.parametrize("reason", ["Uafsluttet rollbackforberedelse", "Uafsluttet lokal retentionreservation"])
def test_pending_reservation_is_a_read_only_blocker_not_an_observer_crash(monkeypatch, reason):
    registry = audit.load_registry()
    stable = registry["active"]["source_release_id"]
    control = SimpleNamespace(stable_release_id=stable, revision=registry["active"]["revision"])
    monkeypatch.setattr(audit, "review_stable_control", lambda *a: control)
    monkeypatch.setattr(audit, "load_catalog", lambda: {"releases": [{"release_id": stable}]})
    def deny(*a, **k):
        raise audit.RetentionReservationDenied(reason)
    monkeypatch.setattr(audit.managed, "require_quiescent_release_authority", deny)
    session = SimpleNamespace(exec=lambda q: SimpleNamespace(all=lambda: []))
    result = audit.collect_database(session, registry, now=datetime.now(timezone.utc))
    assert result["database_snapshot_complete"] is True
    assert result["blockers"] == ["outstanding_release_or_system_authority"]
    report = audit.build_report(registry, result, {}, {}, {"revision": 1,
        "minimum_safe_release_sequence": 1, "revoked_release_ids": []})
    assert not any(report[k] for k in ("deletion_authorized", "publication_authorized",
                                       "deployment_authorized", "promotion_authorized"))
    assert not report["plan"]["render_removal_candidates"]
    with pytest.raises(audit.RetentionReservationDenied):
        audit.managed.require_quiescent_release_authority(session, now=datetime.now(timezone.utc))
