"""Unprivileged Display runtime for the canonical Google Chrome kiosk process."""
from __future__ import annotations

import grp
import json
import os
from pathlib import Path
import pwd
import selectors
import shutil
import signal
import socket
import stat
import subprocess
import time
import asyncio
from concurrent.futures import Future, ThreadPoolExecutor
import urllib.request
from typing import Any
from urllib.parse import urlsplit

import websockets

from .browser_fullscreen import probe_browser_fullscreen
from .browser_document import probe_browser_observation
from .display_internet import InternetMonitor
from .kiosk_consent import CONSENT_CSS, early_protection_script
from .atomic import atomic_write_json
from .display_shared_file import atomic_write_shared_json
from . import display_resolution
from . import chrome_profile_storage
from . import update_maintenance, release_public_status
from .logging_utils import configure_logging
from .unix_rpc import RpcError, encode_message, read_message

STATE_DIR = Path(os.getenv("CLIENTFLOW_DISPLAY_STATE_DIR", "/var/lib/clientflow/display-runtime"))
RUNTIME_DIR = Path(os.getenv("CLIENTFLOW_DISPLAY_RUNTIME_DIR", "/run/clientflow/display"))
CONFIG_PATH = STATE_DIR / "configuration.json"
SOCKET_PATH = RUNTIME_DIR / "runtime.sock"
STATUS_PATH = STATE_DIR / "runtime-status.json"
PID_PATH = RUNTIME_DIR / "browser.pid"
PROFILE_DIR = STATE_DIR / "browser-profile"
CHROME_XDG_ROOT = STATE_DIR / "chrome-xdg"
CHROME_XDG_CONFIG = CHROME_XDG_ROOT / "config"
CHROME_XDG_CACHE = CHROME_XDG_ROOT / "cache"
CHROME_XDG_DATA = CHROME_XDG_ROOT / "data"
CHROME_BINARY = Path("/usr/bin/google-chrome-stable")
CHROME_DEBUG_URL = os.getenv("CLIENTFLOW_CHROME_DEBUG_URL", "http://127.0.0.1:9222/json")
CHROME_CDP_STARTUP_TIMEOUT_SECONDS = float(os.getenv("CLIENTFLOW_CHROME_CDP_STARTUP_TIMEOUT_SECONDS", "12"))
# Registered with CDP before Page.navigate, so recognised consent UI never
# paints even on the first load.  Countdown styles are deliberately separate.
EARLY_KIOSK_CSS = CONSENT_CSS + """
#tm-kiosk-bar, #tm-kiosk-text {
  pointer-events: none !important;
  z-index: 2147483647 !important;
}
:fullscreen #tm-kiosk-bar, :fullscreen #tm-kiosk-text,
:-webkit-full-screen #tm-kiosk-bar, :-webkit-full-screen #tm-kiosk-text {
  display: none !important;
  visibility: hidden !important;
  opacity: 0 !important;
}
"""
CONTROL_GROUP_NAME = os.getenv("CLIENTFLOW_DISPLAY_CONTROL_GROUP", "clientflow-display-control")
_ALLOWED_CONFIGURATION_KEYS = {"schema_version", "revision", "kiosk_url", "browser_refresh_interval_sec"}
BOOT_START_COUNTDOWN_SECONDS = 10
CONFIGURATION_START_COUNTDOWN_SECONDS = 10
MANUAL_START_COUNTDOWN_SECONDS = 10
RESET_BROWSER_COUNTDOWN_SECONDS = 10
DISPLAY_SLEEP_COUNTDOWN_SECONDS = 10
BOOT_ID_PATH = Path("/proc/sys/kernel/random/boot_id")
BOOT_MARKER_PATH = STATE_DIR / "browser-boot.json"
CALENDAR_PREVIEW_PATH = STATE_DIR / "calendar-preview.json"
LOCAL_GUI_STATUS_PATH = STATE_DIR / "local-gui-status.json"
LOCAL_DISPLAY_POWER_PATH = STATE_DIR / "local-display-power.json"
DISPLAY_RESOLUTION_PATH = STATE_DIR / "display-resolution.json"
DISPLAY_RESOLUTION_DESIRED_PATH = STATE_DIR / "display-resolution-desired.json"
LOCAL_GUI_SCRIPT = Path("/opt/clientflow/active/client-runtime/libexec/local-gui")
MAINTENANCE_SCREEN_SCRIPT = Path("/opt/clientflow/active/client-runtime/libexec/update-maintenance-screen")
SYSTEM_PYTHON = Path("/usr/bin/python3")
PREACTIVATION_HANDOFF_PATH = Path(
    os.getenv(
        "CLIENTFLOW_PREACTIVATION_HANDOFF_PATH",
        "/run/clientflow/preactivation-gui-handoff.json",
    )
)
ACTIVE_ROOT = Path(os.getenv("CLIENTFLOW_ACTIVE_ROOT", "/opt/clientflow/active"))


