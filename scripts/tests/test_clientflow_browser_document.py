"""Real CDP message contract, fail-closed navigation and actual Chrome fixture."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import threading
import time

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "client/runtime"))
from clientflow_runtime import browser_document as doc  # noqa: E402


@pytest.mark.parametrize("value", [
    "ws://example.com:9222/devtools/page/id", "ws://127.0.0.1:9223/devtools/page/id",
    "ws://127.0.0.1:9222/devtools/page/other", "ws://127.0.0.1:9222/devtools/page/id?x=1",
])
def test_socket_never_leaves_exact_loopback_page(value):
    with pytest.raises(ValueError):
        doc._page_socket(value, "id")


@pytest.mark.parametrize("mode", ["valid", "changed_loader", "changed_fragment", "wrong_url", "error_document", "invalid_metrics"])
def test_cdp_document_commands_and_navigation_fence(monkeypatch, mode):
    base_url = "https://private.example/path?q=secret"
    url = base_url + "#section"
    frame = {"id":"frame","loaderId":"loader","url":base_url,"urlFragment":"#section"}
    if mode == "wrong_url":
        frame["url"] = "https://other.example/"
    if mode == "error_document":
        frame["unreachableUrl"] = url
    second = {**frame, "loaderId":"other" if mode == "changed_loader" else "loader"}
    if mode == "changed_fragment":
        second["urlFragment"] = "#different"
    flags = dict.fromkeys(doc.FIELDS, True)
    if mode == "invalid_metrics":
        flags["ready"] = 1

    class Fake:
        def __init__(self):
            self.sent = []
            self.responses = [{"method":"Page.frameStartedLoading"},
                {"id":1,"result":{"frameTree":{"frame":frame}}},
                {"id":2,"result":{"executionContextId":2}},
                {"id":3,"result":{"result":{"value":flags}}},
                {"id":4,"result":{"frameTree":{"frame":second}}}]
        async def __aenter__(self):
            return self
        async def __aexit__(self, *_):
            return False
        async def send(self, value):
            self.sent.append(json.loads(value))
        async def recv(self):
            return json.dumps(self.responses.pop(0))

    fake = Fake()
    monkeypatch.setattr(doc, "connect", lambda *a, **k:fake)
    monkeypatch.setattr(doc, "_read_json", lambda _:[{"type":"page","id":"id",
        "webSocketDebuggerUrl":"ws://127.0.0.1:9222/devtools/page/id"}])
    result = doc.probe_browser_document(url)
    assert "secret" not in json.dumps(result) and "private.example" not in json.dumps(result)
    if mode == "valid":
        assert result == {"state":"observed","configured_document_match":True,**flags}
        assert [x["method"] for x in fake.sent] == [
            "Page.getFrameTree","Page.createIsolatedWorld","Runtime.evaluate","Page.getFrameTree"]
        assert fake.sent[2]["params"]["expression"] == doc.EXPRESSION
    elif mode == "wrong_url":
        assert result == {"state":"different_document"}
        assert len(fake.sent) == 1
    else:
        assert result == {"state":"unknown"}


def test_missing_or_ambiguous_page(monkeypatch):
    for pages in ([], [{"type":"page"},{"type":"page"}]):
        monkeypatch.setattr(doc,"_read_json",lambda _:pages)
        assert doc.probe_browser_document("https://example.test/") == {"state":"unknown"}


def test_real_chromium_document_and_paint(tmp_path):
    browser = next((p for name in ("google-chrome","chromium","chromium-browser")
                    if (p := shutil.which(name))), None)
    if browser is None:
        if os.environ.get("GITHUB_ACTIONS") == "true":
            pytest.fail("Real Chromium browser required in CI")
        pytest.skip("No local Chromium")
    # Never connect to a pre-existing user Chrome. CI owns a clean runner.
    with socket.socket() as port:
        try:
            port.bind(("127.0.0.1",9222))
        except OSError:
            if os.environ.get("GITHUB_ACTIONS") == "true":
                pytest.fail("Reserved CDP port unavailable")
            pytest.skip("Local CDP port already in use")

    class Fixture(BaseHTTPRequestHandler):
        def do_GET(self):
            raw=b"<!doctype html><title>Qualification fixture</title><body><h1>Local rendered fixture</h1></body>"
            self.send_response(200)
            self.send_header("Content-Type","text/html")
            self.send_header("Content-Length",str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        def log_message(self,*_):
            pass

    server=ThreadingHTTPServer(("127.0.0.1",0),Fixture)
    thread=threading.Thread(target=server.serve_forever,daemon=True)
    thread.start()
    url=f"http://127.0.0.1:{server.server_port}/fixture?probe=local#section"
    process=None
    try:
        process=subprocess.Popen([browser,"--headless","--no-sandbox","--disable-dev-shm-usage",
            "--no-first-run","--no-default-browser-check","--remote-debugging-address=127.0.0.1",
            "--remote-debugging-port=9222",f"--user-data-dir={tmp_path / 'chrome'}",url],
            stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        deadline=time.monotonic()+15
        result={}
        while time.monotonic()<deadline and process.poll() is None:
            result=doc.probe_browser_document(url)
            if result.get("state")=="observed" and all(result.get(key) is True for key in doc.FIELDS):
                break
            time.sleep(.2)
        assert result == {"state":"observed","configured_document_match":True,**dict.fromkeys(doc.FIELDS,True)}
        pixels = doc.probe_browser_document(url, capture_surface=True)
        assert all(pixels.get(key) is True for key in doc.FIELDS)
        assert pixels["surface"]["nonuniform"] is True
        assert set(pixels["surface"]) == {"sample_width", "sample_height", "viewport_width",
                                          "viewport_height", "nonuniform"}
        assert "data" not in pixels and "probe=local" not in json.dumps(pixels)
        assert doc.probe_browser_document(url+"/different", capture_surface=True)=={"state":"different_document"}
    finally:
        if process is not None:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_fullscreen_surface_is_fenced_to_same_target_before_and_after(monkeypatch):
    surface = {"sample_width":128, "sample_height":72, "viewport_width":1920,
               "viewport_height":1080, "nonuniform":True}
    monkeypatch.setattr(doc, "_read_json", lambda _:[{"type":"page","id":"one"}])
    calls = []
    def document(url, *, capture_surface, expected_page_id):
        assert capture_surface and expected_page_id == "one"
        calls.append("document")
        return {"state":"observed", "surface":surface}
    monkeypatch.setattr(doc, "probe_browser_document", document)
    def fullscreen(*, expected_page_id):
        assert expected_page_id == "one"
        calls.append("fullscreen")
        return "fullscreen" if len(calls) == 1 else "windowed"
    monkeypatch.setattr(doc, "probe_browser_fullscreen", fullscreen)
    assert doc.probe_browser_observation("https://example.test/") == {
        "fullscreen":"windowed","document":{"state":"observed"}}
    assert calls == ["fullscreen","document","fullscreen"]
