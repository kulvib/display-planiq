"""Server-owned content-free native RDP transport observation.

The two authorized encrypted relay directions are not a login, input,
or rendered-pixel proof. Never decode or retain the binary stream.
"""
from datetime import datetime, timedelta
import hashlib
import os
import re
import secrets
import uuid

from sqlmodel import select

from .clientflow_rd_qualification_binding import binding, require, utc
from .remote_desktop_session_models import RemoteDesktopSession, RemoteDesktopSessionEvent

PROOF = "machine_observed_native_rdp_transport_v1"
DENIED = (ValueError, RuntimeError, OSError, TypeError, KeyError, AttributeError)
MAX_EVENTS = 32


def context(session, client_id, *, runtime_commit, now, execution=False, observation=None):
    if execution:
        require(os.environ.get("RENDER_GIT_COMMIT")==runtime_commit,"Exact running backend required for RD")
    return binding(session, client_id, runtime_commit=runtime_commit, now=now, capability=None,
                   **({"execution":True} if execution else {}),
                   **({"observation":observation} if observation is not None else {}))


def _uuid(value):
    return isinstance(value, str) and str(uuid.UUID(value)) == value


def verify(row, event, current, *, now):
    data = event.details
    require(isinstance(data, dict) and set(data) == {
        "binding", "tunnel_id", "request_id", "opened_at", "browser_transport",
        "agent_transport", "browser_frames", "agent_frames", "browser_bytes", "agent_bytes"},
        "Unexpected native transport evidence")
    require(data["binding"] == current and _uuid(data["tunnel_id"]) and _uuid(data["request_id"])
            and event.id == data["tunnel_id"] and event.event_type == PROOF
            and event.remote_desktop_session_id == row.id
            and event.actor_user_id is None and event.credential_id is None
            and row.client_id == current["client_id"] and row.requested_by_user_id is not None,
            "Native transport identity differs")
    for direction in ("browser", "agent"):
        frames, size = data[direction + "_frames"], data[direction + "_bytes"]
        require(data[direction + "_transport"] in {"wss", "https"}
                and type(frames) is int and type(size) is int
                and 0 < frames <= size <= frames * 65536,
                "Invalid forwarded binary counters")
    opened = utc(datetime.fromisoformat(data["opened_at"]))
    completed = utc(event.created_at)
    installation = utc(datetime.fromisoformat(current["installation_completed_at"]))
    require(installation <= opened and utc(row.created_at) <= opened <= completed
            and completed <= utc(row.expires_at) and completed <= utc(now),
            "Native transport chronology differs")
    if row.disconnected_at is not None:
        require(completed <= utc(row.disconnected_at), "Native transport after session close")
    return {"session_id": row.id, "deployment_id": current["deployment_id"],
            "boot_id": current["boot_id"], "runtime_commit": current["runtime_commit"],
            "credential_id": current["credential_id"], "encrypted_bidirectional_transport_observed": True,
            "browser_transport": data["browser_transport"], "agent_transport": data["agent_transport"],
            "rdp_login_verified": False, "input_verified": False, "browser_pixels_verified": False}


def record(session, sid, user_id, data, *, now, context_now=None):
    # The relay captured its counters at now. Verify the exact original
    # binding against the fresh, consistent database snapshot, not against
    # a timestamp taken before that snapshot was even acquired.
    context_now = now if context_now is None else context_now
    require(timedelta(0) <= utc(context_now) - utc(now) <= timedelta(seconds=10),
            "Native transport sampling delayed")
    current = context(session, data["binding"]["client_id"],
                      runtime_commit=data["binding"]["runtime_commit"], now=context_now)
    require(current is not None and current == data["binding"], "Native RD installation changed")
    # Serialize with retirement of this exact session. PostgreSQL rejects
    # concurrent modifications outside the repeatable-read snapshot.
    row = session.get(RemoteDesktopSession, sid, with_for_update=True)
    require(row is not None and row.requested_by_user_id == user_id
            and row.status in {"authorized", "connected"}
            and row.disconnected_at is None and utc(row.expires_at) > utc(context_now),
            "Native operator session differs")
    receipt = RemoteDesktopSessionEvent(id=data["tunnel_id"], remote_desktop_session_id=sid,
        event_type=PROOF, created_at=utc(now).replace(tzinfo=None), details=data)
    require(session.get(RemoteDesktopSessionEvent, receipt.id) is None, "Duplicate tunnel receipt")
    verify(row, receipt, current, now=context_now)
    session.add(receipt)


