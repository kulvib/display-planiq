"""Storage-source preference is independent of execution authority."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from service1 import clientflow_rollback_inventory as inventory
from service1 import clientflow_rotation_inventory as survey
from service1.clientflow_managed_release_registry import load_registry, release_record
from service1.clientflow_rollback_archive_reference import load_reference


def approved_manifest(registry, snapshot):
    return next(row["manifest_sha256"] for row in load_reference(registry)["verified"]
                if row["snapshot"] == snapshot)


def test_server_preferred_and_older_local_release_not_limited_to_retention(monkeypatch):
    registry = load_registry()
    source = release_record(registry, registry["active"]["target_release_id"])["snapshot"]
    rows = {r["snapshot"]["target_release_sequence"]: r["snapshot"] for r in registry["releases"]}
    def local(seq):
        return {**rows[seq], "manifest_sha256": approved_manifest(registry, rows[seq])}
    # 1250 is ordinary approved history outside the server retention set;
    # 1253 is a qualification-only release and must not be offered.
    calls = []
    def server(row):
        seq = row["snapshot"]["target_release_sequence"]
        calls.append(seq)
        return "verified" if seq in {1254, 1255} else "absent"
    monkeypatch.setattr(inventory, "_server_status", server)
    result = inventory.project_versions(registry, source=source,
        records=[local(1250), local(1252), local(1253), local(1254), local(1255)],
        ubuntu_version="26.04")
    assert [r["release_sequence"] for r in result] == [1255, 1254, 1252, 1250]
    assert [r["preferred_source"] for r in result] == ["server", "server", "local", "local"]
    assert all(r["server_status"] == "verified" and r["local_reported"] for r in result[:2])
    assert all(r["server_status"] == "not_retained" for r in result[2:])
    assert set(calls) == {1254, 1255}
    assert all(not r["rollback_authorized"] and not r["local_payload_verified"] for r in result)


def test_invalid_server_does_not_silently_fall_back_to_local(monkeypatch):
    registry = load_registry()
    source = release_record(registry, registry["active"]["target_release_id"])["snapshot"]
    target = release_record(registry, registry["active"]["source_release_id"])["snapshot"]
    monkeypatch.setattr(inventory, "_server_status", lambda row: "unverified")
    result = inventory.project_versions(registry, source=source,
        records=[{**target, "manifest_sha256": approved_manifest(registry, target)}], ubuntu_version="26.04")
    assert len(result) == 1 and result[0]["preferred_source"] is None
    assert result[0]["server_status"] == "unverified"
    assert not result[0]["rollback_authorized"]


def test_projection_rejects_mismatched_local_snapshot_and_incompatible_platform(monkeypatch):
    registry = load_registry()
    source = release_record(registry, registry["active"]["target_release_id"])["snapshot"]
    target = release_record(registry, registry["active"]["source_release_id"])["snapshot"]
    monkeypatch.setattr(inventory, "_server_status", lambda row: "absent")
    local = {**target, "bundle_sha256": "0"*64, "manifest_sha256": "a"*64}
    assert inventory.project_versions(registry, source=source, records=[local],
                                      ubuntu_version="26.04") == []
    wrong_manifest = {**target, "manifest_sha256": "0"*64}
    assert inventory.project_versions(registry, source=source, records=[wrong_manifest],
                                      ubuntu_version="26.04") == []
    assert inventory.project_versions(registry, source=source, records=[target],
                                      ubuntu_version="unsupported") == []
    with pytest.raises(ValueError, match="Ambiguous"):
        inventory.project_versions(registry, source=source, records=[local, local],
                                   ubuntu_version="26.04")


def test_read_only_command_purpose_never_widens_rotation_authority():
    registry = load_registry()
    closed = deepcopy(registry)
    closed["active"]["enabled"] = False
    registry["active"]["enabled"] = True  # Simulate the former ordinary-order policy.
    row = SimpleNamespace(id="example", idempotency_key=survey.ROTATION_PREFIX+"example")
    assert survey._survey_scope_allowed(row, closed)
    assert not survey._survey_scope_allowed(row, registry)
    row.idempotency_key = survey.ROLLBACK_PREFIX+"example"
    assert survey._survey_scope_allowed(row, closed)
    assert survey._survey_scope_allowed(row, registry)
    row.idempotency_key = survey.ROLLBACK_PREFIX+"other"
    assert not survey._survey_scope_allowed(row, registry)
    assert not survey._survey_scope_allowed(row, closed)


def test_inventory_order_availability_is_advisory_and_default_closed(monkeypatch):
    from service1 import clientflow_selected_rollback as selected
    registry = load_registry()
    source = release_record(registry, registry["active"]["target_release_id"])["snapshot"]
    target = release_record(registry, registry["active"]["source_release_id"])["snapshot"]
    monkeypatch.setattr(inventory, "_server_status", lambda row: "verified")
    rows = inventory.project_versions(registry, source=source,
        records=[{**target, "manifest_sha256": approved_manifest(registry, target)}], ubuntu_version="26.04")
    assert rows and all(not row["order_available"] and not row["rollback_authorized"] for row in rows)
    monkeypatch.setattr(selected, "source_enabled", lambda kind: kind == "server")
    monkeypatch.setattr(selected, "select_pair", lambda *a, **kw: None)
    rows = inventory.project_versions(registry, source=source, records=[], ubuntu_version="26.04")
    assert rows and all(row["order_available"] and not row["rollback_authorized"] for row in rows)


def test_recent_rollback_history_requires_exact_terminal_receipt(monkeypatch):
    from datetime import datetime
    from service1 import clientflow_managed_rollback_closure as history

    marker = SimpleNamespace(id="closed", event_type=history.CLOSED,
        payload={"operation_id": "operation"}, received_at=datetime(2026, 12, 3))
    row = SimpleNamespace(id="operation")
    source = {"target_release_id": "clientflow-1.4.5-seq-1255", "target_release_sequence": 1255}
    target = {"target_release_id": "clientflow-1.4.4-seq-1254", "target_release_sequence": 1254}
    body = {"request": {"source": source, "target": target, "installation_source": "server"}}
    marker.payload["installation"] = {"snapshot": target}
    session = SimpleNamespace(exec=lambda query: SimpleNamespace(all=lambda: [(marker, 3, "Viborg1")]))
    monkeypatch.setattr(history.prep, "_get", lambda *a: (row, body))
    monkeypatch.setattr(history.prep, "_marker", lambda *a: None)
    monkeypatch.setattr(history, "_closed_marker", lambda *a: marker)
    monkeypatch.setattr(history.delivery, "_result", lambda *a: SimpleNamespace(
        payload={"result": {"receipt": {"outcome": "succeeded"}}}))
    result = history.recent_rollback_history(session)
    assert result["recent_rollbacks_verified"] is True
    assert result["recent_rollbacks"] == [{
        "operation_id": "operation", "client_id": 3, "client_name": "Viborg1",
        "source_release_id": source["target_release_id"], "target_release_id": target["target_release_id"],
        "installation_source": "server", "state": "succeeded", "observed_release_id": target["target_release_id"],
        "completed_at": marker.received_at}]
    monkeypatch.setattr(history, "_closed_marker", lambda *a: None)
    assert history.recent_rollback_history(session) == {"recent_rollbacks_verified": False, "recent_rollbacks": []}
    marker.event_type = history.prep.CANCEL_ACK
    monkeypatch.setattr(history.prep, "_marker", lambda *a: SimpleNamespace(id="cancel"))
    monkeypatch.setattr(history.prep, "cancellation_ack", lambda *a: marker)
    cancelled = history.recent_rollback_history(session)
    assert cancelled["recent_rollbacks"][0]["state"] == "cancelled"
    assert cancelled["recent_rollbacks"][0]["observed_release_id"] is None


def test_rollback_projection_explains_closed_protocol_and_unreviewed_pair(monkeypatch):
    from service1 import clientflow_selected_rollback as selected
    registry = load_registry()
    source = release_record(registry, registry["active"]["target_release_id"])["snapshot"]
    target = release_record(registry, registry["active"]["source_release_id"])["snapshot"]
    local = {**target, "manifest_sha256": approved_manifest(registry, target)}
    monkeypatch.setattr(selected, "source_enabled", lambda kind: False)
    monkeypatch.setattr(selected.pair_policy, "REVIEWED_SERVER_PAIRS", frozenset())
    monkeypatch.setattr(selected.pair_policy, "REVIEWED_LOCAL_PAIRS", frozenset())
    monkeypatch.setattr(inventory, "_server_status", lambda row: "verified")
    rows = inventory.project_versions(registry, source=source, records=[local], ubuntu_version="26.04")
    assert rows[0]["preferred_source"] == "server"
    assert rows[0]["order_blockers"] == ["source_protocol_closed", "exact_pair_not_reviewed"]
    assert rows[0]["order_available"] is False
    monkeypatch.setattr(inventory, "_server_status", lambda row: "unverified")
    rows = inventory.project_versions(registry, source=source, records=[local], ubuntu_version="26.04")
    assert rows[0]["order_blockers"] == ["server_not_verified"]
    assert rows[0]["preferred_source"] is None
    monkeypatch.setattr(inventory, "_server_status", lambda row: "absent")
    rows = inventory.project_versions(registry, source=source, records=[local], ubuntu_version="26.04")
    assert rows[0]["preferred_source"] is None
    assert rows[0]["order_available"] is False
    assert rows[0]["order_blockers"] == ["server_not_verified"]


def test_update_blocker_distinguishes_closed_transition_and_promoted_standard():
    from service1.routers.clientflow_release_administration import _managed_update_blocker
    source = {"target_release_id": "source"}
    target = {"target_release_id": "target"}
    policy = SimpleNamespace(enabled=False, target=target)
    assert _managed_update_blocker(policy, source, False, False) == "transition_closed"
    assert _managed_update_blocker(policy, source, True, False) == "standard_binding_pending"
    assert _managed_update_blocker(policy, target, False, False) == "no_newer_release"
    policy.enabled = True
    assert _managed_update_blocker(policy, source, False, False) == "control_not_verified"
    assert _managed_update_blocker(policy, source, False, True) is None
