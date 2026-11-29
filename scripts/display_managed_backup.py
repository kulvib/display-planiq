#!/usr/bin/env python3
"""Generic, unencrypted, private Display backup and isolated restore.

One ZIP for manual Dropbox upload. No secret export, production restore,
deployment, rotation or deletion authority. Run from a trusted source checkout.
"""
from __future__ import annotations

import argparse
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
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "scripts"))

from display_62b_backup_evidence import capture, _hash_regular, _safe_dir, _write_manifest  # noqa: E402
import display_recovery_68n as recovery  # noqa: E402
from service1.clientflow_managed_release_registry import load_registry, release_record as release_record  # noqa: E402
from service1.clientflow_backup_contract import BackupStop as BackupStop, require, profile, CONTROL_SQL  # noqa: E402

MOUNT = Path("/var/data/clientflow-release-artifacts")
SOCKET = Path("/run/display-postgres")
CATALOG = "backend/service1/clientflow_release_catalog.json"
REGISTRY = "backend/service1/clientflow_managed_release_registry.json"
SECURITY = "backend/service1/clientflow_release_security_policy.json"
PINS = (CATALOG, REGISTRY, SECURITY)
SHA = re.compile(r"[a-f0-9]{64}\Z")
COMMIT = re.compile(r"[a-f0-9]{40}\Z")
REMOTE = re.compile(r"/tmp/display-backup\.[a-zA-Z0-9]{10}/display-managed-[a-zA-Z0-9_]+\Z")
HOST = "srv-da3l7ojbc2fs73a9dih0@ssh.frankfurt.render.com"
SSH = ["-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=15"]
SCHEMA = "planiq-display-backup-zip-v1"
LIMIT = 16 * 1024**3
IMAGE = "postgres:18.4@sha256:a02db8cac496f15b094798a38254f14d6e00741f709360e5e00bb6668ea31636"


def json_object(raw):
    require(len(raw) <= 2_000_000, "JSON_SIZE")
    def unique(pairs):
        result = {}
        for key, value in pairs:
            require(key not in result, "DUPLICATE_JSON_KEY")
            result[key] = value
        return result
    obj = json.loads(raw, object_pairs_hook=unique)
    require(type(obj) is dict, "JSON_OBJECT")
    return obj


def source_pins():
    return {p: _hash_regular(ROOT / p)[0] for p in PINS}


def contract(control):
    return profile(load_registry(), json_object((ROOT / CATALOG).read_bytes()), control,
                   include_private_qualification=True)



def command(argv, *, data=None, timeout=3600):
    result = subprocess.run(argv, input=data, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, timeout=timeout, check=False,
        env={k: v for k, v in os.environ.items() if not k.startswith(("PG", "DOCKER_"))
             and k != "DATABASE_URL"})
    require(result.returncode == 0, "COMMAND_FAILED:" + Path(argv[0]).name)
    return result.stdout


def sql(query):
    return command(["gosu", "display_app", "psql", "-XAtq", "--no-password",
        "-v", "ON_ERROR_STOP=1", "-h", str(SOCKET), "-U", "display_app", "-d", "display",
        "-c", "BEGIN READ ONLY; SET LOCAL statement_timeout='15s'; " + query + " COMMIT;"]).strip()


def local_control():
    return json_object(sql(CONTROL_SQL))


def verify_store(rows):
    _safe_dir(MOUNT / "store")
    require({p.name for p in (MOUNT / "store").iterdir() if p.name.endswith(".tar")} == set(rows),
            "STORE_INVENTORY")
    for name, identity in rows.items():
        require(_hash_regular(MOUNT / "store" / name) == identity, "STORE_BYTES")