def observe(session, client_id, *, runtime_commit, now):
    current = context(session, client_id, runtime_commit=runtime_commit, now=now)
    if current is None:
        return None
    after = datetime.fromisoformat(current["installation_completed_at"]).replace(tzinfo=None)
    rows = session.exec(select(RemoteDesktopSession, RemoteDesktopSessionEvent)
        .join(RemoteDesktopSessionEvent, RemoteDesktopSessionEvent.remote_desktop_session_id == RemoteDesktopSession.id)
        .where(RemoteDesktopSession.client_id == client_id, RemoteDesktopSessionEvent.event_type == PROOF,
               RemoteDesktopSessionEvent.created_at >= after)
        .order_by(RemoteDesktopSessionEvent.created_at.desc(), RemoteDesktopSessionEvent.id.desc())
        .limit(MAX_EVENTS)).all()
    for row, receipt in rows:
        require(isinstance(receipt.details, dict), "Invalid server native transport evidence")
        if receipt.details.get("binding") == current:
            return verify(row, receipt, current, now=now)
    return None


# Dedicated server-owned functional session. Human authentication and the
# existing human transport-only evidence remain unchanged. No public event
# endpoint can create these receipts.
FUNCTIONAL_CAPABILITY = "native_rdp_functional_probe"
FUNCTIONAL_REASON = "clientflow_machine_native_rdp_functional_v1"
FUNCTIONAL_START = "machine_native_rdp_functional_started"
FUNCTIONAL_TRANSPORT = "machine_native_rdp_functional_transport"
FUNCTIONAL_PROOF = "machine_native_rdp_functional_verified"
FUNCTIONAL_MEDIA_OVERLAP = "machine_native_rdp_media_overlap_observed"
COORDINATED_VIEWER_START = "machine_coordinated_viewer_started"
COORDINATED_VIEWER_TRANSITION = "machine_coordinated_viewer_transition"
COORDINATED_VIEWER_CLOSE = "machine_coordinated_viewer_closed"
COORDINATED_BROWSER_PROOF = "machine_coordinated_browser_verified"
FUNCTIONAL_EVENTS = frozenset({FUNCTIONAL_START, FUNCTIONAL_TRANSPORT, FUNCTIONAL_PROOF,
                               FUNCTIONAL_MEDIA_OVERLAP, COORDINATED_VIEWER_START,
                               COORDINATED_VIEWER_TRANSITION, COORDINATED_VIEWER_CLOSE, COORDINATED_BROWSER_PROOF})
FUNCTIONAL_SECONDS = 360
CLEANUP_RECEIPT_SECONDS = 150
MAX_ATTEMPTS = 3
COOLDOWN_SECONDS = 300
FUNCTIONAL_GATES = (
    "remote_desktop_connect_and_login",
    "remote_desktop_pointer_click_drag_scroll_keyboard",
    "remote_desktop_zoom_fullscreen_resolution",
)


def is_functional_probe(row):
    return (row is not None and row.requested_by_user_id is None
            and getattr(row, "user_agent", None) == FUNCTIONAL_REASON)


def functional_context(session, client_id, *, runtime_commit, now, execution=False, observation=None):
    from .clientflow_qualification_installation import resolve
    from .clientflow_machine_recovery_exercise import FIRST_SCOPED_SEQUENCE, qualification_clients
    if execution:
        require(os.environ.get("RENDER_GIT_COMMIT") == runtime_commit,
                "Exact running backend required for functional RDP")
    bound = binding(session, client_id, runtime_commit=runtime_commit, now=now,
                    execution=execution, capability=FUNCTIONAL_CAPABILITY, functional=True,
                    **({"observation": observation} if observation is not None else {}))
    if bound is None:
        return None
    _, policy = (resolve(session, client_id, execution=execution) if observation is None
                 else observation.installation(session, client_id, runtime_commit=runtime_commit,
                                               now=now, execution=execution))
    if policy.target["target_release_sequence"] < FIRST_SCOPED_SEQUENCE:
        return None
    require(qualification_clients(session, policy, {client_id}) == {client_id},
            "Functional RDP requires reviewed release exercise")
    return bound


