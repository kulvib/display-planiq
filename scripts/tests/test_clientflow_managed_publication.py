import fcntl
import hashlib
import os
from copy import deepcopy

import pytest

from scripts import stage_clientflow_managed_publication as publication


def setup(tmp_path, monkeypatch):
    from scripts.tests.qualification_registry_fixture import baseline_registry
    registry = baseline_registry()
    row = registry["releases"][-1]
    snap = row["snapshot"]
    rid = snap["target_release_id"]
    raw = b"synthetic immutable approved bytes"
    snap.update(bundle_size=len(raw), bundle_sha256=hashlib.sha256(raw).hexdigest())
    root = tmp_path / "store"
    root.mkdir(mode=0o700)
    source = tmp_path / "download.tar"
    source.write_bytes(raw)
    monkeypatch.setattr(publication, "release_record",
                        lambda reg, ident: deepcopy(next(r for r in reg["releases"]
                            if r["snapshot"]["target_release_id"] == ident)))
    monkeypatch.setattr(publication, "verify_download", lambda path, record: None)
    monkeypatch.setattr(publication, "require_centrally_eligible_release", lambda **k: None)
    monkeypatch.setattr(publication, "inventory", lambda path, fd, reg:
                        {p.stem for p in path.glob("clientflow-*.tar")})
    return registry, root, source, rid


def test_stage_resume_and_additive_publication(tmp_path, monkeypatch):
    registry, root, source, rid = setup(tmp_path, monkeypatch)
    first = publication.execute(root, registry, release_id=rid, source=source)
    assert first["state"] == "staged" and not first["resumed"]
    assert not list(root.glob("*.tar"))
    source.unlink()
    resumed = publication.execute(root, registry, release_id=rid)
    assert resumed["resumed"]
    result = publication.execute(root, registry, release_id=rid, publish=True)
    assert result["state"] == "published" and result["resumed"]
    assert not result["deletion_authorized"]
    assert not (root / publication.STAGING / (rid + ".ready")).exists()
    assert (root / (rid + ".tar")).read_bytes() == b"synthetic immutable approved bytes"
    assert publication.execute(root, registry, release_id=rid, publish=True)["state"] == "already_published"


def test_full_store_preserves_every_active_file(tmp_path, monkeypatch):
    registry, root, source, rid = setup(tmp_path, monkeypatch)
    for n in range(3):
        (root / f"clientflow-1.0.{n}.tar").write_bytes(str(n).encode())
    before = {p.name: p.read_bytes() for p in root.glob("*.tar")}
    with pytest.raises(publication.PublicationDenied, match="Rotation required"):
        publication.execute(root, registry, release_id=rid, source=source, publish=True)
    assert before == {p.name: p.read_bytes() for p in root.glob("*.tar")}
    assert (root / publication.STAGING / (rid + ".ready")).exists()


def test_interrupted_partial_and_corrupt_ready(tmp_path, monkeypatch):
    registry, root, source, rid = setup(tmp_path, monkeypatch)
    stage = root / publication.STAGING
    stage.mkdir(mode=0o700)
    (stage / (rid + ".partial")).write_bytes(b"interrupted")
    assert publication.execute(root, registry, release_id=rid, source=source)["state"] == "staged"
    assert not (stage / (rid + ".partial")).exists()
    (stage / (rid + ".ready")).write_bytes(b"wrong")
    with pytest.raises(publication.PublicationDenied, match="Artifact bytes differ"):
        publication.execute(root, registry, release_id=rid, source=source, publish=True)
    assert not list(root.glob("*.tar"))


def test_shared_directory_lock_blocks_concurrent_publication(tmp_path, monkeypatch):
    registry, root, source, rid = setup(tmp_path, monkeypatch)
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(BlockingIOError):
            publication.execute(root, registry, release_id=rid, source=source)
        assert not (root / publication.STAGING).exists()
    finally:
        os.close(fd)

