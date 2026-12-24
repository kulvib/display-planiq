"""Mandatory CI proof of the exact built production RDP view and local worker.

The real Chromium, production React entry, root ECDH sealer and pinned WASM
must generate actual RDP negotiation bytes over the real local WebSocket.
Only the root authorization and credentials are synthetic. No external
network, real GNOME login, machine deployment, release PASS or secret logging.
"""
import argparse
import bisect
from collections import deque
import asyncio
from contextlib import contextmanager, ExitStack
from datetime import datetime, timedelta, timezone
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import ssl
import stat
import subprocess
import sys
import time
import tempfile
import threading
import types
from unittest.mock import patch
from urllib.error import HTTPError
import uuid

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"client/runtime"))
from clientflow_runtime import native_rdp_qualification_assets as assets  # noqa: E402
from clientflow_runtime import native_rdp_qualification_agent as agent  # noqa: E402
from clientflow_runtime import native_rdp_qualification_worker as worker  # noqa: E402
from clientflow_runtime import native_rdp_qualification_wire as protocol  # noqa: E402
from clientflow_runtime.livestream_uploader import LOW_LATENCY_SEGMENT_WINDOW  # noqa: E402


def root_sealer():
    name="native_rdp_startup_ci_root"
    package=types.ModuleType(name)
    package.__path__=[str(ROOT/"client/native-rdp-root")]
    sys.modules[name]=package
    return importlib.import_module(name+".clientflow_63d49_autologin_broker")


class StartupWire:
    def __init__(self,header,broker):
        self.header=header
        self.broker=broker
        self.envelope=None
        self.opened=False
        self.first=asyncio.get_running_loop().create_future()

    async def send(self,value):
        if isinstance(value,dict):
            if value.get("type")=="public_key":
                assert set(value)=={"type","public_key"} and self.envelope is None
                assert re.fullmatch(r"[A-Za-z0-9_-]{87}",value["public_key"])
                request={"schema":1,"session_id":self.header["session_id"],
                    "request_id":self.header["request_id"],"public_key":value["public_key"]}
                expiry=int(time.time())+45
                # Use the actual root sealing algorithm. No GNOME, filesystem
                # credential, root service or physical authority is accessed.
                with patch.object(self.broker.proof,"bound_client_id",lambda:self.header["client_id"]), \
                     patch.object(self.broker,"_root_private",lambda *_a,**_k:
                                  b"cfpilot01234567\n"+b"A"*48+b"\n"):
                    self.envelope=self.broker._seal(request,
                        authorize=lambda _: (expiry,"b"*64))
                return
            if value=={"type":"open"}:
                assert self.envelope is not None and not self.opened
                self.opened=True
                return
            raise AssertionError("Unexpected qualification startup transition")
        assert self.opened and type(value) is bytes and 0<len(value)<=protocol.MAX_FRAME
        if not self.first.done():
            # TPKT starts with version 3 and a reserved zero byte. Do not
            # print or retain the RDP payload (even with test credentials).
            assert len(value)>=4 and value[:2]==b"\x03\x00"
            self.first.set_result(len(value))

    async def expect(self,kind,fields=(),timeout=10):
        if kind=="envelope":
            assert fields==("envelope",) and self.envelope is not None
            return {"type":"envelope","envelope":self.envelope}
        if kind=="ready":
            assert self.opened and not fields
            return {"type":"ready"}
        raise AssertionError("Unexpected startup wire request")

    async def recv(self):
        # Never fabricate an RDP response, actual pixels or a root mapping.
        await asyncio.Future()


def ci_browser(_production_path):
    """Hosted CI is not a provisioned ClientFlow host.

    Resolve the runner-provided browser as in the other real Chromium tests.
    The production worker's root-owned executable check is not modified.
    """
    if os.environ.get("GITHUB_ACTIONS")!="true":
        raise RuntimeError("Hosted CI browser selection is test-only")
    for name in ("google-chrome","google-chrome-stable","chromium","chromium-browser"):
        found=shutil.which(name)
        if found is None:
            continue
        binary=Path(found).resolve(strict=True)
        meta=binary.stat()
        if (stat.S_ISREG(meta.st_mode) and meta.st_uid in {0,os.getuid()}
                and not meta.st_mode&0o002 and os.access(binary,os.X_OK)):
            print("NATIVE_RDP_CI_BROWSER="+name+" owner="+
                  ("root" if meta.st_uid==0 else "runner"),flush=True)
            return binary
    raise RuntimeError("No trusted hosted CI Chromium executable")


def ci_media_browser():
    """Use exactly the same hosted-CI Chrome launcher as the passing JS proof."""
    if os.environ.get("GITHUB_ACTIONS")!="true":
        raise RuntimeError("Hosted CI browser selection is test-only")
    raw=os.environ.get("CHROME_PATH","")
    found=shutil.which("google-chrome")
    if not raw or not Path(raw).is_absolute() or raw!=found:
        raise RuntimeError("Exact coordinated CI Chrome launcher unavailable")
    # The hosted runner's launcher is a test dependency, not an installed
    # ClientFlow executable. Match the JS proof's stat().isFile() and the
    # workflow's test -x; do not impose the physical host's ownership policy.
    # This function is confined to the synthetic GITHUB_ACTIONS-only CLI.
    launcher=Path(raw)
    if not launcher.is_file() or not os.access(launcher,os.X_OK):
        raise RuntimeError("Coordinated CI Chrome launcher is not an executable file")
    print("COORDINATED_CI_BROWSER=google-chrome (same launcher as JavaScript proof)",flush=True)
    # Preserve the launcher path used by the passing JS integration; do not
    # substitute another Chromium build or bypass the launcher wrapper.
    return launcher


