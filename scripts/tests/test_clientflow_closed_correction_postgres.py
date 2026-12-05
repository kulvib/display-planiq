"""Actual PostgreSQL revision CAS, rollback and lost-response recovery in CI."""
from contextlib import contextmanager
from datetime import datetime, timezone
import os

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from service1.clientflow_closed_correction_transaction import (
    ClosedCorrectionRotation, _control_row, rebind_locked_control,
)
from test_clientflow_closed_correction_transaction import fixture, fleet_fixture


@pytest.mark.parametrize("factory", [fixture, fleet_fixture], ids=["historical", "fleet-100"])
def test_correction_control_cas_survives_rollback_and_commit(tmp_path, factory):
    if os.environ.get("GITHUB_ACTIONS") != "true":
        pytest.skip("Disposable GitHub CI PostgreSQL only")
    raw = os.environ.get("DATABASE_URL", "")
    url = make_url(raw)
    assert (url.get_backend_name() == "postgresql" and url.host in ("127.0.0.1", "localhost")
            and url.port == 5432 and url.database == "planiq_ci"
            and os.environ.get("ENVIRONMENT") == "development")
    current, review, mount, source, state = factory(tmp_path)
    engine = create_engine(raw)
    try:
        with engine.connect() as conn:
            # Session-local fixture shadows the real public table. No public
            # release row is written, even in disposable CI.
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

            @contextmanager
            def scope():
                yield lambda: {"registry_fingerprint": state["registry_fingerprint"],
                               "control": _control_row(conn)}

            def rotation():
                return ClosedCorrectionRotation(mount, current, review, authority_scope=scope)

            # Transaction is intentionally rolled back after durable file
            # completion. The next invocation verifies the same receipt and
            # repeats only the DB CAS; no outgoing bytes are lost.
            with rotation_tx(conn, rotation) as (rot, tx):
                with pytest.raises(ValueError, match="Durable forward completion"):
                    rebind_locked_control(conn, rot, now=datetime.now(timezone.utc))
                receipt = rot.complete_files(source)
                result = rebind_locked_control(conn, rot, now=datetime.now(timezone.utc))
                assert result["state"] == "rebound_in_transaction"
                assert result["receipt_sha256"] == receipt["completion_receipt_sha256"]
                tx.rollback()
            with rotation_tx(conn, rotation) as (rot, tx):
                assert _control_row(conn) == review["current_control"]
                assert rot.complete_files(source) == receipt
                assert rebind_locked_control(conn, rot, now=datetime.now(timezone.utc))["revision"] == 7
                tx.commit()
            with rotation_tx(conn, rotation) as (rot, tx):
                assert _control_row(conn) == review["proposed_control"]
                assert rot.complete_files(source) == receipt
                result = rebind_locked_control(conn, rot, now=datetime.now(timezone.utc))
                assert result["state"] == "already_rebound"
                assert result["ordinary_distribution_authorized"] is False
                tx.commit()
    finally:
        engine.dispose()


@contextmanager
def rotation_tx(conn, factory):
    tx = conn.begin()
    try:
        with factory() as rotation:
            # Explicit commit/rollback happens before releasing filesystem locks.
            try:
                yield rotation, tx
            finally:
                if tx.is_active:
                    tx.rollback()
    finally:
        if tx.is_active:
            tx.rollback()


@pytest.mark.parametrize("factory", [fixture, fleet_fixture], ids=["historical", "fleet-100"])
def test_peer_protocol_real_postgres_commit_and_disconnect(tmp_path, factory):
    from scripts import clientflow_closed_correction_startup as correction
    from service1.clientflow_closed_correction_transaction import expected_forward_receipt
    if os.environ.get("GITHUB_ACTIONS") != "true":
        pytest.skip("Disposable GitHub CI PostgreSQL only")
    raw = os.environ.get("DATABASE_URL", "")
    url = make_url(raw)
    assert (url.get_backend_name() == "postgresql" and url.host in ("127.0.0.1", "localhost")
            and url.port == 5432 and url.database == "planiq_ci"
            and os.environ.get("ENVIRONMENT") == "development")
    current, review, mount, source, state = factory(tmp_path)
    engine = create_engine(raw)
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
            @contextmanager
            def scope():
                yield lambda: {"registry_fingerprint": state["registry_fingerprint"],
                               "control": _control_row(conn)}
            for commit in (False, True, True):
                tx = conn.begin()
                with ClosedCorrectionRotation(mount, current, review, authority_scope=scope) as rotation:
                    receipt = rotation.complete_files(source)
                    assert receipt == expected_forward_receipt(review, rotation.plan)
                    def observe():
                        return {"registry_fingerprint": state["registry_fingerprint"],
                                "control": _control_row(conn)}
                    def commands():
                        yield {"rebind": receipt}
                        assert rotation.verify_forward_receipt() == receipt
                        assert observe()["control"] == review["proposed_control"]
                        yield {"commit": receipt["completion_receipt_sha256"]} if commit else None
                    output = []
                    correction.serve_locked(conn, tx, review, rotation.plan, restoring=False,
                        completed=True, observe=observe, read=iter(commands()).__next__, write=output.append)
                    assert not tx.is_active
                    if commit:
                        assert output[-1] == {"committed": True}
                with conn.begin():
                    assert _control_row(conn) == review["proposed_control" if commit else "current_control"]
    finally:
        engine.dispose()
