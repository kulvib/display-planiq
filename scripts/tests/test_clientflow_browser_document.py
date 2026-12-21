"""Real CDP message contract, fail-closed navigation and actual Chrome fixture."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "client/runtime"))
from clientflow_runtime import browser_document as doc  # noqa: E402
from clientflow_runtime import browser_fullscreen as fullscreen  # noqa: E402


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


def _chrome_stderr(path):
    with path.open("rb") as stream:
        stream.seek(max(0, path.stat().st_size - 12000))
        return stream.read(12000).decode("utf-8", errors="replace")


def _fixture_page_socket(raw, page_id, port):
    """Adapt only the fixture's assigned port; preserve all kiosk URL checks."""
    from urllib.parse import urlsplit
    if not isinstance(raw, str) or type(port) is not int or not 0 < port <= 65535:
        raise ValueError("Invalid fixture socket")
    parsed = urlsplit(raw)
    if parsed.netloc != f"127.0.0.1:{port}":
        raise ValueError("Untrusted fixture socket")
    doc_socket = _production_page_socket
    doc_socket(parsed._replace(netloc="127.0.0.1:9222").geturl(), page_id)
    return raw


_production_page_socket = doc._page_socket


@pytest.mark.parametrize("raw", [
    "ws://localhost:32123/devtools/page/id",
    "ws://127.0.0.1:9222/devtools/page/id",
    "ws://127.0.0.1:32123/devtools/page/other",
    "ws://127.0.0.1:32123/devtools/page/id?x=1",
    "ws://user@127.0.0.1:32123/devtools/page/id",
    "wss://127.0.0.1:32123/devtools/page/id",
])
def test_fixture_socket_never_escapes_allocated_loopback_port(raw):
    with pytest.raises(ValueError):
        _fixture_page_socket(raw, "id", 32123)


def test_fixture_socket_preserves_exact_target_and_production_port():
    raw = "ws://127.0.0.1:32123/devtools/page/id"
    assert _fixture_page_socket(raw, "id", 32123) == raw
    with pytest.raises(ValueError):
        doc._page_socket(raw, "id")
    kiosk = "ws://127.0.0.1:9222/devtools/page/id"
    assert doc._page_socket(kiosk, "id") == kiosk


