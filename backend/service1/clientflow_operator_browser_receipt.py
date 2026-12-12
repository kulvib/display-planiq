"""Dedicated trusted runner receipt, independently bound to live server observations.

A human login alone cannot write this journal. The separately provisioned
runner key is an explicit software execution trust boundary, not a human
identity, hardware attestation, deployment grant or release signing key.
Only the existing closed installation and ordinary RD relay are eligible.
"""
from datetime import datetime
import hashlib
import hmac
import json
import os
import re
import uuid

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from sqlmodel import select

from . import clientflow_operator_browser_checkpoint as checkpoint
from . import clientflow_operator_order_receipts as orders
from . import clientflow_native_rdp_qualification as rd
from . import clientflow_livestream_browser_qualification as ls
from .clientflow_rd_qualification_binding import require, utc
from .clientflow_qualification_installation import resolve
from .clientflow_file_qualification import server_event
from .remote_desktop_session_models import RemoteDesktopSession, RemoteDesktopSessionEvent

EVENT = "machine_operator_browser_receipt_v1"
KEY_ENV = "CLIENTFLOW_OPERATOR_BROWSER_PUBLIC_KEY"
DENIED = (ValueError, RuntimeError, OSError, TypeError, KeyError, AttributeError, InvalidSignature)
DIGEST = re.compile(r"[a-f0-9]{64}")
SIGNATURE = re.compile(r"[a-f0-9]{128}")
COMMIT = re.compile(r"[a-f0-9]{40}")
CHECKPOINT_KEYS = frozenset({"schema_version","client_id","runtime_commit","epoch","session",
    "sampled_at","rd_present","rd","media","control_room_projection_verified",
    "release_administration_projection_verified","physical_qualification",
    "promotion_authorized","deployment_authorized"})
OBSERVATIONS = frozenset({"release_administration","rd_connection","livestream_initial_playback",
    "short_real_tab_switch","hidden_timeout_and_resume","absolute_timeout_and_restart",
    "rd_connection_preserved","control_room_system","control_room_network",
    "control_room_configuration","control_room_diagnostics"})
ADMIN_OBSERVATIONS = frozenset({"release_rendered_catalog_and_client","release_read_only_refresh",
    "control_system_and_update_values","control_network_values","control_configuration_values",
    "control_diagnostics_values","control_automatic_refresh"})
MAX_SECONDS = 600


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False).encode("ascii")


def _digest(value):
    return isinstance(value, str) and DIGEST.fullmatch(value) is not None


def key_bytes():
    raw = os.environ.get(KEY_ENV, "")
    if not raw:
        return None
    require(_digest(raw), "Invalid reviewed browser runner public key")
    return bytes.fromhex(raw)


def _mac(challenge, value):
    # Domain-separated key derivation; never use the JWT key as an
    # Ed25519 key or return it to the browser. The MAC authenticates only
    # these content-free checkpoint envelopes.
    from .auth import SECRET_KEY
    key = hmac.digest(SECRET_KEY.encode("utf-8"), b"clientflow/operator-checkpoint/v1", "sha256")
    return hmac.new(key, canonical({"challenge": challenge, "checkpoint": value}),
                    hashlib.sha256).hexdigest()


def stamp(value):
    require(isinstance(value, str) and len(value) <= 64, "Invalid checkpoint time")
    parsed = datetime.fromisoformat(value)
    require(parsed.tzinfo is not None, "Checkpoint time must be timezone aware")
    return utc(parsed)


def seal(challenge, value):
    require(_digest(challenge) and key_bytes() is not None, "Trusted runner not configured")
    return {"challenge":challenge, "checkpoint":value, "mac":_mac(challenge,value)}


def unseal(envelope):
    require(isinstance(envelope,dict) and set(envelope)=={"challenge","checkpoint","mac"}
            and _digest(envelope["challenge"]) and _digest(envelope["mac"]),
            "Invalid server checkpoint envelope")
    value=envelope["checkpoint"]
    require(isinstance(value,dict) and set(value)==CHECKPOINT_KEYS
            and type(value["schema_version"]) is int and value["schema_version"]==2
            and type(value["client_id"]) is int and value["client_id"]>0
            and isinstance(value["runtime_commit"],str) and COMMIT.fullmatch(value["runtime_commit"])
            and _digest(value["epoch"]) and _digest(value["session"])
            and type(value["rd_present"]) is bool
            and (value["rd"] is None or value["rd_present"] and _digest(value["rd"]))
            and value["control_room_projection_verified"] is True
            and value["release_administration_projection_verified"] is True
            and all(value[k] is False for k in ("physical_qualification","promotion_authorized","deployment_authorized")),
            "Invalid server checkpoint identity")
    stamp(value["sampled_at"])
    media=value["media"]
    require(media is None or (value["rd"] is not None and isinstance(media,dict)
            and set(media)=={"generation","sequence"} and _digest(media["generation"])
            and type(media["sequence"]) is int and 0<=media["sequence"]<=2**53-1),
            "Invalid server media checkpoint")
    require(hmac.compare_digest(envelope["mac"],_mac(envelope["challenge"],value)),
            "Server checkpoint integrity differs")
    return value


