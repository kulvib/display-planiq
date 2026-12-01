from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
import uuid

import pytest

from service1 import clientflow_rotation_legacy_inventory as legacy
from service1.clientflow_managed_release_registry import load_registry
from service1.clientflow_rotation_planning import fingerprint
from service1.clientflow_update_models import ClientFlowDeploymentEvent

ROOT = Path(__file__).resolve().parents[2]


def registry_fixture():
    from scripts.tests.qualification_registry_fixture import pre_1255_registration_registry
    registry = pre_1255_registration_registry()
    row = json.loads((ROOT / "backend/service1/clientflow_1255_successor_approval.json").read_bytes())
    registry["releases"].append(row)
    registry["transitions"].append({"source_release_id": legacy.SOURCE,
        "target_release_id": legacy.TARGET, "revision": 5})
    return registry


def promoted_fixture():
    registry = registry_fixture()
    registry["active"] = {"source_release_id": legacy.SOURCE,
        "target_release_id": legacy.TARGET, "revision": 5, "enabled": False}
    registry["retained_release_ids"] = [legacy.PREVIOUS, legacy.SOURCE, legacy.TARGET]
    return registry


def test_bridge_is_only_exact_old_or_new_closed_registry():
    assert legacy.require_scope(registry_fixture()).target["target_release_id"] == legacy.SOURCE
    assert legacy.require_scope(promoted_fixture()).revision == 4


@pytest.mark.parametrize("change", ["active", "revision", "bundle", "edge", "source"])
def test_bridge_denies_other_release_scope(change):
    registry = registry_fixture()
    if change == "active":
        registry["active"]["enabled"] = True
    elif change == "revision":
        registry["active"]["revision"] = 3
    elif change == "bundle":
        registry["releases"][-1]["snapshot"]["bundle_sha256"] = "0"*64
    elif change == "edge":
        registry["transitions"].pop()
    else:
        registry["releases"][-2]["snapshot"]["bundle_sha256"] = "0"*64
    with pytest.raises(ValueError):
        legacy.require_scope(registry)


def report_fixture(registry, now):
    inventory = {"active_release_id": legacy.SOURCE, "previous_release_id": None,
        "highest_release_sequence": 1255, "records": [
            {**row["snapshot"], "manifest_sha256": "a"*64} for row in registry["releases"]]}
    digest = hashlib.sha256(json.dumps(inventory, sort_keys=True, separators=(",", ":"),
        ensure_ascii=True, allow_nan=False).encode()).hexdigest()
    return {"schema_version": 1, "client_id": 3, "observed_at": now.isoformat(),
            "inventory": inventory, "inventory_sha256": digest, "deletion_authorized": False}


def test_bridge_report_retains_exact_monotonic_floor_and_no_authority():
    registry = registry_fixture()
    now = datetime.now(timezone.utc)
    result = legacy.validate_report(registry, report_fixture(registry, now), now=now)
    assert result["installed"] == {3: legacy.SOURCE}
    assert result["installed_high_water"] == {3: 1255}
    assert not result["rotation_authorized"] and not result["deletion_authorized"]


@pytest.mark.parametrize("change", ["floor", "missing_target", "previous", "stale"])
def test_bridge_report_rejects_missing_exact_retry_or_stale_inventory(change):
    registry = registry_fixture()
    now = datetime.now(timezone.utc)
    report = report_fixture(registry, now)
    inv = report["inventory"]
    if change == "floor":
        inv["highest_release_sequence"] = 1254
    elif change == "missing_target":
        inv["records"].pop()
    elif change == "previous":
        inv["previous_release_id"] = legacy.PREVIOUS
    else:
        report["observed_at"] = (now-timedelta(minutes=11)).isoformat()
    report["inventory_sha256"] = hashlib.sha256(json.dumps(inv, sort_keys=True, separators=(",", ":"),
        ensure_ascii=True, allow_nan=False).encode()).hexdigest()
    with pytest.raises(ValueError):
        legacy.validate_report(registry, report, now=now)


def test_bridge_default_off_and_wrong_client(monkeypatch):
    monkeypatch.delenv(legacy.FLAG, raising=False)
    with pytest.raises(ValueError, match="bridge is closed"):
        legacy._live(None, registry_fixture(), deployment_id="not-used", now=datetime.now(timezone.utc))
    with pytest.raises(ValueError, match="Wrong legacy survey client"):
        legacy.record(None, client_id=4, credential_id="not-used", deployment_id="not-used",
                      body=None, now=datetime.now(timezone.utc))


def collector_fixture(monkeypatch):
    registry = registry_fixture()
    now = datetime.now(timezone.utc)
    boot, cred, deployment, eventid = [str(uuid.uuid4()) for _ in range(4)]
    client = SimpleNamespace(last_boot_id=boot, organization_id=None)
    credential = SimpleNamespace(id=cred)
    latest = SimpleNamespace(id=deployment, completed_at=now-timedelta(minutes=3))
    acceptance = SimpleNamespace(created_at=now-timedelta(minutes=2))
    proof = {"kind": "outgoing_qualification_restore", "deployment_id": deployment}
    event = SimpleNamespace(id=eventid, credential_id=cred, occurred_at=now, received_at=now,
        payload={"registry_fingerprint": fingerprint(registry), "boot_id": boot, "organization_id": None,
                 "recovery": proof, "report": report_fixture(registry, now)})
    monkeypatch.setattr(legacy.managed, "latest_order", lambda *a: latest)
    monkeypatch.setattr(legacy, "_live", lambda *a, **k: (client, credential, latest, acceptance, proof))
    session = SimpleNamespace(exec=lambda query: SimpleNamespace(first=lambda: event))
    database = {"database_snapshot_complete": True, "blockers": [],
                "clients": {3: {"release_id": legacy.SOURCE, "evidence": "durable_installation"}}}
    return session, registry, database, event, now