def _functional_attempts(session, bound):
    from .clientflow_file_qualification import events, server_event
    from .clientflow_qualification_epoch_history import rd_attempt_rows, valid_epoch
    rows = rd_attempt_rows(session, bound, reason=FUNCTIONAL_REASON, start_kind=FUNCTIONAL_START)
    result = []
    for row in rows:
        starts = events(session, row.id, FUNCTIONAL_START)
        require(is_functional_probe(row) and len(starts) == 1 and server_event(starts[0])
                and isinstance(starts[0].details, dict)
                and valid_epoch(starts[0].details.get("binding")), "Invalid functional RDP order")
        if starts[0].details.get("binding") == bound:
            result.append((row, starts[0]))
    require(len(result) <= MAX_ATTEMPTS, "Functional RDP attempt bound exceeded")
    return result

def active_functional_probe(session, client_id, *, now):
    return session.exec(select(RemoteDesktopSession.id).where(
        RemoteDesktopSession.client_id == client_id,
        RemoteDesktopSession.requested_by_user_id.is_(None),
        RemoteDesktopSession.user_agent == FUNCTIONAL_REASON,
        RemoteDesktopSession.status.in_(("authorized", "connected")),
        RemoteDesktopSession.expires_at > utc(now).replace(tzinfo=None)
    ).limit(1)).first() is not None


def reserve_functional(session, client_id, *, credential_id, token_version, runtime_commit, now):
    from . import clientflow_managed_rollout as managed
    from .clientflow_file_qualification import events
    managed.lock_system_client(session, client_id)
    bound = functional_context(session, client_id, runtime_commit=runtime_commit, now=now, execution=True)
    if bound is None:
        return None
    require(bound["credential_id"] == credential_id and bound["token_version"] == token_version,
            "Functional RDP control credential differs")
    managed.require_quiescent_release_authority(session, now=now)
    rows = _functional_attempts(session, bound)
    if (len(rows) >= MAX_ATTEMPTS
            or rows and utc(now) < utc(rows[0][0].expires_at) + timedelta(seconds=COOLDOWN_SECONDS)):
        return None
    # Serialize only autonomous qualification lanes; ordinary RD is unchanged.
    from . import clientflow_livestream_browser_qualification as marker
    if marker.has_active_job(session, client_id):
        return None
    # A previous independent RD success is retained. A bounded retry is only
    # worthwhile when the independently decoded current media marker is ready.
    if any(events(session,row.id,FUNCTIONAL_PROOF) for row,_ in rows):
        prior=observe_functional(session,client_id,runtime_commit=runtime_commit,now=now)
        require(prior is not None,"Previous functional RD proof differs")
        if any(events(session,row.id,COORDINATED_BROWSER_PROOF) for row,_ in rows):
            from . import clientflow_coordinated_viewer as coordinated
            from . import clientflow_local_control_room_transport as local
            # A completed coordinated receipt previously blocked every
            # subsequent attempt, even if the private Control Room worker
            # never acquired a lease. Retain the proven session; retry only
            # for a still eligible, missing Control Room receipt.
            windows = {}
            proof=coordinated.observe_browser_receipt(session,client_id,prior,windows=windows,
                runtime_commit=runtime_commit,now=now)
            if proof is None or not local.retry_available(session,client_id,
                    window=windows.get(prior["session_id"]),
                    runtime_commit=runtime_commit,now=now):
                return None
        media=marker.observe(session,client_id,runtime_commit=runtime_commit,now=now)
        if (not media or media.get("actual_browser_frames_verified") is not True
                or media.get("expected_content_verified") is not True
                or media.get("deployment_id")!=bound["deployment_id"]
                or media.get("boot_id")!=bound["boot_id"]):
            return None
    stamp = utc(now).replace(tzinfo=None)
    if session.exec(select(RemoteDesktopSession.id).where(
        RemoteDesktopSession.client_id == client_id,
        RemoteDesktopSession.status.in_(("requested","authorized","connected")),
        RemoteDesktopSession.expires_at > stamp).limit(1)).first() is not None:
        return None
    sid, rid = str(uuid.uuid4()), str(uuid.uuid4())
    seed = secrets.token_hex(32)
    row = RemoteDesktopSession(id=sid, client_id=client_id, requested_by_user_id=None,
        user_agent=FUNCTIONAL_REASON, created_at=stamp, status="authorized",
        expires_at=stamp+timedelta(seconds=FUNCTIONAL_SECONDS))
    session.add(row)
    session.flush([row])
    session.add(RemoteDesktopSessionEvent(id=str(uuid.uuid4()), remote_desktop_session_id=sid,
        event_type=FUNCTIONAL_START, created_at=stamp, details={"binding":bound,
            "request_id":rid, "seed_sha256":hashlib.sha256(seed.encode("ascii")).hexdigest()}))
    return {"session_id":sid,"request_id":rid,"seed":seed,
            "expires_at":utc(row.expires_at).isoformat(),"physical_display":bound["physical_display"]}, bound