async def prove(raw):
    digest=hashlib.sha256(raw).hexdigest()
    bodies=assets.validate_archive(raw,size=len(raw),sha256=digest)
    header=protocol.validate_header({"type":"job","client_id":37,
        "session_id":str(uuid.uuid4()),"request_id":str(uuid.uuid4()),"seed":"a"*64,
        "physical_display":{"width":1280,"height":720},"asset_size":len(raw),
        "asset_sha256":digest,"deadline":time.monotonic()+180})
    wire=StartupWire(header,root_sealer())
    processes=[]
    real_spawn=subprocess.Popen
    def spawn(args,**kwargs):
        # This one CI proof is intentionally separate from production sandbox
        # qualification. Hosted CI may not permit Chrome user namespaces.
        assert "--no-sandbox" not in args and args[-1]=="about:blank"
        process=real_spawn([args[0],"--no-sandbox","--no-proxy-server",
            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1",
            *args[1:]],**kwargs)
        processes.append(process)
        return process
    with patch.object(worker,"trusted_chrome",ci_browser), patch.object(worker.subprocess,"Popen",spawn):
        # Match the existing real Chromium document proof's cold-start budget.
        # This is a CI-only argument; installed worker defaults to 35 seconds.
        task=asyncio.create_task(worker.run_browser(wire,header,bodies,startup_timeout=90))
        try:
            done,_=await asyncio.wait((task,wire.first),timeout=135,
                                      return_when=asyncio.FIRST_COMPLETED)
            if task in done:
                task.result()
                raise AssertionError("Worker finished without actual RDP negotiation")
            assert wire.first in done and wire.first.result()>0, (
                "No actual WASM RDP startup; sealed="+str(wire.envelope is not None)
                +" relay_open="+str(wire.opened))
            assert wire.opened and len(processes)==1
        finally:
            # Do not mask an original startup exception with a cancellation
            # assertion. Still verify retirement for every launched process.
            requested_cancel=task.cancel()
            result=await asyncio.gather(task,return_exceptions=True)
            if requested_cancel and not isinstance(result[0],asyncio.CancelledError):
                if isinstance(result[0],BaseException):
                    raise result[0]
                raise AssertionError("Owned browser teardown failed")
            assert all(p.poll() is not None for p in processes), "Chrome process remains"
    print("NATIVE_RDP_REAL_BROWSER_WORKER_START=PASS")


# I604: relative, anonymized 23 Dec physical publication and response timing.
# Sequence is the publisher's uploaded manifest-tail sequence, not a decoded
# historical manifest. Startup and the continuation beyond the capture are
# synthetic; no production URL, request ID, credential or media is replayed.
PUBLISHED_TAIL_PROFILE=(
    (4.71, 1), (6.77, 3), (9.64, 5), (12.58, 8), (16.47, 11),
    (19.92, 15), (22.44, 18), (27.41, 21), (31.98, 26), (35.3, 31),
    (36.57, 34), (38.88, 35), (40.57, 37), (44.2, 39), (49.2, 43),
    (56.07, 48), (63.11, 55), (64.49, 61), (65.46, 63), (66.23, 64),
    (68.02, 65), (68.85, 66), (69.63, 67), (70.47, 68), (71.28, 69),
    (73.08, 70), (74.68, 72), (75.97, 73), (76.77, 74), (77.58, 75),
    (78.38, 76), (79.37, 77), (80.28, 78), (81.08, 79), (82.46, 80),
    (84.58, 81), (85.69, 83), (86.48, 84), (87.27, 85), (88.09, 86),
    (89.57, 87), (90.37, 88), (91.18, 89), (91.98, 90), (93.37, 91),
)
RESPONSE_MS_PROFILE=(
    807, 732, 627, 704, 890, 664, 805, 1811, 678, 796,
    1151, 750, 724, 727, 1259, 714, 858, 743, 705, 698,
    729, 668, 679, 692, 1791, 1402, 683, 723, 727, 799,
    1090, 657, 695, 689, 697, 721, 1264, 709, 658, 714,
    1925, 816, 665, 661, 740, 698, 789, 1329, 648, 688,
    671, 724, 3395, 3937, 2291,
)


