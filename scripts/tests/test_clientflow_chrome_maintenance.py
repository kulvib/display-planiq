import gzip
import hashlib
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
    good = f"[GNUPG:] GOODSIG {'A'*16} Google signing key\n"
    valid = f"[GNUPG:] VALIDSIG {'A'*40} 2026-12-13 1797145200 0 4 0 1 8 01 {chrome.FINGERPRINT}\n"
    line = good + valid
    chrome.validate_signature_status(line.encode())
    chrome.validate_signature_status(("[GNUPG:] KEYEXPIRED 123\n" + line).encode())
    for bad in [line.replace(chrome.FINGERPRINT, "B"*40), line.replace(" 8 01 ", " 2 01 "),
                line+"[GNUPG:] EXPKEYSIG bad\n", line+line, good, valid,
                line.replace("A"*16+" Google", "B"*16+" Google"),
                line+"[GNUPG:] REVKEYSIG bad\n", line+"[GNUPG:] SIGEXPIRED\n",
                line+"[GNUPG:] ERROR verify 1\n"]:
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


def test_daily_observation_does_not_change_reviewed_lock_or_grant_authority(monkeypatch, tmp_path):
    raw = metadata()
    current = chrome.package_entry(chrome.records(raw)[0])
    lock = tmp_path / "lock.json"
    import json
    lock.write_text(json.dumps({"schema_version": 1, "architecture": "amd64",
                                "platform_artifacts": [current]}))
    original = lock.read_bytes()
    monkeypatch.setattr(chrome, "LOCK", lock)
    monkeypatch.setattr(chrome, "signed_release", lambda work: b"verified-release-fixture")
    digest = hashlib.sha256(raw).hexdigest()
    monkeypatch.setattr(chrome, "release_index", lambda payload, now: ("main/binary-amd64/Packages", len(raw), digest))
    monkeypatch.setattr(chrome, "read_url", lambda url, maximum: raw)

    def unexpected_download(*args, **kwargs):
        pytest.fail("Matching lock must not fetch a package or transport")

    monkeypatch.setattr(chrome, "_fetch_exact", unexpected_download)
    monkeypatch.setattr(chrome, "fetch", unexpected_download)
    output = tmp_path / "report"
    result = chrome.observe(output, source_commit="a"*40, build_candidate_transport=True)
    assert result["state"] == "CURRENT_LOCK_MATCHES_SIGNED_STABLE"
    assert result["source_commit"] == "a"*40
    assert result["lock_sha256"] == hashlib.sha256(original).hexdigest()
    assert all(result[field] is False for field in
               ("release_authorized", "deployment_authorized", "physical_qualification"))
    assert lock.read_bytes() == original
    assert sorted(p.name for p in output.iterdir()) == ["chrome-maintenance.json"]
    assert json.loads((output / "chrome-maintenance.json").read_text()) == result


def test_candidate_observation_verifies_bytes_before_proposing_lock(monkeypatch, tmp_path):
    import json
    current = chrome.package_entry(chrome.records(metadata())[0])
    raw = metadata("153.0.1.1-1")
    candidate = chrome.package_entry(chrome.records(raw)[0])
    lock = tmp_path / "lock.json"
    lock.write_text(json.dumps({"schema_version": 1, "architecture": "amd64",
                                "platform_artifacts": [current]}))
    original = lock.read_bytes()
    monkeypatch.setattr(chrome, "LOCK", lock)
    monkeypatch.setattr(chrome, "signed_release", lambda work: b"verified-release-fixture")
    monkeypatch.setattr(chrome, "release_index", lambda payload, now:
                        ("main/binary-amd64/Packages", len(raw), hashlib.sha256(raw).hexdigest()))
    monkeypatch.setattr(chrome, "read_url", lambda url, maximum: raw)
    calls = []

    def download(url, target, *, expected_size, expected_sha256):
        assert url == chrome.BASE + "pool/main/g/" + chrome.PACKAGE + "/" + candidate["file"]
        assert target.name == candidate["file"]
        assert (expected_size, expected_sha256) == (candidate["size"], candidate["sha256"])
        calls.append("download")

    def verify_deb(path, row):
        assert row == candidate
        assert path.name == candidate["file"]
        calls.append("verify")

    monkeypatch.setattr(chrome, "_fetch_exact", download)
    monkeypatch.setattr(chrome, "verify_deb", verify_deb)
    result = chrome.observe(tmp_path / "candidate", source_commit="a"*40)
    assert calls == ["download", "verify"]
    assert result["state"] == "VERIFIED_CANDIDATE_REQUIRES_REVIEW"
    assert result["candidate"] == candidate
    assert result["deployment_authorized"] is False
    assert result["release_authorized"] is False
    assert json.loads((tmp_path / "candidate/candidate-platform-lock.json").read_text())["platform_artifacts"] == [candidate]
    assert lock.read_bytes() == original

    def reject(path, row):
        raise ValueError("Invalid package")

    monkeypatch.setattr(chrome, "verify_deb", reject)
    failed = tmp_path / "failed"
    with pytest.raises(ValueError, match="Invalid package"):
        chrome.observe(failed, source_commit="a"*40)
    assert not list(failed.iterdir())
    assert lock.read_bytes() == original



