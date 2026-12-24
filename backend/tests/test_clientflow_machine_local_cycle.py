"""Pinned local pair scope and immutable second-cycle admission contracts."""
from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

import pytest

from service1 import clientflow_machine_install as install
from service1 import clientflow_machine_local_cycle as local
from service1 import clientflow_machine_rollback as rollback
from service1 import clientflow_managed_rollout as managed
from service1.clientflow_fleet_review_chain import reviewed_chain
from service1.clientflow_managed_release_registry import transition_record
from service1.clientflow_managed_rollback_authority import APPROVAL_TTL
from clientflow_release_format.rollback_permit import reason_hash


def policies(target_id="clientflow-1.4.9-seq-1259"):
    # Historical local-pair proof is immutable, not the newest registration.
    matches = [entry for entry in reviewed_chain()
               if entry["review"]["incoming"]["target_release_id"] == target_id]
    assert len(matches) == 1
    entry = matches[0]
    registry = entry["review"]["registry_draft"]
    active = registry["active"]
    result = []
    for edge in registry["transitions"]:
        if edge["target_release_id"] != active["target_release_id"] or edge["revision"] != active["revision"]:
            continue
        source, target = transition_record(registry, source=edge["source_release_id"],
            target=edge["target_release_id"], revision=edge["revision"])
        result.append(managed.ReleasePolicy(source["snapshot"], target["snapshot"],
            target["release"], active["revision"], False))
    return entry, result


def test_pinned_local_pair_is_not_ordinary_authority():
    entry, edges = policies()
    server = next(p for p in edges if p.source["target_release_sequence"] == 1258)
    candidates = local.reviewed_policies(server)
    assert len(candidates) == 1
    assert candidates[0].source["target_release_sequence"] == 1257
    assert local.is_reviewed(candidates[0])
    assert not local.is_reviewed(server)
    assert local.LOCAL_CREATION_ENABLED is True
    assert not local.is_reviewed(replace(server, source=server.target))
    assert candidates[0].source["target_release_id"] not in entry["review"]["registry_draft"]["retained_release_ids"]


@pytest.mark.parametrize("cid", [3, 42, 100, 1000])
@pytest.mark.parametrize("target_id, local_sequence", [
    ("clientflow-1.4.9-seq-1259", 1257),
    ("clientflow-1.4.10-seq-1260", 1258),
    ("clientflow-1.4.11-seq-1261", 1259),
    ("clientflow-1.4.12-seq-1262", 1260),
    ("clientflow-1.4.13-seq-1263", 1261),
    ("clientflow-1.4.14-seq-1264", 1262),
    ("clientflow-1.4.15-seq-1265", 1263),
    ("clientflow-1.4.16-seq-1266", 1264),
    ("clientflow-1.4.17-seq-1267", 1265),
    ("clientflow-1.4.18-seq-1268", 1266),
    ("clientflow-1.4.19-seq-1269", 1267),
    ("clientflow-1.4.20-seq-1270", 1268),
    ("clientflow-1.4.21-seq-1271", 1269),
    ("clientflow-1.4.22-seq-1272", 1270),
    ("clientflow-1.4.23-seq-1273", 1271),
])
def test_local_history_is_valid_without_creation_or_live_signing(cid, target_id, local_sequence):
    entry, edges = policies(target_id)
    policy = next(p for p in edges if p.source["target_release_sequence"] == local_sequence)
    # Resolve historical documents against the actual current registry, not
    # a monkeypatched predecessor. Registration must preserve exact edges.
    refs = {r["snapshot"]["target_release_id"]:r for r in entry["reference"]["verified"]}
    scope = install._scope(policy, cid)
    did, sid, opid, cred = (str(uuid4()) for _ in range(4))
    ref = refs[scope["source"]]
    doc = {"schema_version":2, "operation_id":opid, "client_id":cid,
        "actor_user_id":None, "organization_id":1, "deployment_id":did,
        "credential_id":cred, "source":policy.target, "target":policy.source,
        "control_revision":scope["revision"], "registry_sha256":scope["registry"],
        "security_policy_sha256":"a"*64, "inventory_sha256":"b"*64,
        "survey_id":sid, "installation_source":"local", "highest_release_sequence":policy.target["target_release_sequence"],
        "reason":rollback.LOCAL_REASON, "reason_sha256":reason_hash(rollback.LOCAL_REASON),
        "authorization_at":100, "authorization_expires_at":100+APPROVAL_TTL,
        "target_manifest_sha256":ref["manifest_sha256"],
        "target_source_tree_sha256":ref["source_tree_sha256"],
        rollback.FIELD:{"authority":rollback.AUTHORITY, "rotation_plan_sha256":scope["plan"],
                        "first_installation_id":did, "survey_id":sid}}
    assert rollback.validate_document(doc) == doc[rollback.FIELD]
    for changes in ({"reason":rollback.REASON}, {"target_manifest_sha256":"0"*64},
                    {"client_id":0}, {"actor_user_id":1}, {"highest_release_sequence":policy.target["target_release_sequence"] - 1},
                    {"registry_sha256":"0"*64}):
        with pytest.raises(ValueError):
            rollback.validate_document({**doc, **changes})


