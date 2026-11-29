"""Bounded browser backup of the deployed source, local DB and retained TARs.

No GitHub access at runtime, no environment/secret export, no live-store
writes, no production restore. A temporary ZIP is prepared before delivery.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import zipfile

from sqlalchemy import text
from .clientflow_backup_contract import CONTROL_SQL, profile, require
from .clientflow_managed_release_registry import load_registry, release_record
from .clientflow_qualification_artifact import open_qualification_artifact
from .clientflow_release_artifacts import _artifact_root
from .db import engine

SOURCE = Path("/opt/display-backup-source")
ROOT = Path("/opt/display")
MOUNT = Path("/var/data/clientflow-release-artifacts")
SOCKET = Path("/run/display-postgres")
PINS = ("backend/service1/clientflow_release_catalog.json",
        "backend/service1/clientflow_managed_release_registry.json",
        "backend/service1/clientflow_release_security_policy.json")
SCHEMA = "planiq-display-backup-zip-v1"
MAX_DUMP = 256 * 1024**2
MAX_SOURCE = 128 * 1024**2
MAX_TOTAL = 1536 * 1024**2
MAX_PRE_ROTATION_TOTAL = 1792 * 1024**2
CHUNK = 1024**2
SHA = re.compile(r"[a-f0-9]{64}")


def open_regular(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and not info.st_mode & 0o022
                and info.st_uid in {0, os.geteuid()}, "UNSAFE_FILE")
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise


def identity(path, limit):
    h = hashlib.sha256()
    size = 0
    with open_regular(path) as source:
        for chunk in iter(lambda: source.read(CHUNK), b""):
            size += len(chunk)
            require(size <= limit, "SIZE_LIMIT")
            h.update(chunk)
    return {"size": size, "sha256": h.hexdigest()}


def source_metadata():
    require(ROOT.is_dir() and SOCKET.is_dir() and MOUNT.is_dir()
            and os.environ.get("RENDER") == "true", "NOT_RENDER_LOCAL_POSTGRES")
    commit = os.environ.get("RENDER_GIT_COMMIT", "")
    require(re.fullmatch(r"[a-f0-9]{40}", commit), "COMMIT_MISSING")
    with open_regular(SOURCE / "source.json") as f:
        meta = json.loads(f.read(4096))
    require(meta["commit"] == commit and SHA.fullmatch(meta["sha256"])
            and type(meta["size"]) is int and 0 < meta["size"] <= MAX_SOURCE,
            "SOURCE_METADATA")
    require(identity(SOURCE / "repo.zip", MAX_SOURCE) ==
            {"size": meta["size"], "sha256": meta["sha256"]}, "SOURCE_BYTES")
    with zipfile.ZipFile(SOURCE / "repo.zip") as z:
        require(z.comment == commit.encode() and len(z.infolist()) == meta["file_count"],
                "SOURCE_COMMIT")
        for path in PINS:
            require(hashlib.sha256(z.read(path)).hexdigest() ==
                    identity(ROOT / path, MAX_SOURCE)["sha256"], "SOURCE_POLICY_MISMATCH")
    return meta


def control():
    require(engine.dialect.name == "postgresql", "POSTGRES_REQUIRED")
    with engine.connect() as conn:
        with conn.begin():
            conn.execute(text("SET TRANSACTION READ ONLY"))
            conn.execute(text("SET LOCAL statement_timeout = '15s'"))
            return conn.execute(text(CONTROL_SQL)).scalar_one()


@contextmanager
def database_snapshot():
    """Bind the policy read and logical dump to one PostgreSQL MVCC snapshot."""
    require(engine.dialect.name == "postgresql", "POSTGRES_REQUIRED")
    with engine.connect() as conn:
        with conn.begin():
            conn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
            conn.execute(text("SET LOCAL statement_timeout = '15s'"))
            observed = conn.execute(text(CONTROL_SQL)).scalar_one()
            snapshot = conn.execute(text("SELECT pg_export_snapshot()")).scalar_one()
            require(isinstance(snapshot, str) and re.fullmatch(r"[0-9A-Fa-f]+-[0-9A-Fa-f]+-[0-9]+", snapshot),
                    "SNAPSHOT_ID")
            yield observed, snapshot


def dump_database(path, snapshot):
    # Peer-auth only. prlimit caps the file even if the DB grows during capture.
    require(isinstance(snapshot, str) and re.fullmatch(r"[0-9A-Fa-f]+-[0-9A-Fa-f]+-[0-9]+", snapshot),
            "SNAPSHOT_ID")
    # pg_dump needs no application credentials in its process environment.
    env = {"PATH": os.defpath + ":/usr/lib/postgresql/18/bin", "LANG": "C.UTF-8"}
    env["PGCONNECT_TIMEOUT"] = "5"
    env["PGOPTIONS"] = "-c default_transaction_read_only=on -c statement_timeout=90000"
    with path.open("xb") as out:
        os.chmod(path, 0o600)
        result = subprocess.run(["prlimit", f"--fsize={MAX_DUMP}:{MAX_DUMP}", "--",
            "pg_dump", "--no-password", "--format=custom", "--no-owner", "--no-acl",
            "--host=/run/display-postgres", "--username=display_app", "--dbname=display",
            "--snapshot=" + snapshot],
            stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.DEVNULL,
            env=env, timeout=100, check=False)
        out.flush()
        os.fsync(out.fileno())
    require(result.returncode == 0, "PG_DUMP_FAILED")
    with open_regular(path) as f:
        require(f.read(5) == b"PGDMP", "PG_DUMP_HEADER")
    return identity(path, MAX_DUMP)


def add_stream(z, name, source, expected, limit):
    # Hash the actual bytes copied to ZIP, not a stale path observation.
    h = hashlib.sha256()
    size = 0
    with z.open(name, "w", force_zip64=True) as target:
        for chunk in iter(lambda: source.read(CHUNK), b""):
            size += len(chunk)
            require(size <= limit, "FILE_SIZE_LIMIT")
            h.update(chunk)
            target.write(chunk)
    actual = {"size": size, "sha256": h.hexdigest()}
    require(actual == expected, "FILE_CHANGED_OR_CORRUPT")
    return actual


def add_file(z, name, path, expected, limit):
    with open_regular(path) as source:
        return add_stream(z, name, source, expected, limit)


def require_closed_qualification_window():
    require(os.environ.get("CLIENTFLOW_QUALIFICATION_ENABLED", "0") == "0",
            "QUALIFICATION_WINDOW_OPEN")


def require_no_rotation_journal():
    # Match the runtime fence: any entry, including a symlink, is unresolved.
    try:
        (MOUNT / ".clientflow-rotation-pending.json").lstat()
    except FileNotFoundError:
        return
    require(False, "ROTATION_JOURNAL_PENDING")


def add_json(z, name, obj):
    raw = json.dumps(obj, sort_keys=True, indent=2).encode()
    z.writestr(name, raw)
    return {"size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


def prepare():
    """Return owned temp directory, complete ZIP path and filename.

    The caller owns cleanup. Persistent mount is only read and flocked.
    The dump is a consistent PostgreSQL snapshot; no cross-store atomic
    snapshot or restore proof is asserted.
    """
    meta = source_metadata()
    registry = load_registry()
    catalog = json.loads((ROOT / PINS[0]).read_bytes())
    before = control()
    p, rows = profile(registry, catalog, before, include_private_qualification=True)
    private = p.get("qualification_artifact")
    if private:
        require_closed_qualification_window()
    total = (sum(size for _, size in rows.values()) + (private["size"] if private else 0)
             + meta["size"] + 2 * MAX_DUMP + 64*1024**2)
    require(total <= (MAX_PRE_ROTATION_TOTAL if private else MAX_TOTAL), "BACKUP_SIZE_LIMIT")
    root = _artifact_root()
    require(root == MOUNT / "store" and root.resolve() == root, "STORE_PATH")
    parent = Path("/tmp").resolve()
    require(parent.stat().st_dev != MOUNT.stat().st_dev
            and shutil.disk_usage(parent).free >= total, "TEMP_CAPACITY")
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    temp = None
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        require_no_rotation_journal()
        require({n for n in os.listdir(fd) if n.endswith(".tar")} == set(rows), "STORE_INVENTORY")
        temp = tempfile.TemporaryDirectory(prefix="display-browser-backup-", dir=parent)
        folder = Path(temp.name)
        dump = folder / "database.pgdump"
        with database_snapshot() as (observed, snapshot):
            require(observed == before, "POLICY_CHANGED_BEFORE_SNAPSHOT")
            db = dump_database(dump, snapshot)
        path = folder / "backup.zip"
        files = {}
        stamp = datetime.now(timezone.utc)
        with zipfile.ZipFile(path, "x", compression=zipfile.ZIP_STORED, allowZip64=True) as z:
            files["repo.zip"] = add_file(z, "repo.zip", SOURCE / "repo.zip",
                {"size": meta["size"], "sha256": meta["sha256"]}, MAX_SOURCE)
            files["capture/database.pgdump"] = add_file(z, "capture/database.pgdump", dump, db, MAX_DUMP)
            release_entries = []
            for name, (sha, size) in sorted(rows.items()):
                entry = "capture/releases/" + name
                files[entry] = add_file(z, entry, root / name,
                    {"size": size, "sha256": sha}, size)
                release_entries.append({"filename": name, "sha256": sha, "size": size})
            if private:
                # The canonical opener verifies the approved manifest, private
                # directory identity, file ownership and exact registered bytes.
                snapshot = release_record(registry, private["release_id"])["snapshot"]
                artifact, handle = open_qualification_artifact(snapshot)
                try:
                    expected = {"size": private["size"], "sha256": private["sha256"]}
                    require((artifact.bundle_size, artifact.bundle_sha256) ==
                            (expected["size"], expected["sha256"]), "QUALIFICATION_BYTES")
                    entry = "qualification/" + private["filename"]
                    files[entry] = add_stream(z, entry, handle, expected, private["size"])
                finally:
                    handle.close()
                require_closed_qualification_window()
            require_no_rotation_journal()
            require(control() == before and
                    {n for n in os.listdir(fd) if n.endswith(".tar")} == set(rows), "POLICY_CHANGED")
            current = root.stat(follow_symlinks=False)
            held = os.fstat(fd)
            require((current.st_dev, current.st_ino) == (held.st_dev, held.st_ino), "STORE_CHANGED")
            capture = {"schema": "planiq-display-62b-backup-staging-v1",
                "captured_utc": stamp.isoformat(),
                "db": {"filename": "database.pgdump", "format": "pg_dump_custom", **db},
                "releases": release_entries, "stable_release_id": p["stable_release_id"],
                "stable_sha256": rows[p["stable_release_id"] + ".tar"][0],
                "independent_device_observed": True, "backup_offsite_verified": False,
                "backup_restored_to_isolated_postgres": False, "database_cutover_authorized": False,
                "deployment_authorized": False}
            files["capture/manifest.json"] = add_json(z, "capture/manifest.json", capture)
            backup = {"schema": SCHEMA, "commit": meta["commit"], "control": before,
                "source_pins": {name: identity(ROOT / name, MAX_SOURCE)["sha256"] for name in PINS},
                "capture_manifest_sha256": files["capture/manifest.json"]["sha256"],
                "cross_store_atomic_snapshot_verified": False,
                "database_policy_snapshot_bound": True}
            if private:
                backup["qualification_artifact"] = private
            files["backup.json"] = add_json(z, "backup.json", backup)
            add_json(z, "bundle.json", {"schema": SCHEMA, "commit": meta["commit"], "files": files,
                "encrypted": False, "server_secrets_exported": False, "production_restore_authorized": False})
        path.chmod(0o600)
        with open_regular(path) as output:
            os.fsync(output.fileno())
        dump.unlink()
        with zipfile.ZipFile(path) as z:
            require(set(z.namelist()) == set(files) | {"bundle.json"} and z.testzip() is None,
                    "ZIP_VERIFY")
        name = "PlanIQ-Display-" + p["stable_release_id"] + "-" + stamp.strftime("%Y%m%d-%H%M%SZ") + ".zip"
        return temp, path, name
    except BaseException:
        if temp is not None:
            temp.cleanup()
        raise
    finally:
        os.close(fd)