def _order(row, start, bound):
    from .clientflow_file_qualification import server_event
    data = start.details
    require(is_functional_probe(row) and row.client_id == bound["client_id"]
            and server_event(start) and start.event_type == FUNCTIONAL_START
            and start.remote_desktop_session_id == row.id
            and isinstance(data, dict) and set(data) == {"binding","request_id","seed_sha256"}
            and data["binding"] == bound and _uuid(data["request_id"])
            and isinstance(data["seed_sha256"], str) and re.fullmatch(r"[a-f0-9]{64}",data["seed_sha256"])
            and utc(datetime.fromisoformat(bound["installation_completed_at"])) <= utc(row.created_at)
            == utc(start.created_at)
            and utc(row.expires_at)-utc(row.created_at) == timedelta(seconds=FUNCTIONAL_SECONDS),
            "Functional RDP order identity differs")
    return data


def _functional_transport(row, start, receipt, bound, *, now):
    from .clientflow_file_qualification import server_event
    order = _order(row,start,bound)
    data = receipt.details
    require(isinstance(data,dict) and set(data) == {"binding","request_id","tunnel_id","opened_at",
            "browser_transport","agent_transport","browser_frames","agent_frames","browser_bytes","agent_bytes"}
            and data["binding"] == bound and data["request_id"] == order["request_id"]
            and _uuid(data["tunnel_id"]) and receipt.id == data["tunnel_id"]
            and receipt.event_type == FUNCTIONAL_TRANSPORT and server_event(receipt)
            and receipt.remote_desktop_session_id == row.id,
            "Functional RDP relay identity differs")
    for direction in ("browser","agent"):
        frames,size = data[direction+"_frames"],data[direction+"_bytes"]
        require(data[direction+"_transport"] in {"wss","https"} and type(frames) is int
                and type(size) is int and 0 < frames <= size <= frames*65536,
                "Functional RDP actual relay counters absent")
    require(utc(start.created_at) <= utc(datetime.fromisoformat(data["opened_at"]))
            <= utc(receipt.created_at) <= min(utc(now),utc(row.expires_at)),
            "Functional RDP relay chronology differs")
    return data


def _functional_browser(result, row, order, bound):
    require(isinstance(result,dict) and set(result) in ({"mapped","browser","cleaned"},
            {"mapped","browser","input_completed","cleaned"}),
            "Functional RDP root/browser proof missing")
    common = {"session_id":row.id,"request_id":order["request_id"],"seed_sha256":order["seed_sha256"]}
    mapped, cleaned = result["mapped"], result["cleaned"]
    finish_sequence=2
    if "input_completed" in result:
        completed=result["input_completed"]
        require(isinstance(completed,dict) and completed == {**common,
            "type":"qualification_completed","sequence":2} and type(completed["sequence"]) is int,
            "Independent root input completion differs")
        finish_sequence=3
    require(isinstance(mapped,dict) and mapped == {**common,"type":"qualification_mapped","sequence":1}
            and type(mapped["sequence"]) is int
            and isinstance(cleaned,dict) and cleaned == {**common,"type":"finished","sequence":finish_sequence,
                "cleanup":"verified","input_challenge":"completed"}
            and type(cleaned["sequence"]) is int, "Functional RDP root receipt differs")
    browser = result["browser"]
    require(isinstance(browser,dict) and set(browser)=={"presentation","input"},
            "Functional RDP browser results missing")
    p, i = browser["presentation"], browser["input"]
    require(isinstance(p,dict) and isinstance(i,dict), "Invalid browser evidence")
    w,h = p.get("source_width"),p.get("source_height")
    require(all(type(v) is int and 16<=v<=8192 for v in (w,h)) and w*h<=32*1024*1024,
            "Invalid actual RDP source geometry")
    geometry = bound["physical_display"]
    require(p == {"source_width":w,"source_height":h,
            "confirmed_display_width":geometry["width"],"confirmed_display_height":geometry["height"],
            "actual_compositor_challenge_match":True,"native_1_to_1_observed":True,
            "zoom_percent_observed":75,"fit_observed":True,"fullscreen_enter_exit_observed":True}
            and all(type(p[k]) is int for k in ("confirmed_display_width","confirmed_display_height","zoom_percent_observed"))
            and all(p[k] is True for k in ("actual_compositor_challenge_match","native_1_to_1_observed",
                                         "fit_observed","fullscreen_enter_exit_observed")),
            "Functional RDP actual presentation differs")
    require(i == {"source_width":w,"source_height":h,"actual_compositor_challenge_match":True,
            "input_phases_observed":["pointer","click","drag","scroll","keyboard"],
            "challenge_markers_observed":6}
            and all(type(i[k]) is int for k in ("source_width","source_height","challenge_markers_observed"))
            and i["actual_compositor_challenge_match"] is True,
            "Functional RDP actual input differs")
    return result


