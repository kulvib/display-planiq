"""Real descriptor, inode and interruption checks in isolated test directories."""
import hashlib
import os

import pytest

from scripts import clientflow_historical_storage_retirement as cleanup
from service1.clientflow_rotation_filesystem import RotationStop


@pytest.mark.parametrize("cut", [None, "intent_durable", "old.tar", "alias.tar"])
def test_historical_retirement_resumes_exact_prefix(tmp_path, cut):
    root = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        payload = b"reviewed historical bytes"
        snap = {"bundle_size": len(payload), "bundle_sha256": hashlib.sha256(payload).hexdigest()}
        (tmp_path / "old.tar").write_bytes(payload)
        (tmp_path / "active.tar").write_bytes(payload)
        os.link(tmp_path / "active.tar", tmp_path / "alias.tar")
        owners = {os.geteuid()}
        rows = [(root, "old.tar", snap, owners, None),
                (root, "alias.tar", snap, owners, (root, "active.tar"))]
        record = {"test": "exact historical storage"}
        def interrupt(label):
            if label == cut:
                raise InterruptedError(label)
        if cut is not None:
            with pytest.raises(InterruptedError):
                cleanup._retire_rows(root, rows, record=record, observe=lambda: None,
                                     checkpoint=interrupt)
        done = cleanup._retire_rows(root, rows, record=record, observe=lambda: None)
        assert cleanup._retire_rows(root, rows, record=record, observe=lambda: None) == done
        assert (tmp_path / "active.tar").read_bytes() == payload
        assert not (tmp_path / "alias.tar").exists() and not (tmp_path / "old.tar").exists()
        assert (tmp_path / cleanup.INTENT).is_file() and (tmp_path / cleanup.DONE).is_file()
    finally:
        os.close(root)


@pytest.mark.parametrize("bad", ["digest", "extra_link", "missing", "different_inode", "authority"])
def test_historical_retirement_fails_before_deletion(tmp_path, bad):
    root = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        payload = b"reviewed historical bytes"
        snap = {"bundle_size": len(payload), "bundle_sha256": hashlib.sha256(payload).hexdigest()}
        old = tmp_path / "old.tar"
        old.write_bytes(payload)
        (tmp_path / "active.tar").write_bytes(payload)
        if bad == "different_inode":
            (tmp_path / "alias.tar").write_bytes(payload)
        else:
            os.link(tmp_path / "active.tar", tmp_path / "alias.tar")
        if bad == "digest":
            old.write_bytes(b"bad")
        if bad == "extra_link":
            os.link(old, tmp_path / "unreviewed.tar")
        if bad == "missing":
            (tmp_path / "alias.tar").unlink()
        def observe():
            if bad == "authority":
                raise RotationStop("authority lost")
        rows = [(root, "old.tar", snap, {os.geteuid()}, None),
                (root, "alias.tar", snap, {os.geteuid()}, (root, "active.tar"))]
        with pytest.raises(RotationStop):
            cleanup._retire_rows(root, rows, record={"test": True}, observe=observe)
        assert old.exists()
        assert (tmp_path / "active.tar").read_bytes() == payload
        assert not (tmp_path / cleanup.INTENT).exists()
    finally:
        os.close(root)