def test_real_chromium_document_and_paint(tmp_path, monkeypatch):
    import asyncio
    browser = next((p for name in ("google-chrome","chromium","chromium-browser")
                    if (p := shutil.which(name))), None)
    if browser is None:
        if os.environ.get("GITHUB_ACTIONS") == "true":
            pytest.fail("Real Chromium browser required in CI")
        pytest.skip("No local Chromium")
    # The test owns a unique Chrome profile and an OS-allocated debug port.
    # Do not change the production kiosk's fixed-port security contract.
    profile = tmp_path / "chrome"
    stderr_path = tmp_path / "chrome.stderr"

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
    stderr = stderr_path.open("wb")
    try:
        process=subprocess.Popen([browser,"--headless","--no-sandbox","--disable-dev-shm-usage",
            "--no-first-run","--no-default-browser-check","--remote-debugging-address=127.0.0.1",
            "--remote-debugging-port=0",f"--user-data-dir={profile}",url],
            stdout=subprocess.DEVNULL,stderr=stderr)
        # A cold browser can start DevTools well before its HTTP endpoint
        # responds (observed in CI run 47912023146). Bound startup separately
        # from the unchanged per-observation production CDP deadlines.
        started = time.monotonic()
        deadline = started + 90
        port = None
        startup_error = None
        startup_stage = "DevToolsActivePort"
        stage_times = {}
        while time.monotonic()<deadline and process.poll() is None:
            try:
                port = int((profile / "DevToolsActivePort").read_text(
                    encoding="ascii").splitlines()[0])
                if not 0 < port <= 65535:
                    raise ValueError("Invalid fixture CDP port")
                stage_times.setdefault("port_file", round(time.monotonic()-started, 3))
                startup_stage = "CDP HTTP target enumeration"
                monkeypatch.setattr(fullscreen, "LOCAL_CDP", f"http://127.0.0.1:{port}")
                targets = doc._read_json("/json")
                stage_times.setdefault("http", round(time.monotonic()-started, 3))
                startup_stage = "exact fixture target"
                if not isinstance(targets, list):
                    raise ValueError("Invalid fixture target list")
                pages = [t for t in targets if t.get("type") == "page"]
                if len(pages) != 1 or pages[0].get("url") != url:
                    raise ValueError("Fixture page not ready or ambiguous")
                _fixture_page_socket(pages[0].get("webSocketDebuggerUrl"),
                                     pages[0].get("id"), port)
                stage_times["target"] = round(time.monotonic()-started, 3)
                break
            except (OSError, ValueError, IndexError, KeyError) as exc:
                startup_error = f"{startup_stage}: {type(exc).__name__}: {exc}"
                time.sleep(.2)
        else:
            pytest.fail(f"Chromium fixture startup failed: exit={process.poll()}, "
                        f"elapsed={time.monotonic()-started:.1f}s, stages={stage_times}, "
                        f"last={startup_error}, stderr={_chrome_stderr(stderr_path)}")
        print(f"Chromium fixture startup stages (seconds): {stage_times}")
        monkeypatch.setattr(doc, "_page_socket",
                            lambda raw, page_id: _fixture_page_socket(raw, page_id, port))
        deadline=time.monotonic()+20
        result={}
        last_error = None
        while time.monotonic()<deadline and process.poll() is None:
            result=doc.probe_browser_document(url)
            if result.get("state")=="observed" and all(result.get(key) is True for key in doc.FIELDS):
                break
            # Keep the public fail-closed result unchanged. On failure expose the
            # underlying exception from the same real CDP observation in CI.
            try:
                pages = [t for t in doc._read_json("/json") if t.get("type") == "page"]
                if len(pages) != 1:
                    raise ValueError(f"Expected one fixture page, found {len(pages)}")
                ws = doc._page_socket(pages[0].get("webSocketDebuggerUrl"), pages[0].get("id"))
                detail = asyncio.run(asyncio.wait_for(
                    doc._observe_page(ws, doc._url_identity(url)), timeout=3))
                last_error = repr(detail)
            except Exception as exc:
                last_error = f"{type(exc).__name__}: {exc}"
            time.sleep(.2)
        assert result == {"state":"observed","configured_document_match":True,**dict.fromkeys(doc.FIELDS,True)}, (
            f"Chromium observation failed: exit={process.poll()}, last={last_error}, "
            f"stderr={_chrome_stderr(stderr_path)}")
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
        stderr.close()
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


