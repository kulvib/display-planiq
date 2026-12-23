"""Server-owned one-shot visual Shout qualification journal.

A reviewed release exercise is the only eligible client. Actual fresh local
Mutter/JPEG observations and current configured browser surface are required.
No arbitrary user event can mint a proof; no screenshot is exported.
"""
from datetime import datetime, timedelta
import hashlib
import logging
import re
import secrets
import uuid

from sqlmodel import select

from . import clientflow_managed_rollout as managed
from .clientflow_rd_qualification_binding import binding as rd_binding, require, utc
from .clientflow_file_qualification import events, server_event
from .remote_desktop_session_models import RemoteDesktopSession, RemoteDesktopSessionEvent

REQUEST = "machine_visual_shout_v1"
RESULT = "machine_visual_shout_result_v1"
ERROR = "machine_visual_shout_error_v1"
CAPABILITY = "visual_shout_probe"
REASON = "clientflow_machine_visual_shout_v1"
LS_REASON = "clientflow_machine_livestream_marker_v1"
REASONS = (REASON,LS_REASON)
START = "machine_visual_shout_started"
PROOF = "machine_visual_shout_verified"
PROBE_SECONDS = 75
MAX_ATTEMPTS = 3
COOLDOWN = 300
TIMINGS = ("before_ms","mapped_ms","during_first_ms","during_second_ms",
           "completed_ms","after_first_ms","after_second_ms")
DENIED = (ValueError, RuntimeError, OSError, TypeError, KeyError, AttributeError)


def digest(marker):
    return hashlib.sha256(marker.encode("ascii")).hexdigest()


def is_probe(row):
    return row is not None and row.requested_by_user_id is None and row.user_agent in REASONS


def validate_timings(value):
    marks = [value[key] for key in TIMINGS]
    require(all(type(n) is int and 0 <= n <= 55000 for n in marks)
            and all(a < b for a,b in zip(marks,marks[1:]))
            and marks[3]-marks[2] >= 200 and marks[6]-marks[5] >= 200
            and 11000 <= marks[4]-marks[1] <= 18000
            and marks[3]-marks[1] < 12000,
            "Visual challenge chronology differs")


class Challenge:
    def __init__(self, marker=None):
        # An LS job derives its own balanced code from the server-generated
        # nonce. The ordinary Shout proof retains an independent random code.
        if marker is None:
            while True:
                marker=format(secrets.randbits(24),"024b")
                if 6<=marker.count("1")<=18:
                    break
        require(isinstance(marker,str) and re.fullmatch(r"[01]{24}",marker)
                and 6<=marker.count("1")<=18,"Invalid visual challenge marker")
        self.marker=marker
        self.sha256=digest(marker)

    def request(self, sid, *, now):
        issued = int(utc(now).timestamp()*1000)
        return {"type":REQUEST,"session_id":sid,"marker":self.marker,
                "issued_unix_ms":issued,"expires_unix_ms":issued+PROBE_SECONDS*1000}

    def verify(self, message, sid):
        require(isinstance(message,dict) and set(message) == {
            "type","session_id","marker","same_monitor",*TIMINGS}
            and message["type"] == RESULT and message["session_id"] == sid
            and isinstance(message["marker"],str)
            and secrets.compare_digest(message["marker"],self.marker)
            and message["same_monitor"] is True,
            "Visual challenge identity differs")
        validate_timings(message)
        return {"challenge_sha256":self.sha256,"same_monitor":True,
                **{key:message[key] for key in TIMINGS}}


