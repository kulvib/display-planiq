"""Prove actual privileged launcher flags and immutable runtime health boundaries."""
import os
from pathlib import Path
import subprocess
import sys

import pytest

from clientflow_release import transaction as txn

ROOT = Path(__file__).resolve().parents[2]


def test_actual_idle_launcher_never_writes_package_bytecode(tmp_path):
    install = tmp_path / "opt/clientflow"
    release = install / "releases/clientflow-1.4.7-seq-1257"
    runtime = release / "runtime/bin"
    runtime.mkdir(parents=True)
    (runtime / "python").symlink_to(sys.executable)
    package = release / "release/lib/clientflow_release"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "update_controller_entrypoint.py").write_text(
        "import sys\n"
        "def main():\n"
        "    assert sys.flags.isolated and sys.dont_write_bytecode\n"
        "    print('IMMUTABLE_CONTROLLER=PASS')\n"
        "    return 0\n", encoding="utf-8")
    (install / "active").symlink_to(release)
    launcher = (ROOT / "client/libexec/update-controller").read_text(encoding="utf-8")
    # Only relocate the canonical host root. Execute the actual shell code
    # and Python imports, not a string search or a mocked interpreter.
    path = tmp_path / "launcher"
    path.write_text(launcher.replace("/opt/clientflow", str(install)), encoding="utf-8")
    before = sorted(p.relative_to(release) for p in release.rglob("*"))
    result = subprocess.run(["/bin/sh", str(path)], text=True, capture_output=True,
                            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "0"}, timeout=30)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "IMMUTABLE_CONTROLLER=PASS"
    assert sorted(p.relative_to(release) for p in release.rglob("*")) == before


def test_canonical_direct_runtime_units_disable_bytecode_before_python_start():
    count = 0
    for path in (ROOT / "client/systemd").glob("*.service"):
        raw = path.read_text(encoding="utf-8")
        commands = [line for line in raw.splitlines() if line.startswith("Exec")]
        if not any("/opt/clientflow/active/runtime/bin/" in cmd
                   or "/opt/clientflow/active/release/bin/clientflow-release-transaction" in cmd
                   for cmd in commands):
            continue
        count += 1
        assert raw.splitlines().count("Environment=PYTHONDONTWRITEBYTECODE=1") == 1, path.name
        assert not any("-I " in cmd and "-B" not in cmd for cmd in commands), path.name
    assert count >= 20


def test_live_seal_uses_original_receipt_and_rejects_generated_cache(tmp_path):
    layout = txn.Layout(tmp_path)
    rid = "clientflow-1.4.8-seq-1258"
    release = layout.releases / rid
    runtime = release / "runtime"
    runtime.mkdir(parents=True)
    payload = runtime / "module.py"
    payload.write_bytes(b"pass\n")
    payload.chmod(0o444)
    runtime.chmod(0o555)
    manifest = {"release_id": rid, "release_sequence": 1258}
    seal = txn._prepared_runtime_digest(release)
    layout.state_root.mkdir(parents=True)
    record = {"manifest_sha256": txn._manifest_digest(manifest), "prepared_runtime_sha256": seal}
    txn.save_state(layout, {"installed": {rid: record}, "history": []})
    txn._verify_live_runtime_seal(layout, rid, manifest)
    runtime.chmod(0o755)
    cache = runtime / "__pycache__"
    cache.mkdir()
    runtime.chmod(0o555)
    try:
        with pytest.raises(txn.TransactionError, match="not sealed"):
            txn._verify_live_runtime_seal(layout, rid, manifest)
        assert txn.load_state(layout)["installed"][rid]["prepared_runtime_sha256"] == seal
        runtime.chmod(0o755)
        cache.rmdir()
        runtime.chmod(0o555)
        txn._verify_live_runtime_seal(layout, rid, manifest)
        del record["prepared_runtime_sha256"]
        txn.save_state(layout, {"installed": {rid: record}, "history": []})
        with pytest.raises(txn.TransactionError, match="no trusted preparation seal"):
            txn._verify_live_runtime_seal(layout, rid, manifest)
    finally:
        runtime.chmod(0o755)
