from __future__ import annotations

from pathlib import Path
import pwd
import grp
import shutil
import subprocess

from .transaction import (Layout, _disable_power_lifecycle_reporters, _quiesce_runtime, _remove_definitions,
                          _read_stable_system_dropin, _stable_system_dropin_path)
from .filesystem import fsync_directory

USERS = (
    "clientflow",
    "clientflow-status",
    "clientflow-control-browser",
    "clientflow-display-agent",
    "clientflow-display",
    "clientflow-livestream-agent",
    "clientflow-livestream-runtime",
    "clientflow-livestream-uploader",
    "clientflow-remote-desktop-agent",
    "clientflow-terminal-agent",
    "clientflow-terminal-session",
    "clientflow-system-agent",
    "clientflow-updater",
    "cfadmin",
    "clientflow-kiosk",
)
GROUPS = (
    "clientflow-display-control",
    "clientflow-livestream-control",
    *USERS,
)


def wipe(*, reason: str, confirm: str, layout: Layout = Layout()) -> None:
    if confirm != "DESTROY-CLIENTFLOW-STATE":
        raise RuntimeError("Wipe kræver den eksakte bekræftelse DESTROY-CLIENTFLOW-STATE")
    if len(reason.strip()) < 8:
        raise RuntimeError("Wipe kræver en konkret begrundelse")
    if layout.root == Path("/"):
        subprocess.run(["/usr/bin/systemctl", "disable", "--now", "planiq-rollback-outbox-export.timer"], check=False)
        subprocess.run(["/usr/bin/systemctl", "stop", "planiq-rollback-outbox-export.service"], check=False)
        subprocess.run(["/usr/bin/systemctl", "disable", "--now", "clientflow-updater.timer"], check=False)
        subprocess.run(["/usr/bin/systemctl", "stop", "clientflow-updater.service"], check=False)
        subprocess.run(["/usr/bin/systemctl", "stop", "clientflow-update-controller.service"], check=False)
        _quiesce_runtime(layout, require_target=False)
        _disable_power_lifecycle_reporters(layout)
        subprocess.run(["/usr/bin/systemctl", "disable", "clientflow.target"], check=False)
    # Never leave a managed override pointing at a removed host runtime.
    _, stable_system_dropin = _read_stable_system_dropin(layout)
    if stable_system_dropin is not None:
        dropin_path = _stable_system_dropin_path(layout)
        dropin_path.unlink()
        fsync_directory(dropin_path.parent)
    _remove_definitions(layout)
    for unit_name in ("planiq-rollback-outbox-export.service", "planiq-rollback-outbox-export.timer"):
        path = layout.unit_root / unit_name
        if path.is_symlink():
            raise RuntimeError("Stable rollback service definition er symlink")
        path.unlink(missing_ok=True)
    sudoers_root = layout.path("/etc/sudoers.d")
    if sudoers_root.is_dir() and not sudoers_root.is_symlink():
        for path in sorted(sudoers_root.glob("clientflow*")):
            metadata = path.lstat()
            if metadata.st_mode & 0o022 or not path.is_file() or path.is_symlink():
                raise RuntimeError(f"Wipe afviste usikker sudoers-fil: {path}")
            path.unlink()
    for absolute in (
        "/opt/clientflow",
        "/etc/clientflow",
        "/var/lib/clientflow",
        "/var/lib/planiq-rollback-outbox",
        "/run/clientflow",
        "/usr/lib/clientflow",
    ):
        path = layout.path(absolute)
        if path.is_symlink():
            path.unlink()
        elif path.exists():
            shutil.rmtree(path)
    if layout.root == Path("/"):
        subprocess.run(["/usr/bin/systemctl", "daemon-reload"], check=False)
        for user in USERS:
            try:
                pwd.getpwnam(user)
            except KeyError:
                continue
            subprocess.run(["/usr/sbin/userdel", user], check=False)
        for group in GROUPS:
            try:
                grp.getgrnam(group)
            except KeyError:
                continue
            subprocess.run(["/usr/sbin/groupdel", group], check=False)
