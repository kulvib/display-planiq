"""Disposable Chrome in its own systemd network namespace and service user.

Serve only exact in-memory production assets, a fixed loopback control socket
and one binary socket. No client credential, kiosk profile, external network,
shell, arbitrary URL, screenshot persistence or user impersonation.
"""
import asyncio
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import json
import math
import os
from pathlib import Path
import pwd
import re
import secrets
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import urlsplit
from urllib.request import ProxyHandler,build_opener

from websockets.legacy.client import connect
from websockets.legacy.server import serve

from .browser_document import _rpc,_url_identity,_frame
from .browser_pixels import MAX_BASE64_BYTES
from .livestream_browser_worker import CHROME,resource_ready,trusted_chrome
from .native_rdp_browser_exercise import exercise_native_functional, EXERCISE_PHASES
from .native_rdp_browser_observation import _tree,_clip,EXPRESSION,OBSERVATION_PHASES
from .native_rdp_input_challenge import FINAL_SECONDS,FUNCTIONAL_SECONDS
from .native_rdp_qualification_assets import validate_archive
from .native_rdp_qualification_wire import (Wire,require,validate_header,MAX_MEDIA,
                                             coordinated_value,coordinated_mime,_pairs,_constant)
from .socket_activation import activated_socket


def page_server(bodies,coordinated=None):
    slots=threading.BoundedSemaphore(4)
    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(4)
        def log_message(self,*_args):
            pass
        def do_GET(self):
            if self.path.startswith("/coordinated/"):
                self.serve_coordinated("GET")
            else:
                self.serve_body(True)
        def do_POST(self):
            self.serve_coordinated("POST")
        def do_HEAD(self):
            self.serve_body(False)
        def serve_coordinated(self,method):
            if (coordinated is None or self.headers.get("Host")!=f"localhost:{self.server.server_port}"
                    or self.headers.get("Transfer-Encoding") or self.headers.get("Authorization")
                    or self.headers.get("Cookie") or not slots.acquire(blocking=False)):
                self.send_error(403)
                return
            try:
                if method=="POST":
                    require(self.path=="/coordinated/viewer"
                            and self.headers.get("Origin")==f"http://localhost:{self.server.server_port}"
                            and self.headers.get("Content-Type")=="application/json")
                    length=self.headers.get("Content-Length","")
                    require(length.isascii() and length.isdecimal() and len(length)<=4 and 0<int(length)<=1024)
                    value=json.loads(self.rfile.read(int(length)),object_pairs_hook=_pairs,parse_constant=_constant)
                    require(value.get("operation") in {"heartbeat","leave"} if isinstance(value,dict) else False)
                else:
                    require(self.headers.get("Content-Length","0")=="0")
                    match=re.fullmatch(r"/coordinated/media/(cf-viewer-v3-[a-f0-9]{32}-[a-f0-9]{32})/([a-zA-Z0-9.-]{1,128})",self.path)
                    require(match is not None)
                    value={"operation":"media","viewer_id":match[1],"name":match[2]}
                value=coordinated_value(value)
                raw,mime=coordinated(value)
                require(mime==coordinated_mime(value) and type(raw) is bytes and
                        0<len(raw)<=(MAX_MEDIA if method=="GET" else 1024))
            except Exception:
                self.send_error(503)
                return
            finally:
                slots.release()
            self.send_response(200)
            self.send_header("Content-Type",mime)
            self.send_header("Content-Length",str(len(raw)))
            self.send_header("Cache-Control","no-store")
            self.send_header("Cross-Origin-Resource-Policy","same-origin")
            self.send_header("X-Content-Type-Options","nosniff")
            self.end_headers()
            self.wfile.write(raw)
        def serve_body(self,body):
            if (self.headers.get("Host")!=f"localhost:{self.server.server_port}"
                    or self.headers.get("Transfer-Encoding") or self.headers.get("Content-Length","0")!="0"
                    or self.path not in bodies):
                self.send_error(404)
                return
            value=bodies[self.path]
            mime=("text/html; charset=utf-8" if self.path.endswith(".html") else
                  "application/javascript" if self.path.endswith(".js") else
                  "text/css" if self.path.endswith(".css") else
                  "application/wasm" if self.path.endswith(".wasm") else "application/json")
            self.send_response(200)
            self.send_header("Content-Type",mime)
            self.send_header("Content-Length",str(len(value)))
            self.send_header("Cache-Control","no-store")
            self.send_header("Cross-Origin-Opener-Policy","same-origin")
            self.send_header("Cross-Origin-Embedder-Policy","require-corp")
            self.send_header("Cross-Origin-Resource-Policy","same-origin")
            self.send_header("X-Content-Type-Options","nosniff")
            self.send_header("Referrer-Policy","no-referrer")
            self.send_header("Content-Security-Policy",
                "default-src 'none'; script-src 'self' 'wasm-unsafe-eval'; style-src 'unsafe-inline' 'self'; "
                "img-src 'self' data:; frame-src 'self'; frame-ancestors 'self'; "
                "worker-src 'self' blob:; media-src 'self' blob:; base-uri 'none'; connect-src 'self' "+self.server.ws_origin)
            self.end_headers()
            if body:
                self.wfile.write(value)
    server=ThreadingHTTPServer(("127.0.0.1",0),Handler)
    server.daemon_threads=True
    return server


def local_ticket(ws,ticket):
    values=ws.request_headers.get_all("Sec-WebSocket-Protocol")
    tokens=[token.strip() for value in values for token in value.split(",")]
    return (len(tokens)==len(set(tokens)) and set(tokens) in (
            {"planiq-ws-ticket",ticket},{"binary","planiq-ws-ticket",ticket})
            and ws.subprotocol=="planiq-ws-ticket")

 
