"""Client orchestration recovery tests using the real local transaction."""
from copy import deepcopy
from types import SimpleNamespace
import os

import pytest

from test_clientflow_local_retention_transaction import fixture, ACTIVE, PREVIOUS, OLDER
from clientflow_release import retention_controller as rc, install_coordinator, transaction as txn
from clientflow_release.local_retention import _digest, _inventory
from clientflow_release.updater_transport import UpdaterHTTPError


class Central:
    def __init__(self, config, context):
        self.config = config
        self.context = context
        self.reservation = None
        self.grant = None
        self.closed = None
        self.abandoned = None
        self.revoked = False
        self.reserves = self.executes = self.reconciles = 0

    def issue_access_token(self):
        if self.revoked:
            raise UpdaterHTTPError(401, "revoked")
        return "fixture-token"

    def reserve_local_retention(self, token, *, operation_id, inventory, expected_inventory_sha256, recover_only=False):
        self.reserves += 1
        assert expected_inventory_sha256 == _digest(inventory)
        after = deepcopy(inventory)
        after["records"] = [row for row in after["records"] if row["target_release_id"] != OLDER]
        doc = {"operation_id": operation_id, "client_id": self.config.client_id,
            "credential_id": self.config.credential_id, "before": inventory,
            "before_sha256": _digest(inventory), "expected_after": after, "after_sha256": _digest(after),
            "retire_release_ids": [OLDER], "archive_reference_sha256": "a"*64,
            "runtime_reference_sha256": "b"*64, "registry_sha256": "c"*64, "deletion_authorized": False}
        value = {"reservation": doc, "reservation_sha256": _digest(doc),
                 "state": "reserved", "deletion_authorized": False}
        assert self.reservation is None or self.reservation == value
        self.reservation = value
        return {**deepcopy(value), "state": "abandoned"} if self.abandoned else deepcopy(value)

    def local_retention_status(self, token, **args):
        assert args["reservation_sha256"] == self.reservation["reservation_sha256"]
        return {**deepcopy(self.reservation), "state": "abandoned" if self.abandoned else "reconciled" if self.closed else
                "execution_fenced" if self.grant else "reserved",
                "fence": deepcopy(self.grant["fence"]) if self.grant else None,
                "closure": deepcopy(self.abandoned or self.closed)}

    def authorize_local_retention(self, token, *, operation_id, reservation_sha256, local_report, reservation_credential_id=None):
        self.executes += 1
        proof = {"schema_version": 2, "operation_id": operation_id, "registry_sha256": "c"*64,
                 "archive_reference_sha256": "a"*64, "runtime_reference_sha256": "b"*64,
                 "local": {row["release_id"]: row for row in local_report["verified"]}}
        fence = {"operation_id": operation_id, "reservation_sha256": reservation_sha256,
                 "integrity": proof, "integrity_sha256": _digest(proof), "deletion_authorized": False}
        response = {"mode": "local_retention_execution_grant", "client_id": self.config.client_id,
                "credential_id": self.config.credential_id, "operation_id": operation_id,
                "reservation_sha256": reservation_sha256, "fence": fence,
                "live_archive_availability_verified": True, "deletion_authorized": True}
        assert self.grant is None or response == self.grant
        self.grant = response
        return deepcopy(response)

    def reconcile_local_retention(self, token, *, operation_id, reservation_sha256, inventory, local_receipt):
        self.reconciles += 1
        assert inventory == self.reservation["reservation"]["expected_after"]
        closure = {"operation_id": operation_id, "reservation_sha256": reservation_sha256,
                   "after_sha256": _digest(inventory), "local_receipt_sha256": _digest(local_receipt)}
        assert self.closed is None or self.closed == closure
        self.closed = closure
        return {"state": "reconciled", "closure": deepcopy(closure), "deletion_authorized": False}


def setup(tmp_path, monkeypatch):
    layout, state, plan = fixture(tmp_path, monkeypatch)
    root = rc._coord_root(layout)
    install_coordinator.release(owner="update_clientflow", operation_id=plan["operation_id"], root=root)
    inventory = _inventory(state, layout, owner=os.geteuid())
    config = SimpleNamespace(client_id=3, credential_id="fixture")
    context = {"inventory": inventory, "plan": plan, "journal_sha256": _digest(state),
        "execution_enabled": True, "archive": {"reference_sha256": "a"*64,
            "runtime_reference": {"reference_sha256": "b"*64}}}
    monkeypatch.setattr(rc, "run_retention_preflight", lambda *args, **kwargs: {"operation_context": deepcopy(context)})
    def local_proof(plan, archive, reservation, *, layout, owner, state):
        assert plan["release_id"] == OLDER
        assert state["installed"][OLDER] == plan["record"]
        return {"operation_id": plan["operation_id"], "archive_reference_sha256": "a"*64,
                "runtime_reference_sha256": "b"*64,
                "verified": [{"release_id": rid, "journal_record_sha256": _digest(state["installed"][rid])}
                             for rid in (ACTIVE, PREVIOUS, OLDER)]}
    monkeypatch.setattr(rc, "_reserved_evidence_locked", local_proof)
    return layout, state, config, Central(config, context)


