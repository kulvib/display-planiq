"""Authenticated machine RDP producer; no human session or browser credential.

Own one backend order, one root protocol-3 lease, one isolated browser worker,
and the existing byte-preserving relay in both directions. The server sees a
result only after independent browser evidence and verified local teardown.
"""
import asyncio
from dataclasses import dataclass
from datetime import datetime,timezone
import hashlib
import json
import os
import pwd
import re
import socket
import struct
import time
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler,HTTPSHandler,Request,build_opener

import websockets

from .native_rdp_autologin import (open_managed_native_rdp_login,begin_machine_native_rdp_input,
                                  finish_managed_native_rdp_login)
from .native_rdp_forwarder import forward_native_rdp
from .native_rdp_https_peer import NativeHttpsAgentPeer,make_agent_https_request
from .native_rdp_input_challenge import FUNCTIONAL_SECONDS
from .native_rdp_qualification_assets import validate_archive
from .native_rdp_qualification_wire import (CAPABILITY,SOCKET,Wire,capability,canonical_uuid,
                                           validate_header,require,trusted_socket,TOKEN)


@dataclass
class AgentJob:
    order:dict
    channel:object
    tunnel:asyncio.Future
    task:asyncio.Task|None=None
    phase:str="order"


def validate_order(order):
    require(isinstance(order,dict) and set(order)=={"type","session_id","request_id","seed",
        "expires_at","physical_display","browser_grant","asset_size","asset_sha256"}
        and order["type"]=="native_rdp_functional_start"
        and isinstance(order["browser_grant"],str) and TOKEN.fullmatch(order["browser_grant"])
        and isinstance(order["expires_at"],str))
    expiry=datetime.fromisoformat(order["expires_at"])
    require(expiry.tzinfo is not None)
    remaining=(expiry-datetime.now(timezone.utc)).total_seconds()
    require(0<remaining<=360)
    header={k:order[k] for k in ("session_id","request_id","seed","physical_display","asset_size","asset_sha256")}
    validate_header({"type":"job","client_id":1,**header,"deadline":time.monotonic()+remaining})
    return dict(order)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*_args,**_kwargs):
        raise ValueError("Qualification asset redirect denied")


def fetch_assets(transport,ssl_context,order):
    origin=transport.credential.backend_url.rstrip("/")
    parsed=urlsplit(origin)
    require(parsed.scheme=="https" and parsed.hostname and not parsed.username and not parsed.password
            and not parsed.path and not parsed.query and not parsed.fragment
            and ssl_context is not None and ssl_context.check_hostname)
    cid=transport.credential.client_id
    path=f"/api/remote-desktop-agent/clients/{cid}/native-qualification/{order['session_id']}/assets"
    headers={"Authorization":"Bearer "+transport.access_token(),
             "X-ClientFlow-Qualification":order["browser_grant"],"Cache-Control":"no-store"}
    opener=build_opener(HTTPSHandler(context=ssl_context),NoRedirect())
    with opener.open(Request(origin+path,headers=headers,method="GET"),timeout=15) as response:
        require(response.status==200 and response.headers.get("Content-Type")=="application/octet-stream"
                and response.headers.get("Content-Length")==str(order["asset_size"]))
        raw=response.read(order["asset_size"]+1)
    require(len(raw)==order["asset_size"] and hashlib.sha256(raw).hexdigest()==order["asset_sha256"])
    return raw