def verify_functional(row,start,transport,proof,bound,*,now):
    from .clientflow_file_qualification import server_event
    order = _order(row,start,bound)
    relay = _functional_transport(row,start,transport,bound,now=now)
    require(row.status == "disconnected" and row.close_reason == FUNCTIONAL_REASON
            and server_event(proof) and proof.event_type == FUNCTIONAL_PROOF
            and proof.remote_desktop_session_id == row.id
            and isinstance(proof.details,dict) and set(proof.details) in ({"binding","tunnel_id","result"},
                {"binding","tunnel_id","result","transport_retired_at"})
            and proof.details["binding"] == bound and proof.details["tunnel_id"] == relay["tunnel_id"],
            "Functional RDP completion differs")
    if "transport_retired_at" in proof.details:
        retired=datetime.fromisoformat(proof.details["transport_retired_at"])
        require(retired.tzinfo is not None
                and utc(transport.created_at)<=utc(retired)==utc(row.disconnected_at)<=utc(row.expires_at)
                and utc(retired)<=utc(proof.created_at)<=min(utc(now),
                    utc(retired)+timedelta(seconds=CLEANUP_RECEIPT_SECONDS)),
                "Functional RDP cleanup receipt outside retired transport interval")
    else:
        require(utc(transport.created_at)<=utc(row.disconnected_at)==utc(proof.created_at)
                <=min(utc(row.expires_at),utc(now)), "Functional RDP completion differs")
    result = _functional_browser(proof.details["result"],row,order,bound)
    return {"session_id":row.id,"deployment_id":bound["deployment_id"],"boot_id":bound["boot_id"],
            "runtime_commit":bound["runtime_commit"],"credential_id":bound["credential_id"],
            "encrypted_bidirectional_transport_observed":True,"rdp_login_verified":True,
            "input_verified":True,"browser_pixels_verified":True,"physical_cleanup_verified":True,
            "presentation":result["browser"]["presentation"],"input":result["browser"]["input"]}


def _owned_order(session,sid,bound,*,credential_id,token_version,now,transport_retired_at=None):
    from . import clientflow_managed_rollout as managed
    managed.lock_system_client(session,bound["client_id"])
    require(bound["credential_id"]==credential_id and bound["token_version"]==token_version
            and functional_context(session,bound["client_id"],runtime_commit=bound["runtime_commit"],
                                   now=now,execution=True)==bound,"Functional RDP binding changed")
    managed.require_quiescent_release_authority(session,now=now)
    rows = _functional_attempts(session,bound)
    require(bool(rows) and rows[0][0].id==sid,"Functional RDP order missing or superseded")
    row,start = rows[0]
    require(row.status in {"authorized","connected"},"Functional RDP order closed")
    if transport_retired_at is None:
        require(utc(now)<utc(row.expires_at),"Functional RDP order expired")
    else:
        require(row.status=="connected"
                and utc(row.created_at)<=utc(transport_retired_at)<=min(utc(now),utc(row.expires_at))
                and utc(now)<=utc(transport_retired_at)+timedelta(seconds=CLEANUP_RECEIPT_SECONDS),
                "Functional RDP cleanup receipt deadline differs")
    _order(row,start,bound)
    return row,start


