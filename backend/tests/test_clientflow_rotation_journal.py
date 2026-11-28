from copy import deepcopy
import os

import pytest

from service1.clientflow_rotation_journal import (
    JOURNAL_NAME, JournalDenied, create_intent, intent_document, read_exact,
)
from test_clientflow_rotation_filesystem import fixture


def test_intent_no_replace_and_exact_common_snapshot_binding(tmp_path):
    plan, snapshots, _ = fixture()
    intent = intent_document(plan, snapshots)
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        result = create_intent(fd, intent)
        assert result == create_intent(fd, intent)
        assert result == read_exact(fd, intent)
        changed = deepcopy(snapshots)
        changed[plan["stable_release_id"]]["bundle_sha256"] = "0"*64
        with pytest.raises(JournalDenied, match="reviewed plan"):
            intent_document(plan, changed)
        altered = {**intent, "snapshots": changed}
        with pytest.raises(JournalDenied, match="differs"):
            create_intent(fd, altered)
        assert result == read_exact(fd, intent)
        assert sorted(os.listdir(fd)) == [JOURNAL_NAME]
    finally:
        os.close(fd)


def test_journal_dangling_symlink_and_oversized_file_fail_closed(tmp_path):
    plan, snapshots, _ = fixture()
    expected = intent_document(plan, snapshots)
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    marker = tmp_path / JOURNAL_NAME
    try:
        marker.symlink_to(tmp_path / "missing")
        with pytest.raises(OSError):
            create_intent(fd, expected)
        assert marker.is_symlink()
        marker.unlink()
        marker.write_bytes(b"x" * (128*1024+1))
        marker.chmod(0o600)
        with pytest.raises(JournalDenied, match="Unsafe journal"):
            create_intent(fd, expected)
    finally:
        os.close(fd)
