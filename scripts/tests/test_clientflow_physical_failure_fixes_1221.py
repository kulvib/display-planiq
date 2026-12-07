from __future__ import annotations

from scripts.tests.qualification_registry_fixture import reviewed_source_identity

import ast
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[2]
HELPER = ROOT / "client/bootstrap/clientflow-fresh-install"
CLI = ROOT / "client/release/lib/clientflow_release/cli.py"
TX = ROOT / "client/release/lib/clientflow_release/transaction.py"
GUARD = ROOT / "client/runtime/clientflow_runtime/browser_guard.py"
SESSION_PREP = ROOT / "client/runtime/clientflow_runtime/display_session_prepare.py"
GUI = ROOT / "client/libexec/local-gui"
QUICK = ROOT / "client/systemd/clientflow-kiosk-quicksettings-guard.service"
VERSION = ROOT / "client/VERSION"
RELEASE_INPUT = ROOT / "client/release/release-input.json"
CATALOG = ROOT / "scripts/tests/fixtures/clientflow_1243_pre_reset_catalog.json"

LEGACY_GUI_SHA256 = "027804da4cf3e722ce42a6d7760aa55a1a8f30d901bfc532a1cf63e22d5ba936"
LEGACY_STATUS_MAP_SHA256 = "9e6f01fbbe4b23f1458cc2740cea1bc43777499f8d4da3bd83f2a474fb7e74b4"


def _source(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _class_tuple(source: str, class_name: str, name: str):
    tree = ast.parse(source)
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            for statement in node.body:
                if isinstance(statement, ast.Assign):
                    if any(isinstance(target, ast.Name) and target.id == name for target in statement.targets):
                        return ast.literal_eval(statement.value)
    raise AssertionError(f"{class_name}.{name} not found")


def _method_local_tuple(source: str, class_name: str, method_name: str, name: str):
    tree = ast.parse(source)
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            for statement in node.body:
                if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)) and statement.name == method_name:
                    for child in ast.walk(statement):
                        if isinstance(child, ast.Assign) and any(
                            isinstance(target, ast.Name) and target.id == name for target in child.targets
                        ):
                            return ast.literal_eval(child.value)
    raise AssertionError(f"{class_name}.{method_name} local {name} not found")

def test_approved_1338_1239_fresh_install_selector_keeps_update_blocked():
    # 1.3.38 only gains fresh-install authority after immutable Render publication.
    assert VERSION.read_text(encoding="utf-8").strip() == reviewed_source_identity(ROOT)[0]
    release_input = json.loads(_source(RELEASE_INPUT))
    assert release_input["release_sequence"] == reviewed_source_identity(ROOT)[1]
    assert release_input["minimum_ubuntu_lts"] == "26.04"
    assert release_input["architecture"] == "amd64"
    assert release_input["runtime_python"] == "3.13.14"

    catalog = json.loads(_source(CATALOG))
    assert catalog["catalog_sequence"] == 1243
    assert catalog["latest_stable"] == "1.3.38"
    assert catalog["default_install_version"] == "1.3.38"
    selected = catalog["releases"][0]
    assert selected["release_id"] == "clientflow-1.3.38-seq-1239"
    assert selected["release_sequence"] == 1239
    assert catalog["catalog_sequence"] == 1243  # preserved pre-reset fixture
    assert release_input["release_sequence"] == reviewed_source_identity(ROOT)[1]
    assert selected["installable"] is True
    assert selected["update_allowed"] is False
    assert selected["install_modes"] == ["fresh_install"]
    assert "ikke fysisk verificeret" in selected["block_reason"]
    pilot = catalog["releases"][1]
    assert pilot["release_id"] == "clientflow-1.3.40-seq-1241"
    assert pilot["release_sequence"] == 1241
    assert pilot["status"] == "supported"
    assert pilot["installable"] is False
    assert pilot["update_allowed"] is True
    assert pilot["rollback_allowed"] is False
    assert pilot["install_modes"] == ["in_place_update"]
    assert pilot["min_current_version"] == pilot["max_current_version"] == "1.3.38"
    assert all(item.get("release_sequence") not in (1228, 1240) for item in catalog["releases"])

