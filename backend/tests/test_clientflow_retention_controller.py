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
