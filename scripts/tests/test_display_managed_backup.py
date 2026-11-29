"""Private ZIP backup fixtures. No production DB, SSH, Dropbox or Docker."""
from copy import deepcopy
import hashlib
import json
import zipfile

import pytest

from scripts import display_managed_backup as backup


def test_generic_registry_contract():
    from scripts.tests.qualification_registry_fixture import baseline_registry
    registry = baseline_registry()
    # Isolate the prequalification source binding from the new live selector.
    catalog = json.loads((backup.ROOT / "backend/service1/clientflow_release_catalog_1251_closed.stage.json").read_text())
    stable = registry["active"]["source_release_id"]
    snap = backup.release_record(registry, stable)["snapshot"]
    control = dict(stable_release_id=stable, stable_bundle_sha256=snap["bundle_sha256"],
        revision=registry["active"]["revision"], fresh_install_open=False, fleet_open=False,
        cutover_enabled=False, migration="synthetic", active_deployments=0)
    _, rows = backup.profile(registry, catalog, control)
    assert set(rows) == {rid + ".tar" for rid in registry["retained_release_ids"]}
    for change in ({"active_deployments": 1}, {"revision": 0}, {"fresh_install_open": True}):
        with pytest.raises(backup.BackupStop):
            backup.profile(registry, catalog, {**control, **change})


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    stage = tmp_path / "stage"
    stage.mkdir(mode=0o700)
    (stage / "capture").mkdir(mode=0o700)
    (stage / "capture/releases").mkdir(mode=0o700)
    commit = "a"*40
    stable = "clientflow-1.0.2-seq-2"
    p = dict(profile_id="managed-zip", stable_release_id=stable, revision=3,
             migration="synthetic", postgres_image=backup.IMAGE)
    rows = {}
    def write(path, raw):
        path.write_bytes(raw)
        path.chmod(0o600)
        return hashlib.sha256(raw).hexdigest(), len(raw)
    for n in (1, 2, 3):
        name = f"clientflow-1.0.{n}-seq-{n}.tar"
        rows[name] = write(stage / "capture/releases" / name, name.encode())
    sha, size = write(stage / "capture/database.pgdump", b"PGDMP synthetic")
    manifest = dict(schema="planiq-display-62b-backup-staging-v1",
        stable_release_id=stable, stable_sha256=rows[stable+".tar"][0],
        db=dict(filename="database.pgdump", format="pg_dump_custom", sha256=sha, size=size),
        releases=[dict(filename=n, sha256=s, size=b) for n,(s,b) in rows.items()],
        backup_offsite_verified=False, backup_restored_to_isolated_postgres=False,
        database_cutover_authorized=False, deployment_authorized=False)
    msha, _ = write(stage / "capture/manifest.json", json.dumps(manifest).encode())
    meta = dict(schema=backup.SCHEMA, commit=commit, source_pins={"fixture":"b"*64},
        control={}, capture_manifest_sha256=msha, cross_store_atomic_snapshot_verified=False)
    write(stage / "backup.json", json.dumps(meta).encode())
    monkeypatch.setattr(backup, "source_pins", lambda: deepcopy(meta["source_pins"]))
    monkeypatch.setattr(backup, "contract", lambda control: (p, rows))
    repo = tmp_path / "repo.zip"
    with zipfile.ZipFile(repo,"w") as z:
        z.comment = commit.encode()
        z.writestr("README.md", "synthetic repo")
    return stage, repo, commit


def test_plain_zip_roundtrip_and_no_overwrite(fixture, tmp_path):
    stage, repo, commit = fixture
    path = tmp_path / "backup.zip"
    result = backup.pack(stage, repo, path, commit)
    assert result["zip_verified"] and not result["encrypted"]
    assert not result["server_secrets_exported"]
    assert path.stat().st_mode & 0o077 == 0
    with zipfile.ZipFile(path) as z:
        assert len(z.infolist()) == 8
        assert all(not i.flag_bits & 1 for i in z.infolist())
    dest = tmp_path / "restore"
    dest.mkdir(mode=0o700)
    backup.extract_verified(path, dest, commit)
    with pytest.raises(backup.BackupStop, match="OUTPUT_EXISTS"):
        backup.pack(stage, repo, path, commit)


