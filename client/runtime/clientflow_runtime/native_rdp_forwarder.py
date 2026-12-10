"""Canonical GNOME Desktop Sharing -> PlanIQ authenticated binary WSS tunnel.

No RDP listener, no bridge-side RDP credentials, no public RDP port.
The optional pilot is disabled until a root-owned, boot-ephemeral guard marker
has been installed AFTER firewall/watchdog and GNOME Desktop Sharing checks.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from pathlib import Path
import socket
import stat
import uuid

import websockets

from .remote_desktop_net import DomainTransport

GNOME_RDP_HOST = "127.0.0.1"
GNOME_RDP_PORT = 3389
GUARD_MARKER = Path("/run/clientflow/native-rdp-approved")
MAX_PDU_CHUNK = 16 * 1024
MAX_WSS_MESSAGE = 64 * 1024
logger = logging.getLogger(__name__)


class NativeRdpNotApproved(RuntimeError):
    pass


def _read_guard_marker() -> dict:
    parent = GUARD_MARKER.parent.lstat()
    if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != 0 or parent.st_mode & 0o022:
        raise NativeRdpNotApproved("RDP-godkendelseskataloget er ugyldigt")
    fd = os.open(GUARD_MARKER, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0
                or stat.S_IMODE(info.st_mode) != 0o644 or not 0 < info.st_size <= 1024):
            raise NativeRdpNotApproved("RDP-godkendelsesfilen er ugyldig")
        raw = stream.read(1025)
    if len(raw) > 1024:
        raise NativeRdpNotApproved("RDP-godkendelsesfilen er for stor")
    return json.loads(raw.decode("ascii"))


def ensure_native_rdp_guard(*, client_id: int) -> None:
    """Validate a root-owned grant bound to GNOME pilot's wall+monotonic expiry.

    Reject stale post-watchdog files, a reboot, symlinks and wrong identity.
    The unprivileged agent can only READ the root-owned grant.
    """
    if type(client_id) is not int or client_id <= 0:
        raise NativeRdpNotApproved("Ugyldig RDP-klientidentitet")
    try:
        state = _read_guard_marker()
        if not isinstance(state, dict) or set(state) != {
            "schema", "hostname", "client_id", "boot_id", "expires_wall", "expires_mono"
        }:
            raise NativeRdpNotApproved("RDP-godkendelsens format er ugyldigt")
        boot_id = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        if (
            type(state["schema"]) is not int or state["schema"] != 1
            or state["hostname"] != socket.gethostname()
            or type(state["client_id"]) is not int or state["client_id"] != client_id
            or state["boot_id"] != boot_id
            or type(state["expires_wall"]) not in (int, float)
            or type(state["expires_mono"]) not in (int, float)
        ):
            raise NativeRdpNotApproved("RDP-godkendelsen er ikke bundet til klient og boot")
        # The physical guardian has a maximum six-minute window. Reject
        # future-dated grants and stale grants even if the watchdog has gone.
        remaining_wall = state["expires_wall"] - time.time()
        remaining_mono = state["expires_mono"] - time.monotonic()
        if not (0 < remaining_wall <= 360 and 0 < remaining_mono <= 360):
            raise NativeRdpNotApproved("GNOME RDP-pilotens firewallgodkendelse er udløbet")
    except (OSError, UnicodeError, ValueError, TypeError, KeyError) as exc:
        raise NativeRdpNotApproved("GNOME RDP-godkendelse kunne ikke valideres") from exc


async def forward_native_rdp(
    *, transport: DomainTransport, client_id: int, session_id: str,
    tunnel_id: str, ssl_context, functional=False,
) -> None:
    # Exact generation and client binding. No arbitrary host/port parameter.
    uuid.UUID(session_id)
    uuid.UUID(tunnel_id)
    ensure_native_rdp_guard(client_id=client_id)
    reader, writer = await asyncio.wait_for(
        asyncio.open_connection(GNOME_RDP_HOST, GNOME_RDP_PORT), timeout=4.0
    )
    started_at = time.monotonic()
    counters = {
        "tcp_to_wss_frames": 0, "tcp_to_wss_bytes": 0,
        "wss_to_tcp_frames": 0, "wss_to_tcp_bytes": 0,
    }

    def log_flow(phase: str) -> None:
        # Log only sizes and lifetimes. Never log RDP content, auth or socket URLs.
        logger.info(
            "native_rdp_agent_flow client_id=%d phase=%s elapsed_s=%d "
            "tcp_to_wss_frames=%d tcp_to_wss_bytes=%d "
            "wss_to_tcp_frames=%d wss_to_tcp_bytes=%d",
            client_id, phase, int(time.monotonic() - started_at),
            counters["tcp_to_wss_frames"], counters["tcp_to_wss_bytes"],
            counters["wss_to_tcp_frames"], counters["wss_to_tcp_bytes"],
        )

    try:
        path = (
            f"/api/remote-desktop-agent/clients/{client_id}/native-rdp/"
            f"{session_id}/{tunnel_id}/ws"
        )
        mode = os.environ.get("CLIENTFLOW_NATIVE_RDP_TRANSPORT", "wss")
        if mode == "https":
            if os.environ.get("CLIENTFLOW_NATIVE_BINARY_HTTPS_ENABLED") != "true":
                raise NativeRdpNotApproved("CLIENTFLOW_HTTPS_NOT_APPROVED")
            from .native_rdp_https_peer import NativeHttpsAgentPeer, make_agent_https_request

            connection = NativeHttpsAgentPeer(
                make_agent_https_request(transport, ssl_context),
                client_id=client_id, session_id=session_id, tunnel_id=tunnel_id, approved=True,
                **({"qualification_role":"agent"} if functional else {}),
            )
        elif mode == "wss":
            connection = websockets.connect(
                transport.websocket_url(path),
                extra_headers=transport.websocket_headers(),
                ssl=ssl_context,
                max_size=MAX_WSS_MESSAGE,
                open_timeout=12,
                close_timeout=3,
                ping_interval=15,
                ping_timeout=15,
                # GNOME RDP is TLS-encrypted already: do not deflate ciphertext.
                compression=None,
                max_queue=4,
            )
        else:
            raise NativeRdpNotApproved("CLIENTFLOW_TRANSPORT_INVALID")
        async with connection as websocket:

            async def send_local_bytes() -> None:
                async for packet in websocket:
                    ensure_native_rdp_guard(client_id=client_id)
                    if not isinstance(packet, bytes) or not (0 < len(packet) <= MAX_WSS_MESSAGE):
                        raise ConnectionError("Ugyldig binær RDP-pakke")
                    writer.write(packet)
                    await writer.drain()
                    counters["wss_to_tcp_frames"] += 1
                    counters["wss_to_tcp_bytes"] += len(packet)

            async def send_remote_bytes() -> None:
                if mode == "https":
                    from .native_rdp_https_peer import upload_stream

                    def sent(packet):
                        counters["tcp_to_wss_frames"] += 1
                        counters["tcp_to_wss_bytes"] += len(packet)

                    await upload_stream(reader, websocket,
                                        lambda: ensure_native_rdp_guard(client_id=client_id), sent)
                    return
                while True:
                    ensure_native_rdp_guard(client_id=client_id)
                    packet = await reader.read(MAX_PDU_CHUNK)
                    if not packet:
                        return
                    await websocket.send(packet)
                    counters["tcp_to_wss_frames"] += 1
                    counters["tcp_to_wss_bytes"] += len(packet)

            async def monitor_guard_expiry() -> None:
                last_report = time.monotonic()
                while True:
                    await asyncio.sleep(1)
                    ensure_native_rdp_guard(client_id=client_id)
                    if time.monotonic() - last_report >= 10:
                        log_flow("active")
                        last_report = time.monotonic()

            tasks = [
                asyncio.create_task(send_local_bytes()),
                asyncio.create_task(send_remote_bytes()),
                asyncio.create_task(monitor_guard_expiry()),
            ]
            try:
                done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()
            finally:
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
    finally:
        log_flow("closed")
        writer.close()
        try:
            await asyncio.wait_for(writer.wait_closed(), timeout=3)
        except (OSError, asyncio.TimeoutError):
            pass
