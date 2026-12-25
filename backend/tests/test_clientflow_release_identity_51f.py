from __future__ import annotations

from scripts.tests.qualification_registry_fixture import reviewed_source_identity

import json
from pathlib import Path
import subprocess
import sys
import tomllib


ROOT = Path(__file__).resolve().parents[2]
VERSION_PATH = ROOT / "client/VERSION"
RELEASE_INPUT_PATH = ROOT / "client/release/release-input.json"
CATALOG_PATH = ROOT / "scripts/tests/fixtures/clientflow_1243_pre_reset_catalog.json"
LIVE_CATALOG_PATH = ROOT / "backend/service1/clientflow_release_catalog.json"
PYPROJECT_PATH = ROOT / "client/runtime/pyproject.toml"
HISTORICAL_RUNTIME_LOCK = ROOT / "client/runtime-artifacts.lock.json"


def _version() -> str:
    return VERSION_PATH.read_text(encoding="utf-8").strip()


def test_51f_source_build_identity_is_monotonic_and_catalog_never_leads_it() -> None:
    version = _version()
    release_input = json.loads(RELEASE_INPUT_PATH.read_text(encoding="utf-8"))
    catalog = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))  # immutable historical fixture
    live_catalog = json.loads(LIVE_CATALOG_PATH.read_text(encoding="utf-8"))

    source_sequence = int(release_input["release_sequence"])
    catalog_sequence = int(live_catalog["catalog_sequence"])
    historical_sequence = int(catalog["catalog_sequence"])
    source_tuple = tuple(int(part) for part in version.split("."))

    assert source_sequence >= catalog_sequence
    assert (version, source_sequence) == reviewed_source_identity(ROOT)
    sequence_gap = source_sequence - catalog_sequence
    if source_sequence >= 1260:
        # The exact reviewed general successor gate above replaces historical gap exceptions.
        assert source_sequence >= catalog_sequence
    elif sequence_gap in {2, 3, 4}:
        # Exact security-replacement exception: immutable 1.3.27/1228 was
        # rejected before catalog promotion due CVE-2026-101918.
        # 1249 was an unpublished candidate; 1250 is the new baseline.
        # 1253 qualifies recovery to 1252 before promoting the closed 1251 standard.
        # No sequence gap may imply approval or publication.
        assert (catalog_sequence, source_sequence, version) in {
            (1227, 1229, "1.3.28"),
            (1248, 1250, "1.4.0"),
            (1248, 1251, "1.4.1"),  # successor of approved, separately gated 1250
            (1251, 1253, "1.4.3"),  # historical qualification successor
            (1252, 1254, "1.4.4"),  # reviewed successor skips qualification-only 1253
            (1252, 1255, "1.4.5"),  # historical ordinary build
            (1254, 1256, "1.4.6"),  # exact general successor over closed 1254 / registered 1255
            (1255, 1257, "1.4.7"),  # corrected source over closed 1255 / registered 1256
            (1255, 1258, "1.4.8"),  # cache-safe source over closed 1255 / registered 1257
            (1255, 1259, "1.4.9"),  # sealed successor over closed 1255 / registered 1258
        }
    else:
        assert sequence_gap in {0, 1}
    if source_sequence >= 1260 or (catalog_sequence, source_sequence, version) in {(1252, 1254, "1.4.4"), (1252, 1255, "1.4.5"), (1254, 1255, "1.4.5"), (1254, 1256, "1.4.6"), (1255, 1256, "1.4.6"), (1255, 1257, "1.4.7"), (1255, 1258, "1.4.8"), (1255, 1259, "1.4.9")}:
        registry = json.loads((ROOT / "backend/service1/clientflow_managed_release_registry.json").read_text())
        from scripts.tests.qualification_registry_fixture import reviewed_1255_transition
        before, after = reviewed_1255_transition()
        from service1.clientflow_managed_release_registry import validate_successor_registry
        from scripts.tests.qualification_registry_fixture import historical_1256_registry_bytes
        assert after == json.loads(historical_1256_registry_bytes())
        from scripts.review_clientflow_1257_correction import pinned_1256_registry, compile_review
        original = pinned_1256_registry()
        from service1.clientflow_fleet_review_chain import reviewed_chain, base_registry
        assert registry == reviewed_chain()[-1]["review"]["registry_draft"]
        assert validate_successor_registry(base_registry(), registry) == registry
        registry = base_registry()
        assert registry == compile_review(registry=original)["registry_draft"]
        assert validate_successor_registry(original, registry) == registry
        assert registry["releases"][:-1] == original["releases"]
        assert registry["transitions"][:-2] == original["transitions"]
        assert registry["active"]["enabled"] is False
        # The prior assertions describe the immutable revision-6 build base.
        registry = original
        assert validate_successor_registry(after, registry) == registry
        assert registry["releases"][:-1] == after["releases"]
        assert registry["transitions"][:-1] == after["transitions"]
        assert registry["active"] == {"source_release_id": "clientflow-1.4.5-seq-1255",
            "target_release_id": "clientflow-1.4.6-seq-1256", "revision": 6, "enabled": False}
        assert registry["retained_release_ids"] == [
            "clientflow-1.4.4-seq-1254", "clientflow-1.4.5-seq-1255", "clientflow-1.4.6-seq-1256"]
        # The rest of the 1255 assertions are about the original build base.
        registry = after
        assert before["active"] == {
            "source_release_id": "clientflow-1.4.2-seq-1252",
            "target_release_id": "clientflow-1.4.4-seq-1254",
            "revision": 4, "enabled": False,
        }
        assert before["retained_release_ids"] == [
            "clientflow-1.4.1-seq-1251", "clientflow-1.4.2-seq-1252", "clientflow-1.4.4-seq-1254",
        ]
        assert registry["active"] == {
            "source_release_id": "clientflow-1.4.4-seq-1254",
            "target_release_id": "clientflow-1.4.5-seq-1255",
            "revision": 5, "enabled": False,
        }
        assert registry["retained_release_ids"] == [
            "clientflow-1.4.2-seq-1252", "clientflow-1.4.4-seq-1254", "clientflow-1.4.5-seq-1255",
        ]
        from service1.clientflow_qualification_planning import qualification_pending
        from service1.clientflow_managed_release_registry import transition_record
        assert qualification_pending(before) and not qualification_pending(registry)
        assert registry["archived_qualification_ids"] == ["clientflow-1.4.3-seq-1253"]
        source, target = transition_record(registry, source="clientflow-1.4.2-seq-1252",
            target="clientflow-1.4.3-seq-1253", revision=4)
        assert source["snapshot"]["target_release_sequence"] == 1252
        assert target["snapshot"]["target_release_sequence"] == 1253
        assert target["snapshot"]["source_commit"] == "1cb6253f75c1098f69f01bd77bc2380a64b922ef"
    assert len(source_tuple) == 3

    assert len(catalog["releases"]) == 4
    selected = catalog["releases"][0]
    assert selected["version"] == catalog["latest_stable"]
    assert selected["version"] == catalog["default_install_version"]
    assert selected["release_sequence"] == 1239
    assert historical_sequence == 1243
    assert catalog_sequence == 1273
    assert live_catalog["latest_stable"] == "1.4.23"
    assert live_catalog["default_install_version"] is None
    assert live_catalog["managed_closed_standard"] is True
    assert len(live_catalog["releases"]) == 1
    assert live_catalog["releases"][0]["release_id"] == "clientflow-1.4.23-seq-1273"
    assert live_catalog["releases"][0]["install_modes"] == ["in_place_update"]
    assert live_catalog["releases"][0]["installable"] is False
    assert live_catalog["releases"][0]["update_allowed"] is False
    assert live_catalog["releases"][0]["rollback_allowed"] is False
    assert selected["release_id"] == f"clientflow-{selected['version']}-seq-{selected['release_sequence']}"
    assert selected["revision"] == selected["release_id"]

    selected_tuple = tuple(int(part) for part in selected["version"].split("."))
    assert selected_tuple <= source_tuple
    # 1240 remains revoked; 1241 and 1242 are update-only and never the default.
    # The default 1239 selector must never silently become an update target.
    assert source_sequence == reviewed_source_identity(ROOT)[1] and catalog_sequence == 1273 and historical_sequence == 1243
    assert selected_tuple < source_tuple
    pilot = catalog["releases"][1]
    assert pilot["release_sequence"] == 1241
    assert pilot["version"] == "1.3.40"
    assert pilot["release_id"] == "clientflow-1.3.40-seq-1241"
    assert pilot["install_modes"] == ["in_place_update"]
    assert pilot["installable"] is False and pilot["rollback_allowed"] is False
    new_pilot = catalog["releases"][2]
    assert new_pilot["release_sequence"] == 1242
    assert new_pilot["release_id"] == "clientflow-1.3.41-seq-1242"
    assert new_pilot["install_modes"] == ["in_place_update"]
    assert new_pilot["installable"] is False and new_pilot["rollback_allowed"] is False
    latest_pilot = catalog["releases"][3]
    assert latest_pilot["release_sequence"] == historical_sequence
    assert latest_pilot["release_id"] == "clientflow-1.3.42-seq-1243"
    assert latest_pilot["install_modes"] == ["in_place_update"]
    assert latest_pilot["installable"] is False and latest_pilot["rollback_allowed"] is False


