"""Descriptor-bound rotation filesystem primitives for isolated rehearsal.

These functions are deliberately not exposed via a production CLI or HTTP
endpoint. The rehearsal owns its temporary store; no database or registry
authority is conferred by filesystem success.
"""
from __future__ import annotations

import fcntl
import os
from pathlib import Path
from copy import deepcopy
import re
import stat
from tempfile import TemporaryDirectory

from clientflow_release_format.crypto import sha256_fd
from clientflow_release_format.constants import MAX_BUNDLE_BYTES
from .clientflow_rotation_planning import reconcile_rotation
from .clientflow_rotation_journal import (
    completion_present, create_intent, finish_rehearsal, intent_document, present, reconcile_intent,
)

RID = re.compile(r"clientflow-\d+\.\d+\.\d+-seq-[1-9]\d*\Z")


class RotationStop(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise RotationStop(reason)


def _identity(fd, snapshot, *, owners=None):
    info = os.fstat(fd)
    owners = {os.geteuid()} if owners is None else owners
    require(stat.S_ISREG(info.st_mode) and info.st_uid in owners
            and not info.st_mode & 0o022, "Unsafe rotation artifact")
    require(sha256_fd(fd, max_bytes=MAX_BUNDLE_BYTES) ==
            (snapshot["bundle_size"], snapshot["bundle_sha256"]),
            "Rotation artifact digest mismatch")
    return (info.st_dev, info.st_ino)


def _verify(directory_fd, name, snapshot, *, owners=None):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                 dir_fd=directory_fd)
    try:
        return _identity(fd, snapshot, owners=owners)
    finally:
        os.close(fd)


def _link(source_fd, source, destination_fd, destination, snapshot, *, owners=None):
    expected = _verify(source_fd, source, snapshot, owners=owners)
    try:
        os.link(source, destination, src_dir_fd=source_fd,
                dst_dir_fd=destination_fd, follow_symlinks=False)
    except FileExistsError:
        pass
    require(_verify(destination_fd, destination, snapshot, owners=owners) == expected,
            "Existing destination is not the verified source inode")
    os.fsync(destination_fd)


def _remove_active_link(active_fd, name, parked_fd, parked_name, snapshot, *, owners=None):
    # Both names must refer to the same verified inode. Fsync the surviving
    # name before unlinking the active name. Never unlink the parked bytes.
    active = _verify(active_fd, name, snapshot, owners=owners)
    parked = _verify(parked_fd, parked_name, snapshot, owners=owners)
    require(active == parked, "No identical durable recovery link")
    os.fsync(parked_fd)
    current = os.stat(name, dir_fd=active_fd, follow_symlinks=False)
    require((current.st_dev, current.st_ino) == active, "Active link changed")
    os.unlink(name, dir_fd=active_fd)
    os.fsync(active_fd)