@pytest.mark.parametrize("interrupt", [None, "operation_durable", "claim_durable",
    "reservation_response", "reservation_durable", "report_durable", "grant_response",
    "grant_durable", "intent_durable", "rename_durable", "journal_detached",
    "quarantine_removed", "receipt_durable", "local_receipt_durable", "closure_response", "closure_durable"])
def test_restart_complete_retention_protocol(tmp_path, monkeypatch, interrupt):
    layout, before, config, central = setup(tmp_path, monkeypatch)
    def checkpoint(stage):
        if stage == interrupt:
            raise InterruptedError(stage)
    if interrupt:
        with pytest.raises(InterruptedError):
            rc.run_once(central, config, layout=layout, start=True, checkpoint=checkpoint)
        assert rc.has_pending(layout)
    result = rc.run_once(central, config, layout=layout, start=not bool(interrupt))
    assert result["status"] == "retention_completed"
    assert central.closed is not None
    assert not rc.has_pending(layout)
    assert install_coordinator.snapshot(root=rc._coord_root(layout)) is None
    state = txn.load_state(layout)
    assert state["installed"] == {rid: before["installed"][rid] for rid in (ACTIVE, PREVIOUS)}
    assert state["highest_release_sequence"] == before["highest_release_sequence"]
    assert state["active_release_id"] == ACTIVE and state["previous_release_id"] == PREVIOUS
    assert set(p.name for p in layout.releases.iterdir()) == {ACTIVE, PREVIOUS}
    assert rc.run_once(central, config, layout=layout) is None


@pytest.mark.parametrize("boundary", ["grant_durable", "rename_durable", "receipt_durable"])
def test_revocation_never_unlocks_or_mutates_on_resume(tmp_path, monkeypatch, boundary):
    layout, _, config, central = setup(tmp_path, monkeypatch)
    def checkpoint(stage):
        if stage == boundary:
            raise InterruptedError(stage)
    with pytest.raises(InterruptedError):
        rc.run_once(central, config, layout=layout, start=True, checkpoint=checkpoint)
    before = layout.state_file.read_bytes()
    dirs = set(p.name for p in layout.releases.iterdir())
    central.revoked = True
    with pytest.raises(UpdaterHTTPError):
        rc.run_once(central, config, layout=layout)
    assert layout.state_file.read_bytes() == before
    assert set(p.name for p in layout.releases.iterdir()) == dirs
    assert rc.has_pending(layout) and install_coordinator.snapshot(root=rc._coord_root(layout)) is not None


def test_disabled_and_changed_final_proof_never_remove_candidate(tmp_path, monkeypatch):
    layout, _, config, central = setup(tmp_path, monkeypatch)
    context = deepcopy(central.context)
    context["execution_enabled"] = False
    monkeypatch.setattr(rc, "run_retention_preflight", lambda *a, **k: {"operation_context": context})
    assert rc.run_once(central, config, layout=layout, start=True)["status"] == "retention_disabled"
    assert not rc.has_pending(layout) and central.reserves == 0
    context["execution_enabled"] = True
    original = rc._reserved_evidence_locked
    def changed(*args, **kwargs):
        report = original(*args, **kwargs)
        if kwargs["state"].get("retention_intent"):
            report["changed"] = True
        return report
    monkeypatch.setattr(rc, "_reserved_evidence_locked", changed)
    with pytest.raises(txn.TransactionError, match="final integrity"):
        rc.run_once(central, config, layout=layout, start=True)
    assert (layout.releases / OLDER).is_dir() and central.closed is None
    assert rc.has_pending(layout)



