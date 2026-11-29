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

from sqlalchemy import text
from service1 import browser_backup as backup
from service1.clientflow_managed_release_registry import load_registry
from service1.clientflow_backup_contract import BackupStop
from service1.clientflow_qualification_planning import qualification_pending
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
    if qualification_pending(registry):
        try:
            backup.prepare()
        except BackupStop as exc:
            assert str(exc) == "QUALIFICATION_PENDING_ROTATION"
        else:
            raise AssertionError("Pending qualification must block browser backup")
        print("DISPLAY_BROWSER_ZIP_PENDING_QUALIFICATION_DENIED_PASS")
        # Only in the explicitly disposable CI container: keep the original
        # three-package backup/restore test with its historical registry.
        # Preserve the synthetic payload hashes used by this test.
        # The registry fixture is stored and independently hash-pinned.
        raw = (Path(__file__).parent / "tests/fixtures/clientflow_69f_prequalification_registry.json").read_bytes()
        assert hashlib.sha256(raw).hexdigest() == "26016fa5188ef86244ddba0d4e3e2dc9bd4252b885eebd7ecb09feab6ef5b1ad"
        historical = json.loads(raw)
        assert historical["active"] == registry["active"]
        assert historical["retained_release_ids"] == registry["retained_release_ids"]
        for row in historical["releases"]:
            snap = row["snapshot"]
            synthetic = rows[snap["target_release_id"]]
            snap.update(bundle_sha256=synthetic["bundle_sha256"], bundle_size=synthetic["bundle_size"])
        backup.load_registry = lambda: historical
    temp, path, _ = backup.prepare()
    try:
        with zipfile.ZipFile(path) as z:
            assert len(z.infolist()) == 8 and z.testzip() is None
            meta = json.loads(z.read("backup.json"))
            assert meta["database_policy_snapshot_bound"] is True
            assert meta["cross_store_atomic_snapshot_verified"] is False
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