@pytest.mark.parametrize("attack", ["traversal", "tampered", "missing"])
def test_zip_rejects_bad_inventory_or_digest(fixture, tmp_path, attack):
    stage, repo, commit = fixture
    path = tmp_path / "backup.zip"
    backup.pack(stage, repo, path, commit)
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(path) as src, zipfile.ZipFile(bad,"w") as dst:
        for i in src.infolist():
            name, raw = i.filename, src.read(i)
            if name == "capture/database.pgdump":
                if attack == "missing":
                    continue
                if attack == "traversal":
                    name = "../outside"
                if attack == "tampered":
                    raw = b"PGDMP tampered!"
            dst.writestr(name, raw)
    dest = tmp_path / "restore"
    dest.mkdir(mode=0o700)
    with pytest.raises((backup.BackupStop, ValueError, RuntimeError)):
        backup.extract_verified(bad, dest, commit)
    assert not (tmp_path / "outside").exists()

def test_repo_zip_exact_tracked_inventory(tmp_path, monkeypatch):
    import subprocess
    root = tmp_path / "source"
    root.mkdir()
    def git(*args):
        return subprocess.check_output(["git", "-C", str(root), *args])
    git("init", "-q")
    git("config", "user.name", "CI fixture")
    git("config", "user.email", "ci@example.invalid")
    (root / "a.txt").write_text("first")
    (root / "b.txt").write_text("second")
    git("add", "a.txt", "b.txt")
    git("commit", "-qm", "fixture")
    commit = git("rev-parse", "HEAD").decode().strip()
    archive = tmp_path / "repo.zip"
    git("archive", "--format=zip", "--output=" + str(archive), commit)
    monkeypatch.setattr(backup, "ROOT", root)
    backup.verify_repo_checkout(archive, commit)
    (root / "b.txt").write_text("tamper")
    with pytest.raises(backup.BackupStop, match="REPO_FILE_SIZE|REPO_FILE_HASH"):
        backup.verify_repo_checkout(archive, commit)


def test_closed_target_backup_requires_bound_control_and_completed_rotation():
    from service1.clientflow_managed_release_registry import closed_managed_catalog
    from scripts.tests.qualification_registry_fixture import baseline_registry, pre_rotation_registry
    registry = pre_rotation_registry()
    active = registry["active"]
    stable = active["target_release_id"]
    catalog = closed_managed_catalog(registry, stable)
    snap = backup.release_record(registry, stable)["snapshot"]
    control = dict(stable_release_id=stable, stable_bundle_sha256=snap["bundle_sha256"],
        revision=active["revision"] + 1, fresh_install_open=False, fleet_open=False,
        cutover_enabled=False, migration="synthetic", active_deployments=0)
    source = active["source_release_id"]
    prior = dict(control, stable_release_id=source, revision=active["revision"],
        stable_bundle_sha256=backup.release_record(registry, source)["snapshot"]["bundle_sha256"])
    with pytest.raises(backup.BackupStop, match="CATALOG"):
        backup.profile(registry, catalog, prior)
    with pytest.raises(backup.BackupStop, match="QUALIFICATION_PENDING_ROTATION"):
        backup.profile(registry, catalog, control)
    # Historical isolated no-qualification fixture proves the promoted
    # target binding without weakening the real pending-qualification gate.
    historical = baseline_registry()
    profile, rows = backup.profile(historical, catalog, control)
    assert profile["stable_release_id"] == stable
    assert profile["revision"] == active["revision"] + 1
    assert set(rows) == {rid + ".tar" for rid in historical["retained_release_ids"]}


