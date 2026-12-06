"""Bounded local CDP document and paint observation; no page content exported.

The existing Chrome loopback debugging endpoint is used read-only. The only
new context is an isolated evaluation world; no navigation, input, screenshot,
page-script injection into the main world or persistent storage is performed.
"""
from __future__ import annotations

import asyncio
import json
from urllib.parse import urlsplit

from websockets.exceptions import WebSocketException
from websockets.legacy.client import connect

from .browser_fullscreen import _read_json, probe_browser_fullscreen

# Fixed expression, not derived from a URL or user input. Neither text nor
# image data is read. FCP is a document metric, not a physical pixel proof.
EXPRESSION = """(() => {
  const paints = performance.getEntriesByName('first-contentful-paint', 'paint');
  return {
    ready: document.readyState === 'complete',
    visible: document.visibilityState === 'visible',
    has_body: document.body !== null,
    viewport_positive: innerWidth > 0 && innerHeight > 0,
    contentful_paint: paints.some(p => Number.isFinite(p.startTime) && p.startTime >= 0)
  };
})()"""
FIELDS = {"ready", "visible", "has_body", "viewport_positive", "contentful_paint"}


def _url_identity(raw):
    if not isinstance(raw, str) or not raw or len(raw) > 16384:
        raise ValueError("Invalid document URL")
    parsed = urlsplit(raw)
    if (parsed.scheme not in {"https", "http"} or not parsed.hostname
            or parsed.username is not None or parsed.password is not None):
        raise ValueError("Invalid document origin")
    port = parsed.port
    if port is None:
        port = 443 if parsed.scheme == "https" else 80
    if not 0 < port <= 65535:
        raise ValueError("Invalid document port")
    if parsed.scheme == "http" and parsed.hostname not in {"localhost", "127.0.0.1"}:
        raise ValueError("Nonlocal HTTP document")
    return (parsed.scheme, parsed.hostname, port, parsed.path or "/", parsed.query, parsed.fragment)


def _page_socket(raw, page_id):
    if not isinstance(raw, str) or not isinstance(page_id, str) or not 0 < len(page_id) <= 128:
        raise ValueError("Invalid CDP page")
    parsed = urlsplit(raw)
    if (parsed.scheme != "ws" or parsed.hostname != "127.0.0.1" or parsed.port != 9222
            or parsed.username is not None or parsed.password is not None
            or parsed.path != "/devtools/page/" + page_id or parsed.query or parsed.fragment):
        raise ValueError("Untrusted CDP page socket")
    return raw


async def _rpc(socket, ident, method, params=None):
    await socket.send(json.dumps({"id": ident, "method": method, "params": params or {}}))
    while True:
        reply = json.loads(await socket.recv())
        if not isinstance(reply, dict):
            raise ValueError("Invalid CDP response")
        if reply.get("id") != ident:
            continue
        if "error" in reply or not isinstance(reply.get("result"), dict):
            raise ValueError("CDP observation failed")
        return reply["result"]


def _frame(result):
    frame = result["frameTree"]["frame"]
    if (not isinstance(frame, dict) or frame.get("parentId") or frame.get("unreachableUrl")
            or not isinstance(frame.get("id"), str) or not frame["id"]
            or not isinstance(frame.get("loaderId"), str) or not frame["loaderId"]):
        raise ValueError("No committed main document")
    # CDP Page.Frame.url excludes the fragment; urlFragment includes '#'.
    # Same-document fragment changes can retain the loader ID.
    url = frame["url"]
    fragment = frame.get("urlFragment", "")
    if (not isinstance(url, str) or "#" in url or not isinstance(fragment, str)
            or (fragment and not fragment.startswith("#"))):
        raise ValueError("Invalid CDP document URL components")
    return frame["id"], frame["loaderId"], _url_identity(url + fragment)


async def _observe_page(socket_url, expected):
    # Legacy client connects directly (no automatic environment proxy) on
    # both the pinned client websocket version and the CI Python version.
    async with connect(socket_url, open_timeout=1, close_timeout=1, max_size=65536) as socket:
        before = _frame(await _rpc(socket, 1, "Page.getFrameTree"))
        if before[2] != expected:
            return {"state": "different_document"}
        world = await _rpc(socket, 2, "Page.createIsolatedWorld",
                           {"frameId": before[0], "worldName": "clientflow-document-observation"})
        context_id = world.get("executionContextId")
        if type(context_id) is not int or context_id <= 0:
            raise ValueError("Invalid isolated world")
        response = await _rpc(socket, 3, "Runtime.evaluate", {
            "expression": EXPRESSION, "contextId": context_id,
            "returnByValue": True, "silent": True, "awaitPromise": False,
        })
        if "exceptionDetails" in response:
            raise ValueError("Document evaluation failed")
        value = response.get("result", {}).get("value")
        if not isinstance(value, dict) or set(value) != FIELDS or any(type(v) is not bool for v in value.values()):
            raise ValueError("Invalid document metrics")
        after = _frame(await _rpc(socket, 4, "Page.getFrameTree"))
        if before != after:
            return {"state": "unknown"}
        return {"state": "observed", "configured_document_match": True, **value}


def probe_browser_document(expected_url):
    try:
        expected = _url_identity(expected_url)
        targets = _read_json("/json")
        if not isinstance(targets, list):
            return {"state": "unknown"}
        pages = [t for t in targets if isinstance(t, dict) and t.get("type") == "page"]
        if len(pages) != 1:
            return {"state": "unknown"}
        page = pages[0]
        socket = _page_socket(page.get("webSocketDebuggerUrl"), page.get("id"))
        return asyncio.run(asyncio.wait_for(_observe_page(socket, expected), timeout=3.0))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError,
            TimeoutError, WebSocketException):
        return {"state": "unknown"}


def probe_browser_observation(expected_url):
    return {"fullscreen": probe_browser_fullscreen(),
            "document": probe_browser_document(expected_url)}
