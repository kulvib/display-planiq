"""I669-C selection, completed startup protocol and closed observation."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts import clientflow_fleet_successor_startup as fleet
from scripts import clientflow_rotation_startup as startup
from scripts import clientflow_qualification_release_administration as admin
from scripts.tests.test_clientflow_qualification_release_administration import sample
from service1 import clientflow_closed_selection as closed
from service1 import clientflow_managed_rollout as managed
from service1.clientflow_managed_release_registry import (
    closed_managed_catalog, closed_promotion_mode, require_closed_managed_binding,
)
from service1.clientflow_rotation_planning import fingerprint


def test_exact_operator_pair_is_closed_and_not_order_authority(promoted_1273):
    registry, catalog = managed.load_registry(), managed.load_catalog()
    policy = managed.current_policy()
    selected = closed.selection()
    assert fingerprint(selected) == "1ace7e83915affb3e677387fe02e4d565b56abe95e335f8373c6171ae2eea587"
    assert fingerprint(catalog) == "8311b6beb26d295d32fb933bc99a3e8539b62578c993c0ff9d2eb5717a479771"
    assert policy.enabled is False and policy.revision == 23
    assert policy.source["target_release_sequence"] == 1255
    assert policy.target["target_release_sequence"] == 1273
    assert catalog == closed_managed_catalog(registry, policy.target["target_release_id"])
    item, = catalog["releases"]
    assert item["installable"] is item["update_allowed"] is item["rollback_allowed"] is False
    assert catalog["default_install_version"] is None
    prior = dict(stable_release_id=policy.source["target_release_id"],
                 stable_bundle_sha256=policy.source["bundle_sha256"], revision=23,
                 cutover_enabled=False, fleet_open=False, fresh_install_open=False)
    after = dict(prior, stable_release_id=policy.target["target_release_id"],
                 stable_bundle_sha256=policy.target["bundle_sha256"], revision=24)
    assert closed_promotion_mode(registry, catalog, prior) == "pending"
    with pytest.raises(ValueError):
        require_closed_managed_binding(registry, catalog, prior)
    assert closed_promotion_mode(registry, catalog, after) == "bound"
    assert fingerprint(dict(catalog=catalog, control=after, mutation_authorized=False,
        deployment_authorized=False, promotion_authorized=False, fresh_install_authorized=False,
        rollback_authorized=False)) == selected["proposal_sha256"]
    for change in (dict(revision=23), dict(revision=25), dict(stable_bundle_sha256="0"*64),
                   dict(cutover_enabled=True), dict(fleet_open=True), dict(fresh_install_open=True)):
        with pytest.raises(ValueError):
            closed_promotion_mode(registry, catalog, dict(after, **change))


def test_shell_receives_single_proof_only_after_verified_binding(monkeypatch, capsys, promoted_1273):
    (old, review, plan), = [row for row in fleet.scopes() if row[1]["registry_draft"] == promoted_1273]
    mode = fleet.MODES[0]
    monkeypatch.setattr(startup, "ROOT", Path("/opt/display"))
    monkeypatch.setattr(startup, "MOUNT", SimpleNamespace(stat=lambda: SimpleNamespace(st_dev=-1)))
    monkeypatch.setattr(startup, "require_startup_parent", lambda fd: None)
    monkeypatch.setattr(fleet, "pwd", SimpleNamespace(getpwnam=lambda _: SimpleNamespace(pw_uid=42)))
    monkeypatch.setattr(fleet, "entry_scope", lambda *a, **k: (mode, old, review, plan))
    monkeypatch.setattr(fleet, "resume_state", lambda *a: "completed")
    monkeypatch.setattr(fleet, "os", SimpleNamespace(geteuid=lambda: 0, environ={"DATABASE_URL": startup.DB_URL},
                        fstatvfs=lambda fd: SimpleNamespace(f_bavail=10, f_frsize=1000)))
    commit = Mock(side_effect=RuntimeError("peer lost"))
    monkeypatch.setattr(fleet, "_closed_startup", commit)
    with pytest.raises(RuntimeError, match="peer lost"):
        fleet.execute(9, mode=mode)
    assert capsys.readouterr() == ("", "")
    commit.side_effect = None
    fleet.execute(9, mode=mode)
    assert commit.call_args.args[4] == closed.selection()
    out, err = capsys.readouterr()
    assert err == "DISPLAY_CLOSED_PROMOTION=BOUND\n"
    assert out == "DISPLAY_FLEET_SUCCESSOR=COMPLETE:" + fingerprint(managed.load_registry()) + "\n"
    monkeypatch.setattr(fleet, "resume_state", lambda *a: "pending")
    with pytest.raises(RuntimeError, match="cannot rotate"):
        fleet.execute(9, mode=mode)
    assert commit.call_count == 2 and capsys.readouterr() == ("", "")


def test_control_revision_advances_but_browser_stays_on_installed_order(monkeypatch, promoted_1273):
    projected, _, kw = sample()
    p = managed.current_policy()
    target, version = p.target["target_release_id"], p.target["target_version"]
    projected.update(stable_release_id=target, stable_version=version, revision=24)
    projected["available_releases"][0].update(release_id=target, version=version)
    projected["available_clients"][0].update(reported_version=version)
    projected["managed_rollout"].update(target_release_id=target, target_version=version, revision=23)
    monkeypatch.setattr(admin, "_managed_standard_status", lambda *a: projected)
    verify = Mock(side_effect=ValueError("no receipt"))
    monkeypatch.setattr(closed, "require_observed_control", verify)
    read = admin.reader(object())
    with pytest.raises(ValueError, match="no receipt"):
        read()
    verify.side_effect = None
    verify.return_value = SimpleNamespace(stable_release_id=target, revision=24)
    assert admin.compare_projection(read(), p, **kw)["revision"] == 23
    assert read() == projected and verify.call_count == 2
    for changes in (dict(revision=23), dict(revision=25), dict(stable_version="1.4.5"),
                    dict(closed_standard_transition_pending=True),
                    dict(managed_rollout=dict(projected["managed_rollout"], revision=24))):
        with pytest.raises(ValueError):
            admin.compare_projection(dict(projected, **changes), p, **kw)


def test_historical_byte_audit_requires_the_reviewed_pair_before_download(tmp_path, monkeypatch):
    import shutil
    from scripts import verify_clientflow_managed_archive as archive

    source = tmp_path / "backend/service1"
    shutil.copytree(archive.ROOT / "backend/service1", source)
    download = Mock(side_effect=RuntimeError("archive boundary"))
    monkeypatch.setattr(archive, "audit", download)
    with pytest.raises(RuntimeError, match="archive boundary"):
        archive.review_successor(tmp_path)
    for name in ("clientflow_closed_selection.json", "clientflow_release_catalog.json"):
        path = source / name
        raw = path.read_bytes()
        path.write_bytes(raw + b"\n")
        with pytest.raises(archive.ArchiveDenied, match="digest changed"):
            archive.review_successor(tmp_path)
        path.write_bytes(raw)
    (source / "clientflow_closed_selection.json").unlink()
    with pytest.raises(archive.ArchiveDenied, match="Live catalogue differs"):
        archive.review_successor(tmp_path)
    assert download.call_count == 1


def test_cleanup_protects_the_selected_release():
    from scripts import prune_clientflow_release_retention as cleanup
    assert cleanup._catalog_pinned_release_ids() == {"clientflow-1.4.23-seq-1273"}
