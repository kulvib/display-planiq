import hashlib
import io
import tarfile

import pytest

from clientflow_runtime import local_control_room_assets as assets


def package(rows):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w", format=tarfile.USTAR_FORMAT) as archive:
        for name, value in rows:
            member = tarfile.TarInfo(name)
            member.size = len(value)
            if value:
                archive.addfile(member, io.BytesIO(value))
            else:
                member.type = tarfile.SYMTYPE
                member.linkname = "/etc/passwd"
                archive.addfile(member)
    return out.getvalue()


def validate(raw):
    return assets.validate_archive(raw, size=len(raw), sha256=hashlib.sha256(raw).hexdigest())


ROWS = [(assets.ENTRY, b"<html>fixture</html>"), ("assets/local-fixture.js", b"fixture"),
        (assets.OBSERVER, b"fixture observer")]


def test_local_archive_round_trip_and_exact_digest():
    raw = package(ROWS)
    assert validate(raw) == dict(ROWS)
    with pytest.raises(ValueError):
        assets.validate_archive(raw, size=len(raw), sha256="0"*64)
    with pytest.raises(ValueError):
        assets.validate_archive(raw, size=len(raw)-1, sha256=hashlib.sha256(raw).hexdigest())


@pytest.mark.parametrize("rows", [ROWS[:1], ROWS[1:], ROWS[:-1], ROWS[::2], ROWS+ROWS[:1],
    ROWS+[("../secret.js", b"x")], ROWS+[("secret.json", b"x")],
    ROWS+[("assets/escape.js", b"")], ROWS+[("/assets/x.js", b"x")]])
def test_local_archive_rejects_malformed_members(rows):
    with pytest.raises(ValueError):
        validate(package(rows))


def test_local_archive_enforces_bounded_size(monkeypatch):
    raw = package(ROWS)
    monkeypatch.setattr(assets, "MAX_ARCHIVE", len(raw)-1)
    with pytest.raises(ValueError):
        validate(raw)
