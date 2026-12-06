"""Actual disk-backed private file-channel challenge, not a mock filesystem."""
import base64
import hashlib
from pathlib import Path
import sys
import uuid

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "client/runtime"))
from clientflow_runtime import remote_desktop_file_probe as probe  # noqa: E402


def request():
    raw = bytes(range(64))
    return raw, {"type": probe.REQUEST, "session_id": str(uuid.uuid4()),
                 "data": base64.b64encode(raw).decode("ascii"),
                 "size_bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


def test_real_file_roundtrip_and_private_cleanup(tmp_path):
    staging = tmp_path / "staging"
    staging.mkdir(mode=0o700)
    existing = staging / "existing"
    existing.write_bytes(b"untouched")
    raw, message = request()
    result = probe.run_file_probe(message, staging)
    assert result["type"] == probe.RESULT and result["cleanup"] is True
    assert result["session_id"] == message["session_id"]
    offer, chunk, complete = result["frames"]
    assert offer["type"] == "file_download_offer" and offer["size_bytes"] == 64
    assert chunk["type"] == "file_download_chunk" and chunk["offset"] == 0
    assert base64.b64decode(chunk["data"], validate=True) == raw
    assert complete["type"] == "file_download_complete" and complete["sha256"] == message["sha256"]
    assert list(staging.iterdir()) == [existing] and existing.read_bytes() == b"untouched"


@pytest.mark.parametrize("changes", [
    {"path": "/home/clientflow-kiosk"}, {"size_bytes": True}, {"size_bytes": 65},
    {"sha256": "0"*64}, {"data": "!"*88}, {"session_id": "../outside"},
])
def test_malformed_challenge_never_creates_files(tmp_path, changes):
    _, message = request()
    with pytest.raises(ValueError):
        probe.run_file_probe({**message, **changes}, tmp_path)
    assert not list(tmp_path.iterdir())


def test_failed_download_cleans_only_probe_directory(tmp_path, monkeypatch):
    _, message = request()
    def fail(*args):
        raise OSError("read failed")
    monkeypatch.setattr(probe.FileArea, "download_messages", fail)
    with pytest.raises(OSError):
        probe.run_file_probe(message, tmp_path)
    assert not list(tmp_path.iterdir())