def test_dispatch_uses_staged_immutable_release_cli_not_stable_updater():
    source = _source(HELPER)
    assert "STABLE_UPDATER" not in source
    assert '"-P", "-m", "clientflow_release", "activate"' in source
    assert 'release_root / "runtime/bin/python"' in source
    assert 'release_root / "release/lib/clientflow_release/__init__.py"' in source
    assert '"PYTHONDONTWRITEBYTECODE": "1"' in source
    assert '"PYTHONNOUSERSITE": "1"' in source
    assert '"PYTHONPATH": str(release_root / "release/lib")' in source
    assert "--expected-release-approval-reference" in source


def test_fresh_install_materializes_graphical_login_before_reboot_and_activation_requires_kiosk_wayland():
    helper = _source(HELPER)
    session_prepare = _source(SESSION_PREP)
    cli = _source(CLI)
    assert 'state.get("status") != "pending_manual_activation"' in helper
    assert '"clientflow_runtime.display_session_prepare"' in helper
    assert '_prepare_pre_activation_graphical_session()' in helper
    queue = helper[helper.index("def _queue_controlled_pre_activation_reboot"):helper.index("def _prompt")]
    assert '[str(SYSTEMCTL), "--no-block", "--check-inhibitors=no", "reboot"]' in queue
    assert "timeout=10" in queue
    assert '"--force"' not in queue
    customer_start = helper.index("def _customer_install")
    post_install = helper[customer_start:helper.index("def main()", customer_start)]
    assert post_install.index("_prepare_pre_activation_graphical_session()") < post_install.index("_install_activation_waiter()")
    assert post_install.index("_install_activation_waiter()") < post_install.index('confirmed_reboot("pre-activation reboot før backend-godkendelse", seconds=5)')
    assert "_apply_customer_kiosk_lockdown()" not in post_install
    assert "_stage_post_final_reboot_acceptance()" not in post_install
    assert "_queue_controlled_pre_activation_reboot()" not in post_install
    assert 'prepare_graphical_login_baseline' in session_prepare
    assert '_ensure_exact_chrome' not in session_prepare
    assert '_prepare_system_kiosk_policy' not in session_prepare
    assert 'props.get("Name") == KIOSK_USER' in helper
    assert 'props.get("Seat") == "seat0"' in helper
    assert 'props.get("Remote") == "no"' in helper
    assert 'props.get("Type") == "wayland"' in helper
    assert '[str(LOGINCTL), "activate", session_id]' in helper
    assert cli.count('"automatic_reboot": False') == 2
    assert cli.count('"pre_activation_reboot_required": True') == 2
    assert cli.count('"reboot_reason": "establish_kiosk_wayland_session_before_manual_activation"') == 2


def test_activation_health_excludes_only_explicitly_optional_units():
    tx = _source(TX)
    quick = _source(QUICK)
    post_final = _source(ROOT / "client/systemd/clientflow-post-final-reboot-acceptance.service")
    marker = "# ClientFlow-Activation-Health: optional"
    assert f'_ACTIVATION_HEALTH_OPTIONAL_MARKER = "{marker}"' in tx
    assert marker in quick
    assert marker in post_final
    fn = tx[tx.index("def _expected_active_units("):tx.index("def _health_check(")]
    assert '"WantedBy=clientflow.target" in text' in fn
    assert "_ACTIVATION_HEALTH_OPTIONAL_MARKER in text" in fn
    executable = "\n".join(line for line in fn.splitlines() if not line.lstrip().startswith(("#", '"""')))
    assert "ConditionPathExists" not in executable
    assert "ConditionPathExists=" not in executable


