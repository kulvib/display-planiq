"""Exclusive offline rotation lease, matching the single-node entrypoint.

This module deliberately has no CLI, HTTP route, journal writer or production
rotation executor. A future executor must hold this context across the full
operation, additionally fence PostgreSQL authority and revalidate the store.
The lock is on the persistent mount directory, not the artifact subdirectory.
"""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import stat

JOURNAL_NAME = ".clientflow-rotation-pending.json"


class RuntimeFenceDenied(RuntimeError):
    pass


@contextmanager
def offline_runtime_lease(mount: Path):
    """Acquire the identical inode lock used by the single-node entrypoint.

    Does not prove PostgreSQL is stopped on old/non-cooperating builds.
    The caller must independently verify runtime version and shutdown.
    """
    if not mount.is_absolute():
        raise RuntimeFenceDenied("Absolute mount required")
    fd = os.open(mount, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeFenceDenied("Runtime or maintenance already holds mount") from exc
        pinned = os.fstat(fd)
        current = mount.stat(follow_symlinks=False)
        if not stat.S_ISDIR(current.st_mode) or (pinned.st_dev, pinned.st_ino) != (
                current.st_dev, current.st_ino):
            raise RuntimeFenceDenied("Mount identity changed")
        yield fd
    finally:
        os.close(fd)


def journal_present(mount_fd):
    """Treat every journal entry, even an invalid symlink, as unresolved."""
    try:
        os.stat(JOURNAL_NAME, dir_fd=mount_fd, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return True

def require_no_pending_rotation(store: Path):
    """Legacy store writers call this while holding the store directory flock.

    Future rotation must obtain mount lease then store flock before creating
    the journal. This is a cooperating-writer fence, not a way to stop old
    deployed binaries or tools that bypass the locks.
    """
    parent = store.parent
    fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if journal_present(fd):
            raise RuntimeFenceDenied("Pending rotation journal; legacy publication/cleanup denied")
    finally:
        os.close(fd)