def context(session, client_id, *, runtime_commit, now, execution=False, observation=None):
    from .clientflow_qualification_installation import resolve
    from .clientflow_machine_recovery_exercise import FIRST_SCOPED_SEQUENCE, qualification_clients
    current = rd_binding(session,client_id,runtime_commit=runtime_commit,now=now,
                         execution=execution,capability=CAPABILITY,
                         **({"observation": observation} if observation is not None else {}))
    if current is None:
        return None
    _,policy = (resolve(session,client_id,execution=execution) if observation is None
                else observation.installation(session,client_id,runtime_commit=runtime_commit,
                                              now=now,execution=execution))
    if policy.target["target_release_sequence"] < FIRST_SCOPED_SEQUENCE:
        return None
    require(qualification_clients(session,policy,{client_id}) == {client_id},
            "Visual challenge not in the reviewed release exercise")
    return current


def surface_after(session, client_id, *, now, after=None, runtime_commit=None,
                  execution=False, observation=None):
    from .clientflow_qualification_installation import resolve
    from scripts.clientflow_qualification_live_runtime import observe_live_runtime
    if observation is None:
        _,policy = resolve(session,client_id,**({"execution": True} if execution else {}))
        live = observe_live_runtime(session,client_id,policy,now,
            **({"execution_observation": True} if execution else {}))
    else:
        live = observation.live(session,client_id,runtime_commit=runtime_commit,
                                now=now,execution=execution)
    if not all(live[i]["state"] == "PASS" for i in (0,1,2,5)):
        return False
    document = live[1].get("evidence",{}).get("browser_document",{})
    surface = document.get("surface",{})
    if surface.get("browser_compositor_pixels_verified") is not True:
        return False
    return after is None or utc(datetime.fromisoformat(document["observed_at"])) >= utc(after)


def attempts(session, bound, *, reason=REASON):
    from .clientflow_qualification_epoch_history import rd_attempt_rows, valid_epoch
    require(reason in REASONS, "Invalid visual qualification purpose")
    rows = rd_attempt_rows(session, bound, reason=reason, start_kind=START)
    for row in rows:
        starts = events(session,row.id,START)
        require(is_probe(row) and len(starts) == 1 and server_event(starts[0])
                and isinstance(starts[0].details, dict)
                and valid_epoch(starts[0].details.get("binding")), "Invalid visual challenge journal")
        if starts[0].details.get("binding") == bound:
            yield row, starts[0]

def _closed_attempt_history(session,rows,bound,*,now,reason):
    """Prior local overlay success is not a successful HLS playback receipt."""
    for index,(row,start) in enumerate(rows):
        if row.status not in {"disconnected","failed","expired"}:
            return False
        proofs=events(session,row.id,PROOF)
        require(len(proofs)<=1,"Duplicate visual proof")
        if proofs:
            verify(row,start,proofs[0],bound,now=now,reason=reason)
            if reason==REASON:
                return False
        if index+1<len(rows):
            require(utc(rows[index+1][0].expires_at)+timedelta(seconds=COOLDOWN)
                    <=utc(row.created_at),"Ambiguous visual retry history")
    return True


def may_attempt(session,bound,*,now,reason=REASON):
    rows = list(attempts(session,bound,reason=reason))
    require(len(rows) <= MAX_ATTEMPTS,"Visual attempt bound exceeded")
    return (len(rows) < MAX_ATTEMPTS
            and (not rows or utc(now) >= utc(rows[0][0].expires_at)+timedelta(seconds=COOLDOWN))
            and _closed_attempt_history(session,rows,bound,now=now,reason=reason))


def active_probe(session,client_id,*,now):
    naive = utc(now).replace(tzinfo=None)
    return session.exec(select(RemoteDesktopSession.id).where(
        RemoteDesktopSession.client_id == client_id,
        RemoteDesktopSession.requested_by_user_id.is_(None),
        RemoteDesktopSession.user_agent.in_(REASONS),
        RemoteDesktopSession.status == "authorized",
        RemoteDesktopSession.expires_at > naive).limit(1)).first() is not None


def remote_desktop_busy(session, client_id, *, now):
    return session.exec(select(RemoteDesktopSession.id).where(
        RemoteDesktopSession.client_id == client_id,
        RemoteDesktopSession.status.in_(("requested","authorized","connected")),
        RemoteDesktopSession.expires_at > utc(now).replace(tzinfo=None)).limit(1)).first() is not None