STARTUP_PHASES=frozenset({"chrome_launch","debugger_ready","page_navigated","control_open",
    "browser_key","envelope_delivered","rdp_open","relay_ready","first_rdp_bytes",
    "source_geometry","root_mapped","mapped_source_geometry_pending","mapped_source_geometry","exercise_complete","result_sent","stop_received",
    "cdp_closed","browser_retired","profile_removed","relay_closed","http_closed","browser_closed_sent",
    "control_closed","rdp_closed","control_failed","rdp_failed","worker_failed","coordinated_pending",
    "coordinated_budget_pending","coordinated_admit_requested","coordinated_admitted",
    "coordinated_target_created","coordinated_targets_verified","coordinated_tab_activated",
    "coordinated_navigation_complete","coordinated_capability_verified","coordinated_playback_verified",
    "coordinated_short_switch_verified","coordinated_hidden_expiry_verified","coordinated_resumed",
    "coordinated_absolute_expiry_verified","coordinated_restart_verified","coordinated_close_requested",
    "coordinated_closed","coordinated_browser_observed"})


def startup_phase(phase):
    # These are fixed stage names only, never raw browser errors or traffic.
    require(phase in STARTUP_PHASES)
    print("CLIENTFLOW_NATIVE_RDP_BROWSER_PHASE="+phase,file=sys.stderr,flush=True)


def report_exercise_failure(step, observation):
    # Fixed allowlisted codes only: never exception messages, credentials,
    # URL, selectors, geometry values, challenge bits or compositor pixels.
    require(step in EXERCISE_PHASES and observation in OBSERVATION_PHASES)
    print("CLIENTFLOW_NATIVE_RDP_BROWSER_PHASE=exercise_failed step="+step
          +" observation="+observation,file=sys.stderr,flush=True)


class LocalBrowser:
    def __init__(self,wire,header,assets):
        self.wire=wire
        self.header=header
        self.assets=assets
        self.ticket=secrets.token_urlsafe(32)
        self.control_used=False
        self.rdp_used=False
        self.sealed=asyncio.Event()
        self.connected=asyncio.Event()
        self.failed=asyncio.Event()
        self.stopped=asyncio.Event()
        self.mapped=asyncio.get_running_loop().create_future()
        self.input_completed=asyncio.Event()
        self.input_completion_requested=False
        self.completed=False
        self.uplink_lock=asyncio.Lock()
        self.first_packet=False
        self.coordinated_active=False
        self.coordinated_lock=asyncio.Lock()
        self.coordinated_sequence=0
        self.coordinated_pending=None

    @property
    def control_path(self):
        return "/control/"+self.header["session_id"]

    @property
    def rdp_path(self):
        return f"/api/remote-desktop/browser/{self.header['client_id']}/native-rdp/{self.header['session_id']}/ws"

    async def forward_packet(self,frame):
        require(type(frame) is bytes)
        # One ordered boundary: the agent stops consuming RDP bytes after
        # result. Never append a late browser packet behind that message.
        async with self.uplink_lock:
            if self.completed:
                return False
            await self.wire.send(frame)
            return True

    async def coordinated(self,value):
        value=coordinated_value(value)
        async with self.coordinated_lock:
            operation=value["operation"]
            require(self.connected.is_set() and not self.completed and not self.failed.is_set()
                    and self.coordinated_pending is None
                    and (not self.coordinated_active if operation=="admit" else self.coordinated_active))
            self.coordinated_sequence+=1
            ident=self.coordinated_sequence
            future=asyncio.get_running_loop().create_future()
            self.coordinated_pending={"id":ident,"future":future,"value":value,"raw":bytearray()}
            try:
                await self.wire.send({"type":"coordinated_request","id":ident,"value":value})
                result=await asyncio.wait_for(asyncio.shield(future),timeout=7)
            except BaseException:
                # A timed out or cancelled exchange cannot be reused.
                self.failed.set()
                raise
            finally:
                self.coordinated_pending=None
                if not future.done():
                    future.cancel()
            require(result is not None)
            raw,mime=result
            if operation in {"admit","close"}:
                key="admitted" if operation=="admit" else "closed"
                ack=json.loads(raw,object_pairs_hook=_pairs,parse_constant=_constant)
                require(isinstance(ack,dict) and set(ack)=={key} and ack[key] is True)
                self.coordinated_active=operation=="admit"
            return raw,mime

    def coordinated_reply(self,frame):
        pending=self.coordinated_pending
        require(pending is not None and not pending["future"].done())
        if isinstance(frame,tuple):
            require(len(frame)==2 and frame[0]==b"M" and type(frame[1]) is bytes
                    and "size" in pending and len(pending["raw"])+len(frame[1])<=pending["size"])
            pending["raw"].extend(frame[1])
            if len(pending["raw"])==pending["size"]:
                pending["future"].set_result((bytes(pending["raw"]),pending["mime"]))
        else:
            require(type(frame.get("id")) is int and frame["id"]==pending["id"] and "size" not in pending)
            if frame.get("type")=="coordinated_error":
                require(set(frame)=={"type","id"})
                pending["future"].set_result(None)
                return
            require(set(frame)=={"type","id","size","mime"} and frame["type"]=="coordinated_response"
                    and type(frame["size"]) is int and 0<frame["size"]<=(
                        MAX_MEDIA if pending["value"]["operation"]=="media" else 1024)
                    and frame["mime"]==coordinated_mime(pending["value"]))
            pending.update(size=frame["size"],mime=frame["mime"])

    async def complete_input(self):
        require(self.mapped.done() and not self.input_completion_requested
                and not self.failed.is_set() and not self.completed)
        self.mapped.result()
        self.input_completion_requested=True
        await self.wire.send({"type":"qualification_complete"})
        await self.wait(self.input_completed.wait(),15)

    async def publish_result(self,result):
        async with self.uplink_lock:
            require(not self.completed and not self.failed.is_set()
                    and not self.coordinated_active and self.coordinated_pending is None)
            self.completed=True
            await self.wire.send({"type":"result","browser":result})
        startup_phase("result_sent")

    async def handle(self,ws,path):
        if not local_ticket(ws,self.ticket):
            await ws.close(code=1008)
            return
        try:
            if path==self.control_path and not self.control_used:
                self.control_used=True
                startup_phase("control_open")
                raw=await asyncio.wait_for(ws.recv(),timeout=10)
                require(isinstance(raw,str) and len(raw)<=8192)
                key=json.loads(raw)
                require(isinstance(key,dict) and set(key)=={"type","request_id","public_key","managed"}
                        and key["type"]=="native_rdp_autologin_request" and key["managed"] is True
                        and key["request_id"]==self.header["request_id"]
                        and isinstance(key["public_key"],str) and re.fullmatch(r"[A-Za-z0-9_-]{87}",key["public_key"]))
                startup_phase("browser_key")
                await self.wire.send({"type":"public_key","public_key":key["public_key"]})
                envelope=await self.wire.expect("envelope",("envelope",),timeout=170)
                self.sealed.set()
                await ws.send(json.dumps({"type":"native_rdp_autologin_envelope",
                    "request_id":self.header["request_id"],"envelope":envelope["envelope"]},separators=(",",":")))
                startup_phase("envelope_delivered")
                await ws.wait_closed()
                if not self.completed:
                    startup_phase("control_closed")
                    self.failed.set()
            elif path==self.rdp_path and self.sealed.is_set() and not self.rdp_used:
                self.rdp_used=True
                startup_phase("rdp_open")
                await self.wire.send({"type":"open"})
                await self.wire.expect("ready",timeout=25)
                self.connected.set()
                startup_phase("relay_ready")

                async def up():
                    async for frame in ws:
                        if not await self.forward_packet(frame):
                            return
                        if not self.first_packet:
                            self.first_packet=True
                            startup_phase("first_rdp_bytes")

                async def down():
                    while True:
                        frame=await self.wire.recv()
                        if type(frame) is bytes:
                            # Already-in-flight relay data may precede the
                            # ordered stop. The exercise is over; do not
                            # deliver more data to the retiring browser.
                            if not self.completed:
                                await ws.send(frame)
                        elif isinstance(frame,tuple) or (isinstance(frame,dict) and
                                frame.get("type") in {"coordinated_response","coordinated_error"}):
                            self.coordinated_reply(frame)
                        elif isinstance(frame,dict) and set(frame)=={"type","deadline"} and frame["type"]=="mapped":
                            require(not self.mapped.done() and type(frame["deadline"]) in (int,float)
                                    and 0<frame["deadline"]-time.monotonic()<=FUNCTIONAL_SECONDS)
                            self.mapped.set_result(frame["deadline"])
                        elif frame=={"type":"qualification_completed"}:
                            require(self.input_completion_requested and not self.input_completed.is_set()
                                    and self.mapped.done() and not self.completed)
                            self.input_completed.set()
                        else:
                            require(frame=={"type":"stop"} and self.completed)
                            self.stopped.set()
                            startup_phase("stop_received")
                            return
                uplink=asyncio.create_task(up())
                downlink=asyncio.create_task(down())
                tasks=[uplink,downlink]
                try:
                    done,_=await asyncio.wait(tasks,return_when=asyncio.FIRST_COMPLETED)
                    for task in done:
                        task.result()
                    # A clean uplink end after result is expected. Keep the
                    # sole wire reader alive for the exact stop handshake.
                    if self.completed and not self.stopped.is_set() and downlink not in done:
                        await downlink
                    if not self.stopped.is_set():
                        startup_phase("rdp_closed")
                    require(self.stopped.is_set())
                finally:
                    for task in tasks:
                        if not task.done():
                            task.cancel()
                    await asyncio.gather(*tasks,return_exceptions=True)
            else:
                await ws.close(code=1008)
        except asyncio.CancelledError:
            raise
        except Exception:
            startup_phase("control_failed" if path==self.control_path else "rdp_failed")
            self.failed.set()
            await ws.close(code=1011)

    async def wait(self,awaitable,timeout):
        task=asyncio.ensure_future(awaitable)
        fail=asyncio.create_task(self.failed.wait())
        try:
            done,_=await asyncio.wait((task,fail),timeout=timeout,return_when=asyncio.FIRST_COMPLETED)
            require(done=={task} and not self.failed.is_set())
            return task.result()
        finally:
            for item in (task,fail):
                if not item.done():
                    item.cancel()
            await asyncio.gather(task,fail,return_exceptions=True)


