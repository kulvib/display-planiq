from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from service1 import clientflow_operator_order_receipts as orders
from service1 import clientflow_managed_rollback_preparation as prep
from service1.routers.clientflow_standard_deployments import MANAGED_ORDER_RECEIPT

NOW = datetime.now(timezone.utc)


def row(kind, actor):
    if kind == "update":
        return SimpleNamespace(event_type=MANAGED_ORDER_RECEIPT, payload={"actor_user_id": actor})
    return SimpleNamespace(event_type=prep.REQUESTED,
        payload={"request": {"actor_user_id": actor, "installation_source": kind}})


def session(rows):
    # The receipt candidate query is storage-specific; model the actual
    # PostgreSQL session contract without bypassing query construction.
    from sqlalchemy.dialects import postgresql

    def execute(query):
        compiled = query.compile(dialect=postgresql.dialect())
        assert "@>" in str(compiled)
        assert orders.MAX_HISTORY + 1 in compiled.params.values()
        return SimpleNamespace(all=lambda: rows)

    return SimpleNamespace(get=lambda *args: SimpleNamespace(id=3, status="approved", deleted_at=None),
        get_bind=lambda: SimpleNamespace(dialect=postgresql.dialect()),
        exec=execute)


@pytest.mark.parametrize(("rows", "state"), [
    ([], "no_verified_receipt_in_scope"),
    ([row("update", 7), row("server", 7), row("local", 7)], "complete_same_active_actor"),
    ([row("update", 7), row("server", 8), row("local", 7)], "partial_verified_in_scope"),
    ([row("update", None), row("server", True), row("local", 9)], "no_verified_receipt_in_scope"),
    ([row("update", 7)] * (orders.MAX_HISTORY + 1), "bounded_incomplete"),
])
def test_coverage_never_mixes_actors_or_calls_machine_orders_human(monkeypatch, rows, state):
    monkeypatch.setattr(orders, "update_locator", lambda *args: {})
    monkeypatch.setattr(orders, "rollback_locator", lambda *args: {})
    assert orders.historical_coverage(session(rows), 3, {7, 8}, now=NOW) == state


def test_invalid_historical_rows_do_not_supply_evidence(monkeypatch):
    def invalid(*args):
        raise ValueError("invalid receipt")

    monkeypatch.setattr(orders, "update_locator", invalid)
    monkeypatch.setattr(orders, "rollback_locator", invalid)
    rows = [row("update", 7), row("server", 7), row("local", 7)]
    assert orders.historical_coverage(session(rows), 3, {7}, now=NOW) == "no_verified_receipt_in_scope"
