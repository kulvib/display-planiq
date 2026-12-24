"""Internal, finite viewer lane owned by an actual native machine relay.

This is the server half of a future coordinated browser job. No HTTP route,
ordinary user, generic media capability, new RDP grant or PASS. The caller
must own the existing authenticated live relay, and the same client lock
serializes every actual viewer mutation with ordinary Livestream operations.
"""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import logging
import time
import threading
from pathlib import Path
import re
from types import SimpleNamespace
import uuid

from fastapi import HTTPException
from sqlmodel import select

from . import clientflow_livestream_browser_qualification as marker
from . import clientflow_managed_rollout as managed
from . import clientflow_native_rdp_qualification as rd
from . import livestream_v2 as media
from .clientflow_file_qualification import events, server_event
from .clientflow_rd_qualification_binding import require, utc
from .clientflow_qualification_installation import ExecutionObservation
from .livestream_v2_models import LivestreamV2Generation, LivestreamV2Viewer
from .remote_desktop_session_models import RemoteDesktopSession, RemoteDesktopSessionEvent
from .routers.livestream_media import manifest_generation, safe_client_dir

logger = logging.getLogger(__name__)


@contextmanager
def _timed(phase, *, always=False):
    """Fixed server phases only; no request IDs, tokens, bodies or exceptions."""
    started = time.monotonic()
    ok = False
    try:
        yield
        ok = True
    finally:
        elapsed = round((time.monotonic() - started) * 1000)
        if always or not ok or elapsed >= 500:
            # Failed phases must remain visible even with production's
            # warning-level application logging. No exception text or IDs.
            # Surface slow stages on the deployed log level without a
            # per-fragment log stream or any request identifiers.
            log = logging.getLogger("uvicorn.error").info if ok and elapsed >= 1500 else (
                logger.info if ok else logger.warning)
            log("clientflow_coordinated_phase phase=%s outcome=%s elapsed_ms=%d",
                phase, "complete" if ok else "denied", elapsed)


START = rd.COORDINATED_VIEWER_START
TRANSITION = rd.COORDINATED_VIEWER_TRANSITION
CLOSE = rd.COORDINATED_VIEWER_CLOSE
KINDS = {START, TRANSITION, CLOSE}
MAX_TRANSITIONS = 32
MAX_LEASES = 3
MAX_ROOTS = 2
# Browser navigation and server receipt times are not identical clocks.
# These are supporting server chronology bounds, not CDP tab observations.
RECEIPT_TOLERANCE_SECONDS = 3
VIEWER = re.compile(r"cf-viewer-v3-([a-f0-9]{32})-([a-f0-9]{32})")
PRESENCE = re.compile(r"desktop_(visible|hidden):([0-9]{1,9})")
LEAVE = {"desktop_hidden_timeout", "desktop_absolute_timeout", "qualification_closed"}


class ManifestReadWindow:
    """Small RAM-only map of exact references returned to the owned viewer.

    No media bytes, database rows, authority, or independent time extension.
    The existing live lane and generation checks remain mandatory on every read.
    """
    TTL = 10
    MAX_KEYS = 8
    MAX_MANIFESTS = 8

    def __init__(self, clock=time.monotonic):
        self._clock=clock
        self._lock=threading.Lock()
        self._entries={}

    def _prune(self, now):
        for key, entries in tuple(self._entries.items()):
            fresh=[(expiry,refs) for expiry,refs in entries if expiry>now]
            if fresh:
                self._entries[key]=fresh
            else:
                del self._entries[key]

    def remember(self, key, refs):
        # Caller parsed and validated the exact manifest; retain names only.
        require(isinstance(refs,set) and len(refs)<=31,"Invalid manifest reader references")
        with self._lock:
            now=self._clock()
            self._prune(now)
            if key not in self._entries and len(self._entries)>=self.MAX_KEYS:
                # A finite new lane cannot acquire another lane's history.
                return
            entries=self._entries.setdefault(key,[])
            entries.append((now+self.TTL,frozenset(refs)))
            del entries[:-self.MAX_MANIFESTS]

    def permits(self, key, name):
        with self._lock:
            self._prune(self._clock())
            return any(name in refs for _,refs in self._entries.get(key,()))

    def retire(self, cid, sid, viewer_id=None):
        with self._lock:
            for key in tuple(self._entries):
                if key[:2]==(cid,sid) and (viewer_id is None or key[2]==viewer_id):
                    del self._entries[key]


_manifest_reads=ManifestReadWindow()


def stamp(value):
    require(isinstance(value, str) and len(value) <= 64, "Invalid viewer timestamp")
    parsed = datetime.fromisoformat(value)
    require(parsed.tzinfo is not None, "Viewer timestamp lacks timezone")
    return utc(parsed)


def root_id(viewer_id):
    require(isinstance(viewer_id, str) and VIEWER.fullmatch(viewer_id) is not None,
            "Exact v3 viewer identity required")
    group = VIEWER.fullmatch(viewer_id)[1]
    return f"cf-viewer-v3-{group}-{group}"


def principal(sid):
    require(rd._uuid(sid), "Exact machine session required")
    return SimpleNamespace(id=sid, role="machine_coordinated", is_client=False)


def principal_key(sid):
    return media._principal_key(principal(sid))