def coordinated_request(transport, ssl_context, order, value):
    """Fixed agent-only HTTPS lane; no URLs or credentials from the browser."""
    order = validate_order(order)
    origin = transport.credential.backend_url.rstrip("/")
    parsed = urlsplit(origin)
    require(parsed.scheme == "https" and parsed.hostname and not parsed.username
            and not parsed.password and not parsed.path and not parsed.query and not parsed.fragment
            and ssl_context is not None and ssl_context.check_hostname)
    require(isinstance(value, dict))
    operation = value.get("operation")
    if operation in ("admit", "close"):
        expected = {"operation"}
    elif operation in ("heartbeat", "leave"):
        expected = {"operation", "viewer_id", "source"}
    elif operation == "media":
        expected = {"operation", "viewer_id", "name"}
    else:
        raise ValueError("Invalid coordinated operation")
    require(set(value) == expected and all(isinstance(v,str) and 0<len(v)<=128 for v in value.values()))
    if "viewer_id" in value:
        require(re.fullmatch(r"cf-viewer-v3-[a-f0-9]{32}-[a-f0-9]{32}", value["viewer_id"]) is not None)
    if operation == "media":
        require(value["name"] == "index.m3u8" or re.fullmatch(
            r"g-[a-f0-9-]{36}-(?:segment-[0-9]{9}\\.(?:ts|m4s)|init\\.mp4)",value["name"]) is not None)
    body = json.dumps(value, separators=(",",":"), ensure_ascii=True).encode("ascii")
    require(len(body)<=1024)
    cid = transport.credential.client_id
    path = f"/api/remote-desktop-agent/clients/{cid}/native-qualification/{order['session_id']}/coordinated"
    headers = {"Authorization":"Bearer "+transport.access_token(),
        "X-ClientFlow-Qualification":order["browser_grant"],
        "X-ClientFlow-Request":order["request_id"],"Cache-Control":"no-store","Content-Type":"application/json"}
    opener = build_opener(HTTPSHandler(context=ssl_context),NoRedirect())
    limit = 8*1024*1024 if operation == "media" else 1024
    allowed = ({"application/vnd.apple.mpegurl","video/mp2t","video/mp4"}
               if operation == "media" else {"application/json"})
    with opener.open(Request(origin+path,data=body,headers=headers,method="POST"),timeout=6) as response:
        mime = response.headers.get("Content-Type")
        size = response.headers.get("Content-Length","")
        require(response.status == 200 and mime in allowed and size.isascii() and size.isdecimal()
                and len(size)<=9 and 0<int(size)<=limit)
        raw = response.read(int(size)+1)
    require(len(raw)==int(size))
    return raw,mime


def machine_peer(transport,ssl_context,order):
    cid=transport.credential.client_id
    sid=order["session_id"]
    mode=os.environ.get("CLIENTFLOW_NATIVE_RDP_TRANSPORT","wss")
    if mode=="https":
        require(os.environ.get("CLIENTFLOW_NATIVE_BINARY_HTTPS_ENABLED")=="true")
        return NativeHttpsAgentPeer(make_agent_https_request(transport,ssl_context,
            qualification_grant=order["browser_grant"]),client_id=cid,session_id=sid,
            tunnel_id=None,approved=True,qualification_role="qualification_browser")
    require(mode=="wss")
    path=f"/api/remote-desktop-agent/clients/{cid}/native-qualification/{sid}/ws"
    url=transport.websocket_url(path)
    require(url.startswith("wss:") and ssl_context is not None and ssl_context.check_hostname)
    return websockets.connect(url,extra_headers={**transport.websocket_headers(),
        "X-ClientFlow-Qualification":order["browser_grant"]},ssl=ssl_context,
        max_size=65536,max_queue=4,compression=None,open_timeout=12,close_timeout=3,
        ping_interval=15,ping_timeout=15)


async def bridge(wire,peer,forward_task,root_reader,root_writer,order):
    sid,rid,seed=(order[k] for k in ("session_id","request_id","seed"))
    mapped_task=None

    async def map_surface():
        try:
            deadline=time.monotonic()+FUNCTIONAL_SECONDS
            result=await begin_machine_native_rdp_input(root_reader,root_writer,
                session_id=sid,request_id=rid,seed=seed)
            require(deadline>time.monotonic())
            await wire.send({"type":"mapped","deadline":deadline})
            return result
        except BaseException:
            await wire.close()
            raise

    async def uplink():
        nonlocal mapped_task
        while True:
            value=await wire.recv()
            if isinstance(value,bytes):
                await peer.send(value)
            elif value=={"type":"begin"}:
                require(mapped_task is None and not forward_task.done())
                mapped_task=asyncio.create_task(map_surface())
            else:
                require(isinstance(value,dict) and set(value)=={"type","browser"}
                        and value["type"]=="result" and mapped_task is not None and mapped_task.done()
                        and isinstance(value["browser"],dict))
                return mapped_task.result(),value["browser"]

    async def downlink():
        async for packet in peer:
            require(type(packet) is bytes)
            await wire.send(packet)

    up=asyncio.create_task(uplink())
    down=asyncio.create_task(downlink())
    try:
        done,_=await asyncio.wait((up,down,forward_task),return_when=asyncio.FIRST_COMPLETED)
        require(done=={up} and not forward_task.done())
        return up.result()
    finally:
        tasks=[up,down]+([mapped_task] if mapped_task is not None else [])
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks,return_exceptions=True)


