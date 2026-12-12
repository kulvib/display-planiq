"""Read-only, authenticated live-browser correlation, never release authority.

The ordinary superadmin route owns admission. Server observations are
independently derived from the exact installation, ordinary native RD relay
journal and actual HLS publication. No caller-supplied PASS, no new credential,
no persisted acceptance. Raw identities are not exported.
"""
import hashlib
import json

from . import clientflow_native_rdp_qualification as rd
from . import clientflow_livestream_browser_qualification as ls
from . import clientflow_qualification_media_overlap as overlap
from .clientflow_qualification_installation import resolve
from .clientflow_rd_qualification_binding import require, utc
from .remote_desktop_session_models import RemoteDesktopSession, RemoteDesktopSessionEvent

DENIED = (ValueError, RuntimeError, OSError, TypeError, KeyError, AttributeError)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=True).encode("ascii")).hexdigest()


def epoch_digest(rd_bound, ls_bound, revision):
    require(isinstance(rd_bound, dict) and isinstance(ls_bound, dict)
            and all(rd_bound[k] == ls_bound[k] for k in overlap.SHARED)
            and type(revision) is int and revision > 0,
            "RD and Livestream installation identity differs")
    return digest(["operator-epoch-v1", rd_bound, ls_bound, revision])


def ordinary_rd(session, bound, user_id, relay, *, now):
    if relay is None:
        return None
    sid, tid, credential_id, token_version = relay
    require(credential_id == bound["credential_id"] and token_version == bound["token_version"],
            "Live relay credential changed")
    row = session.get(RemoteDesktopSession, sid)
    require(row is not None and row.id == sid and row.client_id == bound["client_id"]
            and row.requested_by_user_id == user_id
            and row.status in ("authorized", "connected") and row.disconnected_at is None
            and utc(row.expires_at) > utc(now), "Live ordinary RD session changed")
    # The canonical receipt primary key is the tunnel ID (rd.record).
    # Never select an old receipt or truncate a reconnecting session's
    # history to its earliest three transport events.
    receipt = session.get(RemoteDesktopSessionEvent, tid)
    if receipt is None:
        return None
    require(receipt.id == tid, "Native relay receipt identity differs")
    proof = rd.verify(row, receipt, bound, now=now)
    require(proof["encrypted_bidirectional_transport_observed"] is True,
            "Ordinary relay observation missing")
    return digest(["operator-rd-v1", sid, tid])


def observe(session, client_id, *, user_id, auth_binding, runtime_commit, now, relay):
    from scripts.clientflow_qualification_control_room import observe as control_room
    from scripts.clientflow_qualification_release_administration import reader, compare_projection

    require(type(client_id) is int and client_id > 0 and type(user_id) is int and user_id > 0,
            "Exact client and actor required")
    require(isinstance(auth_binding, str) and len(auth_binding) == 64,
            "Active browser session required")
    epoch, policy = resolve(session, client_id)
    rd_bound = rd.context(session, client_id, runtime_commit=runtime_commit, now=now)
    ls_bound = ls.context(session, client_id, runtime_commit=runtime_commit, now=now)
    identity = epoch_digest(rd_bound, ls_bound, policy.revision)
    require(rd_bound["deployment_id"] == epoch.id and policy.enabled is False,
            "Exact closed installation required")
    admin = compare_projection(reader(session)(), policy, client_id=client_id,
                               completed_at=epoch.completed_at, now=now)
    control = control_room(session, client_id, policy, now=now,
                           completed_at=epoch.completed_at, boot=rd_bound["boot_id"])
    require(admin is not None and control is not None,
            "Live administrative projections not verified")
    rd_identity = ordinary_rd(session, rd_bound, user_id, relay, now=now)
    media = None
    if rd_identity is not None:
        try:
            candidate = overlap.sample(session, rd_bound, now=now)
        except DENIED:
            candidate = None
        if candidate is not None:
            require(candidate["binding"] == ls_bound, "Livestream credential differs")
            media = {"generation": digest(["operator-media-v1", candidate["generation_id"]]),
                     "sequence": candidate["sequence"]}
    return {"schema_version": 2, "client_id": client_id, "runtime_commit": runtime_commit,
            "epoch": identity,
            "session": digest(["operator-session-v1", auth_binding, identity, user_id]),
            "sampled_at": utc(now).isoformat(),
            "rd_present": relay is not None, "rd": rd_identity, "media": media,
            "control_room_projection_verified": True,
            "release_administration_projection_verified": True,
            "physical_qualification": False, "promotion_authorized": False,
            "deployment_authorized": False}