def viewer_rows(session, cid, sid):
    rows = session.exec(select(LivestreamV2Viewer).where(
        LivestreamV2Viewer.client_id == cid,
        LivestreamV2Viewer.principal_key == principal_key(sid)
    ).order_by(LivestreamV2Viewer.created_at, LivestreamV2Viewer.id).limit(MAX_LEASES+1)).all()
    require(len(rows) <= MAX_LEASES and len({row.viewer_id for row in rows}) == len(rows),
            "Machine viewer inventory differs")
    for row in rows:
        root_id(row.viewer_id)
    return rows


def journal(session, sid):
    rows = session.exec(select(RemoteDesktopSessionEvent).where(
        RemoteDesktopSessionEvent.remote_desktop_session_id == sid,
        RemoteDesktopSessionEvent.event_type.in_(tuple(KINDS))
    ).limit(MAX_TRANSITIONS+3)).all()
    require(len(rows) <= MAX_TRANSITIONS+2, "Viewer journal bound exceeded")
    require(all(server_event(row) and isinstance(row.details, dict)
                and type(row.details.get("index")) is int for row in rows),
            "Invalid server viewer journal")
    rows.sort(key=lambda row: row.details["index"])
    require([row.details["index"] for row in rows] == list(range(len(rows))),
            "Viewer journal order differs")
    require(all(utc(a.created_at) <= utc(b.created_at) for a, b in zip(rows, rows[1:])),
            "Viewer journal chronology differs")
    if rows:
        require(rows[0].event_type == START and all(row.event_type == TRANSITION for row in rows[1:-1])
                and (len(rows) == 1 or rows[-1].event_type in {TRANSITION, CLOSE}),
                "Viewer journal lifecycle differs")
    return rows


def append(session, sid, kind, value, rows, *, now):
    require(kind in KINDS and len(rows) < MAX_TRANSITIONS+2
            and (not rows or rows[-1].event_type != CLOSE),
            "Viewer journal is terminal")
    if kind == TRANSITION:
        require(len(rows) <= MAX_TRANSITIONS, "Viewer transition budget exhausted")
    row = RemoteDesktopSessionEvent(id=str(uuid.uuid4()), remote_desktop_session_id=sid,
        event_type=kind, created_at=utc(now).replace(tzinfo=None),
        details={"index": len(rows), **value})
    session.add(row)
    session.flush()
    return row


def exact_relay(session, job, *, now, observation=None):
    """No caller-provided transport success can substitute for the live relay."""
    from .routers import native_rdp_tunnel as relay

    require(job.owned() and job.transport_verified and rd._uuid(job.tunnel_id),
            "Live machine relay required")
    tunnel = relay._TUNNELS.get(job.tunnel_id)
    require(tunnel is not None and tunnel.machine_job is job
            and tunnel.client_id == job.client_id and tunnel.session_id == job.session_id
            and tunnel.control_channel is job.channel and tunnel.agent is not None
            and tunnel.ready.is_set() and not tunnel.closed.is_set()
            and tunnel.agent_credential_id == str(job.channel.credential_id)
            and tunnel.agent_token_version == job.channel.token_version,
            "Machine relay ownership differs")
    row = session.get(RemoteDesktopSession, job.session_id)
    starts = events(session, job.session_id, rd.FUNCTIONAL_START)
    transports = events(session, job.session_id, rd.FUNCTIONAL_TRANSPORT)
    require(rd.is_functional_probe(row) and row.status == "connected"
            and utc(now) < utc(row.expires_at) and len(starts) == len(transports) == 1
            and transports[0].id == job.tunnel_id, "Current native relay journal unavailable")
    rd._functional_transport(row, starts[0], transports[0], job.bound, now=now)
    options = {"observation": observation} if observation is not None else {}
    with _timed("rd_identity"):
        bound = rd.functional_context(session, job.client_id,
            runtime_commit=job.bound["runtime_commit"], now=now, execution=True, **options)
        require(bound == job.bound, "Current native installation differs")
    with _timed("ls_identity"):
        ls_bound = marker.context(session, job.client_id,
            runtime_commit=bound["runtime_commit"], now=now, execution=True, **options)
    from .clientflow_qualification_media_overlap import SHARED
    require(ls_bound is not None and all(ls_bound[k] == bound[k] for k in SHARED),
            "Current Livestream installation differs")
    return row, {"rd": bound, "livestream": ls_bound, "tunnel_id": job.tunnel_id,
                 "deadline": utc(row.expires_at).isoformat()}


def exclusive(session, cid, sid, *, now):
    # Check both durable and ephemeral viewer identities; never subtract an
    # unknown viewer from an aggregate count or stop an operator's stream.
    count = media.active_viewer_count(session, cid)
    own = principal_key(sid)
    foreign = session.exec(select(LivestreamV2Viewer.id).where(
        LivestreamV2Viewer.client_id == cid,
        LivestreamV2Viewer.ended_at.is_(None),
        LivestreamV2Viewer.principal_key != own
    ).limit(1)).first()
    require(foreign is None and all(key == own for _, key in media.ephemeral_viewer_keys(
        cid, lease_seconds=media.VIEWER_LEASE_SECONDS, now=utc(now).replace(tzinfo=None))),
        "Foreign Livestream viewer present")
    return count


def admit(session, job, *, now):
    """Called internally by a future explicitly coordinated worker only."""
    with _timed("admit_total", always=True):
        with _timed("client_lock", always=True):
            managed.lock_system_client(session, job.client_id)
        with ExecutionObservation(session, job.client_id, job.bound["runtime_commit"], now) as observation:
            return _admit_locked(session, job, now=now, observation=observation)