def test_actual_native_rdp_browser_compositor_challenge(tmp_path):
    """CI-only synthetic pixels in the real shipped viewer, never a GNOME login."""
    import asyncio
    from urllib.parse import urlsplit
    from urllib.request import build_opener, ProxyHandler
    from websockets.legacy.client import connect
    from clientflow_runtime import native_rdp_browser_observation as native
    from clientflow_runtime.browser_pixels import MAX_BASE64_BYTES
    from clientflow_runtime import native_rdp_input_challenge as input_challenge

    # The only state behind this loopback fixture is the actual production
    # input state machine. This is deliberately not a GNOME/RDP connection.
    seed="a"*64
    markers=input_challenge.markers(seed)
    challenge=input_challenge.InputChallenge(seed)
    marker=challenge.marker
    event_lock=threading.Lock()
    origin=None
    failures=[]
    browser=next((p for name in ("google-chrome","chromium","chromium-browser")
                  if (p:=shutil.which(name))),None)
    if browser is None:
        if os.environ.get("GITHUB_ACTIONS")=="true":
            pytest.fail("Real Chromium browser required in CI")
        pytest.skip("No local Chromium")
    # Chrome allocates its own loopback port and writes it into this
    # test's unique profile. Never attach to the kiosk's fixed port.
    profile=tmp_path/"rdp-chrome"
    opener=build_opener(ProxyHandler({}))

    html="""<!doctype html><meta charset="utf-8"><style>
    body{margin:0}iframe{display:block;width:700px;height:420px;border:0}</style>
    <section data-clientflow-native-rdp-panel="true">
    <button title="Tilpas uden opskalering" aria-pressed="true">Tilpas</button>
    <button title="Original pixelstørrelse (1:1)" aria-pressed="false">1:1</button>
    <button aria-label="Zoom ud">-</button>
    <select aria-label="Zoomniveau"><option value="">100%</option><option value="75">75%</option></select>
    <span aria-label="Skærmopløsning 2560 gange 1080">2560 × 1080</span>
    <button aria-label="Fuldskærm">Fullscreen</button>
    <iframe title="ClientFlow Remote Desktop" src="/native-rdp/viewer.html"></iframe>
    </section>
    <script>
    const f=document.querySelector('iframe');
    f.addEventListener('load',()=>{
      const w=f.contentWindow,d=f.contentDocument,c=d.getElementById('canvas');
      c.width=2560;c.height=1080;
      const ctx=c.getContext('2d');
      function paint(marker,pointerMarker=null){
        for(let i=0;i<marker.length;i++){
          const left=Math.floor(i*c.width/24);
          const width=Math.floor((i+1)*c.width/24)-left;
          ctx.fillStyle=marker[i]==='0'?'#c02020':'#2020c0';
          ctx.fillRect(left,0,width,c.height);
          if(pointerMarker!==null){
            ctx.fillStyle=pointerMarker[i]==='0'?'#c02020':'#2020c0';
            for(const [top,bottom] of [[.30,.44],[.56,.70]]){
              ctx.fillRect(left,Math.floor(top*c.height),width,
                Math.floor(bottom*c.height)-Math.floor(top*c.height));
            }
          }
        }
      }
      paint('MARKER','INITIAL_AUX');
      d.getElementById('status').hidden=true;
      const presentation=w.PlanIQNativeRdpViewport.install({canvas:c,viewport:d.getElementById('viewport')});
      // CI-only synthetic canvas and shipped CSS sizing controller. No
      // physical session, transport, password or input route is available.
      const panel=document.querySelector('[data-clientflow-native-rdp-panel]');
      const fit=panel.querySelector('[title="Tilpas uden opskalering"]');
      const native=panel.querySelector('[title="Original pixelstørrelse (1:1)"]');
      const zoom=panel.querySelector('[aria-label="Zoomniveau"]');
      const fullscreen=panel.querySelector('[aria-label="Fuldskærm"]');
      function choose(mode,percent=100){
        fit.setAttribute('aria-pressed',String(mode==='fit'));
        native.setAttribute('aria-pressed',String(mode==='native'));
        zoom.value=mode==='zoom'?String(percent):'';
        presentation.setMode(mode,percent);
      }
      fit.onclick=()=>choose('fit');
      native.onclick=()=>choose('native');
      panel.querySelector('[aria-label="Zoom ud"]').onclick=()=>choose('zoom',75);
      fullscreen.onclick=()=>document.fullscreenElement?document.exitFullscreen():panel.requestFullscreen();
      document.addEventListener('fullscreenchange',()=>fullscreen.setAttribute('aria-label',
        document.fullscreenElement?'Afslut fuldskærm':'Fuldskærm'));
      window.fixturePresentation=(width,height,mode,percent)=>{
        c.width=width;c.height=height;
        paint('MARKER','INITIAL_AUX');
        choose(mode,percent);
      };
      // This adapter exists only in the isolated CI fixture. Never put it in
      // the shipped viewer or let it accept arbitrary events or destinations.
      let pending=Promise.resolve();
      for(const type of ['mousemove','mousedown','mouseup','wheel','keydown','keyup']){
        c.addEventListener(type,e=>{
          if(!e.isTrusted)return;
          e.preventDefault();
          const rect=c.getBoundingClientRect();
          let data={type};
          if(type==='keydown'||type==='keyup'){
            data.space=e.code==='Space';
            data.unmodified=!(e.altKey||e.ctrlKey||e.shiftKey||e.metaKey);
          }else if(type==='wheel'){
            data.dx=Math.sign(e.deltaX);data.dy=Math.sign(e.deltaY);
          }else{
            data.x=(e.clientX-rect.left)/rect.width;
            data.y=(e.clientY-rect.top)/rect.height;
            data.button=e.button;data.buttons=e.buttons;data.count=e.detail;
            if(type==='mousedown')c.focus();
          }
          pending=pending.then(async()=>{
            const response=await fetch('/fixture/event',{method:'POST',
              headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});
            if(!response.ok)throw Error('Synthetic event refused');
            const result=await response.json();
            paint(result.marker,result.pointer_marker);
          });
        },{passive:false});
      }
      c.focus();
    },{once:true});
    </script>""".replace("MARKER",marker).replace("INITIAL_AUX",challenge.pointer_marker).encode()
    assets=ROOT/"frontend/public/native-rdp"
    allowed={"viewer.html","viewer.js","viewport-fit.js","https-port.js","transport-probe.js"}

    class Fixture(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path=="/fixture":
                raw,mime=html,"text/html"
            elif self.path.startswith("/native-rdp/") and self.path.split("/")[-1] in allowed:
                name=self.path.split("/")[-1]
                raw=(assets/name).read_bytes()
                mime="text/html" if name.endswith(".html") else "application/javascript"
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type",mime)
            self.send_header("Content-Length",str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        def do_POST(self):
            nonlocal origin
            if self.path!="/fixture/event":
                self.send_error(404)
                return
            try:
                size=int(self.headers.get("Content-Length","0"))
                if not 0<size<=512 or self.headers.get("Content-Type")!="application/json":
                    raise ValueError("Invalid fixture event")
                data=json.loads(self.rfile.read(size))
                kind=data["type"]
                with event_lock:
                    if kind in {"mousemove","mousedown","mouseup"}:
                        assert set(data)=={"type","x","y","button","buttons","count"}
                        x,y=data["x"],data["y"]
                        assert input_challenge.point(x,y) is not None
                        if kind=="mousemove":
                            challenge.motion(x,y)
                            if origin is not None and data["buttons"]==1:
                                challenge.drag_update(x-origin[0],y-origin[1])
                        elif data["button"]==0 and kind=="mousedown":
                            if challenge.phase=="drag":
                                origin=(x,y)
                                challenge.drag_begin(x,y)
                            else:
                                challenge.click_press(x,y,data["count"])
                        elif data["button"]==0 and kind=="mouseup":
                            if origin is not None:
                                challenge.drag_end(x-origin[0],y-origin[1])
                                origin=None
                            else:
                                challenge.click_release(x,y,data["count"])
                    elif kind=="wheel":
                        assert set(data)=={"type","dx","dy"}
                        challenge.scroll(data["dx"],data["dy"])
                    elif kind in {"keydown","keyup"}:
                        assert set(data)=={"type","space","unmodified"}
                        action=challenge.key_press if kind=="keydown" else challenge.key_release
                        action(data["space"],data["unmodified"])
                    else:
                        raise ValueError("Unexpected synthetic event")
                    raw=json.dumps({"marker":challenge.marker, "pointer_marker":challenge.pointer_marker}).encode("ascii")
                self.send_response(200)
                self.send_header("Content-Type","application/json")
                self.send_header("Content-Length",str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            except (ValueError,TypeError,KeyError,AssertionError,OSError) as exc:
                failures.append(type(exc).__name__)
                self.send_error(400)
        def log_message(self,*_):
            pass

    server=ThreadingHTTPServer(("127.0.0.1",0),Fixture)
    thread=threading.Thread(target=server.serve_forever,daemon=True)
    thread.start()
    base=f"http://127.0.0.1:{server.server_port}"
    url=base+"/fixture"
    process=None
    async def observe(socket_url,code,source=(2560,1080),**options):
        async with connect(socket_url,open_timeout=1,close_timeout=1,
                           max_size=MAX_BASE64_BYTES+65536) as ws:
            return await native.observe_native_surface(ws,page_url=url,
                viewer_url=base+"/native-rdp/viewer.html",marker=code,source=source,**options)

    async def exercise_presentation(socket_url):
        async with connect(socket_url,open_timeout=1,close_timeout=1,
                           max_size=MAX_BASE64_BYTES+65536) as ws:
            async def evaluate(expression):
                response=await doc._rpc(ws,500,"Runtime.evaluate",{
                    "expression":expression,"returnByValue":True,"awaitPromise":True,
                    "userGesture":True})
                assert "exceptionDetails" not in response
            async def seen(source,mode,zoom,dimensions,fullscreen):
                deadline=time.monotonic()+5
                while time.monotonic()<deadline:
                    try:
                        result=await asyncio.wait_for(native.observe_native_surface(ws,
                            page_url=url,viewer_url=base+"/native-rdp/viewer.html",marker=marker,
                            source=source,mode=mode,zoom=zoom,expected_fullscreen=fullscreen),timeout=2)
                        break
                    except (ValueError,KeyError,TimeoutError):
                        await asyncio.sleep(.1)
                else:
                    pytest.fail("Actual browser presentation not observed: "+mode)
                assert result=={"source_width":source[0],"source_height":source[1],
                    "display_width":dimensions[0],"display_height":dimensions[1],
                    "actual_compositor_challenge_match":True,"fullscreen":fullscreen,
                    "display_mode":mode,"zoom_percent":zoom if mode=="zoom" else None}
            # Actual CSS sizing, actual browser pixels, no synthetic geometry
            # result or trusted status event. Mode selection exists only here.
            for source,mode,zoom,dimensions in (
                ((2560,1080),"zoom",25,(640,270)),
                ((640,360),"native",100,(640,360)),
                ((320,180),"zoom",200,(640,360)),
                ((2560,1080),"fit",100,(700,295)),
            ):
                await evaluate("fixturePresentation("+",".join(map(json.dumps,
                    (*source,mode,zoom)))+")")
                await seen(source,mode,zoom,dimensions,False)
            # Real browser fullscreen API on the isolated fixture, not a
            # flag injected into the observer or the physical kiosk.
            await evaluate("document.documentElement.requestFullscreen()")
            await seen((2560,1080),"fit",100,(700,295),True)
            await evaluate("document.exitFullscreen()")
            await seen((2560,1080),"fit",100,(700,295),False)
            # Exercise the shared driver through actual browser controls.
            # Only the test canvas and click adapter are synthetic; no RDP
            # login or physical client is certified by this fixture.
            from clientflow_runtime import native_rdp_browser_exercise as exercise
            await evaluate("fixturePresentation(640,360,'fit',100)")
            await seen((640,360),"fit",100,(640,360),False)
            result=await exercise.exercise_native_presentation(ws,page_url=url,
                viewer_url=base+"/native-rdp/viewer.html",source=(640,360),
                marker=marker,physical_display=(2560,1080))
            assert result=={"source_width":640,"source_height":360,
                "confirmed_display_width":2560,"confirmed_display_height":1080,
                "actual_compositor_challenge_match":True,"native_1_to_1_observed":True,
                "zoom_percent_observed":75,"fit_observed":True,
                "fullscreen_enter_exit_observed":True}
            await evaluate("fixturePresentation(2560,1080,'fit',100)")
            await seen((2560,1080),"fit",100,(700,295),False)

    async def exercise_inputs(socket_url):
        from clientflow_runtime import native_rdp_browser_exercise as exercise
        async with connect(socket_url,open_timeout=1,close_timeout=1,
                           max_size=MAX_BASE64_BYTES+65536) as ws:
            result = await exercise.exercise_native_input(ws,page_url=url,
                viewer_url=base+"/native-rdp/viewer.html",source=(2560,1080),seed=seed)
            assert result == {"source_width":2560,"source_height":1080,
                "actual_compositor_challenge_match":True,
                "input_phases_observed":list(input_challenge.PHASES[:-1]),
                "challenge_markers_observed":len(markers)}

    async def exercise_combined(socket_url):
        from clientflow_runtime import native_rdp_browser_exercise as exercise
        from clientflow_runtime.native_rdp_input_challenge import FUNCTIONAL_SECONDS
        async with connect(socket_url,open_timeout=1,close_timeout=1,
                           max_size=MAX_BASE64_BYTES+65536) as ws:
            reply=await doc._rpc(ws,500,"Runtime.evaluate",{
                "expression":"fixturePresentation(640,360,'fit',100)",
                "returnByValue":True,"awaitPromise":True})
            assert "exceptionDetails" not in reply
            result=await exercise.exercise_native_functional(ws,page_url=url,
                viewer_url=base+"/native-rdp/viewer.html",source=(640,360),
                seed=seed,physical_display=(2560,1080),
                deadline=time.monotonic()+FUNCTIONAL_SECONDS)
            assert result=={"presentation":{"source_width":640,"source_height":360,
                "confirmed_display_width":2560,"confirmed_display_height":1080,
                "actual_compositor_challenge_match":True,"native_1_to_1_observed":True,
                "zoom_percent_observed":75,"fit_observed":True,
                "fullscreen_enter_exit_observed":True},
                "input":{"source_width":640,"source_height":360,
                "actual_compositor_challenge_match":True,
                "input_phases_observed":list(input_challenge.PHASES[:-1]),
                "challenge_markers_observed":len(markers)}}

    try:
        process=subprocess.Popen([browser,"--headless","--no-sandbox","--disable-dev-shm-usage",
            "--no-first-run","--no-default-browser-check","--window-size=1000,800",
            "--remote-debugging-address=127.0.0.1","--remote-debugging-port=0",
            f"--user-data-dir={profile}",url],
            stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        # Cold CI Chromium startup was previously observed beyond ten seconds.
        # Keep a generous startup budget distinct from bounded CDP observations.
        deadline=time.monotonic()+90
        last=None
        while time.monotonic()<deadline and process.poll() is None:
            try:
                port=int((profile/"DevToolsActivePort").read_text(encoding="ascii").splitlines()[0])
                assert 0<port<=65535
                with opener.open(f"http://127.0.0.1:{port}/json/list",timeout=1) as response:
                    targets=json.load(response)
                pages=[x for x in targets if x.get("type")=="page" and x.get("url")==url]
                assert len(pages)==1
                ws_url=pages[0]["webSocketDebuggerUrl"]
                parsed=urlsplit(ws_url)
                assert (parsed.scheme,parsed.hostname,parsed.port)==("ws","127.0.0.1",port)
                assert parsed.path=="/devtools/page/"+pages[0]["id"]
                assert parsed.username is None and parsed.password is None
                assert not parsed.query and not parsed.fragment
                result=asyncio.run(asyncio.wait_for(observe(ws_url,marker),timeout=4))
                break
            except (OSError,ValueError,KeyError,IndexError,AssertionError,TimeoutError) as exc:
                last=exc
                time.sleep(.2)
        else:
            pytest.fail(f"Actual native browser challenge not observed: {type(last).__name__}")
        assert result=={"source_width":2560,"source_height":1080,
            "display_width":700,"display_height":295,
            "actual_compositor_challenge_match":True,"fullscreen":False,
            "display_mode":"fit","zoom_percent":None}
        with pytest.raises(ValueError):
            asyncio.run(asyncio.wait_for(observe(ws_url,"1"*24),timeout=4))
        with pytest.raises(ValueError):
            asyncio.run(asyncio.wait_for(observe(ws_url,marker,(1920,1080)),timeout=4))
        asyncio.run(asyncio.wait_for(exercise_presentation(ws_url),timeout=75))
        asyncio.run(asyncio.wait_for(exercise_inputs(ws_url),timeout=30))
        assert not failures
        assert challenge.phase=="complete"
        # The second run is a new fixture challenge, not reuse of a completed
        # state. Exercise presentation and input in one real Chromium document.
        with event_lock:
            challenge=input_challenge.InputChallenge(seed)
            origin=None
        asyncio.run(exercise_combined(ws_url))
        assert not failures
        assert challenge.phase=="complete"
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


@pytest.mark.parametrize("order", ["response_first", "frame_first"])
@pytest.mark.parametrize("invalid", [False, True])
def test_compositor_capture_never_changes_viewport_and_stops(monkeypatch, order, invalid):
    import asyncio
    frame = {"method": "Page.screencastFrame", "params": {
        "sessionId": 7, "data": "test-only" if not invalid else ""}}
    started = {"id": 6, "result": {}}
    class Fake:
        def __init__(self):
            self.sent = []
            self.responses = ([started, frame] if order == "response_first"
                              else [frame, started])
            if not invalid:
                self.responses.append({"id": 8, "result": {}})
            self.responses.append({"id": 9, "result": {}})
        async def send(self, value):
            self.sent.append(json.loads(value))
        async def recv(self):
            return json.dumps(self.responses.pop(0))
    fake = Fake()
    clip = {"width": 1920, "height": 1080}
    monkeypatch.setattr(doc, "observe_png", lambda data, actual_clip:
        {"nonuniform": True} if data == "test-only" and actual_clip == clip else
        pytest.fail("unbound pixels"))
    if invalid:
        with pytest.raises(ValueError):
            asyncio.run(doc._sample_compositor(fake, clip))
    else:
        assert asyncio.run(doc._sample_compositor(fake, clip)) == {"nonuniform": True}
    assert fake.sent[0] == {"id": 6, "method": "Page.startScreencast", "params": {
        "format": "png", "maxWidth": 128, "maxHeight": 128, "everyNthFrame": 1}}
    assert [item["method"] for item in fake.sent] == (
        ["Page.startScreencast", "Page.stopScreencast"] if invalid else
        ["Page.startScreencast", "Page.screencastFrameAck", "Page.stopScreencast"])
    if not invalid:
        assert fake.sent[1]["params"] == {"sessionId": 7}


@pytest.mark.parametrize("bad", ["start_denied", "decode_denied", "stop_denied"])
def test_failed_capture_does_not_create_pixel_evidence(monkeypatch, bad):
    import asyncio
    class Fake:
        def __init__(self):
            self.sent = []
            self.responses = [
                {"id": 6, "error": {}} if bad == "start_denied" else {"id": 6, "result": {}},
                {"method": "Page.screencastFrame", "params": {"sessionId": 7, "data": "test-only"}},
                {"id": 8, "result": {}},
                {"id": 9, "error": {}} if bad == "stop_denied" else {"id": 9, "result": {}},
            ]
        async def send(self, value):
            self.sent.append(json.loads(value))
        async def recv(self):
            return json.dumps(self.responses.pop(0))
    fake = Fake()
    def decode(*_):
        if bad == "decode_denied":
            raise ValueError("invalid pixels")
        return {"nonuniform": True}
    monkeypatch.setattr(doc, "observe_png", decode)
    with pytest.raises(ValueError):
        asyncio.run(doc._sample_compositor(fake, {"width": 1920, "height": 1080}))
    assert fake.sent[-1]["method"] == "Page.stopScreencast"



@pytest.mark.parametrize("failure", [None, "mapping", "browser", "transport", "cleanup"])
def test_owned_native_rdp_sequence_never_returns_partial_proof(monkeypatch, failure):
    import asyncio
    import uuid
    from clientflow_runtime import native_rdp_autologin as login
    from clientflow_runtime import native_rdp_browser_exercise as browser
    from clientflow_runtime.native_rdp_input_challenge import FUNCTIONAL_SECONDS, FINAL_SECONDS
    calls=[]
    session, request=str(uuid.uuid4()), str(uuid.uuid4())
    seed="a"*64
    reader, writer, socket=object(), object(), object()

    async def begin(r,w,**kwargs):
        assert (r,w)==(reader,writer)
        assert kwargs=={"session_id":session,"request_id":request,"seed":seed}
        calls.append("mapping")
        if failure=="mapping":
            raise ValueError("mapped receipt absent")
        return {"type":"qualification_mapped"}

    async def exercise(ws,**kwargs):
        assert ws is socket and kwargs["seed"]==seed
        assert 0<kwargs["deadline"]-time.monotonic()<=FUNCTIONAL_SECONDS
        calls.append("browser")
        if failure=="browser":
            raise ValueError("actual browser proof absent")
        return {"presentation":{}, "input":{}}

    async def hold(seconds):
        assert seconds==FINAL_SECONDS
        calls.append("hold")

    async def close():
        calls.append("transport")
        if failure=="transport":
            raise ValueError("transport teardown absent")

    async def finish(r,w,**kwargs):
        assert (r,w)==(reader,writer)
        assert kwargs=={"session_id":session,"request_id":request,
                        "sequence":2,"qualification_seed":seed}
        calls.append("cleanup")
        if failure=="cleanup":
            raise ValueError("root receipt absent")
        return {"type":"finished","cleanup":"verified"}

    monkeypatch.setattr(login,"begin_machine_native_rdp_input",begin)
    monkeypatch.setattr(browser,"exercise_native_functional",exercise)
    monkeypatch.setattr(login.asyncio,"sleep",hold)
    monkeypatch.setattr(login,"finish_managed_native_rdp_login",finish)
    async def run():
        return await login.exercise_owned_machine_native_rdp(reader,writer,
            session_id=session,request_id=request,seed=seed,browser_socket=socket,
            page_url="http://127.0.0.1:1234/fixture",
            viewer_url="http://127.0.0.1:1234/native-rdp/viewer.html",
            source=(640,360),physical_display=(640,360),close_transport=close)
    if failure:
        with pytest.raises(ValueError):
            asyncio.run(run())
    else:
        result=asyncio.run(run())
        assert result["cleaned"]["cleanup"]=="verified"
    expected=["mapping","browser","hold","transport","cleanup"]
    if failure=="mapping":
        expected=["mapping","transport"]
    elif failure=="browser":
        expected=["mapping","browser","transport"]
    elif failure=="transport":
        expected=expected[:-1]
    assert calls==expected


@pytest.mark.parametrize("failure", ["missing_right_pixels", "changed_right_geometry",
    "missing_center_pixels", "changed_center_geometry", "missing_arm_pixels", "changed_arm_geometry"])
def test_pointer_motion_cannot_precede_independent_armed_checkpoint(failure, monkeypatch):
    import asyncio
    from clientflow_runtime import native_rdp_browser_exercise as exercise
    from clientflow_runtime.native_rdp_input_challenge import markers, pointer_arm_marker, pointer_position_markers

    seed = "a" * 64
    geometry = {"left": 0, "top": 0, "width": 640, "height": 360}
    calls = []
    driver = exercise.Exercise(None, page_url="http://127.0.0.1:1234/fixture",
        viewer_url="http://127.0.0.1:1234/native-rdp/viewer.html", source=(640, 360))
    monkeypatch.setattr(exercise,"POINTER_PATH_INTERVAL",0)
    monkeypatch.setattr(exercise,"POINTER_SETTLE_SECONDS",0)

    positions = pointer_position_markers(seed)
    async def see(marker, **kwargs):
        pointer = kwargs.get("pointer_marker")
        calls.append(("see", marker, pointer))
        for target in ("right", "center"):
            if pointer == positions[target]:
                assert kwargs["stable_pointer"] is True
                assert marker == markers(seed)[0]
                if failure == f"missing_{target}_pixels":
                    raise ValueError("Position checkpoint absent")
                if failure == f"changed_{target}_geometry":
                    return {}, {**geometry,"left":1}
        if marker == pointer_arm_marker(seed):
            if failure == "missing_arm_pixels":
                raise ValueError("Armed checkpoint absent")
            return {}, {**geometry, "left": 1}
        assert marker == markers(seed)[0]
        return {}, geometry

    async def focus():
        assert driver.geometry == geometry
        driver._input_focus_context = 1
        calls.append(("focus",))

    async def mouse(kind, point, **kwargs):
        calls.append((kind, point))

    driver.see = see
    driver.handoff_input_focus = focus
    driver.mouse = mouse
    with pytest.raises(ValueError):
        asyncio.run(driver.input(seed))

    def path(start,end):
        return [("mouseMoved",driver.point(geometry,tuple(
            a+(b-a)*i/16 for a,b in zip(start,end,strict=True)))) for i in range(1,17)]

    def settle(target):
        return [("mouseMoved",driver.point(geometry,(target[0]+delta,target[1])))
                for delta in (-.020,.020,-.015,.015,-.010,.010,-.005,0)]

    entry,right,center=(.875,.125),(.75,.5),(.5,.5)
    expected = [("see", markers(seed)[0], positions["idle"]),("focus",),
                ("mouseMoved",driver.point(geometry,entry))]
    expected += path(entry,right)+settle(right)
    expected += [("see", markers(seed)[0], positions["right"])]
    if "right" in failure:
        assert driver.phase == "input_pointer_preposition_pixels"
        assert calls == expected
        return
    expected += path(right,center)+settle(center)
    expected += [("see", markers(seed)[0], positions["center"])]
    if "center" in failure:
        assert driver.phase == "input_pointer_center_pixels"
        assert calls == expected
        return
    expected += [("mousePressed", (320, 180)),("mouseReleased", (320, 180)),
                 ("see", pointer_arm_marker(seed), None)]
    assert driver.phase == "input_pointer_armed_pixels"
    assert calls == expected
