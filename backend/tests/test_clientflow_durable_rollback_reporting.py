"""Durable signed rollback reporting across an older active ClientFlow release."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import uuid
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[2]
LIB = ROOT / "client/release/lib"
if str(LIB) not in sys.path:
    sys.path.insert(0, str(LIB))

from clientflow_release import rollback_outbox, transaction  # noqa: E402
from clientflow_release.builder import _create_updater_pyz  # noqa: E402
from clientflow_release.rollback_outbox import RollbackOutboxError, RollbackReceiptQueue  # noqa: E402
from clientflow_release.updater_client import StableUpdaterClient  # noqa: E402
from clientflow_release.updater_transport import UpdaterHTTPError  # noqa: E402


PERMIT = "11111111-1111-4111-8111-111111111111"
TARGET = "clientflow-1.3.40-seq-1241"


def receipt():
    return {
        "permit_id": PERMIT,
        "event_id": str(uuid.uuid5(uuid.NAMESPACE_URL, "planiq-clientflow-rollback-succeeded:" + PERMIT)),
        "outcome": "succeeded",
        "occurred_at": "2026-10-23T12:34:00Z",
        "to_release_id": TARGET,
    }


def test_durable_receipt_is_minimal_and_deterministic():
    result = rollback_outbox._receipt(receipt())
    assert result == receipt()
    assert "reason" not in result and "credential" not in result
    for mutate in (lambda x: x.update(event_id=str(uuid.uuid4())),
                   lambda x: x.update(to_release_id="../../etc/passwd"),
                   lambda x: x.update(outcome="unknown"),
                   lambda x: x.update(permit_id="not a uuid"),
                   lambda x: x.update(occurred_at="bad date"),
                   lambda x: x.update(secret="unsafe")):
        invalid = receipt()
        mutate(invalid)
        with pytest.raises(RollbackOutboxError):
            rollback_outbox._receipt(invalid)




def failed_receipt():
    value = receipt()
    value["outcome"] = "failed"
    value["event_id"] = str(uuid.uuid5(uuid.NAMESPACE_URL, "planiq-clientflow-rollback-failed:" + PERMIT))
    return value


def test_failed_receipt_is_exactly_bound_and_exportable(tmp_path, monkeypatch):
    result = failed_receipt()
    assert rollback_outbox._receipt(result) == result
    with pytest.raises(RollbackOutboxError, match="event-ID"):
        rollback_outbox._receipt({**result, "event_id": receipt()["event_id"]})
    state = {"schema_version": 2, "used_rollback_permits": {PERMIT: TARGET},
             "rollback_reports": {PERMIT: result}}
    published = []
    monkeypatch.setattr(rollback_outbox.os, "geteuid", lambda: 0)
    monkeypatch.setattr(rollback_outbox, "_read_root_state", lambda path: state)
    monkeypatch.setattr(rollback_outbox, "_root_outbox_directory", lambda *a, **k: None)
    monkeypatch.setattr(rollback_outbox, "_write_receipt", lambda path, value, **kw: published.append(value) or True)
    assert rollback_outbox.export_completed_rollbacks(
        state_path=tmp_path / "root", outbox_root=tmp_path / "outbox", updater_gid=1234
    ) == {"published": 1, "total": 1}
    assert published == [result]


def test_failed_signed_rollback_records_terminal_outcome_after_automatic_restore(tmp_path, monkeypatch):
    from test_clientflow_signed_rollback_permit_contract import setup, REASON, PREVIOUS, APPROVAL, CURRENT
    layout, _calls, permit, sign = setup(tmp_path, monkeypatch)
    original_health_check = transaction._health_check

    def fail_rollback_target(layout_arg, release_id, **kwargs):
        if release_id == PREVIOUS:
            raise transaction.TransactionError("synthetic target health failure")
        return original_health_check(layout_arg, release_id, **kwargs)

    monkeypatch.setattr(transaction, "_health_check", fail_rollback_target)
    with pytest.raises(transaction.TransactionError, match="Aktivering fejlede"):
        transaction.rollback_release(
            release_id=PREVIOUS, expected_release_approval_reference=APPROVAL,
            reason=REASON, permit_file=sign(), layout=layout,
        )
    state = transaction.load_state(layout)
    assert state["active_release_id"] == CURRENT
    assert state["activation_intent"] is None
    assert state["used_rollback_permits"][permit["permit_id"]] == PREVIOUS
    assert state["rollback_reports"][permit["permit_id"]]["outcome"] == "failed"
    assert state["rollback_reports"][permit["permit_id"]]["to_release_id"] == PREVIOUS


def test_transport_accepts_exact_failed_receipt_only():
    from clientflow_release.updater_transport import UpdaterTransport, UpdaterTransportError
    transport = UpdaterTransport.__new__(UpdaterTransport)
    transport._json_request = lambda **kwargs: {"status": "failed", "replayed": True}
    assert transport.report_rollback_result("token", failed_receipt()) == {"status": "failed", "replayed": True}
    with pytest.raises(UpdaterTransportError, match="eksakte rollback-resultat"):
        transport.report_rollback_result("token", receipt())

def test_root_export_from_atomic_state_is_idempotent_and_does_not_publish_secrets(tmp_path, monkeypatch):
    state = {"schema_version": 2, "used_rollback_permits": {PERMIT: TARGET},
             "rollback_reports": {PERMIT: receipt()}}
    monkeypatch.setattr(rollback_outbox.os, "geteuid", lambda: 0)
    monkeypatch.setattr(rollback_outbox, "_read_root_state", lambda path: state)
    # No filesystem credential details leak into the public receipt.
    output = []
    monkeypatch.setattr(rollback_outbox, "_root_outbox_directory", lambda *a, **k: None)
    monkeypatch.setattr(rollback_outbox, "_write_receipt", lambda path, value, **kw: output.append((path, value)) or True)
    result = rollback_outbox.export_completed_rollbacks(state_path=tmp_path / "secret", outbox_root=tmp_path / "public", updater_gid=1000)
    assert result == {"published": 1, "total": 1}
    assert output[0][1] == receipt()
    assert output[0][0].name == receipt()["event_id"] + ".json"
    state["used_rollback_permits"][PERMIT] = "clientflow-1.3.38-seq-1239"
    with pytest.raises(RollbackOutboxError, match="forbrugsjournal"):
        rollback_outbox.export_completed_rollbacks(state_path=tmp_path / "secret", outbox_root=tmp_path / "public", updater_gid=1000)


@pytest.mark.skipif(os.geteuid() != 0, reason="root-owned outbox requires root for full filesystem test")
def test_outbox_rejects_replacement_of_committed_receipt(tmp_path):
    location = tmp_path / "event.json"
    location.write_text(json.dumps(receipt()))
    location.chmod(0o640)
    assert rollback_outbox._write_receipt(location, receipt(), gid=os.getgid()) is False or os.geteuid() != 0
    changed = receipt()
    changed["occurred_at"] = "2026-10-23T12:35:00Z"
    with pytest.raises(RollbackOutboxError):
        rollback_outbox._write_receipt(location, changed, gid=os.getgid())


def test_ack_is_durable_and_does_not_relax_private_directory(tmp_path):
    path = tmp_path / "private"
    path.mkdir(mode=0o700)
    queue = RollbackReceiptQueue(path, outbox_root=tmp_path / "no-outbox")
    queue.acknowledge(receipt())
    assert stat.S_IMODE(path.stat().st_mode) == 0o700
    assert stat.S_IMODE(queue.ack_path.stat().st_mode) == 0o600
    assert queue._acknowledged() == {receipt()["event_id"]: PERMIT}
    queue.acknowledge(receipt())
    assert len(queue._acknowledged()) == 1
    queue.ack_path.unlink()
    queue.ack_path.symlink_to(tmp_path / "sensitive")
    with pytest.raises((RollbackOutboxError, OSError)):
        queue.acknowledge(receipt())


def test_signed_rollback_writes_receipt_in_same_success_commit(tmp_path, monkeypatch):
    # Exactly the same state write that durably marks the rollback target active.
    # Inject a crash after commit but before manual_rollback history could save.
    from test_clientflow_signed_rollback_permit_contract import setup, REASON, PREVIOUS, APPROVAL
    layout, _calls, permit, sign = setup(tmp_path, monkeypatch)
    original = transaction._append_history

    def crash_after_success(state, event, **details):
        if event == "manual_rollback":
            raise RuntimeError("simulated power loss after committed activation")
        return original(state, event, **details)

    monkeypatch.setattr(transaction, "_append_history", crash_after_success)
    with pytest.raises(RuntimeError, match="simulated power loss"):
        transaction.rollback_release(release_id=PREVIOUS,
                                     expected_release_approval_reference=APPROVAL,
                                     reason=REASON, permit_file=sign(), layout=layout)
    committed = transaction.load_state(layout)
    assert committed["active_release_id"] == PREVIOUS
    assert committed["activation_intent"] is None
    assert committed["rollback_reports"][permit["permit_id"]]["outcome"] == "succeeded"
    assert committed["rollback_reports"][permit["permit_id"]]["to_release_id"] == PREVIOUS
    assert not any(e["event"] == "manual_rollback" for e in committed["history"])


def test_old_unsigned_rollback_never_gets_false_central_receipt(tmp_path, monkeypatch):
    from test_clientflow_manual_rollback_1241 import prepare, PREVIOUS, APPROVAL
    layout, _ = prepare(tmp_path, monkeypatch)
    transaction.rollback_release(release_id=PREVIOUS,
                                 expected_release_approval_reference=APPROVAL,
                                 reason="Manuel ældre nødrulning", layout=layout)
    assert transaction.load_state(layout).get("rollback_reports", {}) == {}


def test_zipapp_keeps_root_journal_and_transaction_code_out_of_nonroot_runtime(tmp_path):
    pyz = tmp_path / "updater.pyz"
    _create_updater_pyz(ROOT, pyz, epoch=1_700_000_000)
    with zipfile.ZipFile(pyz) as zf:
        names = set(zf.namelist())
    assert "clientflow_release/rollback_outbox.py" in names
    assert "clientflow_release/transaction.py" not in names
    assert "clientflow_release/cli.py" not in names
    assert "clientflow_release/rollback_verifier.py" not in names


def test_updater_retries_pending_409_and_acks_only_real_success(tmp_path, monkeypatch):
    from clientflow_release import updater_client
    class FakeQueue:
        def __init__(self, *a, **k):
            pass
        def pending(self):
            return [receipt()]
        def acknowledge(self, value):
            acknowledgements.append(value)
    acknowledgements = []
    monkeypatch.setattr(updater_client, "RollbackReceiptQueue", FakeQueue)
    class FakeTransport:
        def __init__(self):
            self.status = 409
        def report_rollback_result(self, token, data):
            assert token == "token"
            assert data == receipt()
            if self.status:
                raise UpdaterHTTPError(self.status, "pending")
            return {"status": "succeeded", "replayed": True}
    transport = FakeTransport()
    client = StableUpdaterClient.__new__(StableUpdaterClient)
    client.config = type("Config", (), {"state_root": tmp_path})()
    client.transport = transport
    client._report_rollback_receipts("token")
    assert not acknowledgements
    transport.status = 0
    client._report_rollback_receipts("token")
    assert acknowledgements == [receipt()]
    transport.status = 403
    with pytest.raises(UpdaterHTTPError):
        client._report_rollback_receipts("token")
    assert len(acknowledgements) == 1


def test_stable_root_exporter_survives_old_release_and_isolated_from_network():
    transaction_code = (ROOT / "client/release/lib/clientflow_release/transaction.py").read_text()
    assert "planiq-rollback-outbox-export.service" in transaction_code
    assert "SIGNED_ROLLBACK_MIN_SOURCE_SEQUENCE" in transaction_code
    assert "promote_durable_rollback_host" in transaction_code
    assert "rollback-promotion.json" in transaction_code
    assert 'value["release_sequence"] > seq' in transaction_code
    assert "_remove_managed_units(layout)" in transaction_code
    service = (ROOT / "client/stable-systemd/planiq-rollback-outbox-export.service").read_text()
    timer = (ROOT / "client/stable-systemd/planiq-rollback-outbox-export.timer").read_text()
    assert "User=root" in service
    assert "RestrictAddressFamilies=AF_UNIX" in service
    assert "ReadWritePaths=/var/lib/planiq-rollback-outbox" in service
    assert "ProtectSystem=strict" in service
    assert "export-rollback-reports" in service
    assert "OnUnitActiveSec=1min" in timer
    promoter = (ROOT / "client/systemd/clientflow-stable-rollback-promote.service").read_text()
    assert "ConditionPathExists=" not in promoter  # A missing immutable unit must FAIL, not silently skip.
    assert "StateDirectory=planiq-rollback-outbox" in promoter
    target = (ROOT / "client/systemd/clientflow.target").read_text()
    assert "Requires=clientflow-platform-prepare.service clientflow-stable-rollback-promote.service" in target
    assert "After=clientflow-platform-prepare.service clientflow-stable-rollback-promote.service" in target
    updater_service = (ROOT / "client/systemd/clientflow-updater.service").read_text()
    assert "User=clientflow-updater" in updater_service
    assert "CapabilityBoundingSet=\n" in updater_service


def _fake_future_release(layout, *, release_id="clientflow-1.3.41-seq-1242"):
    target = layout.releases / release_id
    (target / "release/stable-systemd").mkdir(parents=True)
    for name in transaction._STABLE_ROLLBACK_UNITS:
        (target / "release/stable-systemd" / name).write_bytes(
            (ROOT / "client/stable-systemd" / name).read_bytes()
        )
    pyz = target / "release/updater/clientflow-updater.pyz"
    pyz.parent.mkdir(parents=True)
    pyz.write_bytes(b"#!/usr/bin/python3\nimmutable updater\n")
    pyz.chmod(0o555)
    (target / "release-manifest.json").write_text('{"release_id": "' + release_id + '"}')
    dispatcher=target/"client-runtime/libexec/managed-rollback-controller.py"
    dispatcher.parent.mkdir(parents=True)
    dispatcher.write_bytes((ROOT/"client/libexec/managed-rollback-controller.py").read_bytes())
    dispatcher.chmod(0o444)
    layout.active.parent.mkdir(parents=True, exist_ok=True)
    layout.active.unlink(missing_ok=True)
    layout.active.symlink_to("releases/" + release_id)
    return target


def test_new_release_host_promotion_is_stable_and_cannot_downgrade(tmp_path, monkeypatch):
    layout = transaction.Layout(tmp_path)
    _fake_future_release(layout)
    monkeypatch.setattr(transaction, "_validate_prepared_release_tree", lambda *args: None)
    result = transaction.promote_durable_rollback_host(layout=layout)
    assert result["status"] == "stable_rollback_reporter_ready"
    installed = layout.stable_updater_pyz
    assert installed.is_file()
    assert stat.S_IMODE(installed.stat().st_mode) == 0o555
    assert (layout.unit_root / transaction._STABLE_ROLLBACK_UNITS[0]).is_file()
    assert (layout.unit_root / transaction._STABLE_ROLLBACK_UNITS[1]).is_file()
    assert (layout.stable_updater_root / "rollback-promotion.json").is_file()
    assert result["updater_sha256"] == hashlib.sha256(installed.read_bytes()).hexdigest()
    dispatcher=layout.stable_updater_root/"managed-rollback-controller.py"
    dropin=layout.unit_root/"clientflow-update-controller.service.d/70-planiq-managed-rollback.conf"
    assert dispatcher.read_bytes()==(ROOT/"client/libexec/managed-rollback-controller.py").read_bytes()
    assert stat.S_IMODE(dispatcher.stat().st_mode)==0o555
    assert "ExecStart=/usr/bin/python3 -I /usr/lib/clientflow/updater/managed-rollback-controller.py" in dropin.read_text()

    # The current active release can roll back, but its stable outbox exporter
    # and verified updater remain installed independently of managed units.
    client_unit = layout.unit_root / "clientflow-status-agent.service"
    client_unit.write_text("[Service]\nExecStart=/bin/true\n")
    transaction._remove_managed_units(layout)
    assert not client_unit.exists()
    assert (layout.unit_root / transaction._STABLE_ROLLBACK_UNITS[0]).exists()
    assert installed.read_bytes().endswith(b"immutable updater\n")
    assert dispatcher.is_file() and dropin.is_file()
    newer = {"schema_version": 1, "release_sequence": 1243}
    (layout.stable_updater_root / "rollback-promotion.json").write_text(json.dumps(newer))
    outcome = transaction.promote_durable_rollback_host(layout=layout)
    assert outcome["status"] == "newer_stable_updater_preserved"
    assert installed.read_bytes().endswith(b"immutable updater\n")


def test_stable_host_promotion_fails_before_changes_on_missing_unit(tmp_path, monkeypatch):
    layout = transaction.Layout(tmp_path)
    target = _fake_future_release(layout)
    (target / "release/stable-systemd" / transaction._STABLE_ROLLBACK_UNITS[0]).unlink()
    monkeypatch.setattr(transaction, "_validate_prepared_release_tree", lambda *args: None)
    with pytest.raises(FileNotFoundError):
        transaction.promote_durable_rollback_host(layout=layout)
    assert not layout.stable_updater_pyz.exists()


@pytest.mark.skipif(os.geteuid() != 0, reason="root-owned outbox filesystem integration requires root")
def test_root_export_and_reboot_retries_and_ack(tmp_path):
    state_root = tmp_path / "release"
    state_root.mkdir(mode=0o700)
    state_file = state_root / "state.json"
    data = {"schema_version": 2, "history": [],
            "used_rollback_permits": {PERMIT: TARGET},
            "rollback_reports": {PERMIT: receipt()}}
    state_file.write_text(json.dumps(data))
    state_file.chmod(0o600)
    dest = tmp_path / "public-outbox"
    first = rollback_outbox.export_completed_rollbacks(
        state_path=state_file, outbox_root=dest, updater_gid=os.getgid(),
    )
    assert first == {"published": 1, "total": 1}
    second = rollback_outbox.export_completed_rollbacks(
        state_path=state_file, outbox_root=dest, updater_gid=os.getgid(),
    )
    assert second == {"published": 0, "total": 1}
    assert stat.S_IMODE(dest.stat().st_mode) == 0o750
    file = dest / (receipt()["event_id"] + ".json")
    assert stat.S_IMODE(file.stat().st_mode) == 0o640
    assert json.loads(file.read_text()) == receipt()
    private = tmp_path / "unprivileged-state"
    private.mkdir(mode=0o700)
    pending = RollbackReceiptQueue(private, outbox_root=dest)
    assert pending.pending() == [receipt()]
    pending.acknowledge(receipt())
    assert pending.pending() == []
    # Reboot/recreate an updater state store: receipt stays acknowledged.
    assert RollbackReceiptQueue(private, outbox_root=dest).pending() == []


def test_backend_reporting_uses_bound_dpop_path_and_never_acks_invalid_response():
    from clientflow_release.updater_transport import UpdaterTransport, UpdaterTransportError
    transport = UpdaterTransport.__new__(UpdaterTransport)
    observed = []
    transport._json_request = lambda **params: observed.append(params) or {"status": "succeeded", "replayed": True}
    response = transport.report_rollback_result("token", receipt())
    assert response["replayed"] is True
    assert observed[0]["path"] == "/api/clientflow-update/rollback-permits/" + PERMIT + "/events"
    assert observed[0]["payload"] == {
        "event_id": receipt()["event_id"], "outcome": "succeeded",
        "occurred_at": receipt()["occurred_at"],
    }
    transport._json_request = lambda **params: {"status": "issued"}
    with pytest.raises(UpdaterTransportError, match="eksakte rollback-resultat"):
        transport.report_rollback_result("token", receipt())


def test_root_export_dispatch_is_not_available_to_unprivileged_updater(monkeypatch, capsys):
    from clientflow_release import updater_entrypoint
    monkeypatch.setattr(updater_entrypoint.os if hasattr(updater_entrypoint, "os") else os, "geteuid", lambda: 1000)
    result = updater_entrypoint.main(["export-rollback-reports"])
    assert result == 1
    assert "outbox export" in capsys.readouterr().err


def _stable_system_fixture(tmp_path, *, seq=1255):
    layout = transaction.Layout(tmp_path)
    release_id = f"clientflow-1.4.5-seq-{seq}"
    release = layout.releases / release_id
    release.mkdir(parents=True)
    manifest = {"version":"1.4.5", "release_id":release_id, "release_sequence":seq,
                "runtime":{"python":"3.13.14"}}
    files = {
        "VERSION": b"1.4.5\n",
        "client-runtime/systemd/clientflow.target": b"[Unit]\n",
        "client-runtime/sysusers.d/clientflow.conf": b"fixture",
        "client-runtime/tmpfiles.d/clientflow.conf": b"fixture",
        "release/bin/clientflow-release-transaction": b"#!/opt/clientflow/active/runtime/bin/python\n",
        "release/updater/clientflow-updater.pyz": b"fixture",
        "release/lib/clientflow_release/transaction.py": b"fixture",
        "release/lib/clientflow_release_format/manifest.py": b"fixture",
        "runtime/bin/python": b"fixture-interpreter",
        "runtime/lib/fixture.py": b"fixture-runtime",
        "release-ready.json": json.dumps({"version":"1.4.5","release_id":release_id,
                                          "release_sequence":seq,"python":"3.13.14"}).encode(),
        "release-manifest.json": json.dumps(manifest).encode(),
    }
    for name, data in files.items():
        path = release / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        path.chmod(0o755 if name == "runtime/bin/python" else 0o644)
    transaction._make_immutable(release)
    layout.active.symlink_to("releases/" + release_id)
    state = transaction._initial_state()
    state.update(active_release_id=release_id, highest_release_sequence=seq)
    state["installed"][release_id] = {"version":"1.4.5","release_sequence":seq,
        "activated_at":"fixture","manifest_sha256":transaction._manifest_digest(manifest),
        "bundle_sha256":"a"*64,"prepared_runtime_sha256":transaction._prepared_runtime_digest(release)}
    transaction.save_state(layout,state)
    return layout, release_id, release, state


def test_stable_system_runtime_preparation_is_independent_and_idempotent(tmp_path):
    layout, rid, release, state = _stable_system_fixture(tmp_path)
    before = layout.state_file.read_bytes()
    result = transaction.prepare_stable_system_runtime(layout=layout)
    assert result == transaction.prepare_stable_system_runtime(layout=layout)
    stable = layout.stable_support_root / "system-runtime" / rid
    assert transaction._prepared_runtime_digest(stable) == state["installed"][rid]["prepared_runtime_sha256"]
    assert (stable/"runtime/bin/python").stat().st_ino != (release/"runtime/bin/python").stat().st_ino
    assert layout.state_file.read_bytes() == before
    assert transaction._read_active_release_id(layout) == rid
    assert not layout.unit_root.exists()
    assert not result["service_switch_authorized"] and not result["recovery_channel_authorized"]
    for command in result["review_only_exec_start"].values():
        assert command[0].startswith("/usr/lib/clientflow/system-runtime/")
        assert "/opt/clientflow/active" not in command[0]
        assert command[1:4] == ["-I","-B","-c"]


@pytest.mark.parametrize("change", ["runtime", "seal", "intent", "high_water", "symlink", "incomplete"])
def test_stable_system_runtime_refuses_untrusted_or_uncommitted_source(tmp_path, change):
    layout,rid,release,state = _stable_system_fixture(tmp_path)
    if change == "runtime":
        path = release/"runtime/lib/fixture.py"
        path.chmod(0o644)
        path.write_bytes(b"tampered")
        path.chmod(0o444)
    elif change == "seal":
        del state["installed"][rid]["prepared_runtime_sha256"]
        transaction.save_state(layout,state)
    elif change == "intent":
        state["activation_intent"] = {"release_id":rid}
        transaction.save_state(layout,state)
    elif change == "high_water":
        state["highest_release_sequence"] += 1
        transaction.save_state(layout,state)
    elif change == "symlink":
        layout.stable_support_root.parent.mkdir(parents=True)
        layout.stable_support_root.symlink_to(tmp_path/"foreign")
    else:
        pending = layout.stable_support_root/"system-runtime"/(".pending-"+rid)
        pending.mkdir(parents=True, mode=0o700)
        (pending/"foreign").write_bytes(b"preserve")
    with pytest.raises((transaction.TransactionError, OSError)):
        transaction.prepare_stable_system_runtime(layout=layout)
    assert not layout.unit_root.exists()
    if change == "incomplete":
        assert (pending/"foreign").read_bytes() == b"preserve"


def test_stable_system_runtime_resumes_sealed_pending_generation(tmp_path):
    layout,rid,release,state = _stable_system_fixture(tmp_path)
    result = transaction.prepare_stable_system_runtime(layout=layout)
    stable = layout.stable_support_root/"system-runtime"/rid
    pending = stable.parent/(".pending-"+rid)
    stable.rename(pending)
    assert transaction.prepare_stable_system_runtime(layout=layout) == result
    assert stable.is_dir() and not pending.exists()


def test_stable_system_configuration_is_one_atomic_shared_dropin(tmp_path):
    layout,rid,release,state = _stable_system_fixture(tmp_path)
    transaction.prepare_stable_system_runtime(layout=layout)
    args = dict(release_id=rid, expected_bundle_sha256="a"*64, expected_previous="none", layout=layout)
    result = transaction.configure_stable_system_runtime(**args)
    assert result == transaction.configure_stable_system_runtime(**args)
    path = transaction._stable_system_dropin_path(layout)
    assert path.parent.name == "clientflow-system-.service.d"
    assert path.read_bytes() == transaction._stable_system_dropin_bytes(rid)
    assert not result["services_started"] and not result["recovery_channel_authorized"]
    assert transaction._read_active_release_id(layout) == rid
    restore = transaction.configure_stable_system_runtime(**{**args,"expected_previous":rid},restore_legacy=True)
    assert restore["status"] == "legacy_system_runtime_restored"
    assert not path.exists()
    assert transaction.configure_stable_system_runtime(**{**args,"expected_previous":rid},restore_legacy=True) == restore


def test_stable_system_configuration_restores_exact_prior_on_reload_failure(tmp_path, monkeypatch):
    layout,rid,release,state = _stable_system_fixture(tmp_path)
    transaction.prepare_stable_system_runtime(layout=layout)
    observed = []
    def reload(layout_arg, selected):
        observed.append(selected)
        if selected == rid:
            raise transaction.TransactionError("fixture reload failed")
    monkeypatch.setattr(transaction,"_reload_stable_system_dropin",reload)
    with pytest.raises(transaction.TransactionError,match="fixture reload failed"):
        transaction.configure_stable_system_runtime(release_id=rid, expected_bundle_sha256="a"*64,
                                                    expected_previous="none",layout=layout)
    assert observed == [rid,None]
    assert not transaction._stable_system_dropin_path(layout).exists()
    assert transaction._read_active_release_id(layout) == rid


@pytest.mark.parametrize("blocker", ["journal","coordinator","rollback","foreign_dropin","wrong_hash","wrong_previous"])
def test_stable_system_configuration_denies_unsafe_switch(tmp_path, blocker):
    layout,rid,release,state = _stable_system_fixture(tmp_path)
    transaction.prepare_stable_system_runtime(layout=layout)
    args=dict(release_id=rid, expected_bundle_sha256="a"*64,expected_previous="none",layout=layout)
    if blocker=="journal":
        transaction.atomic_write_json(layout.path("/var/lib/clientflow/system-broker/command-journal.json"),
                                      {"fixture":{"state":"in_doubt"}})
    elif blocker=="coordinator":
        transaction.install_coordinator.claim(owner="update_os",operation_id=str(uuid.uuid4()),
                                               root=layout.path("/var/lib/clientflow/install-coordinator"))
    elif blocker=="rollback":
        transaction.atomic_write_json(layout.state_root/"managed-rollback-preparation.json",{})
    elif blocker=="foreign_dropin":
        transaction.atomic_write_bytes(transaction._stable_system_dropin_path(layout),b"[Service]\n# foreign\n",mode=0o644)
    elif blocker=="wrong_hash":
        args["expected_bundle_sha256"]="b"*64
    else:
        args["expected_previous"]="clientflow-1.4.4-seq-1254"
    with pytest.raises(transaction.TransactionError):
        transaction.configure_stable_system_runtime(**args)
    path=transaction._stable_system_dropin_path(layout)
    if blocker=="foreign_dropin":
        assert path.read_bytes()==b"[Service]\n# foreign\n"
    else:
        assert not path.exists()


@pytest.mark.parametrize("cut", [None, "runtime_retirement_intent_durable", "runtime_quarantine_durable",
    "runtime_retirement_detached", "runtime_quarantine_removed", "runtime_retirement_receipt_durable"])
def test_stable_system_retirement_preserves_original_and_selected_generation(tmp_path,cut):
    import shutil
    old_layout,old_id,old_release,old_state=_stable_system_fixture(tmp_path/"older",seq=1254)
    transaction.prepare_stable_system_runtime(layout=old_layout)
    layout,rid,release,state=_stable_system_fixture(tmp_path/"current",seq=1255)
    transaction.prepare_stable_system_runtime(layout=layout)
    transaction.configure_stable_system_runtime(release_id=rid,expected_bundle_sha256="a"*64,
                                                expected_previous="none",layout=layout)
    root=layout.stable_support_root/"system-runtime"
    shutil.copytree(old_layout.stable_support_root/"system-runtime"/old_id,root/old_id)
    shutil.copytree(old_release,layout.releases/old_id)
    state["installed"][old_id]=old_state["installed"][old_id]
    state["previous_release_id"]=old_id
    transaction.save_state(layout,state)
    before=layout.state_file.read_bytes()
    args=dict(release_id=old_id,selected_release_id=rid,expected_bundle_sha256="a"*64,
              selected_bundle_sha256="a"*64,acceptance_reference="fixture-acceptance",layout=layout)
    with pytest.raises(transaction.TransactionError,match="Selected System"):
        transaction.retire_redundant_stable_system_runtime(**{**args,"selected_bundle_sha256":"b"*64})
    def interrupted(label):
        if label==cut:
            raise InterruptedError(label)
    if cut is not None:
        with pytest.raises(InterruptedError):
            transaction.retire_redundant_stable_system_runtime(**args,checkpoint=interrupted)
    result=transaction.retire_redundant_stable_system_runtime(**args)
    assert result==transaction.retire_redundant_stable_system_runtime(**args)
    assert result["original_release_preserved"] is True
    assert result["physical_acceptance_independently_verified"] is False
    assert set(os.listdir(root))=={rid}
    assert (layout.releases/old_id/"runtime/bin/python").is_file()
    assert layout.state_file.read_bytes()==before
    assert transaction._read_stable_system_dropin(layout)[0]==rid