class DisplayRuntime:
    def __init__(self) -> None:
        self.logger = configure_logging("clientflow.display.runtime")
        self.browser: subprocess.Popen[bytes] | None = None
        self._expected_chrome_version: str | None = None
        self._running_chrome_identity: tuple[int, str] | None = None
        self.local_gui: subprocess.Popen[bytes] | None = None
        self.maintenance_screen: subprocess.Popen[bytes] | None = None
        self.next_maintenance_screen_attempt = 0.0
        self.external_local_gui_pid: int | None = None
        self.configuration: dict[str, Any] = self._load_configuration()
        self.browser_requested = bool(self.configuration.get("kiosk_url"))
        self.next_start_attempt = 0.0
        self.next_gui_start_attempt = 0.0
        self.next_resolution_probe = 0.0
        self.boot_start_pending = False
        self.browser_fullscreen = "unknown"
        self.browser_fullscreen_at: float | None = None
        self.browser_fullscreen_pid: int | None = None
        self.next_fullscreen_probe = 0.0
        self.fullscreen_future: Future[dict[str, Any]] | None = None
        self.fullscreen_future_pid: int | None = None
        self.fullscreen_future_configuration: tuple | None = None
        self.browser_document: dict[str, Any] | None = None
        self.browser_document_binding: tuple | None = None
        self._last_status_payload: dict[str, Any] = {}
        self.display_power = self._load_display_power()
        self.internet = InternetMonitor()
        self.shared_group_gid: int | None = None

    @staticmethod
    def _control_group_gid() -> int:
        try:
            return grp.getgrnam(CONTROL_GROUP_NAME).gr_gid
        except KeyError as exc:
            raise RuntimeError("Display control-gruppen mangler") from exc

    def _prepare_shared_permissions(self) -> None:
        gid = self._control_group_gid()
        for directory in (STATE_DIR, RUNTIME_DIR):
            directory.mkdir(parents=True, exist_ok=True)
            os.chown(directory, -1, gid)
            os.chmod(directory, 0o750)
        for path, mode in ((CONFIG_PATH, 0o640), (STATUS_PATH, 0o640)):
            if path.exists():
                os.chown(path, -1, gid)
                os.chmod(path, mode)
        self.shared_group_gid = gid

    def _load_configuration(self) -> dict[str, Any]:
        try:
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError("Displaykonfiguration er ugyldig") from exc
        if not isinstance(data, dict):
            raise RuntimeError("Displaykonfiguration skal være et objekt")
        return self._validate_configuration(data)

    @staticmethod
    def _load_display_power() -> str:
        try:
            value = json.loads(LOCAL_DISPLAY_POWER_PATH.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return "unknown"
        state = str(value.get("state") or "") if isinstance(value, dict) else ""
        return state if state in {"on", "off"} else "unknown"

    def _document_binding(self):
        if not self.browser or self.browser.poll() is not None:
            return None
        return (self.browser.pid, self.configuration.get("revision"), self.configuration.get("kiosk_url"))

    def _document_snapshot(self, state):
        binding = self._document_binding()
        if (state != "running" or binding is None
                or getattr(self, "browser_document_binding", None) != binding):
            return None
        return getattr(self, "browser_document", None)

    def _status(self, state: str, **details: Any) -> None:
        payload = {
            "schema_version": 1,
            "configuration_revision": self.configuration.get("revision") if self.configuration else None,
            "configuration_schema_version": self.configuration.get("schema_version") if self.configuration else None,
            "browser_refresh_interval_sec": self.configuration.get("browser_refresh_interval_sec", 900) if self.configuration else 900,
            "state": state,
            "browser_pid": self.browser.pid if self.browser and self.browser.poll() is None else None,
            "browser_requested": bool(self.browser_requested),
            "internet_access": getattr(getattr(self, "internet", None), "state", "unknown"),
            "internet_check_updated_at": getattr(getattr(self, "internet", None), "last_checked_at", None),
            "display_power": self.display_power,
            "browser_fullscreen": (
                self.browser_fullscreen
                if state == "running" and self.browser and self.browser.poll() is None
                and self.browser.pid == self.browser_fullscreen_pid else "unknown"
            ),
            "browser_fullscreen_updated_at": (
                self.browser_fullscreen_at
                if state == "running" and self.browser and self.browser.poll() is None
                and self.browser.pid == self.browser_fullscreen_pid else None
            ),
            "browser_document": self._document_snapshot(state),
            "chrome_running_version": (
                self._running_chrome_identity[1]
                if state == "running" and self.browser and self.browser.poll() is None
                and self._running_chrome_identity is not None
                and self._running_chrome_identity[0] == self.browser.pid else None
            ),
            "updated_at": time.time(),
            **details,
        }
        self._last_status_payload = payload
        atomic_write_shared_json(STATUS_PATH, payload, mode=0o640, group_gid=self.shared_group_gid)

    def _poll_browser_fullscreen(self, executor: ThreadPoolExecutor) -> None:
        """Read CDP off-thread; never block the runtime's control socket."""
        live_pid = self.browser.pid if self.browser and self.browser.poll() is None else None
        future = self.fullscreen_future
        if future is not None and future.done():
            try:
                measured = future.result()
            except Exception:
                measured = "unknown"
            probe_pid = self.fullscreen_future_pid
            probe_configuration = getattr(self, "fullscreen_future_configuration", None)
            self.fullscreen_future = None
            self.fullscreen_future_pid = None
            self.fullscreen_future_configuration = None
            current = self._last_status_payload
            if (
                live_pid is not None and live_pid == probe_pid
                and current.get("state") == "running" and current.get("browser_pid") == live_pid
            ):
                # Accept the previous string contract in legacy fixtures;
                # a current probe returns the paired document observation.
                fullscreen = measured.get("fullscreen") if isinstance(measured, dict) else measured
                self.browser_fullscreen = fullscreen if fullscreen in {"fullscreen", "windowed"} else "unknown"
                self.browser_fullscreen_at = time.time()
                self.browser_document = None
                self.browser_document_binding = None
                if (isinstance(measured, dict) and probe_configuration is not None
                        and probe_configuration == self._document_binding()):
                    document = measured.get("document")
                    if isinstance(document, dict):
                        self.browser_document = {**document, "schema_version": 2 if "surface" in document else 1,
                            "browser_pid": live_pid, "configuration_revision": probe_configuration[1],
                            "observed_at": self.browser_fullscreen_at}
                        self.browser_document_binding = probe_configuration
                self.browser_fullscreen_pid = live_pid
                # Preserve the last Chrome event and countdown timestamp.
                updated = {
                    **current,
                    "browser_fullscreen": self.browser_fullscreen,
                    "browser_fullscreen_updated_at": self.browser_fullscreen_at,
                    "browser_document": self._document_snapshot("running"),
                }
                self._last_status_payload = updated
                atomic_write_shared_json(STATUS_PATH, updated, mode=0o640, group_gid=self.shared_group_gid)
        if (
            self.fullscreen_future is None
            and live_pid is not None
            and self._last_status_payload.get("state") == "running"
            and time.monotonic() >= self.next_fullscreen_probe
        ):
            self.next_fullscreen_probe = time.monotonic() + 10.0
            self.fullscreen_future_pid = live_pid
            self.fullscreen_future_configuration = self._document_binding()
            # Preserve the old probe for a runtime without a configured URL.
            if self.configuration.get("kiosk_url"):
                self.fullscreen_future = executor.submit(probe_browser_observation, self.configuration["kiosk_url"])
            else:
                self.fullscreen_future = executor.submit(probe_browser_fullscreen)

    @staticmethod
    def _boot_id() -> str | None:
        try:
            value = BOOT_ID_PATH.read_text(encoding="ascii").strip()
        except OSError:
            return None
        return value or None

    def _boot_start_required(self) -> bool:
        boot_id = self._boot_id()
        if not boot_id:
            return False
        try:
            current = json.loads(BOOT_MARKER_PATH.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            current = {}
        return not (isinstance(current, dict) and current.get("boot_id") == boot_id)

    def _mark_browser_start_this_boot(self) -> None:
        boot_id = self._boot_id()
        if not boot_id:
            return
        atomic_write_shared_json(
            BOOT_MARKER_PATH,
            {
                "schema_version": 1,
                "boot_id": boot_id,
                "countdown_reason": "system_start",
                "countdown_seconds": BOOT_START_COUNTDOWN_SECONDS,
                "updated_at": time.time(),
            },
            mode=0o640,
            group_gid=self.shared_group_gid,
        )

    def _start_browser_with_boot_policy(self) -> dict[str, Any]:
        if update_maintenance.is_active() or release_public_status.kiosk_hold():
            # Do not persist a new browser status every second while apt/fwupd
            # can run for hours; preserve the existing bounded status cadence.
            self.next_start_attempt = time.monotonic() + 15.0
            self._status("stopped", step="update_maintenance", event_source="system")
            return {"started": False, "blocked": True, "reason": "update_maintenance"}
        if not self.internet.online:
            return self._wait_for_internet()
        if self.boot_start_pending:
            # Never discard website consent/session storage on a normal reboot.
            self._countdown("countdown", BOOT_START_COUNTDOWN_SECONDS, reason="system_start")
            # The expensive boot policy is per runtime instance, but the persistent
            # boot marker is a success marker.  If Chrome fails here, retries in this
            # process must not repeat the countdown; a later successful retry marks
            # the boot, while a service restart still sees the boot as unhandled.
            self.boot_start_pending = False
        result = self.start_browser(source="system_start")
        if self._boot_start_required():
            self._mark_browser_start_this_boot()
        return result

    def _countdown(self, step: str, seconds: int, *, reason: str) -> None:
        # Stable identity across all ticks: the Display agent can publish one
        # transition promptly, even while its command handler is blocked here.
        total = max(0, int(seconds))
        started_at = time.time()
        for remaining in range(total, 0, -1):
            self._status(
                "countdown",
                step=step,
                countdown_remaining=remaining,
                countdown_reason=reason,
                countdown_started_at=started_at,
                countdown_total_seconds=total,
            )
            time.sleep(1)

    @staticmethod
    def _normalize_kiosk_url(value: Any) -> str | None:
        raw = str(value or "").strip()
        if not raw:
            return None
        if len(raw) > 2048:
            raise ValueError("kiosk_url er for lang")
        if "://" not in raw:
            raw = f"https://{raw}"
        try:
            parsed = urlsplit(raw)
            _ = parsed.port
        except ValueError as exc:
            raise ValueError("kiosk_url er ugyldig") from exc
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("kiosk_url må ikke indeholde login-oplysninger")
        host = (parsed.hostname or "").lower()
        if parsed.scheme.lower() == "https" and host and parsed.netloc:
            return raw
        if parsed.scheme.lower() == "http" and host in {"localhost", "127.0.0.1"}:
            return raw
        raise ValueError("kiosk_url kræver HTTPS; HTTP er kun tilladt til localhost eller 127.0.0.1")

    def _validate_configuration(self, payload: dict[str, Any]) -> dict[str, Any]:
        unknown = set(payload) - _ALLOWED_CONFIGURATION_KEYS
        if unknown:
            raise ValueError(f"Ukendte displayfelter: {', '.join(sorted(unknown))}")
        try:
            schema_version = int(payload.get("schema_version"))
            revision = int(payload.get("revision"))
        except (TypeError, ValueError) as exc:
            raise ValueError("Displaykonfiguration mangler schema_version/revision") from exc
        if schema_version not in {1, 2} or revision < 1:
            raise ValueError("Displaykonfigurationens schema_version/revision er ugyldig")
        raw_refresh = 900 if schema_version == 1 else payload.get("browser_refresh_interval_sec", 900)
        try:
            refresh = int(raw_refresh)
        except (TypeError, ValueError) as exc:
            raise ValueError("browser_refresh_interval_sec skal være et helt antal sekunder") from exc
        if refresh != 0 and not (60 <= refresh <= 86400):
            raise ValueError("browser_refresh_interval_sec skal være 0 eller mellem 60 og 86400")
        return {
            "schema_version": schema_version,
            "revision": revision,
            "kiosk_url": self._normalize_kiosk_url(payload.get("kiosk_url")),
            "browser_refresh_interval_sec": refresh,
        }

    def apply_configuration(self, payload: dict[str, Any]) -> dict[str, Any]:
        configuration = self._validate_configuration(payload)
        current = dict(self.configuration or {})
        current_revision = int(current.get("revision") or 0)
        if configuration["revision"] < current_revision:
            raise ValueError("Displaykonfigurationens revision er ældre end den aktive revision")
        same_revision = configuration["revision"] == current_revision and bool(current)
        schema_upgrade_only = (
            same_revision
            and int(configuration.get("schema_version") or 0) > int(current.get("schema_version") or 0)
            and configuration.get("kiosk_url") == current.get("kiosk_url")
        )
        if same_revision and configuration != current and not schema_upgrade_only:
            raise ValueError("Displaykonfigurationens revision matcher ikke det allerede anvendte indhold")
        changed = configuration != current
        kiosk_changed = configuration.get("kiosk_url") != current.get("kiosk_url")
        atomic_write_shared_json(CONFIG_PATH, configuration, mode=0o640, group_gid=self.shared_group_gid)
        self.configuration = configuration
        if changed and kiosk_changed:
            if configuration["kiosk_url"]:
                self.browser_requested = True
                self.stop_browser(preserve_request=True, source="url_change")
                # Changing the page is not a request to erase cookie consent.
                if self.internet.online:
                    self._countdown("countdown", CONFIGURATION_START_COUNTDOWN_SECONDS, reason="configuration_change")
                self.start_browser(source="url_change")
            else:
                self.browser_requested = False
                self.stop_browser(source="url_change")
        else:
            self._status("running" if self.browser and self.browser.poll() is None else "stopped")
        return {
            "applied": True,
            "revision": configuration["revision"],
            "schema_version": configuration["schema_version"],
            "browser_refresh_interval_sec": configuration["browser_refresh_interval_sec"],
        }

    @staticmethod
    def _run_text(command: list[str]) -> str:
        result = subprocess.run(
            command,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
            timeout=10,
            env={"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8"},
        )
        if result.returncode != 0:
            raise RuntimeError(f"Kommando fejlede ({result.returncode}): {' '.join(command)}: {result.stderr.strip()}")
        return result.stdout.strip()

    @classmethod
    def _loginctl_value(cls, kind: str, ident: str, prop: str) -> str:
        return cls._run_text(["/usr/bin/loginctl", f"show-{kind}", ident, "-p", prop, "--value"]).strip()

    def _graphical_environment(self) -> dict[str, str]:
        uid = os.getuid()
        if uid == 0:
            raise RuntimeError("Display-runtime må ikke køre som root")
        account = pwd.getpwuid(uid)
        session_id = self._loginctl_value("seat", "seat0", "ActiveSession")
        if not session_id:
            raise RuntimeError("Ingen aktiv seat0-session")
        props = {
            key: self._loginctl_value("session", session_id, key)
            for key in ("Name", "User", "Seat", "Remote", "Class", "Type", "Active", "State", "LockedHint")
        }
        if props["Name"] != account.pw_name or props["User"] != str(uid):
            raise RuntimeError("Aktiv grafisk session tilhører ikke den konfigurerede kiosk-bruger")
        if props["Seat"] != "seat0" or props["Remote"] != "no" or props["Class"] != "user":
            raise RuntimeError("Aktiv session er ikke en lokal seat0-brugersession")
        if props["Type"] != "wayland" or props["Active"] != "yes" or props["State"] != "active":
            raise RuntimeError("Aktiv kiosk-session er ikke en aktiv Wayland-session")
        if props["LockedHint"] == "yes":
            raise RuntimeError("Aktiv kiosk-session er låst")

        runtime = Path(f"/run/user/{uid}")
        bus = runtime / "bus"
        try:
            bus_stat = bus.stat()
        except OSError as exc:
            raise RuntimeError("Kiosk-brugerens D-Bus session mangler") from exc
        if bus_stat.st_uid != uid or not stat.S_ISSOCK(bus_stat.st_mode):
            raise RuntimeError("Kiosk-brugerens D-Bus session er ugyldig")

        wayland_candidates: list[Path] = []
        for candidate in runtime.glob("wayland-*"):
            try:
                metadata = candidate.stat()
            except OSError:
                continue
            if metadata.st_uid == uid and stat.S_ISSOCK(metadata.st_mode):
                wayland_candidates.append(candidate)
        if not wayland_candidates:
            raise RuntimeError("Kiosk-brugerens Wayland-socket mangler")
        wayland_candidates.sort(key=lambda item: (item.name != "wayland-0", item.name))
        wayland = wayland_candidates[0]
        return {
            "HOME": account.pw_dir,
            "USER": account.pw_name,
            "LOGNAME": account.pw_name,
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "LANG": os.getenv("LANG", "C.UTF-8"),
            "XDG_RUNTIME_DIR": str(runtime),
            "WAYLAND_DISPLAY": wayland.name,
            "DBUS_SESSION_BUS_ADDRESS": f"unix:path={bus}",
            "XDG_SESSION_TYPE": "wayland",
            "XDG_CURRENT_DESKTOP": "ubuntu:GNOME",
            "DESKTOP_SESSION": "ubuntu",
            "GDK_BACKEND": "wayland",
        }

    @staticmethod
    def _load_json_object(path: Path) -> dict[str, Any]:
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (FileNotFoundError, OSError, json.JSONDecodeError):
            return {}
        return value if isinstance(value, dict) else {}

    def _clear_stale_process_singleton(self, profile: Path) -> None:
        lock = profile / "SingletonLock"
        if not lock.exists() and not lock.is_symlink():
            return
        if not lock.is_symlink():
            raise RuntimeError("Chrome SingletonLock er ikke et symlink; afviser profil-overtagelse")
        target = os.readlink(lock)
        host, separator, pid_text = target.rpartition("-")
        if not separator or not host or not pid_text.isdigit():
            raise RuntimeError("Chrome SingletonLock har ukendt format")
        pid = int(pid_text)
        if host == socket.gethostname():
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                pass
            except PermissionError as exc:
                raise RuntimeError("Chrome-profilen ejes af en aktiv proces") from exc
            else:
                raise RuntimeError("Chrome-profilen ejes af en aktiv proces")
        for name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
            path = profile / name
            if path.is_dir() and not path.is_symlink():
                raise RuntimeError(f"Chrome {name} er uventet et katalog")
            path.unlink(missing_ok=True)

    def _chrome_storage(self) -> tuple[str, Path, Path]:
        version = chrome_profile_storage.locked_installed_version(ACTIVE_ROOT)
        profile, xdg = chrome_profile_storage.storage_paths(
            STATE_DIR, version, legacy_profile=PROFILE_DIR, legacy_xdg=CHROME_XDG_ROOT)
        return version, profile, xdg

    def _clear_browser_profile(self, *, reason: str) -> None:
        _, profile, _ = self._chrome_storage()
        chrome_profile_storage.ensure_private_directory(STATE_DIR, profile)
        self._clear_stale_process_singleton(profile)
        self._status("resetting", step="clear_cookies", clear_reason=reason)
        shutil.rmtree(profile, ignore_errors=False)

    def _prepare_profile(self, kiosk_url: str, profile: Path) -> None:
        chrome_profile_storage.ensure_private_directory(STATE_DIR, profile)
        self._clear_stale_process_singleton(profile)
        default_dir = profile / "Default"
        chrome_profile_storage.ensure_private_directory(STATE_DIR, default_dir)
        for name in ("Current Session", "Current Tabs", "Last Session", "Last Tabs", "Preferences.tmp"):
            (default_dir / name).unlink(missing_ok=True)
        (profile / "Local State.tmp").unlink(missing_ok=True)

        local_state_path = profile / "Local State"
        local_state = self._load_json_object(local_state_path)
        local_state.setdefault("browser", {})["has_seen_welcome_page"] = True
        local_state.setdefault("browser", {})["enabled_labs_experiments"] = []
        local_state.setdefault("profile", {})["last_used"] = "Default"
        local_state.setdefault("profile", {})["last_active_profiles"] = ["Default"]
        atomic_write_json(local_state_path, local_state, mode=0o600)

        prefs_path = default_dir / "Preferences"
        prefs = self._load_json_object(prefs_path)
        profile_prefs = prefs.setdefault("profile", {})
        profile_prefs["exit_type"] = "Normal"
        profile_prefs["exited_cleanly"] = True
        profile_prefs["password_manager_enabled"] = False
        profile_prefs.setdefault("default_content_setting_values", {}).update(
            {"notifications": 2, "popups": 2, "geolocation": 2, "media_stream_mic": 2, "media_stream_camera": 2}
        )
        prefs["credentials_enable_service"] = False
        prefs["credentials_enable_autosignin"] = False
        prefs.setdefault("browser", {}).update(
            {"check_default_browser": False, "has_seen_welcome_page": True, "show_home_button": False}
        )
        prefs.setdefault("signin", {})["allowed"] = False
        prefs.setdefault("translate", {})["enabled"] = False
        prefs.setdefault("autofill", {}).update({"profile_enabled": False, "credit_card_enabled": False})
        prefs.setdefault("payments", {})["can_make_payment_enabled"] = False
        prefs.setdefault("session", {}).update(
            {"restore_on_startup": 4, "startup_urls": [kiosk_url], "restore_on_startup_migrated": True}
        )
        prefs.setdefault("extensions", {})["alerts_initialized"] = True
        atomic_write_json(prefs_path, prefs, mode=0o600)

    def _browser_command(self) -> tuple[list[str], dict[str, str]]:
        kiosk_url = self.configuration.get("kiosk_url") if self.configuration else None
        if not kiosk_url:
            raise RuntimeError("Displaykonfiguration mangler kiosk_url")
        if not CHROME_BINARY.exists() or not os.access(CHROME_BINARY, os.X_OK):
            raise RuntimeError("Canonical Google Chrome Stable executable mangler")
        environment = self._graphical_environment()
        # Version-fenced profile AND XDG roots prevent an upgrade from
        # rewriting the data used by an older release after rollback.
        version, profile, xdg = self._chrome_storage()
        directories = {key: xdg / name for key, name in (
            ("XDG_CONFIG_HOME", "config"), ("XDG_CACHE_HOME", "cache"),
            ("XDG_DATA_HOME", "data"))}
        for directory in directories.values():
            chrome_profile_storage.ensure_private_directory(STATE_DIR, directory)
        environment.update({key: str(directory) for key, directory in directories.items()})
        self._prepare_profile(str(kiosk_url), profile)
        self._expected_chrome_version = version
        command = [
            str(CHROME_BINARY),
            "--ozone-platform=wayland",
            "--start-fullscreen",
            f"--user-data-dir={profile}",
            "--remote-debugging-address=127.0.0.1",
            "--remote-debugging-port=9222",
            "--no-first-run",
            "--no-default-browser-check",
            "--noerrdialogs",
            "--disable-session-crashed-bubble",
            "--disable-infobars",
            "--disable-sync",
            "--password-store=basic",
            "--disable-notifications",
            "--deny-permission-prompts",
            "--disable-prompt-on-repost",
            "--disable-save-password-bubble",
            "--disable-component-update",
            "--disable-domain-reliability",
            "--disable-background-networking",
            "--disable-client-side-phishing-detection",
            "--disable-search-engine-choice-screen",
            "--block-new-web-contents",
            "--disable-pinch",
            "--overscroll-history-navigation=0",
            "--autoplay-policy=no-user-gesture-required",
            "--disable-features=Translate,TranslateUI,ChromeWhatsNewUI,PrivacySandboxSettings4,AutofillServerCommunication,PasswordManagerOnboarding,OptimizationHints,MediaRouter",
            "about:blank",
        ]
        return command, environment

    @staticmethod
    def _early_protection_script() -> str:
        return early_protection_script(EARLY_KIOSK_CSS)

    @staticmethod
    async def _cdp_register_and_navigate(ws_url: str, kiosk_url: str) -> None:
        async with websockets.connect(
            ws_url, max_size=10_000_000, open_timeout=4, close_timeout=1
        ) as ws:
            await ws.send(json.dumps({
                "id": 1,
                "method": "Page.addScriptToEvaluateOnNewDocument",
                "params": {"source": DisplayRuntime._early_protection_script()},
            }))
            while True:
                payload = json.loads(await asyncio.wait_for(ws.recv(), timeout=4))
                if payload.get("id") == 1:
                    if "error" in payload:
                        raise RuntimeError(f"Chrome early-protection blev afvist: {payload['error']}")
                    break
            await ws.send(json.dumps({
                "id": 2,
                "method": "Page.navigate",
                "params": {"url": kiosk_url},
            }))
            while True:
                payload = json.loads(await asyncio.wait_for(ws.recv(), timeout=4))
                if payload.get("id") == 2:
                    if "error" in payload or (payload.get("result") or {}).get("errorText"):
                        raise RuntimeError("Chrome kiosk-navigation fejlede efter early-protection")
                    break

    def _install_early_protection_and_navigate(self, kiosk_url: str) -> None:
        deadline = time.monotonic() + max(1.0, CHROME_CDP_STARTUP_TIMEOUT_SECONDS)
        last_error: Exception | None = None
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(CHROME_DEBUG_URL, timeout=2) as response:
                    tabs = json.loads(response.read().decode("utf-8", errors="replace"))
                if not isinstance(tabs, list):
                    raise RuntimeError("Chrome DevTools target-list er ugyldig")
                page = next(
                    (item for item in tabs if isinstance(item, dict) and item.get("type") == "page" and item.get("webSocketDebuggerUrl")),
                    None,
                )
                if page is None:
                    raise RuntimeError("Chrome DevTools page-target er endnu ikke klar")
                if not self.browser or self.browser.poll() is not None or not self._expected_chrome_version:
                    raise RuntimeError("Chrome launch identity unavailable")
                chrome_profile_storage.verify_running_browser(
                    self.browser.pid, self._expected_chrome_version)
                asyncio.run(self._cdp_register_and_navigate(str(page["webSocketDebuggerUrl"]), kiosk_url))
                self._running_chrome_identity = (self.browser.pid, self._expected_chrome_version.rsplit("-", 1)[0])
                return
            except Exception as exc:
                last_error = exc
                time.sleep(0.2)
        raise RuntimeError(f"Chrome early-protection kunne ikke etableres: {last_error}")

    def _wait_for_internet(self) -> dict[str, Any]:
        self._status("waiting_internet", step="waiting_for_internet")
        return {"started": False, "waiting_for_internet": True}

    def _publish_internet_snapshot(self) -> None:
        # Preserve manual-stop, calendar, and power event provenance. Only the
        # internet health fields may change when Chrome is not requested.
        if not self._last_status_payload:
            return
        updated = {
            **self._last_status_payload,
            "internet_access": self.internet.state,
            "internet_check_updated_at": self.internet.last_checked_at,
            "updated_at": time.time(),
        }
        self._last_status_payload = updated
        atomic_write_shared_json(STATUS_PATH, updated, mode=0o640, group_gid=self.shared_group_gid)

    def _tick_internet(self, executor: ThreadPoolExecutor) -> None:
        changed = self.internet.tick(executor, self.configuration.get("kiosk_url"))
        if not self.internet.online:
            if self.browser and self.browser.poll() is None:
                # A lost internet route is NOT a manual stop. Preserve the
                # browser request so a later online transition can recover it.
                self.stop_browser(preserve_request=True, source="internet_loss")
                changed = True
            if self.browser_requested and self.configuration.get("kiosk_url"):
                if (
                    changed
                    or self._last_status_payload.get("state") != "waiting_internet"
                    or time.time() - float(self._last_status_payload.get("updated_at") or 0) >= 15.0
                ):
                    self._wait_for_internet()
            elif changed:
                self._publish_internet_snapshot()
        elif changed:
            self._publish_internet_snapshot()

    def start_browser(self, *, source: str = "runtime") -> dict[str, Any]:
        source = str(source or "runtime").strip().lower()
        self.browser_requested = True
        if update_maintenance.is_active() or release_public_status.kiosk_hold():
            self._status("stopped", step="update_maintenance", event_source=source)
            return {"started": False, "blocked": True, "reason": "update_maintenance"}
        if not self.internet.online:
            return self._wait_for_internet()
        if self.browser and self.browser.poll() is None:
            self._status("running", step="start_chrome", event_source=source)
            return {"started": False, "already_running": True, "pid": self.browser.pid}
        self._running_chrome_identity = None
        self._expected_chrome_version = None
        self._status("starting", step="starting_chrome", event_source=source)
        try:
            command, environment = self._browser_command()
            self.browser = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                # Keep Chrome stdout quiet, but inherit stderr from the systemd
                # service so first-start failures (Crashpad/NSS/Wayland) remain
                # observable in the service journal.
                stderr=None,
                env=environment,
                start_new_session=True,
                close_fds=True,
            )
        except (OSError, RuntimeError) as exc:
            self.browser = None
            self.next_start_attempt = time.monotonic() + 5.0
            self._status("waiting_session", error=str(exc)[:240])
            raise
        try:
            kiosk_url = str(self.configuration.get("kiosk_url") or "")
            self._install_early_protection_and_navigate(kiosk_url)
        except Exception as exc:
            process = self.browser
            self.browser = None
            if process is not None and process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                    process.wait(timeout=5)
                except Exception:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except Exception:
                        pass
            PID_PATH.unlink(missing_ok=True)
            self.next_start_attempt = time.monotonic() + 5.0
            self._status("failed", error=f"early_protection_failed: {exc}"[:240])
            raise RuntimeError("Chrome early-protection fejlede") from exc
        PID_PATH.write_text(f"{self.browser.pid}\n", encoding="ascii")
        self.next_start_attempt = 0.0
        self._status("running", step="start_chrome", event_source=source)
        return {"started": True, "pid": self.browser.pid}

    def request_start_browser(self, *, source: str) -> dict[str, Any]:
        if update_maintenance.is_active() or release_public_status.kiosk_hold():
            return self.start_browser(source=source)
        source = str(source or "backend").strip().lower()
        if source not in {"backend", "gui", "calendar", "runtime"}:
            raise ValueError("Ukendt browser-startkilde")
        if self.browser and self.browser.poll() is None:
            return self.start_browser(source=source)
        self.browser_requested = True
        # Manual Start may count down, but must preserve consent and website
        # storage exactly like Calendar wake and runtime recovery.
        if source in {"backend", "gui"} and self.internet.online:
            self._countdown("countdown", MANUAL_START_COUNTDOWN_SECONDS, reason=f"{source}_start")
        return self.start_browser(source=source)

    def stop_browser(self, *, preserve_request: bool = False, source: str = "runtime") -> dict[str, Any]:
        if not preserve_request:
            self.browser_requested = False
        self.next_start_attempt = 0.0
        source = str(source or "runtime").strip().lower()
        process = self.browser
        self.browser = None
        self._running_chrome_identity = None
        PID_PATH.unlink(missing_ok=True)
        if process is None or process.poll() is not None:
            self._status("stopped", step="chrome_closed_programmatically", event_source=source)
            return {"stopped": True, "was_running": False}
        self._status("stopping", step="terminate_chrome", event_source=source)
        try:
            os.killpg(process.pid, signal.SIGTERM)
            process.wait(timeout=10)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait(timeout=5)
        self._status("stopped", step="chrome_closed_programmatically", event_source=source)
        return {"stopped": True, "was_running": True}

    def restart_browser(self) -> dict[str, Any]:
        if update_maintenance.is_active() or release_public_status.kiosk_hold():
            return self.start_browser(source="runtime")
        self.browser_requested = True
        self.stop_browser(preserve_request=True, source="runtime")
        result = self.start_browser(source="runtime")
        return {"restarted": True, **result}

    def reset_browser(self) -> dict[str, Any]:
        if update_maintenance.is_active() or release_public_status.kiosk_hold():
            return self.start_browser(source="reset_browser")
        self.browser_requested = True
        self.stop_browser(preserve_request=True, source="reset_browser")
        self._clear_browser_profile(reason="reset_browser")
        if self.internet.online:
            self._countdown("countdown", RESET_BROWSER_COUNTDOWN_SECONDS, reason="reset_browser")
        result = self.start_browser(source="reset_browser")
        return {"reset": True, **result}

    def display_sleep_countdown(self) -> dict[str, Any]:
        self._countdown(
            "display_sleep_countdown",
            DISPLAY_SLEEP_COUNTDOWN_SECONDS,
            reason="display_power_off",
        )
        return {"countdown": True, "seconds": DISPLAY_SLEEP_COUNTDOWN_SECONDS}

    def record_system_transition(self, step: str, *, source: str | None = None) -> dict[str, Any]:
        step = str(step or "").strip().lower()
        if step not in {"shutdown_chrome", "system_rebooting", "system_shutting_down"}:
            raise ValueError("Ugyldigt System transition-step")
        if step == "system_rebooting":
            default_source = "pending_reboot"
        elif step == "system_shutting_down":
            default_source = "pending_shutdown"
        else:
            default_source = "system"
        event_source = str(source or default_source).strip().lower()
        self._status("stopped", step=step, event_source=event_source)
        return {"recorded": True, "step": step}

    @staticmethod
    def _pid_alive(pid: int) -> bool:
        if pid <= 1:
            return False
        try:
            os.kill(pid, 0)
        except (OSError, ValueError):
            return False
        return True

    @staticmethod
    def _trusted_handoff_release_id() -> str | None:
        try:
            metadata = PREACTIVATION_HANDOFF_PATH.lstat()
        except (FileNotFoundError, OSError):
            return None
        if (
            not stat.S_ISREG(metadata.st_mode)
            or metadata.st_uid != 0
            or metadata.st_mode & 0o022
        ):
            return None
        try:
            if metadata.st_size < 2 or metadata.st_size > 4096:
                return None
            payload = json.loads(PREACTIVATION_HANDOFF_PATH.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if not isinstance(payload, dict) or payload.get("schema_version") != 1:
            return None
        handoff_state = str(payload.get("state") or "").strip().lower()
        if handoff_state not in {"activating", "committed"}:
            return None
        release_id = str(payload.get("release_id") or "").strip()
        if (
            not release_id.startswith("clientflow-")
            or "/" in release_id
            or ".." in release_id
        ):
            return None
        try:
            active_release = ACTIVE_ROOT.resolve(strict=True)
        except OSError:
            return None
        if active_release.parent != ACTIVE_ROOT.parent / "releases":
            return None
        if handoff_state == "activating" and active_release.name != release_id:
            return None
        return release_id

    @staticmethod
    def _pid_is_expected_local_gui(pid: int) -> bool:
        if not DisplayRuntime._pid_alive(pid):
            return False
        try:
            status = Path(f"/proc/{pid}/status").read_text(encoding="utf-8")
            cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
        except OSError:
            return False
        uid_line = next((line for line in status.splitlines() if line.startswith("Uid:")), "")
        try:
            real_uid = int(uid_line.split()[1])
        except (IndexError, ValueError):
            return False
        if real_uid != os.getuid():
            return False
        expected = LOCAL_GUI_SCRIPT.resolve()
        for raw in cmdline:
            if not raw:
                continue
            try:
                candidate = Path(raw.decode("utf-8")).resolve()
            except (OSError, UnicodeDecodeError):
                continue
            if candidate == expected:
                return True
        return False

    def _local_gui_running(self) -> bool:
        if self.local_gui is not None and self.local_gui.poll() is None:
            return True
        pid = self.external_local_gui_pid
        return bool(pid and self._pid_is_expected_local_gui(pid))

    def _adopt_preactivation_gui(self, *, timeout: float = 10.0) -> bool:
        if self._trusted_handoff_release_id() is None:
            return False
        deadline = time.monotonic() + max(0.0, timeout)
        while time.monotonic() <= deadline:
            status = self._load_json_object(LOCAL_GUI_STATUS_PATH)
            try:
                pid = int(status.get("pid") or 0)
            except (TypeError, ValueError):
                pid = 0
            if status.get("state") == "running" and self._pid_is_expected_local_gui(pid):
                self.external_local_gui_pid = pid
                self.next_gui_start_attempt = 0.0
                self.logger.info("preactivation_local_gui_adopted", extra={"event": str(pid)})
                return True
            time.sleep(0.1)
        return False

    def _local_gui_environment(self) -> dict[str, str]:
        environment = self._graphical_environment()
        gui_root = STATE_DIR / "local-gui"
        for name in ("cache", "config", "data"):
            (gui_root / name).mkdir(parents=True, exist_ok=True)
        environment.update({
            "XDG_CACHE_HOME": str(gui_root / "cache"),
            "XDG_CONFIG_HOME": str(gui_root / "config"),
            "XDG_DATA_HOME": str(gui_root / "data"),
            "CLIENTFLOW_DISPLAY_RUNTIME_SOCKET": str(SOCKET_PATH),
            "CLIENTFLOW_GUI_STATUS_PATH": str(LOCAL_GUI_STATUS_PATH),
            "CLIENTFLOW_CALENDAR_PREVIEW_PATH": str(CALENDAR_PREVIEW_PATH),
            "CLIENTFLOW_DISPLAY_STATUS_PATH": str(STATUS_PATH),
        })
        client_id = str(os.getenv("CLIENTFLOW_CLIENT_ID") or "").strip()
        if client_id:
            environment["CLIENTFLOW_CLIENT_ID"] = client_id
        return environment

    def _stop_maintenance_screen(self) -> None:
        """Do not stop or affect the kiosk browser or local technician GUI."""
        process = self.maintenance_screen
        self.maintenance_screen = None
        if process is None or process.poll() is not None:
            return
        try:
            process.terminate()
        except ProcessLookupError:
            return  # GTK exited between poll() and terminate().
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            process.wait(timeout=2)

    def _sync_maintenance_screen(self) -> None:
        """Best-effort offline GTK display after Chrome has been closed.

        This process is owned by the kiosk user and has no privileged socket.
        A missing graphical session must not cancel an already safely latched
        update; failures remain observable in the systemd journal and retry.
        """
        active = update_maintenance.is_active() or release_public_status.kiosk_hold()
        if not active:
            self._stop_maintenance_screen()
            return
        # Prefer a host-level GTK service that survives clientflow.target
        # quiesce; retain 61B-2B fallback for a failed/absent host promotion.
        # Probe at most every ten seconds, only while maintenance is active.
        if not hasattr(self, "_maintenance_host_next_check"):
            self._maintenance_host_next_check = 0.0
            self._maintenance_host_running = False
        if (Path("/usr/lib/clientflow/maintenance/host-screen").is_file()
                and time.monotonic() >= self._maintenance_host_next_check):
            self._maintenance_host_next_check = time.monotonic() + 10.0
            try:
                result = subprocess.run(
                    ["/usr/bin/systemctl", "is-active", "--quiet",
                     "planiq-display-maintenance.service"],
                    timeout=2, check=False, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                self._maintenance_host_running = result.returncode == 0
            except (OSError, subprocess.TimeoutExpired):
                self._maintenance_host_running = False
        if self._maintenance_host_running:
            self._stop_maintenance_screen()
            return
        if self.browser is not None and self.browser.poll() is None:
            return  # never cover an active Chrome before the broker stops it
        process = self.maintenance_screen
        if process is not None and process.poll() is None:
            return
        self.maintenance_screen = None
        if time.monotonic() < self.next_maintenance_screen_attempt:
            return
        self.next_maintenance_screen_attempt = time.monotonic() + 10.0
        try:
            if (not MAINTENANCE_SCREEN_SCRIPT.is_file()
                    or MAINTENANCE_SCREEN_SCRIPT.is_symlink()):
                raise RuntimeError("Vedligeholdelsesskærmen mangler i den installerede release")
            environment = self._local_gui_environment()
            self.maintenance_screen = subprocess.Popen(
                [str(SYSTEM_PYTHON), str(MAINTENANCE_SCREEN_SCRIPT)],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=None,
                env=environment, start_new_session=False, close_fds=True,
            )
        except (RuntimeError, OSError) as exc:
            self.logger.warning("maintenance_screen_start_failed", extra={"event": type(exc).__name__})

    def start_local_gui(self) -> dict[str, Any]:
        if self.local_gui and self.local_gui.poll() is None:
            return {"started": False, "already_running": True, "pid": self.local_gui.pid}
        if self.external_local_gui_pid and self._pid_is_expected_local_gui(
            self.external_local_gui_pid
        ):
            return {"started": False, "already_running": True, "pid": self.external_local_gui_pid}
        self.external_local_gui_pid = None
        if not SYSTEM_PYTHON.is_file() or not os.access(SYSTEM_PYTHON, os.X_OK):
            raise RuntimeError("Ubuntu system-Python mangler til ClientFlow GUI")
        if not LOCAL_GUI_SCRIPT.is_file() or LOCAL_GUI_SCRIPT.is_symlink():
            raise RuntimeError("ClientFlow local GUI mangler i releasepayload")
        environment = self._local_gui_environment()
        LOCAL_GUI_STATUS_PATH.unlink(missing_ok=True)
        self.local_gui = subprocess.Popen(
            [str(SYSTEM_PYTHON), str(LOCAL_GUI_SCRIPT)],
            stdin=subprocess.DEVNULL,
            stdout=None,
            stderr=None,
            env=environment,
            start_new_session=False,
            close_fds=True,
        )
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if self.local_gui.poll() is not None:
                raise RuntimeError("ClientFlow local GUI afsluttede under opstart")
            status = self._load_json_object(LOCAL_GUI_STATUS_PATH)
            if status.get("state") == "running" and int(status.get("pid") or 0) == self.local_gui.pid:
                self.next_gui_start_attempt = 0.0
                return {"started": True, "pid": self.local_gui.pid}
            time.sleep(0.1)
        self.stop_local_gui()
        raise RuntimeError("ClientFlow local GUI blev ikke klar inden timeout")

    def stop_local_gui(self) -> None:
        process = self.local_gui
        self.local_gui = None
        if process is None:
            return
        LOCAL_GUI_STATUS_PATH.unlink(missing_ok=True)
        if process.poll() is not None:
            return
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
        LOCAL_GUI_STATUS_PATH.unlink(missing_ok=True)

    def _set_calendar_preview(self, payload: dict[str, Any]) -> dict[str, Any]:
        if int(payload.get("schema_version") or 0) != 1:
            raise ValueError("Calendar preview schema_version understøttes ikke")
        raw_days = payload.get("days")
        if not isinstance(raw_days, list) or len(raw_days) > 7:
            raise ValueError("Calendar preview skal indeholde højst 7 dage")
        days: list[dict[str, str]] = []
        for row in raw_days:
            if not isinstance(row, dict):
                raise ValueError("Calendar preview-dag er ugyldig")
            date = str(row.get("date") or "")[:10]
            status = str(row.get("status") or "").lower()
            if len(date) != 10 or status not in {"on", "off", "missing"}:
                raise ValueError("Calendar preview-dag er ugyldig")
            normalized = {"date": date, "status": status}
            if status == "on":
                normalized["onTime"] = str(row.get("onTime") or "")[:5]
                normalized["offTime"] = str(row.get("offTime") or "")[:5]
            days.append(normalized)
        atomic_write_shared_json(
            CALENDAR_PREVIEW_PATH,
            {"schema_version": 1, "days": days, "updated_at": time.time()},
            mode=0o640,
            group_gid=self.shared_group_gid,
        )
        return {"stored": True, "days": len(days)}

    def detect_display_resolution(self) -> dict[str, Any]:
        environment = self._graphical_environment()
        result = display_resolution.detect(environment=environment)
        payload = {
            "schema_version": 1,
            "action": "detect",
            "updated_at": time.time(),
            **result,
        }
        atomic_write_shared_json(
            DISPLAY_RESOLUTION_PATH, payload, mode=0o640, group_gid=self.shared_group_gid
        )
        if not result.get("ok"):
            raise RuntimeError(str(result.get("error") or "Display resolution detect fejlede"))
        return result

    @staticmethod
    def _preferred_mode_from_detection(
        detection: dict[str, Any], *, output: str | None
    ) -> tuple[str | None, int, int, float | None]:
        outputs = detection.get("outputs")
        if not isinstance(outputs, list):
            outputs = []
        chosen = None
        if output:
            chosen = next((item for item in outputs if isinstance(item, dict) and item.get("output") == output), None)
        if chosen is None:
            primary = detection.get("primary_output")
            chosen = next((item for item in outputs if isinstance(item, dict) and item.get("output") == primary), None)
        if chosen is None:
            chosen = next((item for item in outputs if isinstance(item, dict)), None)
        if not isinstance(chosen, dict):
            raise RuntimeError("Ingen display-output kan bruges til auto-opløsning")
        width = chosen.get("preferred_width") or chosen.get("width")
        height = chosen.get("preferred_height") or chosen.get("height")
        refresh = chosen.get("preferred_refresh_rate") or chosen.get("refresh_rate")
        if width is None or height is None:
            raise RuntimeError("Display-output mangler preferred/native mode")
        return (str(chosen.get("output") or "") or None, int(width), int(height), float(refresh) if refresh is not None else None)

    def apply_display_resolution(self, payload: dict[str, Any]) -> dict[str, Any]:
        atomic_write_shared_json(
            DISPLAY_RESOLUTION_DESIRED_PATH,
            {
                "schema_version": 1,
                "mode": str(payload.get("mode") or "auto").strip().lower(),
                "preset": str(payload.get("preset") or "auto").strip().lower(),
                "width": payload.get("width"),
                "height": payload.get("height"),
                "refresh_rate": payload.get("refresh_rate"),
                "rotation": str(payload.get("rotation") or "normal").strip().lower(),
                "output": str(payload.get("output") or "").strip() or None,
                "updated_at": time.time(),
            },
            mode=0o640,
            group_gid=self.shared_group_gid,
        )
        environment = self._graphical_environment()
        mode = str(payload.get("mode") or "auto").strip().lower()
        rotation = str(payload.get("rotation") or "normal").strip().lower()
        output = str(payload.get("output") or "").strip() or None
        if mode == "auto":
            detection = display_resolution.detect(environment=environment)
            if not detection.get("ok"):
                raise RuntimeError(str(detection.get("error") or "Display resolution detect fejlede"))
            output, width, height, refresh_rate = self._preferred_mode_from_detection(detection, output=output)
        elif mode == "fixed":
            try:
                width = int(payload.get("width"))
                height = int(payload.get("height"))
            except (TypeError, ValueError) as exc:
                raise ValueError("Fast display-opløsning kræver width og height") from exc
            raw_refresh = payload.get("refresh_rate")
            refresh_rate = float(raw_refresh) if raw_refresh not in (None, "") else None
        else:
            raise ValueError("Display resolution mode skal være auto eller fixed")
        result = display_resolution.apply(
            environment=environment,
            width=width,
            height=height,
            refresh_rate=refresh_rate,
            rotation=rotation,
            output=output,
        )
        stored = {
            "schema_version": 1,
            "action": "apply",
            "mode": mode,
            "rotation": rotation,
            "updated_at": time.time(),
            **result,
        }
        atomic_write_shared_json(
            DISPLAY_RESOLUTION_PATH, stored, mode=0o640, group_gid=self.shared_group_gid
        )
        if not result.get("ok"):
            raise RuntimeError(str(result.get("error") or "Display resolution apply fejlede"))
        return result

    def record_display_power(self, state: str) -> dict[str, Any]:
        if state not in {"on", "off"}:
            raise ValueError("Display power state skal være on eller off")
        self.display_power = state
        atomic_write_shared_json(
            LOCAL_DISPLAY_POWER_PATH,
            {"schema_version": 1, "state": state, "updated_at": time.time()},
            mode=0o640,
            group_gid=self.shared_group_gid,
        )
        current = ("running" if self.browser and self.browser.poll() is None else
                   "waiting_internet" if self.browser_requested and not self.internet.online else "stopped")
        self._status(current, step="display_wake_complete" if state == "on" else "display_sleep_complete")
        return {"state": state}

    def handle(self, request: dict[str, Any]) -> dict[str, Any]:
        action = str(request.get("action") or "")
        if action == "apply_configuration":
            payload = request.get("payload")
            if not isinstance(payload, dict):
                raise ValueError("payload skal være et objekt")
            return self.apply_configuration(payload)
        if action == "start_browser":
            payload = request.get("payload")
            source = str(payload.get("source") or "backend") if isinstance(payload, dict) else "backend"
            return self.request_start_browser(source=source)
        if action == "stop_browser":
            payload = request.get("payload")
            source = str(payload.get("source") or "runtime") if isinstance(payload, dict) else "runtime"
            if source == "update_maintenance":
                return self.stop_browser(preserve_request=True, source=source)
            return self.stop_browser(source=source)
        if action == "reset_browser":
            return self.reset_browser()
        if action == "detect_resolution":
            return self.detect_display_resolution()
        if action == "apply_resolution":
            payload = request.get("payload")
            if not isinstance(payload, dict):
                raise ValueError("payload skal være et objekt")
            return self.apply_display_resolution(payload)
        if action == "set_calendar_preview":
            payload = request.get("payload")
            if not isinstance(payload, dict):
                raise ValueError("payload skal være et objekt")
            return self._set_calendar_preview(payload)
        if action == "record_display_power":
            payload = request.get("payload")
            if not isinstance(payload, dict):
                raise ValueError("payload skal være et objekt")
            return self.record_display_power(str(payload.get("state") or ""))
        if action == "display_sleep_countdown":
            return self.display_sleep_countdown()
        if action == "record_system_transition":
            payload = request.get("payload")
            if not isinstance(payload, dict):
                raise ValueError("payload skal være et objekt")
            return self.record_system_transition(
                str(payload.get("step") or ""),
                source=str(payload.get("source") or "") or None,
            )
        if action == "status":
            return {
                "state": "running" if self.browser and self.browser.poll() is None else (
                    "waiting_internet" if self.browser_requested and not self.internet.online else "stopped"
                ),
                "pid": self.browser.pid if self.browser and self.browser.poll() is None else None,
                "configuration_revision": self.configuration.get("revision") if self.configuration else None,
                "browser_requested": bool(self.browser_requested),
                "internet_access": self.internet.state,
            }
        raise ValueError("Ukendt displayruntimehandling")

    def _open_server_socket(self) -> socket.socket:
        if self.shared_group_gid is None:
            raise RuntimeError("Display control-gruppen er ikke initialiseret")
        SOCKET_PATH.unlink(missing_ok=True)
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            server.bind(str(SOCKET_PATH))
            os.chown(SOCKET_PATH, -1, self.shared_group_gid)
            os.chmod(SOCKET_PATH, 0o660)
            server.listen(8)
            server.setblocking(False)
            return server
        except Exception:
            server.close()
            SOCKET_PATH.unlink(missing_ok=True)
            raise

    def run(self) -> int:
        self._prepare_shared_permissions()
        server = self._open_server_socket()
        selector = selectors.DefaultSelector()
        selector.register(server, selectors.EVENT_READ)
        self.boot_start_pending = bool(self.configuration.get("kiosk_url")) and self._boot_start_required()
        try:
            if not self._adopt_preactivation_gui():
                self.start_local_gui()
        except Exception:
            self.next_gui_start_attempt = time.monotonic() + 2.0
            self.logger.info("local_gui_start_waiting_for_session")
        self._status("waiting_internet" if self.browser_requested else "stopped",
                     step="waiting_for_internet" if self.browser_requested else "idle")
        fullscreen_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="cf-fullscreen")
        internet_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="cf-internet")
        try:
            while True:
                self._tick_internet(internet_executor)
                self._poll_browser_fullscreen(fullscreen_executor)
                if self.browser and self.browser.poll() is not None:
                    code = self.browser.returncode
                    self.browser = None
                    PID_PATH.unlink(missing_ok=True)
                    if code == 0:
                        # Legacy contract: an uncommanded clean Chrome exit is a
                        # manual close and must remain closed until an explicit
                        # backend/GUI/calendar/runtime start request arrives.
                        self.browser_requested = False
                        self.next_start_attempt = 0.0
                        self._status("stopped", step="chrome_closed_manual", exit_code=code)
                    else:
                        self.next_start_attempt = time.monotonic() + 5.0
                        self._status("failed", exit_code=code, error="browser_exited")
                if self.local_gui and self.local_gui.poll() is not None:
                    code = self.local_gui.returncode
                    self.local_gui = None
                    LOCAL_GUI_STATUS_PATH.unlink(missing_ok=True)
                    self.next_gui_start_attempt = time.monotonic() + 2.0
                    self.logger.warning("local_gui_exited", extra={"event": str(code)})
                if self.external_local_gui_pid and not self._pid_is_expected_local_gui(
                    self.external_local_gui_pid
                ):
                    self.logger.warning(
                        "adopted_local_gui_exited",
                        extra={"event": str(self.external_local_gui_pid)},
                    )
                    self.external_local_gui_pid = None
                    LOCAL_GUI_STATUS_PATH.unlink(missing_ok=True)
                    self.next_gui_start_attempt = time.monotonic() + 2.0
                if not self._local_gui_running() and time.monotonic() >= self.next_gui_start_attempt:
                    try:
                        self.start_local_gui()
                    except Exception:
                        self.next_gui_start_attempt = time.monotonic() + 2.0
                if time.monotonic() >= self.next_resolution_probe:
                    try:
                        self.detect_display_resolution()
                    except Exception:
                        self.logger.info("display_resolution_probe_waiting")
                    self.next_resolution_probe = time.monotonic() + 30.0
                if (update_maintenance.is_active() or release_public_status.kiosk_hold()) and self.browser is not None:
                    try:
                        self.stop_browser(preserve_request=True, source="update_maintenance")
                    except (RuntimeError, OSError):
                        self.logger.warning("maintenance_browser_stop_retry")
                # A native GTK fullscreen notice survives loss of network/Chrome.
                # The root marker, never this visual process, governs install safety.
                self._sync_maintenance_screen()  # fallback if independent host is unavailable
                if (
                    self.browser_requested
                    and self.configuration.get("kiosk_url")
                    and self.browser is None
                    and time.monotonic() >= self.next_start_attempt
                ):
                    try:
                        if self._local_gui_running():
                            self._start_browser_with_boot_policy()
                    except Exception:
                        self.logger.info("browser_start_retry_waiting")
                for key, _ in selector.select(timeout=1):
                    connection, _ = key.fileobj.accept()
                    with connection:
                        connection.settimeout(30)
                        try:
                            result = self.handle(read_message(connection))
                            connection.sendall(encode_message({"ok": True, "result": result}))
                        except (RpcError, ValueError, RuntimeError, OSError) as exc:
                            connection.sendall(encode_message({"ok": False, "error": str(exc)}))
        except KeyboardInterrupt:
            return 0
        finally:
            fullscreen_executor.shutdown(wait=False, cancel_futures=True)
            internet_executor.shutdown(wait=False, cancel_futures=True)
            self._stop_maintenance_screen()
            self.stop_local_gui()
            self.stop_browser(preserve_request=True)
            server.close()
            SOCKET_PATH.unlink(missing_ok=True)


def main() -> int:
    return DisplayRuntime().run()
