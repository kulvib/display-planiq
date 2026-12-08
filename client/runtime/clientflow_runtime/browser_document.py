"""Bounded local CDP document, paint and compositor-surface observation.

The existing Chrome loopback endpoint is used for observation only. A single
bounded compositor frame is decoded in memory, without screenshot clipping
or viewport emulation. No image bytes, hashes, URL or page content are
exported or persisted. No navigation, input or main-world injection.
"""
from __future__ import annotations

import asyncio
import json
import zlib
from urllib.parse import urlsplit

from websockets.exceptions import WebSocketException
from websockets.legacy.client import connect

from .browser_fullscreen import _read_json, probe_browser_fullscreen
from .browser_pixels import MAX_BASE64_BYTES, SAMPLE_DIMENSION, clip_for_viewport, observe_png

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


async def _start_and_read_frame(socket):
    # The first frame can arrive before the start response. Never discard it,
    # accept a frame without a successful response, or keep a stream alive.
    await socket.send(json.dumps({"id": 6, "method": "Page.startScreencast",
        "params": {"format": "png", "maxWidth": SAMPLE_DIMENSION,
                   "maxHeight": SAMPLE_DIMENSION, "everyNthFrame": 1}}))
    started = False
    frame = None
    while not started or frame is None:
        reply = json.loads(await socket.recv())
        if not isinstance(reply, dict):
            raise ValueError("Invalid compositor observation")
        if reply.get("id") == 6:
            if "error" in reply or not isinstance(reply.get("result"), dict):
                raise ValueError("Compositor capture rejected")
            started = True
        elif reply.get("method") == "Page.screencastFrame" and frame is None:
            params = reply.get("params")
            if not isinstance(params, dict):
                raise ValueError("Invalid compositor frame")
            sid, data = params.get("sessionId"), params.get("data")
            if (type(sid) is not int or sid <= 0 or not isinstance(data, str)
                    or not 0 < len(data) <= MAX_BASE64_BYTES):
                raise ValueError("Invalid bounded compositor frame")
            frame = (sid, data)
    return frame


async def _sample_compositor(socket, clip):
    """One bounded frame from the actual surface, not a rescaled live viewport.

    Page.captureScreenshot with a clip can invoke device emulation and change
    the widget's view size. Screencast max dimensions scale the captured frame
    instead. Never fall back to a clipped screenshot on the visible kiosk.
    """
    try:
        sid, data = await asyncio.wait_for(_start_and_read_frame(socket), timeout=2.5)
        await asyncio.wait_for(_rpc(socket, 8, "Page.screencastFrameAck",
                                    {"sessionId": sid}), timeout=0.5)
        return observe_png(data, clip)
    finally:
        # Even a timeout or invalid frame must end the session. If stop cannot
        # be confirmed, fail closed; the enclosing page socket is then closed.
        await asyncio.wait_for(_rpc(socket, 9, "Page.stopScreencast"), timeout=0.75)


async def _observe_page(socket_url, expected, *, capture_surface=False):
    # Legacy client connects directly (no automatic environment proxy) on
    # both the pinned client websocket version and the CI Python version.
    max_size = MAX_BASE64_BYTES + 65536 if capture_surface else 65536
    async with connect(socket_url, open_timeout=1, close_timeout=1, max_size=max_size) as socket:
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
        surface = None
        if capture_surface and all(value.values()):
            try:
                clip = clip_for_viewport(await _rpc(socket, 5, "Page.getLayoutMetrics"))
                candidate = await _sample_compositor(socket, clip)
                if clip_for_viewport(await _rpc(socket, 7, "Page.getLayoutMetrics")) == clip:
                    surface = candidate
            except (ValueError, KeyError, TypeError, zlib.error):
                pass  # retain document support, never substitute paint timing for pixels
        after = _frame(await _rpc(socket, 4, "Page.getFrameTree"))
        if before != after:
            return {"state": "unknown"}
        result = {"state": "observed", "configured_document_match": True, **value}
        if surface is not None:
            result["surface"] = surface
        return result


def probe_browser_document(expected_url, *, capture_surface=False, expected_page_id=None):
    try:
        expected = _url_identity(expected_url)
        targets = _read_json("/json")
        if not isinstance(targets, list):
            return {"state": "unknown"}
        pages = [t for t in targets if isinstance(t, dict) and t.get("type") == "page"]
        if len(pages) != 1:
            return {"state": "unknown"}
        page = pages[0]
        if expected_page_id is not None and page.get("id") != expected_page_id:
            return {"state": "unknown"}
        socket = _page_socket(page.get("webSocketDebuggerUrl"), page.get("id"))
        return asyncio.run(asyncio.wait_for(_observe_page(socket, expected,
            capture_surface=capture_surface), timeout=5.0 if capture_surface else 3.0))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError,
            TimeoutError, WebSocketException):
        return {"state": "unknown"}


def probe_browser_observation(expected_url):
    # Fence the actual captured page to the same fullscreen browser target,
    # before AND after the pixel sample. An ambiguous window cannot pass.
    try:
        targets = _read_json("/json")
        pages = [t for t in targets if isinstance(t, dict) and t.get("type") == "page"]
        if len(pages) != 1 or not isinstance(pages[0].get("id"), str) or not pages[0]["id"]:
            raise ValueError("Ambiguous kiosk page")
        page_id = pages[0]["id"]
    except (OSError, ValueError, TypeError, KeyError):
        return {"fullscreen": "unknown", "document": {"state": "unknown"}}
    fullscreen = probe_browser_fullscreen(expected_page_id=page_id)
    document = probe_browser_document(expected_url, capture_surface=fullscreen == "fullscreen",
                                      expected_page_id=page_id)
    if fullscreen == "fullscreen":
        fullscreen = probe_browser_fullscreen(expected_page_id=page_id)
        if fullscreen != "fullscreen":
            document.pop("surface", None)
    return {"fullscreen": fullscreen, "document": document}