def test_bridge_collection_uses_latest_authenticated_receipt(monkeypatch):
    session, registry, db, event, now = collector_fixture(monkeypatch)
    result = legacy.collect(session, registry, db, source_registry_fingerprint=fingerprint(registry),
                            now=now, survey_id=event.id)
    assert result["survey_id"] == event.id and result["installed_high_water"] == {3: 1255}


@pytest.mark.parametrize("change", ["id", "credential", "boot", "org", "proof", "stale", "fleet"])
def test_bridge_collection_denies_replayed_or_changed_receipt(monkeypatch, change):
    session, registry, db, event, now = collector_fixture(monkeypatch)
    survey_id = event.id
    if change == "id":
        survey_id = str(uuid.uuid4())
    elif change == "credential":
        event.credential_id = str(uuid.uuid4())
    elif change == "boot":
        event.payload["boot_id"] = str(uuid.uuid4())
    elif change == "org":
        event.payload["organization_id"] = 99
    elif change == "proof":
        event.payload["recovery"] = {}
    elif change == "stale":
        event.received_at = now-timedelta(minutes=11)
    else:
        db["clients"][4] = db["clients"][3]
    with pytest.raises(ValueError):
        legacy.collect(session, registry, db, source_registry_fingerprint=fingerprint(registry),
                       now=now, survey_id=survey_id)

def test_legacy_request_preserves_null_predecessor_after_automatic_rollback():
    from pydantic import ValidationError
    registry = registry_fixture()
    report = report_fixture(registry, datetime.now(timezone.utc))
    raw = {"registry_fingerprint": fingerprint(registry), "boot_id": str(uuid.uuid4()),
           "observed_at": report["observed_at"], "inventory_sha256": report["inventory_sha256"],
           "inventory": report["inventory"]}
    request = legacy.LegacyInventoryRequest.model_validate(raw)
    assert request.inventory.previous_release_id is None
    assert request.inventory.highest_release_sequence == 1255
    raw["inventory"]["previous_release_id"] = legacy.PREVIOUS
    with pytest.raises(ValidationError):
        legacy.LegacyInventoryRequest.model_validate(raw)

def test_record_rejects_bad_report_before_authority_lock(monkeypatch):
    registry = registry_fixture()
    monkeypatch.setattr(legacy.managed, "load_registry", lambda: registry)
    def unexpected(*args, **kwargs):
        pytest.fail("Malformed report must not reach authority locks")
    monkeypatch.setattr(legacy, "_live", unexpected)
    now = datetime.now(timezone.utc)
    report = report_fixture(registry, now)
    raw = {"registry_fingerprint": fingerprint(registry), "boot_id": str(uuid.uuid4()),
           "observed_at": report["observed_at"], "inventory_sha256": "0"*64,
           "inventory": report["inventory"]}
    request = legacy.LegacyInventoryRequest.model_validate(raw)
    with pytest.raises(ValueError, match="survey installation differs"):
        legacy.record(None, client_id=3, credential_id="not-used", deployment_id="not-used",
                      body=request, now=now)


def test_record_binds_observation_to_authenticated_identity(monkeypatch):
    registry = registry_fixture()
    now = datetime.now(timezone.utc)
    report = report_fixture(registry, now)
    boot, cred, deployment, eventid = [str(uuid.uuid4()) for _ in range(4)]
    raw = {"registry_fingerprint": fingerprint(registry), "boot_id": boot,
           "observed_at": report["observed_at"], "inventory_sha256": report["inventory_sha256"],
           "inventory": report["inventory"]}
    request = legacy.LegacyInventoryRequest.model_validate(raw)
    client = SimpleNamespace(last_boot_id=boot, organization_id=7)
    credential = SimpleNamespace(id=cred)
    latest = SimpleNamespace(id=deployment, completed_at=now-timedelta(minutes=2))
    acceptance = SimpleNamespace(created_at=now-timedelta(minutes=1))
    proof = {"kind": "outgoing_qualification_restore", "deployment_id": deployment}
    calls = []
    session = SimpleNamespace(flush=lambda: calls.append("flush"))
    monkeypatch.setattr(legacy.managed, "load_registry", lambda: registry)
    def live(s, r, **kwargs):
        assert s is session and r == registry
        assert kwargs == {"deployment_id": deployment, "credential_id": cred,
                          "now": now, "lock": True}
        calls.append("live")
        return client, credential, latest, acceptance, proof
    monkeypatch.setattr(legacy, "_live", live)
    def append(s, **kwargs):
        assert s is session
        assert kwargs == {"deployment_id": deployment, "event_type": legacy.EVENT,
                          "credential_id": cred, "occurred_at": now,
                          "payload": {"registry_fingerprint": fingerprint(registry),
                                      "boot_id": boot, "organization_id": 7,
                                      "recovery": proof, "report": report}}
        calls.append("append")
        return SimpleNamespace(id=eventid)
    monkeypatch.setattr(legacy, "append_event", append)
    result = legacy.record(session, client_id=3, credential_id=cred, deployment_id=deployment,
                           body=request, now=now)
    assert calls == ["live", "append", "flush"]
    assert result == {"survey_id": eventid, "registry_fingerprint": fingerprint(registry),
                      "inventory_sha256": report["inventory_sha256"], "protocol": legacy.PROTOCOL,
                      "rotation_authorized": False, "deletion_authorized": False}
    request.boot_id = str(uuid.uuid4())
    with pytest.raises(ValueError, match="boot changed"):
        legacy.record(session, client_id=3, credential_id=cred, deployment_id=deployment,
                      body=request, now=now)
    assert calls == ["live", "append", "flush", "live"]

