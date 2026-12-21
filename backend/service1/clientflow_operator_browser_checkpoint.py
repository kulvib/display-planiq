"""Read-only, authenticated live-browser correlation, never release authority.

The ordinary superadmin route owns admission. Server observations are
independently derived from the exact installation, ordinary native RD relay
journal and actual HLS publication. No caller-supplied PASS, no new credential,
no persisted acceptance. Raw identities are not exported.
"""
import hashlib
import json
import logging

from . import clientflow_native_rdp_qualification as rd
from . import clientflow_livestream_browser_qualification as ls
from . import clientflow_qualification_media_overlap as overlap
from .clientflow_qualification_installation import resolve
from .clientflow_rd_qualification_binding import require, utc
from .remote_desktop_session_models import RemoteDesktopSession, RemoteDesktopSessionEvent

DENIED = (ValueError, RuntimeError, OSError, TypeError, KeyError, AttributeError)
logger = logging.getLogger(__name__)


def _pending(reason):
    # This server-side reason is diagnostic only; the signed response
    # contract and the fail-closed admission/qualification remain unchanged.
    target = logger if logger.isEnabledFor(logging.INFO) else logging.getLogger("uvicorn.error")
    target.info("operator_browser_checkpoint_pending reason=%s", reason)


def _media_pending_reason(exc):
    # Exact constant match only: do not log payloads, exception text or IDs.
    return {
        "Current generation absent or ambiguous": "media_generation_missing",
        "Generation media evidence incomplete": "media_publication_incomplete",
        "Producer and uploader do not corroborate published media": "media_agent_corroboration_missing",
        "Media status is newer than checkpoint": "media_snapshot_chronology",
        "Status payload missing": "media_status_missing",
    }.get(str(exc), "media_validation_denied") if isinstance(exc, ValueError) else "media_observation_unavailable"


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=True).encode("ascii")).hexdigest()


def epoch_digest(rd_bound, ls_bound, revision):
    require(isinstance(rd_bound, dict) and isinstance(ls_bound, dict)
            and all(rd_bound[k] == ls_bound[k] for k in overlap.SHARED)
            and type(revision) is int and revision > 0,
            "RD and Livestream installation identity differs")
    return digest(["operator-epoch-v1", rd_bound, ls_bound, revision])


def _mark(trace, phase):
    if trace is not None:
        trace.mark(phase)


def ordinary_rd(session, bound, user_id, relay, *, now, trace=None):
    if relay is None:
        return None
    _mark(trace, "rd_credential")
    sid, tid, credential_id, token_version = relay
    require(credential_id == bound["credential_id"] and token_version == bound["token_version"],
            "Live relay credential changed")
    _mark(trace, "rd_session")
    row = session.get(RemoteDesktopSession, sid)
    require(row is not None and row.id == sid and row.client_id == bound["client_id"]
            and row.requested_by_user_id == user_id
            and row.status in ("authorized", "connected") and row.disconnected_at is None
            and utc(row.expires_at) > utc(now), "Live ordinary RD session changed")
    # The canonical receipt primary key is the tunnel ID (rd.record).
    # Never select an old receipt or truncate a reconnecting session's
    # history to its earliest three transport events.
    _mark(trace, "rd_receipt")
    receipt = session.get(RemoteDesktopSessionEvent, tid)
    if receipt is None:
        _pending("native_transport_receipt_missing")
        return None
    require(receipt.id == tid, "Native relay receipt identity differs")
    _mark(trace, "rd_transport")
    proof = rd.verify(row, receipt, bound, now=now)
    require(proof["encrypted_bidirectional_transport_observed"] is True,
            "Ordinary relay observation missing")
    return digest(["operator-rd-v1", sid, tid])


def observe(session, client_id, *, user_id, auth_binding, runtime_commit, now, relay, trace=None):
    from scripts.clientflow_qualification_control_room import observe as control_room
    from scripts.clientflow_qualification_release_administration import reader, compare_projection

    require(type(client_id) is int and client_id > 0 and type(user_id) is int and user_id > 0,
            "Exact client and actor required")
    require(isinstance(auth_binding, str) and len(auth_binding) == 64,
            "Active browser session required")
    _mark(trace, "installation")
    epoch, policy = resolve(session, client_id)
    _mark(trace, "rd_binding")
    rd_bound = rd.context(session, client_id, runtime_commit=runtime_commit, now=now)
    require(isinstance(rd_bound, dict), "Current RD binding missing")
    _mark(trace, "ls_binding")
    ls_bound = ls.context(session, client_id, runtime_commit=runtime_commit, now=now)
    require(isinstance(ls_bound, dict), "Current Livestream binding missing")
    _mark(trace, "shared_epoch")
    identity = epoch_digest(rd_bound, ls_bound, policy.revision)
    require(rd_bound["deployment_id"] == epoch.id and policy.enabled is False,
            "Exact closed installation required")
    _mark(trace, "release_projection")
    admin = compare_projection(reader(session)(), policy, client_id=client_id,
                               completed_at=epoch.completed_at, now=now)
    require(admin is not None, "Live release projection not verified")
    _mark(trace, "control_projection")
    control = control_room(session, client_id, policy, now=now,
                           completed_at=epoch.completed_at, boot=rd_bound["boot_id"])
    require(control is not None, "Live control projection not verified")
    _mark(trace, "rd_projection")
    rd_identity = ordinary_rd(session, rd_bound, user_id, relay, now=now, trace=trace)
    media = None
    if rd_identity is not None:
        _mark(trace, "media_sample")
        try:
            candidate = overlap.sample(session, rd_bound, now=now)
        except DENIED as exc:
            _pending(_media_pending_reason(exc))
            candidate = None
        else:
            if candidate is None:
                _pending("media_binding_missing")
        if candidate is not None:
            _mark(trace, "media_binding")
            require(candidate["binding"] == ls_bound, "Livestream credential differs")
            media = {"generation": digest(["operator-media-v1", candidate["generation_id"]]),
                     "sequence": candidate["sequence"]}
    _mark(trace, "snapshot_result")
    return {"schema_version": 2, "client_id": client_id, "runtime_commit": runtime_commit,
            "epoch": identity,
            "session": digest(["operator-session-v1", auth_binding, identity, user_id]),
            "sampled_at": utc(now).isoformat(),
            "rd_present": relay is not None, "rd": rd_identity, "media": media,
            "control_room_projection_verified": True,
            "release_administration_projection_verified": True,
            "physical_qualification": False, "promotion_authorized": False,
            "deployment_authorized": False}