def test_local_anchor_rejects_missing_or_wrong_history():
    _, edges = policies()
    policy = next(p for p in edges if p.source["target_release_sequence"] == 1257)
    anchor = SimpleNamespace(id="second", client_id=3, requested_by_user_id=None)
    first = SimpleNamespace(id="first", client_id=4, requested_by_user_id=None)
    with pytest.raises(ValueError):
        local.require_server_anchor(None, anchor, policy, rows=[anchor])
    with pytest.raises(ValueError):
        local.require_server_anchor(None, anchor, policy, rows=[first, anchor])
    with pytest.raises(ValueError):
        local.require_server_anchor(None, anchor, policy, rows=[anchor, anchor])


def test_closed_local_rollback_remains_reinstall_ready_with_new_creation_closed(monkeypatch):
    from scripts import clientflow_machine_rollback_cycle as cycle
    from service1 import clientflow_managed_rollback_preparation as prep
    from service1 import clientflow_managed_rollback_closure as closure
    from service1 import clientflow_managed_rollback_delivery as delivery
    _, edges = policies()
    policy = next(p for p in edges if p.source["target_release_sequence"] == 1257)
    rows = [SimpleNamespace(id="first", state="succeeded", completed_at=1),
            SimpleNamespace(id="second", state="succeeded", completed_at=2)]
    monkeypatch.setattr(install, "policy_for_order", lambda value: value)
    monkeypatch.setattr(install, "installation_rows", lambda *a, **k: rows)
    monkeypatch.setattr(install, "observe_existing_attempt", lambda *a, **k: {"state":"already_attempted"})
    monkeypatch.setattr(local, "require_server_anchor", lambda *a, **k: {})
    monkeypatch.setattr(local, "LOCAL_CREATION_ENABLED", False)
    monkeypatch.setattr(rollback, "operation_history", lambda *a: [])
    assert cycle.observe(None, client_id=3, policy=policy) == "history_compatible_baseline"
    monkeypatch.setattr(local, "LOCAL_CREATION_ENABLED", True)
    monkeypatch.setattr(rollback, "CREATION_ENABLED", True)
    monkeypatch.setattr(install, "REINSTALL_CREATION_ENABLED", True)
    monkeypatch.setattr(install, "execution_enabled", lambda value: True)
    assert cycle.observe(None, client_id=3, policy=policy) == "rollback_ready"
    monkeypatch.setattr(local, "LOCAL_CREATION_ENABLED", False)
    op = SimpleNamespace(id="op")
    body = {"request": {"installation_source":"local", "source":policy.target, "target":policy.source}}
    monkeypatch.setattr(rollback, "operation_history", lambda *a: [(op, body)])
    monkeypatch.setattr(prep, "_marker", lambda *a: None)
    monkeypatch.setattr(closure, "_closed_marker", lambda *a:
        SimpleNamespace(payload={"installation":{"snapshot":policy.source, "highest_release_sequence":1259}}))
    monkeypatch.setattr(delivery, "_result", lambda *a:
        SimpleNamespace(payload={"result":{"receipt":{"outcome":"succeeded"}}}))
    assert cycle.observe(None, client_id=3, policy=policy) == "reinstall_ready"
    monkeypatch.setattr(delivery, "_result", lambda *a:
        SimpleNamespace(payload={"result":{"receipt":{"outcome":"rollback_failed"}}}))
    assert cycle.observe(None, client_id=3, policy=policy) == "rollback_failed"


