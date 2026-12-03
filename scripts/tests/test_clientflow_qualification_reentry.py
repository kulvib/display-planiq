from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from scripts import clientflow_qualification_reentry as gate


@pytest.fixture
def cycle(monkeypatch):
    policy = gate.managed.current_policy()
    start = datetime(2026, 12, 3, 10)
    client = SimpleNamespace(id=3, organization_id=1)
    original = SimpleNamespace(id="original", client_id=3, state="succeeded",
                               completed_at=start)
    deployment = SimpleNamespace(id="reinstall", client_id=3, state="succeeded",
                                 requested_at=start + timedelta(minutes=3),
                                 completed_at=start + timedelta(minutes=4))
    row = SimpleNamespace(id="operation", deployment_id=original.id,
                          received_at=start + timedelta(minutes=1))
    doc = {"schema_version": 2, "organization_id": 1, "source": policy.target,
           "target": policy.source, "installation_source": "server"}
    installation = {"snapshot": policy.source,
                    "highest_release_sequence": policy.target["target_release_sequence"],
                    "previous_release_id": policy.target["target_release_id"]}
    marker = SimpleNamespace(payload={"installation": installation},
                             received_at=start + timedelta(minutes=2))
    archive = {"snapshot": policy.target, "manifest_sha256": "a" * 64,
               "source_tree_sha256": "b" * 64}
    binding = {"original_deployment_id": original.id, "rollback_operation_id": row.id,
               "rollback_closure_sha256": gate.digest(marker.payload),
               "highest_release_sequence": installation["highest_release_sequence"],
               "manifest_sha256": archive["manifest_sha256"],
               "source_tree_sha256": archive["source_tree_sha256"]}
    session = SimpleNamespace(get=lambda model, key: original if key == original.id else None)
    monkeypatch.setattr(gate.managed, "historical_order_policy", lambda *a: policy)
    monkeypatch.setattr(gate.reinstall, "order_binding", lambda *a: binding)
    monkeypatch.setattr(gate.managed, "require_success_evidence", lambda *a: None)
    monkeypatch.setattr(gate.prep, "_get", lambda *a: (row, {"request": doc}))
    monkeypatch.setattr(gate.prep, "_marker", lambda *a: None)
    monkeypatch.setattr(gate.closure, "_closed_marker", lambda *a: marker)
    monkeypatch.setattr(gate.closure, "installation_after", lambda *a: installation)
    result = {"result": {"receipt": {"outcome": "succeeded"}}}
    monkeypatch.setattr(gate.delivery, "_result", lambda *a: SimpleNamespace(payload=result))
    monkeypatch.setattr(gate.managed, "_credential_event", lambda *a: SimpleNamespace(credential_id="credential"))
    monkeypatch.setattr(gate.reinstall, "require_issued", lambda *a: None)
    return SimpleNamespace(session=session, client=client, deployment=deployment, policy=policy,
                           archive=archive, original=original, doc=doc, marker=marker,
                           binding=binding, result=result)


def run(value):
    return gate.verify_cycle(value.session, value.client, value.deployment,
                             value.policy, value.archive)


def test_closed_cycle_keeps_exact_storage_source(cycle):
    assert run(cycle)["installation_source"] == "server"
    cycle.doc["installation_source"] = "local"
    assert run(cycle)["installation_source"] == "local"


@pytest.mark.parametrize("change", ["wrong_client", "wrong_org", "wrong_source",
    "wrong_closure", "wrong_archive", "bad_chronology", "failed_outcome", "unclosed",
    "no_issuance"])
def test_selected_reinstall_cycle_denies_mismatched_evidence(monkeypatch, cycle, change):
    if change == "wrong_client":
        cycle.original.client_id = 4
    elif change == "wrong_org":
        cycle.doc["organization_id"] = 2
    elif change == "wrong_source":
        cycle.doc["source"] = cycle.policy.source
    elif change == "wrong_closure":
        cycle.binding["rollback_closure_sha256"] = "0" * 64
    elif change == "wrong_archive":
        cycle.archive["manifest_sha256"] = "0" * 64
    elif change == "bad_chronology":
        cycle.deployment.requested_at = cycle.original.completed_at
    elif change == "failed_outcome":
        cycle.result["result"]["receipt"]["outcome"] = "failed"
    elif change == "unclosed":
        monkeypatch.setattr(gate.closure, "_closed_marker", lambda *a: None)
    else:
        def deny(*args):
            raise ValueError("Missing authenticated issuance")
        monkeypatch.setattr(gate.reinstall, "require_issued", deny)
    with pytest.raises(ValueError):
        run(cycle)


def test_ordinary_update_is_not_exact_reinstall(monkeypatch, cycle):
    monkeypatch.setattr(gate.reinstall, "order_binding", lambda *a: None)
    assert run(cycle) is None
