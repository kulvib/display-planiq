"""Machine-only visual Shout challenge over the existing local RD broker.

The only display mutation is a fixed, self-closing 12-second Shout. No mouse,
keyboard, arbitrary message, navigation, user file or image is sent.
"""
import asyncio
import sys
import time
import uuid

from .remote_desktop_visual_pattern import valid_marker
from .unix_rpc import call

REQUEST = "machine_visual_shout_v1"
RESULT = "machine_visual_shout_result_v1"
ERROR = "machine_visual_shout_error_v1"
CAPABILITY = "visual_shout_probe"
DURATION = 12


def require(ok):
    if not ok:
        raise ValueError("Visual Shout qualification could not be verified")


def validate_window(issued, expires, now, *, admission):
    require(type(issued) is int and type(expires) is int and type(now) is int
            and expires-issued == 75000 and -2000 <= now-issued
            and (now-issued <= 5000 if admission else expires-now >= 20000))


async def run_probe(message, capture_socket, *, rpc=call, sleep=asyncio.sleep,
                    clock=time.monotonic_ns, wall=time.time_ns):
    require(set(message) == {"type","session_id","marker","issued_unix_ms","expires_unix_ms"}
            and message["type"] == REQUEST and valid_marker(message["marker"]))
    issued, expires = message["issued_unix_ms"], message["expires_unix_ms"]
    validate_window(issued,expires,wall()//1_000_000,admission=True)
    sid, marker = message["session_id"], message["marker"]
    require(isinstance(sid,str) and str(uuid.UUID(sid)) == sid)
    request_id = uuid.UUID(sid).hex
    start = clock()
    monitor = None
    previous = -1
    sample_phase = "not_started"

    async def invoke(action, **fields):
        return await asyncio.to_thread(rpc, capture_socket, {"action":action, **fields}, timeout=15)

    async def sample(expected):
        nonlocal monitor, previous, sample_phase
        sample_phase = "capture_rpc"
        asked = clock()
        value = await invoke("qualification_visual_frame", marker=marker)
        sample_phase = "response_shape"
        require(isinstance(value,dict)
                and set(value) == {"marker_visible","nonuniform","monitor","sample_observed_ns"})
        stamp = value["sample_observed_ns"]
        sample_phase = "marker"
        require(value["marker_visible"] is expected)
        sample_phase = "nonuniform"
        require(value["nonuniform"] is True)
        sample_phase = "monitor_identity"
        require(isinstance(value["monitor"],str) and bool(value["monitor"]))
        sample_phase = "freshness"
        require(type(stamp) is int and asked <= stamp <= clock() and stamp > previous)
        sample_phase = "same_monitor"
        if monitor is None:
            monitor = value["monitor"]
        require(monitor == value["monitor"])
        previous = stamp
        sample_phase = "complete"
        return (stamp - start)//1_000_000

    async def status():
        value = await invoke("shout_status", request_id=request_id)
        require(value.get("request_id") == request_id and value.get("duration") == DURATION)
        return value.get("state")

    phase = "before_surface"
    try:
        before = await sample(False)
        phase = "overlay_admission"
        validate_window(issued,expires,wall()//1_000_000,admission=False)
        reply = await invoke("qualification_visual_shout", marker=marker, request_id=request_id,
                             issued_unix_ms=issued,expires_unix_ms=expires)
        require(reply.get("accepted") is True and reply.get("action") == "shout"
                and reply.get("mapped_fullscreen") is True and reply.get("lifecycle_supported") is True
                and reply.get("duration") == DURATION)
        mapped = (clock()-start)//1_000_000
        phase = "overlay_visible"
        await sleep(.4)
        during_first = await sample(True)
        await sleep(.4)
        during_second = await sample(True)
        require(await status() == "running")
        # No long-held broker RPC while the window dwells.
        phase = "overlay_completion"
        deadline = clock() + (DURATION+3)*1_000_000_000
        while clock() < deadline:
            if await status() == "completed":
                break
            await sleep(.25)
        else:
            raise ValueError("Visual Shout did not complete")
        completed = (clock()-start)//1_000_000
        phase = "restored_surface"
        await sleep(.5)
        after_first = await sample(False)
        await sleep(.4)
        after_second = await sample(False)
        require(await status() == "completed")
        return {"type":RESULT,"session_id":sid,"marker":marker,"same_monitor":True,
            "before_ms":before,"mapped_ms":mapped,"during_first_ms":during_first,
            "during_second_ms":during_second,"completed_ms":completed,
            "after_first_ms":after_first,"after_second_ms":after_second}
    except (ValueError, RuntimeError, OSError, asyncio.CancelledError):
        # Fixed stage only: never emit the challenge, monitor, raw RPC,
        # exception string, or a pixel buffer. Propagate the original denial.
        print("CLIENTFLOW_VISUAL_SHOUT_DENIED=" + phase, file=sys.stderr, flush=True)
        print("CLIENTFLOW_VISUAL_SHOUT_SAMPLE_PHASE=" + sample_phase,
              file=sys.stderr, flush=True)
        raise
    finally:
        try:
            await invoke("stop_capture")
        except (OSError, RuntimeError, ValueError):
            pass