def validate_report(report, signature, public_key, *, now):
    require(isinstance(report,dict) and set(report)=={"schema_version","client_id","frontend_commit",
            "backend_commit","observations","administrative_observations","order_receipts","checkpoints"}
            and type(report["schema_version"]) is int and report["schema_version"]==3
            and type(report["client_id"]) is int and report["client_id"]>0
            and isinstance(report["backend_commit"],str) and COMMIT.fullmatch(report["backend_commit"])
            and report["frontend_commit"]==report["backend_commit"]
            and isinstance(report["observations"],dict) and set(report["observations"])==OBSERVATIONS
            and all(v is True for v in report["observations"].values())
            and isinstance(report["administrative_observations"],dict)
            and set(report["administrative_observations"])==ADMIN_OBSERVATIONS
            and all(v is True for v in report["administrative_observations"].values())
            and isinstance(report["checkpoints"],list) and len(report["checkpoints"])==4
            and isinstance(signature,str) and SIGNATURE.fullmatch(signature)
            and isinstance(public_key,bytes) and len(public_key)==32,
            "Incomplete trusted runner report")
    # Validate bounded shape before signature processing. Only ASCII fixed
    # fields, hashes, booleans and bounded integers enter canonical JSON.
    orders.validate_references(report["order_receipts"])
    baseline,first,last,final=[unseal(e) for e in report["checkpoints"]]
    require(len({e["challenge"] for e in report["checkpoints"]})==1,
            "Checkpoint challenge changed")
    for value in (baseline,first,last,final):
        require(value["client_id"]==report["client_id"]
                and value["runtime_commit"]==report["backend_commit"]
                and value["epoch"]==baseline["epoch"] and value["session"]==baseline["session"],
                "Checkpoint installation or login changed")
    times=[stamp(v["sampled_at"]) for v in (baseline,first,last,final)]
    require(times[0]<times[1]<times[2]<times[3]<=utc(now)
            and 180<=(times[3]-times[0]).total_seconds()<=MAX_SECONDS
            and (times[2]-times[1]).total_seconds()>=27
            and (times[3]-times[2]).total_seconds()>=30,
            "Live browser observation chronology differs")
    require(not baseline["rd_present"] and baseline["rd"] is None
            and all(v["rd_present"] for v in (first,last,final))
            and first["rd"] is not None and first["rd"]==last["rd"]==final["rd"]
            and first["media"] is not None and last["media"] is not None
            and first["media"]["generation"]==last["media"]["generation"]
            and first["media"]["sequence"]<last["media"]["sequence"],
            "Concurrent relay and publication evidence differs")
    Ed25519PublicKey.from_public_bytes(public_key).verify(bytes.fromhex(signature),
        b"clientflow/operator-browser-report/v3\x00"+canonical(report))
    return baseline,first,last,final


def event_id(report):
    return str(uuid.uuid5(uuid.NAMESPACE_URL,
        "clientflow/operator-browser/v1/"+report["checkpoints"][0]["challenge"]))


def _current_epoch(session, client_id, runtime_commit, now):
    _,policy=resolve(session,client_id)
    bound=rd.context(session,client_id,runtime_commit=runtime_commit,now=now)
    media=ls.context(session,client_id,runtime_commit=runtime_commit,now=now)
    if bound is None or media is None:
        return None,None
    return bound,checkpoint.epoch_digest(bound,media,policy.revision)


def require_observation_lifetime(row, bound, baseline, first, last, final, *, now):
    """The entire concurrent interval must fit the actual RD session."""
    times=[stamp(value["sampled_at"]) for value in (baseline,first,last,final)]
    installed=stamp(bound["installation_completed_at"])
    created=utc(row.created_at)
    expires=utc(row.expires_at)
    require(installed<=times[0]<=created<=times[1]<times[2]<times[3]
            <=min(expires,utc(now)),
            "Browser observation outside installation or RD lifetime")
    if row.disconnected_at is not None:
        require(times[3]<=utc(row.disconnected_at),
                "Browser observation extends beyond RD disconnect")


def _verify_transport(session, row, tunnel_id, bound, final, now):
    receipt=session.get(RemoteDesktopSessionEvent,tunnel_id)
    require(receipt is not None and receipt.id==tunnel_id and row.requested_by_user_id is not None
            and final["rd"]==checkpoint.digest(["operator-rd-v1",row.id,tunnel_id]),
            "Exact ordinary relay missing")
    proof=rd.verify(row,receipt,bound,now=now)
    require(proof["encrypted_bidirectional_transport_observed"] is True
            and utc(receipt.created_at)<=stamp(final["sampled_at"]),
            "Ordinary relay receipt chronology differs")


