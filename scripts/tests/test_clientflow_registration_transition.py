"""Rehearse the current pinned registration, with and without a prior promotion."""
from copy import deepcopy
from datetime import datetime, timezone
import os

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from scripts import clientflow_approved_direct as direct
from scripts import clientflow_chain_retirement_startup as retirement
from scripts import clientflow_fleet_successor_startup as fleet
from scripts import verify_clientflow_local_pair_archive as pair
from service1 import clientflow_closed_selection as closed
from service1 import clientflow_managed_rollout as managed
from service1.clientflow_closed_correction_transaction import (
    _control_row, apply_peer_verified_control_revision, expected_forward_receipt,
)
from service1.clientflow_distribution import GATES, matrix
from service1.clientflow_rotation_journal import create_intent, intent_document, JOURNAL_NAME
from service1.clientflow_rotation_planning import fingerprint


@pytest.fixture
def registration():
    old, review, plan = fleet.scopes()[-1]
    assert review["registry_draft"] == managed.load_registry()
    assert plan["proposed_registry_fingerprint"] in {closed.PROMOTED_REGISTRY, closed.SUCCESSOR_REGISTRY}
    assert len(set(GATES)) == 33 and "calendar_scheduled_sleep_wake_reboot" in GATES
    return old, review, plan


def test_registration_never_promotes_or_reuses_a_prior_pair(registration):
    old, review, plan = registration
    prior, proposed = review["current_control"], review["proposed_control"]
    assert proposed == dict(prior, revision=prior["revision"] + 1)
    assert not any(proposed[k] for k in ("fleet_open", "cutover_enabled", "fresh_install_open"))
    assert not any(v for k, v in review.items() if k.endswith("_authorized"))
    assert len(plan["after"]) == len(plan["before"]) == 3
    assert retirement.reviewed_scopes(plan)
    binding = plan["proposed_registry_fingerprint"]
    rows, _, approved = direct.scope()
    registered = matrix()
    assert set(approved["sources"]) == set(registered.sources)
    assert [row["snapshot"] for row in rows] == [*registered.sources.values(), registered.target]
    local = pair.scope(plan["incoming"])
    assert local["local_targets"] == [plan["outgoing"]]
    if binding == closed.PROMOTED_REGISTRY:
        assert fleet.promotion_for(review) == closed.selection()
        assert len(approved["sources"]) == 22
        with pytest.raises(ValueError):
            pair.scope("clientflow-1.4.24-seq-1274")
        return
    assert fleet.promotion_for(review) is None
    assert len(approved["sources"]) == 23 and registered.target["target_release_sequence"] == 1274
    assert (old["active"]["revision"], prior["revision"], proposed["revision"]) == (23, 24, 25)
    assert local["previous_id"] == proposed["stable_release_id"] == "clientflow-1.4.23-seq-1273"
    assert local["local_targets"] == ["clientflow-1.4.22-seq-1272"]
    assert managed.load_catalog() == review["catalog_unchanged"]
    components = pair.recovery_component_expectations(
        local, read_git=lambda commit, path: (pair.ROOT / path).read_bytes())
    assert len(components) == 2
    with pytest.raises(ValueError):
        pair.recovery_component_expectations(local, read_git=lambda commit, path: commit.encode())


