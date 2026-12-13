"""Bounded recurring kiosk-session baseline for Ubuntu 26.04.

The policy only mutates host/session settings while the canonical local kiosk
session is active on seat0.  cfadmin, frozen ClientFlow domains and credentials
are intentionally outside this authority.
"""
from __future__ import annotations

import os
from pathlib import Path
import pwd
import subprocess

KIOSK_USER = "clientflow-kiosk"
LOGINCTL = Path("/usr/bin/loginctl")
RUNUSER = Path("/usr/sbin/runuser")
SETPRIV = Path("/usr/bin/setpriv")
GSETTINGS = Path("/usr/bin/gsettings")
ACTIVE_BRAND_WALLPAPER = Path(
    "/opt/clientflow/active/client-runtime/brand/planiq-display/planiq-display-desktop-wallpaper-3840x2160.png"
)
NMCLI = Path("/usr/bin/nmcli")
RFKILL = Path("/usr/sbin/rfkill")
POWERPROFILESCTL = Path("/usr/bin/powerprofilesctl")
WPCTL = Path("/usr/bin/wpctl")
# All values needed to keep a Wayland information screen on and free of
# desktop notifications; the optional kiosk lockdown is not the authority.
CRITICAL_KIOSK_SETTINGS = frozenset({
    ("org.gnome.desktop.session", "idle-delay"),
    ("org.gnome.desktop.screensaver", "lock-enabled"),
    ("org.gnome.desktop.screensaver", "idle-activation-enabled"),
    ("org.gnome.desktop.screensaver", "ubuntu-lock-on-suspend"),
    ("org.gnome.desktop.lockdown", "disable-lock-screen"),
    ("org.gnome.settings-daemon.plugins.power", "idle-dim"),
    ("org.gnome.settings-daemon.plugins.power", "sleep-inactive-ac-type"),
    ("org.gnome.settings-daemon.plugins.power", "sleep-inactive-ac-timeout"),
    ("org.gnome.settings-daemon.plugins.power", "sleep-inactive-battery-type"),
    ("org.gnome.settings-daemon.plugins.power", "sleep-inactive-battery-timeout"),
    ("org.gnome.settings-daemon.plugins.power", "power-button-action"),
    ("org.gnome.desktop.notifications", "show-banners"),
    ("org.gnome.desktop.notifications", "show-in-lock-screen"),
})


class KioskSessionPolicyError(RuntimeError):
    pass


def _run(command: list[str], *, timeout: int = 30, check: bool = True) -> subprocess.CompletedProcess[str]:
    completed = subprocess.run(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=timeout,
        env={
            "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
            "LANG": "C.UTF-8",
        },
        check=False,
    )
    if check and completed.returncode != 0:
        raise KioskSessionPolicyError(
            f"Kommando fejlede ({completed.returncode}): {' '.join(command)}\n"
            f"{((completed.stdout or '') + (completed.stderr or ''))[-4000:]}"
        )
    return completed


def _session_properties(session_id: str) -> dict[str, str]:
    result = _run(
        [
            str(LOGINCTL),
            "show-session",
            session_id,
            "--property=Name",
            "--property=Active",
            "--property=Remote",
            "--property=Seat",
            "--property=Type",
        ],
        check=False,
    )
    if result.returncode != 0:
        return {}
    values: dict[str, str] = {}
    for raw in result.stdout.splitlines():
        if "=" not in raw:
            continue
        key, value = raw.split("=", 1)
        values[key] = value
    return values


def _active_local_kiosk_session() -> str | None:
    if not LOGINCTL.is_file() or not os.access(LOGINCTL, os.X_OK):
        raise KioskSessionPolicyError("Ubuntu host mangler /usr/bin/loginctl")
    result = _run([str(LOGINCTL), "list-sessions", "--no-legend", "--no-pager"])
    for raw in result.stdout.splitlines():
        parts = raw.split()
        if not parts:
            continue
        session_id = parts[0]
        properties = _session_properties(session_id)
        if (
            properties.get("Name") == KIOSK_USER
            and properties.get("Active", "").lower() == "yes"
            and properties.get("Remote", "").lower() == "no"
            and properties.get("Seat") == "seat0"
            and properties.get("Type", "").lower() == "wayland"
        ):
            return session_id
    return None


