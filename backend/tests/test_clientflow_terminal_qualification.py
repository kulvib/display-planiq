"""Real PTY challenge parsing and server-owned proof boundaries."""
import base64
import subprocess
from types import SimpleNamespace
from datetime import datetime, timedelta, timezone

import pytest

from service1 import clientflow_terminal_qualification as gate


def output(data):
    return {"encoding": "base64", "data": base64.b64encode(data).decode("ascii")}


def test_fixed_shell_challenge_is_not_echo_and_actual_shell_answers():
    c = gate.Challenge()
    assert c.marker not in c.command.encode()
    c.accept_ready({"privilege_level": "standard"})
    # No mocked response: execute the exact fixed nonprivileged input with bash.
    actual = subprocess.run(["bash", "--noprofile", "--norc"], input=c.command.encode(),
                            capture_output=True, check=True, timeout=5).stdout
    c.accept_output(output(c.command.encode() + b"\n"))
    c.accept_output(output(actual[:10]))
    c.accept_output(output(actual[10:]))
    assert c.accept_exit({"exit_code": 0}) == {"response_sha256": c.marker_sha256, "exit_code": 0}


@pytest.mark.parametrize("case", ["echo", "prefix", "duplicate", "wrong", "before_ready", "no_exit"])
def test_echo_or_incomplete_or_wrong_output_is_not_a_proof(case):
    c = gate.Challenge()
    if case == "before_ready":
        c.accept_output(output(b"\n" + c.marker + b"\n"))
    c.accept_ready({"privilege_level": "standard"})
    data = {"echo": c.command.encode(), "prefix": b"\n" + c.marker + b"x\n",
            "duplicate": b"\n" + c.marker + b"\n" + c.marker + b"\n",
            "wrong": b"\nCFQ:wrong\n", "before_ready": b"", "no_exit": b"\n" + c.marker + b"\n"}[case]
    c.accept_output(output(data))
    with pytest.raises(ValueError):
        c.accept_exit({"exit_code": 1 if case == "no_exit" else 0})


def test_denies_root_invalid_encoding_and_excessive_output():
    c = gate.Challenge()
    with pytest.raises(ValueError):
        c.accept_ready({"privilege_level": "root"})
    c.accept_ready({"privilege_level": "standard"})
    with pytest.raises(ValueError):
        c.accept_output({"encoding": "base64", "data": "!"})
    with pytest.raises(ValueError):
        c.accept_output(output(b"x" * (gate.MAX_OUTPUT+1)))


def test_lifecycle_requires_server_start_and_same_authenticated_credential(monkeypatch):
    now = datetime.now(timezone.utc)
    binding = {"client_id": 7, "credential_id": "terminal-credential"}
    result = {"response_sha256": "a"*64, "exit_code": 0}
    row = SimpleNamespace(id="session", client_id=7, reason=gate.REASON,
        requested_by_user_id=None, privilege_level="standard", status="disconnected",
        exit_code=0, created_at=now-timedelta(seconds=10), expires_at=now+timedelta(seconds=30),
        connected_at=now-timedelta(seconds=8), disconnected_at=now-timedelta(seconds=1))
    start = SimpleNamespace(actor_user_id=None, credential_id=None,
        created_at=now-timedelta(seconds=9), details={"binding": binding,
            "challenge_sha256": result["response_sha256"]})
    started = SimpleNamespace(actor_user_id=None, credential_id=binding["credential_id"],
        created_at=now-timedelta(seconds=8), details={})
    exited = SimpleNamespace(actor_user_id=None, credential_id=binding["credential_id"],
        created_at=now-timedelta(seconds=1), details={"exit_code": 0})
    monkeypatch.setattr(gate, "events", lambda s, sid, kind: [started] if kind == "pty_started" else [exited])
    gate.verify_event_chain(None, row, start, binding, result, now=now)
    exited.credential_id = "other"
    with pytest.raises(ValueError):
        gate.verify_event_chain(None, row, start, binding, result, now=now)
    exited.credential_id = binding["credential_id"]
    start.credential_id = "agent"
    with pytest.raises(ValueError):
        gate.verify_event_chain(None, row, start, binding, result, now=now)
