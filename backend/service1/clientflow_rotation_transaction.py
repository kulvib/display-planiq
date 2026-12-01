"""Persistent descriptor-bound rotation engine, not a production entrypoint.

The future startup coordinator must verify the live database, archive/backup
evidence and deployed registry under its authority locks. This module owns
mount/store locks and durable file transitions only. No CLI, HTTP route,
production startup override, registry write or removal of the final byte copy.
"""
from __future__ import annotations

from contextlib import ExitStack
from copy import deepcopy
import fcntl
import os
from pathlib import Path
import stat

from clientflow_release_format.constants import MAX_BUNDLE_BYTES
from clientflow_release_format.crypto import sha256_fd
from .clientflow_rotation_filesystem import RID, require, _verify, _link, _remove_active_link
from .clientflow_rotation_journal import (
    canonical, completion_present, create_intent, finish_rehearsal, intent_document, present, read_exact,
)
from .clientflow_rotation_planning import fingerprint, reconcile_rotation

WORKSPACE = ".clientflow-rotation-work"
RECEIPT_SCHEMA = "clientflow-rotation-filesystem-completion-v1"
RESERVE = 64 * 1024 * 1024
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def inode(info):
    return info.st_dev, info.st_ino


def checked_directory(fd, *, owner, private=False):
    info = os.fstat(fd)
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == owner
            and not info.st_mode & 0o022, "Unsafe rotation directory")
    if private:
        require(stat.S_IMODE(info.st_mode) == 0o700, "Rotation workspace must be private")
    return info