def _admit_locked(session, job, *, now, observation):
    with _timed("relay", always=True):
        _, binding = exact_relay(session, job, now=now, observation=observation)
    with _timed("quiescence", always=True):
        managed.require_quiescent_release_authority(session, now=now)
    rows = journal(session, job.session_id)
    require(not rows and not marker.has_active_job(session, job.client_id)
            and not media.explicit_stop_latched(session, job.client_id),
            "Livestream qualification lane occupied")
    with _timed("marker_journal", always=True):
        proof = marker.observe(session, job.client_id, runtime_commit=job.bound["runtime_commit"],
                               now=now, execution=True, observation=observation)
    require(proof is not None and proof.get("actual_browser_frames_verified") is True
            and proof.get("expected_content_verified") is True
            and proof.get("deployment_id") == job.bound["deployment_id"]
            and proof.get("boot_id") == job.bound["boot_id"],
            "Independent decoded marker proof required")
    with _timed("exclusive_and_append", always=True):
        exclusive(session, job.client_id, job.session_id, now=now)
        require(not viewer_rows(session, job.client_id, job.session_id)
                and media.current_generation(session, job.client_id) is None,
                "Prior media generation must retire before coordinated start")
        append(session, job.session_id, START, {"binding": binding}, rows, now=now)
    return binding


def current_lane(session, job, *, now):
    with _timed("client_lock"):
        managed.lock_system_client(session, job.client_id)
    with _timed("live_lane_binding"):
        with ExecutionObservation(session, job.client_id, job.bound["runtime_commit"], now) as observation:
            _, binding = exact_relay(session, job, now=now, observation=observation)
    with _timed("live_lane_quiescence"):
        managed.require_quiescent_release_authority(session, now=now, batch=True)
    with _timed("live_lane_journal"):
        rows = journal(session, job.session_id)
        require(rows and rows[-1].event_type != CLOSE
                and rows[0].details == {"index": 0, "binding": binding}
                and utc(now) < stamp(binding["deadline"])
                and not marker.has_active_job(session, job.client_id)
                and not media.explicit_stop_latched(session, job.client_id),
                "Coordinated viewer lane unavailable")
    with _timed("live_lane_exclusive"):
        count = exclusive(session, job.client_id, job.session_id, now=now)
    return count, rows


def admit_identity(rows, viewer_id, source, *, now):
    """Bound the production v3 protocol to the one reviewed exercise."""
    root = root_id(viewer_id)
    require(isinstance(source, str) and PRESENCE.fullmatch(source) is not None,
            "Exact desktop visibility required")
    presence = PRESENCE.fullmatch(source)
    found = next((row for row in rows if row.viewer_id == viewer_id), None)
    if found is not None:
        old = PRESENCE.fullmatch(found.source or "")
        require(found.ended_at is None and old is not None
                and int(presence[2]) >= int(old[2])
                and (presence[1] == old[1] or int(presence[2]) > int(old[2])),
                "Retired or stale viewer heartbeat")
        require(all(row is found or row.ended_at is not None for row in rows),
                "Overlapping machine viewers")
        return found
    require(len(rows) < MAX_LEASES and presence[1] == "visible"
            and all(row.ended_at is not None for row in rows),
            "New machine viewer requires visible, retired predecessor")
    if not rows:
        require(root == viewer_id, "Initial viewing root required")
        return None
    roots = [row for row in rows if root_id(row.viewer_id) == row.viewer_id]
    previous = rows[-1]
    if root != viewer_id:
        require(len(rows) == 1 and len(roots) == 1 and roots[0].viewer_id == root
                and previous.end_reason == "desktop_hidden_timeout"
                and utc(now) < utc(roots[0].created_at)+timedelta(seconds=media.DESKTOP_VIEW_SECONDS),
                "Resume must stay within the original viewing period")
    else:
        require(len(rows) == 2 and len(roots) == 1
                and previous.end_reason == "desktop_timeout"
                and utc(now) >= utc(roots[0].created_at)+timedelta(
                    seconds=media.DESKTOP_VIEW_SECONDS-RECEIPT_TOLERANCE_SECONDS),
                "Restart requires the original absolute retirement")
    return None


def require_retirement(rows, viewer_id, source, *, now):
    require(source in LEAVE, "Unknown machine viewer retirement")
    row = next((row for row in rows if row.viewer_id == viewer_id), None)
    require(row is not None, "Foreign viewer retirement")
    root = next((r for r in rows if r.viewer_id == root_id(viewer_id)), None)
    require(root is not None, "Viewing root missing")
    if source == "desktop_hidden_timeout":
        if row.ended_at is None:
            require((PRESENCE.fullmatch(row.source or "") or ["", ""])[1] == "hidden"
                    and utc(now) >= utc(row.last_seen_at)+timedelta(
                        seconds=media.DESKTOP_HIDDEN_SECONDS-RECEIPT_TOLERANCE_SECONDS),
                    "Hidden retirement is premature")
        else:
            require(row.end_reason == "desktop_hidden_timeout", "Hidden retirement differs")
    elif source == "desktop_absolute_timeout":
        require(utc(now) >= utc(root.created_at)+timedelta(
            seconds=media.DESKTOP_VIEW_SECONDS-RECEIPT_TOLERANCE_SECONDS)
            and (row.ended_at is None or row.end_reason == "desktop_timeout"),
            "Absolute retirement is premature or differs")
    return row