class CoordinatedFixture:
    """Synthetic HLS only; actual Python orchestration and browser are unmocked."""

    generation="12345678-1234-4234-8234-123456789abc"

    def __init__(self,folder,*,response_delay=0.0,challenge_short_switch=False,replay_publication=False,transient_manifest_denial=False):
        self.folder=folder
        self.response_delay=response_delay
        self.replay_publication=replay_publication
        self.transient_manifest_denial=transient_manifest_denial
        self.response_index=0
        self.profile_stamps=tuple(t for t,_ in PUBLISHED_TAIL_PROFILE)
        if replay_publication:
            assert LOW_LATENCY_SEGMENT_WINDOW>=2
        self.challenge_state="waiting" if challenge_short_switch else "disabled"
        self.short_switch_visible=False
        self.short_switch_finished=False
        self.advertised=set()
        self.reader=None
        self.reader_session=str(uuid.uuid4())
        self.served_history_hits=0
        self.lock=threading.Lock()
        self.leases={}
        self.events=[]
        self.counts=dict.fromkeys(("admit","heartbeat","leave","manifest","segment","close","denied","playlist_rollover_denied","short_switch_rollover_denied","short_switch_current_segment","hidden_media","transient_manifest_denied"),0)
        self.started=None
        self.admitted=False
        self.closed=False

    def request(self,value):
        try:
            return self._request(value)
        except Exception:
            with self.lock:
                self.counts["denied"]+=1
            raise

    def delay(self,operation):
        if operation=="close":
            return 0
        with self.lock:
            if not self.replay_publication:
                return self.response_delay
            number=self.response_index
            self.response_index+=1
            return RESPONSE_MS_PROFILE[number]/1000 if number<len(RESPONSE_MS_PROFILE) else self.response_delay

    def _published_span(self,now):
        if not self.replay_publication:
            base=min(225,max(0,int(now-self.started)))
            return base,base+7
        elapsed=max(0,now-self.started)
        index=bisect.bisect_right(self.profile_stamps,elapsed)-1
        if index<0:
            return None
        tail=PUBLISHED_TAIL_PROFILE[index][1]
        if index==len(PUBLISHED_TAIL_PROFILE)-1:
            tail=min(239,tail+int(elapsed-self.profile_stamps[-1]))
        return max(0,tail-LOW_LATENCY_SEGMENT_WINDOW+1),tail

    def _playlist(self,now):
        span=self._published_span(now)
        if span is None:
            raise ValueError("Fixture manifest not published yet")
        base,tail=span
        lines=["#EXTM3U","#EXT-X-VERSION:3","#EXT-X-TARGETDURATION:1",
               "#EXT-X-MEDIA-SEQUENCE:"+str(base)]
        for n in range(base,tail+1):
            lines.extend(("#EXTINF:1.0,",f"g-{self.generation}-segment-{n:09d}.ts"))
        return ("\n".join(lines)+"\n").encode("ascii")

    def _request(self,value):
        with self.lock:
            assert not self.closed
            operation=value["operation"]
            if operation=="admit":
                assert not self.admitted
                self.admitted=True
                self.counts["admit"]+=1
                return b'{"admitted":true}',"application/json"
            assert self.admitted
            if operation=="close":
                assert len(self.leases)==3
                self.closed=True
                self.counts["close"]+=1
                if self.reader is not None:
                    self.reader.retire(1,self.reader_session)
                for lease in self.leases.values():
                    lease["ended"]=True
                return b'{"closed":true}',"application/json"
            viewer=value["viewer_id"]
            now=time.monotonic()
            if operation=="heartbeat":
                source=value["source"]
                if viewer not in self.leases:
                    assert source.startswith("desktop_visible:") and len(self.leases)<3
                    self.leases[viewer]={"source":source,"ended":False}
                    self.events.append((viewer,source,now))
                    if self.started is None:
                        self.started=now
                else:
                    lease=self.leases[viewer]
                    if lease["ended"]:
                        raise ValueError("Retired fixture viewer")
                    if lease["source"]!=source:
                        if (self.challenge_state=="waiting" and len(self.leases)==1
                                and source.startswith("desktop_hidden:")):
                            self.challenge_state="armed"
                        if len(self.leases)==1 and self.challenge_state in {"armed","denied"}:
                            if source.startswith("desktop_visible:") and not self.short_switch_finished:
                                self.short_switch_visible=True
                            elif source.startswith("desktop_hidden:") and self.short_switch_visible:
                                self.short_switch_visible=False
                                self.short_switch_finished=True
                        lease["source"]=source
                        self.events.append((viewer,source,now))
                # Synthetic readiness becomes running when the first media
                # is actually published. This does not claim the historical
                # heartbeat body was recorded.
                state="running" if self._published_span(now) is not None else "starting"
                result={"viewer_id":viewer,"generation_id":self.generation,"generation_state":state}
                self.counts["heartbeat"]+=1
            elif operation=="leave":
                lease=self.leases[viewer]
                if not lease["ended"]:
                    lease["ended"]=True
                    self.events.append((viewer,value["source"],now))
                result={"viewer_id":viewer,"retired":True}
                if self.reader is not None:
                    self.reader.retire(1,self.reader_session,viewer)
                self.counts["leave"]+=1
            else:
                assert operation=="media" and self.started is not None
                if self.leases[viewer]["ended"]:
                    raise ValueError("Retired fixture media")
                if self.leases[viewer]["source"].startswith("desktop_hidden:"):
                    self.counts["hidden_media"]+=1
                name=value["name"]
                playlist=self._playlist(now)
                reader_key=(1,self.reader_session,viewer,self.generation)
                if name=="index.m3u8":
                    if self.transient_manifest_denial and not self.counts["transient_manifest_denied"]:
                        # One bounded synthetic temporary unavailability via
                        # the exact TLS / local adapter path. It must not
                        # bypass the current-manifest or lease guards.
                        self.counts["transient_manifest_denied"]+=1
                        raise ValueError("Synthetic temporary manifest unavailability")
                    self.counts["manifest"]+=1
                    if self.reader is not None:
                        self.reader.remember(reader_key,{line.decode("ascii") for line in
                            playlist.splitlines() if line.startswith(b"g-")})
                    self.advertised.update(line for line in playlist.splitlines()
                                           if line.startswith(b"g-"))
                    return playlist,"application/vnd.apple.mpegurl"
                match=re.fullmatch("g-"+re.escape(self.generation)+r"-(segment-[0-9]{9}\.ts)",name)
                assert match is not None
                if (self.reader is None and self.challenge_state=="armed" and len(self.leases)==1
                        and name.encode("ascii") in self.advertised
                        and (not self.replay_publication or name.encode("ascii") not in playlist)):
                    # The empirical profile must naturally roll over the
                    # segment. Only the standalone regular fixture may model
                    # an injected publication race.
                    # Model a single publication race: the browser has actually
                    # read this segment in a playlist, and the same generation
                    # advances before it asks for the bytes. Keep files intact.
                    # If natural rollover already retired it, no advance is
                    # needed. Use no more than one 8-segment window.
                    if name.encode("ascii") in playlist:
                        base=int(playlist.splitlines()[3].split(b":")[1])
                        number=int(match[1][8:17])
                        advance=number+1-base
                        assert 1<=advance<=8 and number+1<=225
                        self.started-=advance
                        playlist=self._playlist(now)
                    assert name.encode("ascii") not in playlist
                    assert (self.folder/match[1]).is_file()
                    self.challenge_state="denied"
                    self.counts["short_switch_rollover_denied"]+=1
                # Always run the strict current-playlist proof. The separate
                # process with a served window additionally exercises the
                # exact server reader with this viewer and generation.
                if name.encode("ascii") not in playlist:
                    if self.reader is None or not self.reader.permits(reader_key,name):
                        self.counts["playlist_rollover_denied"]+=1
                        raise ValueError("Fixture media name outside current manifest")
                    self.served_history_hits+=1
                raw=(self.folder/match[1]).read_bytes()
                self.counts["segment"]+=1
                if self.short_switch_visible:
                    self.counts["short_switch_current_segment"]+=1
                return raw,"video/mp2t"
            return json.dumps(result,separators=(",",":")).encode("ascii"),"application/json"


