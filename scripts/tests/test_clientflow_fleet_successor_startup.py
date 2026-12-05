"""Exact source-reviewed chain and startup selection; no live host mutation."""
from copy import deepcopy
import os

import pytest

from scripts import clientflow_fleet_successor_startup as fleet
from scripts import clientflow_closed_correction_startup as legacy
from scripts import clientflow_rotation_startup as startup
from service1.clientflow_fleet_review_chain import (
    base_registry, reviewed_chain, reference_for, approval_dispatch_for,
)
from service1.clientflow_managed_release_registry import load_registry
from service1.clientflow_rotation_journal import (
    create_intent, intent_document, JOURNAL_NAME, _publish_record, receipt_name,
)
from service1.clientflow_closed_correction_transaction import expected_forward_receipt
from service1.clientflow_rotation_planning import fingerprint


def test_chain_is_exact_and_preserves_historical_receipt():
    old, historical, prior_plan = legacy.reviewed_scope()
    assert fingerprint(base_registry()) == legacy.NEW
    assert historical["registry_draft"] == base_registry()
    entries = reviewed_chain()
    assert len(entries) >= 1
    assert load_registry() == entries[-1]["review"]["registry_draft"]
    entry = entries[0]
    review = entry["review"]
    assert entry["predecessor"] == historical["registry_draft"]
    assert prior_plan["proposed_registry_fingerprint"] == review["old_registry_fingerprint"]
    assert review["incoming"]["target_release_sequence"] == 1258
    assert reference_for(review["registry_draft"]) == entry["reference"]
    assert approval_dispatch_for(review["registry_draft"]["releases"][-1]) == entry["approval_workflow_sha"]
    changed = deepcopy(review["registry_draft"])
    changed["releases"][-1]["snapshot"]["bundle_sha256"] = "0"*64
    with pytest.raises(ValueError):
        reference_for(changed)
    # Returned objects cannot alter the internally pinned chain.
    entry["review"]["incoming"]["bundle_sha256"] = "0"*64
    assert reviewed_chain()[0]["review"]["incoming"]["bundle_sha256"] != "0"*64


def test_old_binding_no_pending_does_not_enable_fleet_startup(tmp_path):
    old, review, plan = fleet.scopes()[0]
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        assert fleet.selected_scope(fd, binding=fingerprint(old),
                                    artifact_owner=os.geteuid()) is None
        result = fleet.selected_scope(fd, binding=review["draft_registry_fingerprint"],
                                      artifact_owner=os.geteuid())
        assert result == (fleet.MODES[0], old, review, plan)
        assert fleet.resume_state(fd, review, plan) == "new"
        create_intent(fd, intent_document(plan, plan["rotation_snapshots"]))
        assert fleet.selected_scope(fd, binding=fingerprint(old),
                                    artifact_owner=os.geteuid())[0] == fleet.MODES[1]
        assert fleet.resume_state(fd, review, plan) == "pending"
        (tmp_path / JOURNAL_NAME).write_text("{}")
        with pytest.raises(ValueError):
            fleet.selected_scope(fd, binding=review["draft_registry_fingerprint"],
                                 artifact_owner=os.geteuid())
    finally:
        os.close(fd)


def test_forward_completion_cannot_clear_old_binding(tmp_path):
    old, review, plan = fleet.scopes()[0]
    receipt = expected_forward_receipt(review, plan)
    receipt.pop("completion_receipt_sha256")
    receipt.pop("pending_intent_cleared")
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        _publish_record(fd, receipt_name(plan), receipt)
        assert fleet.resume_state(fd, review, plan) == "completed"
        with pytest.raises(RuntimeError, match="Completion receipt"):
            fleet.selected_scope(fd, binding=fingerprint(old), artifact_owner=os.geteuid())
    finally:
        os.close(fd)


def test_predecessor_requires_exact_historical_receipt(tmp_path):
    _, review, plan = fleet.scopes()[0]
    _, previous, prior = legacy.reviewed_scope()
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with pytest.raises((RuntimeError, FileNotFoundError)):
            fleet.verify_predecessors(fd, plan)
    finally:
        os.close(fd)
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        receipt = expected_forward_receipt(previous, prior)
        receipt.pop("completion_receipt_sha256")
        receipt.pop("pending_intent_cleared")
        _publish_record(fd, receipt_name(prior), receipt)
        fleet.verify_predecessors(fd, plan)
    finally:
        os.close(fd)


def test_entrypoint_proof_is_not_inherited_and_follows_real_execution():
    start = (startup.ROOT / "backend/scripts/start_single_node.sh").read_text()
    assert start.index("unset DISPLAY_RUNTIME_FLEET_SUCCESSOR_PROOF") < start.index(
        'fleet_status="$(python /opt/display/scripts/clientflow_rotation_startup.py --execute 9)"')
    assert start.index("DISPLAY_RUNTIME_FENCE=PENDING_FLEET_SUCCESSOR") < start.index(
        'export DISPLAY_RUNTIME_FLEET_SUCCESSOR_PROOF="${BASH_REMATCH[1]}"')
    assert 'DISPLAY_RUNTIME_FENCE=FLEET_SUCCESSOR_PROOF_MISSING' in start