def test_browser_guard_is_quiet_when_chrome_is_intentionally_unavailable_but_reports_empty_running_chrome():
    source = _source(GUARD)
    assert 'VERSION = "1.7.0"' in source
    assert "return None" in source[source.index("def get_tabs():"):source.index("def is_main_page_target")]
    run_once = source[source.index("async def run_once"):source.index("async def _async_main")]
    assert "if tab_payload is None:" in run_once
    assert "return None" in run_once
    main = source[source.index("async def _async_main"):source.index("def main()")]
    assert "chrome_ready = run_result is not None" in main
    assert "if chrome_ready:" in main
    assert 'log("Ingen main page http(s)-tabs fundet i kørende Chrome.")' in main
    assert "Ingen main page http(s)-tabs fundet eller Chrome ikke klar." not in main


def test_gui_matches_deployed_1_1_19_visible_structure_and_order():
    source = _source(GUI)
    sections = [
        '_frame("Handlinger")',
        '_frame("Systeminfo")',
        '_frame("Kioskinfo")',
        '_frame("Netværksinfo")',
        '_frame("Kalender – næste 7 dage")',
    ]
    positions = [source.index(token) for token in sections]
    assert positions == sorted(positions)
    assert 'title="ClientFlow Status"' in source
    assert 'Gtk.Button(label="Start kiosk")' in source
    assert 'Gtk.Button(label="Stop kiosk")' in source
    # The GUI now matches the legacy primary action geometry exactly: no
    # administrator-switch extension is exposed in the appliance status UI.
    assert 'Gtk.Button(label="Skift til administrator")' not in source
    assert 'SWITCH_USER_HELPER' not in source
    assert 'shell=True' not in source
    assert 'Gtk.Label(label="ClientFlow"' not in source
    # Preserve the original copy affordance while using an icon that renders
    # reliably in GTK4/Wayland instead of the font-dependent legacy glyph.
    assert 'button = Gtk.Button.new_from_icon_name("edit-copy-symbolic")' in source
    assert 'button.connect("clicked", lambda _button, selected=key: self._copy(selected))' in source
    assert 'clipboard.set(value)' in source
    assert 'clipboard.set_text(value)' not in source
    assert 'clipboard.read_text_async(None, on_read)' in source
    assert 'actual = _clipboard.read_text_finish(result)' in source
    assert 'if actual != value:' in source
    assert 'ok.set_text("Kopieret!")' in source
    assert "GLib.timeout_add(1500, clear)" in source


def test_gui_system_network_kiosk_and_calendar_fields_match_deployed_legacy_contract():
    source = _source(GUI)
    assert _class_tuple(source, "ClientFlowWindow", "SYSTEM_FIELDS") == (
        ("Klient ID", "client_id"),
        ("Navn / Lokation", "name_locality"),
        ("Backend-status", "backend"),
        ("ClientFlow version", "version"),
        # 1.4 extends the existing layout with host inventory, retaining all legacy fields.
        ("Ubuntu version", "ubuntu_version"),
        ("Ledig diskplads", "disk_free"),
        ("RAM i brug", "memory_used"),
        ("Backend sync", "backend_sync"),
        ("Kalender service", "calendar_service"),
        ("Browser Guard", "browser_guard"),
        ("Remote terminal", "terminal"),
        ("Admin terminal", "admin_terminal"),
        ("Remote desktop", "remote_desktop"),
        ("ClientFlow update", "update"),
        ("Ubuntu update", "ubuntu_update"),
        ("Firmware update", "firmware_update"),
        # 61B-2A adds explicit update-maintenance state without changing the
        # identity, order, or key names of the deployed legacy fields.
        ("Vedligeholdelse", "maintenance"),
        ("Livestream", "livestream"),
        ("Oppetid", "uptime"),
    )
    assert _class_tuple(source, "ClientFlowWindow", "NETWORK_FIELDS") == (
        ("Aktiv forbindelse", "network_active"),
        ("Aktiv IP", "network_active_ip"),
        ("Aktivt interface", "network_active_interface"),
        ("Aktiv MAC", "network_active_mac"),
        ("WiFi IP", "network_wifi_ip"),
        ("WiFi MAC", "network_wifi_mac"),
        ("LAN IP", "network_lan_ip"),
        ("LAN MAC", "network_lan_mac"),
    )
    assert _method_local_tuple(source, "ClientFlowWindow", "_build", "kiosk_fields") == (
        ("Kiosk URL", "kiosk_url"),
        ("Status", "operational_status"),
        ("Kiosk browser status", "display"),
        ("Fuldskærm", "browser_fullscreen"),
        ("Aktuel skærm", "resolution_current"),
        ("Backend-valgt", "resolution_desired"),
        ("Skærmstatus", "resolution_status"),
    )
    assert '"Auto refresh"' not in source
    assert '"browser_refresh"' not in source
    for token in (
        '("Dato", "Status", "Åbner", "Lukker")',
        '"💤 Skærm slukket — klient online"',
        'version = _version_display()',
        'self._set("version", version, COLOR_GRAY if version == "v-" else COLOR_GREEN)',
        'for key, value in _local_system_info().items():',
        '"Pending / Venter på godkendelse"',
        '"Pending – venter på godkendelse"',
        'DISPLAY_RESOLUTION_PRESET_LABELS',
    ):
        assert token in source


