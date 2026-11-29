#!/usr/bin/env python3
"""Resumable, no-replace managed artifact staging and additive publication.

No active bundle can be removed or replaced. A full store is a hard stop for
publication, not staging. The current reviewed registry is the sole authority
for artifact identity; this command never changes registry or release control.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
from pathlib import Path
import shutil
import stat
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "backend"))

from clientflow_release_format.constants import MAX_BUNDLE_BYTES  # noqa: E402
from clientflow_release_format.crypto import sha256_fd  # noqa: E402
from scripts.audit_clientflow_release_retention import inspect_store, RESERVED_FREE_BYTES  # noqa: E402
from scripts.publish_clientflow_release import (  # noqa: E402
    _open_secure_directory, _open_published_file,
)
from scripts.verify_clientflow_managed_archive import verify_download  # noqa: E402
from scripts.clientflow_rotation_runtime_fence import require_no_pending_rotation  # noqa: E402
from service1.clientflow_managed_release_registry import load_registry, release_record  # noqa: E402
from service1.clientflow_release_artifacts import _artifact_root  # noqa: E402
from service1.clientflow_release_security_policy import require_centrally_eligible_release  # noqa: E402

STAGING = ".managed-publication"
CAPACITY = 3


class PublicationDenied(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise PublicationDenied(reason)


def assert_directory(path, fd):
    a, b = path.stat(follow_symlinks=False), os.fstat(fd)
    require(stat.S_ISDIR(a.st_mode) and (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino),
            "Directory identity changed")


def secure_stage(root, root_fd):
    created = False
    try:
        os.mkdir(STAGING, mode=0o700, dir_fd=root_fd)
        created = True
    except FileExistsError:
        pass
    path = root / STAGING
    fd = _open_secure_directory(path)
    try:
        info = os.fstat(fd)
        assert_directory(root, root_fd)
        assert_directory(path, fd)
        require(info.st_dev == os.fstat(root_fd).st_dev, "Staging must share the store filesystem")
        # Linux inherits the parent's setgid bit even when mkdir requests 0700.
        # Only normalize a newly created, empty, operator-owned inode under the
        # caller's exclusive store lock. Never chmod an existing staging area.
        if created and info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == 0o2700:
            require(not os.listdir(fd), "New staging directory is not empty")
            os.fchmod(fd, 0o700)
            info = os.fstat(fd)
        require(info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == 0o700,
                "Staging directory must be private and operator-owned")
        if created:
            os.fsync(fd)
            os.fsync(root_fd)
        return path, fd
    except Exception:
        os.close(fd)
        raise


def identity(fd):
    return sha256_fd(fd, max_bytes=MAX_BUNDLE_BYTES)


def check_bytes(directory_fd, name, snapshot):
    fd = _open_published_file(directory_fd, name)
    try:
        require(identity(fd) == (snapshot["bundle_size"], snapshot["bundle_sha256"]),
                "Artifact bytes differ from approved registration")
        return fd
    except Exception:
        os.close(fd)
        raise


def inventory(root, root_fd, registry):
    assert_directory(root, root_fd)
    store = inspect_store(root)
    rows = store["protected_latest"] + store["older_review_only"]
    require(not store["invalid_artifacts"] and len(rows) == store["approved_count"],
            "Store inventory incomplete")
    result = set()
    for row in rows:
        rid = row["release_id"]
        snap = release_record(registry, rid)["snapshot"]
        require(rid not in result and row["sha256"] == snap["bundle_sha256"]
                and row["size_bytes"] == snap["bundle_size"]
                and row["version"] == snap["target_version"]
                and row["release_sequence"] == snap["target_release_sequence"]
                and row["approval_reference"] == snap["release_approval_reference"]
                and row["source_commit"] == snap["source_commit"], "Store registration mismatch")
        result.add(rid)
    assert_directory(root, root_fd)
    return result


def ensure_ready(stage, stage_fd, row, source):
    snap = row["snapshot"]
    rid = snap["target_release_id"]
    ready, partial = rid + ".ready", rid + ".partial"
    try:
        fd = check_bytes(stage_fd, ready, snap)
    except FileNotFoundError:
        pass
    else:
        try:
            verify_download(stage / ready, row)
            # A crash after linking ready but before unlinking partial leaves
            # two names for the same verified inode. Remove only that alias.
            try:
                leftover = os.stat(partial, dir_fd=stage_fd, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                pinned = os.fstat(fd)
                require(stat.S_ISREG(leftover.st_mode)
                        and (leftover.st_dev, leftover.st_ino) == (pinned.st_dev, pinned.st_ino),
                        "Unexpected partial beside verified ready")
                os.unlink(partial, dir_fd=stage_fd)
                os.fsync(stage_fd)
            return ready, True
        finally:
            os.close(fd)

    require(source is not None, "No verified staged package; provide the approved TAR")
    require(source.is_absolute(), "Source TAR must be an absolute path")
    verify_download(source, row)
    src = os.open(source, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        require(identity(src) == (snap["bundle_size"], snap["bundle_sha256"]),
                "Source changed after verification")
        # Only the deterministic, private partial file is restart-cleaned.
        # A ready file, public artifact or unrelated filename is never removed.
        try:
            old = os.stat(partial, dir_fd=stage_fd, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            require(stat.S_ISREG(old.st_mode) and old.st_uid == os.geteuid()
                    and old.st_nlink == 1, "Unsafe interrupted staging file")
            os.unlink(partial, dir_fd=stage_fd)
            os.fsync(stage_fd)
        space = os.fstatvfs(stage_fd)
        require(space.f_bavail * space.f_frsize >= snap["bundle_size"] + RESERVED_FREE_BYTES,
                "Insufficient staging space and reserve")
        fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o644, dir_fd=stage_fd)
        try:
            with os.fdopen(fd, "wb") as target, os.fdopen(os.dup(src), "rb") as source_stream:
                shutil.copyfileobj(source_stream, target, length=1024 * 1024)
                target.flush()
                os.fsync(target.fileno())
            require(identity(src) == (snap["bundle_size"], snap["bundle_sha256"]),
                    "Source changed while staging")
            staged = check_bytes(stage_fd, partial, snap)
            os.close(staged)
            assert_directory(stage, stage_fd)
            verify_download(stage / partial, row)
            os.link(partial, ready, src_dir_fd=stage_fd, dst_dir_fd=stage_fd,
                    follow_symlinks=False)
            os.fsync(stage_fd)
        finally:
            os.unlink(partial, dir_fd=stage_fd)
            os.fsync(stage_fd)
        return ready, False
    finally:
        os.close(src)


def execute(root, registry, *, release_id, source=None, publish=False, qualification=False):
    """Serialize with existing publisher/pruner and preserve all active bytes."""
    row = release_record(registry, release_id)
    snap = row["snapshot"]
    require_centrally_eligible_release(release_id=release_id,
        release_sequence=snap["target_release_sequence"])
    require(type(publish) is bool and type(qualification) is bool, "Invalid publication mode")
    if qualification:
        from service1.clientflow_qualification_planning import registered_qualification
        _, target, _ = registered_qualification(registry)
        require(not publish and row == target, "Qualification is private staging only")
    else:
        require(release_id in registry["retained_release_ids"],
                "Only the reviewed retained contract may be staged")
    root_fd = _open_secure_directory(root)
    stage_fd = None
    try:
        fcntl.flock(root_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        require_no_pending_rotation(root)
        current = inventory(root, root_fd, registry)
        desired = set(registry["retained_release_ids"])
        require(len(current) <= CAPACITY, "Unexpected active store capacity")
        if qualification:
            require(current == desired and len(current) == CAPACITY, "Qualification requires exact retained store")
        if release_id in current:
            return report(release_id, current, desired, "already_published", False)
        stage, stage_fd = secure_stage(root, root_fd)
        ready, resumed = ensure_ready(stage, stage_fd, row, source)
        if not publish:
            result = report(release_id, current, desired, "staged", resumed)
            if qualification:
                result.update(qualification_only=True, public_artifact_created=False,
                              ordinary_store_unchanged=True)
            return result
        # A full store or a historical extra needs a separate reviewed rotation.
        # Never silently remove an old artifact to create a free slot.
        require(current <= desired and len(current) < CAPACITY,
                "Rotation required; staging preserved, no active package removed")
        require_centrally_eligible_release(release_id=release_id,
            release_sequence=snap["target_release_sequence"])
        require(inventory(root, root_fd, registry) == current, "Store changed during staging")
        assert_directory(stage, stage_fd)
        ready_fd = check_bytes(stage_fd, ready, snap)
        try:
            name = release_id + ".tar"
            os.link(ready, name, src_dir_fd=stage_fd, dst_dir_fd=root_fd,
                    follow_symlinks=False)
            os.fsync(root_fd)
            final_fd = check_bytes(root_fd, name, snap)
            try:
                a, b = os.fstat(ready_fd), os.fstat(final_fd)
                require((a.st_dev, a.st_ino) == (b.st_dev, b.st_ino),
                        "Published inode differs from staged artifact")
            finally:
                os.close(final_fd)
            after = inventory(root, root_fd, registry)
            require(after == current | {release_id}, "Unexpected post-publication inventory")
            # The active link was fsynced and reverified. A redundant ready
            # hardlink must not pin the inode forever after later rotation.
            active_now = os.stat(name, dir_fd=root_fd, follow_symlinks=False)
            ready_now = os.stat(ready, dir_fd=stage_fd, follow_symlinks=False)
            pinned = os.fstat(ready_fd)
            require((active_now.st_dev, active_now.st_ino) ==
                    (ready_now.st_dev, ready_now.st_ino) ==
                    (pinned.st_dev, pinned.st_ino), "Publication alias changed")
            os.unlink(ready, dir_fd=stage_fd)
            os.fsync(stage_fd)
            return report(release_id, after, desired, "published", resumed)
        finally:
            os.close(ready_fd)
    finally:
        if stage_fd is not None:
            os.close(stage_fd)
        os.close(root_fd)


def report(release_id, current, desired, state, resumed):
    return {"release_id": release_id, "state": state, "resumed": resumed,
            "active_release_ids": sorted(current), "desired_release_ids": sorted(desired),
            "rotation_required": bool(current - desired),
            "store_matches_registry": current == desired,
            "active_artifact_removed": False, "deletion_authorized": False,
            "deployment_authorized": False, "promotion_authorized": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release-id", required=True)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--publish", action="store_true",
                        help="Explicit additive publication into a free registered slot")
    parser.add_argument("--qualification", action="store_true",
                        help="Stage the one preregistered future qualification privately; never publish")
    args = parser.parse_args()
    try:
        result = execute(_artifact_root(), load_registry(), release_id=args.release_id,
                         source=args.source, publish=args.publish, qualification=args.qualification)
        print(json.dumps(result, indent=2, sort_keys=True))
        print("PHASE_69_MANAGED_PUBLICATION=PASS")
        return 0
    except Exception as exc:
        print("PHASE_69_MANAGED_PUBLICATION=STOP:" + type(exc).__name__, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