@pytest.mark.parametrize("target_id, prior_pins", [
    ("clientflow-1.4.10-seq-1260", 1),
    ("clientflow-1.4.11-seq-1261", 2),
    ("clientflow-1.4.12-seq-1262", 3),
    ("clientflow-1.4.13-seq-1263", 4),
    ("clientflow-1.4.14-seq-1264", 5),
    ("clientflow-1.4.15-seq-1265", 6),
    ("clientflow-1.4.16-seq-1266", 7),
    ("clientflow-1.4.17-seq-1267", 8),
    ("clientflow-1.4.18-seq-1268", 9),
    ("clientflow-1.4.19-seq-1269", 10),
    ("clientflow-1.4.20-seq-1270", 11),
    ("clientflow-1.4.21-seq-1271", 12),
    ("clientflow-1.4.22-seq-1272", 13),
    ("clientflow-1.4.23-seq-1273", 14),
])
def test_new_closed_successor_has_no_inherited_local_pair_review(monkeypatch, target_id, prior_pins):
    _, historical = policies()
    _, current = policies(target_id)
    assert current
    # Without the newly appended review, the historical pin remains insufficient.
    monkeypatch.setattr(local, "PINS", local.PINS[:prior_pins])
    assert all(not local.reviewed_policies(policy) for policy in current)
    assert all(not local.is_reviewed(policy) for policy in current)
    prior = next(policy for policy in historical
                 if policy.source["target_release_sequence"] == 1257)
    assert local.is_reviewed(prior)
    assert install._scope(prior, 3)["registry"] != install._scope(current[0], 3)["registry"]


@pytest.mark.parametrize("target_id, local_seq, server_seq", [
    ("clientflow-1.4.9-seq-1259", 1257, 1258),
    ("clientflow-1.4.10-seq-1260", 1258, 1259),
    ("clientflow-1.4.11-seq-1261", 1259, 1260),
    ("clientflow-1.4.12-seq-1262", 1260, 1261),
    ("clientflow-1.4.13-seq-1263", 1261, 1262),
    ("clientflow-1.4.14-seq-1264", 1262, 1263),
    ("clientflow-1.4.15-seq-1265", 1263, 1264),
    ("clientflow-1.4.16-seq-1266", 1264, 1265),
    ("clientflow-1.4.17-seq-1267", 1265, 1266),
    ("clientflow-1.4.18-seq-1268", 1266, 1267),
    ("clientflow-1.4.19-seq-1269", 1267, 1268),
    ("clientflow-1.4.20-seq-1270", 1268, 1269),
    ("clientflow-1.4.21-seq-1271", 1269, 1270),
    ("clientflow-1.4.22-seq-1272", 1270, 1271),
    ("clientflow-1.4.23-seq-1273", 1271, 1272),
])
def test_exact_reviewed_previous_and_local_pair(target_id, local_seq, server_seq):
    entry, edges = policies(target_id)
    lower = next(p for p in edges if p.source["target_release_sequence"] == local_seq)
    server = next(p for p in edges if p.source["target_release_sequence"] == server_seq)
    assert local.reviewed_policies(server) == [lower]
    assert local.reviewed_policies(server, previous_release_id=server.source["target_release_id"]) == [lower]
    assert not local.reviewed_policies(server, previous_release_id=lower.source["target_release_id"])
    assert not local.reviewed_policies(server, previous_release_id=server.target["target_release_id"])
    assert local.is_reviewed(lower)
    assert not local.is_reviewed(server)
    assert lower.source["target_release_id"] not in entry["review"]["registry_draft"]["retained_release_ids"]
    assert server.source["target_release_id"] in entry["review"]["registry_draft"]["retained_release_ids"]


