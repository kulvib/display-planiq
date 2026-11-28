import fcntl
import os
from pathlib import Path

import pytest

from scripts.clientflow_rotation_runtime_fence import (
    JOURNAL_NAME, RuntimeFenceDenied, journal_present, offline_runtime_lease,
    require_no_pending_rotation,
)


def test_runtime_and_maintenance_share_same_mount_inode(tmp_path):
    mount = tmp_path / "mount"
    mount.mkdir()
    runtime = os.open(mount, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(runtime, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(RuntimeFenceDenied, match="already holds"):
            with offline_runtime_lease(mount):
                pytest.fail("Must not enter while runtime holds the lock")
    finally:
        os.close(runtime)
    with offline_runtime_lease(mount) as fd:
        assert not journal_present(fd)
        with pytest.raises(RuntimeFenceDenied):
            with offline_runtime_lease(mount):
                pytest.fail("Must not enter twice")
    with offline_runtime_lease(mount):
        pass


def test_every_journal_entry_is_unresolved(tmp_path):
    with offline_runtime_lease(tmp_path) as fd:
        assert not journal_present(fd)
        marker = tmp_path / JOURNAL_NAME
        marker.write_bytes(b"malformed")
        assert journal_present(fd)
        marker.unlink()
        marker.symlink_to(tmp_path / "missing")
        assert journal_present(fd)
        assert marker.is_symlink()


def test_no_relative_or_symlink_mount(tmp_path):
    with pytest.raises(RuntimeFenceDenied):
        with offline_runtime_lease(Path("relative")):
            pytest.fail("Relative mount")
    actual = tmp_path / "actual"
    actual.mkdir()
    link = tmp_path / "link"
    link.symlink_to(actual, target_is_directory=True)
    with pytest.raises(OSError):
        with offline_runtime_lease(link):
            pytest.fail("Symlink mount")

def test_cooperating_store_writers_stop_on_pending_mount_journal(tmp_path):
    store = tmp_path / "store"
    store.mkdir()
    require_no_pending_rotation(store)
    marker = tmp_path / JOURNAL_NAME
    marker.symlink_to(tmp_path / "not-present")
    with pytest.raises(RuntimeFenceDenied, match="Pending rotation"):
        require_no_pending_rotation(store)
    assert marker.is_symlink()
