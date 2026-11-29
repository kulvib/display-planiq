"""Review-only startup contract and bounded peer protocol regression tests."""
from copy import deepcopy
import fcntl
import os
import subprocess
import sys

import pytest

from scripts import clientflow_rotation_startup as startup
from service1.clientflow_rotation_journal import create_intent, intent_document


def test_actual_review_is_disabled_and_never_activates_runtime(tmp_path):
    data, plan, archive, installations = startup.reviewed_transition()
    assert data["activation_enabled"] is False
    assert len(archive) == 5 and installations == {3: startup.reviewed_transition()[0]["expected_control"]["stable_release_id"]}
    assert plan["before"] == data["old_registry"]["retained_release_ids"]
    assert plan["after"] == data["new_registry"]["retained_release_ids"]
    assert not plan["rotation_authorized"]
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert startup.startup_mode(tmp_path, fd, data, plan, startup.OLD) == "ordinary"
        with pytest.raises(RuntimeError, match="explicit source activation"):
            startup.startup_mode(tmp_path, fd, data, plan, startup.NEW)
        with pytest.raises(RuntimeError, match="Unreviewed"):
            startup.startup_mode(tmp_path, fd, data, plan, "0"*64)
        # Model a future reviewed source change in memory only.
        enabled = deepcopy(data)
        enabled["activation_enabled"] = True
        assert startup.startup_mode(tmp_path, fd, enabled, plan, startup.NEW) == "rotation"
        create_intent(fd, intent_document(plan, plan["rotation_snapshots"]))
        assert startup.startup_mode(tmp_path, fd, enabled, plan, startup.OLD) == "rotation"
        assert startup.startup_mode(tmp_path, fd, enabled, plan, startup.NEW) == "rotation"
        (tmp_path / ".clientflow-rotation-pending.json").write_text("{}")
        with pytest.raises(ValueError, match="differs"):
            startup.startup_mode(tmp_path, fd, enabled, plan, startup.NEW)
    finally:
        os.close(fd)


def test_peer_protocol_rechecks_observer_and_releases_worker():
    # The helper is deliberately an isolated subprocess, no production DB.
    child = """
import sys
from contextlib import contextmanager
from scripts.clientflow_rotation_startup import read_message, serve_authority
@contextmanager
def scope():
    count = 0
    def observe():
        nonlocal count
        count += 1
        return {"registry_fingerprint":"fixture","control":{"count":count}}
    yield observe
assert read_message(sys.stdin.buffer) == {"fixture":True}
serve_authority(scope(), sys.stdin.buffer, sys.stdout.buffer)
"""
    with startup.peer_scope([sys.executable, "-u", "-c", child], {"fixture": True}) as observe:
        assert observe()["control"]["count"] == 1
        assert observe()["control"]["count"] == 2


def test_peer_protocol_worker_failure_and_bounded_truncated_frame():
    with pytest.raises(RuntimeError, match="not ready"):
        with startup.peer_scope([sys.executable, "-c", "raise SystemExit(7)"], {}):
            pytest.fail("Dead worker accepted")
    process = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdout.write('{')"],
                               stdout=subprocess.PIPE, bufsize=0)
    try:
        with pytest.raises(RuntimeError, match="Truncated"):
            startup.read_message(process.stdout, timeout=5)
    finally:
        process.stdout.close()
        process.wait(timeout=5)


def test_peer_protocol_write_times_out_when_receiver_does_not_read():
    read_fd, write_fd = os.pipe()
    try:
        with os.fdopen(write_fd, "wb", buffering=0) as writer:
            with pytest.raises(RuntimeError, match="request timeout"):
                startup.write_message(writer, {"large": "x" * (256 * 1024)}, timeout=0.1)
    finally:
        os.close(read_fd)


def test_ordinary_startup_accepts_secure_host_owned_mount_but_rotation_does_not(tmp_path, monkeypatch):
    from service1.clientflow_rotation_filesystem import RotationStop
    data, plan, _, _ = startup.reviewed_transition()
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        owner = os.fstat(fd).st_uid
        # Simulate root in a container seeing a safely permissioned bind
        # mount created by a different UID on the host. No chown required.
        monkeypatch.setattr(os, "geteuid", lambda: owner + 1)
        assert startup.startup_mode(tmp_path, fd, data, plan, startup.OLD) == "ordinary"
        with pytest.raises(RotationStop, match="Unsafe rotation directory"):
            startup.startup_mode(tmp_path, fd, {**data, "activation_enabled": True}, plan, startup.NEW)
        tmp_path.chmod(0o777)
        with pytest.raises(RotationStop, match="Unsafe rotation directory"):
            startup.startup_mode(tmp_path, fd, data, plan, startup.OLD)
    finally:
        os.close(fd)
