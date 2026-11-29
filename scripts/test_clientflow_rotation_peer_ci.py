#!/usr/bin/env python3
"""Disposable Docker CI: real peer-auth subprocess holds PostgreSQL locks.

This never runs the production rotation coordinator and never mutates
release-control data. The marker relation exists only in the smoke fixture.
"""
from contextlib import contextmanager
import os
from pathlib import Path
import pwd
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "backend"))

from scripts.clientflow_rotation_startup import (  # noqa: E402
    DB_URL, peer_scope, read_message, serve_authority,
)
from scripts.clientflow_rotation_lock_review import lock_authority  # noqa: E402
from sqlalchemy import text  # noqa: E402
from service1.db import engine  # noqa: E402


def require_fixture():
    assert ROOT == Path("/opt/display")
    assert os.environ.get("DISPLAY_ROTATION_CI_FIXTURE") == "1"
    assert os.environ.get("RENDER", "").lower() not in ("1", "true")
    assert os.environ.get("DATABASE_URL") == DB_URL


@contextmanager
def authority():
    with engine.connect() as conn:
        transaction = conn.begin()
        try:
            assert conn.execute(text("SELECT current_user")).scalar_one() == "display_app"
            assert conn.execute(text("SELECT inet_server_addr() IS NULL")).scalar_one() is True
            lock_authority(conn, schema="ci_persistence_marker", tables=("proof",))
            def observe():
                assert transaction.is_active
                return {"registry_fingerprint": "disposable-ci",
                        "control": {"marker": conn.execute(text(
                            "SELECT id FROM ci_persistence_marker.proof")).scalar_one()}}
            yield observe
        finally:
            transaction.rollback()


def contender():
    return subprocess.run(["gosu", "display_app", "psql", "-XAt", "-v", "ON_ERROR_STOP=1",
        "-h", "/run/display-postgres", "-d", "display", "-c",
        "BEGIN; LOCK TABLE ci_persistence_marker.proof IN SHARE ROW EXCLUSIVE MODE NOWAIT; ROLLBACK;"],
        capture_output=True, timeout=10)


def main():
    require_fixture()
    if sys.argv[1:] == ["--worker"]:
        assert os.geteuid() == pwd.getpwnam("display_app").pw_uid
        assert read_message(sys.stdin.buffer) == {"fixture": True}
        serve_authority(authority(), sys.stdin.buffer, sys.stdout.buffer)
        return
    assert sys.argv[1:] == [] and os.geteuid() == 0
    command = ["gosu", "display_app", sys.executable, "-u", str(Path(__file__)), "--worker"]
    with peer_scope(command, {"fixture": True}) as observe:
        assert observe() == {"registry_fingerprint": "disposable-ci", "control": {"marker": 42}}
        denied = contender()
        assert denied.returncode != 0 and b"could not obtain lock" in denied.stderr
        assert observe()["control"]["marker"] == 42
    assert contender().returncode == 0
    print("DISPLAY_ROTATION_PEER_AUTH_LOCK_HANDOFF_CI_PASS")


if __name__ == "__main__":
    main()
