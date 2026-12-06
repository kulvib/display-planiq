"""Machine file proof boundaries and real cross-runtime FileArea bytes."""
import asyncio
import base64
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
from types import SimpleNamespace
import uuid

import pytest

from service1 import clientflow_file_qualification as gate
from service1 import remote_desktop_v2
from service1.routers import remote_desktop_v2 as router
from fastapi import HTTPException

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "client/runtime"))
from clientflow_runtime import remote_desktop_file_probe as agent  # noqa: E402


@pytest.fixture
def round_trip(tmp_path):
    challenge = gate.Challenge()
    sid = str(uuid.uuid4())
    response = agent.run_file_probe(challenge.request(sid), tmp_path)
    return challenge, sid, response


def test_server_verifies_actual_agent_disk_readback(round_trip):
    challenge, sid, response = round_trip
    proof = challenge.verify(response, sid)
    assert proof == {"challenge_sha256": challenge.sha256,
        "download_sha256": challenge.sha256, "size_bytes": 64,
        "private_cleanup_reported": True}


@pytest.mark.parametrize("case", ["missing", "extra", "wrong_session", "wrong_transfer",
                                   "wrong_bytes", "wrong_digest", "wrong_offset",
                                   "false_cleanup", "wrong_size", "path"])
def test_malformed_agent_response_is_not_a_proof(round_trip, case):
    challenge, sid, response = round_trip
    response = deepcopy(response)
    if case == "missing":
        response["frames"].pop()
    elif case == "extra":
        response["frames"].append({})
    elif case == "wrong_session":
        response["session_id"] = str(uuid.uuid4())
    elif case == "wrong_transfer":
        response["frames"][1]["transfer_id"] = uuid.uuid4().hex
    elif case == "wrong_bytes":
        response["frames"][1]["data"] = base64.b64encode(bytes(x ^ 1 for x in challenge.raw)).decode("ascii")
    elif case == "wrong_digest":
        response["frames"][2]["sha256"] = "0"*64
    elif case == "wrong_offset":
        response["frames"][1]["offset"] = False
    elif case == "false_cleanup":
        response["cleanup"] = False
    elif case == "wrong_size":
        response["frames"][0]["size_bytes"] = 65
    else:
        response["frames"][0]["path"] = "/home/clientflow-kiosk"
    with pytest.raises(ValueError):
        challenge.verify(response, sid)


def test_old_agent_capability_absence_does_not_create_attempt():
    session = SimpleNamespace(exec=lambda *a: SimpleNamespace(
        one_or_none=lambda: SimpleNamespace(status_payload={})))
    assert gate.binding(session, 27, runtime_commit="a"*40, now=datetime.now(timezone.utc)) is None


def test_machine_file_reply_is_fenced_to_original_authenticated_connection(monkeypatch, round_trip):
    _, sid, response = round_trip
    original = SimpleNamespace(client_id=27)
    replacement = SimpleNamespace(client_id=27)
    other = SimpleNamespace(client_id=28)
    queue = asyncio.Queue(maxsize=2)
    monkeypatch.setattr(router, "FILE_AGENTS", {27: original, 28: other})
    monkeypatch.setattr(router, "FILE_QUALIFICATION_PROBES", {sid: (original, queue)})
    assert gate.REQUEST not in router.BROWSER_MESSAGE_TYPES
    assert router._receive_file_qualification(other, response)
    assert router._receive_file_qualification(replacement, response)
    assert queue.empty()
    assert router._receive_file_qualification(original, response)
    assert queue.get_nowait() is response
    router.FILE_AGENTS[27] = replacement
    assert router._receive_file_qualification(original, response)
    assert queue.empty()


def test_machine_file_events_cannot_be_submitted_through_agent_api():
    machine = SimpleNamespace(client_id=27, requested_by_user_id=None, user_agent=gate.REASON)
    ordinary = SimpleNamespace(client_id=27, requested_by_user_id=7, user_agent="browser")
    for row, kind in ((ordinary, gate.START), (ordinary, gate.PROOF),
                      (machine, "error"), (machine, gate.PROOF)):
        session = SimpleNamespace(get=lambda *a: row)
        with pytest.raises(HTTPException) as exc:
            remote_desktop_v2.record_remote_desktop_event(session, client_id=27,
                session_id=str(uuid.uuid4()), event_type=kind, details={})
        assert exc.value.status_code == 403


def test_retry_limit_cooldown_and_no_retry_after_success(monkeypatch):
    now = datetime.now(timezone.utc)
    context = {}
    rows = []
    journal = {}
    monkeypatch.setattr(gate, "attempts", lambda *a: iter(rows))
    monkeypatch.setattr(gate, "events", lambda s, sid, kind: journal.get(sid, []))
    assert gate.may_attempt(None, context, now=now)
    row = SimpleNamespace(id="first", expires_at=now)
    rows.append((row, None))
    assert not gate.may_attempt(None, context, now=now)
    after = now+timedelta(seconds=gate.RETRY_COOLDOWN_SECONDS)
    assert gate.may_attempt(None, context, now=after)
    journal[row.id] = [object()]
    assert not gate.may_attempt(None, context, now=after)
    journal.clear()
    rows[:] = [(SimpleNamespace(id=str(n), expires_at=now), None) for n in range(gate.MAX_ATTEMPTS)]
    assert not gate.may_attempt(None, context, now=after)


def test_read_only_proof_rejects_mismatched_context_and_actor(round_trip):
    challenge, sid, response = round_trip
    now = datetime.now(timezone.utc)
    context = {"client_id":27, "deployment_id":str(uuid.uuid4()), "boot_id":str(uuid.uuid4()),
               "runtime_commit":"a"*40, "credential_id":str(uuid.uuid4())}
    row = SimpleNamespace(id=sid, client_id=27, requested_by_user_id=None,
        user_agent=gate.REASON, status="disconnected", close_reason=gate.REASON,
        created_at=now-timedelta(seconds=2), disconnected_at=now,
        expires_at=now+timedelta(seconds=10))
    start = SimpleNamespace(actor_user_id=None, credential_id=None, created_at=row.created_at,
        details={"binding":context, "challenge_sha256":challenge.sha256})
    proof = SimpleNamespace(actor_user_id=None, credential_id=None, created_at=now,
        details={"binding":context, **challenge.verify(response,sid)})
    observed = gate.verify_proof(row,start,proof,context,now=now)
    assert observed["private_file_area_round_trip_verified"] is True
    assert observed["browser_ui_verified"] is observed["kiosk_home_path_verified"] is False
    with pytest.raises(ValueError):
        gate.verify_proof(row,start,proof,{**context,"runtime_commit":"b"*40},now=now)
    proof.credential_id = context["credential_id"]
    with pytest.raises(ValueError):
        gate.verify_proof(row,start,proof,context,now=now)
