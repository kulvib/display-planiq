"""Isolated Remote Desktop network agent with dedicated capture, input and file channels."""
from __future__ import annotations

import asyncio
from collections import deque
import hashlib
import json
import math
import os
from pathlib import Path
import ssl
import time
from typing import Any, Protocol
import uuid

import websockets
from websockets.exceptions import ConnectionClosed, WebSocketException

from .atomic import atomic_write_json
from .config import DomainCredential
from .constants import Domain
from .logging_utils import configure_logging
from .remote_desktop_net import DomainTransport, TransportError, backoff_seconds
from .native_rdp_forwarder import NativeRdpNotApproved, ensure_native_rdp_guard, forward_native_rdp
from .native_rdp_autologin import (
    AutologinUnavailable, open_managed_native_rdp_login, request_sealed_native_rdp_login,
)
from .remote_desktop_files import FileArea
from . import remote_desktop_file_probe as file_probe
from . import remote_desktop_visual_probe as visual_probe
from . import native_rdp_qualification_agent as functional_probe
from .remote_desktop_input_queue import InputLaneQueue
from .status import report_status_periodically
from .unix_rpc import RpcError, call

CAPTURE_SOCKET = os.getenv("CLIENTFLOW_RD_CAPTURE_SOCKET", "/run/clientflow/remote-desktop-capture.sock")
INPUT_SOCKET = os.getenv("CLIENTFLOW_RD_INPUT_SOCKET", "/run/clientflow/remote-desktop-input.sock")
FILE_ROOT = Path(os.getenv("CLIENTFLOW_RD_FILE_ROOT", "/home/clientflow-kiosk"))
FILE_STAGING_ROOT = Path(
    os.getenv("CLIENTFLOW_RD_STAGING_ROOT", "/var/lib/clientflow/remote-desktop/uploads")
)
FPS = min(12.0, max(0.5, float(os.getenv("CLIENTFLOW_RD_FPS", "6"))))


TELEMETRY_PATH = Path(os.getenv("CLIENTFLOW_RD_MEDIA_TELEMETRY_PATH", "/var/lib/clientflow/remote-desktop/media-telemetry.json"))


def _sample_observation(result: dict[str, Any], *, now_ns: int) -> tuple[str, int | None, int | None, float | None]:
    """The same-host monotonic clock measures age without trusting wall-clock sync."""
    kind = result.get("sample_kind")
    observed_ns = result.get("sample_observed_ns")
    observed_at = result.get("sample_observed_at")
    if (kind not in ("new", "cached") or type(observed_ns) is not int
            or not 0 < observed_ns <= now_ns
            or type(observed_at) not in (int, float)
            or not math.isfinite(observed_at) or observed_at <= 0):
        return "unknown", None, None, None
    age_ms = (now_ns - observed_ns) // 1_000_000
    return kind, age_ms, observed_ns, float(observed_at)


class RemoteDesktopMediaTransport(Protocol):
    """Media-plane abstraction used for measurable JPEG/WebRTC comparison."""
    name: str

    async def capture(self, options: dict[str, Any]) -> tuple[dict[str, Any], float]: ...


class JpegRpcMediaTransport:
    name = "jpeg_rpc"

    async def capture(self, options: dict[str, Any]) -> tuple[dict[str, Any], float]:
        started = time.monotonic()
        result = await asyncio.to_thread(
            call,
            CAPTURE_SOCKET,
            {
                "action": "capture",
                "native": bool(options.get("native", False)),
                "width": int(options["width"]),
                "height": int(options["height"]),
                "screen_width": int(options["screen_width"]),
                "screen_height": int(options["screen_height"]),
                "quality": int(options["quality"]),
            },
            timeout=15,
        )
        return result, (time.monotonic() - started) * 1000.0


class _HttpRelaySocket:
    def __init__(self, transport: DomainTransport, client_id: int, channel: str, relay_id: str) -> None:
        self.transport = transport
        self.client_id = client_id
        self.channel = channel
        self.relay_id = relay_id

    async def send(self, raw: str) -> None:
        await asyncio.to_thread(
            self.transport.json_request,
            "POST",
            f"/api/remote-desktop-agent/clients/{self.client_id}/{self.channel}/http/{self.relay_id}/send",
            json_body={"payload": json.loads(raw)},
            timeout=20,
        )


