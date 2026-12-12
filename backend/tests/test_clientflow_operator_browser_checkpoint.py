from datetime import datetime, timezone
from types import SimpleNamespace
import pytest

from service1 import clientflow_operator_browser_checkpoint as checkpoint
from service1 import clientflow_qualification_media_overlap as overlap


def bindings():
    base = {key: key for key in overlap.SHARED}
    return {**base, "credential_id": "rd"}, {**base, "credential_id": "ls"}


def test_epoch_rejects_mismatched_installation_and_binds_both_credentials():
    rd, ls = bindings()
    digest = checkpoint.epoch_digest(rd, ls, 1)
    assert len(digest) == 64
    for key in overlap.SHARED:
        with pytest.raises(ValueError):
            checkpoint.epoch_digest(rd, {**ls, key: "different"}, 1)
    assert checkpoint.epoch_digest(rd, {**ls, "credential_id": "new"}, 1) != digest
    assert checkpoint.epoch_digest(rd, ls, 2) != digest
    with pytest.raises(ValueError):
        checkpoint.epoch_digest(rd, ls, True)


@pytest.mark.parametrize("count", [0, 1, 2])
def test_ordinary_rd_requires_one_current_connected_session_and_server_receipt(monkeypatch, count):
    rd, _ = bindings()
    rd["client_id"] = 3
    now = datetime.now(timezone.utc)
    rows = [SimpleNamespace(id=str(i), status="connected") for i in range(count)]
    session = SimpleNamespace(exec=lambda _: SimpleNamespace(all=lambda: rows))
    monkeypatch.setattr(checkpoint, "events", lambda *args: [])
    if count == 2:
        with pytest.raises(ValueError):
            checkpoint.ordinary_rd(session, rd, 7, now=now)
    else:
        assert checkpoint.ordinary_rd(session, rd, 7, now=now) is None
    if count == 1:
        monkeypatch.setattr(checkpoint, "events", lambda *args: [SimpleNamespace(id="receipt")])
        monkeypatch.setattr(checkpoint.rd, "verify",
            lambda *args, **kwargs: {"encrypted_bidirectional_transport_observed": True})
        assert checkpoint.ordinary_rd(session, rd, 7, now=now) == checkpoint.digest(
            ["operator-rd-v1", "0", "receipt"])
        rows[0].status = "authorized"
        assert checkpoint.ordinary_rd(session, rd, 7, now=now) is None