def playback_state(client_id, generation):
    """Running producer is insufficient for the first HLS fetch.

    Reuse the normal starting heartbeat. Do not retain bytes or sleep under
    the client lock. The independent media read still repeats all checks.
    """
    if generation is None or generation.state != "running":
        return generation.state if generation else None
    if getattr(generation, "last_manifest_at", None) is None:
        return "starting"
    try:
        playlist = marker.read_regular(Path(safe_client_dir(str(client_id))),
                                       "index.m3u8", media.MAX_HLS_MANIFEST_BYTES)
        if manifest_generation(playlist) != generation.id or not media._playlist_references(playlist):
            return "starting"
    except (OSError, ValueError, RuntimeError, HTTPException):
        return "starting"
    return "running"


def heartbeat(session, job, viewer_id, source, *, now):
    _, history = current_lane(session, job, now=now)
    owned = viewer_rows(session, job.client_id, job.session_id)
    previous = admit_identity(owned, viewer_id, source, now=now)
    transition = previous is None or previous.source != source
    require(not transition or len(history) <= MAX_TRANSITIONS, "Viewer transition budget exhausted")
    row, generation, _ = media.viewer_heartbeat(session, client_id=job.client_id,
        principal=principal(job.session_id), viewer_id=viewer_id, source=source)
    require(row.principal_key == principal_key(job.session_id) and row.ended_at is None
            and row.source == source, "Production viewer heartbeat differs")
    generation_id=generation.id if generation else None
    prior=next((event.details for event in reversed(history)
                if event.event_type==TRANSITION and event.details.get("operation")=="heartbeat"
                and event.details.get("viewer_id")==viewer_id),None)
    if transition or prior is None or prior["generation_id"]!=generation_id:
        # The production heartbeat allocates its viewer and may create its
        # generation after our admission timestamp. The journal must never
        # precede the actual durable effect it names (including microseconds).
        observed_at=max(utc(now),utc(row.created_at),utc(row.last_seen_at),
                        utc(generation.created_at) if generation is not None else utc(now))
        append(session, job.session_id, TRANSITION, {"operation": "heartbeat", "viewer_id": viewer_id,
            "source": source, "generation_id": generation.id if generation else None},
            history, now=observed_at)
    return {"viewer_id": row.viewer_id, "generation_id": generation.id if generation else None,
            "generation_state": playback_state(job.client_id, generation)}


# Allow one 60s durable Status report interval and one 15s presence
# heartbeat. The hint is not authority: the private read revalidates.
CONTROL_ROOM_MIN_WINDOW_SECONDS = 75
CONTROL_ROOM_HINT_TTL_SECONDS = 35


def control_room_window(rows, viewer_id, source, generation_state, *, now):
    """Only the resumed child has the long uninterrupted media window."""
    if (generation_state != "running" or not source.startswith("desktop_visible:")
            or len(rows) != 2 or root_id(viewer_id) == viewer_id):
        return 0
    root, child = rows
    if (root.viewer_id != root_id(viewer_id) or root.ended_at is None
            or root.end_reason != "desktop_hidden_timeout"
            or child.viewer_id != viewer_id or child.ended_at is not None
            or child.source != source):
        return 0
    remaining = (utc(root.created_at) + timedelta(seconds=media.DESKTOP_VIEW_SECONDS)
                 - utc(now)).total_seconds()
    return max(0, min(CONTROL_ROOM_HINT_TTL_SECONDS,
                      remaining - CONTROL_ROOM_MIN_WINDOW_SECONDS))


def leave(session, job, viewer_id, source, *, now):
    _, history = current_lane(session, job, now=now)
    rows = viewer_rows(session, job.client_id, job.session_id)
    require_retirement(rows, viewer_id, source, now=now)
    prior = [r for r in history if r.event_type == TRANSITION
             and r.details.get("operation") == "leave" and r.details.get("viewer_id") == viewer_id]
    if prior:
        require(len(prior) == 1 and prior[0].details["source"] == source,
                "Viewer retirement replay differs")
        _manifest_reads.retire(job.client_id,job.session_id,viewer_id)
        return {"viewer_id": viewer_id, "retired": True}
    require(len(history) <= MAX_TRANSITIONS, "Viewer transition budget exhausted")
    retired = media.viewer_leave(session, client_id=job.client_id,
        principal=principal(job.session_id), viewer_id=viewer_id, source=source)
    require(retired is not None and retired.ended_at is not None
            and retired.end_reason == media.DESKTOP_LEAVE_REASONS.get(source, "leave"),
            "Production viewer retirement differs")
    append(session, job.session_id, TRANSITION, {"operation": "leave", "viewer_id": viewer_id,
        "source": source, "generation_id": None}, history,
        now=max(utc(now),utc(retired.ended_at)))
    _manifest_reads.retire(job.client_id,job.session_id,viewer_id)
    return {"viewer_id": viewer_id, "retired": True}


