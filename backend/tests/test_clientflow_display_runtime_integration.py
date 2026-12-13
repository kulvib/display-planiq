from __future__ import annotations

import json
import os
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
RUNTIME_ROOT = ROOT / "client/runtime"
if str(RUNTIME_ROOT) not in sys.path:
    sys.path.insert(0, str(RUNTIME_ROOT))

from clientflow_runtime import display_runtime as runtime_module  # noqa: E402


class _FakeProcess:
    def __init__(self, pid: int):
        self.pid = pid
        self.returncode = None

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        self.returncode = 0
        return 0


def _configure_runtime_paths(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[Path, Path]:
    state = tmp_path / "state"
    run = tmp_path / "run"
    monkeypatch.setattr(runtime_module, "STATE_DIR", state)
    monkeypatch.setattr(runtime_module, "RUNTIME_DIR", run)
    monkeypatch.setattr(runtime_module, "CONFIG_PATH", state / "configuration.json")
    monkeypatch.setattr(runtime_module, "STATUS_PATH", state / "runtime-status.json")
    monkeypatch.setattr(runtime_module, "SOCKET_PATH", run / "runtime.sock")
    monkeypatch.setattr(runtime_module, "PID_PATH", run / "browser.pid")
    monkeypatch.setattr(runtime_module, "PROFILE_DIR", state / "browser-profile")
    chrome_xdg_root = state / "chrome-xdg"
    monkeypatch.setattr(runtime_module, "CHROME_XDG_ROOT", chrome_xdg_root)
    monkeypatch.setattr(runtime_module, "CHROME_XDG_CONFIG", chrome_xdg_root / "config")
    monkeypatch.setattr(runtime_module, "CHROME_XDG_CACHE", chrome_xdg_root / "cache")
    monkeypatch.setattr(runtime_module, "CHROME_XDG_DATA", chrome_xdg_root / "data")
    monkeypatch.setattr(runtime_module, "BOOT_MARKER_PATH", state / "browser-boot.json")
    monkeypatch.setattr(runtime_module, "CHROME_BINARY", Path("/bin/true"))
    monkeypatch.setattr(runtime_module.chrome_profile_storage, "locked_installed_version", lambda root: "152.0.7977.82-1")
    # These legacy browser/consent/countdown tests exercise the online path.
    # The disconnected path has its own dedicated internet-gate test suite.
    from types import SimpleNamespace
    monkeypatch.setattr(
        runtime_module, "InternetMonitor",
        lambda: SimpleNamespace(online=True, state="online", last_checked_at=None),
    )
    state.mkdir(parents=True)
    run.mkdir(parents=True)
    return state, run


def test_display_configuration_starts_browser_and_survives_runtime_recreation(monkeypatch, tmp_path):
    state, _run = _configure_runtime_paths(monkeypatch, tmp_path)

    graphical_env = {
        "HOME": str(tmp_path / "home"),
        "USER": "kiosk",
        "LOGNAME": "kiosk",
        "PATH": "/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "XDG_RUNTIME_DIR": str(tmp_path / "xdg"),
        "WAYLAND_DISPLAY": "wayland-0",
        "DBUS_SESSION_BUS_ADDRESS": f"unix:path={tmp_path / 'xdg' / 'bus'}",
        "XDG_SESSION_TYPE": "wayland",
        "XDG_CURRENT_DESKTOP": "ubuntu:GNOME",
        "DESKTOP_SESSION": "ubuntu",
        "GDK_BACKEND": "wayland",
    }
    monkeypatch.setattr(runtime_module.DisplayRuntime, "_graphical_environment", lambda self: dict(graphical_env))

    launched: list[tuple[list[str], dict[str, str]]] = []
    launch_stdio: list[tuple[object, object]] = []
    pids = iter((5101, 5102))

    def fake_popen(command, **kwargs):
        launched.append((list(command), dict(kwargs["env"])))
        launch_stdio.append((kwargs.get("stdout"), kwargs.get("stderr")))
        return _FakeProcess(next(pids))

    monkeypatch.setattr(runtime_module.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(runtime_module.os, "killpg", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(runtime_module.time, "sleep", lambda _seconds: None)
    navigated: list[str] = []
    monkeypatch.setattr(
        runtime_module.DisplayRuntime,
        "_install_early_protection_and_navigate",
        lambda self, url: navigated.append(url),
    )

    kiosk_url = "https://display.example.test/client/4242"
    runtime = runtime_module.DisplayRuntime()
    assert runtime.configuration == {}
    assert runtime.browser_requested is False

    applied = runtime.apply_configuration(
        {"schema_version": 1, "revision": 1, "kiosk_url": kiosk_url}
    )
    assert applied == {
        "applied": True,
        "revision": 1,
        "schema_version": 1,
        "browser_refresh_interval_sec": 900,
    }
    assert runtime.browser_requested is True
    assert runtime.browser is not None and runtime.browser.pid == 5101

    persisted = json.loads((state / "configuration.json").read_text(encoding="utf-8"))
    assert persisted == {
        "schema_version": 1,
        "revision": 1,
        "kiosk_url": kiosk_url,
        "browser_refresh_interval_sec": 900,
    }
    status = json.loads((state / "runtime-status.json").read_text(encoding="utf-8"))
    assert status["state"] == "running"
    assert status["configuration_revision"] == 1
    assert status["browser_pid"] == 5101

    first_command, first_env = launched[0]
    assert first_command[0] == "/bin/true"
    assert "--ozone-platform=wayland" in first_command
    assert "--start-fullscreen" in first_command
    assert "--kiosk" not in first_command
    assert first_command[-1] == "about:blank"
    assert navigated == [kiosk_url]
    assert first_env["WAYLAND_DISPLAY"] == "wayland-0"
    assert first_env["XDG_SESSION_TYPE"] == "wayland"
    assert first_env["XDG_CONFIG_HOME"] == str(state / "chrome-xdg" / "config")
    assert first_env["XDG_CACHE_HOME"] == str(state / "chrome-xdg" / "cache")
    assert first_env["XDG_DATA_HOME"] == str(state / "chrome-xdg" / "data")
    assert launch_stdio[0][0] is runtime_module.subprocess.DEVNULL
    assert launch_stdio[0][1] is None

    # Simulate service recreation/reboot: durable Display configuration is reloaded
    # and makes the browser desired again without any cloned machine state.
    recreated = runtime_module.DisplayRuntime()
    assert recreated.configuration == persisted
    assert recreated.browser_requested is True
    started = recreated.start_browser()
    assert started["started"] is True
    assert recreated.browser is not None and recreated.browser.pid == 5102
    assert launched[1][0][-1] == "about:blank"
    assert navigated == [kiosk_url, kiosk_url]


def test_graphical_environment_requires_exact_local_wayland_session(monkeypatch, tmp_path):
    import socket
    from types import SimpleNamespace

    uid = 1000
    xdg_runtime = tmp_path / "run-user-1000"
    xdg_runtime.mkdir()

    bus = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    wayland = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    bus.bind(str(xdg_runtime / "bus"))
    wayland.bind(str(xdg_runtime / "wayland-0"))

    real_path = Path

    def mapped_path(value):
        if str(value) == f"/run/user/{uid}":
            return xdg_runtime
        return real_path(value)

    monkeypatch.setattr(runtime_module, "Path", mapped_path)

    # The execution container itself is root. Preserve the real Unix-socket mode
    # while presenting the ownership that a real kiosk user's /run/user/<uid>
    # sockets have on Ubuntu.
    path_type = type(xdg_runtime)
    real_stat = path_type.stat

    def kiosk_owned_stat(self, *args, **kwargs):
        metadata = real_stat(self, *args, **kwargs)
        if self in {xdg_runtime / "bus", xdg_runtime / "wayland-0"}:
            return SimpleNamespace(st_uid=uid, st_mode=metadata.st_mode)
        return metadata

    monkeypatch.setattr(path_type, "stat", kiosk_owned_stat)
    monkeypatch.setattr(runtime_module.os, "getuid", lambda: uid)
    monkeypatch.setattr(
        runtime_module.pwd,
        "getpwuid",
        lambda value: SimpleNamespace(pw_name="kiosk", pw_dir="/home/kiosk") if value == uid else None,
    )

    session_props = {
        "Name": "kiosk",
        "User": str(uid),
        "Seat": "seat0",
        "Remote": "no",
        "Class": "user",
        "Type": "wayland",
        "Active": "yes",
        "State": "active",
        "LockedHint": "no",
    }

    def loginctl_value(kind: str, ident: str, prop: str) -> str:
        if (kind, ident, prop) == ("seat", "seat0", "ActiveSession"):
            return "c7"
        assert kind == "session" and ident == "c7"
        return session_props[prop]

    monkeypatch.setattr(runtime_module.DisplayRuntime, "_loginctl_value", staticmethod(loginctl_value))

    try:
        runtime = runtime_module.DisplayRuntime()
        environment = runtime._graphical_environment()
    finally:
        bus.close()
        wayland.close()

    assert environment["USER"] == "kiosk"
    assert environment["XDG_RUNTIME_DIR"] == str(xdg_runtime)
    assert environment["WAYLAND_DISPLAY"] == "wayland-0"
    assert environment["DBUS_SESSION_BUS_ADDRESS"] == f"unix:path={xdg_runtime / 'bus'}"
    assert environment["XDG_SESSION_TYPE"] == "wayland"
    assert environment["GDK_BACKEND"] == "wayland"


def test_reset_browser_clears_profile_then_runs_ten_second_countdown(monkeypatch, tmp_path):
    state, _run = _configure_runtime_paths(monkeypatch, tmp_path)
    profile = state / "browser-profile"
    profile.mkdir()
    (profile / "Cookies").write_text("secret", encoding="utf-8")
    runtime = runtime_module.DisplayRuntime()
    runtime.configuration = {"schema_version": 1, "revision": 1, "kiosk_url": "https://example.test"}
    runtime.browser_requested = True
    monkeypatch.setattr(runtime, "stop_browser", lambda **_kwargs: {"stopped": True})
    seen = []
    monkeypatch.setattr(runtime, "_status", lambda state_name, **details: seen.append((state_name, details)))
    monkeypatch.setattr(runtime, "_countdown", lambda step, seconds, **kwargs: seen.append((step, {"seconds": seconds, **kwargs})))
    monkeypatch.setattr(runtime, "start_browser", lambda **_kwargs: {"started": True, "pid": 44})

    result = runtime.reset_browser()

    assert result["reset"] is True
    assert not profile.exists()
    assert any(name == "resetting" and details.get("step") == "clear_cookies" and details.get("clear_reason") == "reset_browser" for name, details in seen)
    assert any(name == "countdown" and details["seconds"] == 10 for name, details in seen)


def test_boot_countdown_is_once_per_real_boot(monkeypatch, tmp_path):
    state, _run = _configure_runtime_paths(monkeypatch, tmp_path)
    boot_id_path = tmp_path / "boot-id"
    boot_id_path.write_text("boot-a\n", encoding="ascii")
    monkeypatch.setattr(runtime_module, "BOOT_ID_PATH", boot_id_path)
    runtime = runtime_module.DisplayRuntime()
    runtime.shared_group_gid = os.getgid()
    assert runtime._boot_start_required() is True
    runtime._mark_browser_start_this_boot()
    assert runtime._boot_start_required() is False
    boot_id_path.write_text("boot-b\n", encoding="ascii")
    assert runtime._boot_start_required() is True


def test_normal_system_boot_does_not_erase_consented_profile(monkeypatch, tmp_path):
    state, _run = _configure_runtime_paths(monkeypatch, tmp_path)
    profile = state / "browser-profile"
    profile.mkdir()
    cookie = profile / "Cookies"
    cookie.write_text("previous-website-consent", encoding="utf-8")
    runtime = runtime_module.DisplayRuntime()
    runtime.boot_start_pending = True
    runtime.browser_requested = True
    runtime.configuration = {"schema_version": 1, "revision": 1, "kiosk_url": "https://example.test"}
    monkeypatch.setattr(runtime, "_countdown", lambda *args, **kwargs: None)
    monkeypatch.setattr(runtime, "start_browser", lambda **kwargs: {"started": True})
    monkeypatch.setattr(runtime, "_boot_start_required", lambda: True)
    monkeypatch.setattr(runtime, "_mark_browser_start_this_boot", lambda: None)
    runtime._start_browser_with_boot_policy()
    assert cookie.read_text(encoding="utf-8") == "previous-website-consent"
    assert runtime.boot_start_pending is False


def test_backend_and_gui_start_preserve_profile_and_count_down_ten_seconds(monkeypatch, tmp_path):
    state, _run = _configure_runtime_paths(monkeypatch, tmp_path)
    profile = state / "browser-profile"
    profile.mkdir()
    (profile / "Cookies").write_text("session", encoding="utf-8")
    runtime = runtime_module.DisplayRuntime()
    runtime.configuration = {"schema_version": 1, "revision": 1, "kiosk_url": "https://example.test"}
    seen = []
    monkeypatch.setattr(runtime, "_status", lambda state_name, **details: seen.append((state_name, details)))
    monkeypatch.setattr(runtime, "_countdown", lambda step, seconds, **kwargs: seen.append((step, {"seconds": seconds, **kwargs})))
    monkeypatch.setattr(runtime, "start_browser", lambda **_kwargs: {"started": True, "pid": 77})

    result = runtime.request_start_browser(source="backend")
    assert result["started"] is True
    assert (profile / "Cookies").read_text(encoding="utf-8") == "session"
    assert any(name == "countdown" and details["seconds"] == 10 for name, details in seen)

    seen.clear()
    seen.clear()
    result = runtime.request_start_browser(source="gui")
    assert result["started"] is True
    assert (profile / "Cookies").read_text(encoding="utf-8") == "session"
    assert any(name == "countdown" and details["seconds"] == 10 for name, details in seen)


def test_calendar_wake_preserves_profile_without_start_countdown(monkeypatch, tmp_path):
    state, _run = _configure_runtime_paths(monkeypatch, tmp_path)
    profile = state / "browser-profile"
    profile.mkdir()
    cookie = profile / "Cookies"
    cookie.write_text("preserve-me", encoding="utf-8")
    runtime = runtime_module.DisplayRuntime()
    runtime.configuration = {"schema_version": 1, "revision": 1, "kiosk_url": "https://example.test"}
    monkeypatch.setattr(runtime, "start_browser", lambda **_kwargs: {"started": True, "pid": 88})
    monkeypatch.setattr(runtime, "_countdown", lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("calendar wake must not count down")))

    result = runtime.request_start_browser(source="calendar")
    assert result["started"] is True
    assert cookie.read_text(encoding="utf-8") == "preserve-me"


def test_url_change_preserves_profile_and_counts_down_ten_seconds(monkeypatch, tmp_path):
    state, _run = _configure_runtime_paths(monkeypatch, tmp_path)
    profile = state / "browser-profile"
    profile.mkdir()
    (profile / "Cookies").write_text("old-url-session", encoding="utf-8")
    runtime = runtime_module.DisplayRuntime()
    runtime.configuration = {"schema_version": 1, "revision": 1, "kiosk_url": "https://old.example.test"}
    runtime.browser_requested = True
    monkeypatch.setattr(runtime, "stop_browser", lambda **_kwargs: {"stopped": True})
    monkeypatch.setattr(runtime, "start_browser", lambda **_kwargs: {"started": True, "pid": 99})
    seen = []
    monkeypatch.setattr(runtime, "_status", lambda state_name, **details: seen.append((state_name, details)))
    monkeypatch.setattr(runtime, "_countdown", lambda step, seconds, **kwargs: seen.append((step, {"seconds": seconds, **kwargs})))

    runtime.apply_configuration({"schema_version": 1, "revision": 2, "kiosk_url": "https://new.example.test"})
    assert (profile / "Cookies").read_text(encoding="utf-8") == "old-url-session"
    assert any(name == "countdown" and details["seconds"] == 10 for name, details in seen)


def test_schema_one_to_two_same_revision_can_add_refresh_without_browser_restart(monkeypatch, tmp_path):
    state, _run = _configure_runtime_paths(monkeypatch, tmp_path)
    profile = state / "browser-profile"
    profile.mkdir()
    cookie = profile / "Cookies"
    cookie.write_text("preserve-me", encoding="utf-8")

    runtime = runtime_module.DisplayRuntime()
    runtime.configuration = {
        "schema_version": 1,
        "revision": 7,
        "kiosk_url": "https://example.test",
        "browser_refresh_interval_sec": 900,
    }
    runtime.browser_requested = True

    monkeypatch.setattr(
        runtime,
        "stop_browser",
        lambda **_kwargs: (_ for _ in ()).throw(AssertionError("schema-only upgrade must not stop Chrome")),
    )
    monkeypatch.setattr(
        runtime,
        "start_browser",
        lambda: (_ for _ in ()).throw(AssertionError("schema-only upgrade must not start Chrome")),
    )
    monkeypatch.setattr(
        runtime,
        "_clear_browser_profile",
        lambda **_kwargs: (_ for _ in ()).throw(AssertionError("schema-only upgrade must not clear profile")),
    )
    monkeypatch.setattr(
        runtime,
        "_countdown",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("schema-only upgrade must not count down")),
    )

    applied = runtime.apply_configuration(
        {
            "schema_version": 2,
            "revision": 7,
            "kiosk_url": "https://example.test",
            "browser_refresh_interval_sec": 120,
        }
    )

    assert applied == {
        "applied": True,
        "revision": 7,
        "schema_version": 2,
        "browser_refresh_interval_sec": 120,
    }
    assert runtime.configuration["browser_refresh_interval_sec"] == 120
    assert cookie.read_text(encoding="utf-8") == "preserve-me"
    persisted = json.loads((state / "configuration.json").read_text(encoding="utf-8"))
    assert persisted == runtime.configuration

    with pytest.raises(ValueError, match="revision matcher ikke"):
        runtime.apply_configuration(
            {
                "schema_version": 2,
                "revision": 7,
                "kiosk_url": "https://example.test",
                "browser_refresh_interval_sec": 300,
            }
        )


def test_boot_marker_is_persisted_only_after_successful_browser_start(monkeypatch, tmp_path):
    state, _run = _configure_runtime_paths(monkeypatch, tmp_path)
    boot_id_path = tmp_path / "boot-id"
    boot_id_path.write_text("boot-a\n", encoding="ascii")
    monkeypatch.setattr(runtime_module, "BOOT_ID_PATH", boot_id_path)

    runtime = runtime_module.DisplayRuntime()
    runtime.shared_group_gid = os.getgid()
    runtime.boot_start_pending = True
    seen: list[tuple[str, object]] = []
    monkeypatch.setattr(runtime, "_clear_browser_profile", lambda **kwargs: seen.append(("clear", kwargs)))
    monkeypatch.setattr(runtime, "_countdown", lambda step, seconds, **kwargs: seen.append(("countdown", (step, seconds, kwargs))))

    attempts = iter((RuntimeError("first start failed"), {"started": True, "pid": 6001}))

    def fake_start_browser(**_kwargs):
        result = next(attempts)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(runtime, "start_browser", fake_start_browser)

    with pytest.raises(RuntimeError, match="first start failed"):
        runtime._start_browser_with_boot_policy()

    assert runtime.boot_start_pending is False
    assert runtime._boot_start_required() is True
    assert not (state / "browser-boot.json").exists()
    assert [name for name, _value in seen].count("countdown") == 1

    result = runtime._start_browser_with_boot_policy()

    assert result["started"] is True
    assert runtime._boot_start_required() is False
    marker_path = state / "browser-boot.json"
    assert marker_path.is_file()
    marker = json.loads(marker_path.read_text(encoding="utf-8"))
    assert marker["boot_id"] == "boot-a"
    assert marker["countdown_reason"] == "system_start"
    assert marker["countdown_seconds"] == 10
    assert [name for name, _value in seen].count("countdown") == 1


def test_display_runtime_unit_routes_chrome_stderr_to_journal():
    root = Path(__file__).resolve().parents[2]
    unit = (root / "client/systemd/clientflow-display-runtime.service").read_text(encoding="utf-8")
    assert "StandardError=journal" in unit



def test_chrome_upgrade_and_rollback_keep_legacy_profile_and_new_profile_disjoint(monkeypatch, tmp_path):
    state, _run = _configure_runtime_paths(monkeypatch, tmp_path)
    version = ["152.0.7977.82-1"]
    monkeypatch.setattr(runtime_module.chrome_profile_storage, "locked_installed_version", lambda root: version[0])
    monkeypatch.setattr(runtime_module.DisplayRuntime, "_graphical_environment", lambda self: {})
    runtime = runtime_module.DisplayRuntime()
    runtime.configuration = {"schema_version": 1, "revision": 1, "kiosk_url": "https://example.test"}
    old_command, old_env = runtime._browser_command()
    legacy = state / "browser-profile"
    (legacy / "Default" / "Cookies").write_bytes(b"old-version-only")
    version[0] = "159.0.8154.58-1"
    new_command, new_env = runtime._browser_command()
    profile = state / "chrome-versioned" / version[0] / "profile"
    assert f"--user-data-dir={legacy}" in old_command
    assert f"--user-data-dir={profile}" in new_command
    for name in ("XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME"):
        assert old_env[name] != new_env[name]
        assert Path(new_env[name]).is_relative_to(profile.parent)
    assert not (profile / "Default" / "Cookies").exists()
    (profile / "Default" / "Cookies").write_bytes(b"new-version-only")
    version[0] = "152.0.7977.82-1"
    rolled_back, env = runtime._browser_command()
    assert rolled_back == old_command
    assert env == old_env
    assert (legacy / "Default" / "Cookies").read_bytes() == b"old-version-only"
    assert (profile / "Default" / "Cookies").read_bytes() == b"new-version-only"
    version[0] = "159.0.8154.58-1"
    runtime._clear_browser_profile(reason="reset_browser")
    assert not profile.exists()
    assert (legacy / "Default" / "Cookies").read_bytes() == b"old-version-only"