class IsolatedRotation:
    """Actual filesystem rehearsal; creates and owns all three directories.

    A caller cannot supply a production path or open an existing workspace.
    Immutable payloads are passed as bytes for synthetic regression fixtures.
    Closing the context removes only its private temporary rehearsal tree.
    """
    def __init__(self, plan, snapshots, payloads):
        self.plan = deepcopy(plan)
        self.snapshots = deepcopy(snapshots)
        self.payloads = dict(payloads)
        self.intent = intent_document(self.plan, self.snapshots)
        self.temp = None
        self.root = None
        self.fds = {}
        ids = set(plan["before"]) | set(plan["after"])
        require(ids == set(snapshots) == set(payloads), "Fixture inventory mismatch")
        require(all(RID.fullmatch(rid) and snapshots[rid]["target_release_id"] == rid
                    for rid in ids), "Invalid fixture release identity")
        require(not plan["blockers"] and not plan["rotation_authorized"],
                "Rehearsal requires a clean non-authorizing plan")
        require(plan["outgoing_snapshot"] == snapshots[plan["outgoing"]]
                and plan["incoming_snapshot"] == snapshots[plan["incoming"]],
                "Fixture plan differs from snapshots")

    def __enter__(self):
        self.temp = TemporaryDirectory(prefix="clientflow-rotation-rehearsal-")
        self.root = Path(self.temp.name)
        try:
            for name in ("active", "staged", "parked"):
                path = self.root / name
                path.mkdir(mode=0o700)
                self.fds[name] = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            for rid in self.plan["before"]:
                self._seed("active", rid)
            self._seed("staged", self.plan["incoming"])
            return self
        except BaseException:
            self.__exit__(None, None, None)
            raise

    def __exit__(self, *_):
        for fd in self.fds.values():
            os.close(fd)
        self.fds.clear()
        if self.temp is not None:
            self.temp.cleanup()
            self.temp = None

    def reopen_descriptors(self):
        """Reopen only this context's owned directories, without reseeding.

        The parent test harness retains ownership of the temporary tree;
        a killed child cannot run its cleanup. No external path is accepted.
        """
        require(self.temp is not None and self.root == Path(self.temp.name),
                "No owned rehearsal workspace")
        original = {name: (os.fstat(fd).st_dev, os.fstat(fd).st_ino)
                    for name, fd in self.fds.items()}
        for fd in self.fds.values():
            os.close(fd)
        self.fds.clear()
        try:
            for name in ("active", "staged", "parked"):
                fd = os.open(self.root / name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                self.fds[name] = fd
                info = os.fstat(fd)
                require(original.get(name) == (info.st_dev, info.st_ino)
                        and info.st_uid == os.geteuid()
                        and stat.S_IMODE(info.st_mode) == 0o700, "Rehearsal directory changed")
        except BaseException:
            for fd in self.fds.values():
                os.close(fd)
            self.fds.clear()
            raise

    def _seed(self, area, rid):
        fd = self.fds[area]
        name = rid + ".tar"
        file_fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                          0o600, dir_fd=fd)
        with os.fdopen(file_fd, "wb") as stream:
            stream.write(self.payloads[rid])
            stream.flush()
            os.fsync(stream.fileno())
        _verify(fd, name, self.snapshots[rid])
        os.fsync(fd)

    def _observe(self, area):
        fd = self.fds[area]
        observed = {}
        for name in os.listdir(fd):
            require(name.endswith(".tar") and RID.fullmatch(name[:-4]),
                    "Unexpected rotation filename")
            rid = name[:-4]
            require(rid in self.snapshots, "Unknown rotation artifact")
            snapshot = self.snapshots[rid]
            _verify(fd, name, snapshot)
            observed[rid] = snapshot
        return observed

    def observe(self, binding=None):
        return reconcile_rotation(self.plan, active=self._observe("active"),
            staged=self._observe("staged"), parked=self._observe("parked"),
            registry_fingerprint=binding or self.plan["current_registry_fingerprint"])

    def journal_observation(self, binding=None):
        fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            return reconcile_intent(fd, self.plan, self.snapshots,
                active=self._observe("active"), staged=self._observe("staged"),
                parked=self._observe("parked"),
                registry_fingerprint=binding or self.plan["current_registry_fingerprint"])
        finally:
            os.close(fd)

    def _ensure_intent(self):
        fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            require(not completion_present(fd, self.plan), "Rotation already finalized; no further mutation")
            require(present(fd) or self.observe()["state"] == "ready",
                    "Missing journal for noninitial rotation state")
            create_intent(fd, self.intent)
        finally:
            os.close(fd)

    def _locked(self, operation):
        # Open a distinct description so even another caller in this process
        # must acquire the same directory flock. No waiting on a busy store.
        fd = os.open(self.root / "active", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            a, b = os.fstat(fd), os.fstat(self.fds["active"])
            require((a.st_dev, a.st_ino) == (b.st_dev, b.st_ino), "Store replaced")
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return operation()
        finally:
            os.close(fd)

    def advance(self, *, checkpoint=lambda state: None):
        """Resume from observed bytes, including after process interruption."""
        def run():
            outgoing, incoming = self.plan["outgoing"], self.plan["incoming"]
            active, staged, parked = (self.fds[k] for k in ("active", "staged", "parked"))
            old, new = outgoing + ".tar", incoming + ".tar"
            self._ensure_intent()
            state = self.journal_observation()["state"]
            if state == "ready":
                _link(active, old, parked, old, self.snapshots[outgoing])
                checkpoint("outgoing_parked")
                state = self.observe()["state"]
            if state == "outgoing_parked":
                _remove_active_link(active, old, parked, old, self.snapshots[outgoing])
                checkpoint("active_slot_empty")
                state = self.observe()["state"]
            if state == "active_slot_empty":
                _link(staged, new, active, new, self.snapshots[incoming])
                checkpoint("published_pending_registry")
                state = self.observe()["state"]
            require(state == "published_pending_registry", "Unrecognized rotation state")
            return self.journal_observation()
        return self._locked(run)

    def restore_before(self, *, checkpoint=lambda state: None):
        """Restore old active inventory, retaining both staged/parked copies.

        This exercises a storage rollback only, not a client rollback,
        production registry rebind, or PostgreSQL restore.
        """
        def run():
            outgoing, incoming = self.plan["outgoing"], self.plan["incoming"]
            active, staged, parked = (self.fds[k] for k in ("active", "staged", "parked"))
            old, new = outgoing + ".tar", incoming + ".tar"
            self._ensure_intent()
            state = self.journal_observation()["state"]
            if state == "published_pending_registry":
                _remove_active_link(active, new, staged, new, self.snapshots[incoming])
                checkpoint("active_slot_empty")
                state = self.observe()["state"]
            if state == "active_slot_empty":
                _link(parked, old, active, old, self.snapshots[outgoing])
                checkpoint("outgoing_parked")
                state = self.observe()["state"]
            require(state in ("ready", "outgoing_parked"), "Unrecognized restore state")
            require(set(self._observe("active")) == set(self.plan["before"]),
                    "Old inventory not restored")
            return {"state": "old_inventory_restored",
                    "outgoing_parked": bool(self._observe("parked")),
                    "incoming_staged": bool(self._observe("staged")),
                    "production_authorized": False}
        return self._locked(run)

    def finalize(self, *, binding, control, disposition, checkpoint=lambda state: None):
        """Close the isolated rehearsal only, after exact terminal re-observation."""
        def run():
            fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                return finish_rehearsal(fd, self.plan, self.snapshots,
                    active=self._observe("active"), staged=self._observe("staged"),
                    parked=self._observe("parked"), registry_fingerprint=binding,
                    control=control, disposition=disposition, checkpoint=checkpoint)
            finally:
                os.close(fd)
        return self._locked(run)