def verify_stage(stage, commit):
    _safe_dir(stage, private=True)
    meta = recovery.read_json(stage / "backup.json")
    require(meta["schema"] == SCHEMA and COMMIT.fullmatch(commit) and meta["commit"] == commit
            and meta["source_pins"] == source_pins()
            and meta["cross_store_atomic_snapshot_verified"] is False, "SOURCE_BINDING")
    p, rows = contract(meta["control"])
    private = p.get("qualification_artifact")
    require({item.name for item in stage.iterdir()} ==
            ({"capture", "backup.json", "qualification"} if private else {"capture", "backup.json"}),
            "STAGE_ENTRIES")
    require(meta.get("qualification_artifact") == private, "QUALIFICATION_METADATA")
    if private:
        folder = stage / "qualification"
        _safe_dir(folder, private=True)
        require({item.name for item in folder.iterdir()} == {private["filename"]}, "QUALIFICATION_INVENTORY")
        item = folder / private["filename"]
        info = item.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
                and not info.st_mode & 0o077, "QUALIFICATION_PRIVATE_FILE")
        require(_hash_regular(item) == (private["sha256"], private["size"]), "QUALIFICATION_BYTES")
    proof = recovery.verify_stage(stage / "capture", p, rows)
    require(proof["stage_manifest_sha256"] == meta["capture_manifest_sha256"], "CAPTURE_MANIFEST")
    return meta, p, rows