def test_gui_visual_constants_responsiveness_no_scroll_and_wrapping_match_contract():
    source = _source(GUI)
    expected = {
        'COLOR_GREEN = "#218739"',
        'COLOR_RED = "#cc3333"',
        'COLOR_ORANGE = "#ffa500"',
        'COLOR_GRAY = "#888888"',
        'COLOR_BG = "#f4f6fa"',
        'COLOR_BLUE = "#1E88E5"',
        "GUI_PANEL_WIDTH_RATIO = 0.43",
        "GUI_PANEL_HEIGHT_RATIO = 0.98",
        "GUI_PANEL_MIN_WIDTH = 420",
        "GUI_PANEL_MIN_HEIGHT = 620",
        "GUI_PANEL_MAX_WIDTH = 900",
        "GUI_COMPACT_MAX_WIDTH = 760",
        "GUI_LARGE_MAX_WIDTH = 1100",
        "GUI_COMPACT_WIDTH_RATIO = 0.56",
        "GUI_LARGE_WIDTH_RATIO = 0.34",
        "GUI_COMPACT_SCALE_MIN = 0.66",
        "GUI_STANDARD_SCALE_MAX = 1.02",
        "GUI_LARGE_SCALE_MAX = 1.22",
        "GUI_CALENDAR_VISIBLE_DAYS = 7",
        "self.set_resizable(False)",
        "action_grid.set_column_homogeneous(True)",
        "GLib.timeout_add_seconds(1, self.refresh)",
        "value.set_wrap(False)",
        "value.set_ellipsize(Pango.EllipsizeMode.END)",
        "font-family: Arial, sans-serif",
        ".start-button {{ background-image: none; background-color: #4BB543; }}",
        'ratios = (0.34, 0.16, 0.20, 0.20)',
        'ratios = (0.38, 0.17, 0.19, 0.19)',
    }
    for token in expected:
        assert token in source
    assert "Gtk.ScrolledWindow" not in source
    assert "geometry.width * scale" not in source
    assert "geometry.height * scale" not in source
    assert "value.set_wrap(True)" not in source
    assert "value.set_ellipsize(Pango.EllipsizeMode.NONE)" not in source
    assert "system_columns = Gtk.Box" not in source
    assert re.search(r'hidden_network = \{"network_active_mac", "network_wifi_mac", "network_lan_mac"\}', source)


def test_gui_parity_reference_is_explicit_and_immutable_in_test_contract():
    assert re.fullmatch(r"[0-9a-f]{64}", LEGACY_GUI_SHA256)
    assert re.fullmatch(r"[0-9a-f]{64}", LEGACY_STATUS_MAP_SHA256)
