import gzip
import hashlib
import importlib.util
from datetime import datetime, timezone
from pathlib import Path
import sys

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import clientflow_chrome_maintenance as chrome


def metadata(version="152.0.7977.82-1", digest="a"*64, size=123):
    filename = f"google-chrome-stable_{version}_amd64.deb"
    return (f"Package: google-chrome-stable\nVersion: {version}\nArchitecture: amd64\n"
            f"Filename: pool/main/g/google-chrome-stable/{filename}\n"
            f"Size: {size}\nSHA256: {digest}\n").encode()


def test_candidate_numeric_version_and_exact_repack_rejection():
    current = chrome.package_entry(chrome.records(metadata())[0])
    assert chrome.select_candidate(metadata(), current) is None
    assert chrome.select_candidate(metadata("152.0.7977.100-1"), current)["version"] == "152.0.7977.100-1"
    for raw in [metadata("151.0.1.1-1"), metadata(digest="b"*64), metadata(size=124),
                metadata()+b"\n"+metadata(), metadata().replace(b"amd64", b"arm64"),
                metadata().replace(b"pool/main/", b"../"), metadata()+b"Version: 153.0.1.1-1\n",
                metadata(size=chrome.MAX_PACKAGE+1), b"Package: google-chrome-beta\n"]:
        with pytest.raises(ValueError):
            chrome.select_candidate(raw, current)


def test_signed_index_and_freshness():
    raw = metadata()
    packed = gzip.compress(raw)
    digest = hashlib.sha256(packed).hexdigest()
    now = datetime(2026, 12, 13, 8, 0, tzinfo=timezone.utc)
    release = (f"Suite: stable\nCodename: stable\nDate: Sun, 13 Dec 2026 07:00:00 +0000\n"
               f"Architectures: amd64\nComponents: main\nSHA256:\n {digest} {len(packed)} main/binary-amd64/Packages.gz\n").encode()
    name, size, sha = chrome.release_index(release, now)
    assert chrome.checked_index(packed, name, size, sha) == raw
    for bad in [packed+b"x", packed[:-1]]:
        with pytest.raises(ValueError):
            chrome.checked_index(bad, name, size, sha)
    for bad in [release.replace(b"Suite: stable", b"Suite: beta"),
                release.replace(b"13 Dec", b"13 Oct"),
                release+b"Valid-Until: Sun, 13 Dec 2026 07:59:00 +0000\n",
                release.replace(b"amd64", b"arm64")]:
        with pytest.raises(ValueError):
            chrome.release_index(bad, now)


def test_signature_primary_and_hash_policy():
    line = f"[GNUPG:] VALIDSIG {'A'*40} 2026-12-13 1797145200 0 4 0 1 8 01 {chrome.FINGERPRINT}\n"
    chrome.validate_signature_status(line.encode())
    for bad in [line.replace(chrome.FINGERPRINT, "B"*40), line.replace(" 8 01 ", " 2 01 "),
                line+"[GNUPG:] EXPKEYSIG bad\n", line+line, "[GNUPG:] GOODSIG x\n"]:
        with pytest.raises(ValueError):
            chrome.validate_signature_status(bad.encode())


def test_candidate_changes_only_chrome_entry_and_never_mutates_lock():
    current = chrome.package_entry(chrome.records(metadata())[0])
    next_row = chrome.package_entry(chrome.records(metadata("153.0.1.1-1"))[0])
    original = {"schema_version":1, "architecture":"amd64", "platform_artifacts":[current],
                "artifacts":[{"file":"runtime.tar"}], "host_requirements":{"x":1}}
    old, candidate = chrome.candidate_lock(original, next_row)
    assert old == current and original["platform_artifacts"] == [current]
    assert candidate == {**original, "platform_artifacts":[next_row]}
    with pytest.raises(ValueError):
        chrome.candidate_lock({**original, "platform_artifacts":[current,current]}, next_row)


def test_deb_identity_mismatch(monkeypatch, tmp_path):
    current = chrome.package_entry(chrome.records(metadata())[0])
    monkeypatch.setattr(chrome, "run", lambda args: b"google-chrome-beta\n")
    with pytest.raises(ValueError):
        chrome.verify_deb(tmp_path / current["file"], current)
