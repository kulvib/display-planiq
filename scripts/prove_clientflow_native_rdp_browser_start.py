"""Mandatory CI proof of the exact built production RDP view and local worker.

The real Chromium, production React entry, root ECDH sealer and pinned WASM
must generate actual RDP negotiation bytes over the real local WebSocket.
Only the root authorization and credentials are synthetic. No external
network, real GNOME login, machine deployment, release PASS or secret logging.
"""
import argparse
import asyncio
import hashlib
import importlib
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import time
import types
from unittest.mock import patch
import uuid

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"client/runtime"))
from clientflow_runtime import native_rdp_qualification_assets as assets  # noqa: E402
from clientflow_runtime import native_rdp_qualification_worker as worker  # noqa: E402
from clientflow_runtime import native_rdp_qualification_wire as protocol  # noqa: E402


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


if __name__=="__main__":
    if os.environ.get("GITHUB_ACTIONS")!="true":
        raise SystemExit("Only run this synthetic startup proof in isolated hosted CI")
    parser=argparse.ArgumentParser()
    parser.add_argument("--archive",required=True,type=Path)
    args=parser.parse_args()
    with args.archive.open("rb") as stream:
        raw=stream.read(assets.MAX_ARCHIVE+1)
    if not 0<len(raw)<=assets.MAX_ARCHIVE:
        raise SystemExit("Qualification archive size differs")
    asyncio.run(asyncio.wait_for(prove(raw),timeout=160))