@pytest.mark.parametrize("boundary", ["reservation_response", "reservation_durable", "report_durable"])
@pytest.mark.parametrize("interrupt_finish", [False, True])
def test_unissued_abandonment_preserves_entire_release_inventory(tmp_path, monkeypatch, boundary, interrupt_finish):
    layout, before, config, central = setup(tmp_path, monkeypatch)

    def interrupted(stage):
        if stage == boundary:
            raise InterruptedError(stage)

    with pytest.raises(InterruptedError):
        rc.run_once(central, config, layout=layout, start=True, checkpoint=interrupted)
    doc = central.reservation["reservation"]
    central.abandoned = {"operation_id": doc["operation_id"],
        "reservation_sha256": central.reservation["reservation_sha256"],
        "before_sha256": doc["before_sha256"], "actor_user_id": 1}
    if interrupt_finish:
        def finish_interrupted(stage):
            if stage == "abandonment_durable":
                raise InterruptedError(stage)
        with pytest.raises(InterruptedError):
            rc.run_once(central, config, layout=layout, checkpoint=finish_interrupted)
        assert rc.has_pending(layout)
    result = rc.run_once(central, config, layout=layout)
    assert result["status"] == "retention_abandoned"
    assert central.executes == central.reconciles == 0
    assert txn.load_state(layout) == before
    assert set(p.name for p in layout.releases.iterdir()) == {ACTIVE, PREVIOUS, OLDER}
    assert not rc.has_pending(layout)
    assert install_coordinator.snapshot(root=rc._coord_root(layout)) is None


def test_abandonment_cannot_override_a_durable_grant(tmp_path, monkeypatch):
    layout, before, config, central = setup(tmp_path, monkeypatch)

    def interrupted(stage):
        if stage == "grant_durable":
            raise InterruptedError(stage)

    with pytest.raises(InterruptedError):
        rc.run_once(central, config, layout=layout, start=True, checkpoint=interrupted)
    doc = central.reservation["reservation"]
    central.abandoned = {"operation_id": doc["operation_id"],
        "reservation_sha256": central.reservation["reservation_sha256"],
        "before_sha256": doc["before_sha256"], "actor_user_id": 1}
    with pytest.raises(txn.TransactionError):
        rc.run_once(central, config, layout=layout)
    assert txn.load_state(layout) == before
    assert rc.has_pending(layout)
    assert install_coordinator.snapshot(root=rc._coord_root(layout)) is not None



@pytest.mark.parametrize("boundary", ["grant_durable", "rename_durable", "local_receipt_durable"])
def test_bound_replacement_credential_resumes_original_journal(tmp_path, monkeypatch, boundary):
    layout, before, config, central = setup(tmp_path, monkeypatch)

    def interrupted(stage):
        if stage == boundary:
            raise InterruptedError(stage)

    with pytest.raises(InterruptedError):
        rc.run_once(central, config, layout=layout, start=True, checkpoint=interrupted)
    # This fake server represents the separately tested server-side binding:
    # returned original reservation/grant remains immutable.
    new_config = SimpleNamespace(client_id=config.client_id, credential_id="replacement")
    result = rc.run_once(central, new_config, layout=layout)
    assert result["status"] == "retention_completed"
    assert central.closed is not None and not rc.has_pending(layout)
    assert txn.load_state(layout)["installed"] == {rid: before["installed"][rid] for rid in (ACTIVE, PREVIOUS)}



