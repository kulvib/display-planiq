"""Selected local order and issuer boundaries, no live release authorization."""
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

import pytest

from clientflow_release_format.rollback_permit import reason_hash
from service1 import clientflow_selected_rollback as selected
from service1 import clientflow_managed_rollback_preparation as prep
from service1 import clientflow_managed_rollback_authority as authority
from service1 import clientflow_rollback_inventory as inventory
from service1.clientflow_managed_release_registry import load_registry, release_record


def pair():
    registry = load_registry()
    source = release_record(registry, registry["active"]["target_release_id"])
    target = next(r for r in registry["releases"] if r["snapshot"]["target_release_sequence"] == 1250)
    return registry, source, target


def test_default_closed_and_reviewed_exact_pair(monkeypatch):
    registry, source, target = pair()
    args = dict(source_id=source["snapshot"]["target_release_id"],
                target_id=target["snapshot"]["target_release_id"], ubuntu_version="26.04")
    assert selected.enabled() is False
    with pytest.raises(prep.PreparationDenied, match="not reviewed"):
        selected.select_pair(registry, **args)
    monkeypatch.setattr(selected.pair_policy, "REVIEWED_LOCAL_PAIRS",
        frozenset({(source["snapshot"]["bundle_sha256"], target["snapshot"]["bundle_sha256"])}))
    actual_source, actual_target, reference = selected.select_pair(registry, **args)
    assert actual_source == source and actual_target == target
    assert reference[args["target_id"]]["snapshot"] == target["snapshot"]
    for delta in ({"ubuntu_version":"unsupported"}, {"target_id":args["source_id"]},
                  {"target_id":"clientflow-1.4.3-seq-1253"}):
        with pytest.raises(prep.PreparationDenied, match="compatibility"):
            selected.select_pair(registry, **{**args, **delta})


def test_server_preference_cannot_be_overridden_by_local_order(monkeypatch):
    registry, _, target = pair()
    selected.require_local_source(registry, target)
    retained = release_record(registry, registry["active"]["source_release_id"])
    for status in ("verified", "unverified"):
        monkeypatch.setattr(inventory, "_server_status", lambda row: status)
        with pytest.raises(prep.PreparationDenied, match="Server"):
            selected.require_local_source(registry, retained)
    monkeypatch.setattr(inventory, "_server_status", lambda row: "absent")
    selected.require_local_source(registry, retained)


def test_one_confirmation_is_exact_expiring_and_nontransferable():
    doc = {"schema_version":2, "installation_source":"local", "actor_user_id":7,
        "reason":"Approved selected rollback", "reason_sha256":reason_hash("Approved selected rollback"),
        "authorization_at":100, "authorization_expires_at":100+authority.APPROVAL_TTL}
    args = dict(actor_user_id=7, reason=doc["reason"], now=100)
    selected.verify_authorization(doc, **args)
    for delta in ({"actor_user_id":8}, {"reason":"Different reason"},
                  {"now":99}, {"now":doc["authorization_expires_at"]}):
        with pytest.raises(prep.PreparationDenied, match="authorization"):
            selected.verify_authorization(doc, **{**args, **delta})
    with pytest.raises(prep.PreparationDenied):
        selected.verify_authorization({**doc, "authorization_expires_at":9999}, **args)


def test_observation_uses_original_confirmation_without_second_approval(monkeypatch):
    opid = str(uuid4())
    row = SimpleNamespace(id=opid)
    body = {"request":{"schema_version":2, "client_id":3, "actor_user_id":7,
                       "authorization_expires_at":700, "reason":"Original confirmation"},
            "request_sha256":"a"*64}
    calls = []
    monkeypatch.setattr(selected, "enabled", lambda: True)
    monkeypatch.setattr(authority, "_now", lambda: 101)
    monkeypatch.setattr(authority, "_marker", lambda *args: None if not calls else object())
    monkeypatch.setattr(authority, "approve", lambda session, **kw: calls.append(kw))
    selected.approve_observation(None, row, body, "b"*64)
    selected.approve_observation(None, row, body, "b"*64)
    assert calls == [{"client_id":3, "operation_id":opid, "request_sha256":"a"*64,
                     "proof_sha256":"b"*64, "actor_user_id":7, "reason":"Original confirmation"}]
    calls.clear()
    monkeypatch.setattr(authority, "_now", lambda: 700)
    selected.approve_observation(None, row, body, "b"*64)
    assert calls == []


def test_installation_anchor_uses_last_closed_installation_not_global_stable(monkeypatch):
    from service1 import clientflow_managed_rollout as managed
    from service1 import clientflow_managed_rollback_closure as closure
    registry, source, target = pair()
    deployment = object()
    historical = SimpleNamespace(target=source["snapshot"])
    monkeypatch.setattr(managed, "historical_order_policy", lambda *args: historical)
    monkeypatch.setattr(managed, "require_success_evidence", lambda *args: None)
    monkeypatch.setattr(closure, "installation_after", lambda *args, **kw: None)
    doc = {"source":source["snapshot"], "highest_release_sequence":source["snapshot"]["target_release_sequence"]}
    selected.require_anchor(None, deployment, doc)
    closed = {"snapshot":target["snapshot"], "highest_release_sequence":doc["highest_release_sequence"]}
    monkeypatch.setattr(closure, "installation_after", lambda *args, **kw: closed)
    with pytest.raises(prep.PreparationDenied, match="history differs"):
        selected.require_anchor(None, deployment, doc)
    selected.require_anchor(None, deployment, {**doc, "source":target["snapshot"]})
    with pytest.raises(prep.PreparationDenied, match="history differs"):
        selected.require_anchor(None, deployment, {**doc, "source":target["snapshot"],
            "highest_release_sequence":target["snapshot"]["target_release_sequence"]})