def livestream_ready(session, ls_bound, *, now):
    """Check marker prerequisites before the locked HLS lane spends an attempt.

    This is admission only, not a reservation or evidence. The visual lane
    independently rechecks every invariant when it actually reserves.
    """
    from . import clientflow_livestream_browser_qualification as browser
    cid = ls_bound["client_id"]
    if remote_desktop_busy(session, cid, now=now):
        return False
    bound = context(session, cid, runtime_commit=ls_bound["runtime_commit"], now=now, execution=True)
    return (bound is not None
            and all(bound[k] == ls_bound[k] for k in browser.SHARED_VISUAL_BINDING)
            and surface_after(session, cid, now=now)
            and may_attempt(session, bound, now=now, reason=LS_REASON))


def reserve(session, client_id, *, credential_id, token_version, runtime_commit, challenge, now):
    from .clientflow_qualification_installation import ExecutionObservation
    managed.lock_system_client(session,client_id)
    with ExecutionObservation(session,client_id,runtime_commit,now) as observation:
        return _reserve_locked(session,client_id,credential_id=credential_id,token_version=token_version,
                               runtime_commit=runtime_commit,challenge=challenge,now=now,
                               observation=observation)


def _reserve_locked(session,client_id,*,credential_id,token_version,runtime_commit,challenge,now,observation):
    bound = context(session,client_id,runtime_commit=runtime_commit,now=now,execution=True,observation=observation)
    if bound is None:
        return None
    require(bound["credential_id"] == credential_id and bound["token_version"] == token_version,
            "Connected visual credential differs")
    managed.require_quiescent_release_authority(session,now=now)
    if not surface_after(session,client_id,now=now,runtime_commit=runtime_commit,
                         execution=True,observation=observation):
        logging.getLogger("uvicorn.error").info("machine_visual_marker_pending phase=kiosk_surface")
        return None
    if remote_desktop_busy(session, client_id, now=now):
        logging.getLogger("uvicorn.error").info("machine_visual_marker_pending phase=rd_busy")
        return None
    naive = utc(now).replace(tzinfo=None)
    from . import clientflow_livestream_browser_qualification as browser
    from . import livestream_v2 as media
    candidate=browser.visual_candidate(session,client_id,runtime_commit=runtime_commit,now=now,
                                       observation=observation)
    reason=LS_REASON if candidate is not None else REASON
    if reason==REASON and media.active_viewer_count(session,client_id)>0:
        return None  # never overlay an operator's Livestream
    if not may_attempt(session,bound,now=now,reason=reason):
        if candidate is not None:
            logging.getLogger("uvicorn.error").info("machine_visual_marker_pending phase=marker_admission")
        return None
    if candidate is not None:
        challenge=Challenge(browser.marker_for_nonce(candidate[0].payload["nonce"]))
    row = RemoteDesktopSession(id=str(uuid.uuid4()),client_id=client_id,
        requested_by_user_id=None,user_agent=reason,created_at=naive,
        expires_at=naive+timedelta(seconds=PROBE_SECONDS),status="authorized")
    session.add(row)
    session.flush([row])
    session.add(RemoteDesktopSessionEvent(id=str(uuid.uuid4()),remote_desktop_session_id=row.id,
        event_type=START,created_at=naive,details={"binding":bound,"challenge_sha256":challenge.sha256}))
    if candidate is not None:
        browser.bind_visual(session,candidate,row.id,bound,challenge.marker)
    return challenge.request(row.id,now=now),bound,reason