def record_functional_transport(session,sid,bound,data,*,credential_id,token_version,now):
    """Internal relay call only, after independently counted forwarded bytes."""
    from .clientflow_file_qualification import events
    row,start = _owned_order(session,sid,bound,credential_id=credential_id,token_version=token_version,now=now)
    require(not events(session,sid,FUNCTIONAL_TRANSPORT) and not events(session,sid,FUNCTIONAL_PROOF),
            "Duplicate functional RDP transport")
    receipt = RemoteDesktopSessionEvent(id=data["tunnel_id"],remote_desktop_session_id=sid,
        event_type=FUNCTIONAL_TRANSPORT,created_at=utc(now).replace(tzinfo=None),details=data)
    _functional_transport(row,start,receipt,bound,now=now)
    require(session.get(RemoteDesktopSessionEvent,receipt.id) is None,"Duplicate tunnel identity")
    row.status="connected"
    row.connected_at=receipt.created_at
    session.add(row)
    session.add(receipt)


def record_functional_success(session,sid,bound,result,*,credential_id,token_version,now,transport_retired_at=None):
    """Internal authenticated control response, never an externally writable event."""
    from .clientflow_file_qualification import events
    row,start = _owned_order(session,sid,bound,credential_id=credential_id,token_version=token_version,
                             now=now,transport_retired_at=transport_retired_at)
    transports=events(session,sid,FUNCTIONAL_TRANSPORT)
    require(row.status=="connected" and len(transports)==1 and not events(session,sid,FUNCTIONAL_PROOF),
            "Independent functional RDP relay proof absent or duplicate")
    relay=_functional_transport(row,start,transports[0],bound,now=now)
    _functional_browser(result,row,_order(row,start,bound),bound)
    stamp=utc(now).replace(tzinfo=None)
    row.status="disconnected"
    row.disconnected_at=row.last_activity_at=(utc(transport_retired_at).replace(tzinfo=None)
                                               if transport_retired_at is not None else stamp)
    row.close_reason=FUNCTIONAL_REASON
    details={"binding":bound,"tunnel_id":relay["tunnel_id"],"result":result}
    if transport_retired_at is not None:
        details["transport_retired_at"]=utc(transport_retired_at).isoformat()
    proof=RemoteDesktopSessionEvent(id=str(uuid.uuid4()),remote_desktop_session_id=sid,
        event_type=FUNCTIONAL_PROOF,created_at=stamp,details=details)
    verify_functional(row,start,transports[0],proof,bound,now=now)
    session.add(row)
    session.add(proof)


def observe_functional(session,client_id,*,runtime_commit,now,diagnostics=None):
    from .clientflow_file_qualification import events
    bound=functional_context(session,client_id,runtime_commit=runtime_commit,now=now)
    if bound is None:
        if diagnostics is not None:
            diagnostics["diagnostic"] = "rd_current_binding_pending"
        return None
    rows=_functional_attempts(session,bound)
    if not rows:
        if diagnostics is not None:
            diagnostics["diagnostic"] = "rd_no_current_attempt"
        return None
    newest=rows[0][0]
    selected=None
    coordinated_selected=None
    for index,(row,start) in enumerate(rows):
        if index:
            newer=rows[index-1][0]
            require(utc(row.expires_at)+timedelta(seconds=COOLDOWN_SECONDS)<=utc(newer.created_at),
                    "Ambiguous functional RDP attempt history")
        proofs=events(session,row.id,FUNCTIONAL_PROOF)
        coordinated=events(session,row.id,COORDINATED_BROWSER_PROOF)
        require(len(coordinated)<=1 and (not coordinated or bool(proofs)),
                "Coordinated evidence requires independent functional proof")
        if proofs:
            transports=events(session,row.id,FUNCTIONAL_TRANSPORT)
            require(len(proofs)==len(transports)==1,"Ambiguous functional RDP journal")
            verified=verify_functional(row,start,transports[0],proofs[0],bound,now=now)
            if selected is None:
                selected=verified
            if coordinated and coordinated_selected is None:
                coordinated_selected=verified
    # Prefer the newest independent RD proof that also has a coordinated
    # journal. The coordinated observer must still independently revalidate
    # its contents; this selection never grants a coordinated PASS.
    if selected is not None:
        return coordinated_selected or selected
    if diagnostics is not None:
        if newest.status in {"authorized", "connected"} and utc(now) < utc(newest.expires_at):
            reason = "rd_attempt_active"
        elif len(rows) >= MAX_ATTEMPTS:
            reason = "rd_attempts_exhausted"
        elif utc(now) < utc(newest.expires_at) + timedelta(seconds=COOLDOWN_SECONDS):
            reason = "rd_attempt_cooldown"
        else:
            reason = "rd_retry_eligible"
        diagnostics["diagnostic"] = reason
    return None
