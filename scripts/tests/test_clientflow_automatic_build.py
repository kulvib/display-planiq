"""Automatic build admission must not acquire release approval authority."""
from pathlib import Path
import hashlib
import json
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
try:
    import clientflow_automatic_build as gate
finally:
    sys.path.remove(str(ROOT / "scripts"))

SHA = "a" * 40
OTHER = "b" * 40
REPO = "kulvib/display-planiq"
RID = "clientflow-1.4.7-seq-1257"


def event():
    return {"action": "completed", "repository": {"full_name": REPO},
            "workflow_run": {"id": 123, "head_repository": {"full_name": REPO},
                             "head_sha": SHA, "head_branch": "main",
                             "path": ".github/workflows/ci.yml", "event": "push",
                             "status": "completed", "conclusion": "success"}}


@pytest.mark.parametrize("key,value", [
    ("head_repository", {"full_name": "other/repo"}), ("head_sha", OTHER),
    ("head_branch", "feature"), ("path", ".github/workflows/other.yml"),
    ("event", "pull_request"), ("status", "in_progress"), ("conclusion", "failure"),
])
def test_untrusted_event_is_denied(key, value):
    data = event()
    gate.require_event(data, REPO, SHA)
    data["workflow_run"][key] = value
    with pytest.raises(ValueError):
        gate.require_event(data, REPO, SHA)


def build_row(sha=SHA, title="Manual build", run_id=1):
    return {"id": run_id, "head_sha": sha, "display_title": title, "head_branch": "main",
            "event": "workflow_dispatch", "path": ".github/workflows/release-build.yml"}


def test_attempt_inventory_is_exact_and_suppresses_retries():
    assert not gate.existing_attempt([{"total_count": 0, "workflow_runs": []}], SHA, RID)
    assert gate.existing_attempt([{"total_count": 1, "workflow_runs": [build_row()]}], SHA, RID)
    previous = build_row(OTHER, f"ClientFlow build {RID}")
    assert gate.existing_attempt([{"total_count": 1, "workflow_runs": [previous]}], SHA, RID)
    assert not gate.existing_attempt([{"total_count": 1, "workflow_runs": [build_row(OTHER)]}], SHA, RID)
    with pytest.raises(ValueError, match="incomplete"):
        gate.existing_attempt([{"total_count": 2, "workflow_runs": [previous]}], SHA, RID)
    with pytest.raises(ValueError, match="duplicate"):
        gate.existing_attempt([{"total_count": 2, "workflow_runs": [previous, previous]}], SHA, RID)


def test_pinned_transport_rejects_changed_lock_and_untrusted_url(tmp_path):
    base = tmp_path / "client/release"
    base.mkdir(parents=True)
    for name in ("runtime-platform-inputs.lock.json", "automatic-build-transport.json"):
        (base / name).write_bytes((ROOT / "client/release" / name).read_bytes())
    url, digest = gate.transport(tmp_path, REPO)
    assert url.startswith(f"https://github.com/{REPO}/releases/download/")
    assert len(digest) == 64
    lock = base / "runtime-platform-inputs.lock.json"
    lock.write_bytes(lock.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="transport_lock_changed"):
        gate.transport(tmp_path, REPO)
    pin = base / "automatic-build-transport.json"
    record = json.loads(pin.read_bytes())
    record["platform_lock_sha256"] = hashlib.sha256(lock.read_bytes()).hexdigest()
    key = "runtime_inputs_url" if record["schema_version"] == 1 else "base_runtime_inputs_url"
    record[key] = "https://example.com/transport.tar"
    pin.write_text(json.dumps(record))
    with pytest.raises(ValueError, match="invalid_transport_binding"):
        gate.transport(tmp_path, REPO)


def test_dispatcher_permissions_and_trusted_checkout():
    source = (ROOT / ".github/workflows/release-build-automatic.yml").read_text()
    workflow = yaml.safe_load(source)
    assert workflow["on"] == {"workflow_run": {"workflows": ["CI"], "types": ["completed"], "branches": ["main"]}}
    assert workflow["permissions"] == {}
    job = workflow["jobs"]["dispatch"]
    assert job["permissions"] == {"contents": "read", "actions": "write"}
    assert "github.event.workflow_run.head_sha == github.sha" in job["if"]
    assert job["steps"][0]["with"] == {"ref": "${{ github.sha }}", "fetch-depth": 1, "persist-credentials": False}
    assert "download-artifact" not in source and "secrets." not in source
    assert workflow["concurrency"]["cancel-in-progress"] is False
    assert gate.WORKFLOW == "release-build.yml"