class BrowserStartupPending(ValueError):
    """Fixed diagnostic codes only; never expose profile, URL or CDP content."""


def cdp_target(profile,page_url):
    try:
        data=(profile/"DevToolsActivePort").read_text(encoding="ascii").splitlines()
    except OSError:
        raise BrowserStartupPending("debug_port_pending") from None
    try:
        port=int(data[0])
        require(0<port<=65535)
    except (ValueError,IndexError):
        raise BrowserStartupPending("debug_port_invalid") from None
    opener=build_opener(ProxyHandler({}))
    try:
        with opener.open(f"http://127.0.0.1:{port}/json/list",timeout=1) as response:
            raw=response.read(65537)
    except OSError:
        raise BrowserStartupPending("debug_http_pending") from None
    try:
        require(len(raw)<=65536)
        targets=json.loads(raw)
        require(isinstance(targets,list) and all(isinstance(t,dict) for t in targets))
    except (ValueError,TypeError):
        raise BrowserStartupPending("debug_targets_invalid") from None
    pages=[target for target in targets if target.get("type")=="page"]
    if len(pages)!=1:
        raise BrowserStartupPending("debug_page_count")
    page=pages[0]
    if page.get("url")!=page_url:
        raise BrowserStartupPending("debug_page_url")
    try:
        value=page["webSocketDebuggerUrl"]
        url=urlsplit(value)
        require(url.scheme=="ws" and url.hostname=="127.0.0.1" and url.port==port
                and not url.username and not url.password and not url.query and not url.fragment
                and isinstance(page["id"],str) and 0<len(page["id"])<=128
                and url.path=="/devtools/page/"+page["id"])
    except (ValueError,TypeError,KeyError):
        raise BrowserStartupPending("debug_socket_invalid") from None
    return value