def verify_mount_lock(path, fd):
    """Verify inode and inherited exclusive lock, without trusting permissions."""
    info = os.fstat(fd)
    current = path.stat(follow_symlinks=False)
    require(stat.S_ISDIR(current.st_mode) and inode(current) == inode(info),
            "Inherited mount identity differs")
    independent = os.open(path, DIR_FLAGS)
    try:
        try:
            fcntl.flock(independent, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            pass
        else:
            raise ValueError("Entrypoint does not hold mount lock")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return info
    finally:
        os.close(independent)


def verify_inherited_mount(path, fd, *, require_owner=True):
    """Reuse entrypoint lock; actual rotation requires secure effective-UID ownership."""
    require(type(require_owner) is bool, "Invalid mount ownership policy")
    info = verify_mount_lock(path, fd)
    return checked_directory(fd, owner=os.geteuid() if require_owner else info.st_uid)


class PersistentRotation:
    """Open an existing mount and acquire its exclusive runtime/store fences.

    The caller supplies a reviewed plan (not a journal-derived plan) and an
    authority context factory. Enter it after acquiring mount/store locks;
    it must hold the PostgreSQL authority transaction until context exit.
    Its observer returns the exact deployed registry and closed stable control.
    This is a filesystem contract, not proof that the callback is production
    authority. Startup integration is deliberately not enabled here.

    Unlike the temporary rehearsal this context never removes its workspace
    on exit. Each interrupted operation can be re-opened by a new process.
    """
    def __init__(self, mount: Path, plan, *, authority_scope, artifact_owner=None,
                 inherited_mount_fd=None):
        require(isinstance(mount, Path) and mount.is_absolute(), "Absolute mount required")
        require(callable(authority_scope), "Independent authority scope required")
        self.mount = mount
        self.plan = deepcopy(plan)
        self.snapshots = deepcopy(plan["rotation_snapshots"])
        self.intent = intent_document(self.plan, self.snapshots)
        self.authority_scope = authority_scope
        self.authority = None
        self.artifact_owner = os.geteuid() if artifact_owner is None else artifact_owner
        require(type(self.artifact_owner) is int and self.artifact_owner >= 0
                and (os.geteuid() == 0 or self.artifact_owner == os.geteuid()),
                "Invalid artifact ownership")
        self.owners = {0, self.artifact_owner}
        require(inherited_mount_fd is None or
                (type(inherited_mount_fd) is int and inherited_mount_fd >= 3),
                "Invalid inherited mount descriptor")
        self.inherited_mount_fd = inherited_mount_fd
        self.stack = None
        self.fds = {}
        self.links = {}

    def _open(self, key, path, *, parent=None, owner, private=False, create=False):
        if create:
            try:
                os.mkdir(path, mode=0o700, dir_fd=parent)
            except FileExistsError:
                pass
            else:
                os.fsync(parent)
        fd = os.open(path, DIR_FLAGS, dir_fd=parent)
        self.stack.callback(os.close, fd)
        info = checked_directory(fd, owner=owner, private=private)
        self.fds[key] = fd
        self.links[key] = (path, parent, inode(info))
        return fd

    def __enter__(self):
        require(self.stack is None, "Rotation workspace already open")
        self.stack = ExitStack()
        try:
            if self.inherited_mount_fd is None:
                mount = self._open("mount", self.mount, owner=os.geteuid())
                fcntl.flock(mount, fcntl.LOCK_EX | fcntl.LOCK_NB)
            else:
                mount = os.dup(self.inherited_mount_fd)
                self.stack.callback(os.close, mount)
                info = verify_inherited_mount(self.mount, mount)
                self.fds["mount"] = mount
                self.links["mount"] = (self.mount, None, inode(info))
            active = self._open("active", "store", parent=mount, owner=self.artifact_owner)
            fcntl.flock(active, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.authority = self.stack.enter_context(self.authority_scope())
            require(callable(self.authority), "Missing locked authority observer")
            self._assert_authority()
            # An unrelated or tampered pending marker must not permit even
            # private staging or creation of a different workspace.
            if present(mount):
                read_exact(mount, self.intent)
            work = self._open("work", WORKSPACE, parent=mount, owner=os.geteuid(),
                              private=True, create=True)
            operation = self._open("operation", fingerprint(self.plan), parent=work,
                                   owner=os.geteuid(), private=True, create=True)
            for name in ("staged", "parked"):
                self._open(name, name, parent=operation, owner=os.geteuid(),
                           private=True, create=True)
            self._check_links()
            return self
        except BaseException:
            self.__exit__(None, None, None)
            raise

    def __exit__(self, *_):
        if self.stack is not None:
            self.stack.close()
        self.stack = None
        self.authority = None
        self.fds.clear()
        self.links.clear()

    def _check_links(self):
        require(self.stack is not None, "Rotation workspace is closed")
        require(len({inode(os.fstat(fd)) for fd in self.fds.values()}) == len(self.fds),
                "Aliased rotation directories")
        device = os.fstat(self.fds["mount"]).st_dev
        for key, (name, parent, expected) in self.links.items():
            current = os.stat(name, dir_fd=parent, follow_symlinks=False)
            info = checked_directory(self.fds[key],
                owner=self.artifact_owner if key == "active" else os.geteuid(),
                private=key not in ("mount", "active"))
            require(stat.S_ISDIR(current.st_mode) and inode(current) == inode(info) == expected
                    and info.st_dev == device, "Rotation directory replaced or cross-device")

    def _assert_authority(self, expected_binding=None):
        self._check_links()
        state = self.authority()
        require(isinstance(state, dict) and set(state) == {"registry_fingerprint", "control"},
                "Missing independent authority observation")
        binding = state["registry_fingerprint"]
        require(binding in (self.plan["current_registry_fingerprint"],
                            self.plan["proposed_registry_fingerprint"])
                and (expected_binding is None or binding == expected_binding),
                "Runtime registry changed or unknown")
        stable = self.plan["stable_release_id"]
        expected = dict(stable_release_id=stable,
            stable_bundle_sha256=self.snapshots[stable]["bundle_sha256"],
            revision=self.plan["control_revision"], cutover_enabled=False,
            fleet_open=False, fresh_install_open=False)
        require(canonical(state["control"]) == canonical(expected), "Closed authority changed")
        return binding, expected

    def _observe(self, area):
        self._check_links()
        fd = self.fds[area]
        result = {}
        for name in os.listdir(fd):
            if area == "active" and name == ".managed-publication":
                # Qualification evidence is not an ordinary retained TAR.
                # Preserve it untouched; its retirement requires separate proof.
                auxiliary = os.open(name, DIR_FLAGS, dir_fd=fd)
                try:
                    info = checked_directory(auxiliary, owner=self.artifact_owner, private=True)
                    require(info.st_dev == os.fstat(fd).st_dev, "Unsafe qualification directory")
                finally:
                    os.close(auxiliary)
                continue
            require(name.endswith(".tar") and RID.fullmatch(name[:-4]),
                    "Unexpected rotation filename")
            rid = name[:-4]
            require(rid in self.snapshots, "Unknown rotation artifact")
            snap = self.snapshots[rid]
            _verify(fd, name, snap, owners=self.owners)
            result[rid] = snap
        return result

    def _observations(self):
        return {area: self._observe(area) for area in ("active", "staged", "parked")}

    def observe(self):
        binding, _ = self._assert_authority()
        observed = self._observations()
        if present(self.fds["mount"]):
            read_exact(self.fds["mount"], self.intent)
        # When the new registry is already loaded but the store is incomplete,
        # classify the prepublication filesystem using the old transition.
        # This is not a claim that the old registry is deployed.
        old = self.plan["current_registry_fingerprint"]
        state = reconcile_rotation(self.plan, **observed, registry_fingerprint=old)
        return {**state, "runtime_registry_fingerprint": binding,
                "pending_intent": present(self.fds["mount"]),
                "completion_present": completion_present(self.fds["mount"], self.plan),
                "startup_clearance_authorized": False}

    def stage_from(self, source: Path):
        """Copy the exact independently reviewed incoming bytes, no public link."""
        binding, _ = self._assert_authority()
        mount, stage = self.fds["mount"], self.fds["staged"]
        require(not present(mount) and not completion_present(mount, self.plan),
                "Cannot stage while rotation is pending or completed")
        require(set(self._observe("active")) == set(self.plan["before"])
                and not self._observe("parked"), "Staging requires exact initial inventory")
        rid = self.plan["incoming"]
        snap = self.snapshots[rid]
        name = rid + ".tar"
        partial = ".incoming.partial"
        # Recover only our deterministic, private incomplete copy. A linked
        # complete copy must be verified before an alias can be removed.
        names = set(os.listdir(stage))
        require(names <= {name, partial}, "Unknown staged files")
        if name in names:
            final = _verify(stage, name, snap, owners=self.owners)
            if partial in names:
                self._assert_authority(binding)
                require(_verify(stage, partial, snap, owners=self.owners) == final,
                        "Partial alias differs")
                _remove_active_link(stage, partial, stage, name, snap, owners=self.owners)
            return "already_staged"
        if partial in names:
            info = os.stat(partial, dir_fd=stage, follow_symlinks=False)
            require(stat.S_ISREG(info.st_mode) and info.st_uid in self.owners
                    and not info.st_mode & 0o022 and info.st_nlink == 1,
                    "Unsafe interrupted staging copy")
            self._assert_authority(binding)
            os.unlink(partial, dir_fd=stage)
            os.fsync(stage)
        require(isinstance(source, Path) and source.is_absolute(), "Absolute verified source required")
        src = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            expected = (snap["bundle_size"], snap["bundle_sha256"])
            require(sha256_fd(src, max_bytes=MAX_BUNDLE_BYTES) == expected, "Source digest mismatch")
            space = os.fstatvfs(stage)
            require(space.f_bavail * space.f_frsize >= snap["bundle_size"] + RESERVE,
                    "Insufficient staging space and reserve")
            out = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                          0o600, dir_fd=stage)
            with os.fdopen(out, "wb") as stream:
                if os.geteuid() == 0:
                    os.fchown(stream.fileno(), self.artifact_owner, -1)
                # The public link must be readable by the Display service.
                os.fchmod(stream.fileno(), 0o644)
                remaining = snap["bundle_size"]
                while remaining:
                    data = os.read(src, min(remaining, 1024 * 1024))
                    require(bool(data), "Source truncated")
                    stream.write(data)
                    remaining -= len(data)
                require(not os.read(src, 1), "Source grew")
                stream.flush()
                os.fsync(stream.fileno())
            require(sha256_fd(src, max_bytes=MAX_BUNDLE_BYTES) == expected,
                    "Source changed while staging")
            self._assert_authority(binding)
            _link(stage, partial, stage, name, snap, owners=self.owners)
            self._assert_authority(binding)
            _remove_active_link(stage, partial, stage, name, snap, owners=self.owners)
            return "staged"
        finally:
            os.close(src)

    def stage_from_prepared(self, independent_source: Path):
        """Reuse exact prepared candidate bytes under both filesystem/DB locks.

        The startup caller has freshly verified independent archive bytes.
        This method rehashes them and the private prepared file, then creates
        only a hardlink. No copy, chmod, unlink or new ordinary release name.
        Preserve the ready alias for recovery and later explicit retirement.
        """
        binding, _ = self._assert_authority(self.plan["proposed_registry_fingerprint"])
        require(self.plan.get("inventory_protocol") == "legacy_update_v1"
                and self.plan.get("qualified_retry_targets"),
                "Prepared reuse requires reviewed exact qualification retry")
        mount, stage, active = (self.fds[k] for k in ("mount", "staged", "active"))
        require(not present(mount) and not completion_present(mount, self.plan),
                "Cannot stage while rotation is pending or completed")
        require(set(self._observe("active")) == set(self.plan["before"])
                and not self._observe("parked"), "Staging requires exact initial inventory")
        rid = self.plan["incoming"]
        snap = self.snapshots[rid]
        name, ready = rid + ".tar", rid + ".ready"
        require(set(os.listdir(stage)) <= {name}, "Unknown prepared staging files")
        require(isinstance(independent_source, Path) and independent_source.is_absolute(),
                "Absolute verified source required")
        src = os.open(independent_source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            require(sha256_fd(src, max_bytes=MAX_BUNDLE_BYTES) ==
                    (snap["bundle_size"], snap["bundle_sha256"]), "Independent archive digest mismatch")
        finally:
            os.close(src)
        private = os.open(".managed-publication", DIR_FLAGS, dir_fd=active)
        try:
            info = checked_directory(private, owner=self.artifact_owner, private=True)
            require(info.st_dev == os.fstat(stage).st_dev, "Prepared directory on different device")
            require(set(os.listdir(private)) == {ready}, "Unexpected prepared inventory")
            identity = _verify(private, ready, snap, owners={self.artifact_owner})
            current = os.stat(".managed-publication", dir_fd=active, follow_symlinks=False)
            require(inode(current) == inode(info), "Prepared directory replaced")
            space = os.fstatvfs(stage)
            require(space.f_bavail * space.f_frsize >= RESERVE, "Insufficient staging reserve")
            already = name in os.listdir(stage)
            self._assert_authority(binding)
            _link(private, ready, stage, name, snap, owners={self.artifact_owner})
            require(_verify(stage, name, snap, owners={self.artifact_owner}) == identity
                    and inode(os.stat(".managed-publication", dir_fd=active, follow_symlinks=False)) == inode(info),
                    "Prepared staging identity changed")
            return "already_staged" if already else "prepared_alias_staged"
        finally:
            os.close(private)

    def recover(self, *, begin=False, checkpoint=lambda state: None):
        """Resume forward on the reviewed new binding; restore on old binding.

        Never infer registry identity from filenames. With no pending intent,
        a new transaction needs explicit begin and the new reviewed binding.
        A terminal receipt is idempotently rechecked, never overwritten.
        """
        require(type(begin) is bool, "Invalid begin decision")
        binding, control = self._assert_authority()
        mount = self.fds["mount"]
        old_binding = self.plan["current_registry_fingerprint"]
        forward = binding == self.plan["proposed_registry_fingerprint"]
        disposition = "forward" if forward else "restore"
        outgoing, incoming = self.plan["outgoing"], self.plan["incoming"]
        old, new = outgoing + ".tar", incoming + ".tar"
        active, staged, parked = (self.fds[k] for k in ("active", "staged", "parked"))
        obs = self._observations()
        state = reconcile_rotation(self.plan, **obs, registry_fingerprint=old_binding)["state"]
        if not present(mount) and not completion_present(mount, self.plan):
            require(begin and forward and state == "ready", "No authorized initial filesystem intent")
            create_intent(mount, self.intent)
            checkpoint("intent_durable")
        if present(mount):
            read_exact(mount, self.intent)
        def step(action, label):
            self._assert_authority(binding)
            read_exact(mount, self.intent)
            action()
            checkpoint(label)
            return reconcile_rotation(self.plan, **self._observations(),
                                      registry_fingerprint=old_binding)["state"]
        if not completion_present(mount, self.plan):
            if forward:
                if state == "ready":
                    state = step(lambda: _link(active, old, parked, old, self.snapshots[outgoing],
                                               owners=self.owners), "outgoing_parked")
                if state == "outgoing_parked":
                    state = step(lambda: _remove_active_link(active, old, parked, old,
                        self.snapshots[outgoing], owners=self.owners), "active_slot_empty")
                if state == "active_slot_empty":
                    state = step(lambda: _link(staged, new, active, new, self.snapshots[incoming],
                                               owners=self.owners), "published_pending_registry")
                require(state == "published_pending_registry", "Unknown forward state")
            else:
                if state == "published_pending_registry":
                    state = step(lambda: _remove_active_link(active, new, staged, new,
                        self.snapshots[incoming], owners=self.owners), "active_slot_empty")
                if state == "active_slot_empty":
                    state = step(lambda: _link(parked, old, active, old, self.snapshots[outgoing],
                                               owners=self.owners), "outgoing_parked")
                require(state in ("ready", "outgoing_parked"), "Unknown restore state")
        self._assert_authority(binding)
        result = finish_rehearsal(mount, self.plan, self.snapshots, **self._observations(),
            registry_fingerprint=binding, control=control, disposition=disposition,
            checkpoint=checkpoint, schema=RECEIPT_SCHEMA)
        self._assert_authority(binding)
        return {**result, "startup_clearance_authorized": False}