def test_dispatch_is_blocked_on_stale_main_and_never_approves(tmp_path, monkeypatch):
    payload = tmp_path / "event.json"
    payload.write_text(json.dumps(event()))
    for key, value in {"GITHUB_REPOSITORY": REPO, "GITHUB_SHA": SHA,
                       "GITHUB_EVENT_NAME": "workflow_run", "GITHUB_EVENT_PATH": str(payload)}.items():
        monkeypatch.setenv(key, value)
    calls = []
    def command(*args):
        calls.append(args)
        return SHA if args == ("git", "rev-parse", "HEAD") else ""
    monkeypatch.setattr(gate, "command", command)
    monkeypatch.setattr(gate, "main_head", lambda repository: OTHER)
    assert gate.run() == "STALE_MAIN_NO_DISPATCH"
    assert len(calls) == 2
    monkeypatch.setattr(gate, "main_head", lambda repository: SHA)
    monkeypatch.setattr(gate, "inspect", lambda root: {"source_verified": True,
                        "candidate_identity_advanced": True, "version": "1.4.7", "release_sequence": 1257})
    monkeypatch.setattr(gate, "source_preflight", lambda root: {"release_id": RID})
    monkeypatch.setattr(gate, "verify", lambda *args: None)
    monkeypatch.setattr(gate, "verify_remote_inventory", lambda *args: None)
    monkeypatch.setattr(gate, "transport", lambda *args: ("https://example.invalid", "c" * 64))
    def command_with_inventory(*args):
        if args[:4] == ("gh", "api", "--paginate", "--slurp"):
            calls.append(args)
            return json.dumps([{"total_count": 0, "workflow_runs": []}])
        return command(*args)
    monkeypatch.setattr(gate, "command", command_with_inventory)
    assert gate.run() == "CANONICAL_UNSIGNED_BUILD_DISPATCH_ACCEPTED"
    writes = [call for call in calls if "--method" in call]
    assert len(writes) == 1
    assert writes[0][4] == f"repos/{REPO}/actions/workflows/release-build.yml/dispatches"
    assert f"inputs[automatic_release_id]={RID}" in writes[0]
    assert f"inputs[expected_source_sha]={SHA}" in writes[0]


def test_existing_candidate_attempt_skips_new_build_only_checks(tmp_path, monkeypatch, capsys):
    payload = tmp_path / "event.json"
    payload.write_text(json.dumps(event()))
    for key, value in {"GITHUB_REPOSITORY": REPO, "GITHUB_SHA": SHA,
                       "GITHUB_EVENT_NAME": "workflow_run",
                       "GITHUB_EVENT_PATH": str(payload)}.items():
        monkeypatch.setenv(key, value)
    calls = []

    def command(*args):
        calls.append(args)
        if args == ("git", "rev-parse", "HEAD"):
            return SHA
        if args[:4] == ("gh", "api", "--paginate", "--slurp"):
            return json.dumps([{"total_count": 1, "workflow_runs": [
                build_row(OTHER, f"ClientFlow build {RID}")]}])
        return ""

    monkeypatch.setattr(gate, "command", command)
    monkeypatch.setattr(gate, "main_head", lambda repository: SHA)
    monkeypatch.setattr(gate, "inspect", lambda root: {
        "source_verified": True, "candidate_identity_advanced": True,
        "version": "1.4.7", "release_sequence": 1257})
    monkeypatch.setattr(gate, "source_preflight", lambda root: {"release_id": RID})
    for name in ("verify", "transport", "verify_remote_inventory"):
        monkeypatch.setattr(gate, name, lambda *args: pytest.fail("new build admission on existing attempt"))
    assert gate.run() == "BUILD_ALREADY_ATTEMPTED_NO_DISPATCH"
    assert not any("--method" in call for call in calls)
    assert "CLIENTFLOW_BUILD_STAGE=attempt_inventory" in capsys.readouterr().out


def test_cairo_host_only_lock_change_preserves_verified_transport_members():
    from scripts import build_clientflow_runtime_input_transport as builder
    from scripts import materialize_clientflow_runtime_inputs as materializer
    from scripts.tests.qualification_registry_fixture import historical_1259_source_bytes

    historical = ROOT / "scripts/tests/fixtures/clientflow_1259_runtime_platform_inputs.lock.json"
    current = ROOT / "client/release/runtime-platform-inputs.lock.json"
    assert historical.read_bytes() == historical_1259_source_bytes(
        "client/release/runtime-platform-inputs.lock.json")
    old_lock, old_members = builder._load_lock(historical)
    new_lock, new_members = builder._load_lock(current)
    # The transport TAR contains only these exact declared artifact bytes,
    # never the APT host-requirement document. Do not waive lock validation.
    pin = json.loads((ROOT / "client/release/automatic-build-transport.json").read_bytes())
    if pin["runtime_inputs_sha256"] == "14c5fee3193b8a8c93559643afa5bf96de910ca64233e483628aafee643021fb":
        assert old_members == new_members
        assert materializer._load_lock(historical)[1] == materializer._load_lock(current)[1]
        assert {k: v for k, v in old_lock.items() if k != "host_requirements"} == {
            k: v for k, v in new_lock.items() if k != "host_requirements"}
    assert pin["platform_lock_sha256"] == hashlib.sha256(current.read_bytes()).hexdigest()