async def wait_cdp(process,profile,page_url,*,startup_timeout=35):
    require(type(startup_timeout) is int and 1<=startup_timeout<=90)
    deadline=time.monotonic()+startup_timeout
    phase="debug_port_pending"
    while process.poll() is None and time.monotonic()<deadline:
        try:
            return await asyncio.to_thread(cdp_target,profile,page_url)
        except BrowserStartupPending as exc:
            phase=str(exc)
            await asyncio.sleep(.2)
    if process.poll() is not None:
        phase="browser_exited"
    raise RuntimeError("Owned browser page unavailable: "+phase)


async def navigate_owned_page(ws,page_url):
    # Only the single fresh about:blank page of our disposable browser.
    # No navigation authority is accepted from a remote message.
    parsed=urlsplit(page_url)
    require(parsed.scheme=="http" and parsed.hostname=="localhost"
            and parsed.port is not None and not parsed.username and not parsed.password
            and parsed.path=="/qualification.html" and not parsed.query and not parsed.fragment)
    before=(await _rpc(ws,1,"Page.getFrameTree"))["frameTree"]
    blank=before["frame"]
    require(blank.get("url")=="about:blank" and not blank.get("parentId")
            and not blank.get("unreachableUrl") and not before.get("childFrames")
            and isinstance(blank.get("id"),str) and bool(blank["id"]))
    result=await _rpc(ws,2,"Page.navigate",{"url":page_url})
    require(not result.get("errorText") and not result.get("isDownload")
            and result.get("frameId")==blank["id"]
            and isinstance(result.get("loaderId"),str) and bool(result["loaderId"]))
    # The caller independently enumerates the exact committed target again.
    return blank["id"],result["loaderId"]


async def confirm_owned_page(ws,page_url,identity):
    frame=await _rpc(ws,3,"Page.getFrameTree")
    require(_frame(frame)==(*identity,_url_identity(page_url)))


async def source_geometry(ws,page_url,viewer_url,*,identity,expected_tree=None,settle_seconds=20,expected_source=None):
    """Fence the physical mapping to an already stable, fully visible fit.

    Transport-ready is not a negotiated framebuffer or proof of a paint.
    Keep the already navigated outer identity and the first complete viewer
    tree, and validate the same geometry contract used after root mapping.
    The actual marker is still required independently by the exercise.
    """
    require(type(settle_seconds) in (int,float) and 0<settle_seconds<=20)
    deadline=time.monotonic()+settle_seconds
    ident=10
    tree_anchor=expected_tree
    previous=None
    async def rpc(method,params=None):
        nonlocal ident
        ident+=1
        return await asyncio.wait_for(_rpc(ws,ident,method,params),timeout=2)
    while time.monotonic()<deadline:
        frame_result=await rpc("Page.getFrameTree")
        require(_frame(frame_result)==(*identity,_url_identity(page_url)))
        try:
            tree=_tree(frame_result,_url_identity(page_url),viewer_url)
        except (ValueError,TypeError,KeyError):
            if tree_anchor is not None:
                raise
            previous=None
            await asyncio.sleep(.15)
            continue
        require(tree_anchor is None or tree_anchor==tree)
        tree_anchor=tree
        try:
            world=await rpc("Page.createIsolatedWorld",{"frameId":tree[0][0],
                                                       "worldName":"clientflow-rdp-ready"})
            context=world["executionContextId"]
            require(type(context) is int and context>0)
            reply=await rpc("Runtime.evaluate",{"expression":EXPRESSION,"contextId":context,
                "returnByValue":True,"silent":True,"awaitPromise":False})
            value=reply.get("result",{}).get("value")
            require("exceptionDetails" not in reply and isinstance(value,dict))
            source=(value.get("source_width"),value.get("source_height"))
            # After root mapping the authenticated physical display identity
            # is independent of the canvas. A stable placeholder is not proof.
            require(expected_source is None or source == expected_source)
            metrics=await rpc("Page.getLayoutMetrics")
            clip=_clip(value,metrics,source,expected_fullscreen=False)
            # Do not spend the physical challenge lifetime on a browser that
            # cannot subsequently display the entire native-size framebuffer.
            require(source[0]<=value["viewport_width"] and source[1]<=value["viewport_height"])
        except (ValueError,TypeError,KeyError):
            previous=None
            await asyncio.sleep(.15)
            continue
        require(_tree(await rpc("Page.getFrameTree"),_url_identity(page_url),viewer_url)==tree)
        candidate=(tree,source,value,clip)
        if candidate==previous:
            return source,tree
        previous=candidate
        await asyncio.sleep(.15)
    raise RuntimeError("Stable complete RDP canvas not available")


async def mapped_source_geometry(ws,page_url,viewer_url,*,identity,tree,initial_source,deadline,physical_display):
    """One final source anchor after authenticated mapping, before any proof.

    GNOME/FreeRDP can negotiate a different framebuffer during root mapping.
    The initial fit is an admission/resource check, not pixel evidence. The
    original document tree cannot change; the source is frozen for every
    subsequent marker, presentation, input and coordinated media observation.
    Consume the existing physical deadline, never extend the mapping lease.
    """
    remaining=min(4,deadline-time.monotonic())
    require(remaining>0)
    source,confirmed=await asyncio.wait_for(
        source_geometry(ws,page_url,viewer_url,identity=identity,
                        expected_tree=tree,settle_seconds=remaining,expected_source=physical_display),
        timeout=remaining)
    require(confirmed==tree and source==physical_display and time.monotonic()<deadline)
    # Both sizes passed the bounded integer geometry contract. No content.
    print("CLIENTFLOW_NATIVE_RDP_MAPPED_GEOMETRY="
          f"{initial_source[0]}x{initial_source[1]}->{source[0]}x{source[1]}",
          file=sys.stderr,flush=True)
    return source