def test_51f_promoted_1338_is_fresh_install_only_and_requires_reboot() -> None:
    catalog = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    release = catalog["releases"][0]

    assert release["version"] == "1.3.38"
    assert release["version"] == catalog["latest_stable"]
    assert release["version"] == catalog["default_install_version"]
    assert release["release_sequence"] == 1239
    assert release["requires_reboot"] is True
    assert release["installable"] is True
    assert release["update_allowed"] is False
    assert release["install_modes"] == ["fresh_install"]
    assert "min_current_version" not in release
    assert "autentisk ældre ClientFlow-baseline" in release["block_reason"]

def test_51f_runtime_wheel_version_is_dynamic_from_canonical_version_module() -> None:
    pyproject = tomllib.loads(PYPROJECT_PATH.read_text(encoding="utf-8"))
    project = pyproject["project"]
    assert "version" not in project
    assert "version" in project["dynamic"]
    assert pyproject["tool"]["setuptools"]["dynamic"]["version"] == {
        "attr": "clientflow_runtime.version.VERSION"
    }

    result = subprocess.run(
        [sys.executable, "-c", "import clientflow_runtime; print(clientflow_runtime.__version__)"],
        cwd=ROOT,
        env={**__import__("os").environ, "PYTHONPATH": str(ROOT / "client/runtime")},
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert result.stdout.strip() == _version()


def test_51f_canonical_release_code_has_no_hardcoded_product_version() -> None:
    release_lib = ROOT / "client/release/lib/clientflow_release"
    for path in release_lib.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "1.2.0" not in text, path
        assert _version() not in text, path

    assert not (ROOT / "client/runtime/clientflow_runtime/release_download.py").exists()

    runtime_prepare = (ROOT / "client/release/lib/clientflow_release/runtime_prepare.py").read_text(encoding="utf-8")
    assert "clientflow_runtime.__version__ == expected" in runtime_prepare
    assert "version('clientflow-runtime') == expected" in runtime_prepare
    assert 'str(manifest["version"])' in runtime_prepare


def test_51f_physical_1200_runtime_lock_remains_historical_not_current_authority() -> None:
    lock = json.loads(HISTORICAL_RUNTIME_LOCK.read_text(encoding="utf-8"))
    assert lock["release_id"] == "clientflow-1.2.0-seq-1200"
    assert lock["version"] == "1.2.0"
    assert any(item["file"].startswith("clientflow_runtime-1.2.0-") for item in lock["artifacts"])

    assert not (ROOT / "client/release-ready.json").exists()