def record(session, client_id, *, user_id, auth_binding, runtime_commit, relay, report, signature, now):
    """Call only after ordinary active auth, with server-owned live relay identity."""
    from . import clientflow_managed_rollout as managed
    public_key=key_bytes()
    require(public_key is not None and relay is not None,"Trusted runner or active relay unavailable")
    baseline,first,last,final=validate_report(report,signature,public_key,now=now)
    require(client_id==report["client_id"] and runtime_commit==report["backend_commit"]
            and 0<=(utc(now)-stamp(final["sampled_at"])).total_seconds()<=45,
            "Current receipt scope or freshness differs")
    managed.lock_system_client(session,client_id)
    bound,identity=_current_epoch(session,client_id,runtime_commit,now)
    require(identity is not None and identity==final["epoch"]
            and checkpoint.digest(["operator-session-v1",auth_binding,identity,user_id])==final["session"],
            "Current authenticated installation or login changed")
    sid,tid,credential,version=relay
    require(credential==bound["credential_id"] and version==bound["token_version"],
            "Current relay credential changed")
    row=session.get(RemoteDesktopSession,sid)
    require(row is not None and row.client_id==client_id and row.requested_by_user_id==user_id
            and row.status in {"authorized","connected"} and row.disconnected_at is None
            and utc(row.expires_at)>utc(now),"Current ordinary session unavailable")
    require_observation_lifetime(row,bound,baseline,first,last,final,now=now)
    _verify_transport(session,row,tid,bound,final,now)
    orders.verify(session,client_id,user_id,report["order_receipts"],now=now)
    identity_id=event_id(report)
    require(session.get(RemoteDesktopSessionEvent,identity_id) is None,
            "Browser challenge already consumed")
    session.add(RemoteDesktopSessionEvent(id=identity_id,remote_desktop_session_id=sid,
        event_type=EVENT,created_at=utc(now).replace(tzinfo=None),
        details={"key_id":hashlib.sha256(public_key).hexdigest(),"tunnel_id":tid,
                 "report":report,"signature":signature}))
    return {"receipt_id":identity_id,"trusted_browser_receipt_verified":True,
            "physical_qualification":False,"promotion_authorized":False,"deployment_authorized":False}


def observe(session, client_id, *, runtime_commit, now):
    """Read-only revalidation from the server journal, not a client PASS flag."""
    public_key=key_bytes()
    if public_key is None:
        return None
    bound,identity=_current_epoch(session,client_id,runtime_commit,now)
    if identity is None:
        return None
    after=stamp(bound["installation_completed_at"]).replace(tzinfo=None)
    rows=session.exec(select(RemoteDesktopSession,RemoteDesktopSessionEvent)
        .join(RemoteDesktopSessionEvent,RemoteDesktopSessionEvent.remote_desktop_session_id==RemoteDesktopSession.id)
        .where(RemoteDesktopSession.client_id==client_id,RemoteDesktopSessionEvent.event_type==EVENT,
               RemoteDesktopSessionEvent.created_at>=after)
        .order_by(RemoteDesktopSessionEvent.created_at.desc(),RemoteDesktopSessionEvent.id.desc()).limit(33)).all()
    require(len(rows)<=32,"Browser receipt inventory exceeds bound")
    key_id=hashlib.sha256(public_key).hexdigest()
    for row,event in rows:
        details=event.details
        require(isinstance(details,dict) and set(details)=={"key_id","tunnel_id","report","signature"}
                and server_event(event) and event.remote_desktop_session_id==row.id,
                "Invalid server browser journal")
        if details["key_id"]!=key_id:
            continue
        report=details["report"]
        if report.get("backend_commit")!=runtime_commit:
            continue
        baseline,first,last,final=validate_report(report,details["signature"],public_key,now=event.created_at)
        if final["epoch"]!=identity:
            continue
        require(event.id==event_id(report) and report["client_id"]==client_id
                and after<=utc(event.created_at).replace(tzinfo=None)
                and utc(event.created_at)<=utc(now)
                and 0<=(utc(event.created_at)-stamp(final["sampled_at"])).total_seconds()<=45,
                "Stored browser receipt scope or chronology differs")
        require_observation_lifetime(row,bound,baseline,first,last,final,now=event.created_at)
        _verify_transport(session,row,details["tunnel_id"],bound,final,now)
        # Revalidate existing source receipts independently, rather than
        # trusting the runner's assertion about an order or its outcome.
        order_verified=orders.verify(session,client_id,row.requested_by_user_id,
                                     report["order_receipts"],now=now)
        return {"receipt_id":event.id,"runtime_commit":runtime_commit,
                "deployment_id":bound["deployment_id"],"boot_id":bound["boot_id"],
                "trusted_browser_receipt_verified":True,
                "actual_browser_playback_and_tab_visibility_verified":True,
                "concurrent_ordinary_native_rd_verified":True,
                "control_room_browser_observed":True,"release_administration_browser_observed":True,
                "control_room_rendered_values_verified":True,"control_room_automatic_refresh_verified":True,
                "release_administration_rendered_values_verified":True,
                "release_administration_read_only_refresh_verified":True,
                "browser_order_receipt_verified":order_verified}
    return None
