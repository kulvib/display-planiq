"""Executable CI-only browser ZIP / PostgreSQL recovery integration.

Requires the disposable single-node smoke container and explicit fixture
authorization. Synthetic retained TARs do not certify any approved release.
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import zipfile
from types import SimpleNamespace

from sqlalchemy import text
from service1 import browser_backup as backup
from service1.clientflow_managed_release_registry import load_registry
from service1.clientflow_backup_contract import BackupStop
from service1.clientflow_qualification_planning import qualification_pending, registered_qualification
from service1.db import engine


def main():
    if (os.environ.get("DISPLAY_BACKUP_CI_FIXTURE") != "1"
            or os.environ.get("RENDER_SERVICE_ID") or os.environ.get("RENDER") != "true"):
        raise SystemExit("CI fixture only")
    with engine.connect() as conn:
        assert conn.execute(text("SELECT id FROM ci_persistence_marker.proof")).scalar_one() == 42
    registry = load_registry()
    catalog = json.loads((backup.ROOT / backup.PINS[0]).read_bytes())
    # The disposable fixture must reflect the current selector, not assume the
    # historical source is still standard after a Git-reviewed promotion.
    active = registry["active"]
    stable = catalog["releases"][0]["release_id"]
    assert stable in {active["source_release_id"], active["target_release_id"]}
    revision = active["revision"]
    if stable == active["target_release_id"]:
        assert not active["enabled"] and catalog["managed_closed_standard"] is True
        revision += 1
    store = backup.MOUNT / "store"
    assert not list(store.iterdir()), "Expected empty disposable store"
    rows = {}
    for row in registry["releases"]:
        snapshot = row["snapshot"]
        rid = snapshot["target_release_id"]
        if rid not in registry["retained_release_ids"]:
            continue
        payload = ("synthetic retained fixture " + rid).encode() * 10
        snapshot["bundle_sha256"] = hashlib.sha256(payload).hexdigest()
        snapshot["bundle_size"] = len(payload)
        path = store / (rid + ".tar")
        path.write_bytes(payload)
        rows[rid] = snapshot
    with engine.begin() as conn:
        conn.execute(text("UPDATE public.clientflow_release_control SET stable_release_id=:id,"
                          "stable_bundle_sha256=:sha,revision=:revision WHERE id=1"),
                     {"id": stable, "sha": rows[stable]["bundle_sha256"],
                      "revision": revision})
    backup.load_registry = lambda: registry
    private = None
    if qualification_pending(registry):
        assert stable == active["target_release_id"]
        os.environ["CLIENTFLOW_QUALIFICATION_ENABLED"] = "1"
        try:
            backup.prepare()
        except BackupStop as exc:
            assert str(exc) == "QUALIFICATION_WINDOW_OPEN"
        else:
            raise AssertionError("Open qualification window must block browser backup")
        os.environ["CLIENTFLOW_QUALIFICATION_ENABLED"] = "0"
        _, candidate, _ = registered_qualification(registry)
        rid = candidate["snapshot"]["target_release_id"]
        private = rid + ".ready"
        payload = ("synthetic private qualification " + rid).encode() * 10
        folder = store / ".managed-publication"
        folder.mkdir(mode=0o700, exist_ok=True)
        path = folder / private
        path.write_bytes(payload)
        snapshot = next(row["snapshot"] for row in registry["releases"]
                        if row["snapshot"]["target_release_id"] == rid)
        snapshot.update(bundle_sha256=hashlib.sha256(payload).hexdigest(), bundle_size=len(payload))
        # The canonical private artifact opener is tested separately against
        # real bundle structures. This disposable fixture has synthetic bytes.
        def open_synthetic(expected):
            assert expected == snapshot
            return SimpleNamespace(bundle_sha256=snapshot["bundle_sha256"],
                                   bundle_size=snapshot["bundle_size"]), path.open("rb")
        backup.open_qualification_artifact = open_synthetic
        # Even with a plausible opener result, the actual copied bytes must match.
        path.write_bytes(b"corrupt")
        try:
            backup.prepare()
        except BackupStop as exc:
            assert str(exc) == "FILE_CHANGED_OR_CORRUPT"
        else:
            raise AssertionError("Changed private qualification must block browser backup")
        path.write_bytes(payload)
        print("DISPLAY_BROWSER_ZIP_PRIVATE_QUALIFICATION_GATES_PASS")
    temp, path, _ = backup.prepare()
    try:
        with zipfile.ZipFile(path) as z:
            assert len(z.infolist()) == (9 if private else 8) and z.testzip() is None
            meta = json.loads(z.read("backup.json"))
            assert meta["database_policy_snapshot_bound"] is True
            assert meta["cross_store_atomic_snapshot_verified"] is False
            if private:
                assert meta["qualification_artifact"]["filename"] == private
                assert z.read("qualification/" + private) == payload
                assert len([n for n in z.namelist() if n.startswith("capture/releases/")]) == 3
            manifest = json.loads(z.read("bundle.json"))
            for name, identity in manifest["files"].items():
                raw = z.read(name)
                assert len(raw) == identity["size"]
                assert hashlib.sha256(raw).hexdigest() == identity["sha256"]
            assert not manifest["encrypted"] and not manifest["production_restore_authorized"]
            with z.open("capture/database.pgdump") as source, open("/tmp/display-ci-browser.pgdump", "xb") as dest:
                shutil.copyfileobj(source, dest)
            Path("/tmp/display-ci-browser-policy.json").write_text(json.dumps(meta["control"]))
        print("DISPLAY_BROWSER_ZIP_AND_SNAPSHOT_PASS")
    finally:
        temp.cleanup()


if __name__ == "__main__":
    main()