def read_live_media(session, job, viewer_id, name, *, now):
    """Bounded live read, never an old snapshot or a generic media URL."""
    # This function is reached after the router verifies the agent's order.
    # Record only a fixed phase on denial. The public HTTP response remains
    # generic; neither request strings nor exception text reach the log.
    started = time.monotonic()
    stage = "lane"
    kind = "manifest" if name == "index.m3u8" else "media"
    try:
        count, _ = current_lane(session, job, now=now)
        stage = "viewer_identity"
        owned = viewer_rows(session, job.client_id, job.session_id)
        row = next((r for r in owned
                    if r.viewer_id == viewer_id), None)
        require(row is not None and row.ended_at is None, "Current machine viewer required")
        root = next((r for r in owned
                     if r.viewer_id == root_id(viewer_id)), None)
        stage = "viewer_deadline"
        cutoff, _ = media._desktop_cutoff(row, root, utc(now).replace(tzinfo=None))
        require(utc(now) < utc(cutoff), "Machine viewer expired")
        stage = "viewer_count"
        require(count == 1,
                "Machine viewer expired")
        stage = "running_generation"
        generation = media.current_generation(session, job.client_id)
        require(generation is not None and generation.state == "running"
                and rd._uuid(generation.id), "Current running media required")
        stage = "manifest_read"
        directory = Path(safe_client_dir(str(job.client_id)))
        playlist = marker.read_regular(directory, "index.m3u8", media.MAX_HLS_MANIFEST_BYTES)
        stage = "manifest_generation"
        require(manifest_generation(playlist) == generation.id, "Media generation changed")
        reader_key=(job.client_id,job.session_id,viewer_id,generation.id)
        references=media._playlist_references(playlist)
        if name == "index.m3u8":
            _manifest_reads.remember(reader_key,references)
            return playlist, "application/vnd.apple.mpegurl"
        stage = "media_name"
        require(isinstance(name, str) and re.fullmatch(
            r"g-"+re.escape(generation.id)+r"-(?:segment-[0-9]{9}\.(?:ts|m4s)|init\.mp4)", name),
            "Media name outside current manifest")
        stage = "manifest_membership"
        require(name in references or _manifest_reads.permits(reader_key,name),
                "Media name outside current or recently served manifest")
        stage = "media_read"
        raw = marker.read_regular(directory, name, marker.MAX_ITEM)
        # A generation switch during the file read cannot leak retired media.
        stage = "manifest_recheck_read"
        latest = marker.read_regular(directory, "index.m3u8", media.MAX_HLS_MANIFEST_BYTES)
        stage = "manifest_recheck_generation"
        require(manifest_generation(latest) == generation.id, "Media changed during read")
        return raw, "video/mp2t" if name.endswith(".ts") else "video/mp4"
    except Exception:
        logger.warning("clientflow_coordinated_media_denied kind=%s stage=%s elapsed_ms=%d",
                       kind, stage, round((time.monotonic() - started) * 1000))
        raise

def close(session, cid, sid, *, now):
    """Only retire own identities; callable after relay or binding loss."""
    managed.lock_system_client(session, cid)
    rows = journal(session, sid)
    if not rows or rows[-1].event_type == CLOSE:
        _manifest_reads.retire(cid,sid)
        return
    binding = rows[0].details["binding"]
    require(binding["rd"]["client_id"] == cid and rd._uuid(sid), "Viewer cleanup identity differs")
    for row in viewer_rows(session, cid, sid):
        if row.ended_at is None:
            media.viewer_leave(session, client_id=cid, principal=principal(sid),
                viewer_id=row.viewer_id, source="qualification_closed")
    # Normal viewer reconciliation owns producer stop; never explicitly stop
    # another viewer or override a manual stop latch.
    retired=viewer_rows(session,cid,sid)
    require(all(row.ended_at is not None for row in retired),
            "Machine viewer retirement incomplete")
    # Same chronology contract for terminal cleanup, including an explicit
    # viewer_leave performed by the close operation itself.
    observed_at=max([utc(now),*(utc(row.ended_at) for row in retired)])
    append(session, sid, CLOSE, {"binding": binding}, rows, now=observed_at)
    _manifest_reads.retire(cid,sid)
    # This is server chronology only. Never log raw identifiers or
    # infer that a viewer heartbeat proves a rendered browser frame.
    if len(retired) < MAX_LEASES:
        absolute = any(r.event_type == TRANSITION and
                       r.details.get("source") == "desktop_absolute_timeout" for r in rows)
        logging.getLogger("uvicorn.error").info(
            "machine_coordinated_viewer_shortfall viewers=%d absolute_leave=%s",
            len(retired), absolute)


