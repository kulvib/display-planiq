"""Profile separation and exact launch package/identity contracts."""
import io
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "client/runtime"))
from clientflow_runtime import chrome_profile_storage as chrome  # noqa: E402

OLD = "152.0.7977.82-1"
NEW = "159.0.8154.58-1"


def test_exact_lock_and_package_required_before_storage_selection(tmp_path, monkeypatch):
    root = tmp_path / "release"
    path = root / chrome.LOCK_RELATIVE
    path.parent.mkdir(parents=True)
    row = {"file": f"google-chrome-stable_{NEW}_amd64.deb", "package": "google-chrome-stable",
           "version": NEW, "architecture": "amd64", "sha256": "a"*64}
    path.write_text(json.dumps({"schema_version": 1, "architecture": "amd64",
                               "platform_artifacts": [row]}))
    output = [f"install ok installed\t{NEW}\tamd64"]

    def query(command, **kwargs):
        assert command[0] == "/usr/bin/dpkg-query"
        assert kwargs["timeout"] == 5 and kwargs["check"] is True
        return SimpleNamespace(stdout=output[0])

    monkeypatch.setattr(chrome.subprocess, "run", query)
    assert chrome.locked_installed_version(root) == NEW
    for value in (f"install ok installed\t{OLD}\tamd64",
                  f"deinstall ok config-files\t{NEW}\tamd64",
                  f"install ok installed\t{NEW}\tarm64"):
        output[0] = value
        with pytest.raises(RuntimeError, match="active release lock"):
            chrome.locked_installed_version(root)
    path.write_text("{}")
    with pytest.raises(RuntimeError, match="active release lock"):
        chrome.locked_installed_version(root)


def test_version_scoped_paths_never_follow_symlinks_or_modify_legacy(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    legacy = state / "browser-profile"
    old_xdg = state / "chrome-xdg"
    assert chrome.storage_paths(state, OLD, legacy_profile=legacy, legacy_xdg=old_xdg) == (legacy, old_xdg)
    profile, xdg = chrome.storage_paths(state, NEW, legacy_profile=legacy, legacy_xdg=old_xdg)
    chrome.ensure_private_directory(state, legacy)
    (legacy / "keep").write_text("unchanged")
    chrome.ensure_private_directory(state, profile)
    chrome.ensure_private_directory(state, xdg / "cache")
    assert profile.parent == xdg.parent
    assert profile.parent.name == NEW
    assert os.stat(profile).st_mode & 0o777 == 0o700
    assert (legacy / "keep").read_text() == "unchanged"
    outside = tmp_path / "outside"
    outside.mkdir()
    (xdg / "data").symlink_to(outside, target_is_directory=True)
    with pytest.raises(RuntimeError, match="Unsafe"):
        chrome.ensure_private_directory(state, xdg / "data")
    with pytest.raises(RuntimeError):
        chrome.storage_paths(state, "../escape", legacy_profile=legacy, legacy_xdg=old_xdg)
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("root_kind", ["missing", "shared", "symlink"])
def test_profile_storage_rejects_untrusted_service_root(tmp_path, root_kind):
    state = tmp_path / "state"
    outside = tmp_path / "outside"
    outside.mkdir()
    if root_kind == "shared":
        state.mkdir()
        state.chmod(0o770)
    elif root_kind == "symlink":
        state.symlink_to(outside, target_is_directory=True)
    with pytest.raises(RuntimeError, match="Unsafe Chrome profile directory"):
        chrome.ensure_private_directory(state, state / "chrome-xdg" / "config")
    assert not (state / "chrome-xdg").exists()
    assert list(outside.iterdir()) == []


def test_running_version_requires_exact_executable_and_cdp_product(tmp_path, monkeypatch):
    binary = tmp_path / "chrome"
    binary.write_bytes(b"executable fixture")
    monkeypatch.setattr(chrome, "CHROME_EXECUTABLE", binary)
    # Map the exact process path to the executable fixture; the actual
    # deployed code uses the real proc filesystem, not the fixture.
    original_stat = Path.stat
    identity = [binary]

    def fake_stat(self, *args, **kwargs):
        if str(self) == "/proc/4242/exe":
            return original_stat(identity[0], *args, **kwargs)
        return original_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", fake_stat)
    version = ["Chrome/159.0.8154.58"]

    def open_version(url, timeout):
        assert url == chrome.VERSION_URL and timeout == 2
        return io.BytesIO(json.dumps({"Browser": version[0]}).encode())

    monkeypatch.setattr(chrome, "build_opener", lambda *args: SimpleNamespace(open=open_version))
    chrome.verify_running_browser(4242, NEW)
    version[0] = "Chrome/152.0.7977.82"
    with pytest.raises(RuntimeError, match="Running Chrome"):
        chrome.verify_running_browser(4242, NEW)
    version[0] = "Chrome/159.0.8154.58"
    wrong = tmp_path / "other"
    wrong.write_bytes(b"other")
    identity[0] = wrong
    with pytest.raises(RuntimeError, match="Running Chrome"):
        chrome.verify_running_browser(4242, NEW)