def test_pre_rotation_backup_profile_keeps_private_separate():
    from service1.clientflow_managed_release_registry import closed_managed_catalog
    from scripts.tests.qualification_registry_fixture import pre_rotation_registry
    registry = pre_rotation_registry()
    active = registry["active"]
    stable = active["target_release_id"]
    snap = backup.release_record(registry, stable)["snapshot"]
    catalog = closed_managed_catalog(registry, stable)
    control = dict(stable_release_id=stable, stable_bundle_sha256=snap["bundle_sha256"],
        revision=active["revision"] + 1, fresh_install_open=False, fleet_open=False,
        cutover_enabled=False, migration="synthetic", active_deployments=0)
    p, rows = backup.profile(registry, catalog, control, include_private_qualification=True)
    private = p["qualification_artifact"]
    assert private["release_id"] == "clientflow-1.4.3-seq-1253"
    assert private["filename"] == private["release_id"] + ".ready"
    assert private["sha256"] == backup.release_record(registry, private["release_id"])["snapshot"]["bundle_sha256"]
    assert len(rows) == 3 and private["release_id"] + ".tar" not in rows
    for changes in ({"active_deployments": 1}, {"fleet_open": True}, {"revision": active["revision"]}):
        with pytest.raises(backup.BackupStop):
            backup.profile(registry, catalog, {**control, **changes}, include_private_qualification=True)
    source = active["source_release_id"]
    prior = dict(control, stable_release_id=source, revision=active["revision"],
                 stable_bundle_sha256=backup.release_record(registry, source)["snapshot"]["bundle_sha256"])
    old = json.loads((backup.ROOT / "backend/service1/clientflow_release_catalog_1251_closed.stage.json").read_text())
    with pytest.raises(backup.BackupStop, match="QUALIFICATION_PROMOTION_REQUIRED"):
        backup.profile(registry, old, prior, include_private_qualification=True)


def test_private_qualification_zip_roundtrip_and_missing_or_tampered_private(fixture, tmp_path, monkeypatch):
    stage, repo, commit = fixture
    p, rows = backup.contract({})
    raw = b"synthetic approved qualification"
    name = "clientflow-1.0.4-seq-4.ready"
    private = dict(filename=name, sha256=hashlib.sha256(raw).hexdigest(), size=len(raw),
                   release_id="clientflow-1.0.4-seq-4", policy_revision=4)
    p = {**p, "qualification_artifact": private}
    monkeypatch.setattr(backup, "contract", lambda control: (p, rows))
    folder = stage / "qualification"
    folder.mkdir(mode=0o700)
    item = folder / name
    item.write_bytes(raw)
    item.chmod(0o600)
    meta = json.loads((stage / "backup.json").read_text())
    meta["qualification_artifact"] = private
    (stage / "backup.json").write_text(json.dumps(meta))
    output = tmp_path / "qualification.zip"
    assert backup.pack(stage, repo, output, commit)["zip_verified"]
    dest = tmp_path / "private-restore"
    dest.mkdir(mode=0o700)
    restored = backup.extract_verified(output, dest, commit)
    assert (restored / "qualification" / name).read_bytes() == raw
    assert len(list((restored / "capture/releases").iterdir())) == 3
    with zipfile.ZipFile(output) as z:
        assert len(z.infolist()) == 9
    for mode in ("missing", "tampered"):
        broken = tmp_path / (mode + "-private.zip")
        with zipfile.ZipFile(output) as src, zipfile.ZipFile(broken, "w") as dst:
            for info in src.infolist():
                data = src.read(info.filename)
                if info.filename == "qualification/" + name:
                    if mode == "missing":
                        continue
                    data = b"x" * len(data)
                dst.writestr(info, data)
        target = tmp_path / (mode + "-restore")
        target.mkdir(mode=0o700)
        with pytest.raises((backup.BackupStop, ValueError, RuntimeError)):
            backup.extract_verified(broken, target, commit)
    item.write_bytes(b"wrong")
    with pytest.raises(backup.BackupStop, match="QUALIFICATION_BYTES"):
        backup.verify_stage(stage, commit)