def verify(row,start,proof,bound,*,now,reason=REASON):
    value = proof.details
    require(reason in REASONS and is_probe(row) and row.user_agent==reason and row.client_id == bound["client_id"]
        and row.status == "disconnected" and row.close_reason == reason
        and server_event(start) and server_event(proof)
        and start.event_type == START and proof.event_type == PROOF
        and start.remote_desktop_session_id == proof.remote_desktop_session_id == row.id
        and isinstance(value,dict) and set(value) == {"binding","challenge_sha256","same_monitor",*TIMINGS}
        and value["binding"] == bound and value["same_monitor"] is True
        and isinstance(value["challenge_sha256"],str) and re.fullmatch(r"[a-f0-9]{64}",value["challenge_sha256"])
        and start.details == {"binding":bound,"challenge_sha256":value["challenge_sha256"]}
        and utc(row.created_at) <= utc(start.created_at) <= utc(row.disconnected_at) == utc(proof.created_at)
        <= utc(row.expires_at) and utc(proof.created_at) <= utc(now),
        "Visual journal identity or lifecycle differs")
    validate_timings(value)
    require((utc(proof.created_at)-utc(start.created_at)).total_seconds()*1000+1000
            >= value["after_second_ms"],"Visual challenge server chronology differs")
    return {"session_id":row.id,"deployment_id":bound["deployment_id"],"boot_id":bound["boot_id"],
            "runtime_commit":bound["runtime_commit"],"actual_compositor_shout_marker_verified":True,
            "same_monitor_marker_removed":True,"physical_monitor_verified":False,
            "browser_ui_verified":False}


def record_success(session,sid,bound,result,*,now,reason=REASON):
    managed.lock_system_client(session,bound["client_id"])
    require(context(session,bound["client_id"],runtime_commit=bound["runtime_commit"],now=now,
                    execution=True) == bound,"Visual qualification binding changed")
    managed.require_quiescent_release_authority(session,now=now)
    row = session.get(RemoteDesktopSession,sid)
    rows = list(attempts(session,bound,reason=reason))
    require(reason in REASONS and is_probe(row) and row.user_agent==reason and row.status == "authorized" and 0 < len(rows) <= MAX_ATTEMPTS
            and rows[0][0].id == sid and not events(session,sid,PROOF)
            and (len(rows)==1 or utc(rows[1][0].expires_at)+timedelta(seconds=COOLDOWN)<=utc(row.created_at))
            and _closed_attempt_history(session,rows[1:],bound,now=now,reason=reason),
            "Visual challenge missing, superseded or duplicate")
    stamp = utc(now).replace(tzinfo=None)
    row.status = "disconnected"
    row.disconnected_at = row.last_activity_at = stamp
    row.close_reason = reason
    proof = RemoteDesktopSessionEvent(id=str(uuid.uuid4()),remote_desktop_session_id=sid,
        event_type=PROOF,created_at=stamp,details={"binding":bound,**result})
    verify(row,rows[0][1],proof,bound,now=now,reason=reason)
    session.add(row)
    session.add(proof)
    if reason==LS_REASON:
        from . import clientflow_livestream_browser_qualification as browser
        browser.stage_visual_snapshot(session,row,bound,result,now)


def observe(session,client_id,*,runtime_commit,now):
    bound = context(session,client_id,runtime_commit=runtime_commit,now=now)
    if bound is None:
        return None
    rows = list(attempts(session,bound))
    require(len(rows) <= MAX_ATTEMPTS,"Visual attempt bound exceeded")
    if not rows:
        return None
    row,start = rows[0]
    proofs = events(session,row.id,PROOF)
    for older,_ in rows[1:]:
        require(not events(session,older.id,PROOF)
            and utc(older.expires_at)+timedelta(seconds=COOLDOWN) <= utc(row.created_at),
            "Ambiguous visual retry history")
    if not proofs:
        return None
    require(len(proofs)==1,"Duplicate visual proof")
    result = verify(row,start,proofs[0],bound,now=now)
    # Independent current browser surface after overlay closure, not a
    # fabricated assertion that disappearance alone restored kiosk content.
    if not surface_after(session,client_id,now=now,after=row.disconnected_at):
        return None
    return {**result,"configured_browser_surface_observed_after_shout":True}