# Two real tabs in the same disposable Chrome, after independently verified
# physical input completion. No root lease extension.
COORDINATED_BROWSER_SECONDS=215
# Keep time for lane closure, browser retirement and sending root finish.
COORDINATED_RETIRE_RESERVE=30


def coordinated_budget(deadline,now):
    return deadline-now >= COORDINATED_BROWSER_SECONDS+COORDINATED_RETIRE_RESERVE
COORDINATED_PLAYBACK_EXPRESSION="""new Promise(resolve=>{
    const v=document.getElementById("coordinated-video");
    if(!v||document.visibilityState!=="visible"||v.paused||!v.videoWidth||!v.videoHeight||
       getComputedStyle(v).objectFit!=="contain"){resolve(null);return;}
    let first=null;
    const timer=setTimeout(()=>resolve(null),4000);
    function check(_now,m){
      if(!first){first=m;v.requestVideoFrameCallback(check);return;}
      if(m.mediaTime>first.mediaTime&&m.presentedFrames>first.presentedFrames){
        clearTimeout(timer);
        resolve(document.visibilityState==="visible"&&!v.paused?
            {width:v.videoWidth,height:v.videoHeight}:null);
      }else v.requestVideoFrameCallback(check);
    }
    v.requestVideoFrameCallback(check);
})"""

COORDINATED_STATE_EXPRESSION="""(()=>{const e=document.querySelector('[data-testid="coordinated-livestream"]');
  return e?{phase:e.dataset.phase,id:e.dataset.viewerId,generation:e.dataset.generationId}:null;})()"""
COORDINATED_DIAGNOSTIC_EXPRESSION="""(()=>{
    const e=document.querySelector('[data-testid="coordinated-livestream"]');
    const v=document.getElementById("coordinated-video");
    return {phase:e?.dataset.phase||"missing",visible:document.visibilityState==="visible",
        isolated:window.crossOriginIsolated===true,video:!!v,
        h264:typeof MediaSource!=="undefined"&&MediaSource.isTypeSupported('video/mp4; codecs="avc1.42E01E"'),
        media_error:v?.error?.code||0,ready_state:v?.readyState??0,
        has_generation:!!e?.dataset.generationId};
})()"""


def coordinated_diagnostic(value):
    """Fixed bounded diagnostic fields, never page text or media identities."""
    if not isinstance(value,dict):
        value={}
    phase=value.get("phase")
    result={"phase":phase if isinstance(phase,str) and phase in {
        "missing","waiting","playing","failed","inactive","expired"} else "unknown"}
    for key in ("visible","isolated","video","h264","has_generation"):
        result[key]=value.get(key) if type(value.get(key)) is bool else None
    for key in ("media_error","ready_state"):
        item=value.get(key)
        result[key]=item if type(item) is int and 0<=item<=4 else None
    return result
COORDINATED_RESTART_EXPRESSION="""(()=>{const b=document.querySelector('[data-testid="desktop-livestream-restart"]');
    const c=document.querySelector("canvas[aria-hidden=true]"),v=document.getElementById("coordinated-video");
    if(!b||b.disabled||b.innerText.trim()!=="Start livestream"||!c||!v||!v.paused||v.getAttribute("src"))return null;
    const r=b.getBoundingClientRect();return {x:r.x+r.width/2,y:r.y+r.height/2,width:c.width,height:c.height};})()"""


def coordinated_target_pair(targets,port,rd_id,ls_id,rd_url,ls_url):
    require(type(port) is int and 0<port<=65535 and isinstance(targets,list)
            and all(isinstance(t,dict) for t in targets)
            and rd_id!=ls_id and all(isinstance(x,str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}",x)
                                    for x in (rd_id,ls_id)))
    pages=[target for target in targets if target.get("type")=="page"]
    require(len(pages)==2 and {p.get("id") for p in pages}=={rd_id,ls_id})
    result={}
    for page in pages:
        ident=page["id"]
        require(page.get("url")== (rd_url if ident==rd_id else ls_url))
        raw=page["webSocketDebuggerUrl"]
        require(raw==f"ws://127.0.0.1:{port}/devtools/page/{ident}")
        result[ident]=raw
    return result[ls_id]


def coordinated_targets(port,rd_id,ls_id,rd_url,ls_url):
    opener=build_opener(ProxyHandler({}))
    with opener.open(f"http://127.0.0.1:{port}/json/list",timeout=1) as response:
        raw=response.read(65537)
    require(len(raw)<=65536)
    return coordinated_target_pair(json.loads(raw),port,rd_id,ls_id,rd_url,ls_url)


def coordinated_playing(value,previous=None):
    if not isinstance(value,dict) or value.get("phase")!="playing":
        return None
    require(set(value)=={"phase","id","generation"})
    viewer,generation=value["id"],value["generation"]
    coordinated_value({"operation":"media","viewer_id":viewer,"name":"index.m3u8"})
    from .native_rdp_qualification_wire import canonical_uuid
    require(canonical_uuid(generation))
    return None if viewer==previous else (viewer,generation)


def coordinated_root(viewer):
    coordinated_value({"operation":"media","viewer_id":viewer,"name":"index.m3u8"})
    return viewer.rsplit("-",1)[0].split("-")[-1]


def short_hidden_bounds_ms(hide_started, hidden_observed, show_started, visible_observed):
    """Conservative bracket of actual CDP visibility, not command duration."""
    stamps = (hide_started, hidden_observed, show_started, visible_observed)
    require(all(type(v) in (int, float) and math.isfinite(v) for v in stamps)
            and 0 <= hide_started <= hidden_observed <= show_started <= visible_observed)
    minimum = math.floor((show_started-hidden_observed)*1000)
    maximum = math.ceil((visible_observed-hide_started)*1000)
    require(27000 <= minimum <= maximum < 30000)
    return {"minimum": minimum, "maximum": maximum}


