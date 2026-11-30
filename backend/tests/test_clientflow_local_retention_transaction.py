"""Synthetic real filesystem/lock proof; no physical client or live deletion."""
from copy import deepcopy
import uuid
import pytest

from test_clientflow_local_release_inventory_140 import setup, write, ACTIVE, PREVIOUS, OLDER
from clientflow_release import transaction as txn, install_coordinator
from clientflow_release.local_retention import retire_local_release


def fixture(tmp_path, monkeypatch):
    layout, state = setup(tmp_path)
    for rid, record in state["installed"].items():
        manifest = {"release_id": rid, "version": record["version"],
                    "release_sequence": record["release_sequence"],
                    "release_approval": {"reference": "fixture-only", "candidate_sha256": "b"*64},
                    "source": {"commit": "c"*40}}
        path = layout.releases / rid / "release-manifest.json"
        path.unlink()
        write(path, manifest, 0o444)
        record.update(manifest_sha256=txn._manifest_digest(manifest),
                      bundle_size=100, bundle_sha256="a"*64, source_commit="c"*40,
                      release_approval_reference="fixture-only", release_candidate_sha256="b"*64)
    write(layout.state_file, state)
    # Prepared runtime verification is exercised by existing transaction
    # tests; these minimal trees are not Ubuntu runtime packages.
    monkeypatch.setattr(txn, "_validate_prepared_release_tree", lambda *args: None)
    plan = {"schema_version": 1, "operation_id": str(uuid.uuid4()),
            "active_release_id": ACTIVE, "previous_release_id": PREVIOUS,
            "highest_release_sequence": state["highest_release_sequence"],
            "release_id": OLDER, "record": deepcopy(state["installed"][OLDER])}
    root = layout.path("/var/lib/clientflow/install-coordinator")
    install_coordinator.claim(owner="update_clientflow", operation_id=plan["operation_id"], root=root)
    return layout, state, plan


@pytest.mark.parametrize("interrupt", [None, "intent_durable", "rename_durable",
                                      "journal_detached", "quarantine_removed", "receipt_durable"])
def test_retention_restarts_at_every_durable_boundary(tmp_path, monkeypatch, interrupt):
    layout, before, plan = fixture(tmp_path, monkeypatch)
    def checkpoint(stage):
        if stage == interrupt:
            raise InterruptedError(stage)
    if interrupt:
        with pytest.raises(InterruptedError):
            retire_local_release(plan, layout=layout, verify_authority=lambda p: p == plan,
                                 checkpoint=checkpoint)
    if interrupt and interrupt != "receipt_durable":
        with pytest.raises(txn.TransactionError, match="retention"):
            txn.activate_release(ACTIVE, layout=layout, expected_release_approval_reference="fixture-only")
    result = retire_local_release(plan, layout=layout, verify_authority=lambda p: p == plan)
    assert result["status"] == "retired"
    after = txn.load_state(layout)
    assert after["active_release_id"] == ACTIVE and after["previous_release_id"] == PREVIOUS
    assert after["highest_release_sequence"] == before["highest_release_sequence"]
    assert after["installed"] == {k:v for k,v in before["installed"].items() if k != OLDER}
    assert set(p.name for p in layout.releases.iterdir()) == {ACTIVE, PREVIOUS}
    assert after["retention_intent"] is None
    assert after["retention_last_completed"] == result
    assert txn._read_active_release_id(layout) == ACTIVE
    assert retire_local_release(plan, layout=layout, verify_authority=lambda p: False) == result


@pytest.mark.parametrize("change", ["active", "previous", "authority", "stage", "receipt",
                                    "unknown", "symlink", "hardlink", "claim", "highwater"])
def test_retention_denies_unsafe_conditions_before_removal(tmp_path, monkeypatch, change):
    layout, state, plan = fixture(tmp_path, monkeypatch)
    if change in {"active", "previous"}:
        rid = ACTIVE if change == "active" else PREVIOUS
        plan.update(release_id=rid, record=state["installed"][rid])
    elif change == "stage":
        state["staged_release_id"] = OLDER
    elif change == "receipt":
        state["rollback_reports"] = {"unreviewed": {}}
    elif change == "unknown":
        (layout.releases / "unknown").mkdir()
    elif change == "symlink":
        (layout.releases / OLDER / "unexpected").symlink_to(layout.releases / ACTIVE)
    elif change == "hardlink":
        import os
        os.link(layout.releases / ACTIVE / "release-manifest.json",
                layout.releases / OLDER / "unexpected")
    elif change == "claim":
        install_coordinator.release(owner="update_clientflow", operation_id=plan["operation_id"],
                                    root=layout.path("/var/lib/clientflow/install-coordinator"))
    elif change == "highwater":
        plan["highest_release_sequence"] += 1
    write(layout.state_file, state)
    before = layout.state_file.read_bytes()
    with pytest.raises(txn.TransactionError):
        retire_local_release(plan, layout=layout, verify_authority=lambda p: change != "authority")
    assert layout.state_file.read_bytes() == before
    assert all((layout.releases / rid).is_dir() for rid in (ACTIVE, PREVIOUS, OLDER))


def test_interrupted_retirement_rejects_changed_plan_and_revoked_authority(tmp_path, monkeypatch):
    layout, _, plan = fixture(tmp_path, monkeypatch)
    def crash(stage):
        if stage == "rename_durable":
            raise InterruptedError()
    with pytest.raises(InterruptedError):
        retire_local_release(plan, layout=layout, verify_authority=lambda p: True, checkpoint=crash)
    before = layout.state_file.read_bytes()
    with pytest.raises(txn.TransactionError, match="authority"):
        retire_local_release(plan, layout=layout, verify_authority=lambda p: False)
    changed = deepcopy(plan)
    changed["record"]["bundle_sha256"] = "f"*64
    with pytest.raises(txn.TransactionError, match="intent"):
        retire_local_release(changed, layout=layout, verify_authority=lambda p: True)
    assert layout.state_file.read_bytes() == before
    assert (layout.releases / (".retire-" + plan["operation_id"])).is_dir()