def test_candidate_transport_is_bound_to_exact_reviewed_base_and_new_lock(monkeypatch, tmp_path):
    import json
    current = chrome.package_entry(chrome.records(metadata())[0])
    raw = metadata("153.0.1.1-1")
    candidate = chrome.package_entry(chrome.records(raw)[0])
    lock = tmp_path / "lock.json"
    lock.write_text(json.dumps({"schema_version": 1, "architecture": "amd64",
                                "platform_artifacts": [current]}))
    digest = hashlib.sha256(lock.read_bytes()).hexdigest()
    transport = tmp_path / "transport.json"
    transport.write_text(json.dumps({"schema_version": 1, "platform_lock_sha256": digest,
                                     "runtime_inputs_url": "https://github.com/kulvib/display-planiq/releases/download/runtime-inputs-1-" + "a"*40 + "-transport/clientflow-runtime-inputs-python-3.13.14-amd64-1-" + "a"*40 + ".tar",
                                     "runtime_inputs_sha256": "b"*64, "verified_build_run_id": 1}))
    monkeypatch.setattr(chrome, "LOCK", lock)
    monkeypatch.setattr(chrome, "TRANSPORT", transport)
    monkeypatch.setattr(chrome, "signed_release", lambda work: b"verified-release-fixture")
    monkeypatch.setattr(chrome, "release_index", lambda payload, now:
                        ("main/binary-amd64/Packages", len(raw), hashlib.sha256(raw).hexdigest()))
    monkeypatch.setattr(chrome, "read_url", lambda url, maximum: raw)
    monkeypatch.setattr(chrome, "_fetch_exact", lambda *args, **kwargs: None)
    monkeypatch.setattr(chrome, "verify_deb", lambda *args: None)
    calls = []

    def fetch(url, sha, output):
        assert (url, sha) == (json.loads(transport.read_bytes())["runtime_inputs_url"], "b"*64)
        output.write_bytes(b"fixture")
        calls.append("base")

    def build(*, base_archive, lock_path, platform_urls, output):
        assert base_archive.read_bytes() == b"fixture"
        assert json.loads(lock_path.read_text())["platform_artifacts"] == [candidate]
        assert platform_urls == {candidate["file"]: chrome.BASE + "pool/main/g/" +
                                 chrome.PACKAGE + "/" + candidate["file"]}
        output.write_bytes(b"candidate")
        calls.append("build")
        return 9, hashlib.sha256(b"candidate").hexdigest()

    monkeypatch.setattr(chrome, "fetch", fetch)
    monkeypatch.setattr(chrome, "prepare_transport", build)
    out = tmp_path / "review"
    report = chrome.observe(out, source_commit="a"*40, build_candidate_transport=True, observation_run_id=123)
    assert calls == ["base", "build"]
    assert report["candidate_transport"]["lock_sha256"] == hashlib.sha256(
        (out / "candidate-platform-lock.json").read_bytes()).hexdigest()
    assert report["candidate_transport"]["sha256"] == hashlib.sha256(
        (out / "candidate-runtime-inputs.tar").read_bytes()).hexdigest()
    assert report["release_authorized"] is False
    recipe_path = out / "candidate-automatic-build-transport.json"
    recipe = json.loads(recipe_path.read_bytes())
    assert recipe["review_observation_run_id"] == 123
    assert recipe["review_source_commit"] == "a"*40
    assert recipe["runtime_inputs_sha256"] == report["candidate_transport"]["sha256"]
    assert report["candidate_transport"]["review_binding_sha256"] == hashlib.sha256(recipe_path.read_bytes()).hexdigest()
    assert hashlib.sha256(lock.read_bytes()).hexdigest() == digest
    transport.write_text(json.dumps({"schema_version": 1, "platform_lock_sha256": "0"*64}))
    with pytest.raises(ValueError, match="transport_lock_changed"):
        chrome.observe(tmp_path / "rejected", source_commit="a"*40, build_candidate_transport=True)
    assert calls == ["base", "build"]