async def coordinated_browser_exercise(rd,*,profile,rd_url,rd_identity,viewer_url,rd_source,rd_tree,physical,retire_viewer):
    """Observe actual CDP tab switches, decoded video and restart in owned Chrome.

    Returns compact local observations only, not a physical PASS or authority.
    The caller must already have admitted the authenticated server viewer lane
    after independent input completion and must close it before the result.
    """
    parsed=urlsplit(rd_url)
    require(parsed.scheme=="http" and parsed.hostname=="localhost" and parsed.port
            and parsed.path=="/qualification.html" and not parsed.query and not parsed.fragment
            and not parsed.username and not parsed.password)
    ls_url=f"http://localhost:{parsed.port}/coordinated-livestream.html"
    port=int((profile/"DevToolsActivePort").read_text(encoding="ascii").splitlines()[0])
    require(0<port<=65535)
    ident=1000

    async def rpc(peer,method,params=None,timeout=3):
        nonlocal ident
        ident+=1
        return await asyncio.wait_for(_rpc(peer,ident,method,params),timeout=timeout)

    async def evaluate(peer,expression,*,await_promise=False):
        result=await rpc(peer,"Runtime.evaluate",{"expression":expression,"returnByValue":True,
            "silent":True,"awaitPromise":await_promise},timeout=6 if await_promise else 3)
        require("exceptionDetails" not in result)
        return result.get("result",{}).get("value")

    async def until(check,seconds):
        end=time.monotonic()+seconds
        while time.monotonic()<end:
            value=await check()
            if value:
                return value
            await asyncio.sleep(.1)
        raise ValueError("Coordinated browser observation deadline")

    async def visible(peer,expected):
        return await evaluate(peer,"document.visibilityState")==expected

    async def rd_geometry():
        source,tree=await source_geometry(rd,rd_url,viewer_url,identity=rd_identity)
        require(source==rd_source and tree==rd_tree)

    async def playing(peer,previous=None):
        async def sample():
            return coordinated_playing(await evaluate(peer,COORDINATED_STATE_EXPRESSION),previous)
        try:
            value=await until(sample,22)
            geometry=await evaluate(peer,COORDINATED_PLAYBACK_EXPRESSION,await_promise=True)
        except (ValueError,RuntimeError,asyncio.TimeoutError):
            try:
                diagnostic=coordinated_diagnostic(await evaluate(peer,COORDINATED_DIAGNOSTIC_EXPRESSION))
            except Exception:
                diagnostic=coordinated_diagnostic(None)
            print("CLIENTFLOW_NATIVE_RDP_COORDINATED_PLAYBACK_PENDING="+
                  json.dumps(diagnostic,sort_keys=True,separators=(",",":")),file=sys.stderr,flush=True)
            raise
        require(isinstance(geometry,dict) and set(geometry)=={"width","height"}
                and all(type(v) is int and 16<=v<=8192 for v in geometry.values())
                and abs(geometry["width"]*physical[1]-geometry["height"]*physical[0])
                    <=max(physical)*4)
        return value,(geometry["width"],geometry["height"])

    async def state_phase(peer,phase):
        value=await evaluate(peer,COORDINATED_STATE_EXPRESSION)
        return isinstance(value,dict) and value.get("phase")==phase

    async with asyncio.timeout(COORDINATED_BROWSER_SECONDS):
        info=(await rpc(rd,"Target.getTargetInfo"))["targetInfo"]
        rd_id=info["targetId"]
        require(info["type"]=="page" and info["url"]==rd_url)
        ls_id=(await rpc(rd,"Target.createTarget",{"url":"about:blank","background":True}))["targetId"]
        require(isinstance(ls_id,str) and ls_id!=rd_id)
        try:
            startup_phase("coordinated_target_created")
            async def lookup():
                try:
                    return await asyncio.to_thread(coordinated_targets,port,rd_id,ls_id,rd_url,"about:blank")
                except (ValueError,OSError,KeyError):
                    return None
            socket_url=await until(lookup,5)
            startup_phase("coordinated_targets_verified")
            async with connect(socket_url,open_timeout=2,close_timeout=1,max_size=65536) as ls:
                async def activate(peer,target,other):
                    await rpc(peer,"Target.activateTarget",{"targetId":target})
                    await until(lambda:visible(peer,"visible"),5)
                    await until(lambda:visible(other,"hidden"),5)

                await activate(ls,ls_id,rd)
                startup_phase("coordinated_tab_activated")
                before=(await rpc(ls,"Page.getFrameTree"))["frameTree"]
                require(before["frame"]["url"]=="about:blank" and not before.get("childFrames"))
                started=time.monotonic()
                nav=await rpc(ls,"Page.navigate",{"url":ls_url})
                require(not nav.get("errorText") and not nav.get("isDownload")
                        and nav["frameId"]==before["frame"]["id"] and nav.get("loaderId"))
                ls_identity=(nav["frameId"],nav["loaderId"],_url_identity(ls_url))
                startup_phase("coordinated_navigation_complete")
                # Probe actual codec and isolation support before waiting for
                # playback. Browser startup alone proves neither.
                async def capability():
                    value=coordinated_diagnostic(await evaluate(ls,COORDINATED_DIAGNOSTIC_EXPRESSION))
                    if value["video"] is True:
                        return value
                    return None
                capabilities=await until(capability,5)
                if not all(capabilities[key] is True for key in ("visible","isolated","h264")):
                    print("CLIENTFLOW_NATIVE_RDP_COORDINATED_CAPABILITY_PENDING="+
                          json.dumps(capabilities,sort_keys=True,separators=(",",":")),file=sys.stderr,flush=True)
                    raise ValueError("Coordinated browser lacks required media capability")
                startup_phase("coordinated_capability_verified")
                (root,generation),geometry=await playing(ls)
                require(_frame(await rpc(ls,"Page.getFrameTree"))==ls_identity
                        and coordinated_root(root)==root.rsplit("-",1)[1])
                await asyncio.to_thread(coordinated_targets,port,rd_id,ls_id,rd_url,ls_url)
                startup_phase("coordinated_playback_verified")

                hide_started=time.monotonic()
                await activate(rd,rd_id,ls)
                hidden_observed=time.monotonic()
                await rd_geometry()
                await asyncio.sleep(max(0,hidden_observed+27.1-time.monotonic()))
                show_started=time.monotonic()
                await activate(ls,ls_id,rd)
                visible_observed=time.monotonic()
                short_bounds=short_hidden_bounds_ms(
                    hide_started,hidden_observed,show_started,visible_observed)
                (same,same_generation),same_geometry=await playing(ls)
                require((same,same_generation,same_geometry)==(root,generation,geometry)
                        and _frame(await rpc(ls,"Page.getFrameTree"))==ls_identity)
                startup_phase("coordinated_short_switch_verified")

                hidden=time.monotonic()
                await activate(rd,rd_id,ls)
                await rd_geometry()
                await until(lambda:state_phase(ls,"inactive"),37)
                long_ms=round((time.monotonic()-hidden)*1000)
                require(29000<=long_ms<=37000)
                startup_phase("coordinated_hidden_expiry_verified")
                await activate(ls,ls_id,rd)
                (child,child_generation),child_geometry=await playing(ls,root)
                require(coordinated_root(child)==coordinated_root(root) and child_geometry==geometry
                        and _frame(await rpc(ls,"Page.getFrameTree"))==ls_identity)
                startup_phase("coordinated_resumed")
                await until(lambda:state_phase(ls,"expired"),185)
                absolute_ms=round((time.monotonic()-started)*1000)
                require(177000<=absolute_ms<=185000)
                startup_phase("coordinated_absolute_expiry_verified")
                button=await evaluate(ls,COORDINATED_RESTART_EXPRESSION)
                require(isinstance(button,dict) and set(button)=={"x","y","width","height"}
                        and (button["width"],button["height"])==geometry
                        and all(type(button[k]) in (int,float) and 0<=button[k]<=16384 for k in ("x","y")))
                point={k:button[k] for k in ("x","y")}
                await rpc(ls,"Input.dispatchMouseEvent",{"type":"mouseMoved",**point})
                await rpc(ls,"Input.dispatchMouseEvent",{"type":"mousePressed",**point,
                    "button":"left","buttons":1,"clickCount":1})
                await rpc(ls,"Input.dispatchMouseEvent",{"type":"mouseReleased",**point,
                    "button":"left","buttons":0,"clickCount":1})
                (restart,restart_generation),restart_geometry=await playing(ls,child)
                require(coordinated_root(restart)!=coordinated_root(root)
                        and coordinated_root(restart)==restart.rsplit("-",1)[1] and restart_geometry==geometry
                        and _frame(await rpc(ls,"Page.getFrameTree"))==ls_identity)
                startup_phase("coordinated_restart_verified")
                # Retire the machine viewer before hiding the restarted tab.
                # Otherwise the browser emits an extra hidden transition.
                await retire_viewer()
                await activate(rd,rd_id,ls)
                await rd_geometry()
                return {"schema_version":2,"root":root,"child":child,"restart":restart,
                    "generations":[generation,child_generation,restart_generation],
                    "video_geometry":{"width":geometry[0],"height":geometry[1]},
                    "short_hidden_ms":short_bounds["maximum"],"short_hidden_bounds_ms":short_bounds,
                    "long_hidden_ms":long_ms,"absolute_ms":absolute_ms}
        finally:
            # Close only the tab created by this routine, then restore owned RD.
            await rpc(rd,"Target.closeTarget",{"targetId":ls_id})
            await rpc(rd,"Target.activateTarget",{"targetId":rd_id})


