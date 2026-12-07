"""Independent, bounded machine browser qualification lane within Livestream.

The ordinary command queue remains responsive to user stop/restart. This
worker only polls while the actual local producer is running. It never uses
a user login or general media capability.
"""
import json
import os
from pathlib import Path
import socket
import stat
import threading
import time
from urllib.parse import quote

from . import livestream_browser_protocol as wire
from .livestream_paths import GENERATIONS_DIR, PRODUCER_STATUS_PATH
from .net import TransportError


def geometry(producer):
    if not isinstance(producer,dict) or producer.get("state") != "running":
        return None
    generation = producer.get("generation_id")
    if not wire.canonical_uuid(generation):
        return None
    directories = []
    try:
        flags = os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC
        directories.append(os.open(GENERATIONS_DIR,flags))
        directories.append(os.open(generation,flags,dir_fd=directories[-1]))
        directories.append(os.open("out",flags,dir_fd=directories[-1]))
        fd = os.open(".qualification-geometry.json",
            os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC,dir_fd=directories[-1])
        with os.fdopen(fd,"rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                return None
            raw = stream.read(1025)
        if len(raw)>1024:
            return None
        value = json.loads(raw)
        if (not isinstance(value,dict) or set(value)!={"generation_id","width","height","changes","observed_at"}
                or value["generation_id"]!=generation
                or any(type(value[k]) is not int or not 16<=value[k]<=8192 for k in ("width","height"))
                or type(value["changes"]) is not int or value["changes"]!=0
                or type(value["observed_at"]) not in (int,float)
                or not -2<=time.time()-value["observed_at"]<=12):
            return None
        return value
    except (OSError,ValueError,TypeError,KeyError):
        return None
    finally:
        for fd in reversed(directories):
            os.close(fd)


def capability():
    try:
        return int(stat.S_ISSOCK(Path(wire.SOCKET).stat().st_mode))
    except OSError:
        return 0


def require_job_geometry(header):
    producer = json.loads(PRODUCER_STATUS_PATH.read_text(encoding="utf-8"))
    observed = geometry(producer)
    if (observed is None or observed["generation_id"] != header["generation_id"]
            or (observed["width"], observed["height"]) != (header["width"], header["height"])):
        raise ValueError("Current browser qualification source geometry differs")


def run_job(transport, offer):
    if (not isinstance(offer,dict) or set(offer)!={"header","claim_token"}
            or not isinstance(offer["claim_token"],str) or not 32<=len(offer["claim_token"])<=128):
        raise ValueError("Invalid browser qualification offer")
    header = wire.validate_header(offer["header"])
    require_job_geometry(header)
    cid = transport.credential.client_id
    prefix = f"/api/livestream-agent/clients/{cid}/qualification-browser/{header['job_id']}"
    claim = {"claim_token":offer["claim_token"]}
    # Keep one bounded asset at a time in the network agent; no screen bytes
    # are placed in local files, status payloads, logs or command results.
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as local:
        local.settimeout(45)
        local.connect(wire.SOCKET)
        wire.send_json(local,header)
        deadline = time.monotonic()+13
        for item in header["assets"]:
            remaining = deadline-time.monotonic()
            if remaining<=0:
                raise TimeoutError("Browser qualification media transfer expired")
            response = transport.request("POST",prefix+"/media/"+quote(item["name"],safe=""),
                json_body=claim,timeout=min(5,remaining))
            local.sendall(wire.verify_asset(item,response.body))
        result = wire.read_json(local)
    if set(result)!={"ok","result"} or result["ok"] is not True:
        raise RuntimeError("Actual browser qualification did not complete")
    payload = result["result"]
    wire.validate_metrics(payload["metrics"],header)
    # The finite decoded snapshot alone cannot establish that its source
    # stayed at the selected geometry while the actual browser ran.
    require_job_geometry(header)
    transport.json_request("POST",prefix+"/complete",json_body={**claim,"result":payload},timeout=8)


def worker(transport, stopped):
    cid = transport.credential.client_id
    path = f"/api/livestream-agent/clients/{cid}/qualification-browser/claim"
    while not stopped.wait(10):
        offer = None
        try:
            if not capability():
                continue
            producer = json.loads(PRODUCER_STATUS_PATH.read_text(encoding="utf-8"))
            if not isinstance(producer,dict) or producer.get("state")!="running":
                continue
            response = transport.json_request("POST",path,json_body={},timeout=5)
            offer = response.get("offer")
            if offer is not None:
                run_job(transport,offer)
        except (TransportError,ValueError,RuntimeError,OSError,KeyError,TypeError):
            if isinstance(offer,dict):
                try:
                    header = wire.validate_header(offer["header"])
                    transport.json_request("POST",f"/api/livestream-agent/clients/{cid}/qualification-browser/{header['job_id']}/fail",
                        json_body={"claim_token":offer["claim_token"]},timeout=5)
                except (TransportError,ValueError,RuntimeError,OSError,KeyError,TypeError):
                    pass


def start(transport):
    stopped = threading.Event()
    thread = threading.Thread(target=worker,args=(transport,stopped),name="cf-livestream-browser",daemon=True)
    thread.start()
    return stopped,thread
