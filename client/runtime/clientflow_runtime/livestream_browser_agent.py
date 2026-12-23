"""Independent, bounded machine browser qualification lane within Livestream.

The ordinary command queue remains responsive to user stop/restart. This
worker only polls while the actual local producer is running. It never uses
a user login or general media capability.
"""
import json
import os
from pathlib import Path
from http.client import HTTPException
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


JOB_ERRORS=(TransportError,ValueError,RuntimeError,OSError,KeyError,TypeError,HTTPException)


class CompletionUncertain(RuntimeError):
    """A submitted result must not be overwritten by a speculative /fail."""


def diagnostic(phase, exc=None):
    value={"phase":phase}
    status=getattr(exc,"status_code",None)
    if type(status) is int and 100<=status<=599:
        value["http_status"]=status
    # Fixed phases only. Never log exception strings, job IDs or credentials.
    print("CLIENTFLOW_LS_AGENT_DIAGNOSTIC="+json.dumps(value,separators=(",",":")),flush=True)


def remaining_time(deadline,maximum):
    remaining=deadline-time.monotonic()
    if remaining<=0:
        raise TimeoutError("Browser qualification deadline expired")
    return min(maximum,remaining)


def fetch_media(transport,prefix,claim,header,deadline):
    total=sum(item["size"] for item in header["assets"])
    # The bundle is immutable and reads are non-mutating. Only one transient
    # retry, in the same thirteen-second aggregate budget, can be attempted.
    for attempt in range(2):
        try:
            response=transport.request("POST",prefix+"/media-bundle",json_body=claim,
                timeout=remaining_time(deadline,7 if attempt==0 else 13),
                max_response_bytes=total)
        except TransportError as exc:
            if attempt==0 and exc.status_code in (404,405):
                diagnostic("media_legacy")
                # The old backend has no bundle API; still verify every byte.
                data=bytearray()
                for item in header["assets"]:
                    response=transport.request("POST",prefix+"/media/"+quote(item["name"],safe=""),
                        json_body=claim,timeout=remaining_time(deadline,5),
                        max_response_bytes=item["size"])
                    data.extend(wire.verify_asset(item,response.body))
                return wire.unpack_bundle(header,bytes(data))
            transient=(exc.status_code in (408,425,429)
                or (exc.status_code is not None and exc.status_code>=500)
                or (exc.status_code is None and exc.retryable))
            if attempt or not transient or time.monotonic()>=deadline:
                raise
            diagnostic("media_redelivery")
        else:
            return wire.unpack_bundle(header,response.body)
    raise AssertionError("Unreachable media retry")


def submit_completion(transport,prefix,claim,header,payload,deadline):
    # At most one redelivery of this exact result. The server independently
    # enforces the original lease and checks durable state on duplicate.
    for attempt in range(2):
        try:
            require_job_geometry(header)
            answer=transport.json_request("POST",prefix+"/complete",
                json_body={**claim,"result":payload},timeout=remaining_time(deadline,8))
            if answer=={"ok":True} and answer["ok"] is True:
                diagnostic("complete_acknowledged")
                return
            raise TransportError("Invalid completion acknowledgment",retryable=True)
        except JOB_ERRORS as exc:
            diagnostic("complete_delivery_failed",exc)
            transient=(isinstance(exc,TransportError)
                and (exc.status_code in (408,425,429)
                     or (exc.status_code is not None and exc.status_code>=500)
                     or (exc.status_code is None and exc.retryable))) or isinstance(exc,(OSError,HTTPException))
            if attempt or not transient or time.monotonic()>=deadline:
                raise CompletionUncertain("Completion not acknowledged") from exc
            diagnostic("complete_redelivery")
    raise AssertionError("Unreachable completion retry")


def run_job(transport, offer):
    if (not isinstance(offer,dict) or set(offer)!={"header","claim_token"}
            or not isinstance(offer["claim_token"],str) or not 32<=len(offer["claim_token"])<=128):
        raise ValueError("Invalid browser qualification offer")
    header = wire.validate_header(offer["header"])
    # Conservative local budget: retain margin within the authoritative 60 s
    # server lease (the claim request itself is bounded at five seconds).
    completion_deadline=time.monotonic()+55
    require_job_geometry(header)
    cid = transport.credential.client_id
    prefix = f"/api/livestream-agent/clients/{cid}/qualification-browser/{header['job_id']}"
    claim = {"claim_token":offer["claim_token"]}
    phase="media_transfer"
    try:
        # Fetch and verify the entire finite snapshot before activating the
        # socket worker. Its original 12 s idle / 15 s transfer guards remain.
        deadline=time.monotonic()+13
        media=fetch_media(transport,prefix,claim,header,deadline)
        phase="geometry_before_worker"
        require_job_geometry(header)
        phase="local_connect"
        with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as local:
            local.settimeout(remaining_time(deadline,13))
            local.connect(wire.SOCKET)
            wire.send_json(local,header)
            local.settimeout(remaining_time(deadline,13))
            local.sendall(media)
            del media
            remaining_time(deadline,13)
            phase="local_result"
            local.settimeout(min(45,remaining_time(completion_deadline,45)))
            result=wire.read_json(local)
        phase="result_validation"
        if not isinstance(result,dict) or set(result)!={"ok","result"} or result["ok"] is not True:
            raise RuntimeError("Actual browser qualification did not complete")
        payload=result["result"]
        wire.validate_metrics(payload["metrics"],header)
        phase="geometry_after"
        require_job_geometry(header)
        phase="complete_submit"
        submit_completion(transport,prefix,claim,header,payload,completion_deadline)
    except JOB_ERRORS as exc:
        diagnostic(phase,exc)
        raise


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
        except CompletionUncertain:
            # Leave any committed proof untouched; uncommitted jobs expire
            # within the original lease. Do not send a contradictory failure.
            diagnostic("complete_unconfirmed")
        except JOB_ERRORS as exc:
            diagnostic("job_failed",exc)
            if isinstance(offer,dict):
                try:
                    header = wire.validate_header(offer["header"])
                    transport.json_request("POST",f"/api/livestream-agent/clients/{cid}/qualification-browser/{header['job_id']}/fail",
                        json_body={"claim_token":offer["claim_token"]},timeout=5)
                except JOB_ERRORS as exc:
                    diagnostic("fail_delivery_failed",exc)


def start(transport):
    stopped = threading.Event()
    thread = threading.Thread(target=worker,args=(transport,stopped),name="cf-livestream-browser",daemon=True)
    thread.start()
    return stopped,thread
