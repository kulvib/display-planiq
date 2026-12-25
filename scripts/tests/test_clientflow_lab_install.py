"""Small local payload fixture. Only the KVM workflow uses actual approved bytes."""

from pathlib import Path
import shutil
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "client/release/lib"), str(ROOT / "backend")]
from scripts import clientflow_lab_install as lab
from service1.clientflow_distribution import matrix


def payload(monkeypatch, target):
    cli, tx = lab.cli, lab.tx
    manifest = dict(
        release_id=target["target_release_id"],
        version=target["target_version"],
        release_sequence=target["target_release_sequence"],
        release_approval=dict(
            reference=target["release_approval_reference"],
            candidate_sha256=target["release_candidate_sha256"],
        ),
        source=dict(commit=target["source_commit"]),
        activation=dict(health_timeout_seconds=30),
    )
    size, digest = target["bundle_size"], target["bundle_sha256"]
    monkeypatch.setattr(cli, "_verify_expected_bundle_identity", lambda *a: (size, digest))
    monkeypatch.setattr(cli, "verify_bundle", lambda *a, **kw: (manifest, size, digest))

    def stage(bundle, *, release_id, expected_bundle_sha256, install_mode, layout):
        assert expected_bundle_sha256 == digest and install_mode == "fresh_install"
        root = layout.releases / release_id
        for directory in ("config-examples", "systemd", "sysusers.d", "tmpfiles.d"):
            shutil.copytree(ROOT / "client" / directory, root / "client-runtime" / directory)
        tx.atomic_write_json(root / "release-manifest.json", manifest, mode=0o644)
        updater = root / "release/updater/clientflow-updater.pyz"
        updater.parent.mkdir(parents=True)
        updater.write_bytes(b"fixture")
        updater.chmod(0o555)
        state = tx.load_state(layout)
        state["staged_release_id"] = release_id
        state["highest_release_sequence"] = manifest["release_sequence"]
        state["installed"][release_id] = dict(
            tx._manifest_provenance(manifest, bundle_size=size, bundle_sha256=digest),
            manifest_sha256=tx._manifest_digest(manifest),
            version=manifest["version"],
            release_sequence=manifest["release_sequence"],
        )
        tx.save_state(layout, state)

    monkeypatch.setattr(cli, "stage_bundle", stage)
    monkeypatch.setattr(tx, "_validate_prepared_release_tree", lambda *args: None)


def test_real_tls_and_credentials_recover_completion_and_first_health(tmp_path, monkeypatch):
    target = matrix().target
    payload(monkeypatch, target)
    layout = lab.tx.Layout(tmp_path / "clean")
    lab.install(layout, target, tmp_path / "test.tar", tmp_path, lambda *args: not args[-1])
    assert lab.cli._all_credentials_present(layout)
    assert lab.tx.load_state(layout)["active_release_id"] == target["target_release_id"]
    assert (
        lab.cli._secure_json(layout.path("/var/lib/clientflow/client-public.json"), secret=False)[
            "client_id"
        ]
        == lab.CID
    )
    assert lab.cli._secure_json(lab.cli._install_state_path(layout))["status"] == "activated"


@pytest.mark.parametrize("changed", [{"ok": 1}, {"client_id": 42}, {"install_id": "wrong"}])
def test_mismatched_completion_keeps_fresh_lock_and_never_activates(tmp_path, monkeypatch, changed):
    target = matrix().target
    payload(monkeypatch, target)
    layout = lab.tx.Layout(tmp_path / "clean")
    original = lab.Exchange.dispatch

    def dispatch(self, path, body):
        status, reply = original(self, path, body)
        if path.endswith("/complete") and status == 200:
            reply.update(changed)
        return status, reply

    monkeypatch.setattr(lab.Exchange, "dispatch", dispatch)
    with pytest.raises(RuntimeError, match="Enrollment-kvittering"):
        lab.install(
            layout, target, tmp_path / "test.tar", tmp_path, lambda *a: pytest.fail("unexpected activation")
        )
    assert not layout.active.is_symlink() and not layout.stable_updater_pyz.exists()
    assert (
        lab.tx.install_coordinator.snapshot(root=lab.cli._fresh_coordination_root(layout))["owner"]
        == "fresh_install"
    )


def test_packaged_installer_reproducible_and_isolated(tmp_path):
    import subprocess
    import zipfile
    from clientflow_release.builder import _create_installer_pyz

    one, two = tmp_path / "one.pyz", tmp_path / "two.pyz"
    for package in (one, two):
        _create_installer_pyz(ROOT, package, epoch=315532800)
    assert one.read_bytes() == two.read_bytes()
    with zipfile.ZipFile(one) as archive:
        assert archive.read("clientflow_release/cli.py") == Path(lab.cli.__file__).read_bytes()
    help_text = subprocess.check_output(
        [sys.executable, "-IB", str(one), "install", "--help"], cwd=tmp_path
    )
    assert b"--fresh-install-authority-stdin" in help_text
