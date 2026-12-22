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
import logging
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
                                  finish_managed_native_rdp_login,complete_machine_native_rdp_input)
from .native_rdp_forwarder import forward_native_rdp
from .native_rdp_https_peer import NativeHttpsAgentPeer,make_agent_https_request
from .native_rdp_input_challenge import FUNCTIONAL_SECONDS
from .native_rdp_qualification_assets import validate_archive
from .native_rdp_qualification_wire import (CAPABILITY,SOCKET,Wire,capability,canonical_uuid,
                                           validate_header,require,trusted_socket,TOKEN,MAX_MEDIA,MAX_FRAME,
                                           coordinated_value,coordinated_mime,_pairs,_constant)


# This is the logger configured by the owning remote-desktop agent. The
# module logger would otherwise inherit the unconfigured root logger and
# drop the INFO records in the installed systemd service.
logger=logging.getLogger("clientflow.remote-desktop")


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


class CoordinatedResponseRejected(ValueError):
    """Content-free rejection stage, not a remote body or exception message."""

    STAGES=frozenset({"duplicate_header","status","mime","content_encoding",
                      "framing","size","body_read","body_size","ack_schema"})

    def __init__(self,stage):
        super().__init__(stage if isinstance(stage,str) and stage in self.STAGES else "response")


def read_coordinated_response(response,expected_mime,limit):
    """Accept unambiguous length-framed or decoded chunked HTTP responses.

    The HTTPS transport may replace Content-Length with chunked framing.
    Check the actual decoder and read at most the fixed operation budget plus
    one byte. Never accept ambiguous framing, implicit EOF framing, compressed
    content or incomplete bodies as an agent reply.
    """
    def header(name):
        values=response.headers.get_all(name,[])
        if len(values)>1:
            raise CoordinatedResponseRejected("duplicate_header")
        return values[0] if values else None

    if response.status!=200:
        raise CoordinatedResponseRejected("status")
    mime=header("Content-Type")
    if mime!=expected_mime:
        raise CoordinatedResponseRejected("mime")
    encoding=header("Content-Encoding")
    if encoding is not None and encoding.strip().lower()!="identity":
        raise CoordinatedResponseRejected("content_encoding")
    length=header("Content-Length")
    transfer=header("Transfer-Encoding")
    if transfer is not None:
        if (length is not None or transfer.strip().lower()!="chunked"
                or response.chunked is not True):
            raise CoordinatedResponseRejected("framing")
        framing="chunked"
        size=None
    else:
        if (length is None or response.chunked or not length.isascii()
                or not length.isdecimal() or len(length)>9):
            raise CoordinatedResponseRejected("framing")
        size=int(length)
        if not 0<size<=limit:
            raise CoordinatedResponseRejected("size")
        framing="content_length"
    try:
        raw=response.read((size if size is not None else limit)+1)
    except Exception:
        raise CoordinatedResponseRejected("body_read") from None
    if (type(raw) is not bytes or not 0<len(raw)<=limit
            or (size is not None and len(raw)!=size)):
        raise CoordinatedResponseRejected("body_size")
    return raw,mime,framing


def validate_coordinated_ack(operation,raw):
    """An authenticated control acknowledgement still needs the exact schema."""
    if operation not in {"admit","close"}:
        return
    key="admitted" if operation=="admit" else "closed"
    try:
        value=json.loads(raw,object_pairs_hook=_pairs,parse_constant=_constant)
        require(isinstance(value,dict) and set(value)=={key} and value[key] is True)
    except Exception:
        raise CoordinatedResponseRejected("ack_schema") from None


