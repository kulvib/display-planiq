"""Exercise the actual bounded child-pipe readiness contract without GTK."""
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "client/runtime"))
from clientflow_runtime import remote_desktop_capture as capture  # noqa: E402


def child(source):
    return subprocess.Popen([sys.executable, "-c", source],
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)


def test_running_child_requires_exact_readiness():
    process = child("import time; print('CLIENTFLOW_SHOUT_MAPPED_V1', flush=True); time.sleep(10)")
    try:
        capture._await_shout_ready(process, timeout=2)
        assert process.poll() is None
    finally:
        capture._stop_shout(process)
        process.stdout.close()
    assert process.poll() is not None


@pytest.mark.parametrize("source", [
    "pass",
    "import time; time.sleep(10)",
    "import time; print('not ready', flush=True); time.sleep(10)",
    "import time; print('CLIENTFLOW_SHOUT_MAPPED_V1 extra', flush=True); time.sleep(10)",
    "import time; print('CLIENTFLOW_SHOUT_MAPPED', end='', flush=True); time.sleep(10)",
])
def test_exit_silence_and_invalid_receipt_are_not_success(source):
    process = child(source)
    try:
        with pytest.raises(RuntimeError):
            capture._await_shout_ready(process, timeout=0.5)
    finally:
        capture._stop_shout(process)
        process.stdout.close()
    assert process.poll() is not None


def test_broker_cleans_up_child_on_failed_readiness(monkeypatch):
    process = child("import time; print('wrong', flush=True); time.sleep(10)")
    broker = capture._ShoutClient()
    monkeypatch.setattr(capture, "_trusted_executable", lambda *a, **k: sys.executable)
    monkeypatch.setattr(capture, "_trusted_worker", lambda *a, **k: "unused")
    monkeypatch.setattr(capture.subprocess, "Popen", lambda *a, **k: process)
    try:
        with pytest.raises(RuntimeError):
            broker.show(environment={}, text="Test", duration=3)
        assert broker.process is None
        assert process.poll() is not None
        assert process.stdout.closed
    finally:
        capture._stop_shout(process)
        process.stdout.close()
