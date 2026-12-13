import hashlib
import json
from pathlib import Path
import sys

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import clientflow_build_transport as gate

REPO = "kulvib/display-planiq"
COMMIT = "a"*40
BASE_URL = f"https://github.com/{REPO}/releases/download/runtime-inputs-1-{COMMIT}-transport/clientflow-runtime-inputs-python-3.13.14-amd64-1-{COMMIT}.tar"
BASE_SHA = "b"*64
RESULT = b"reviewed transport"
RESULT_SHA = hashlib.sha256(RESULT).hexdigest()
FILENAME = "google-chrome-stable_159.0.8154.58-1_amd64.deb"


def fixture(tmp_path):
    lock = tmp_path / "lock.json"
    pin = tmp_path / "binding.json"
    lock.write_text(json.dumps({"schema_version": 1, "architecture": "amd64",
        "platform_artifacts": [{"file": FILENAME, "version": "159.0.8154.58-1",
            "package": "google-chrome-stable", "architecture": "amd64",
            "size": 123, "sha256": "c"*64}]}))
    pin.write_text(json.dumps({"schema_version": 1, "platform_lock_sha256": hashlib.sha256(lock.read_bytes()).hexdigest(),
        "runtime_inputs_url": BASE_URL, "runtime_inputs_sha256": BASE_SHA, "verified_build_run_id": 123}))
    base = gate.read_binding(lock, pin, REPO)
    recipe = gate.candidate_binding(lock, base, len(RESULT), RESULT_SHA, COMMIT, 456)
    pin.write_text(json.dumps(recipe))
    return lock, pin, recipe


def test_recipe_uses_exact_base_and_reconstructs_reviewed_bytes(tmp_path, monkeypatch):
    lock, pin, _ = fixture(tmp_path)
    parsed = gate.read_binding(lock, pin, REPO)
    assert parsed["mode"] == "reconstruct"
    assert (parsed["request_url"], parsed["result_sha256"]) == (BASE_URL, RESULT_SHA)
    calls = []

    def fetch(url, digest, target):
        assert (url, digest) == (BASE_URL, BASE_SHA)
        target.write_bytes(b"base")
        calls.append("base")

    def build(*, base_archive, lock_path, platform_urls, output):
        assert base_archive.read_bytes() == b"base"
        assert lock_path == lock
        assert platform_urls == {FILENAME: "https://dl.google.com/linux/chrome/deb/pool/main/g/google-chrome-stable/" + FILENAME}
        output.write_bytes(RESULT)
        calls.append("build")
        return len(RESULT), RESULT_SHA

    monkeypatch.setattr(gate, "fetch", fetch)
    monkeypatch.setattr(gate, "prepare_transport", build)
    out = tmp_path / "output.tar"
    for url, digest in [(BASE_URL, BASE_SHA), ("https://example.test/base.tar", RESULT_SHA)]:
        with pytest.raises(ValueError, match="request_differs"):
            gate.materialize_transport(lock, pin, REPO, url, digest, out)
    assert calls == []
    assert gate.materialize_transport(lock, pin, REPO, BASE_URL, RESULT_SHA, out) == (len(RESULT), RESULT_SHA)
    assert calls == ["base", "build"]
    assert out.read_bytes() == RESULT

    def wrong(**kwargs):
        kwargs["output"].write_bytes(b"wrong")
        return 5, "d"*64

    out.unlink()
    monkeypatch.setattr(gate, "prepare_transport", wrong)
    with pytest.raises(ValueError, match="differs_from_reviewed"):
        gate.materialize_transport(lock, pin, REPO, BASE_URL, RESULT_SHA, out)
    assert not out.exists()


def test_recipe_rejects_unreviewed_or_inconsistent_source(tmp_path):
    lock, pin, recipe = fixture(tmp_path)
    for changed in [
        {"platform_lock_sha256": "0"*64}, {"review_observation_run_id": True},
        {"runtime_inputs_size": 0}, {"base_runtime_inputs_sha256": "bad"},
        {"base_runtime_inputs_url": BASE_URL.replace("runtime-inputs-1-", "runtime-inputs-2-")},
        {"base_runtime_inputs_url": BASE_URL.replace("github.com", "example.test")},
        {"review_source_commit": "not-a-commit"}, {"release_authorized": True},
    ]:
        pin.write_text(json.dumps({**recipe, **changed}))
        with pytest.raises(ValueError):
            gate.read_binding(lock, pin, REPO)
    pin.write_text(json.dumps(recipe))
    lock.write_bytes(lock.read_bytes()+b"\n")
    with pytest.raises(ValueError, match="transport_lock_changed"):
        gate.read_binding(lock, pin, REPO)


def test_legacy_direct_transport_preserves_existing_exact_fetch(tmp_path, monkeypatch):
    lock, pin, _ = fixture(tmp_path)
    pin.write_text(json.dumps({"schema_version": 1, "platform_lock_sha256": hashlib.sha256(lock.read_bytes()).hexdigest(),
        "runtime_inputs_url": BASE_URL, "runtime_inputs_sha256": BASE_SHA, "verified_build_run_id": 123}))
    assert gate.read_binding(lock, pin, REPO)["mode"] == "direct"
    calls = []
    monkeypatch.setattr(gate, "fetch", lambda url, digest, output: calls.append((url, digest, output)) or (10, digest))
    out = tmp_path / "direct.tar"
    assert gate.materialize_transport(lock, pin, REPO, BASE_URL, BASE_SHA, out) == (10, BASE_SHA)
    assert calls == [(BASE_URL, BASE_SHA, out)]