def test_wrong_server_anchor_previous_is_denied_before_other_evidence(monkeypatch):
    _, edges = policies("clientflow-1.4.10-seq-1260")
    lower = next(p for p in edges if p.source["target_release_sequence"] == 1258)
    anchor = SimpleNamespace(id="second", client_id=3, requested_by_user_id=None)
    first = SimpleNamespace(id="first", client_id=3, requested_by_user_id=None)
    monkeypatch.setattr(managed, "historical_order_policy", lambda *a: lower)
    with pytest.raises(ValueError, match="Server anchor is not the reviewed previous release"):
        local.require_server_anchor(None, anchor, lower, rows=[first, anchor])


@pytest.mark.parametrize("target_id, local_seq, server_seq", [
    ("clientflow-1.4.9-seq-1259", 1257, 1258),
    ("clientflow-1.4.10-seq-1260", 1258, 1259),
    ("clientflow-1.4.11-seq-1261", 1259, 1260),
    ("clientflow-1.4.12-seq-1262", 1260, 1261),
    ("clientflow-1.4.13-seq-1263", 1261, 1262),
    ("clientflow-1.4.14-seq-1264", 1262, 1263),
    ("clientflow-1.4.15-seq-1265", 1263, 1264),
    ("clientflow-1.4.16-seq-1266", 1264, 1265),
    ("clientflow-1.4.17-seq-1267", 1265, 1266),
    ("clientflow-1.4.18-seq-1268", 1266, 1267),
    ("clientflow-1.4.19-seq-1269", 1267, 1268),
    ("clientflow-1.4.20-seq-1270", 1268, 1269),
    ("clientflow-1.4.21-seq-1271", 1269, 1270),
    ("clientflow-1.4.22-seq-1272", 1270, 1271),
    ("clientflow-1.4.23-seq-1273", 1271, 1272),
])
@pytest.mark.parametrize("cid", [3, 42, 100, 1000])
@pytest.mark.parametrize("reviewed_previous", [True, False])
def test_fleet_cycle_selection_never_substitutes_another_server_predecessor(
        monkeypatch, target_id, local_seq, server_seq, cid, reviewed_previous):
    from scripts import clientflow_machine_rollback_cycle as cycle
    entry, edges = policies(target_id)
    server = next(p for p in edges if p.source["target_release_sequence"] == server_seq)
    lower = next(p for p in edges if p.source["target_release_sequence"] == local_seq)
    registry = entry["review"]["registry_draft"]
    if not reviewed_previous:
        # A distinct retained predecessor, with the same exact target/revision.
        # The real pinned local-pair matcher must return no candidate.
        other = next(rid for rid in registry["retained_release_ids"]
                     if rid not in {target_id, server.source["target_release_id"]})
        server = replace(server, source={**server.source, "target_release_id": other})
    row = SimpleNamespace(client_id=cid)
    session = SimpleNamespace(exec=lambda _: SimpleNamespace(all=lambda: [row]))
    monkeypatch.setattr(managed, "load_registry", lambda: registry)
    monkeypatch.setattr(managed, "historical_order_policy", lambda *a: server)
    monkeypatch.setattr(install, "_scope", lambda *a: {})
    seen = []
    def observe(session, *, client_id, policy):
        assert client_id == cid
        seen.append(policy)
        return "cycle_complete" if policy == server else "rollback_ready"
    monkeypatch.setattr(cycle, "observe", observe)
    selected = cycle.select_fleet_cycle(session, server)
    assert selected == ((cid, lower, "rollback_ready") if reviewed_previous
                        else (cid, server, "cycle_complete"))
    assert seen == ([server, lower] if reviewed_previous else [server])

def test_rollback_pending_exposes_only_bounded_sqlstate():
    from sqlalchemy.exc import OperationalError
    from scripts.clientflow_machine_rollback_cycle import CyclePending

    class DriverError(Exception):
        sqlstate = "57014"

    cause = OperationalError("private query", {"private": "value"}, DriverError("private"))
    pending = CyclePending("rollback_admission", cause)
    assert pending.cause == "OperationalError:sqlstate=57014"
    assert "private" not in str(pending)
    DriverError.sqlstate = "invalid private information"
    assert CyclePending("rollback_admission", cause).cause == "OperationalError"
    assert CyclePending("history", ValueError("private")).cause == "ValueError"