def test_prior_selection_is_not_a_blanket_rotation_permission(registration, monkeypatch):
    old, review, plan = registration
    catalog = managed.load_catalog()
    selected = closed.selection()
    registry = review["registry_draft"]
    if plan["proposed_registry_fingerprint"] == closed.PROMOTED_REGISTRY:
        with pytest.raises(ValueError):
            closed.predecessor_promotion(registry, catalog, selected)
        return
    for replacement in (None, {}, *(dict(selected, **{k: "0"*64}) for k in selected)):
        monkeypatch.setattr(closed, "selection", lambda: replacement)
        with pytest.raises(ValueError):
            fleet.promotion_for(review)
    for altered in (dict(catalog, default_install_version="1.4.24"), dict(catalog, releases=[])):
        with pytest.raises(ValueError):
            closed.predecessor_promotion(registry, altered, selected)
    with pytest.raises(ValueError):
        closed.predecessor_promotion(old, catalog, selected)
    # Isolated receipt fixture, pinned to its own test authorization only.
    prior = review["current_control"]
    approval = dict(review_sha256=selected["review_sha256"], proposal_sha256=selected["proposal_sha256"],
                    control=prior)
    decision = dict(selected, authorization_sha256=fingerprint(approval))
    monkeypatch.setattr(closed, "selection", lambda: decision)
    monkeypatch.setattr(closed, "PROMOTED_SELECTION", fingerprint(decision))
    proof = closed.receipt(decision, old, catalog, prior)
    events = {closed.AUTHORIZATION: approval, closed.COMPLETION: proof}

    def observe(session, policy, action, label):
        assert policy.target["target_release_sequence"] == 1273 and policy.revision == 23
        assert label == selected["review_sha256"]
        return events[action]

    monkeypatch.setattr(closed, "event", observe)
    closed.require_predecessor_receipt(None, registry, catalog)
    for key in events:
        original = events[key]
        for wrong in (None, dict(original, control=review["proposed_control"]),
                      dict(original, deployment_authorized=True)):
            events[key] = wrong
            with pytest.raises(ValueError):
                closed.require_predecessor_receipt(None, registry, catalog)
        events[key] = original


def test_exact_pending_journal_can_resume_or_restore_only_its_own_plan(registration, tmp_path):
    old, review, plan = registration
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        assert fleet.resume_state(fd, review, plan) == "new"
        create_intent(fd, intent_document(plan, plan["rotation_snapshots"]))
        assert fleet.resume_state(fd, review, plan) == "pending"
        for index, registry in enumerate((review["registry_draft"], old)):
            assert fleet.selected_scope(fd, binding=fingerprint(registry),
                                        artifact_owner=os.geteuid()) == (fleet.MODES[index], old, review, plan)
        (tmp_path / JOURNAL_NAME).write_text("{}")
        with pytest.raises(ValueError):
            fleet.resume_state(fd, review, plan)
    finally:
        os.close(fd)


def test_current_review_cas_disconnect_replay_and_wrong_receipt(registration):
    url = make_url(os.environ.get("DATABASE_URL", "sqlite://"))
    if (url.get_backend_name() != "postgresql" or url.host not in ("localhost", "127.0.0.1")
            or url.database != "planiq_ci" or url.query or os.environ.get("ENVIRONMENT") != "development"):
        pytest.skip("Disposable local planiq_ci only")
    _, review, plan = registration
    receipt = expected_forward_receipt(review, plan)
    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            with conn.begin():
                conn.execute(text("""CREATE TEMP TABLE clientflow_release_control (
                    id integer primary key, stable_release_id text not null,
                    stable_bundle_sha256 text not null, revision integer not null,
                    cutover_enabled boolean not null, fleet_open boolean not null,
                    fresh_install_open boolean not null, updated_at timestamptz not null,
                    updated_by_user_id integer) ON COMMIT PRESERVE ROWS"""))
                conn.execute(text("""INSERT INTO pg_temp.clientflow_release_control VALUES
                    (1, :stable_release_id, :stable_bundle_sha256, :revision,
                     false, false, false, now(), NULL)"""), review["current_control"])
            for state in ("disconnect", "commit", "replay"):
                with conn.begin() as tx:
                    wrong = deepcopy(receipt)
                    wrong["stable_control"]["revision"] += 1
                    with pytest.raises(ValueError):
                        apply_peer_verified_control_revision(conn, review, plan, wrong, now=datetime.now(timezone.utc))
                    result = apply_peer_verified_control_revision(conn, review, plan, receipt,
                                                                  now=datetime.now(timezone.utc))
                    assert result["state"] == ("already_rebound" if state == "replay" else "rebound_in_transaction")
                    assert not result["ordinary_distribution_authorized"]
                    assert _control_row(conn) == review["proposed_control"]
                    if state == "disconnect":
                        tx.rollback()
                with conn.begin():
                    expected = review["current_control" if state == "disconnect" else "proposed_control"]
                    assert _control_row(conn) == expected
    finally:
        engine.dispose()
