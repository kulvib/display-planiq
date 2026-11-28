"""Real lock contention on disposable GitHub CI PostgreSQL only."""
import os
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from scripts.clientflow_rotation_lock_review import lock_authority


def test_rotation_locks_fence_insert_update_and_delete_until_rollback():
    if os.environ.get("GITHUB_ACTIONS") != "true":
        pytest.skip("Disposable GitHub CI PostgreSQL only")
    raw = os.environ.get("DATABASE_URL", "")
    url = make_url(raw)
    assert (url.get_backend_name() == "postgresql" and url.host in ("127.0.0.1", "localhost")
            and url.port == 5432 and url.database == "planiq_ci"
            and os.environ.get("ENVIRONMENT") == "development")
    engine = create_engine(raw)
    schema = "rotation_ci_" + uuid4().hex[:16]
    table = f'"{schema}".clientflow_deployment'
    try:
        with engine.begin() as conn:
            conn.execute(text(f'CREATE SCHEMA "{schema}"'))
            conn.execute(text(f"CREATE TABLE {table} (id integer primary key)"))
            conn.execute(text(f"INSERT INTO {table} VALUES (1)"))
        with engine.connect() as holder:
            transaction = holder.begin()
            try:
                lock_authority(holder, schema=schema, tables=("clientflow_deployment",))
                for sql in (f"INSERT INTO {table} VALUES (2)",
                            f"UPDATE {table} SET id=2 WHERE id=1",
                            f"DELETE FROM {table} WHERE id=1"):
                    with engine.connect() as contender:
                        with pytest.raises(DBAPIError) as err:
                            with contender.begin():
                                contender.execute(text("SET LOCAL lock_timeout = '100ms'"))
                                contender.execute(text(sql))
                        assert getattr(err.value.orig, "sqlstate",
                            getattr(err.value.orig, "pgcode", None)) == "55P03"
                with engine.connect() as contender:
                    with pytest.raises(DBAPIError):
                        with contender.begin():
                            lock_authority(contender, schema=schema, tables=("clientflow_deployment",))
                assert holder.execute(text(f"SELECT count(*) FROM {table}")).scalar_one() == 1
            finally:
                transaction.rollback()
        with engine.begin() as conn:
            conn.execute(text(f"INSERT INTO {table} VALUES (2)"))
            assert conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one() == 2
    finally:
        with engine.begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        engine.dispose()