def verify_trace(rows, *, sid, binding, now, timings=None):
    """Supporting server receipt only. No CDP visibility or pixel inference."""
    require(isinstance(rows, list) and 2 <= len(rows) <= MAX_TRANSITIONS+2
            and rows[0].event_type == START and rows[-1].event_type == CLOSE
            and rows[0].details == {"index": 0, "binding": binding}
            and rows[-1].details == {"index": len(rows)-1, "binding": binding}
            and all(server_event(r) and r.remote_desktop_session_id == sid
                    and r.details.get("index") == i for i, r in enumerate(rows))
            and all(utc(a.created_at) <= utc(b.created_at) for a,b in zip(rows,rows[1:]))
            and utc(rows[-1].created_at) <= min(utc(now), stamp(binding["deadline"])),
            "Invalid coordinated viewer trace")
    transitions = rows[1:-1]
    require(all(r.event_type == TRANSITION and set(r.details) ==
                {"index", "operation", "viewer_id", "source", "generation_id"} for r in transitions),
            "Invalid viewer transition")
    # Keep only visibility changes, not repeated heartbeat revisions.
    parts = []
    for row in transitions:
        value = row.details
        root_id(value["viewer_id"])
        if value["operation"] == "heartbeat":
            match = PRESENCE.fullmatch(value["source"])
            require(match is not None, "Invalid viewer visibility")
            phase = match[1]
        else:
            require(value["operation"] == "leave" and value["source"] in LEAVE,
                    "Invalid viewer retirement")
            phase = value["source"]
        key = (value["viewer_id"], phase)
        if not parts or parts[-1][0] != key:
            parts.append((key, row))
    require(len(parts) in (8, 9), "Exact coordinated lifecycle not observed")
    ((first, _), start), ((a, p1), hide), ((b, p2), show), ((c, p3), long_hide), \
        ((d, p4), hidden_end), ((child, p5), resume), ((e, p6), absolute_end), \
        ((restart, p7), restarted) = parts[:8]
    require(parts[0][0][1] == "visible" and root_id(first) == first
            and a == b == c == d == first and (p1,p2,p3,p4) ==
                ("hidden","visible","hidden","desktop_hidden_timeout")
            and root_id(child) == first and child != first and e == child
            and p5 == "visible" and p6 == "desktop_absolute_timeout"
            and root_id(restart) == restart and restart != first and p7 == "visible"
            and (not len(parts) == 9 or parts[8][0] == (restart, "qualification_closed")),
            "Viewer identities or lifecycle sequence differ")
    short = (utc(show.created_at)-utc(hide.created_at)).total_seconds()
    long = (utc(hidden_end.created_at)-utc(long_hide.created_at)).total_seconds()
    total = (utc(absolute_end.created_at)-utc(start.created_at)).total_seconds()
    require(0 < short < media.DESKTOP_HIDDEN_SECONDS+RECEIPT_TOLERANCE_SECONDS
            and long >= media.DESKTOP_HIDDEN_SECONDS-RECEIPT_TOLERANCE_SECONDS
            and media.DESKTOP_VIEW_SECONDS-RECEIPT_TOLERANCE_SECONDS <= total
                <= media.DESKTOP_VIEW_SECONDS+RECEIPT_TOLERANCE_SECONDS
            and utc(resume.created_at) < utc(start.created_at)+timedelta(seconds=media.DESKTOP_VIEW_SECONDS)
            and utc(restarted.created_at) >= utc(absolute_end.created_at),
            "Server viewer chronology differs")
    if timings is not None:
        timings.update(short_hidden_ms=round(short*1000),long_hidden_ms=round(long*1000),
                       absolute_ms=round(total*1000))
    return {"server_viewer_lifecycle_reverified": True, "browser_playback_verified": False,
            "tab_visibility_verified": False, "concurrent_operator_ui_verified": False,
            "physical_qualification": False, "promotion_authorized": False, "deployment_authorized": False}


def validate_short_hidden_bounds(value, short_hidden_ms, server_short_ms):
    require(isinstance(value, dict) and set(value) == {"minimum", "maximum"}
            and all(type(v) is int for v in value.values())
            and 27000 <= value["minimum"] <= value["maximum"] < 30000
            and type(short_hidden_ms) is int and short_hidden_ms == value["maximum"]
            and type(server_short_ms) is int
            and value["minimum"]-RECEIPT_TOLERANCE_SECONDS*1000 <= server_short_ms
                <= value["maximum"]+RECEIPT_TOLERANCE_SECONDS*1000,
            "Bounded browser hidden interval differs from authenticated server chronology")


class ReceiptRejected(ValueError):
    """Only internal, fixed phase names may reach the service log."""

    def __init__(self, stage):
        super().__init__("Coordinated receipt rejected")
        self.stage = stage


@contextmanager
def _receipt_step(stage):
    try:
        yield
    except ReceiptRejected:
        raise
    except Exception as exc:
        raise ReceiptRejected(stage) from exc


def verify_browser_receipt(value, rows, *, sid, binding, now):
    """Correlate the owned browser receipt with the independent server trace.

    This is still a supporting receipt: durable authenticated worker result,
    current installation and functional RDP proof must be checked separately.
    """
    timings={}
    with _receipt_step("viewer_trace"):
        verify_trace(rows,sid=sid,binding=binding,now=now,timings=timings)
    legacy_fields={"root","child","restart","generations",
        "video_geometry","short_hidden_ms","long_hidden_ms","absolute_ms"}
    require(isinstance(value,dict),"Exact coordinated browser receipt required")
    version=value.get("schema_version",1)
    require((set(value)==legacy_fields and version==1) or
        (type(version) is int and version==2
         and set(value)==legacy_fields|{"schema_version","short_hidden_bounds_ms"}),
        "Exact coordinated browser receipt required")
    if version==2:
        with _receipt_step("short_switch"):
            validate_short_hidden_bounds(value["short_hidden_bounds_ms"],value["short_hidden_ms"],
                                         timings["short_hidden_ms"])
    with _receipt_step("viewer_identity"):
        root,child,restart=(value[k] for k in ("root","child","restart"))
        require(root_id(root)==root and root_id(child)==root and child!=root
                and root_id(restart)==restart and restart!=root,"Browser viewer identity differs")
    with _receipt_step("browser_generations"):
        receipts=[r.details for r in rows if r.event_type==TRANSITION and r.details["operation"]=="heartbeat"]
        generations=value["generations"]
        require(isinstance(generations,list) and len(generations)==3
                and all(rd._uuid(g) for g in generations)
                and all(any(r["viewer_id"]==identity and r["generation_id"]==generation
                            for r in receipts) for identity,generation in zip((root,child,restart),generations)),
                "Browser generation not in authenticated viewer journal")
    with _receipt_step("video_geometry"):
        geometry=value["video_geometry"]
        require(isinstance(geometry,dict) and set(geometry)=={"width","height"}
                and all(type(v) is int and 16<=v<=8192 for v in geometry.values())
                and geometry["width"]*geometry["height"]<=32*1024*1024,
                "Browser video geometry differs")
        physical=binding["rd"]["physical_display"]
        require(abs(geometry["width"]*physical["height"]-geometry["height"]*physical["width"])
                <=max(physical.values())*4,"Browser video proportions differ")
    # Stage names come only from this fixed list. No raw clock, duration,
    # session identity or client-supplied field name reaches the log.
    for field, low, high, phase in (
            ("short_hidden_ms", 24000, 29999, "short_hidden"),
            ("long_hidden_ms", 29000, 37000, "long_hidden"),
            ("absolute_ms", 177000, 185000, "absolute")):
        with _receipt_step(phase + "_range"):
            require(type(value[field]) is int and low <= value[field] <= high,
                    "Browser lifecycle duration outside bounds")
        with _receipt_step(phase + "_skew"):
            require(abs(value[field] - timings[field]) <= RECEIPT_TOLERANCE_SECONDS * 1000,
                    "Browser lifecycle timing differs from authenticated server chronology")
    result={"browser_receipt_matches_server":True,"physical_qualification":False,
            "promotion_authorized":False,"deployment_authorized":False}
    if version==2:
        result.update(coordinated_browser_receipt_version=2,bounded_short_tab_switch_reverified=True)
    return result