def _user_command(
    record: pwd.struct_passwd, command: list[str], *, use_setpriv: bool = False
) -> list[str]:
    runtime_dir = Path(f"/run/user/{record.pw_uid}")
    if use_setpriv:
        # The optional quick-settings guard runs with NoNewPrivileges=yes.
        # Avoid runuser/PAM session setup inside that sandbox. setpriv drops
        # directly to the fixed kiosk UID/GID and irreversibly drops caps.
        return [
            str(SETPRIV),
            f"--reuid={record.pw_uid}",
            f"--regid={record.pw_gid}",
            "--init-groups",
            "--inh-caps=-all",
            "--bounding-set=-all",
            "--no-new-privs",
            "env",
            f"HOME={record.pw_dir}",
            f"XDG_RUNTIME_DIR={runtime_dir}",
            f"DBUS_SESSION_BUS_ADDRESS=unix:path={runtime_dir / 'bus'}",
            *command,
        ]
    return [
        str(RUNUSER),
        "-u",
        KIOSK_USER,
        "--",
        "env",
        f"HOME={record.pw_dir}",
        f"XDG_RUNTIME_DIR={runtime_dir}",
        f"DBUS_SESSION_BUS_ADDRESS=unix:path={runtime_dir / 'bus'}",
        *command,
    ]


def _gsettings_checked(command: list[str]) -> subprocess.CompletedProcess[str]:
    result = _run(command)
    # dconf may emit a critical diagnostic but still return exit code zero
    # and a plausible GSettings value. Never treat that as verified policy.
    if (result.stderr or "").strip():
        raise KioskSessionPolicyError(
            "GNOME GSettings diagnostic: " + (result.stderr or "").strip()[-1000:]
        )
    return result


def _apply_gsettings(
    record: pwd.struct_passwd, *, lockdown_quicksettings: bool = False, use_setpriv: bool = False
) -> None:
    runtime_dir = Path(f"/run/user/{record.pw_uid}")
    bus = runtime_dir / "bus"
    if not bus.exists():
        # An active local kiosk Wayland session without its D-Bus is not a
        # successfully protected kiosk. Let the unit fail and retry on timer;
        # never report success while screen-lock/notification policy is absent.
        raise KioskSessionPolicyError("Aktiv kiosk-session mangler D-Bus; GNOME baseline ikke anvendt")
    # Notification banners are never part of the optional lockdown toggle.
    # They are a permanent kiosk-session baseline: Ubuntu/GNOME must not place
    # desktop banners over ClientFlow content. The recurring session policy and
    # the optional quick-settings guard both reassert the same fail-closed values.
    settings = [
        # Keep local GNOME command-line escape unavailable for the kiosk user.
        # This does not affect ClientFlow's brokered Terminal subsystem or
        # cfadmin's own login session.
        ("org.gnome.desktop.lockdown", "disable-command-line", "true"),
        ("org.gnome.settings-daemon.plugins.media-keys", "terminal", "[]"),
        # Alt+F9 must not minimize ClientFlow's permanent local status GUI.
        # Applied only inside clientflow-kiosk's DBus session, not cfadmin.
        ("org.gnome.desktop.wm.keybindings", "minimize", "[]"),
        ("org.gnome.settings-daemon.plugins.color", "night-light-enabled", "false"),
        ("org.gnome.desktop.interface", "color-scheme", "'default'"),
        ("org.gnome.desktop.notifications", "show-banners", "false"),
        ("org.gnome.desktop.notifications", "show-in-lock-screen", "false"),
        # These are mandatory for a permanently visible information screen.
        # The one-shot platform preparation is insufficient after GNOME/session
        # drift, and the optional lockdown feature must not own these values.
        ("org.gnome.desktop.session", "idle-delay", "uint32 0"),
        ("org.gnome.desktop.screensaver", "lock-enabled", "false"),
        ("org.gnome.desktop.screensaver", "idle-activation-enabled", "false"),
        ("org.gnome.desktop.screensaver", "ubuntu-lock-on-suspend", "false"),
        ("org.gnome.desktop.lockdown", "disable-lock-screen", "true"),
        ("org.gnome.settings-daemon.plugins.power", "idle-dim", "false"),
        ("org.gnome.settings-daemon.plugins.power", "sleep-inactive-ac-type", "'nothing'"),
        ("org.gnome.settings-daemon.plugins.power", "sleep-inactive-ac-timeout", "0"),
        ("org.gnome.settings-daemon.plugins.power", "sleep-inactive-battery-type", "'nothing'"),
        ("org.gnome.settings-daemon.plugins.power", "sleep-inactive-battery-timeout", "0"),
        ("org.gnome.settings-daemon.plugins.power", "power-button-action", "'nothing'"),
    ]
    if ACTIVE_BRAND_WALLPAPER.is_file():
        uri = ACTIVE_BRAND_WALLPAPER.as_uri()
        settings.extend(
            [
                ("org.gnome.desktop.background", "picture-uri", repr(uri)),
                ("org.gnome.desktop.background", "picture-uri-dark", repr(uri)),
                ("org.gnome.desktop.background", "picture-options", "'scaled'"),
                ("org.gnome.desktop.background", "primary-color", "'#111827'"),
                ("org.gnome.desktop.background", "secondary-color", "'#111827'"),
                ("org.gnome.desktop.background", "color-shading-type", "'solid'"),
            ]
        )
    else:
        print("CLIENTFLOW_KIOSK_SESSION_POLICY_OPTIONAL: PlanIQ Display wallpaper mangler", flush=True)
    for schema, key, value in settings:
        _gsettings_checked(_user_command(record, [str(GSETTINGS), "set", schema, key, value], use_setpriv=use_setpriv))

    # GNOME can acknowledge a write without changing a dconf-locked key.
    # Verify the canonical always-awake/never-lock values after applying them.
    # Only the kiosk user's active D-Bus is inspected, never cfadmin.
    for schema, key, expected in settings:
        if (schema, key) not in CRITICAL_KIOSK_SETTINGS:
            continue
        result = _gsettings_checked(_user_command(record, [str(GSETTINGS), "get", schema, key], use_setpriv=use_setpriv))
        if result.stdout.strip() != expected:
            raise KioskSessionPolicyError(f"GNOME kiosk baseline drift: {schema}/{key}")

    # A previous release does not own this feature. Scope reconciliation to
    # the active release and this already-verified local kiosk session.
    marker = Path("/opt/clientflow/active/client-runtime/libexec/kiosk-cursor-extension/metadata.json")
    if marker.is_file():
        from clientflow_runtime.display_platform_prepare import (
            DisplayPlatformPreparationError,
            reconcile_cursor_extension_settings,
        )
        try:
            reconcile_cursor_extension_settings(
                lambda args: _gsettings_checked(_user_command(
                    record, [str(GSETTINGS), *args], use_setpriv=use_setpriv
                )).stdout
            )
        except DisplayPlatformPreparationError as exc:
            raise KioskSessionPolicyError(str(exc)) from exc


