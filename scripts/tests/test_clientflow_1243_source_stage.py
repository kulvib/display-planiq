"""1243 catalog pilot staging is not activation, rollout, or physical proof."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "backend"))
from clientflow_1243_source_preflight import inspect_source  # noqa: E402

REQUIRED = (
    "client/VERSION",
    "client/release/release-input.json",
    "client/release/rollback-trust.json",
    "backend/service1/clientflow_release_catalog.json",
    "backend/service1/clientflow_release_security_policy.json",
    "backend/service1/routers/clientflow_deployments.py",
    "backend/service1/clientflow_pilot_1243.py",
    "client/systemd/clientflow-update-controller.service",
    "client/release/lib/clientflow_release/transaction.py",
    "scripts/clientflow_1338_controller_bridge.sh",
    "scripts/clientflow_controller_sandbox_probe.sh",
    ".github/workflows/release-approve.yml",
    ".github/workflows/release-build.yml",
)


def fixture(tmp_path: Path) -> Path:
    target = tmp_path / "source"
    for name in REQUIRED:
        dst = target / name
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, dst)
    shutil.copyfile(
        ROOT / "scripts/tests/fixtures/clientflow_1243_pre_reset_catalog.json",
        target / "backend/service1/clientflow_release_catalog.json",
    )
    # Historical gate is tested with its exact 1243 source identity, never
    # by pretending today's 1244 source is the already-approved 1243 bytes.
    (target / "client/VERSION").write_text("1.3.42\n", encoding="utf-8")
    source_input = json.loads((target / "client/release/release-input.json").read_text())
    source_input["release_sequence"] = 1243
    (target / "client/release/release-input.json").write_text(json.dumps(source_input))
    from scripts.tests.qualification_registry_fixture import historical_1254_input
    (target / 'client/release/rollback-trust.json').write_bytes(
        historical_1254_input('client/release/rollback-trust.json'))
    return target


def json_at(repo: Path, name: str) -> dict:
    return json.loads((repo / name).read_text(encoding="utf-8"))


def test_approved_catalog_pilot_is_not_live_authority(tmp_path: Path) -> None:
    # Current 1244 source must fail the historic 1243 source identity gate.
    assert inspect_source(ROOT)["source_stage_ready"] is False
    actual = inspect_source(fixture(tmp_path))
    assert actual["target"] == "clientflow-1.3.42-seq-1243"
    assert actual["source_stage_ready"] is True
    assert actual["phase"] == "catalog_pilot_stage_only"
    assert actual["catalog_pilot_ready"] is True
    assert actual["publish_authorized"] is False
    assert actual["activation_authorized"] is False
    assert actual["pilot_enabled"] is False
    assert actual["manual_rollback_mode"] == "disabled"
    assert actual["requires_physical_pilot"] is True
    assert all(x["passed"] for x in actual["checks"])
    catalog = json_at(ROOT, "scripts/tests/fixtures/clientflow_1243_pre_reset_catalog.json")
    assert catalog["catalog_sequence"] == 1243
    assert [x["release_id"] for x in catalog["releases"]] == list((
        "clientflow-1.3.38-seq-1239", "clientflow-1.3.40-seq-1241",
        "clientflow-1.3.41-seq-1242", "clientflow-1.3.42-seq-1243",
    ))
    assert catalog["latest_stable"] == catalog["default_install_version"] == "1.3.38"
    assert json_at(fixture(tmp_path), "client/release/rollback-trust.json") == {"schema_version": 1, "enabled": False, "keys": []}


def test_exact_bad_source_version_or_sequence_deny_stage(tmp_path: Path) -> None:
    repo = fixture(tmp_path)
    (repo / "client/VERSION").write_text("1.3.41\n")
    assert not inspect_source(repo)["source_stage_ready"]
    (repo / "client/VERSION").write_text("1.3.42\n")
    release = json_at(repo, "client/release/release-input.json")
    release["release_sequence"] = 1242
    (repo / "client/release/release-input.json").write_text(json.dumps(release))
    assert not inspect_source(repo)["source_stage_ready"]


def test_unauthorized_catalog_mutations_and_default_changes_deny_pilot(tmp_path: Path) -> None:
    repo = fixture(tmp_path)
    catalog = json_at(repo, "backend/service1/clientflow_release_catalog.json")
    catalog["catalog_sequence"] = 1242
    (repo / "backend/service1/clientflow_release_catalog.json").write_text(json.dumps(catalog))
    assert not inspect_source(repo)["source_stage_ready"]
    catalog["catalog_sequence"] = 1243
    catalog["latest_stable"] = "1.3.42"
    (repo / "backend/service1/clientflow_release_catalog.json").write_text(json.dumps(catalog))
    assert not inspect_source(repo)["source_stage_ready"]
    catalog["latest_stable"] = "1.3.38"
    catalog["releases"][-1]["installable"] = True
    (repo / "backend/service1/clientflow_release_catalog.json").write_text(json.dumps(catalog))
    assert not inspect_source(repo)["source_stage_ready"]


def test_unauthorized_1243_pilot_guard_and_sandbox_regression_deny_stage(tmp_path: Path) -> None:
    repo = fixture(tmp_path)
    router = repo / "backend/service1/routers/clientflow_deployments.py"
    contents = router.read_text()
    router.write_text(contents.replace('if release.get("release_id") == "clientflow-1.3.42-seq-1243":',
                                       'if release.get("release_id") == "clientflow-1.3.43-seq-1244":'))
    assert not inspect_source(repo)["source_stage_ready"]
    router.write_text(contents)
    controller = repo / "client/systemd/clientflow-update-controller.service"
    contents = controller.read_text()
    controller.write_text(contents.replace("ProtectHome=tmpfs", "ProtectHome=yes"))
    assert not inspect_source(repo)["source_stage_ready"]


def test_public_trust_rollback_escalation_fails_closed(tmp_path: Path) -> None:
    repo = fixture(tmp_path)
    (repo / "client/release/rollback-trust.json").write_text(json.dumps({
        "schema_version": 1, "enabled": True, "keys": [],
    }))
    result = inspect_source(repo)
    assert not result["source_stage_ready"]
    assert result["publish_authorized"] is False
    assert result["activation_authorized"] is False


def test_preflight_is_read_only_and_failure_reports_no_secrets(tmp_path: Path) -> None:
    repo = fixture(tmp_path)
    before = {p.relative_to(repo): p.read_bytes() for p in repo.rglob("*") if p.is_file()}
    assert inspect_source(repo)["source_stage_ready"]
    after = {p.relative_to(repo): p.read_bytes() for p in repo.rglob("*") if p.is_file()}
    assert after == before
    (repo / "client/VERSION").write_text("1.3.41")
    result = inspect_source(repo)
    assert result["source_stage_ready"] is False
    assert "keys" not in str(result)
    assert result["pilot_enabled"] is False


def test_pilot_catalog_only_selectable_under_explicit_runtime_guard() -> None:
    from service1.clientflow_releases import (
        ClientFlowCatalogError, load_catalog, resolve_fresh_install_release, resolve_release,
    )
    load_catalog.cache_clear()
    with pytest.raises(ClientFlowCatalogError, match="ingen åben nyinstallation"):
        resolve_fresh_install_release()
    with pytest.raises(ClientFlowCatalogError, match="Versionen kan ikke installeres"):
        resolve_release("1.4.23")
    with pytest.raises(ClientFlowCatalogError, match="findes ikke"):
        resolve_release("1.4.5")
    with pytest.raises(ClientFlowCatalogError, match="findes ikke"):
        resolve_release("1.4.2")
    with pytest.raises(ClientFlowCatalogError, match="findes ikke"):
        resolve_release("1.4.0")
    # Historic 1243 update target no longer exists in the live catalog.
    with pytest.raises(ClientFlowCatalogError, match="findes ikke"):
        resolve_release("1.3.42")
    from service1.clientflow_pilot_1243 import ClientFlowPilot1243Denied, require_pilot_1243
    historic = json_at(ROOT, "scripts/tests/fixtures/clientflow_1243_pre_reset_catalog.json")
    update = historic["releases"][-1]
    assert update["release_id"] == "clientflow-1.3.42-seq-1243"
    assert update["install_modes"] == ["in_place_update"]
    assert update["installable"] is False
    assert update["rollback_allowed"] is False
    with pytest.raises(ClientFlowPilot1243Denied):
        require_pilot_1243(
            client_id=2, current_version="1.3.38", release=update,
            reason="Historical Viborg2 physical pilot", pre_first_activation_repair=False,
            confirm_downgrade=False,
        )
    for implicit in ("latest", "stable", ""):
        with pytest.raises(ClientFlowCatalogError, match="konkret katalogversion"):
            resolve_release(implicit)


def test_source_stage_documented_physical_and_approval_gates() -> None:
    text = (ROOT / "CLIENTFLOW_1.3.42_1243_SOURCE_STAGE.md").read_text(encoding="utf-8")
    for token in (
        "STAGED SOURCE IDENTITY ONLY", "NOT approved", "NOT published",
        "NOT catalog-promoted", "1.3.42", "1243", "Viborg2", "ID 2",
        "1.3.38", "1.3.41", "ProtectHome=tmpfs", "BindPaths=/home/clientflow-kiosk",
        "exact-source", "reproducible", "immutable", "Ubuntu 26.04",
        "Livestream", "Remote Desktop", "automatic rollback", "reboot", "Heidi1",
        "CLIENTFLOW_1243_PILOT_CLIENT_ID", "source commit SHA", "SHA-256",
    ):
        assert token in text, token


def test_1243_files_are_in_source_integrity_manifest() -> None:
    lines = (ROOT / "SHA256SUMS.txt").read_text(encoding="utf-8").splitlines()
    paths = {line.split("  ", 1)[1] for line in lines if line.strip()}
    assert {
        "CLIENTFLOW_1.3.42_1243_SOURCE_STAGE.md",
        "scripts/clientflow_1243_source_preflight.py",
        "scripts/tests/test_clientflow_1243_source_stage.py",
    } <= paths