def verified_binding_interval(session,sid,bound,binding,transport,proof,rows):
    """Use independently retired transport, never the later cleanup timestamp."""
    from .clientflow_qualification_media_overlap import SHARED
    row=session.get(RemoteDesktopSession,sid)
    require(row is not None and row.id==sid and isinstance(binding,dict)
            and set(binding)=={"rd","livestream","tunnel_id","deadline"}
            and isinstance(binding["livestream"],dict) and binding["rd"]==bound
            and binding["tunnel_id"]==transport.id
            and all(binding["livestream"].get(k)==bound[k] for k in SHARED)
            and stamp(binding["deadline"])==utc(row.expires_at),
            "Coordinated evidence binding differs")
    # rd_journal has already validated this exact proof and its cleanup receipt.
    require(isinstance(proof.details,dict) and "transport_retired_at" in proof.details
            and isinstance(proof.details.get("result"),dict)
            and "input_completed" in proof.details["result"],
            "Independent retired transport and input completion required")
    retired=stamp(proof.details["transport_retired_at"])
    require(bool(rows) and utc(transport.created_at)<=utc(rows[0].created_at)
            <=utc(rows[-1].created_at)<=retired==utc(row.disconnected_at)
            <=min(utc(row.expires_at),utc(proof.created_at)),
            "Coordinated evidence outside authenticated RD interval")


def verify_generation_history(session, value, rows, *, client_id, now):
    """Corroborate each browser generation with the durable publisher row.

    A viewer heartbeat can identify a starting generation, but it does not
    establish that media was published. The browser receipt must already
    have been checked against the exact viewer journal and RD interval.
    """
    admitted=utc(rows[0].created_at)
    closed=utc(rows[-1].created_at)
    for ident in set(value["generations"]):
        generation=session.get(LivestreamV2Generation,ident)
        require(generation is not None and generation.id==ident
                and generation.client_id==client_id
                and generation.state in {"running","stopping","stopped","superseded"}
                and generation.error_code is None
                and all(getattr(generation,k) is not None for k in (
                    "created_at","started_at","last_manifest_at","last_upload_at"))
                and type(generation.last_sequence) is int and generation.last_sequence>=0,
                "Coordinated media publication history unavailable")
        with _receipt_step("publication_chronology"):
            require(admitted<=utc(generation.created_at)<=utc(generation.started_at)<=closed
                    and utc(generation.started_at)<=utc(generation.last_manifest_at)
                        <=utc(generation.last_upload_at),
                    "Coordinated media publication chronology differs")
        with _receipt_step("upload_cutoff"):
            require(utc(generation.last_upload_at) <= utc(now),
                    "Coordinated media publication chronology differs")
        # At least one real viewer heartbeat named this generation inside
        # the lane. Do not equate later publication alone with playback.
        with _receipt_step("generation_heartbeat"):
            require(any(r.event_type==TRANSITION and r.details["operation"]=="heartbeat"
                        and r.details["generation_id"]==ident
                        and utc(generation.created_at)<=utc(r.created_at)<=closed for r in rows),
                    "Coordinated generation not observed inside viewer lane")


def _receipt_time():
    return datetime.now(timezone.utc)


