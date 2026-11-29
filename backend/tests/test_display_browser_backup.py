from types import SimpleNamespace
import hashlib
import zipfile

import pytest
from fastapi import HTTPException

from service1 import browser_backup as backup
from service1.routers import display_backup as routes


def test_zip_copies_exact_bytes_and_rejects_mismatch(tmp_path):
    path = tmp_path / "source"
    path.write_bytes(b"fixture")
    expected = {"size": 7, "sha256": hashlib.sha256(b"fixture").hexdigest()}
    with zipfile.ZipFile(tmp_path / "archive.zip", "w") as archive:
        assert backup.add_file(archive, "source", path, expected, 7) == expected
        with pytest.raises(RuntimeError, match="FILE_CHANGED"):
            backup.add_file(archive, "wrong", path, {**expected, "sha256": "0"*64}, 7)
        with pytest.raises(RuntimeError, match="SIZE_LIMIT"):
            backup.add_file(archive, "limited", path, expected, 6)


def test_one_time_ticket_origin_and_expiry(monkeypatch):
    secret = "a"*43
    grant = {"digest": hashlib.sha256(secret.encode()).hexdigest(), "origin": "https://display.example",
             "expires": 100, "user_id": 1}
    monkeypatch.setattr(routes, "pending", grant)
    monkeypatch.setattr(routes, "busy", False)
    monkeypatch.setattr(routes, "latest", None)
    monkeypatch.setattr(routes, "monotonic", lambda: 10)
    with pytest.raises(HTTPException):
        routes.claim(secret, "https://other.example")
    assert routes.claim(secret, grant["origin"]) == grant
    with pytest.raises(HTTPException):
        routes.claim(secret, grant["origin"])
    routes.finish(grant, "failed")
    monkeypatch.setattr(routes, "pending", {**grant, "expires": 9})
    with pytest.raises(HTTPException):
        routes.claim(secret, grant["origin"])
    assert routes.pending is None
    assert routes.latest["state"] == "expired"


def test_impersonation_and_non_superadmin_denied():
    user = SimpleNamespace(id=1, is_superadmin=True)
    request = SimpleNamespace(state=SimpleNamespace(real_actor=user, impersonation_active=True))
    with pytest.raises(HTTPException):
        routes.actor(request, user)
    request.state.impersonation_active = False
    user.is_superadmin = False
    with pytest.raises(HTTPException):
        routes.actor(request, user)


def test_invalid_snapshot_stops_before_subprocess(tmp_path, monkeypatch):
    monkeypatch.setattr(backup.subprocess, "run", lambda *a, **k: pytest.fail("Must not run"))
    with pytest.raises(RuntimeError, match="SNAPSHOT_ID"):
        backup.dump_database(tmp_path / "dump", "invalid")


def test_origin_must_match_configured_frontend(monkeypatch):
    monkeypatch.setenv("FRONTEND_URL", "https://display.example")
    assert routes.origin(SimpleNamespace(headers={"origin": "https://display.example"})) == "https://display.example"
    for value in ("", "null", "https://other.example"):
        with pytest.raises(HTTPException):
            routes.origin(SimpleNamespace(headers={"origin": value}))


def test_backup_rejects_pending_rotation_journal(tmp_path, monkeypatch):
    monkeypatch.setattr(backup, "MOUNT", tmp_path)
    backup.require_no_rotation_journal()
    journal = tmp_path / ".clientflow-rotation-pending.json"
    journal.symlink_to(tmp_path / "missing")
    with pytest.raises(RuntimeError, match="ROTATION_JOURNAL_PENDING"):
        backup.require_no_rotation_journal()
    journal.unlink()
    journal.write_text("{}")
    with pytest.raises(RuntimeError, match="ROTATION_JOURNAL_PENDING"):
        backup.require_no_rotation_journal()


def test_qualification_window_must_be_closed(monkeypatch):
    monkeypatch.setenv("CLIENTFLOW_QUALIFICATION_ENABLED", "1")
    with pytest.raises(RuntimeError, match="QUALIFICATION_WINDOW_OPEN"):
        backup.require_closed_qualification_window()
    monkeypatch.setenv("CLIENTFLOW_QUALIFICATION_ENABLED", "0")
    backup.require_closed_qualification_window()