@contextmanager
def coordinated_https_fixture(fixture,folder,raw):
    """Loopback-only TLS with real authenticated-agent code and chunked replies.

    The private trust anchor and all authorization values are ephemeral CI
    fixtures. No production service, user credential or client is contacted.
    """
    cert,key=folder/"fixture-cert.pem",folder/"fixture-key.pem"
    subprocess.run(["openssl","req","-x509","-newkey","rsa:2048","-nodes",
        "-days","1","-subj","/CN=clientflow-ci-fixture",
        "-addext","subjectAltName=IP:127.0.0.1",
        "-keyout",str(key),"-out",str(cert)],check=True,timeout=15,
        stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    server_tls=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_tls.load_cert_chain(cert,key)
    client_tls=ssl.create_default_context(cafile=str(cert))
    assert client_tls.check_hostname and client_tls.verify_mode==ssl.CERT_REQUIRED
    order={"type":"native_rdp_functional_start","session_id":str(uuid.uuid4()),
        "request_id":str(uuid.uuid4()),"seed":"a"*64,"browser_grant":"C"*43,
        "physical_display":{"width":320,"height":180},"asset_size":len(raw),
        "asset_sha256":hashlib.sha256(raw).hexdigest(),
        "expires_at":(datetime.now(timezone.utc)+timedelta(seconds=355)).isoformat()}
    token="ci-fixture-agent-token"
    path=f"/api/remote-desktop-agent/clients/1/native-qualification/{order['session_id']}/coordinated"

    class Handler(BaseHTTPRequestHandler):
        protocol_version="HTTP/1.1"
        def setup(self):
            super().setup()
            self.connection.settimeout(4)
        def log_message(self,*_args):
            pass
        def do_POST(self):
            self.close_connection=True
            try:
                assert self.path==path
                assert self.headers.get("Host")==f"127.0.0.1:{self.server.server_port}"
                assert self.headers.get("Authorization")=="Bearer "+token
                assert self.headers.get("X-ClientFlow-Qualification")==order["browser_grant"]
                assert self.headers.get("X-ClientFlow-Request")==order["request_id"]
                assert self.headers.get("Content-Type")=="application/json"
                assert self.headers.get("Accept-Encoding")=="identity"
                assert not any(self.headers.get(name) for name in ("Transfer-Encoding","Cookie","Origin"))
                lengths=self.headers.get_all("Content-Length",[])
                assert len(lengths)==1 and lengths[0].isascii() and lengths[0].isdecimal()
                length=int(lengths[0])
                assert 0<length<=1024
                body=self.rfile.read(length)
                assert len(body)==length
                value=protocol.coordinated_value(json.loads(body,
                    object_pairs_hook=protocol._pairs,parse_constant=protocol._constant))
                delay=fixture.delay(value["operation"])
                if delay:
                    time.sleep(delay)
                data,mime=fixture.request(value)
                assert mime==protocol.coordinated_mime(value)
                assert type(data) is bytes and 0<len(data)<=(
                    protocol.MAX_MEDIA if value["operation"]=="media" else 1024)
            except Exception:
                self.send_error(403)
                return
            self.send_response(200)
            self.send_header("Content-Type",mime)
            self.send_header("Transfer-Encoding","chunked")
            self.send_header("Connection","close")
            self.send_header("Cache-Control","no-store")
            self.end_headers()
            # Deliberately omit Content-Length. Exercise multiple real
            # transfer chunks even for the short admission acknowledgement.
            parts=(data[:1],*(data[i:i+16384] for i in range(1,len(data),16384)))
            for part in parts:
                if part:
                    self.wfile.write(f"{len(part):x}\r\n".encode("ascii")+part+b"\r\n")
            self.wfile.write(b"0\r\n\r\n")

    server=ThreadingHTTPServer(("127.0.0.1",0),Handler)
    thread=None
    try:
        server.socket=server_tls.wrap_socket(server.socket,server_side=True)
        transport=types.SimpleNamespace(credential=types.SimpleNamespace(
            backend_url=f"https://127.0.0.1:{server.server_port}",client_id=1),
            access_token=lambda:token)
        thread=threading.Thread(target=server.serve_forever,kwargs={"poll_interval":.1})
        thread.start()
        def request(value):
            return agent.coordinated_request(transport,client_tls,order,value)
        # The real urllib opener must never route the fixture through a
        # runner's optional proxy configuration.
        with patch.dict(os.environ,{"NO_PROXY":"127.0.0.1,localhost",
                                    "no_proxy":"127.0.0.1,localhost"}):
            yield request
    finally:
        if thread is not None:
            server.shutdown()
            thread.join(timeout=3)
            assert not thread.is_alive()
        server.server_close()


def prove_coordinated_rollover(raw,folder):
    """Deterministic same-generation rollover over the real TLS agent path.

    This is a fixture conformance check, not a physical browser PASS. It
    prevents the real Chromium scenario below from silently serving retired
    playlist entries during its 27.1-second hidden interval.
    """
    fixture=CoordinatedFixture(folder)
    root="cf-viewer-v3-"+"a"*32+"-"+"a"*32
    child="cf-viewer-v3-"+"a"*32+"-"+"b"*32
    restart="cf-viewer-v3-"+"c"*32+"-"+"c"*32
    def media(id,name):
        return {"operation":"media","viewer_id":id,"name":name}
    def beat(id):
        return {"operation":"heartbeat","viewer_id":id,"source":"desktop_visible:1"}
    with coordinated_https_fixture(fixture,folder,raw) as request:
        assert request({"operation":"admit"})==(b'{"admitted":true}',"application/json")
        request(beat(root))
        early=request(media(root,"index.m3u8"))[0]
        old=early.decode("ascii").splitlines()[-1]
        prefix=f"g-{fixture.generation}-"
        assert re.fullmatch(re.escape(prefix)+r"segment-[0-9]{9}\.ts",old)
        old_file=folder/old.removeprefix(prefix)
        expected=old_file.read_bytes()
        assert request(media(root,old))==(expected,"video/mp2t")
        with fixture.lock:
            fixture.started-=27.1
        current=request(media(root,"index.m3u8"))[0]
        assert old.encode("ascii") not in current
        assert old_file.read_bytes()==expected
        try:
            request(media(root,old))
        except HTTPError as exc:
            assert exc.code==403
            exc.close()
        else:
            raise AssertionError("Fixture improperly served an aged segment")
        assert fixture.counts["playlist_rollover_denied"]==1
        # Select the current advertised segment, not a predetermined age.
        last=current.decode("ascii").splitlines()[-1]
        assert re.fullmatch("g-"+re.escape(fixture.generation)+r"-segment-[0-9]{9}\.ts",last)
        assert request(media(root,last))==((folder/last.removeprefix(prefix)).read_bytes(),"video/mp2t")
        for v in (root,child):
            if v==child:request(beat(v))
            request({"operation":"leave","viewer_id":v,"source":"desktop_hidden_timeout"})
        request(beat(restart))
        assert request({"operation":"close"})==(b'{"closed":true}',"application/json")
    assert fixture.closed and all(v["ended"] for v in fixture.leases.values())
    print("COORDINATED_CI_CURRENT_MANIFEST_ROLLOVER=PASS_SYNTHETIC",flush=True)


# I606: bounded synthetic transport and media-clock diagnostics. Keep the
# exact worker, its deadlines, current-manifest rule and observation result.
# No page identity, grant, URL, exception text or raw payload is exported.
CI_MEDIA_SAMPLE_EXPRESSION="""(()=>{
  const v=document.getElementById("coordinated-video");
  const e=document.querySelector('[data-testid="coordinated-livestream"]');
  if(!v)return null;
  const ranges=(r)=>Array.from({length:Math.min(r.length,8)},(_,i)=>
    [r.start(i),r.end(i)]);
  const q=v.getVideoPlaybackQuality();
  return {phase:e?.dataset.phase,visible:document.visibilityState==="visible",
    paused:v.paused,seeking:v.seeking,ready:v.readyState,network:v.networkState,
    time:v.currentTime,rate:v.playbackRate,frames:q.totalVideoFrames,
    dropped:q.droppedVideoFrames,buffered:ranges(v.buffered),seekable:ranges(v.seekable)};
})()"""


def compact_media_sample(value):
    if not isinstance(value,dict):
        return None
    def number(x):
        return round(x,3) if type(x) in (int,float) and 0<=x<=1_000_000 and math.isfinite(x) else None
    phase=value.get("phase")
    result={"phase":phase if isinstance(phase,str) and phase in {
        "waiting","playing","failed","inactive","expired"} else "unknown"}
    for key in ("visible","paused","seeking"):
        result[key]=value.get(key) if type(value.get(key)) is bool else None
    for key in ("ready","network","time","rate","frames","dropped"):
        result[key]=number(value.get(key))
    for key in ("buffered","seekable"):
        raw=value.get(key)
        result[key]=[[number(x) for x in pair] for pair in raw[:8]
            if isinstance(pair,list) and len(pair)==2] if isinstance(raw,list) else []
    return result


class CoordinatedCITrace:
    def __init__(self):
        self.started=time.monotonic()
        self.lock=threading.Lock()
        self.rows=deque(maxlen=400)
        self.index=0

    def add(self,event,**fields):
        with self.lock:
            self.index+=1
            self.rows.append({"event":event,"ms":round((time.monotonic()-self.started)*1000),**fields})

    def write(self):
        with self.lock:
            rows=list(self.rows)
            omitted=self.index-len(rows)
        print("COORDINATED_CI_TRACE_OMITTED="+str(omitted),flush=True)
        for row in rows:
            print("COORDINATED_CI_TRACE="+json.dumps(row,sort_keys=True,separators=(",",":")),flush=True)

    @staticmethod
    def kind(value):
        op=value["operation"]
        return ("manifest" if value["name"]=="index.m3u8" else "segment") if op=="media" else op

    def transport(self,request,fixture,value):
        kind=self.kind(value)
        started=time.monotonic()
        with fixture.lock:
            before=fixture.counts["playlist_rollover_denied"]
        outcome="denied"
        try:
            result=request(value)
            outcome="complete"
            return result
        finally:
            with fixture.lock:
                stale=fixture.counts["playlist_rollover_denied"]>before
                span=fixture._published_span(time.monotonic()) if fixture.started is not None else None
            self.add("https",kind=kind,outcome=outcome,stale=stale,
                     elapsed_ms=round((time.monotonic()-started)*1000),
                     publication_span=list(span) if span is not None else None)


class FixtureWorkerWire:
    """Synthetic local peer; keep the exact worker serialization and reply checks.

    The physical agent's HTTPS request and real TLS fixture are not mocked.
    The stand-in only delivers bounded media replies over the in-process wire.
    """
    def __init__(self,request):
        self.request=request
        self.local=worker.LocalBrowser(self,{}, {})
        self.local.connected.set()  # explicit CI-only RD stand-in
        self.task=None

    async def send(self,value):
        assert set(value)=={"type","id","value"} and value["type"]=="coordinated_request"
        if self.task is not None:
            await self.task
        self.task=asyncio.create_task(self._respond(value["id"],value["value"]))

    async def _respond(self,ident,value):
        try:
            raw,mime=await asyncio.to_thread(self.request,value)
            assert type(raw) is bytes and 0<len(raw)<=(protocol.MAX_MEDIA if value["operation"]=="media" else 1024)
            assert mime==protocol.coordinated_mime(value)
        except Exception:
            self.local.coordinated_reply({"type":"coordinated_error","id":ident})
            return
        self.local.coordinated_reply({"type":"coordinated_response","id":ident,
                                      "size":len(raw),"mime":mime})
        for offset in range(0,len(raw),protocol.MAX_FRAME):
            self.local.coordinated_reply((b"M",raw[offset:offset+protocol.MAX_FRAME]))

    async def settle(self):
        if self.task is not None:
            await self.task
        assert self.local.coordinated_pending is None


async def prove_coordinated(raw,*,served_window=False):
    """Run the exact worker routine against synthetic HLS and an owned RD stand-in.

    The real RDP WASM startup proof remains a separate mandatory CI step.
    No RDP login, root mapping, physical display or actual server is simulated
    as successful. Only the RD geometry callback uses the explicit stand-in.
    """
    chrome=ci_media_browser()
    bodies={"/"+key:value for key,value in assets.validate_archive(
        raw,size=len(raw),sha256=hashlib.sha256(raw).hexdigest()).items()}
    bodies["/qualification.html"]=b"<!doctype html><title>CI RD stand-in</title><p>Owned tab</p>"
    with tempfile.TemporaryDirectory(prefix="clientflow-coordinated-ci-") as directory, ExitStack() as stack:
        folder=Path(directory)
        await asyncio.to_thread(subprocess.run,["ffmpeg","-hide_banner","-loglevel","error",
            "-f","lavfi","-i","testsrc2=size=320x180:rate=10","-t","240","-an","-c:v","libx264",
            "-preset","ultrafast","-pix_fmt","yuv420p","-g","10","-keyint_min","10","-sc_threshold","0",
            "-b:v","4500k","-minrate","4500k","-maxrate","4500k","-bufsize","9000k",
            "-x264-params","nal-hrd=cbr",
            "-bf","0","-f","hls","-hls_time","1","-hls_list_size","0",
            "-hls_segment_filename",str(folder/"segment-%09d.ts"),str(folder/"all.m3u8")],
            check=True,timeout=60)
        await asyncio.to_thread(prove_coordinated_rollover,raw,folder)
        # I604: match the publisher's actual trimmed window and relative
        # publication replay, plus the observed ordered request-duration
        # samples. The operation mix is synthetic, not a raw live replay.
        # Beyond the captured profile continue with a regular 1s publication
        # and representative 0.72s response delay to complete the lifecycle.
        fixture=CoordinatedFixture(folder,response_delay=.72,challenge_short_switch=True,
                                   replay_publication=True,transient_manifest_denial=True)
        if served_window:
            from service1.clientflow_coordinated_viewer import ManifestReadWindow
            fixture.reader=ManifestReadWindow()
        print("COORDINATED_CI_REPLAY="+json.dumps({
            "published_window":LOW_LATENCY_SEGMENT_WINDOW,
            "publication_samples":len(PUBLISHED_TAIL_PROFILE),
            "response_duration_samples":len(RESPONSE_MS_PROFILE)},sort_keys=True),flush=True)
        request=stack.enter_context(coordinated_https_fixture(fixture,folder,raw))
        trace=CoordinatedCITrace()
        wire=FixtureWorkerWire(lambda value:trace.transport(request,fixture,value))
        loop=asyncio.get_running_loop()
        local_http_lock=threading.Lock()
        local_http_active=0
        local_http_peak=0
        local_http_timeouts=0
        def coordinated_http(value):
            nonlocal local_http_active,local_http_peak,local_http_timeouts
            kind=trace.kind(value)
            started=time.monotonic()
            with local_http_lock:
                local_http_active+=1
                local_http_peak=max(local_http_peak,local_http_active)
            outcome="denied"
            future=asyncio.run_coroutine_threadsafe(wire.local.coordinated(value),loop)
            try:
                result=future.result(timeout=8)
                outcome="complete"
                return result
            except TimeoutError:
                outcome="timeout"
                with local_http_lock:
                    local_http_timeouts+=1
                future.cancel()
                raise
            except BaseException:
                future.cancel()
                raise
            finally:
                with local_http_lock:
                    local_http_active-=1
                trace.add("local_http",kind=kind,outcome=outcome,
                          elapsed_ms=round((time.monotonic()-started)*1000))
        server=worker.page_server(bodies,coordinated_http)
        origin=f"http://localhost:{server.server_port}"
        server.ws_origin=f"ws://localhost:{server.server_port}"
        thread=threading.Thread(target=server.serve_forever)
        thread.start()
        process=None
        profile=folder/"profile"
        page_url=origin+"/qualification.html"
        viewer_url=origin+"/native-rdp/viewer.html"
        observed_geometry=[]
        source=(320,180)
        tree=("CI_ONLY_RD_STAND_IN",)
        try:
            process=subprocess.Popen([str(chrome),"--no-sandbox","--headless=new",
                "--disable-dev-shm-usage","--disable-background-networking","--disable-component-update",
                "--disable-sync","--no-first-run","--no-default-browser-check","--no-proxy-server",
                "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1",
                "--remote-debugging-address=127.0.0.1","--remote-debugging-port=0","--window-size=1280,900",
                f"--user-data-dir={profile}","about:blank"],stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,start_new_session=True,
                env={k:os.environ[k] for k in ("PATH","HOME","LANG","LC_ALL","TMPDIR") if k in os.environ})
            socket_url=await worker.wait_cdp(process,profile,"about:blank",startup_timeout=90)
            async with worker.connect(socket_url,open_timeout=2,close_timeout=1,max_size=65536) as rd:
                identity=await worker.navigate_owned_page(rd,page_url)
                assert await worker.wait_cdp(process,profile,page_url,startup_timeout=90)==socket_url
                await worker.confirm_owned_page(rd,page_url,identity)

                async def geometry(peer,url,viewer,*,identity):
                    assert peer is rd and url==page_url and viewer==viewer_url
                    await worker.confirm_owned_page(peer,url,identity)
                    result=await worker._rpc(peer,3,"Runtime.evaluate",{
                        "expression":"document.visibilityState","returnByValue":True})
                    assert result["result"]["value"]=="visible"
                    observed_geometry.append(True)
                    return source,tree

                assert await wire.local.coordinated({"operation":"admit"})==(
                    b'{"admitted":true}',"application/json")

                async def retire_viewer():
                    assert await wire.local.coordinated({"operation":"close"})==(
                        b'{"closed":true}',"application/json")

                progress=[]
                resumed_at=None
                real_phase=worker.startup_phase
                def observed_phase(phase):
                    nonlocal resumed_at
                    if phase=="coordinated_resumed":
                        resumed_at=time.monotonic()
                    if phase=="coordinated_absolute_expiry_verified":
                        resumed_at=None
                    if phase=="coordinated_short_switch_verified":
                        with fixture.lock:
                            # The deterministic rollover probe above still
                            # requires an expired segment to be denied. The
                            # browser may avoid the race by not dispatching
                            # obsolete hidden media. Require a genuinely
                            # served current segment after the visible beat
                            # and the original decoded-frame observation.
                            assert fixture.counts["short_switch_current_segment"]>=1, "No current segment served after return"
                            assert fixture.challenge_state in {"armed","denied"}
                    real_phase(phase)

                # Add one small DOM sample to an existing CDP state query,
                # at most once per second. Return the original state unchanged.
                real_rpc=worker._rpc
                last_sample=-float("inf")
                async def observed_rpc(peer,ident,method,params=None):
                    nonlocal last_sample
                    if (method!="Runtime.evaluate" or not params
                            or params.get("expression")!=worker.COORDINATED_STATE_EXPRESSION
                            or time.monotonic()-last_sample<1):
                        return await real_rpc(peer,ident,method,params)
                    last_sample=time.monotonic()
                    combined=dict(params,expression="(()=>{const state=("+
                        params["expression"]+");let detail=null;try{detail=("+
                        CI_MEDIA_SAMPLE_EXPRESSION+");}catch{}return {state,detail};})()")
                    result=await real_rpc(peer,ident,method,combined)
                    value=result.get("result",{}).get("value")
                    if isinstance(value,dict) and set(value)=={"state","detail"}:
                        sample=compact_media_sample(value["detail"])
                        trace.add("video",sample=sample)
                        if resumed_at is not None and sample:
                            progress.append((time.monotonic()-resumed_at,sample))
                        result["result"]["value"]=value["state"]
                    return result

                with patch.object(worker,"source_geometry",geometry), patch.object(worker,"startup_phase",observed_phase), patch.object(worker,"_rpc",observed_rpc):
                    result=await worker.coordinated_browser_exercise(rd,profile=profile,
                        rd_url=page_url,rd_identity=identity,viewer_url=viewer_url,rd_source=source,
                        rd_tree=tree,physical=source,retire_viewer=retire_viewer)
                assert len(observed_geometry)==3 and fixture.closed
                assert fixture.counts["admit"]==fixture.counts["close"]==1
                assert fixture.short_switch_finished and fixture.counts["short_switch_current_segment"]>=1
                assert fixture.counts["short_switch_rollover_denied"] in {0,1}
                assert fixture.counts["playlist_rollover_denied"]>=fixture.counts["short_switch_rollover_denied"]
                # Both the strict and server-window replay must recover.
                if served_window:
                    assert fixture.served_history_hits>0
                assert progress
                advances=[]
                for (at,a),(bt,b) in zip(progress,progress[1:]):
                    if (bt-at<2.5 and a["visible"] and b["visible"] and not b["paused"]
                            and b["phase"]=="playing" and b["time"]>a["time"]
                            and b["frames"]-b["dropped"]>a["frames"]-a["dropped"]):
                        advances.append(bt)
                duration=progress[-1][0]
                times=[0,*advances,duration]
                gap=max(b-a for a,b in zip(times,times[1:]))
                label="COORDINATED_SERVED_WINDOW" if served_window else "COORDINATED_STRICT_WINDOW"
                print(f"{label} hits={fixture.served_history_hits} "
                      f"advances={len(advances)} duration={duration:.1f} longest_gap={gap:.1f}",flush=True)
                assert duration>60 and advances and gap<22, "No sustained progress in resumed replay"
                # After the variable-latency burst the agent takes about
                # 720 ms per exchange. A frozen child and a working restart
                # must never qualify as a sustained playback regression pass.
                tail_start=duration-40
                late=[t for t in advances if t>=tail_start]
                bounds=[tail_start,*late,duration]
                tail_gap=max(b-a for a,b in zip(bounds,bounds[1:]))
                print(f"COORDINATED_STEADY_PROGRESS advances={len(late)} "
                      f"seconds=40 longest_gap={tail_gap:.1f}",flush=True)
                assert len(advances)>=duration*0.5, "Insufficient playback during the burst replay"
                assert len(late)>=30 and tail_gap<6, "Playback did not stabilize after the burst"
                assert fixture.counts["hidden_media"]==0, "Hidden viewer issued fresh media requests"
                assert fixture.counts["transient_manifest_denied"]==1, "Temporary unavailability never exercised"
                with local_http_lock:
                    assert local_http_peak==1 and local_http_timeouts==0, "Browser local HTTP admission overlapped or timed out"
                assert not wire.local.failed.is_set()
                assert all(fixture.counts[k]>0 for k in ("heartbeat","leave","manifest","segment"))
                assert result["video_geometry"]=={"width":320,"height":180}
                assert result["generations"]==[fixture.generation]*3
                root,child,restart=(result[k] for k in ("root","child","restart"))
                assert set(fixture.leases)=={root,child,restart}
                transitions=[(ident,source) for ident,source,_ in fixture.events]
                assert [(ident,source.split(":")[0]) for ident,source in transitions]==[
                    (root,"desktop_visible"),(root,"desktop_hidden"),(root,"desktop_visible"),
                    (root,"desktop_hidden"),(root,"desktop_hidden_timeout"),
                    (child,"desktop_visible"),(child,"desktop_absolute_timeout"),(restart,"desktop_visible")]
                events=fixture.events
                assert 24<=events[2][2]-events[1][2]<30
                assert 29<=events[4][2]-events[3][2]<37
                assert 177<=events[6][2]-events[0][2]<=183
                await worker.confirm_owned_page(rd,page_url,identity)
                assert await worker.wait_cdp(process,profile,page_url,startup_timeout=5)==socket_url
        finally:
            if process is not None:
                await asyncio.to_thread(worker.retire,process)
                assert process.poll() is not None
            await asyncio.to_thread(server.shutdown)
            thread.join(timeout=3)
            server.server_close()
            assert not thread.is_alive()
            # Fixed aggregate fixture counters only; never export URLs,
            # viewer IDs, media bytes, browser console content or credentials.
            print("COORDINATED_CI_HTTP="+json.dumps(fixture.counts,sort_keys=True),flush=True)
            with local_http_lock:
                print("COORDINATED_CI_LOCAL_ADMISSION="+json.dumps({
                    "peak":local_http_peak,"timeouts":local_http_timeouts},sort_keys=True),flush=True)
            # Do not let a secondary cleanup failure obscure the original
            # browser observation failure. A successful body still requires
            # the original exact settle assertion and deadline.
            primary_failure=sys.exc_info()[0] is not None
            try:
                await asyncio.wait_for(wire.settle(),timeout=8)
            except Exception:
                print("COORDINATED_CI_CLEANUP_PENDING",flush=True)
                if not primary_failure:
                    raise
            finally:
                trace.write()
    print("COORDINATED_REAL_HTTPS_CHUNKED=PASS (verified loopback TLS and exact agent)")
    print("COORDINATED_REAL_PYTHON_WORKER=PASS (synthetic HLS and RD stand-in only; physical qualification=false)")


if __name__=="__main__":
    if os.environ.get("GITHUB_ACTIONS")!="true":
        raise SystemExit("Only run this synthetic startup proof in isolated hosted CI")
    parser=argparse.ArgumentParser()
    parser.add_argument("--archive",required=True,type=Path)
    parser.add_argument("--coordinated",action="store_true")
    parser.add_argument("--served-window",action="store_true")
    args=parser.parse_args()
    with args.archive.open("rb") as stream:
        raw=stream.read(assets.MAX_ARCHIVE+1)
    if not 0<len(raw)<=assets.MAX_ARCHIVE:
        raise SystemExit("Qualification archive size differs")
    if args.coordinated:
        asyncio.run(asyncio.wait_for(prove_coordinated(raw,served_window=args.served_window),timeout=450))
    else:
        asyncio.run(asyncio.wait_for(prove(raw),timeout=160))
