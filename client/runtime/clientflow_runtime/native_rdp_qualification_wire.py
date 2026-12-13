"""One local, bounded duplex wire for the isolated native RDP browser.

The agent owns all domain authorization and the root lease. The browser only
gets a finite asset archive, one sealed envelope, opaque RDP frames and the
fixed physical challenge. No arbitrary request, filesystem path or URL.
"""
import asyncio
import json
import math
import os
from pathlib import Path
import re
import stat
import struct
import time
import uuid

from .native_rdp_qualification_assets import MAX_ARCHIVE

SOCKET=Path("/run/clientflow/native-rdp-qualification.sock")
CAPABILITY="native_rdp_functional_probe"
MAX_JSON=8192
MAX_FRAME=65536
MAX_MEDIA=8*1024*1024
MEDIA_MIMES=frozenset({"application/json","application/vnd.apple.mpegurl","video/mp2t","video/mp4"})
UUID=re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
TOKEN=re.compile(r"[A-Za-z0-9_-]{43}")
DIGEST=re.compile(r"[a-f0-9]{64}")


def require(ok):
    if not ok:
        raise ValueError("Invalid native RDP local qualification wire")


def canonical_uuid(value):
    return isinstance(value,str) and UUID.fullmatch(value) is not None and str(uuid.UUID(value))==value


def geometry(value):
    require(isinstance(value,dict) and set(value)=={"width","height"}
            and all(type(value[k]) is int and 16<=value[k]<=8192 for k in ("width","height"))
            and value["width"]*value["height"]<=32*1024*1024)
    return value


def validate_header(header):
    require(isinstance(header,dict) and set(header)=={"type","client_id","session_id","request_id",
        "seed","physical_display","asset_size","asset_sha256","deadline"}
        and header["type"]=="job" and type(header["client_id"]) is int and header["client_id"]>0
        and canonical_uuid(header["session_id"]) and canonical_uuid(header["request_id"])
        and isinstance(header["seed"],str) and DIGEST.fullmatch(header["seed"])
        and isinstance(header["asset_sha256"],str) and DIGEST.fullmatch(header["asset_sha256"])
        and type(header["asset_size"]) is int and 0<header["asset_size"]<=MAX_ARCHIVE
        and type(header["deadline"]) in (int,float) and math.isfinite(header["deadline"])
        and 0<header["deadline"]-time.monotonic()<=360)
    geometry(header["physical_display"])
    return header


def trusted_socket(path=SOCKET):
    try:
        parent=path.parent.lstat()
        info=path.lstat()
        return (stat.S_ISDIR(parent.st_mode) and parent.st_uid==0 and not parent.st_mode&0o022
                and stat.S_ISSOCK(info.st_mode) and info.st_uid==0
                and stat.S_IMODE(info.st_mode)==0o660)
    except OSError:
        return False


def capability():
    try:
        chrome=Path("/usr/bin/google-chrome-stable").resolve(strict=True)
        info=chrome.stat()
        return int(trusted_socket() and stat.S_ISREG(info.st_mode) and info.st_uid==0
                   and not info.st_mode&0o022 and os.access(chrome,os.X_OK))
    except OSError:
        return 0


def _pairs(pairs):
    result={}
    for k,v in pairs:
        require(k not in result)
        result[k]=v
    return result


def _constant(_value):
    raise ValueError("Nonfinite local qualification JSON")


def coordinated_value(value):
    require(isinstance(value,dict))
    operation=value.get("operation")
    if operation in ("admit","close"):
        expected={"operation"}
    elif operation in ("heartbeat","leave"):
        expected={"operation","viewer_id","source"}
    elif operation=="media":
        expected={"operation","viewer_id","name"}
    else:
        raise ValueError("Invalid coordinated operation")
    require(set(value)==expected and all(isinstance(v,str) and 0<len(v)<=128 for v in value.values()))
    if "viewer_id" in value:
        require(re.fullmatch(r"cf-viewer-v3-[a-f0-9]{32}-[a-f0-9]{32}",value["viewer_id"]) is not None)
    if operation=="heartbeat":
        require(re.fullmatch(r"desktop_(visible|hidden):[0-9]{1,9}",value["source"]) is not None)
    elif operation=="leave":
        require(value["source"] in {"desktop_hidden_timeout","desktop_absolute_timeout","qualification_closed"})
    elif operation=="media":
        require(value["name"]=="index.m3u8" or re.fullmatch(
            r"g-[a-f0-9-]{36}-(?:segment-[0-9]{9}\.(?:ts|m4s)|init\.mp4)",value["name"]) is not None)
    return value


def coordinated_mime(value):
    if value["operation"]!="media":
        return "application/json"
    name=value["name"]
    return ("application/vnd.apple.mpegurl" if name=="index.m3u8" else
            "video/mp2t" if name.endswith(".ts") else "video/mp4")


class Wire:
    def __init__(self,reader,writer):
        self.reader=reader
        self.writer=writer
        self.lock=asyncio.Lock()

    async def send(self,value):
        if isinstance(value,dict):
            raw=json.dumps(value,separators=(",",":"),ensure_ascii=True,allow_nan=False).encode("ascii")
            kind=b"J"
            require(0<len(raw)<=MAX_JSON)
        else:
            require(type(value) is bytes and 0<len(value)<=MAX_FRAME)
            raw=value
            kind=b"B"
        async with self.lock:
            self.writer.write(kind+struct.pack("!I",len(raw))+raw)
            await asyncio.wait_for(self.writer.drain(),timeout=8)

    async def send_media(self,raw):
        require(type(raw) is bytes and 0<len(raw)<=MAX_FRAME)
        async with self.lock:
            self.writer.write(b"M"+struct.pack("!I",len(raw))+raw)
            await asyncio.wait_for(self.writer.drain(),timeout=8)

    async def recv(self):
        header=await self.reader.readexactly(5)
        kind=header[:1]
        size=struct.unpack("!I",header[1:])[0]
        require(kind in {b"J",b"B",b"M"} and 0<size<=(MAX_JSON if kind==b"J" else MAX_FRAME))
        raw=await self.reader.readexactly(size)
        if kind==b"B":
            return raw
        if kind==b"M":
            return (kind,raw)
        value=json.loads(raw,object_pairs_hook=_pairs,parse_constant=_constant)
        require(isinstance(value,dict))
        return value

    async def expect(self,kind,fields=(),timeout=10):
        value=await asyncio.wait_for(self.recv(),timeout=timeout)
        require(isinstance(value,dict) and set(value)=={"type",*fields} and value["type"]==kind)
        return value

    async def send_archive(self,raw):
        require(type(raw) is bytes and 0<len(raw)<=MAX_ARCHIVE)
        async with self.lock:
            for start in range(0,len(raw),65536):
                self.writer.write(raw[start:start+65536])
                await asyncio.wait_for(self.writer.drain(),timeout=8)

    async def close(self):
        self.writer.close()
        try:
            await asyncio.wait_for(self.writer.wait_closed(),timeout=3)
        except (OSError,asyncio.TimeoutError):
            pass