async def run_job(transport,ssl_context,job):
    order=validate_order(job.order)
    cid=transport.credential.client_id
    sid,rid,seed=(order[k] for k in ("session_id","request_id","seed"))
    remaining=(datetime.fromisoformat(order["expires_at"])-datetime.now(timezone.utc)).total_seconds()
    deadline=time.monotonic()+remaining
    require(0<remaining<=360 and trusted_socket())
    header=validate_header({"type":"job","client_id":cid,"session_id":sid,"request_id":rid,
        "seed":seed,"physical_display":order["physical_display"],"asset_size":order["asset_size"],
        "asset_sha256":order["asset_sha256"],"deadline":deadline})
    async with asyncio.timeout_at(deadline):
        job.phase="assets"
        raw=await asyncio.wait_for(asyncio.to_thread(fetch_assets,transport,ssl_context,order),timeout=30)
        validate_archive(raw,size=header["asset_size"],sha256=header["asset_sha256"])
        job.phase="worker_socket"
        reader,writer=await asyncio.wait_for(asyncio.open_unix_connection(str(SOCKET)),timeout=3)
        wire=Wire(reader,writer)
        try:
            peer_socket=writer.get_extra_info("socket")
            uid=struct.unpack("3i",peer_socket.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))[1]
            require(uid in {0,pwd.getpwnam("clientflow-rdp-browser").pw_uid})
            await wire.send(header)
            await wire.send_archive(raw)
            del raw
            job.phase="browser_key"
            key=await wire.expect("public_key",("public_key",),timeout=35)
            require(isinstance(key["public_key"],str) and re.fullmatch(r"[A-Za-z0-9_-]{87}",key["public_key"]))
            job.phase="root_lease"
            async with open_managed_native_rdp_login(client_id=cid,session_id=sid,request_id=rid,
                    public_key=key["public_key"],qualification_seed=seed) as (envelope,root_reader,root_writer):
                await wire.send({"type":"envelope","envelope":envelope})
                del envelope
                job.phase="browser_open"
                await wire.expect("open",timeout=30)
                forward_task=None
                try:
                    job.phase="relay_open"
                    async with machine_peer(transport,ssl_context,order) as peer:
                        tunnel_id=await asyncio.wait_for(job.tunnel,timeout=15)
                        require(canonical_uuid(tunnel_id))
                        forward_task=asyncio.create_task(forward_native_rdp(transport=transport,
                            client_id=cid,session_id=sid,tunnel_id=tunnel_id,
                            ssl_context=ssl_context,functional=True))
                        await wire.send({"type":"ready"})
                        job.phase="functional_exercise"
                        mapped,browser=await bridge(wire,peer,forward_task,root_reader,root_writer,order)
                finally:
                    if forward_task is not None:
                        forward_task.cancel()
                        await asyncio.gather(forward_task,return_exceptions=True)
                # The actual data tunnel and forwarding task are closed before
                # stopping the disposable browser and explicitly finishing root.
                job.phase="browser_cleanup"
                await wire.send({"type":"stop"})
                await wire.expect("browser_closed",timeout=12)
                job.phase="root_cleanup"
                cleaned=await finish_managed_native_rdp_login(root_reader,root_writer,
                    session_id=sid,request_id=rid,sequence=2,qualification_seed=seed)
                return {"mapped":mapped,"browser":browser,"cleaned":cleaned}
        finally:
            await wire.close()
