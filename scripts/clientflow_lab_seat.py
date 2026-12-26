"""One real PAM/logind Wayland seat in the NIC-less Ubuntu guest.

The virtual monitor replaces the physical display. ClientFlow's own session
discovery, GUI, readiness, unit files and activation checks are unmodified.
"""

from pathlib import Path
import os
import pwd
import re
import subprocess
import time

from service1.clientflow_managed_release_registry import require
from scripts.clientflow_lab_domains import command, mark

UNIT = "cf-lab-wayland.service"
DISPLAY = "clientflow-display-runtime.service"
USER = "clientflow-kiosk"


def session_unit(uid, options):
    require(type(uid) is int and 1000 <= uid < 65000, "Invalid seat UID")
    flags = " --no-x11" if "--no-x11" in options else ""
    if "--wayland " in options:
        flags += " --wayland"
    return f"""[Unit]
Description=Disposable GNOME Wayland console
After=systemd-logind.service systemd-user-sessions.service
Before=clientflow-display-runtime.service clientflow-display-agent.service
Conflicts=getty@tty7.service
[Service]
Type=simple
User=clientflow-kiosk
PAMName=cf-lab-wayland
TTYPath=/dev/tty7
StandardInput=tty-force
StandardOutput=journal
StandardError=journal
Environment=XDG_RUNTIME_DIR=/run/user/{uid}
Environment=DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/{uid}/bus
Environment=XDG_SESSION_TYPE=wayland XDG_SESSION_CLASS=user XDG_SEAT=seat0 XDG_VTNR=7
Environment=XDG_CURRENT_DESKTOP=GNOME GSETTINGS_BACKEND=memory LIBGL_ALWAYS_SOFTWARE=1
ExecStart=/usr/bin/gnome-shell --headless --virtual-monitor=1920x1080{flags}
[Install]
WantedBy=multi-user.target
"""


def setup(first):
    require(
        os.geteuid() == 0
        and Path(__file__).resolve().parents[1] == Path("/opt/cf-lab")
        and {n.name for n in Path("/sys/class/net").iterdir()} == {"lo"}
        and command("systemd-detect-virt", "--vm").strip() == "kvm",
        "Wrong seat host",
    )
    uid = pwd.getpwnam(USER).pw_uid
    runtime = Path("/run/user") / str(uid)
    if first:
        # GDM and the Ubuntu Wayland session are installed for the real
        # platform prerequisite. The test owns a single virtual console.
        for service in ("gdm3.service", "gdm.service"):
            if Path("/usr/lib/systemd/system", service).is_file():
                command("systemctl", "stop", service)
        alias = Path("/etc/systemd/system/display-manager.service")
        if alias.is_symlink():
            require(alias.resolve().name in ("gdm3.service", "gdm.service"), "Other display manager")
            alias.unlink()
        profile = Path("/etc/pam.d/cf-lab-wayland")
        with profile.open("x") as f:
            f.write(
                "account required pam_unix.so\nsession required pam_loginuid.so\n"
                "session required pam_systemd.so type=wayland class=user\n"
            )
        profile.chmod(0o644)
        unit = Path("/etc/systemd/system") / UNIT
        with unit.open("x") as f:
            f.write(session_unit(uid, command("gnome-shell", "--help-all")))
        unit.chmod(0o644)
        command("systemctl", "daemon-reload")
        command("systemctl", "enable", UNIT)
    mark("console")
    command("chvt", "7")
    if first:
        command("systemctl", "start", UNIT)
    mark("seat_login")
    end = time.monotonic() + (90 if first else 240)
    while time.monotonic() < end:
        if (runtime / "bus").is_socket() and any(p.is_socket() for p in runtime.glob("wayland-*")):
            ident = command("loginctl", "show-seat", "seat0", "-p", "ActiveSession", "--value").strip()
            if re.fullmatch(r"[a-z0-9]+", ident):
                data = command(
                    "loginctl",
                    "show-session",
                    ident,
                    "-p",
                    "Name",
                    "-p",
                    "Seat",
                    "-p",
                    "Class",
                    "-p",
                    "State",
                    "-p",
                    "Type",
                    "-p",
                    "Remote",
                    "-p",
                    "Active",
                    "-p",
                    "LockedHint",
                )
                values = dict(line.split("=", 1) for line in data.splitlines())
                if values.get("Name") == USER and values.get("State") == "active":
                    check_session(values)
                    return
            command("chvt", "7")
        time.sleep(1)
    raise RuntimeError("No Wayland seat")


def check_session(data):
    require(
        data
        == dict(
            Name=USER,
            Seat="seat0",
            Class="user",
            State="active",
            Type="wayland",
            Remote="no",
            Active="yes",
            LockedHint="no",
        ),
        "Wrong active session",
    )


def verify_gui(release):
    # The window launched by the release must be a live child of the
    # actual display service. A separately launched GTK probe cannot satisfy this.
    import json

    state = Path("/var/lib/clientflow/display-runtime/local-gui-status.json")
    parent = int(command("systemctl", "show", DISPLAY, "-p", "MainPID", "--value"))
    uid = pwd.getpwnam(USER).pw_uid
    record = json.loads(state.read_bytes())
    pid = record["pid"]
    require(
        type(pid) is int
        and pid > 1
        and parent > 1
        and record["state"] == "running"
        and not record["error"]
        and 0 <= time.time() - record["updated_at"] <= 5,
        "Unhealthy runtime GUI",
    )
    proc = Path("/proc") / str(pid)
    args = (proc / "cmdline").read_bytes().split(b"\0")
    require(
        proc.stat().st_uid == uid
        and re.search(rf"^PPid:\s+{parent}$", (proc / "status").read_text(), re.M)
        and any(
            Path(os.fsdecode(a)).resolve() == release / "client-runtime/libexec/local-gui"
            for a in args
            if a.startswith(b"/")
        ),
        "Unrelated GUI process",
    )
    return pid


def diagnostics():
    # Report only fixed names and failure categories, never HTTP bodies or logs.
    for unit in (
        UNIT,
        "clientflow-platform-prepare",
        "clientflow-display-platform-prepare",
        DISPLAY,
        "clientflow-stable-rollback-promote",
        "clientflow.target",
    ):
        try:
            status = command("systemctl", "show", unit, "-p", "ActiveState", "--value").strip()
            if status in {"activating", "inactive", "failed", "active", "deactivating"}:
                mark(unit.split(".")[0].replace("-", "_") + "_" + status)
            log = command("journalctl", "--boot", "--no-pager", "-o", "cat", "-n", "60", "-u", unit)
            for tag in [
                "pam_systemd",
                "Failed to set up",
                "Failed to open",
                "Failed at step",
                "mangler Chrome",
                "mangler",
                "gsettings",
                "apt-get",
                "dpkg",
                "GDM3",
                "Wayland-session",
                "DISPLAY_READINESS_FAILED",
                "Traceback",
                "Permission denied",
                "No such file",
                "not found",
                "failed to get",
                "No such schema",
                "No such key",
            ]:
                if tag in log:
                    mark(re.sub("[^A-Za-z0-9]", "_", tag))
            for line in re.findall(r'File "[^"]*/([a-z_]+).py", line ([0-9]+)', log)[-3:]:
                mark("_".join(line))
        except (OSError, subprocess.SubprocessError):
            mark("journal_unavailable")
