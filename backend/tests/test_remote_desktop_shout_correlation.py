"""Exercise exact correlation and the real control-message routing boundary."""
import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

from service1.remote_desktop_shout import ShoutRequest
from service1.routers import remote_desktop_v2 as rd


def test_exact_channel_id_and_deadline():
    channel, other = object(), object()
    request = ShoutRequest.create(channel, "a"*32, True, 10)
    message = {"ok": True, "shout_request_id": request.agent_id}
    assert request.consume(other, message, 11) == (False, False)
    assert request.consume(channel, {"ok": True}, 11) == (False, False)
    assert request.consume(channel, {**message, "ok": 1}, 11) == (False, False)
    assert request.consume(channel, message, 11) == (True, True)
    assert request.consume(channel, message, 20) == (True, False)
    assert not request.can_replace(channel, 19.9)
    assert request.can_replace(channel, 20)
    assert request.can_replace(other, 11)


def test_legacy_timeout_does_not_admit_ambiguous_retry():
    channel = object()
    request = ShoutRequest.create(channel, None, False, 10)
    assert not request.can_replace(channel, 1000)
    assert request.consume(channel, {"ok": True}, 20) == (True, False)
    assert request.can_replace(object(), 11)


def test_real_router_rejects_stale_and_cross_channel_results(monkeypatch):
    async def scenario():
        browser = rd.BrowserSession("test", 3, object(), 1, "operator", 1,
                                    "binding", datetime.now(timezone.utc))
        channel = rd.AgentChannel(3, "credential", 1, object())
        browser.shout_protocol_channel = channel
        monkeypatch.setitem(rd.BROWSERS, "test", browser)
        monkeypatch.setitem(rd.CONTROL_AGENTS, 3, channel)
        monkeypatch.setattr(rd, "_remote_desktop_browser_auth_state",
                            lambda _: (SimpleNamespace(is_superadmin=True), "ok"))
        send_agent = AsyncMock()
        send_browser = AsyncMock()
        monkeypatch.setattr(rd, "_send_agent", send_agent)
        monkeypatch.setattr(rd, "_send_browser", send_browser)
        await rd._browser_control_message(3, "test", {"type":"shout", "text":"private", "request_id":"a"*32})
        pending = browser.shout_pending
        assert send_agent.await_args.args[1]["shout_request_id"] == pending.agent_id
        response = {"type":"shout_result","session_id":"test","ok":True,
                    "mapped_fullscreen":True,"shout_request_id":pending.agent_id}
        await rd._handle_control_agent_message(3,"credential",response,control_websocket=object())
        await rd._handle_control_agent_message(3,"credential",response,input_websocket=channel.websocket)
        await rd._handle_control_agent_message(3,"credential",{**response,"shout_request_id":"b"*32},control_websocket=channel.websocket)
        assert not send_browser.await_count
        await rd._handle_control_agent_message(3,"credential",response,control_websocket=channel.websocket)
        assert browser.shout_pending is None
        assert send_browser.await_args.args[2] == pending.reply(True,"Shout out bekræftet i fuldskærm",mapped=True)
        assert "private" not in str(send_browser.await_args)
        await rd._handle_control_agent_message(3,"credential",response,control_websocket=channel.websocket)
        assert send_browser.await_count == 1
        await rd._browser_control_message(3,"test",{"type":"shout","text":"next","request_id":"c"*32})
        await rd._handle_control_agent_message(3,"credential",response,control_websocket=channel.websocket)
        assert send_browser.await_count == 1 and browser.shout_pending is not None
        next_id=browser.shout_pending.agent_id
        await rd._handle_control_agent_message(3,"credential",{**response,"shout_request_id":next_id,"mapped_fullscreen":False},control_websocket=channel.websocket)
        assert send_browser.await_args.args[2]["ok"] is False
    asyncio.run(scenario())


def test_completion_is_duration_and_channel_bound():
    channel = object()
    request = ShoutRequest.create(channel, "a"*32, True, 10, 8)
    message = {"shout_request_id":request.agent_id,"duration":8}
    assert request.completion_matches(channel, message, 19, 11)
    assert not request.completion_matches(channel, message, 11, 11)
    assert not request.completion_matches(channel, message, 17.99, 11)
    assert not request.completion_matches(object(), message, 19, 11)
    assert not request.completion_matches(channel, {**message,"duration":9}, 19, 11)
    assert not request.completion_matches(channel, {**message,"shout_request_id":"b"*32}, 19, 11)
    assert not request.completion_matches(channel, message, 30, 11)
