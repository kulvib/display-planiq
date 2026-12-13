"""Status-owned orchestration for the dedicated private browser service."""
import asyncio
import grp
import hashlib
import json
import os
from pathlib import Path
import pwd
import socket
import stat
import struct
import threading
import time

from .local_control_room_assets import validate_archive, require
from .local_control_room_transport import Pending, read_assets, read_projection, report_result
from .local_control_room_wire import CAPABILITY, SOCKET, MAX_PROJECTION, projection_digest, validate_job, validate_result
from .native_rdp_qualification_wire import Wire, trusted_socket

INTERVAL_SECONDS = 480
INITIAL_PENDING_RETRY_SECONDS = 15
WORKER_USER = "clientflow-control-browser"


def capability():
    try:
        info = SOCKET.lstat()
        chrome = Path("/usr/bin/google-chrome-stable").resolve(strict=True)
        executable = chrome.stat()
        return int(trusted_socket(SOCKET) and info.st_gid == grp.getgrnam("clientflow-status").gr_gid
                   and pwd.getpwnam(WORKER_USER).pw_uid != 0
                   and stat.S_ISREG(executable.st_mode) and executable.st_uid == 0
                   and not executable.st_mode & 0o022 and os.access(chrome, os.X_OK)
                   and os.access(SOCKET, os.W_OK))
    except (OSError, KeyError):
        return 0


def payload(value):
    raw = json.dumps(value, ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode("ascii")
    require(0 < len(raw) <= MAX_PROJECTION)
    return raw


async def exchange(wire, raw, digest, first, read_second, *, deadline):
    validate_archive(raw, size=len(raw), sha256=digest)
    header = validate_job({"type": "local_control_job", "asset_size": len(raw),
                           "asset_sha256": digest, "deadline": deadline})
    async with asyncio.timeout_at(deadline):
        await wire.send(header)
        await wire.send_archive(raw)
        await wire.send(payload(first))
        attempts = 0
        delivered = False
        first_digest = projection_digest(first)
        last_digest = None
        while True:
            message = await wire.recv()
            if message == {"type": "read_second"}:
                require(not delivered and attempts < 16)
                attempts += 1
                last = await read_second()
                if last is None:
                    await wire.send({"type": "pending"})
                else:
                    require(last["scope"] == first["scope"] and last["sequence"] == 2)
                    last_digest = projection_digest(last)
                    await wire.send(payload(last))
                    delivered = True
                continue
            require(delivered and isinstance(message, dict) and
                    set(message) == {"type", "result"} and message["type"] == "local_control_result")
            result = validate_result(message["result"])
            require(result["first_projection_sha256"] == first_digest
                    and result["last_projection_sha256"] == last_digest)
            # Worker sends the final content-free result after browser cleanup;
            # accept no additional data and require local wire retirement.
            require(await asyncio.wait_for(wire.reader.read(1), timeout=3) == b"")
            return result


class InitialReadPending(Pending):
    """Only an explicit pending first read, before any worker is started."""


async def run_job(transport):
    require(capability() == 1)
    # Start conservatively before the server creates its 180s lease.
    deadline = time.monotonic() + 155
    try:
        lease, first = await asyncio.to_thread(read_projection, transport, 1)
    except Pending:
        raise InitialReadPending("Initial local qualification pending") from None
    raw, digest = await asyncio.to_thread(read_assets, transport, lease,
                                         first["scope"]["runtime_commit"], raw_archive=True)
    require(hashlib.sha256(raw).hexdigest() == digest and capability() == 1)
    async def second():
        try:
            returned, last = await asyncio.to_thread(read_projection, transport, 2, lease, timeout=6)
        except Pending:
            return None
        require(returned == lease)
        return last
    reader, writer = await asyncio.wait_for(asyncio.open_unix_connection(str(SOCKET)), timeout=3)
    wire = Wire(reader, writer)
    try:
        peer = writer.get_extra_info("socket")
        uid = struct.unpack("3i", peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1]
        # systemd creates the listening socket as root, then passes it to
        # the dedicated service; the worker independently checks Status UID.
        require(uid in {0, pwd.getpwnam(WORKER_USER).pw_uid})
        result = await exchange(wire, raw, digest, first, second, deadline=deadline)
    finally:
        await wire.close()
    await asyncio.to_thread(report_result, transport, lease, digest, result)


class Scheduler:
    """One bounded job at a time; the regular Status loop never waits."""
    def __init__(self, transport):
        self.transport = transport
        self.thread = None
        self.next_at = 0.0

    def _run(self, hinted):
        try:
            asyncio.run(run_job(self.transport))
        except InitialReadPending:
            # No lease or worker was acquired. Retry only on a fresh server
            # readiness hint, never on a generic transport or worker failure.
            if hinted:
                self.next_at = time.monotonic() + INITIAL_PENDING_RETRY_SECONDS
        except Exception:
            # Qualification is non-authorizing and must not interrupt
            # telemetry. No private data, credentials or exceptions logged.
            return

    def maybe_start(self, *, ready=None, full_checkpoint=True):
        # Older backends omit the hint: preserve their previous 480s
        # checkpoint-only schedule. An explicit false never starts a job.
        if ready is not True and not (ready is None and full_checkpoint):
            return False
        now = time.monotonic()
        if now < self.next_at or (self.thread is not None and self.thread.is_alive()):
            return False
        self.next_at = now + INTERVAL_SECONDS
        self.thread = threading.Thread(target=self._run, args=(ready is True,),
                                       name="local-control-room", daemon=True)
        self.thread.start()
        return True