def capture_current(parent, commit):
    require(ROOT == Path("/opt/display") and os.geteuid() == 0 and SOCKET.is_dir()
            and COMMIT.fullmatch(commit) and os.environ.get("RENDER_GIT_COMMIT") == commit,
            "WRONG_HOST_OR_COMMIT")
    recovery.private_stage(parent)
    require(parent.stat().st_dev != MOUNT.stat().st_dev, "STAGING_ON_LIVE_DISK")
    control = local_control()
    p, rows = contract(control)
    require(not p.get("qualification_artifact"), "USE_BROWSER_PRE_ROTATION_BACKUP")
    size = sql("SELECT pg_database_size(current_database());")
    require(size.isdigit() and shutil.disk_usage(parent).free >= sum(n for _, n in rows.values())
            + int(size)*2 + 128*1024**2, "STAGING_CAPACITY")
    fd = os.open(MOUNT / "store", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    stage = None
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        verify_store(rows)
        stage = Path(tempfile.mkdtemp(prefix="display-managed-", dir=parent))
        sha, n = rows[p["stable_release_id"] + ".tar"]
        result = capture(MOUNT, stage, release_id=p["stable_release_id"],
                         expected_sha256=sha, expected_size=n)
        Path(result["stage"]).rename(stage / "capture")
        require(local_control() == control, "CONTROL_CHANGED")
        verify_store(rows)
        meta = {"schema": SCHEMA, "commit": commit, "control": control,
                "source_pins": source_pins(),
                "capture_manifest_sha256": _hash_regular(stage / "capture/manifest.json")[0],
                "cross_store_atomic_snapshot_verified": False}
        _write_manifest(stage / "backup.json", meta)
        verify_stage(stage, commit)
        return {"stage": str(stage), "manifest_sha256": _hash_regular(stage / "backup.json")[0],
                "capture_verified": True}
    except BaseException:
        if stage is not None:
            shutil.rmtree(stage)
        raise
    finally:
        os.close(fd)


def checkout_commit():
    commit = command(["git", "-C", str(ROOT), "rev-parse", "HEAD"]).decode().strip()
    require(COMMIT.fullmatch(commit) and not command(["git", "-C", str(ROOT), "status",
            "--porcelain", "--untracked-files=no"]).strip(), "TRUSTED_CLEAN_CHECKOUT_REQUIRED")
    return commit


def verify_repo_checkout(repo_zip, commit):
    """Validate all tracked files against trusted matching checkout, no extraction."""
    tracked = command(["git", "-C", str(ROOT), "ls-files", "-z"]).decode().split(chr(0))
    expected = {name for name in tracked if name}
    with zipfile.ZipFile(repo_zip) as archive:
        require(archive.comment == commit.encode() and len(archive.infolist()) == len(expected)
                and set(archive.namelist()) == expected, "REPO_INVENTORY")
        for info in archive.infolist():
            path = ROOT / info.filename
            sha, size = _hash_regular(path)
            require(info.file_size == size, "REPO_FILE_SIZE")
            digest = hashlib.sha256()
            with archive.open(info) as source:
                while chunk := source.read(1024**2):
                    digest.update(chunk)
            require(digest.hexdigest() == sha, "REPO_FILE_HASH")


def entries(rows, p=None):
    names = {"repo.zip", "backup.json", "capture/manifest.json", "capture/database.pgdump",
             *("capture/releases/" + n for n in rows)}
    private = (p or {}).get("qualification_artifact")
    if private:
        names.add("qualification/" + private["filename"])
    return names


def extract_verified(archive_path, destination, commit):
    """No extractall, no symlinks, no paths from an untrusted manifest."""
    _safe_dir(destination, private=True)
    require(not list(destination.iterdir()), "DESTINATION_NOT_EMPTY")
    with zipfile.ZipFile(archive_path) as z:
        infos = z.infolist()
        names = {i.filename for i in infos}
        require(len(infos) == len(names) and len(names) in {8, 9} and
                all(i.compress_type == zipfile.ZIP_STORED and not i.flag_bits & 1
                    and not i.is_dir() and 0 < i.file_size <= LIMIT
                    and stat.S_IFMT(i.external_attr >> 16) in (0, stat.S_IFREG)
                    for i in infos) and sum(i.file_size for i in infos) <= LIMIT, "ZIP_INVENTORY")
        require("bundle.json" in names and z.getinfo("bundle.json").file_size <= 2_000_000
                and "backup.json" in names and z.getinfo("backup.json").file_size <= 65536,
                "MANIFEST_SIZE")
        manifest = json_object(z.read("bundle.json"))
        meta = json_object(z.read("backup.json"))
        require(manifest["schema"] == SCHEMA and manifest["commit"] == meta["commit"] == commit
                and meta["source_pins"] == source_pins(), "BUNDLE_IDENTITY")
        p, rows = contract(meta["control"])
        require(meta.get("qualification_artifact") == p.get("qualification_artifact"), "QUALIFICATION_METADATA")
        expected = entries(rows, p)
        require(names == expected | {"bundle.json"} and set(manifest["files"]) == expected,
                "EXACT_ZIP_ENTRIES")
        require(shutil.disk_usage(destination).free >= sum(i.file_size for i in infos) + 64*1024**2,
                "LOCAL_CAPACITY")
        for name in sorted(expected):
            identity = manifest["files"][name]
            info = z.getinfo(name)
            require(type(identity["size"]) is int and identity["size"] == info.file_size
                    and SHA.fullmatch(identity["sha256"]), "FILE_IDENTITY")
            path = destination / name
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            h = hashlib.sha256()
            with os.fdopen(fd, "wb") as target, z.open(info) as source:
                while block := source.read(1024*1024):
                    h.update(block)
                    target.write(block)
                target.flush()
                os.fsync(target.fileno())
            require(h.hexdigest() == identity["sha256"], "ZIP_HASH")
    with zipfile.ZipFile(destination / "repo.zip") as repo:
        require(repo.comment == commit.encode() and repo.testzip() is None, "REPO_ZIP")
    # Keep the stage layout exact; repo is outside the recovery stage.
    stage = destination / "stage"
    stage.mkdir(mode=0o700)
    for name in ("backup.json", "capture"):
        (destination / name).rename(stage / name)
    if p.get("qualification_artifact"):
        (destination / "qualification").rename(stage / "qualification")
    verify_stage(stage, commit)
    return stage


def pack(stage, repo_zip, output, commit):
    _, p, rows = verify_stage(stage, commit)
    require(output.suffix == ".zip" and not output.exists(), "OUTPUT_EXISTS_OR_FORMAT")
    paths = {name: (repo_zip if name == "repo.zip" else stage / name) for name in entries(rows, p)}
    manifest = {"schema": SCHEMA, "commit": commit, "files": {},
                "encrypted": False, "server_secrets_exported": False,
                "production_restore_authorized": False}
    for name, path in paths.items():
        sha, size = _hash_regular(path)
        manifest["files"][name] = {"sha256": sha, "size": size}
    with tempfile.TemporaryDirectory(prefix=".display-pack-", dir=output.parent) as tmp:
        tmp = Path(tmp)
        candidate = tmp / "backup.zip"
        with zipfile.ZipFile(candidate, "x", compression=zipfile.ZIP_STORED, allowZip64=True) as z:
            for name, path in sorted(paths.items()):
                z.write(path, name)
            z.writestr("bundle.json", json.dumps(manifest, sort_keys=True))
        candidate.chmod(0o600)
        verify_dir = tmp / "verify"
        verify_dir.mkdir(mode=0o700)
        extract_verified(candidate, verify_dir, commit)
        with candidate.open("rb") as stream:
            os.fsync(stream.fileno())
        os.link(candidate, output)
        fd = os.open(output.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    return {"backup_zip": str(output), "zip_verified": True, "encrypted": False,
            "server_secrets_exported": False, "offhost_restore_verified": False,
            "production_restore_authorized": False}


def create():
    require(sys.platform == "darwin" and os.geteuid() != 0 and not SOCKET.exists(),
            "MAC_OPERATOR_REQUIRED")
    commit = checkout_commit()
    parent = Path.home() / "Library/Application Support/PlanIQ/Display Recovery"
    parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    _safe_dir(parent, private=True)
    require(shutil.disk_usage(parent).free >= 3*1024**3, "LOCAL_CAPACITY")
    folder = Path(tempfile.mkdtemp(prefix="backup-", dir=parent))
    print("PRIVATE_STAGE=" + str(folder), flush=True)
    script = ("set -euo pipefail\numask 077\ncd /opt/display\n"
              "parent=$(mktemp -d /tmp/display-backup.XXXXXXXXXX)\n"
              f"python3 scripts/display_managed_backup.py --commit {commit} --capture-to \"$parent\"\n")
    raw = command(["ssh", "-T", *SSH, HOST, "bash -s"], data=script.encode())
    lines = [line for line in raw.splitlines() if line.startswith(b"{")]
    require(len(lines) == 1, "REMOTE_RESULT")
    result = json_object(lines[0])
    require(result["capture_verified"] is True and REMOTE.fullmatch(result["stage"])
            and SHA.fullmatch(result["manifest_sha256"]), "REMOTE_CAPTURE")
    print("REMOTE_STAGE=" + result["stage"], flush=True)
    stage = folder / "data"
    command(["scp", "-p", "-r", *SSH, HOST + ":" + result["stage"], str(stage)])
    require(_hash_regular(stage / "backup.json")[0] == result["manifest_sha256"],
            "REMOTE_MANIFEST_HASH")
    meta, p, _ = verify_stage(stage, commit)
    require(meta["commit"] == commit, "CHECKOUT_MISMATCH")
    repo = folder / "repo.zip"
    command(["git", "-C", str(ROOT), "archive", "--format=zip", "--output=" + str(repo), commit])
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%SZ")
    output = parent / ("PlanIQ-Display-" + p["stable_release_id"] + "-" + stamp + ".zip")
    report = pack(stage, repo, output, commit)
    # Remove only this run's private local staging tree after verified publication.
    # Remote temporary capture is preserved for operator review; no live-store cleanup.
    shutil.rmtree(folder)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--commit")
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--create", action="store_true")
    modes.add_argument("--capture-to", type=Path)
    modes.add_argument("--verify-zip", type=Path)
    modes.add_argument("--restore-test", type=Path)
    args = parser.parse_args()
    try:
        if args.create:
            result = create()
        elif args.capture_to:
            result = capture_current(args.capture_to, args.commit or "")
        else:
            require(not MOUNT.exists() and not SOCKET.exists(), "LIVE_HOST_FORBIDDEN")
            commit = checkout_commit()
            with tempfile.TemporaryDirectory(prefix="display-verify-") as tmp:
                stage = extract_verified(args.verify_zip or args.restore_test, Path(tmp).resolve(), commit)
                verify_repo_checkout(stage.parent / "repo.zip", commit)
                _, p, rows = verify_stage(stage, commit)
                result = (recovery.offline_restore(stage / "capture", p, rows)
                          if args.restore_test else {"zip_verified": True})
                verify_stage(stage, commit)
                result["qualification_artifact_verified"] = bool(p.get("qualification_artifact"))
                result["production_restore_authorized"] = False
        print(json.dumps(result, sort_keys=True))
        return 0
    except Exception as exc:
        print("MANAGED_BACKUP_STOP:" + type(exc).__name__, file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
