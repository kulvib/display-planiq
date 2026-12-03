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
        return "verified" if seq == 1254 else "absent"
    monkeypatch.setattr(inventory, "_server_status", server)
    result = inventory.project_versions(registry, source=source,
        records=[local(1250), local(1252), local(1253), local(1254), local(1255)],
        ubuntu_version="26.04")
    assert [r["release_sequence"] for r in result] == [1254, 1252, 1250]
    assert [r["preferred_source"] for r in result] == ["server", "local", "local"]
    assert result[0]["server_status"] == "verified" and result[0]["local_reported"]
    assert result[-1]["server_status"] == "not_retained"
    assert set(calls) == {1252, 1254}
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
