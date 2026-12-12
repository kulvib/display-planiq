"""Server-owned evidence of actual media publication during a functional RDP tunnel.

This is not concurrent operator playback or tab visibility. Samples are taken
by the native relay, not from a browser result or a public event endpoint.
No new viewer, capture, command, credential, privilege or media read.
"""
from datetime import datetime
import uuid

from sqlmodel import select

from . import clientflow_native_rdp_qualification as rd
from . import clientflow_livestream_browser_qualification as ls
from .clientflow_rd_qualification_binding import require, utc
from .clientflow_file_qualification import events, server_event
from .livestream_v2_models import LivestreamV2AgentStatus, LivestreamV2Generation
from .remote_desktop_session_models import RemoteDesktopSession, RemoteDesktopSessionEvent

EVENT = rd.FUNCTIONAL_MEDIA_OVERLAP
DENIED = (ValueError, RuntimeError, OSError, TypeError, KeyError, AttributeError)
SHARED = ("client_id", "deployment_id", "release_id", "bundle_sha256",
          "runtime_commit", "boot_id", "installation_completed_at")
SAMPLE_KEYS = {"binding", "generation_id", "sampled_at", "manifest_at",
               "upload_at", "sequence", "generation_started_at"}


def stamp(value):
    require(isinstance(value, str) and len(value) <= 64, "Invalid media timestamp")
    parsed = datetime.fromisoformat(value)
    require(parsed.tzinfo is not None, "Media timestamp must have timezone")
    return utc(parsed)


def sample(session, bound, *, now):
    """Observe actual authenticated manifest publication, without changing it."""
    from scripts.clientflow_qualification_live_runtime import _livestream_publication
    media = ls.context(session, bound["client_id"], runtime_commit=bound["runtime_commit"], now=now)
    if media is None or any(media[k] != bound[k] for k in SHARED):
        return None
    status = session.exec(select(LivestreamV2AgentStatus).where(
        LivestreamV2AgentStatus.client_id == bound["client_id"])).one_or_none()
    generations = session.exec(select(LivestreamV2Generation).where(
        LivestreamV2Generation.client_id == bound["client_id"],
        LivestreamV2Generation.state.in_(("starting", "running", "stopping"))).limit(2)).all()
    publication = _livestream_publication(status, generations, client_id=bound["client_id"],
        now=now, completed_at=stamp(bound["installation_completed_at"]))
    generation = generations[0]
    # The sample may execute just after relay closure. Never use a later
    # manifest/upload or status report as evidence of an earlier overlap.
    require(utc(status.updated_at) <= utc(now), "Media status is newer than checkpoint")
    return {"binding": media, "generation_id": generation.id,
            "sampled_at": utc(now).isoformat(),
            "manifest_at": publication["manifest_reported_at"],
            "upload_at": utc(generation.last_upload_at).isoformat(),
            "sequence": publication["observed_sequence_range"][1],
            "generation_started_at": utc(generation.started_at).isoformat()}


def validate_pair(first, last, *, bound, transport_at, closed_at, proof_at, now):
    require(all(isinstance(x, dict) and set(x) == SAMPLE_KEYS for x in (first, last)),
            "Exact media checkpoints required")
    require(isinstance(first["binding"], dict) and first["binding"] == last["binding"]
            and all(first["binding"][k] == bound[k] for k in SHARED)
            and first["generation_id"] == last["generation_id"]
            and str(uuid.UUID(first["generation_id"])) == first["generation_id"]
            and first["generation_started_at"] == last["generation_started_at"],
            "Media generation or authenticated epoch changed")
    for x in (first, last):
        require(type(x["sequence"]) is int and x["sequence"] >= 0
                and stamp(bound["installation_completed_at"]) <= stamp(x["generation_started_at"])
                <= stamp(x["manifest_at"]) <= stamp(x["upload_at"]) <= stamp(x["sampled_at"]),
                "Invalid checkpoint chronology")
    require(utc(transport_at) <= stamp(first["sampled_at"]) < stamp(last["manifest_at"])
            <= stamp(last["sampled_at"]) == utc(closed_at) <= utc(proof_at) <= utc(now)
            and first["sequence"] < last["sequence"],
            "No manifest advance within the connected relay window")
    return {"server_media_publication_during_verified_rdp": True,
            "generation_id": first["generation_id"],
            "manifest_sequence_advance": last["sequence"] - first["sequence"],
            "browser_playback_verified": False, "tab_visibility_verified": False,
            "concurrent_operator_ui_verified": False}


def journal(session, sid, bound, *, now):
    row = session.get(RemoteDesktopSession, sid)
    starts = events(session, sid, rd.FUNCTIONAL_START)
    transports = events(session, sid, rd.FUNCTIONAL_TRANSPORT)
    proofs = events(session, sid, rd.FUNCTIONAL_PROOF)
    require(row is not None and row.id == sid and len(starts) == len(transports) == len(proofs) == 1,
            "Verified RDP journal required")
    rd.verify_functional(row, starts[0], transports[0], proofs[0], bound, now=now)
    return transports[0], proofs[0]


def record(session, sid, bound, first, last, closed_at, *, now):
    if first is None or last is None or closed_at is None:
        return
    from . import clientflow_managed_rollout as managed
    managed.lock_system_client(session, bound["client_id"])
    require(rd.functional_context(session, bound["client_id"], runtime_commit=bound["runtime_commit"],
                now=now, execution=True) == bound, "Current RDP binding changed")
    transport, proof = journal(session, sid, bound, now=now)
    validate_pair(first, last, bound=bound, transport_at=transport.created_at,
                  closed_at=closed_at, proof_at=proof.created_at, now=now)
    current = ls.context(session, bound["client_id"], runtime_commit=bound["runtime_commit"], now=now)
    require(current == first["binding"] and not events(session, sid, EVENT),
            "Media binding changed or evidence already recorded")
    session.add(RemoteDesktopSessionEvent(id=str(uuid.uuid4()), remote_desktop_session_id=sid,
        event_type=EVENT, created_at=utc(now).replace(tzinfo=None),
        details={"binding": bound, "tunnel_id": transport.id, "first": first, "last": last,
                 "closed_at": utc(closed_at).isoformat()}))


def observe(session, client_id, functional, *, runtime_commit, now):
    """Read only, and only after an independently verified functional result."""
    sid = functional.get("session_id")
    if not isinstance(sid, str):
        return None
    receipts = events(session, sid, EVENT)
    if not receipts:
        return None
    require(len(receipts) == 1, "Ambiguous media overlap journal")
    receipt = receipts[0]
    bound = rd.functional_context(session, client_id, runtime_commit=runtime_commit, now=now)
    if bound is None:
        return None
    transport, proof = journal(session, sid, bound, now=now)
    value = receipt.details
    require(server_event(receipt) and receipt.remote_desktop_session_id == sid
            and receipt.event_type == EVENT and utc(proof.created_at) <= utc(receipt.created_at) <= utc(now)
            and isinstance(value, dict) and set(value) == {"binding","tunnel_id","first","last","closed_at"}
            and value["binding"] == bound and value["tunnel_id"] == transport.id,
            "Media overlap journal differs")
    result = validate_pair(value["first"], value["last"], bound=bound,
        transport_at=transport.created_at, closed_at=stamp(value["closed_at"]),
        proof_at=proof.created_at, now=now)
    current = ls.context(session, client_id, runtime_commit=runtime_commit, now=now)
    if current is None or current != value["first"]["binding"]:
        return None
    return result
