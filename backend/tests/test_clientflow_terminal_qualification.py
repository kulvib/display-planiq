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
    assert c.request_exit() is True
    assert c.request_exit() is False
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
        c.request_exit()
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


def test_real_pty_output_precedes_exit():
    import os
    import pty
    import select
    import time

    c = gate.Challenge()
    master, slave = pty.openpty()
    process = subprocess.Popen(["bash", "--noprofile", "--norc"], stdin=slave,
                               stdout=slave, stderr=slave, start_new_session=True)
    os.close(slave)
    try:
        c.accept_ready({"privilege_level": "standard"})
        os.write(master, c.command.encode("ascii"))
        deadline = time.monotonic() + 5
        while not c.exit_requested and time.monotonic() < deadline:
            if select.select([master], [], [], 0.1)[0]:
                c.accept_output(output(os.read(master, 4096)))
                c.request_exit()
        assert c.exit_requested and process.poll() is None
        os.write(master, b"exit 0\n")
        assert process.wait(timeout=5) == 0
        assert c.accept_exit({"exit_code": 0})["response_sha256"] == c.marker_sha256
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        os.close(master)


def test_machine_probe_router_only_accepts_original_connection(monkeypatch):
    import asyncio
    from service1.routers import terminal

    async def verify():
        first = SimpleNamespace(client_id=7)
        other = SimpleNamespace(client_id=7)
        queue = asyncio.Queue(maxsize=1)
        monkeypatch.setattr(terminal, "DOMAIN_CLIENTS", {7: first})
        monkeypatch.setattr(terminal, "QUALIFICATION_PROBES", {"probe": (first, queue)})
        assert terminal._receive_qualification(other, "probe", {"type": "ready"})
        assert queue.empty()
        assert not terminal._receive_qualification(first, "ordinary-browser", {"type": "output"})
        assert terminal._receive_qualification(first, "probe", {"type": "ready"})
        assert terminal._receive_qualification(first, "probe", {"type": "output"})
        assert queue.get_nowait() == {"type": "error"}
        terminal.DOMAIN_CLIENTS[7] = other
        assert terminal._receive_qualification(first, "probe", {"type": "exit"})
        assert queue.empty()

    asyncio.run(verify())


def test_read_only_binding_does_not_inherit_startup_authority(monkeypatch):
    from service1 import clientflow_machine_install as machine
    now = datetime.now(timezone.utc)
    policy = object()
    context = {"client_id": 7, "runtime_commit": "a"*40}
    monkeypatch.setattr(gate, "_bound_context", lambda *a, **k: (context, policy))
    calls = []

    def deny(actual):
        calls.append(actual)
        raise ValueError("No process-local execution receipt")

    monkeypatch.setattr(machine, "require_current_scope", deny)
    assert gate.binding(None, 7, runtime_commit="a"*40, now=now) == context
    assert calls == []
    with pytest.raises(ValueError):
        gate.execution_binding(None, 7, runtime_commit="a"*40, now=now)
    with pytest.raises(ValueError):
        gate.reserve(None, 7, credential_id="c", token_version=1,
                     runtime_commit="a"*40, challenge=gate.Challenge(), now=now)
    with pytest.raises(ValueError):
        gate.record_success(None, "session", context, {}, now=now)
    assert calls == [policy, policy, policy]


def test_observation_only_uses_read_only_binding(monkeypatch):
    now = datetime.now(timezone.utc)
    context = {"client_id": 7, "runtime_commit": "a"*40}
    monkeypatch.setattr(gate, "binding", lambda *a, **k: context)
    monkeypatch.setattr(gate, "attempts", lambda *a: [])
    monkeypatch.setattr(gate, "execution_binding",
                        lambda *a, **k: pytest.fail("read-only verifier invoked execution gate"))
    assert gate.observe(None, 7, runtime_commit="a"*40, now=now) is None
