"""Exact startup scope and the split root/peer protocol with isolated authority."""
from copy import deepcopy
from types import SimpleNamespace
import os

import pytest

from scripts import clientflow_closed_correction_startup as correction
from scripts.review_clientflow_1257_correction import compile_review
from service1.clientflow_closed_correction_transaction import expected_forward_receipt
from service1.clientflow_rotation_planning import fingerprint


def test_frozen_scope_matches_freshly_compiled_original():
    old, review, plan = correction.reviewed_scope()
    assert fingerprint(old) == correction.OLD
    assert review == compile_review()
    assert plan["proposed_registry_fingerprint"] == correction.NEW
    assert correction.CORRECTION_EXECUTION_ENABLED is True
    assert plan["control_revision"] == 6
    assert review["proposed_control"]["revision"] == 7
    rows, expected = correction.archive_subset(review, plan)
    assert len(rows) == len(expected) == 4


def test_predecessor_ordinary_and_successor_disabled(tmp_path, monkeypatch):
    old, review, _ = correction.reviewed_scope()
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        monkeypatch.setattr(correction, "load_registry", lambda: old)
        assert correction.entry_mode(tmp_path, fd, artifact_owner=os.geteuid()) is None
        monkeypatch.setattr(correction, "load_registry", lambda: review["registry_draft"])
        monkeypatch.setattr(correction, "CORRECTION_EXECUTION_ENABLED", False)
        monkeypatch.setenv(correction.PROOF_ENV, correction.NEW)
        with pytest.raises(RuntimeError, match="activation not reviewed"):
            correction.entry_mode(tmp_path, fd, artifact_owner=os.geteuid())
    finally:
        os.close(fd)


@pytest.mark.parametrize("commands,commit,raises", [
    ("normal", True, False), ("lost", False, False), ("bad_receipt", False, True),
    ("bad_commit", False, True), ("early_commit", False, True),
    ("double_rebind", False, True), ("restore", False, False),
])
def test_peer_protocol_commit_only_after_exact_receipt(monkeypatch, commands, commit, raises):
    _, review, plan = correction.reviewed_scope()
    receipt = expected_forward_receipt(review, plan)
    state = {"control": deepcopy(review["current_control"]), "commits": 0, "rollbacks": 0}
    def apply(conn, review_, plan_, supplied, *, now):
        assert supplied == receipt and review_ == review and plan_ == plan
        state["control"] = deepcopy(review["proposed_control"])
        return {"state": "rebound_in_transaction", "receipt_sha256": receipt["completion_receipt_sha256"],
                "revision": 7, "ordinary_distribution_authorized": False}
    monkeypatch.setattr(correction, "apply_peer_verified_control_revision", apply)
    tx = SimpleNamespace(is_active=True)
    def finish(key):
        state[key] += 1
        tx.is_active = False
    tx.commit = lambda: finish("commits")
    tx.rollback = lambda: finish("rollbacks")
    digest = receipt["completion_receipt_sha256"]
    requests = {
        "normal": [{"observe": True}, {"rebind": receipt}, {"observe": True}, {"commit": digest}],
        "lost": [{"rebind": receipt}, None],
        "bad_receipt": [{"rebind": {**receipt, "production_authorized": True}}],
        "bad_commit": [{"rebind": receipt}, {"commit": "0"*64}],
        "early_commit": [{"commit": digest}],
        "double_rebind": [{"rebind": receipt}, {"rebind": receipt}],
        "restore": [{"close": True}],
    }[commands]
    output = []
    def run():
        correction.serve_locked(None, tx, review, plan, restoring=commands == "restore",
            completed=False, observe=lambda: {"registry_fingerprint": correction.OLD
                if commands == "restore" else correction.NEW, "control": state["control"]},
            read=iter(requests).__next__, write=output.append)
    if raises:
        with pytest.raises(RuntimeError):
            run()
    else:
        run()
    assert state["commits"] == int(commit)
    assert state["rollbacks"] == int(not commit)
    assert output[0] == {"ready": True}
    if commit:
        assert output[-1] == {"committed": True}


def test_resume_requires_exact_durable_journal_or_forward_receipt(tmp_path):
    from service1.clientflow_rotation_journal import (
        create_intent, intent_document, receipt_name, _publish_record, JOURNAL_NAME,
    )
    _, review, plan = correction.reviewed_scope()
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        assert correction.durable_resume_state(fd, review, plan) == "new"
        intent = intent_document(plan, plan["rotation_snapshots"])
        create_intent(fd, intent)
        assert correction.durable_resume_state(fd, review, plan) == "pending"
        receipt = expected_forward_receipt(review, plan)
        receipt.pop("completion_receipt_sha256")
        receipt.pop("pending_intent_cleared")
        _publish_record(fd, receipt_name(plan), receipt)
        assert correction.durable_resume_state(fd, review, plan) == "pending"
        os.unlink(JOURNAL_NAME, dir_fd=fd)
        assert correction.durable_resume_state(fd, review, plan) == "completed"
        (tmp_path / receipt_name(plan)).write_text("{}")
        with pytest.raises((ValueError, RuntimeError)):
            correction.durable_resume_state(fd, review, plan)
    finally:
        os.close(fd)