def retire(process):
    try:
        os.killpg(process.pid,signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=3)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid,signal.SIGKILL)
        process.wait(timeout=2)
    deadline=time.monotonic()+2
    while time.monotonic()<deadline:
        try:
            os.killpg(process.pid,0)
        except ProcessLookupError:
            return
        try:
            os.killpg(process.pid,signal.SIGKILL)
        except ProcessLookupError:
            return
        time.sleep(.05)
    raise RuntimeError("Browser process group retirement unverified")


async def run_browser(wire,header,assets,*,startup_timeout=35):
    require(type(startup_timeout) is int and 1<=startup_timeout<=90)
    require(resource_ready())
    chrome=trusted_chrome(CHROME)
    physical=(header["physical_display"]["width"],header["physical_display"]["height"])
    width,height=physical[0]+320,physical[1]+360
    require(width*height<=32*1024*1024)
    local=LocalBrowser(wire,header,assets)
    bodies={"/"+key:value for key,value in assets.items()}
    loop=asyncio.get_running_loop()

    def coordinated_http(value):
        request=asyncio.run_coroutine_threadsafe(local.coordinated(value),loop)
        try:
            return request.result(timeout=8)
        except BaseException:
            request.cancel()
            raise

    server=page_server(bodies,coordinated_http)
    origin=f"http://localhost:{server.server_port}"
    thread=None
    try:
        async with serve(local.handle,"127.0.0.1",0,origins=[origin],
                subprotocols=["planiq-ws-ticket"],max_size=65536,max_queue=4,
                compression=None,close_timeout=1) as relay:
            ws_origin=f"ws://localhost:{relay.sockets[0].getsockname()[1]}"
            server.ws_origin=ws_origin
            bodies["/job.json"]=json.dumps({"client_id":header["client_id"],"session_id":header["session_id"],
                "request_id":header["request_id"],"physical_display":header["physical_display"],
                "ticket":local.ticket,"control_url":ws_origin+local.control_path,
                "tunnel_url":ws_origin+local.rdp_path},separators=(",",":")).encode("ascii")
            thread=threading.Thread(target=server.serve_forever,daemon=True)
            thread.start()
            with tempfile.TemporaryDirectory(prefix="clientflow-native-rdp-") as directory:
                root=Path(directory)
                for name in ("config","cache","data","home"):
                    (root/name).mkdir(mode=0o700)
                profile=root/"profile"
                environment={"PATH":"/usr/bin:/bin","LANG":"C.UTF-8","HOME":str(root/"home"),
                    "XDG_CONFIG_HOME":str(root/"config"),"XDG_CACHE_HOME":str(root/"cache"),
                    "XDG_DATA_HOME":str(root/"data")}
                page_url=origin+"/qualification.html"
                viewer_url=origin+"/native-rdp/viewer.html"
                startup_phase("chrome_launch")
                process=subprocess.Popen([str(chrome),"--headless=new","--disable-gpu",
                    "--disable-dev-shm-usage","--disable-background-networking","--disable-component-update",
                    "--disable-sync","--disable-breakpad","--no-first-run","--no-default-browser-check",
                    f"--window-size={width},{height}","--remote-debugging-address=127.0.0.1",
                    "--remote-debugging-port=0",f"--user-data-dir={profile}","about:blank"],
                    stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                    env=environment,start_new_session=True,close_fds=True)
                try:
                    started=time.monotonic()
                    socket_url=await local.wait(wait_cdp(process,profile,"about:blank",
                        startup_timeout=startup_timeout),startup_timeout+2)
                    startup_phase("debugger_ready")
                    async with connect(socket_url,open_timeout=2,close_timeout=1,
                                       max_size=MAX_BASE64_BYTES+65536) as ws:
                        identity=await local.wait(navigate_owned_page(ws,page_url),10)
                        remaining=max(1,min(90,int(startup_timeout-(time.monotonic()-started))))
                        committed=await local.wait(wait_cdp(process,profile,page_url,
                            startup_timeout=remaining),remaining+2)
                        require(committed==socket_url)
                        await local.wait(confirm_owned_page(ws,page_url,identity),5)
                        startup_phase("page_navigated")
                        await local.wait(local.connected.wait(),190)
                        source,tree=await local.wait(source_geometry(ws,page_url,viewer_url,identity=identity),22)
                        startup_phase("source_geometry")
                        await wire.send({"type":"begin"})
                        deadline=await local.wait(local.mapped,12)
                        startup_phase("root_mapped")
                        startup_phase("mapped_source_geometry_pending")
                        source=await local.wait(mapped_source_geometry(
                            ws,page_url,viewer_url,identity=identity,tree=tree,
                            initial_source=source,deadline=deadline,physical_display=physical),
                            max(0,deadline-time.monotonic()))
                        startup_phase("mapped_source_geometry")
                        result=await local.wait(exercise_native_functional(ws,page_url=page_url,
                            viewer_url=viewer_url,source=source,seed=header["seed"],
                            physical_display=physical,deadline=deadline,
                            diagnostic=report_exercise_failure,expected_tree=tree),max(0,deadline-time.monotonic()))
                        startup_phase("exercise_complete")
                        await asyncio.sleep(FINAL_SECONDS)
                        await local.complete_input()
                        if coordinated_budget(header["deadline"],time.monotonic()):
                            async def retire_viewer():
                                if local.coordinated_active:
                                    startup_phase("coordinated_close_requested")
                                    await local.coordinated({"operation":"close"})
                                    startup_phase("coordinated_closed")
                            try:
                                startup_phase("coordinated_admit_requested")
                                await local.coordinated({"operation":"admit"})
                                startup_phase("coordinated_admitted")
                                receipt=await local.wait(coordinated_browser_exercise(ws,
                                    profile=profile,rd_url=page_url,rd_identity=identity,
                                    viewer_url=viewer_url,rd_source=source,rd_tree=tree,physical=physical,
                                    retire_viewer=retire_viewer),COORDINATED_BROWSER_SECONDS+2)
                                result["coordinated"]=receipt
                                startup_phase("coordinated_browser_observed")
                            except (Exception,asyncio.TimeoutError):
                                # A missing optional media observation does not fabricate a
                                # receipt. Broken RD or uncertain cleanup still fail closed.
                                startup_phase("coordinated_pending")
                            finally:
                                await retire_viewer()
                        else:
                            startup_phase("coordinated_budget_pending")
                        await local.publish_result(result)
                        await local.wait(local.stopped.wait(),12)
                    startup_phase("cdp_closed")
                finally:
                    await asyncio.to_thread(retire,process)
                    startup_phase("browser_retired")
            startup_phase("profile_removed")
        startup_phase("relay_closed")
    finally:
        if thread is not None:
            await asyncio.to_thread(server.shutdown)
            thread.join(timeout=2)
            require(not thread.is_alive())
        server.server_close()
        startup_phase("http_closed")
    await wire.send({"type":"browser_closed"})
    startup_phase("browser_closed_sent")


async def accept_job(server):
    server.setblocking(False)
    connection,_=await asyncio.wait_for(asyncio.get_running_loop().sock_accept(server),timeout=10)
    try:
        uid=struct.unpack("3i",connection.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))[1]
        require(uid==pwd.getpwnam("clientflow-remote-desktop-agent").pw_uid)
        reader,writer=await asyncio.open_connection(sock=connection)
    except BaseException:
        connection.close()
        raise
    wire=Wire(reader,writer)
    try:
        header=validate_header(await wire.expect("job",("client_id","session_id","request_id","seed",
            "physical_display","asset_size","asset_sha256","deadline"),timeout=5))
        async with asyncio.timeout_at(header["deadline"]):
            raw=await asyncio.wait_for(reader.readexactly(header["asset_size"]),timeout=25)
            assets=validate_archive(raw,size=header["asset_size"],sha256=header["asset_sha256"])
            del raw
            await run_browser(wire,header,assets)
    finally:
        await wire.close()


def main():
    with activated_socket() as server:
        try:
            asyncio.run(accept_job(server))
        except Exception:
            # Intentionally do not log URL, challenge, sealed envelope or pixels.
            startup_phase("worker_failed")
            return 1
    return 0


if __name__=="__main__":
    raise SystemExit(main())