def test_resume_cleans_only_same_inode_partial_alias(tmp_path, monkeypatch):
    registry, root, source, rid = setup(tmp_path, monkeypatch)
    publication.execute(root, registry, release_id=rid, source=source)
    stage = root / publication.STAGING
    ready, partial = stage / (rid + ".ready"), stage / (rid + ".partial")
    os.link(ready, partial)
    result = publication.execute(root, registry, release_id=rid)
    assert result["resumed"] and ready.exists() and not partial.exists()
    partial.write_bytes(ready.read_bytes())
    with pytest.raises(publication.PublicationDenied, match="Unexpected partial"):
        publication.execute(root, registry, release_id=rid)
    assert partial.exists() and ready.exists()


def test_qualification_only_stages_fourth_candidate_without_publishing(tmp_path, monkeypatch):
    registry, root, source, _ = setup(tmp_path, monkeypatch)
    from service1.clientflow_qualification_planning import registered_qualification
    registry["active"]["enabled"] = False
    baseline = registry["active"]["target_release_id"]
    row = deepcopy(registry["releases"][-1])
    seq = row["snapshot"]["target_release_sequence"] + 1
    version = row["snapshot"]["target_version"]
    parts = version.split(".")
    parts[-1] = str(int(parts[-1]) + 1)
    target_version = ".".join(parts)
    rid = f"clientflow-{target_version}-seq-{seq}"
    row["snapshot"].update(target_release_id=rid, target_version=target_version, target_release_sequence=seq)
    row["release"].update(release_id=rid, revision=rid, version=target_version, release_sequence=seq,
                          min_current_version=version, max_current_version=version)
    registry["releases"].append(row)
    registry["transitions"].append(dict(source_release_id=baseline, target_release_id=rid,
                                        revision=registry["active"]["revision"]+1))
    assert registered_qualification(registry)[1] == row
    for retained in registry["retained_release_ids"]:
        (root / (retained + ".tar")).write_bytes(retained.encode())
    before = {p.name:p.read_bytes() for p in root.glob("*.tar")}
    with pytest.raises(publication.PublicationDenied):
        publication.execute(root, registry, release_id=rid, source=source)
    with pytest.raises(publication.PublicationDenied):
        publication.execute(root, registry, release_id=rid, source=source, publish=True, qualification=True)
    result = publication.execute(root, registry, release_id=rid, source=source, qualification=True)
    assert result["qualification_only"] and not result["public_artifact_created"]
    assert result["ordinary_store_unchanged"] and not result["deployment_authorized"]
    assert before == {p.name:p.read_bytes() for p in root.glob("*.tar")}
    assert (root / publication.STAGING / (rid + ".ready")).read_bytes() == source.read_bytes()
    assert publication.execute(root, registry, release_id=rid, qualification=True)["resumed"]


def test_new_stage_inherits_setgid_without_weakening_existing_directory(tmp_path, monkeypatch):
    registry, root, source, rid = setup(tmp_path, monkeypatch)
    root.chmod(0o2700)
    before = root.stat().st_mode
    result = publication.execute(root, registry, release_id=rid, source=source)
    stage = root / publication.STAGING
    assert result["state"] == "staged"
    assert stage.stat().st_mode & 0o7777 == 0o700
    assert root.stat().st_mode == before
    assert (stage / (rid + ".ready")).read_bytes() == source.read_bytes()


def test_existing_setgid_stage_is_not_repaired_implicitly(tmp_path, monkeypatch):
    registry, root, source, rid = setup(tmp_path, monkeypatch)
    stage = root / publication.STAGING
    stage.mkdir(mode=0o700)
    stage.chmod(0o2700)
    sentinel = stage / "existing"
    sentinel.write_bytes(b"preserve")
    with pytest.raises(publication.PublicationDenied, match="private and operator-owned"):
        publication.execute(root, registry, release_id=rid, source=source)
    assert stage.stat().st_mode & 0o7777 == 0o2700
    assert sentinel.read_bytes() == b"preserve"
    assert not list(root.glob("*.tar"))
