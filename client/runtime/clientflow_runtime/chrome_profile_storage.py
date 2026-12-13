"""Version-fenced Chrome profile and exact local launch identity.

The legacy Chrome pin is a compatibility boundary for predecessors that
still use the original profile directory. Never copy newer state backward.
No network, package install, profile migration or automatic data deletion.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import stat
import subprocess
from urllib.request import build_opener, HTTPRedirectHandler

LEGACY_VERSION = "152.0.7977.82-1"
VERSION = re.compile(r"[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}-[1-9][0-9]{0,5}\Z")
LOCK_RELATIVE = Path("runtime-inputs/platform/runtime-platform-inputs.lock.json")
CHROME_EXECUTABLE = Path("/opt/google/chrome/chrome")
VERSION_URL = "http://127.0.0.1:9222/json/version"


def valid_version(value):
    return isinstance(value, str) and VERSION.fullmatch(value) is not None


def locked_installed_version(active_root: Path) -> str:
    """Require one exact local release and installed package before selection."""
    try:
        root = active_root.resolve(strict=True)
        path = root / LOCK_RELATIVE
        with path.open("rb") as stream:
            raw = stream.read(65537)
        if len(raw) > 65536:
            raise ValueError("Oversized Chrome lock")
        lock = json.loads(raw)
        rows = lock["platform_artifacts"]
        if (lock.get("schema_version") != 1 or lock.get("architecture") != "amd64"
                or not isinstance(rows, list) or len(rows) != 1):
            raise ValueError("Invalid Chrome lock")
        row = rows[0]
        version = row["version"]
        if (not valid_version(version) or row["package"] != "google-chrome-stable"
                or row["architecture"] != "amd64"
                or row["file"] != f"google-chrome-stable_{version}_amd64.deb"
                or not isinstance(row["sha256"], str)
                or not re.fullmatch(r"[a-f0-9]{64}", row["sha256"])):
            raise ValueError("Invalid Chrome lock")
        result = subprocess.run(
            ["/usr/bin/dpkg-query", "-W", "-f=${Status}\t${Version}\t${Architecture}",
             "google-chrome-stable"],
            check=True, capture_output=True, text=True, timeout=5,
        )
        if (result.stdout.strip().split("\t") != ["install ok installed", version, "amd64"]
                or active_root.resolve(strict=True) != root):
            raise ValueError("Chrome package or active release changed")
        return version
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError) as exc:
        raise RuntimeError("Chrome installed version does not match the active release lock") from exc


def storage_paths(state: Path, version: str, *, legacy_profile: Path, legacy_xdg: Path) -> tuple[Path, Path]:
    if not valid_version(version):
        raise RuntimeError("Invalid Chrome profile version")
    if version == LEGACY_VERSION:
        if legacy_profile != state / "browser-profile" or legacy_xdg != state / "chrome-xdg":
            raise RuntimeError("Invalid legacy Chrome storage")
        return legacy_profile, legacy_xdg
    root = state / "chrome-versioned" / version
    return root / "profile", root / "xdg"


def ensure_private_directory(state: Path, target: Path) -> None:
    """Reject symlinks, foreign ownership and writable shared path components."""
    try:
        relative = target.relative_to(state)
        if not relative.parts or any(part in (".", "..") for part in relative.parts):
            raise ValueError("Invalid Chrome storage path")
        root = state.lstat()
        if not stat.S_ISDIR(root.st_mode) or root.st_uid != os.geteuid() or root.st_mode & 0o022:
            raise ValueError("Invalid Chrome storage root")
        path = state
        for part in relative.parts:
            path = path / part
            path.mkdir(mode=0o700, exist_ok=True)
            meta = path.lstat()
            if not stat.S_ISDIR(meta.st_mode) or meta.st_uid != os.geteuid() or meta.st_mode & 0o022:
                raise ValueError("Invalid Chrome storage directory")
            os.chmod(path, 0o700)
    except (OSError, ValueError) as exc:
        raise RuntimeError("Unsafe Chrome profile directory") from exc


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("Unexpected Chrome version redirect")


def verify_running_browser(pid: int, expected: str) -> None:
    """Verify local process executable and CDP version before kiosk navigation."""
    if type(pid) is not int or pid <= 1 or not valid_version(expected):
        raise RuntimeError("Invalid Chrome launch identity")
    try:
        actual = Path(f"/proc/{pid}/exe").stat()
        binary = CHROME_EXECUTABLE.stat()
        if (actual.st_dev, actual.st_ino) != (binary.st_dev, binary.st_ino):
            raise ValueError("Chrome executable identity mismatch")
        with build_opener(_NoRedirect()).open(VERSION_URL, timeout=2) as response:
            raw = response.read(65537)
        if len(raw) > 65536:
            raise ValueError("Oversized Chrome version response")
        row = json.loads(raw)
        if not isinstance(row, dict) or row.get("Browser") != "Chrome/" + expected.rsplit("-", 1)[0]:
            raise ValueError("Chrome running product version mismatch")
        after = Path(f"/proc/{pid}/exe").stat()
        if (after.st_dev, after.st_ino) != (binary.st_dev, binary.st_ino):
            raise ValueError("Chrome process changed")
    except (OSError, ValueError, TypeError) as exc:
        raise RuntimeError("Running Chrome does not match the selected release version") from exc