@pytest.mark.parametrize("interrupt", [None, "receipt_durable", "binding_verified", "key_published", "credential_published"])
@pytest.mark.parametrize("remote_receipt", [False, True])
def test_recovery_key_install_resumes_without_replacing_retention_journal(tmp_path, monkeypatch, interrupt, remote_receipt):
    from pathlib import Path
    from uuid import uuid4
    from clientflow_release import retention_credential_recovery as recovery
    from clientflow_release.filesystem import atomic_write_json
    from clientflow_release.update_auth import generate_update_key, UPDATE_TOKEN_AUDIENCE
    from clientflow_release.updater_config import UpdaterConfig
    layout, before, config, central = setup(tmp_path, monkeypatch)
    config.credential_id = str(uuid4())
    def stop_reservation(stage):
        if stage == "reservation_durable":
            raise InterruptedError(stage)
    with pytest.raises(InterruptedError):
        rc.run_once(central, config, layout=layout, start=True, checkpoint=stop_reservation)
    root = layout.path("/etc/clientflow/update")
    root.mkdir(parents=True, mode=0o700)
    _, old_key_id, _, _ = generate_update_key(root / "private-key.pem")
    baseline = {"schema_version": 1, "backend_url": "https://display.example.invalid",
        "client_id": config.client_id, "credential_id": config.credential_id, "key_id": old_key_id,
        "algorithm": "Ed25519", "token_audience": UPDATE_TOKEN_AUDIENCE,
        "access_token_issuer": "planiq-clientflow-update", "access_token_audience": "urn:planiq:clientflow-update:resource"}
    atomic_write_json(root / "credential.json", baseline)
    old_journal = rc.journal_path(layout).read_bytes()
    remote_request={"action":"retention_recovery_prepare","client_id":config.client_id,
                    "operation_id":central.reservation["reservation"]["operation_id"],
                    "reservation_sha256":central.reservation["reservation_sha256"]}
    with pytest.raises(txn.TransactionError):
        recovery.remote({**remote_request,"reservation_sha256":"f"*64},layout=layout)
    prepared = recovery.remote(remote_request,layout=layout)
    assert prepared["key_id"] != old_key_id and prepared["credential_installed"] is False
    assert recovery.prepare(layout=layout) == prepared
    assert rc.journal_path(layout).read_bytes() == old_journal
    replacement = str(uuid4())
    calls = []
    code = "cfup_" + "a"*43
    doc = central.reservation["reservation"]
    central.abandoned = {"operation_id": doc["operation_id"], "reservation_sha256": central.reservation["reservation_sha256"],
        "before_sha256": doc["before_sha256"], "actor_user_id": 1}
    class Transport:
        def __init__(self, value):
            self.config = value
        def recover_retention_credential_receipt(self, operation_id, public_key_pem):
            assert operation_id == prepared["operation_id"] and remote_receipt
            return self.provision_retention_credential(code, public_key_pem)
        def provision_retention_credential(self, supplied_code, public_key_pem):
            assert supplied_code == code and "BEGIN PUBLIC KEY" in public_key_pem
            calls.append(self.config.key_id)
            return {"id": replacement, "client_id": config.client_id,
                "key_id": prepared["key_id"], "revoked_at": None,
                "rotated_from_credential_id": config.credential_id,
                **{k: baseline[k] for k in ("algorithm", "token_audience",
                    "access_token_issuer", "access_token_audience")}}
        def issue_access_token(self):
            assert self.config.credential_id == replacement
            return "fixture-recovery"
        def local_retention_status(self, token, **args):
            return central.local_retention_status(token, **args)
    def checkpoint(stage):
        if stage == interrupt:
            raise InterruptedError(stage)
    def provide_code():
        assert not remote_receipt
        return code
    if interrupt:
        with pytest.raises(InterruptedError):
            recovery.install(layout=layout, code_provider=provide_code, transport_factory=Transport,
                             checkpoint=checkpoint,recover_receipt=remote_receipt)
    if remote_receipt:
        result=recovery.remote({**remote_request,"action":"retention_recovery_install",
            "key_id":prepared["key_id"],"receipt_only":True},layout=layout,transport_factory=Transport)
    else:
        result = recovery.install(layout=layout, code_provider=provide_code, transport_factory=Transport)
    assert result["credential_id"] == replacement and result["retention_completed"] is False
    assert calls == [prepared["key_id"]]
    installed = UpdaterConfig.from_paths(credential_file=root / "credential.json", private_key=root / "private-key.pem",
        state_root=layout.path("/var/lib/clientflow/updater"))
    assert installed.credential_id == replacement and installed.key_id == prepared["key_id"]
    assert rc.journal_path(layout).read_bytes() == old_journal
    assert txn.load_state(layout) == before
    assert install_coordinator.snapshot(root=rc._coord_root(layout)) == rc._binding(central.context["plan"])
    assert not (root / "retention-recovery/update/private-key.pem").exists()
    assert recovery.prepare(layout=layout)["credential_installed"] is True

@pytest.mark.parametrize("condition", ["source", "pending", "quarantine"])
def test_runtime_dependency_blocks_admission_before_reservation(tmp_path, monkeypatch, condition):
    layout, _, config, central = setup(tmp_path, monkeypatch)
    original_preflight = rc.run_retention_preflight

    def changed_after_preflight(*args, **kwargs):
        result = original_preflight(*args, **kwargs)
        root = layout.stable_support_root / "system-runtime"
        root.mkdir(parents=True)
        name = OLDER if condition == "source" else (
            ".pending-" if condition == "pending" else ".retire-") + OLDER
        (root / name).mkdir(mode=0o555)
        return result

    monkeypatch.setattr(rc, "run_retention_preflight", changed_after_preflight)
    before = layout.state_file.read_bytes()
    with pytest.raises(txn.TransactionError, match="System runtime"):
        rc.run_once(central, config, layout=layout, start=True)
    assert layout.state_file.read_bytes() == before
    assert (layout.releases / OLDER).is_dir()
    assert not rc.has_pending(layout)
    assert install_coordinator.snapshot(root=rc._coord_root(layout)) is None
    assert central.reserves == central.executes == central.reconciles == 0