class RemoteDesktopAgent:
    def __init__(self) -> None:
        self.logger = configure_logging("clientflow.remote-desktop")
        self.credential = DomainCredential.load(Domain.REMOTE_DESKTOP)
        self.transport = DomainTransport(self.credential)
        self.file_area = FileArea(FILE_ROOT, FILE_STAGING_ROOT)
        self._file_probe_at: float | None = None
        self.stream_tasks: dict[str, asyncio.Task[None]] = {}
        self.native_rdp_tasks: dict[str, asyncio.Task[None]] = {}
        # session -> request id, task, envelope sent, tunnel attached
        self.managed_rdp_logins: dict[str, tuple[str, asyncio.Task, asyncio.Event, asyncio.Event]] = {}
        self.managed_rdp_renewals: dict[str, dict] = {}
        self.functional_rdp_job = None
        self.stream_options: dict[str, dict[str, Any]] = {}
        self.last_frame_digest: dict[str, str] = {}
        self.last_frame_sent_at: dict[str, float] = {}
        self.control_ws: Any = None
        self.file_ws: Any = None
        self.input_ws: Any = None
        self.input_send_lock = asyncio.Lock()
        self.input_sessions: set[str] = set()
        # Input socket and its DB rechecks exist only while a browser session
        # is active. Control/files remain fully backwards compatible.
        self.input_demand = asyncio.Event()
        # Serialize cross-lane input during reconnect and dedupe replayed IDs.
        self.input_rpc_lock = asyncio.Lock()
        self.completed_input_ids: set[str] = set()
        self.recent_input_ids: deque[str] = deque()
        self.control_send_lock = asyncio.Lock()
        self.file_send_lock = asyncio.Lock()
        self.control_sessions: set[str] = set()
        self.shout_completion_task: asyncio.Task | None = None
        self.file_sessions: set[str] = set()
        self.media_transport: RemoteDesktopMediaTransport = JpegRpcMediaTransport()
        self.media_telemetry: dict[str, dict[str, Any]] = {}
        self.pending_input_at: dict[str, float] = {}
        self._last_telemetry_write = 0.0

    def ssl_context(self) -> ssl.SSLContext | None:
        if not self.transport.websocket_url("/").startswith("wss:"):
            return None
        context = ssl.create_default_context(cafile=self.credential.tls_ca_file)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        return context

    async def _send_control(self, payload: dict[str, Any]) -> None:
        if self.control_ws is None:
            return
        async with self.control_send_lock:
            await self.control_ws.send(json.dumps(payload, separators=(",", ":")))

    async def _send_input(self, payload: dict[str, Any]) -> None:
        if self.input_ws is None:
            return
        async with self.input_send_lock:
            await self.input_ws.send(json.dumps(payload, separators=(",", ":")))

    async def _send_file(self, payload: dict[str, Any]) -> None:
        if self.file_ws is None:
            return
        async with self.file_send_lock:
            await self.file_ws.send(json.dumps(payload, separators=(",", ":")))

    async def _event(self, session_id: str, event_type: str, details: dict[str, Any] | None = None) -> None:
        client_id = self.credential.client_id
        await asyncio.to_thread(
            self.transport.json_request,
            "POST",
            f"/api/remote-desktop-agent/clients/{client_id}/sessions/{session_id}/events",
            json_body={"event_type": event_type, "details": details or {}},
        )


    @staticmethod
    def _session_id(message: dict[str, Any]) -> str:
        session_id = str(message.get("session_id") or "")
        try:
            uuid.UUID(session_id)
        except ValueError as exc:
            raise ValueError("Remote Desktop-session-id er ugyldigt") from exc
        return session_id

    def _new_media_row(self) -> dict[str, Any]:
        return {
            "transport": self.media_transport.name,
            "captured_frames": 0,
            "new_sample_frames": 0,
            "cached_sample_frames": 0,
            "unknown_sample_frames": 0,
            "relayed_frames": 0,
            "unchanged_frames": 0,
            "relayed_bytes": 0,
            "capture_ms_total": 0.0,
            "capture_ms_max": 0.0,
            "relay_send_samples": 0,
            "relay_send_ms_total": 0.0,
            "relay_send_ms_max": 0.0,
            "input_to_frame_samples": 0,
            "input_to_frame_ms_total": 0.0,
            "input_to_frame_ms_max": 0.0,
        }

    def _record_media_telemetry(
        self, session_id: str, *, capture_ms: float, frame_bytes: int, relayed: bool, unchanged: bool,
        relay_send_ms: float | None = None, sample_kind: str = "unknown",
        sample_observed_ns: int | None = None,
    ) -> None:
        row = self.media_telemetry.setdefault(session_id, self._new_media_row())
        row["captured_frames"] += 1
        kind = sample_kind if sample_kind in ("new", "cached") else "unknown"
        row[kind + "_sample_frames"] += 1
        row["relayed_frames"] += int(relayed)
        row["unchanged_frames"] += int(unchanged)
        row["relayed_bytes"] += int(frame_bytes if relayed else 0)
        row["capture_ms_total"] += float(capture_ms)
        row["capture_ms_max"] = max(float(row["capture_ms_max"]), float(capture_ms))
        row["updated_at"] = time.time()
        captured = max(1, int(row["captured_frames"]))
        row["unchanged_ratio"] = round(float(row["unchanged_frames"]) / captured, 4)
        row["capture_ms_avg"] = round(float(row["capture_ms_total"]) / captured, 3)
        if relay_send_ms is not None and relayed:
            row["relay_send_samples"] += 1
            row["relay_send_ms_total"] += float(relay_send_ms)
            row["relay_send_ms_max"] = max(float(row["relay_send_ms_max"]), float(relay_send_ms))
            row["relay_send_ms_last"] = round(float(relay_send_ms), 3)
            row["relay_send_ms_avg"] = round(float(row["relay_send_ms_total"]) / row["relay_send_samples"], 3)
        if relayed and kind == "new" and sample_observed_ns is not None:
            input_started = self.pending_input_at.get(session_id)
            if input_started is not None and sample_observed_ns / 1_000_000_000 >= input_started:
                self.pending_input_at.pop(session_id, None)
                input_to_frame_ms = max(0.0, (time.monotonic() - input_started) * 1000.0)
                row["input_to_frame_samples"] += 1
                row["input_to_frame_ms_total"] += input_to_frame_ms
                row["input_to_frame_ms_max"] = max(
                    float(row["input_to_frame_ms_max"]), input_to_frame_ms
                )
                samples = max(1, int(row["input_to_frame_samples"]))
                row["input_to_frame_ms_last"] = round(input_to_frame_ms, 3)
                row["input_to_frame_ms_avg"] = round(
                    float(row["input_to_frame_ms_total"]) / samples, 3
                )
        now = time.monotonic()
        if now - self._last_telemetry_write >= 5.0:
            self._last_telemetry_write = now
            try:
                atomic_write_json(TELEMETRY_PATH, {
                    "schema_version": 1,
                    "media_transport": self.media_transport.name,
                    "sessions": self.media_telemetry,
                    "updated_at": time.time(),
                }, mode=0o600)
            except OSError:
                self.logger.warning("rd_media_telemetry_write_failed", exc_info=True)

    async def _capture(self, session_id: str, options: dict[str, Any] | None = None, *, force: bool = False) -> bool:
        selected = options or self.stream_options.get(session_id, {})
        native = bool(selected.get("native", False))
        width = min(7680, max(320, int(selected.get("width", 1280))))
        height = min(4320, max(200, int(selected.get("height", 720))))
        screen_width = min(7680, max(width, int(selected.get("screen_width", width))))
        screen_height = min(4320, max(height, int(selected.get("screen_height", height))))
        capture_options = {
            "native": native,
            "width": width,
            "height": height,
            "screen_width": screen_width,
            "screen_height": screen_height,
            "quality": min(95, max(35, int(selected.get("quality", 85)))),
        }
        result, capture_ms = await self.media_transport.capture(capture_options)
        sample_kind, age_ms, observed_ns, observed_at = _sample_observation(
            result, now_ns=time.monotonic_ns(),
        )
        frame_data = str(result["data"])
        digest = hashlib.sha256(frame_data.encode("ascii", errors="ignore")).hexdigest()
        now = time.monotonic()
        unchanged = digest == self.last_frame_digest.get(session_id)
        # Static desktops are the normal RD idle case. Keep a sparse keyframe
        # every five seconds for freshness, but don't relay identical JPEG bytes.
        frame_bytes = max(0, len(frame_data) * 3 // 4)
        if not force and unchanged and now - self.last_frame_sent_at.get(session_id, 0.0) < 5.0:
            self._record_media_telemetry(session_id, capture_ms=capture_ms, frame_bytes=frame_bytes,
                                         relayed=False, unchanged=True, sample_kind=sample_kind,
                                         sample_observed_ns=observed_ns)
            return False
        self.last_frame_digest[session_id] = digest
        self.last_frame_sent_at[session_id] = now
        relay_started = time.monotonic()
        await self._send_control(
            {
                "type": "frame",
                "session_id": session_id,
                "native": native,
                "data": frame_data,
                "encoding": result["encoding"],
                "mime_type": result["mime_type"],
                # Keep the legacy timestamp field, but never refresh a known
                # cached frame's original observation. The explicit kind is
                # required to interpret the timestamp as sample provenance.
                "captured_at": observed_at if observed_at is not None else time.time(),
                "sample_kind": sample_kind,
                "sample_age_ms": age_ms,
                "width": int(result.get("width") or width),
                "height": int(result.get("height") or height),
                "screen_width": int(result.get("screen_width") or result.get("width") or width),
                "screen_height": int(result.get("screen_height") or result.get("height") or height),
                "fps": float(selected.get("fps", FPS)),
                "deduplicated": True,
            }
        )
        self._record_media_telemetry(
            session_id, capture_ms=capture_ms, frame_bytes=frame_bytes,
            relayed=True, unchanged=unchanged,
            relay_send_ms=(time.monotonic() - relay_started) * 1000.0,
            sample_kind=sample_kind, sample_observed_ns=observed_ns,
        )
        return True

    async def _stream_loop(self, session_id: str) -> None:
        try:
            await self._event(session_id, "capture_started")
            options = self.stream_options.get(session_id, {})
            await self._send_control({
                "type": "stream_started",
                "session_id": session_id,
                "width": int(options.get("width", 1280)),
                "height": int(options.get("height", 720)),
                "screen_width": int(options.get("screen_width", options.get("width", 1280))),
                "screen_height": int(options.get("screen_height", options.get("height", 720))),
                "fps": float(options.get("fps", FPS)),
            })
            while True:
                started = time.monotonic()
                await self._capture(session_id, options)
                fps = min(12.0, max(0.2, float(options.get("fps", FPS))))
                await asyncio.sleep(max(0.0, 1.0 / fps - (time.monotonic() - started)))
        except asyncio.CancelledError:
            raise
        except (WebSocketException, OSError, TransportError) as exc:
            # A broken websocket is not evidence of a Mutter/PipeWire fault.
            self.logger.warning("transport_disconnected", extra={"session_id": session_id, "event": type(exc).__name__})
        except Exception as exc:
            self.logger.exception("capture_stream_failed", extra={"session_id": session_id})
            try:
                await self._send_control({"type": "error", "session_id": session_id, "error": str(exc)[:500]})
            except (WebSocketException, OSError, TransportError):
                self.logger.info("capture_error_report_transport_closed", extra={"session_id": session_id})
            try:
                await self._event(session_id, "error", {"error": str(exc)[:500]})
            except Exception:
                self.logger.exception("capture_stream_error_audit_failed", extra={"session_id": session_id})
        finally:
            try:
                await self._send_control({"type": "stream_stopped", "session_id": session_id})
            except (WebSocketException, OSError, TransportError):
                # Reconnection and the session owner perform the remote cleanup.
                pass
            try:
                await self._event(session_id, "capture_stopped")
            except Exception:
                pass
            self.stream_tasks.pop(session_id, None)
            await self._stop_capture_if_idle()

    async def _start_stream(self, session_id: str, message: dict[str, Any]) -> None:
        updated = {
            "native": bool(message.get("native", False)),
            "width": int(message.get("width") or 1280),
            "height": int(message.get("height") or 720),
            "screen_width": int(message.get("screen_width") or message.get("width") or 1280),
            "screen_height": int(message.get("screen_height") or message.get("height") or 720),
            "fps": min(12.0, max(0.2, float(message.get("fps") or FPS))),
            "quality": min(95, max(35, int(message.get("quality") or 85))),
        }
        existing_options = self.stream_options.get(session_id)
        if existing_options is None:
            self.stream_options[session_id] = updated
        else:
            existing_options.clear()
            existing_options.update(updated)
        existing = self.stream_tasks.get(session_id)
        if existing and not existing.done():
            await self._send_control({
                "type": "stream_mode_updated",
                "session_id": session_id,
                "fps": updated["fps"],
                "quality": updated["quality"],
            })
            return
        self.stream_tasks[session_id] = asyncio.create_task(self._stream_loop(session_id))

    async def _capture_lifecycle_call(self, action: str) -> None:
        try:
            await asyncio.to_thread(call, CAPTURE_SOCKET, {"action": action}, timeout=5)
        except (RpcError, OSError) as exc:
            # The socket can disappear during service recovery. Cleanup must
            # never abort the authenticated channel's bounded retry loop.
            self.logger.warning(
                "capture_lifecycle_failed",
                extra={"event": action, "error": type(exc).__name__},
            )

    async def _stop_capture_if_idle(self) -> None:
        if any(not task.done() for task in self.stream_tasks.values()):
            return
        await self._capture_lifecycle_call("stop_capture")

    async def _close_mutter_if_idle(self) -> None:
        if self.control_sessions:
            return
        if any(not task.done() for task in self.stream_tasks.values()):
            return
        await self._capture_lifecycle_call("close_worker")

    async def _stop_stream(self, session_id: str) -> None:
        self.stream_options.pop(session_id, None)
        self.last_frame_digest.pop(session_id, None)
        self.last_frame_sent_at.pop(session_id, None)
        self.pending_input_at.pop(session_id, None)
        task = self.stream_tasks.pop(session_id, None)
        if task:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        await self._stop_capture_if_idle()

    async def _stop_native_rdp(self, session_id: str) -> None:
        task = self.native_rdp_tasks.pop(session_id, None)
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _stop_managed_rdp(self, session_id, request_id=None):
        entry = self.managed_rdp_logins.get(session_id)
        if entry is None or (request_id is not None and request_id != entry[0]):
            return
        self.managed_rdp_logins.pop(session_id, None)
        self.managed_rdp_renewals.pop(session_id, None)
        if entry[1] is not asyncio.current_task():
            entry[1].cancel()
            await asyncio.gather(entry[1], return_exceptions=True)

    async def _stop_all_managed_rdp(self):
        for session_id in tuple(self.managed_rdp_logins):
            await self._stop_managed_rdp(session_id)

    async def _stop_functional_rdp(self):
        job=getattr(self,"functional_rdp_job",None)
        if job is not None:
            self.functional_rdp_job=None
            if job.task is not asyncio.current_task():
                job.task.cancel()
                await asyncio.gather(job.task,return_exceptions=True)

    async def _functional_control(self,message):
        channel=self.control_ws
        job=getattr(self,"functional_rdp_job",None)
        kind=message["type"]
        if kind=="native_rdp_functional_start":
            if (channel is None or job is not None or self.control_sessions or self.stream_tasks
                    or self.managed_rdp_logins or self.native_rdp_tasks or not functional_probe.capability()):
                await self._send_control({"type":"native_rdp_functional_error",
                    "session_id":message["session_id"],"request_id":message.get("request_id"),
                    "phase":"admission"})
                return
            order=functional_probe.validate_order(message)
            job=functional_probe.AgentJob(order,channel,asyncio.get_running_loop().create_future())
            self.functional_rdp_job=job

            async def own():
                try:
                    result=await functional_probe.run_job(self.transport,self.ssl_context(),job)
                    reply={"type":"native_rdp_functional_result","result":result}
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    self.logger.info("machine_native_rdp_pending phase=%s",job.phase,
                                     extra={"event":type(exc).__name__})
                    reply={"type":"native_rdp_functional_error","phase":job.phase}
                try:
                    async with self.control_send_lock:
                        if self.control_ws is channel and self.functional_rdp_job is job:
                            await channel.send(json.dumps({**reply,"session_id":order["session_id"],
                                "request_id":order["request_id"]},separators=(",",":")))
                finally:
                    if self.functional_rdp_job is job:
                        self.functional_rdp_job=None

            job.task=asyncio.create_task(own())
            return
        if (job is None or job.channel is not channel
                or message.get("session_id")!=job.order["session_id"]
                or message.get("request_id")!=job.order["request_id"]):
            return
        if kind=="native_rdp_functional_cancel":
            await self._stop_functional_rdp()
        elif kind=="native_rdp_functional_open":
            if (set(message)!={"type","session_id","request_id","tunnel_id"}
                    or not functional_probe.canonical_uuid(message["tunnel_id"]) or job.tunnel.done()):
                await self._stop_functional_rdp()
                return
            job.tunnel.set_result(message["tunnel_id"])

    async def _start_managed_rdp(self, session_id, request_id, public_key):
        channel = self.control_ws
        if channel is None or self.managed_rdp_logins or self.native_rdp_tasks:
            await self._send_control({"type": "native_rdp_autologin_denied",
                                      "session_id": session_id, "request_id": request_id})
            return
        ready, attached = asyncio.Event(), asyncio.Event()

        async def own_lease():
            try:
                async with open_managed_native_rdp_login(
                    client_id=self.credential.client_id, session_id=session_id,
                    request_id=request_id, public_key=public_key,
                ) as (envelope, reader, writer):
                    if self.control_ws is not channel or session_id not in self.control_sessions:
                        return
                    self.managed_rdp_renewals[session_id] = {
                        "writer": writer, "request_id": request_id, "tunnel_id": None,
                        "sequence": 0, "channel": channel,
                    }
                    ready.set()
                    await self._send_control({"type": "native_rdp_autologin_envelope",
                                              "session_id": session_id, "request_id": request_id,
                                              "envelope": envelope, "renewable": True})
                    await asyncio.wait_for(attached.wait(), timeout=30)
                    # EOF is the local privileged owner's revocation signal.
                    # Only authenticated backend renewals keep the watchdog alive.
                    await reader.read(1)
            except (AutologinUnavailable, NativeRdpNotApproved, OSError,
                    asyncio.TimeoutError, WebSocketException):
                if self.control_ws is channel and session_id in self.control_sessions:
                    try:
                        await self._send_control({"type": "native_rdp_autologin_denied",
                                                  "session_id": session_id, "request_id": request_id})
                    except (OSError, RuntimeError, WebSocketException):
                        pass
            finally:
                entry = self.managed_rdp_logins.get(session_id)
                if entry and entry[1] is asyncio.current_task():
                    self.managed_rdp_logins.pop(session_id, None)
                    self.managed_rdp_renewals.pop(session_id, None)
                    task = self.native_rdp_tasks.get(session_id)
                    if task is not None:
                        task.cancel()

        task = asyncio.create_task(own_lease())
        self.managed_rdp_logins[session_id] = (request_id, task, ready, attached)

    async def _start_native_rdp(self, session_id: str, tunnel_id: str, managed_request_id=None) -> None:
        # The backend must already have opened the matching control session.
        uuid.UUID(tunnel_id)
        entry = self.managed_rdp_logins.get(session_id)
        if self.managed_rdp_logins or managed_request_id is not None:
            if (entry is None or entry[0] != managed_request_id or not entry[2].is_set()
                    or session_id in self.native_rdp_tasks):
                raise NativeRdpNotApproved("RDP_MANAGED_LEASE_NOT_READY")
        ensure_native_rdp_guard(client_id=self.credential.client_id)
        await self._stop_native_rdp(session_id)
        if entry is not None:
            renewal = self.managed_rdp_renewals.get(session_id)
            if renewal is None or renewal["request_id"] != managed_request_id:
                raise NativeRdpNotApproved("RDP_RENEWAL_NOT_READY")
            renewal["tunnel_id"] = tunnel_id
            entry[3].set()

        async def run_tunnel() -> None:
            try:
                await forward_native_rdp(
                    transport=self.transport,
                    client_id=self.credential.client_id,
                    session_id=session_id,
                    tunnel_id=tunnel_id,
                    ssl_context=self.ssl_context(),
                )
            except asyncio.CancelledError:
                raise
            except (OSError, RuntimeError, WebSocketException, ValueError) as exc:
                # RDP/TLS/credentials never appear in logs; use only error class.
                self.logger.warning(
                    "native_rdp_pilot_disconnected",
                    extra={"event": type(exc).__name__},
                )
                try:
                    await self._send_control({
                        "type": "error", "session_id": session_id,
                        "error": "GNOME RDP er ikke forbundet. Kontroller lokal firewallgodkendelse og Desktop Sharing.",
                    })
                except (OSError, RuntimeError, WebSocketException):
                    pass
            finally:
                if self.native_rdp_tasks.get(session_id) is asyncio.current_task():
                    self.native_rdp_tasks.pop(session_id, None)
                if entry is not None and self.managed_rdp_logins.get(session_id) is entry:
                    await self._stop_managed_rdp(session_id, entry[0])

        self.native_rdp_tasks[session_id] = asyncio.create_task(run_tunnel())

    async def _observe_shout_completion(self, session_id, request_id, duration, channel):
        # The sequential local broker must stay available for capture RPCs.
        # Wait outside the broker, then make at most three short status calls.
        await asyncio.sleep(duration + 0.25)
        for attempt in range(3):
            if self.control_ws is not channel or session_id not in self.control_sessions:
                return
            try:
                status = await asyncio.to_thread(call, CAPTURE_SOCKET,
                    {"action": "shout_status", "request_id": request_id}, timeout=2)
            except (RpcError, OSError, ValueError):
                return
            if self.control_ws is not channel or session_id not in self.control_sessions:
                return
            if status.get("request_id") != request_id or status.get("duration") != duration:
                return
            if status.get("state") == "completed":
                try:
                    # Use the captured socket inside the lock. A reconnect
                    # must not move this completion onto a different channel.
                    async with self.control_send_lock:
                        if self.control_ws is not channel or session_id not in self.control_sessions:
                            return
                        await channel.send(json.dumps({"type": "shout_completed", "session_id": session_id,
                            "shout_request_id": request_id, "duration": duration}, separators=(",", ":")))
                except (ConnectionClosed, WebSocketException, OSError, RuntimeError, TransportError):
                    return
                return
            if status.get("state") != "running":
                return
            if attempt < 2:
                await asyncio.sleep(0.5)

    async def _handle_control(self, message: dict[str, Any]) -> None:
        message_type = str(message.get("type") or "")
        session_id = self._session_id(message)
        if message_type in {"native_rdp_functional_start","native_rdp_functional_open","native_rdp_functional_cancel"}:
            await self._functional_control(message)
            return
        if message_type == visual_probe.REQUEST:
            channel = self.control_ws
            if (channel is None or self.control_sessions or self.stream_tasks
                    or self.managed_rdp_logins or self.native_rdp_tasks
                    or getattr(self,"functional_rdp_job",None) is not None):
                await self._send_control({"type":visual_probe.ERROR,"session_id":session_id})
                return
            try:
                result = await asyncio.wait_for(visual_probe.run_probe(message, CAPTURE_SOCKET), timeout=55)
            except (ValueError, RuntimeError, OSError, asyncio.TimeoutError):
                result = {"type":visual_probe.ERROR,"session_id":session_id}
            async with self.control_send_lock:
                if self.control_ws is channel and not self.control_sessions:
                    await channel.send(json.dumps(result, separators=(",",":")))
            return
        if message_type == "session_open":
            if getattr(self,"functional_rdp_job",None) is not None:
                await self._stop_functional_rdp()
            self.control_sessions.add(session_id)
            self.input_demand.set()
            await self._send_control({"type": "agent_ready", "session_id": session_id,
                                      "shout_correlation": 1})
            return
        if session_id not in self.control_sessions:
            raise ValueError("Remote Desktop-controlsessionen er ikke åbnet")
        if message_type == "session_close":
            await self._stop_native_rdp(session_id)
            await self._stop_managed_rdp(session_id)
            await self._stop_stream(session_id)
            self.control_sessions.discard(session_id)
            self.input_demand.set()
            await self._release_session_input(session_id)
            await self._close_mutter_if_idle()
            await self._send_control({"type": "session_closed", "session_id": session_id})
        elif message_type == "native_rdp_open":
            await self._start_native_rdp(session_id, str(message.get("tunnel_id") or ""),
                                         message.get("managed_request_id"))
        elif message_type == "native_rdp_renew":
            renewal = self.managed_rdp_renewals.get(session_id)
            if (renewal is None or renewal["channel"] is not self.control_ws
                    or renewal["request_id"] != message.get("request_id")
                    or renewal["tunnel_id"] != message.get("tunnel_id")
                    or session_id not in self.native_rdp_tasks):
                return
            renewal["sequence"] += 1
            packet = {"type": "renew", "session_id": session_id,
                      "request_id": renewal["request_id"], "sequence": renewal["sequence"]}
            try:
                renewal["writer"].write(json.dumps(packet, separators=(",", ":")).encode("ascii") + b"\n")
                await asyncio.wait_for(renewal["writer"].drain(), timeout=2)
            except (OSError, RuntimeError, asyncio.TimeoutError):
                await self._stop_native_rdp(session_id)
                await self._stop_managed_rdp(session_id)
        elif message_type == "native_rdp_autologin_cancel":
            entry = self.managed_rdp_logins.get(session_id)
            if entry is not None and entry[0] == message.get("request_id"):
                await self._stop_native_rdp(session_id)
                await self._stop_managed_rdp(session_id, entry[0])
        elif message_type == "native_rdp_autologin_request":
            # The root helper always seals GNOME credentials to the browser's
            # ephemeral ECDH public key. Never forward a plaintext password,
            # including on errors. The backend owns superadmin authorization.
            request_id = str(message.get("request_id") or "")
            if message.get("managed") is True:
                await self._start_managed_rdp(session_id, request_id, message.get("public_key"))
                return
            try:
                envelope = await request_sealed_native_rdp_login(
                    client_id=self.credential.client_id,
                    session_id=session_id,
                    request_id=request_id,
                    public_key=message.get("public_key"),
                )
                await self._send_control({
                    "type": "native_rdp_autologin_envelope",
                    "session_id": session_id,
                    "request_id": request_id,
                    "envelope": envelope,
                })
            except (AutologinUnavailable, NativeRdpNotApproved, OSError):
                await self._send_control({
                    "type": "native_rdp_autologin_denied",
                    "session_id": session_id,
                    "request_id": request_id,
                })
        elif message_type == "start_stream":
            await self._start_stream(session_id, message)
        elif message_type == "stop_stream":
            await self._stop_stream(session_id)
        elif message_type == "request_frame":
            await self._capture(session_id, message, force=True)
        elif message_type in {"mouse", "key"}:
            self.pending_input_at[session_id] = time.monotonic()
            fields = {"event", "x", "y", "button", "delta"} if message_type == "mouse" else {"event", "key"}
            request = {"action": message_type, "session_id": session_id,
                       **{key: value for key, value in message.items() if key in fields}}
            if message.get("input_id"):
                request["input_id"] = str(message["input_id"])
            try:
                result = await self._input_rpc(INPUT_SOCKET, request)
                await self._send_control({"type": "input_result", "session_id": session_id, "ok": True, "result": result})
            except RpcError as exc:
                await self._send_control({"type": "input_result", "session_id": session_id, "ok": False, "error": str(exc)[:500]})
        elif message_type == "text":
            self.pending_input_at[session_id] = time.monotonic()
            request = {"action": "text", "text": str(message.get("text") or "")[:1000]}
            if message.get("input_id"):
                request["input_id"] = str(message["input_id"])
            try:
                result = await self._input_rpc(CAPTURE_SOCKET, request)
                await self._send_control({"type": "input_result", "session_id": session_id, "ok": True, "result": result})
            except RpcError as exc:
                await self._send_control({"type": "input_result", "session_id": session_id, "ok": False, "error": str(exc)[:500]})
        elif message_type == "shout":
            request_id = message.get("shout_request_id")
            correlation = {}
            if request_id is not None:
                if (not isinstance(request_id, str) or len(request_id) != 32
                        or any(c not in "0123456789abcdef" for c in request_id)):
                    raise ValueError("Ugyldig Shout out-korrelation")
                correlation = {"shout_request_id": request_id}
            request = {
                "action": "shout",
                "text": str(message.get("text") or "").strip()[:120],
                "duration": max(3, min(30, int(message.get("duration") or 8))),
                **({"request_id": request_id} if request_id is not None else {}),
            }
            try:
                result = await asyncio.to_thread(call, CAPTURE_SOCKET, request, timeout=6)
                if (result.get("accepted") is not True
                        or result.get("mapped_fullscreen") is not True
                        or result.get("action") != "shout"
                        or result.get("duration") != request["duration"]):
                    raise RpcError("Shout out har ikke bekræftet fuldskærmsvisning")
                lifecycle = request_id is not None and result.get("lifecycle_supported") is True
                await self._send_control({
                    "type": "shout_result", "session_id": session_id, "ok": True,
                    "message": "Shout out bekræftet i fuldskærm",
                    "mapped_fullscreen": True, "lifecycle_supported": lifecycle, **correlation,
                })
                previous = getattr(self, "shout_completion_task", None)
                if previous is not None:
                    previous.cancel()
                    await asyncio.gather(previous, return_exceptions=True)
                self.shout_completion_task = (asyncio.create_task(self._observe_shout_completion(
                    session_id, request_id, request["duration"], self.control_ws)) if lifecycle else None)
            except (RpcError, ValueError, OSError) as exc:
                await self._send_control({
                    "type": "shout_result", "session_id": session_id, "ok": False,
                    "message": str(exc)[:500], **correlation,
                })
        else:
            raise ValueError("Ukendt Remote Desktop-controlmeddelelse")

    async def _handle_input(self, message: dict[str, Any]) -> None:
        """Only keyboard/mouse/text over a separate socket; no media or file RPC."""
        message_type = str(message.get("type") or "")
        session_id = self._session_id(message)
        if message_type == "session_open":
            self.input_sessions.add(session_id)
            # Backend must not route input until the agent confirms the local
            # session was installed on this particular input connection.
            await self._send_input({"type": "input_ready", "session_id": session_id})
            return
        if message_type == "session_close":
            self.input_sessions.discard(session_id)
            await self._release_session_input(session_id)
            return
        if session_id not in self.input_sessions or session_id not in self.control_sessions:
            raise ValueError("Remote Desktop-inputsessionen er ikke åbnet")
        if message_type not in {"mouse", "key", "text"}:
            raise ValueError("Inputkanalen accepterer kun muse- og tastaturhandlinger")
        self.pending_input_at[session_id] = time.monotonic()
        request = (
            {"action": "text", "text": str(message.get("text") or "")[:1000]}
            if message_type == "text" else
            {"action": message_type, **{key: value for key, value in message.items()
                                       if key in ({"event", "x", "y", "button", "delta"}
                                                  if message_type == "mouse" else {"event", "key"})}}
        )
        if message_type in {"mouse", "key"}:
            request["session_id"] = session_id
        if message.get("input_id"):
            request["input_id"] = str(message["input_id"])
        socket = CAPTURE_SOCKET if message_type == "text" else INPUT_SOCKET
        started = time.monotonic()
        try:
            result = await self._input_rpc(socket, request)
            self._record_input_telemetry(session_id, (time.monotonic() - started) * 1000)
            # A successful mouse move needs no acknowledgement. On HTTPS
            # fallback each acknowledgement would otherwise cost a POST+auth.
            if not (message_type == "mouse" and message.get("event") == "move"):
                await self._send_input({"type": "input_result", "session_id": session_id, "ok": True, "result": result})
        except RpcError as exc:
            await self._send_input({"type": "input_result", "session_id": session_id, "ok": False, "error": str(exc)[:500]})

    def _record_input_telemetry(self, session_id: str, duration_ms: float) -> None:
        row = self.media_telemetry.setdefault(session_id, self._new_media_row())
        samples = int(row.get("input_rpc_samples", 0)) + 1
        row["input_rpc_samples"] = samples
        row["input_rpc_ms_last"] = round(duration_ms, 3)
        row["input_rpc_ms_max"] = round(max(float(row.get("input_rpc_ms_max", 0)), duration_ms), 3)
        row["input_rpc_ms_total"] = round(float(row.get("input_rpc_ms_total", 0)) + duration_ms, 3)
        row["input_rpc_ms_avg"] = round(row["input_rpc_ms_total"] / samples, 3)

    async def _handle_file(self, message: dict[str, Any]) -> None:
        message_type = str(message.get("type") or "")
        session_id = self._session_id(message)
        transfer_id = str(message.get("transfer_id") or "")
        if message_type == file_probe.REQUEST:
            try:
                now = time.monotonic()
                if self.file_sessions or (self._file_probe_at is not None
                                          and now-self._file_probe_at < 60):
                    raise ValueError("Machine file probe busy")
                self._file_probe_at = now
                result = await asyncio.to_thread(file_probe.run_file_probe, message,
                                                 self.file_area.staging_root)
            except (ValueError, RuntimeError, OSError, TypeError, KeyError):
                result = {"type": file_probe.ERROR, "session_id": session_id}
            await self._send_file(result)
            return
        try:
            if message_type == "session_open":
                self.file_sessions.add(session_id)
                try:
                    await self._event(session_id, "file_channel_opened")
                except Exception:
                    self.file_sessions.discard(session_id)
                    self.file_area.close_session(session_id)
                    raise
                return
            if session_id not in self.file_sessions:
                raise ValueError("Remote Desktop-filsessionen er ikke åbnet")
            if message_type == "session_close":
                self.file_area.close_session(session_id)
                self.file_sessions.discard(session_id)
                await self._event(session_id, "file_channel_closed")
                return
            if message_type == "file_list_request":
                result = await asyncio.to_thread(self.file_area.list, message.get("path"))
                await self._send_file({"type": "file_list_result", "session_id": session_id, **result})
                return
            if message_type == "file_download_request":
                messages = self.file_area.download_messages(
                    session_id,
                    transfer_id,
                    message.get("path"),
                )
                while True:
                    response = await asyncio.to_thread(next, messages, None)
                    if response is None:
                        break
                    await self._send_file(response)
                return
            if message_type == "file_upload_offer":
                result = await asyncio.to_thread(self.file_area.upload_offer, session_id, message)
                await self._send_file({"type": "file_upload_result", "session_id": session_id, **result})
                return
            if message_type == "file_upload_chunk":
                result = await asyncio.to_thread(self.file_area.upload_chunk, session_id, message)
                await self._send_file({"type": "file_upload_result", "session_id": session_id, **result})
                return
            if message_type == "file_upload_complete":
                result = await asyncio.to_thread(self.file_area.upload_complete, session_id, message)
                await self._send_file({"type": "file_upload_result", "session_id": session_id, **result})
                return
            if message_type in {
                "file_delete_request",
                "file_rename_request",
                "file_mkdir_request",
                "file_move_request",
            }:
                result = await asyncio.to_thread(self.file_area.operation, message_type, message)
                await self._send_file({"type": "file_operation_result", "session_id": session_id, **result})
                return
            raise ValueError("Ukendt Remote Desktop-filmeddelelse")
        except Exception as exc:
            await self._send_file(
                {
                    "type": "file_error",
                    "session_id": session_id,
                    "transfer_id": transfer_id or None,
                    "error": str(exc)[:500],
                }
            )

    async def _process_channel_message(self, channel: str, raw: str) -> None:
        message: dict[str, Any] | None = None
        try:
            if not isinstance(raw, str):
                raise ValueError("Remote Desktop kræver tekstbaseret JSON")
            message = json.loads(raw)
            if not isinstance(message, dict):
                raise ValueError("Remote Desktop-meddelelse skal være et objekt")
            if channel == "control":
                await self._handle_control(message)
            elif channel == "input":
                await self._handle_input(message)
            else:
                await self._handle_file(message)
        except (ValueError, RuntimeError, json.JSONDecodeError) as exc:
            session_id = ""
            if isinstance(message, dict):
                candidate = str(message.get("session_id") or "")
                try:
                    uuid.UUID(candidate)
                    session_id = candidate
                except ValueError:
                    pass
            payload = {"type": "file_error" if channel == "files" else "error", "error": str(exc)[:500]}
            if session_id:
                payload["session_id"] = session_id
            if channel == "control":
                await self._send_control(payload)
            elif channel == "input":
                await self._send_input(payload)
            else:
                await self._send_file(payload)

    async def _input_rpc(self, socket: str, request: dict[str, Any]) -> dict[str, Any]:
        input_id = str(request.get("input_id") or "")
        async with self.input_rpc_lock:
            session_id = str(request.get("session_id") or "")
            if session_id and session_id not in self.control_sessions:
                raise RpcError("Remote Desktop-sessionen er lukket")
            if input_id and input_id in self.completed_input_ids:
                return {"accepted": True, "duplicate": True}
            # Cancellation of to_thread() does not cancel the RPC thread.
            # Wait for completion before releasing remote-held buttons.
            wire_request = ({key: value for key, value in request.items() if key != "input_id"}
                            if socket == CAPTURE_SOCKET else request)
            task = asyncio.create_task(asyncio.to_thread(call, socket, wire_request, timeout=15))
            try:
                result = await asyncio.shield(task)
            except asyncio.CancelledError:
                await asyncio.gather(task, return_exceptions=True)
                raise
            if input_id:
                if len(self.recent_input_ids) >= 2048:
                    self.completed_input_ids.discard(self.recent_input_ids.popleft())
                self.recent_input_ids.append(input_id)
                self.completed_input_ids.add(input_id)
            return result

    async def _release_session_input(self, session_id: str) -> None:
        """Release only remote-held keys/buttons of this authorized session."""
        try:
            # Wait for any in-flight input RPC before releasing the held state.
            # A queued old 'down' must never execute after this cleanup.
            async with self.input_rpc_lock:
                await asyncio.to_thread(
                    call, INPUT_SOCKET, {"action": "release_session", "session_id": session_id}, timeout=5,
                )
        except (OSError, RpcError) as exc:
            self.logger.warning("remote_desktop_input_release_failed", extra={"event": str(exc)[:200]})

    async def _release_input_sessions(self) -> None:
        for session_id in tuple(self.input_sessions):
            await self._release_session_input(session_id)
        self.input_sessions.clear()

    async def _run_input_on_demand(self) -> None:
        """Do not keep an idle third WebSocket and 15s SQL recheck alive."""
        while True:
            while not self.control_sessions:
                self.input_demand.clear()
                await self.input_demand.wait()
            input_task = asyncio.create_task(self._channel("input"))
            try:
                while self.control_sessions:
                    self.input_demand.clear()
                    await self.input_demand.wait()
            finally:
                input_task.cancel()
                await asyncio.gather(input_task, return_exceptions=True)

    def _input_queue(self) -> InputLaneQueue:
        async def process(raw: str) -> None:
            await self._process_channel_message("input", raw)

        def record_delay(raw: str, delay_ms: float) -> None:
            try:
                value = json.loads(raw)
                session_id = str(value.get("session_id") or "")
                if session_id not in self.input_sessions:
                    return
                row = self.media_telemetry.setdefault(session_id, self._new_media_row())
                count = int(row.get("input_queue_samples", 0)) + 1
                row["input_queue_samples"] = count
                row["input_queue_ms_last"] = round(delay_ms, 3)
                row["input_queue_ms_max"] = round(max(float(row.get("input_queue_ms_max", 0)), delay_ms), 3)
                row["input_queue_ms_total"] = round(float(row.get("input_queue_ms_total", 0)) + delay_ms, 3)
                row["input_queue_ms_avg"] = round(row["input_queue_ms_total"] / count, 3)
            except (AttributeError, TypeError, ValueError, json.JSONDecodeError):
                return

        return InputLaneQueue(process, max_pending=32, on_dequeue=record_delay)

    async def _http_channel_once(self, channel: str) -> None:
        client_id = self.credential.client_id
        opened = await asyncio.to_thread(
            self.transport.json_request, "POST",
            f"/api/remote-desktop-agent/clients/{client_id}/{channel}/http/open",
            json_body={}, timeout=20,
        )
        relay_id = str(opened.get("relay_id") or "")
        if not relay_id:
            raise RuntimeError("Remote Desktop HTTPS relay returnerede intet relay-id")
        socket = _HttpRelaySocket(self.transport, client_id, channel, relay_id)
        if channel == "control":
            self.control_ws = socket
        elif channel == "input":
            self.input_ws = socket
        else:
            self.file_ws = socket
        input_queue = self._input_queue() if channel == "input" else None
        worker = asyncio.create_task(input_queue.run()) if input_queue else None
        try:
            while True:
                response = await asyncio.to_thread(
                    self.transport.json_request, "GET",
                    f"/api/remote-desktop-agent/clients/{client_id}/{channel}/http/{relay_id}/poll?timeout_seconds=25",
                    timeout=35,
                )
                for raw in response.get("messages") or []:
                    decoded = json.loads(raw) if isinstance(raw, str) else raw
                    if isinstance(decoded, dict) and decoded.get("type") == "relay_closed":
                        raise RuntimeError(str(decoded.get("reason") or "Remote Desktop HTTPS relay lukket"))
                    raw_message = raw if isinstance(raw, str) else json.dumps(raw)
                    if input_queue is not None:
                        await input_queue.put(raw_message)
                    else:
                        await self._process_channel_message(channel, raw_message)
                if response.get("closed") is True:
                    raise RuntimeError("Remote Desktop HTTPS relay er lukket")
        finally:
            if worker is not None:
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)

    async def _channel(self, channel: str) -> None:
        path = f"/api/remote-desktop-agent/clients/{self.credential.client_id}/{channel}/ws"
        attempt = 0
        while True:
            try:
                async with websockets.connect(
                    self.transport.websocket_url(path),
                    extra_headers=self.transport.websocket_headers(),
                    ssl=self.ssl_context(),
                    max_size=20 * 1024 * 1024 if channel == "control" else 4 * 1024 * 1024,
                    open_timeout=20,
                    close_timeout=10,
                    ping_interval=20,
                    ping_timeout=20,
                ) as websocket:
                    if channel == "control":
                        self.control_ws = websocket
                    elif channel == "input":
                        self.input_ws = websocket
                    else:
                        self.file_ws = websocket
                    attempt = 0
                    input_queue = self._input_queue() if channel == "input" else None
                    worker = asyncio.create_task(input_queue.run()) if input_queue else None
                    try:
                        async for raw in websocket:
                            if input_queue is not None:
                                await input_queue.put(raw)
                            else:
                                await self._process_channel_message(channel, raw)
                    finally:
                        if worker is not None:
                            worker.cancel()
                            await asyncio.gather(worker, return_exceptions=True)
            except KeyboardInterrupt:
                return
            except TransportError as exc:
                # A token-fetch failure happens before the WebSocket handshake.
                # HTTPS fallback requires that very same token, so attempting it
                # immediately duplicates 5xx traffic and obscures the cause.
                # The outer bounded backoff retries normally; never skip auth.
                self.logger.warning(
                    "remote_desktop_token_or_transport_unavailable",
                    extra={"event": channel, "status_code": exc.status_code},
                )
            except (WebSocketException, OSError, RuntimeError, json.JSONDecodeError):
                # InvalidStatusCode (e.g. proxy HTTP 500) is a WebSocketException,
                # NOT ConnectionClosed/RuntimeError. It previously escaped this
                # loop, killing the agent rather than trying HTTPS fallback.
                self.logger.warning("remote_desktop_websocket_unavailable_using_https_fallback", extra={"event": channel}, exc_info=True)
                if channel == "control":
                    self.control_ws = None
                    await self._stop_functional_rdp()
                    await self._stop_all_managed_rdp()
                try:
                    await self._http_channel_once(channel)
                    attempt = 0
                    continue
                except Exception:
                    self.logger.exception("remote_desktop_https_relay_failed", extra={"event": channel})
            finally:
                if channel == "control":
                    # A token outage before the handshake cannot have started
                    # capture. Avoid activating the socket and platform service
                    # on every retry. Always clean up existing sessions.
                    had_capture = bool(self.control_ws is not None or self.control_sessions or self.stream_tasks)
                    self.control_ws = None
                    await self._stop_functional_rdp()
                    await self._stop_all_managed_rdp()
                    native_tasks = list(self.native_rdp_tasks.values())
                    for task in native_tasks:
                        task.cancel()
                    if native_tasks:
                        await asyncio.gather(*native_tasks, return_exceptions=True)
                    self.native_rdp_tasks.clear()
                    tasks = list(self.stream_tasks.values())
                    for task in tasks:
                        task.cancel()
                    if tasks:
                        await asyncio.gather(*tasks, return_exceptions=True)
                    self.stream_tasks.clear()
                    self.stream_options.clear()
                    for session_id in tuple(self.control_sessions):
                        await self._release_session_input(session_id)
                    self.control_sessions.clear()
                    completion = getattr(self, "shout_completion_task", None)
                    if completion is not None:
                        completion.cancel()
                        await asyncio.gather(completion, return_exceptions=True)
                        self.shout_completion_task = None
                    self.input_demand.set()
                    if had_capture:
                        await self._close_mutter_if_idle()
                elif channel == "input":
                    self.input_ws = None
                    await self._release_input_sessions()
                else:
                    self.file_ws = None
                    for session_id in tuple(self.file_sessions):
                        self.file_area.close_session(session_id)
                    self.file_sessions.clear()
            await asyncio.sleep(backoff_seconds(attempt))
            attempt += 1

    def _checkpoint_payload(self) -> dict[str, Any]:
        return {
            "capture_socket": os.path.exists(CAPTURE_SOCKET),
            "input_socket": os.path.exists(INPUT_SOCKET),
            "file_root": str(FILE_ROOT),
            file_probe.CAPABILITY: 1,
            visual_probe.CAPABILITY: 1,
            functional_probe.CAPABILITY: functional_probe.capability(),
        }

    async def run(self) -> None:
        await asyncio.gather(
            self._channel("control"), self._run_input_on_demand(), self._channel("files"),
            report_status_periodically(self.transport, self._checkpoint_payload, self.logger),
        )


def main() -> int:
    asyncio.run(RemoteDesktopAgent().run())
    return 0