def _apply_audio(record: pwd.struct_passwd, *, use_setpriv: bool = False) -> None:
    if not WPCTL.is_file() or not os.access(WPCTL, os.X_OK):
        print("CLIENTFLOW_KIOSK_SESSION_POLICY_OPTIONAL: /usr/bin/wpctl mangler", flush=True)
        return
    runtime_dir = Path(f"/run/user/{record.pw_uid}")
    if not (runtime_dir / "pipewire-0").exists():
        print("CLIENTFLOW_KIOSK_SESSION_POLICY_OPTIONAL: PipeWire sink ikke klar", flush=True)
        return
    base = _user_command(record, [str(WPCTL)], use_setpriv=use_setpriv)
    _run([*base, "set-mute", "@DEFAULT_AUDIO_SINK@", "0"])
    _run([*base, "set-volume", "@DEFAULT_AUDIO_SINK@", "0.60"])


def enforce(*, lockdown_quicksettings: bool = False, use_setpriv: bool = False) -> None:
    if os.geteuid() != 0:
        raise KioskSessionPolicyError("Kiosk session-policy kræver root")
    for binary in (SETPRIV if use_setpriv else RUNUSER, GSETTINGS, NMCLI, RFKILL):
        if not binary.is_file() or not os.access(binary, os.X_OK):
            raise KioskSessionPolicyError(f"Ubuntu kiosk-baseline mangler {binary}")

    session_id = _active_local_kiosk_session()
    if session_id is None:
        print("CLIENTFLOW_KIOSK_SESSION_POLICY_SKIPPED: ingen aktiv lokal kiosk-session", flush=True)
        return
    try:
        record = pwd.getpwnam(KIOSK_USER)
    except KeyError as exc:
        raise KioskSessionPolicyError("Canonical kiosk-bruger findes ikke") from exc
    if record.pw_uid == 0 or record.pw_dir != f"/home/{KIOSK_USER}":
        raise KioskSessionPolicyError("Canonical kiosk-account contract er ugyldig")

    # System-level quick-settings are only reasserted while kiosk owns seat0.
    if lockdown_quicksettings:
        _run([str(NMCLI), "networking", "on"])
    _run([str(NMCLI), "radio", "wifi", "on"])
    _run([str(RFKILL), "block", "bluetooth"])

    if POWERPROFILESCTL.is_file() and os.access(POWERPROFILESCTL, os.X_OK):
        _run([str(POWERPROFILESCTL), "set", "balanced"])
    else:
        print("CLIENTFLOW_KIOSK_SESSION_POLICY_OPTIONAL: powerprofilesctl mangler", flush=True)

    if use_setpriv:
        _apply_gsettings(record, lockdown_quicksettings=lockdown_quicksettings, use_setpriv=True)
        _apply_audio(record, use_setpriv=True)
    else:
        _apply_gsettings(record, lockdown_quicksettings=lockdown_quicksettings)
        _apply_audio(record)
    print(f"CLIENTFLOW_KIOSK_SESSION_POLICY_OK: session={session_id}", flush=True)


def main() -> int:
    try:
        enforce()
    except (OSError, ValueError, KioskSessionPolicyError) as exc:
        print(f"CLIENTFLOW_KIOSK_SESSION_POLICY_FAILED: {exc}", flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
