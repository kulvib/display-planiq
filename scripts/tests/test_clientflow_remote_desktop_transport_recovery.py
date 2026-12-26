"""Disconnect must never be misreported as a PipeWire capture failure."""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

from websockets.exceptions import ConnectionClosedError

from clientflow_runtime.remote_desktop_agent import RemoteDesktopAgent


def _fixture():
    agent = RemoteDesktopAgent.__new__(RemoteDesktopAgent)
    class Logger:
        def __init__(self):
            self.events = []
        def info(self, msg, **kw):
            self.events.append(msg)
        def warning(self, msg, **kw):
            self.events.append(msg)
        def exception(self, msg, **kw):
            self.events.append(msg)
    agent.logger = Logger()
    agent.stream_tasks = {'s1': object()}
    agent.stream_options = {'s1': {'fps': 10}}
    agent._event = AsyncMock()
    agent._stop_capture_if_idle = AsyncMock()
    agent._capture = AsyncMock()
    agent._send_control = AsyncMock()
    return agent


def _disconnect():
    return ConnectionClosedError(None, None)


def test_disconnected_frame_transport_does_not_emit_capture_failure():
    async def scenario():
        agent = _fixture()
        async def send(payload):
            if payload['type'] == 'frame' or payload['type'] == 'stream_stopped':
                raise _disconnect()
        agent._send_control.side_effect = send
        async def capture(*_args):
            await agent._send_control({'type': 'frame'})
        agent._capture.side_effect = capture
        await agent._stream_loop('s1')
        assert 'transport_disconnected' in agent.logger.events
        assert 'capture_stream_failed' not in agent.logger.events
        assert 's1' not in agent.stream_tasks
        agent._stop_capture_if_idle.assert_awaited_once()
    asyncio.run(scenario())


def test_capture_fault_cleanup_survives_closed_transport():
    async def scenario():
        agent = _fixture()
        agent._capture.side_effect = RuntimeError('GStreamer returnerede ingen frame')
        async def send(payload):
            if payload['type'] in {'error', 'stream_stopped'}:
                raise _disconnect()
        agent._send_control.side_effect = send
        await agent._stream_loop('s1')
        assert 'capture_stream_failed' in agent.logger.events
        assert 's1' not in agent.stream_tasks
        agent._stop_capture_if_idle.assert_awaited_once()
    asyncio.run(scenario())


def test_cleanup_handles_missing_socket_and_timeout(tmp_path, monkeypatch):
    from clientflow_runtime import remote_desktop_agent as rd

    agent = _fixture()
    monkeypatch.setattr(rd, "CAPTURE_SOCKET", str(tmp_path / "absent.sock"))
    asyncio.run(agent._capture_lifecycle_call("close_worker"))

    def timeout(*args, **kwargs):
        raise TimeoutError("local timeout")

    monkeypatch.setattr(rd, "call", timeout)
    asyncio.run(agent._capture_lifecycle_call("stop_capture"))
    assert agent.logger.events == ["capture_lifecycle_failed"] * 2


def test_token_outage_never_starts_idle_capture_but_sessions_still_close(monkeypatch):
    from types import SimpleNamespace
    from clientflow_runtime import remote_desktop_agent as rd

    class Outage:
        def websocket_url(self, path):
            return "wss://invalid.example" + path

        def websocket_headers(self):
            raise rd.TransportError("unavailable", status_code=503)

    async def scenario(with_session):
        agent = _fixture()
        agent.transport = Outage()
        agent.credential = SimpleNamespace(client_id=1)
        agent.control_ws = None
        agent.control_sessions = {"s"} if with_session else set()
        agent.stream_tasks = {}
        agent.native_rdp_tasks = {}
        agent.input_demand = asyncio.Event()
        agent._close_mutter_if_idle = AsyncMock()
        agent._stop_functional_rdp = AsyncMock()
        agent._stop_all_managed_rdp = AsyncMock()
        agent._release_session_input = AsyncMock()
        retry = asyncio.Event()

        async def backoff(delay):
            retry.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(rd.asyncio, "sleep", backoff)
        task = asyncio.create_task(agent._channel("control"))
        try:
            await asyncio.wait_for(retry.wait(), 2)
            assert agent._close_mutter_if_idle.await_count == int(with_session)
            assert agent._release_session_input.await_count == int(with_session)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    for with_session in (False, True):
        asyncio.run(scenario(with_session))