def record_browser_receipt(session, sid, bound, value, *, now):
    """Store a completed exercise, never extend the retired relay.

    The caller samples now before entering this transaction. It remains
    the upper bound for the already completed RD and viewer journals.
    Media publication also takes the Client row lock. After waiting for
    that lock, use a fresh server clock for the live state we can now see.
    """
    from .clientflow_qualification_media_overlap import journal as rd_journal

    with _receipt_step("client_lock"):
        managed.lock_system_client(session, bound["client_id"])
    with _receipt_step("observation_clock"):
        observed_at = _receipt_time()
        require(observed_at >= utc(now), "Server observation clock regressed")
    with _receipt_step("rd_identity"):
        with ExecutionObservation(session, bound["client_id"], bound["runtime_commit"], observed_at) as observation:
            require(rd.functional_context(session, bound["client_id"], runtime_commit=bound["runtime_commit"],
                    now=observed_at, execution=True, observation=observation) == bound, "Current RDP binding differs")
            with _receipt_step("livestream_identity"):
                current = marker.context(session, bound["client_id"], runtime_commit=bound["runtime_commit"],
                                         now=observed_at, execution=True, observation=observation)
    with _receipt_step("rd_journal"):
        transport, proof = rd_journal(session, sid, bound, now=now)
    with _receipt_step("viewer_journal"):
        rows = journal(session, sid)
        require(bool(rows), "Missing coordinated viewer evidence")
        binding = rows[0].details["binding"]
    with _receipt_step("duplicate"):
        require(not events(session, sid, rd.COORDINATED_BROWSER_PROOF), "Duplicate coordinated browser evidence")
    with _receipt_step("relay_interval"):
        verified_binding_interval(session, sid, bound, binding, transport, proof, rows)
    with _receipt_step("livestream_binding"):
        require(current == binding["livestream"], "Current Livestream binding differs")
    with _receipt_step("browser_receipt"):
        verify_browser_receipt(value, rows, sid=sid, binding=binding, now=now)
    with _receipt_step("generation_history"):
        verify_generation_history(session, value, rows, client_id=bound["client_id"], now=observed_at)
    with _receipt_step("journal_insert"):
        session.add(RemoteDesktopSessionEvent(id=str(uuid.uuid4()), remote_desktop_session_id=sid,
            event_type=rd.COORDINATED_BROWSER_PROOF, created_at=observed_at.replace(tzinfo=None),
            details={"binding": binding, "rd_proof_id": proof.id, "receipt": value}))


def child_window(value, rows):
    """Return only the durable resumed interval. Caller verifies the RD journal."""
    generation = value["generations"][1]
    events = [row for row in rows if row.event_type == TRANSITION
              and row.details["viewer_id"] == value["child"]]
    admitted = [row for row in events if row.details["operation"] == "heartbeat"
                and row.details["source"].startswith("desktop_visible:")
                and row.details["generation_id"] == generation]
    ended = [row for row in events if row.details["operation"] == "leave"
             and row.details["source"] == "desktop_absolute_timeout"]
    if admitted and len(ended) == 1:
        return generation, utc(admitted[0].created_at), utc(ended[0].created_at)
    return None


def contains_pair(window, first, last):
    if window is None:
        return False
    generation, opened, closed = window
    return (generation == first["media"]["generation_id"] == last["media"]["generation_id"]
            and opened <= stamp(first["sampled_at"])
            < stamp(last["media"]["last_manifest_at"]) <= stamp(last["sampled_at"]) <= closed)


def control_pair_in_child_window(value, rows, first, last):
    """Correlate independently validated private read metadata, not values.

    A valid independent Control Room proof can be outside this particular
    viewer exercise. Such a proof is not invalid; it simply does not prove
    the combined window. Never substitute temporal proximity for identity.
    """
    return contains_pair(child_window(value, rows), first, last)


def observe_browser_receipt(session, client_id, functional, *, runtime_commit, now, control_pair=None, windows=None):
    """Read-only revalidation; never promotes a release by itself."""
    from .clientflow_qualification_media_overlap import journal as rd_journal
    sid=functional.get("session_id")
    if not rd._uuid(sid):
        return None
    receipts=events(session,sid,rd.COORDINATED_BROWSER_PROOF)
    if not receipts:
        return None
    require(len(receipts)==1,"Ambiguous coordinated browser evidence")
    bound=rd.functional_context(session,client_id,runtime_commit=runtime_commit,now=now)
    if bound is None:
        return None
    transport,proof=rd_journal(session,sid,bound,now=now)
    row=receipts[0]
    value=row.details
    require(server_event(row) and row.remote_desktop_session_id==sid
            and row.event_type==rd.COORDINATED_BROWSER_PROOF
            and utc(proof.created_at)<=utc(row.created_at)<=utc(now)
            and isinstance(value,dict) and set(value)=={"binding","rd_proof_id","receipt"}
            and value["rd_proof_id"]==proof.id,"Invalid coordinated browser journal")
    binding=value["binding"]
    rows=journal(session,sid)
    verified_binding_interval(session,sid,bound,binding,transport,proof,rows)
    current=marker.context(session,client_id,runtime_commit=runtime_commit,now=now)
    if current!=binding["livestream"]:
        return None
    result=verify_browser_receipt(value["receipt"],rows,sid=sid,binding=binding,now=now)
    verify_generation_history(session,value["receipt"],rows,client_id=client_id,now=now)
    if windows is not None and result.get("coordinated_browser_receipt_version") == 2:
        # Never pass this internal window through HTTP or persist it in a
        # report. It lives for one client in one repeatable-read transaction.
        window = child_window(value["receipt"], rows)
        if window is not None:
            require(not windows and functional["deployment_id"] == bound["deployment_id"]
                    and functional["boot_id"] == bound["boot_id"]
                    and functional["runtime_commit"] == bound["runtime_commit"] == runtime_commit
                    and functional["credential_id"] == bound["credential_id"]
                    and bound["client_id"] == client_id, "Functional RD window differs")
            windows[sid] = window
    if control_pair is not None:
        first,last=control_pair
        result["coordinated_rd_livestream_control_pair_reverified"]=control_pair_in_child_window(
            value["receipt"],rows,first,last)
    return result