def coordinated_request(transport, ssl_context, order, value):
    """Fixed agent-only HTTPS lane; no URLs or credentials from the browser."""
    order = validate_order(order)
    origin = transport.credential.backend_url.rstrip("/")
    parsed = urlsplit(origin)
    require(parsed.scheme == "https" and parsed.hostname and not parsed.username
            and not parsed.password and not parsed.path and not parsed.query and not parsed.fragment
            and ssl_context is not None and ssl_context.check_hostname)
    value = coordinated_value(value)
    operation = value["operation"]
    body = json.dumps(value, separators=(",",":"), ensure_ascii=True).encode("ascii")
    require(len(body)<=1024)
    cid = transport.credential.client_id
    path = f"/api/remote-desktop-agent/clients/{cid}/native-qualification/{order['session_id']}/coordinated"
    headers = {"Authorization":"Bearer "+transport.access_token(),
        "X-ClientFlow-Qualification":order["browser_grant"],
        "X-ClientFlow-Request":order["request_id"],"Cache-Control":"no-store",
        "Content-Type":"application/json","Accept-Encoding":"identity"}
    opener = build_opener(HTTPSHandler(context=ssl_context),NoRedirect())
    limit = MAX_MEDIA if operation == "media" else 1024
    expected_mime = coordinated_mime(value)
    try:
        with opener.open(Request(origin+path,data=body,headers=headers,method="POST"),timeout=6) as response:
            raw,mime,framing=read_coordinated_response(response,expected_mime,limit)
        validate_coordinated_ack(operation,raw)
    except CoordinatedResponseRejected as exc:
        logger.info("machine_coordinated_http operation=%s outcome=denied stage=%s",
                    operation,str(exc))
        raise
    except Exception:
        logger.info("machine_coordinated_http operation=%s outcome=denied stage=request",operation)
        raise
    if operation in {"admit","close"}:
        logger.info("machine_coordinated_http operation=%s outcome=complete framing=%s",
                    operation,framing)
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


async def bridge(wire,peer,forward_task,root_reader,root_writer,order,*,coordinated=None,separate_completion=False):
    sid,rid,seed=(order[k] for k in ("session_id","request_id","seed"))
    mapped_task=None
    completed_input=None
    media_task=None
    sequence=0

    async def serve_media(ident,value):
        try:
            raw,mime=await asyncio.to_thread(coordinated,value)
            require(type(raw) is bytes and 0<len(raw)<=(MAX_MEDIA if value["operation"]=="media" else 1024)
                    and mime==coordinated_mime(value))
        except Exception:
            await wire.send({"type":"coordinated_error","id":ident})
            return
        await wire.send({"type":"coordinated_response","id":ident,"size":len(raw),"mime":mime})
        for offset in range(0,len(raw),MAX_FRAME):
            await wire.send_media(raw[offset:offset+MAX_FRAME])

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
        nonlocal mapped_task,completed_input,media_task,sequence
        while True:
            value=await wire.recv()
            if isinstance(value,bytes):
                await peer.send(value)
            elif value=={"type":"begin"}:
                require(mapped_task is None and not forward_task.done())
                mapped_task=asyncio.create_task(map_surface())
            elif value=={"type":"qualification_complete"}:
                require(separate_completion and completed_input is None
                        and mapped_task is not None and mapped_task.done()
                        and not forward_task.done())
                mapped_task.result()
                completed_input=await complete_machine_native_rdp_input(root_reader,root_writer,
                    session_id=sid,request_id=rid,seed=seed)
                await wire.send({"type":"qualification_completed"})
            elif isinstance(value,dict) and value.get("type")=="coordinated_request":
                require(coordinated is not None and set(value)=={"type","id","value"}
                        and type(value["id"]) is int and value["id"]==sequence+1
                        and not forward_task.done())
                if media_task is not None:
                    await media_task
                request=coordinated_value(value["value"])
                # Production uses split completion. No media operation may
                # compete with the finite physical input challenge.
                require(not separate_completion or completed_input is not None)
                sequence=value["id"]
                media_task=asyncio.create_task(serve_media(sequence,request))
            else:
                if media_task is not None:
                    await media_task
                require(isinstance(value,dict) and set(value)=={"type","browser"}
                        and value["type"]=="result" and mapped_task is not None and mapped_task.done()
                        and isinstance(value["browser"],dict))
                if separate_completion:
                    require(completed_input is not None)
                    return mapped_task.result(),value["browser"],completed_input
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
        tasks=[up,down]+([mapped_task] if mapped_task is not None else [])+([media_task] if media_task is not None else [])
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
    async with asyncio.timeout_at(deadline) as active_timeout:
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
                        mapped,browser,completed_input=await bridge(wire,peer,forward_task,root_reader,root_writer,order,
                            coordinated=lambda value:coordinated_request(transport,ssl_context,order,value),
                            separate_completion=True)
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
                # Only after the relay and disposable browser are retired.
                # This reschedules receipt collection, never physical access.
                require(time.monotonic()<deadline)
                active_timeout.reschedule(time.monotonic()+130)
                cleaned=await finish_managed_native_rdp_login(root_reader,root_writer,
                    session_id=sid,request_id=rid,sequence=3,qualification_seed=seed)
                return {"mapped":mapped,"browser":browser,"input_completed":completed_input,"cleaned":cleaned}
        finally:
            await wire.close()
