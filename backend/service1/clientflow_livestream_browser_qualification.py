"""Bounded autonomous Livestream browser qualification, no human impersonation.

The existing authenticated Livestream publisher and durable viewer lifecycle
own the generation. A separate machine job is never claimed by the ordinary
start/stop command queue. It grants only exact snapshot bytes to the matching
current Livestream credential. Browser work runs on the reviewed client.
"""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import re
import secrets
import stat
import threading
import time
import uuid

from sqlmodel import select

from . import clientflow_managed_rollout as managed
from .clientflow_qualification_installation import ExecutionObservation, resolve
from .clientflow_machine_recovery_exercise import FIRST_SCOPED_SEQUENCE, qualification_clients
from .clientflow_rd_qualification_binding import require, utc
from .clientflow_qualification_summary import PLANNED_DISPLAY_SLEEP
from .livestream_v2_models import (
    LivestreamV2AgentStatus, LivestreamV2Command, LivestreamV2Credential, LivestreamV2Viewer,
    LIVESTREAM_STATUS_BINDING, livestream_status_binding,
)
from .models import Client

COMMAND = "qualification_browser_decode_v1"
SOURCE = "clientflow_machine_browser_v1"
WAITING, READY, RUNNING, VERIFIED, FAILED = (
    "qualification_waiting_media","qualification_ready","qualification_running",
    "qualification_verified","qualification_failed")
ACTIVE = (WAITING,READY,RUNNING)
ASSET_ROOT = Path("/opt/display/browser-qualification")
MAX_ITEM = 8*1024*1024
MAX_TOTAL = 24*1024*1024
MAX_ATTEMPTS = 3
JOB_SECONDS = 180
CLAIM_SECONDS = 60
# The installed agent waits five seconds for the HTTP claim. Leave time
# for transaction commit and delivery, without changing its lease.
CLAIM_RESPONSE_BUDGET_SECONDS = 4
COOLDOWN_SECONDS = 300
# A single process-local snapshot for the existing single-machine lane.
# Never extend the ordinary HLS reader grace or write additional media files.
SNAPSHOT_CACHE_SECONDS = 30
CAPABILITY = "browser_playback_marker_probe"
DENIED = (ValueError,RuntimeError,OSError,TypeError,KeyError,AttributeError)
PENDING_PHASES = frozenset({
    "installation_identity", "exercise_scope", "live_same_boot",
    "live_configuration", "display_sleep", "livestream_credential", "quiescence",
    "job_history", "locked_browser_assets", "generation_start",
    "visual_admission", "active_binding", "active_generation",
    "active_geometry", "snapshot_binding", "snapshot_geometry",
    "snapshot_publication", "snapshot_assets", "snapshot_sequence", "snapshot_cache",
    "active_claim", "active_credential", "active_viewer",
    "asset_descriptor", "asset_read", "asset_digest",
    "visual_identity", "visual_journal", "result_validation", "result_cleanup",
})
FAILURE_PHASES = PENDING_PHASES | frozenset({
    "unclassified", "worker_failed", "scope_removed", "job_deadline",
    "claim_expired", "viewer_ended", "viewer_not_exclusive", "snapshot_retired",
})


class BrowserQualificationPending(ValueError):
    """Fixed diagnostic only; not a new authorization or result."""
    def __init__(self, phase):
        if phase not in PENDING_PHASES:
            raise ValueError("Invalid browser qualification diagnostic")
        self.phase = phase
        super().__init__(phase)


@contextmanager
def _phase(name):
    if name not in PENDING_PHASES:
        raise ValueError("Invalid browser qualification diagnostic")
    try:
        yield
    except BrowserQualificationPending:
        raise
    except DENIED as exc:
        # Keep the denial fail-closed and do not expose exception strings.
        raise BrowserQualificationPending(name) from exc


def pending_phase(exc):
    if isinstance(exc, BrowserQualificationPending) and exc.phase in PENDING_PHASES:
        return exc.phase
    return "unclassified"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read_regular(directory, name, maximum):
    require(isinstance(name,str) and "/" not in name and name not in {".",".."},
            "Invalid qualification media filename")
    fd = os.open(directory,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC)
    try:
        opened = os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC,dir_fd=fd)
        with os.fdopen(opened,"rb") as stream:
            meta = os.fstat(stream.fileno())
            require(stat.S_ISREG(meta.st_mode) and 0<meta.st_size<=maximum,
                    "Invalid bounded qualification media")
            data = stream.read(maximum+1)
            require(len(data)==meta.st_size,"Qualification media changed while reading")
            return data
    finally:
        os.close(fd)


def asset(name,data):
    require(0<len(data)<=MAX_ITEM,"Qualification asset limit exceeded")
    return {"name":name,"size":len(data),"sha256":digest(data)}


def browser_assets(root=ASSET_ROOT):
    metadata = json.loads(read_regular(root,"assets.json",16384))
    require(isinstance(metadata,dict) and set(metadata)=={"hls_version","hls_integrity","sha256"}
            and set(metadata["sha256"])=={"hls.js","frame.mjs","proof.mjs","HLS-LICENSE"},
            "Locked browser assets missing")
    items = []
    for name in ("hls.js","frame.mjs","proof.mjs"):
        value = asset(name,read_regular(root,name,2*1024*1024))
        require(value["sha256"]==metadata["sha256"][name],"Browser asset differs from locked build")
        items.append(value)
    return items


class SnapshotMediaCache:
    """One exact, bounded, ephemeral media set; no authority or persistence.

    The caller already holds the client lock and verifies the actual marker,
    generation, credential, viewer and installation. This cache only keeps
    the immutable bytes read during that verification. A process restart,
    transaction rollback or timeout cannot create evidence: an unavailable
    cache is a failed attempt. No ordinary HLS read can access this object.
    """
    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._entry = None
        self._claim = None

    @staticmethod
    def key(job_id, generation, snap):
        return (job_id, generation, snap["manifest_sha256"],
                tuple((item["name"], item["size"], item["sha256"]) for item in snap["assets"]))

    def _prune_locked(self):
        if self._entry is not None and self._clock() >= self._entry[1]:
            self._entry = None
            self._claim = None

    def prune(self):
        with self._lock:
            self._prune_locked()

    def store(self, job_id, generation, snap, media, *, ttl):
        require(type(ttl) in (int,float) and math.isfinite(ttl)
                and 0 < ttl <= SNAPSHOT_CACHE_SECONDS,
                "Invalid snapshot retention")
        descriptors = {item["name"]: item for item in snap["assets"]}
        require(isinstance(media,dict) and media and set(media)==set(snap["media"])
                and len(descriptors)==len(snap["assets"])
                and len(media)<=5 and all(isinstance(raw,bytes) for raw in media.values())
                and sum(len(raw) for raw in media.values())<=MAX_TOTAL
                and all(asset(name,raw)==descriptors.get(name) for name,raw in media.items()),
                "Exact immutable snapshot media differs")
        key = self.key(job_id,generation,snap)
        with self._lock:
            self._prune_locked()
            require(self._entry is None, "Another immutable snapshot is active")
            self._entry = (key,self._clock()+ttl,dict(media))
            self._claim = None

    def available(self, job_id, generation, snap):
        key = self.key(job_id,generation,snap)
        with self._lock:
            self._prune_locked()
            return self._entry is not None and self._entry[0]==key

    def read(self, job_id, generation, snap, name):
        key = self.key(job_id,generation,snap)
        with self._lock:
            self._prune_locked()
            require(self._entry is not None and self._entry[0]==key
                    and name in self._entry[2], "Exact immutable snapshot retired")
            return self._entry[2][name]

    def remember_claim(self, row, token):
        """One process-local response recovery; no plaintext credential in SQL."""
        key = self.key(row.id,row.payload["generation_id"],row.payload["snapshot"])
        with self._lock:
            self._prune_locked()
            if self._entry is not None and self._entry[0]==key:
                self._claim = (key,token)

    def pending_claim(self, row, *, consume=False):
        key = self.key(row.id,row.payload["generation_id"],row.payload["snapshot"])
        with self._lock:
            self._prune_locked()
            if (self._claim is None or self._claim[0]!=key
                    or not isinstance(row.claim_token_digest,str)
                    or not secrets.compare_digest(row.claim_token_digest,
                            digest(self._claim[1].encode("ascii")))):
                return None
            token = self._claim[1]
            if consume:
                self._claim = None
            return token

    def forget_claim(self, job_id):
        with self._lock:
            self._prune_locked()
            if self._claim is not None and self._claim[0][0]==job_id:
                self._claim = None

    def discard(self, job_id):
        with self._lock:
            self._prune_locked()
            if self._entry is not None and self._entry[0][0]==job_id:
                self._entry = None
                self._claim = None


_snapshot_media = SnapshotMediaCache()


def _snapshot_available(row):
    # Old jobs staged before this backend upgrade retain the previous exact
    # filesystem read contract. New jobs never fall back to rotated bytes.
    return ("snapshot_memory" not in row.payload or
            (row.payload["snapshot_memory"] is True and _snapshot_media.available(
                row.id,row.payload["generation_id"],row.payload["snapshot"])))


def manifest_snapshot(raw,generation,*,sequence_floor=None):
    """Select the actual last 3–4 contiguous published segments.

    A finite local playlist is constructed from exact durations and files;
    no video is transcoded. Both TS and ordinary independent fMP4 init+media
    are supported. Unknown/discontinuous/encrypted playlists fail closed.
    """
    from .routers.livestream_media import manifest_generation
    require(manifest_generation(raw)==generation,"Published manifest generation differs")
    lines = raw.decode("utf-8").splitlines()
    first = None
    target = None
    init = None
    version = None
    pairs = []
    pending = None
    for line in lines[2:]:
        line = line.strip()
        if not line:
            continue
        if line.startswith("#EXT-X-MEDIA-SEQUENCE:") and first is None and not pairs:
            first = int(line.partition(":")[2])
        elif line.startswith("#EXT-X-TARGETDURATION:") and target is None and not pairs:
            target = int(line.partition(":")[2])
        elif line.startswith("#EXT-X-VERSION:") and version is None and not pairs:
            version = int(line.partition(":")[2])
        elif line in ("#EXT-X-ALLOW-CACHE:YES","#EXT-X-ALLOW-CACHE:NO","#EXT-X-INDEPENDENT-SEGMENTS"):
            require(pending is None,"Unexpected playlist directive")
        elif line == f'#EXT-X-MAP:URI="g-{generation}-init.mp4"' and init is None and not pairs:
            init = f"g-{generation}-init.mp4"
        elif line.startswith("#EXTINF:") and pending is None:
            duration = float(line[8:].split(",",1)[0])
            require(math.isfinite(duration) and .1<=duration<=10,"Invalid segment duration")
            pending = duration
        else:
            match = re.fullmatch(r"g-"+re.escape(generation)+r"-(segment-([0-9]{9})\.(ts|m4s))",line)
            require(match is not None and pending is not None,"Unsupported live playlist")
            pairs.append((match[1],int(match[2]),match[3],pending,line))
            pending = None
    require(pending is None and type(first) is int and first>=0 and type(target) is int and 1<=target<=10
            and 3<=len(pairs)<=30 and [p[1] for p in pairs]==list(range(first,first+len(pairs)))
            and len({p[2] for p in pairs})==1 and (init is not None)==(pairs[0][2]=="m4s"),
            "Incomplete or non-contiguous live manifest")
    # A marker-bound snapshot may contain three eligible segments even
    # when the fourth-most-recent segment predates the challenge. Never
    # include that earlier segment merely to fill the four-segment window.
    if sequence_floor is not None:
        require(type(sequence_floor) is int and sequence_floor>=0,
                "Invalid visual sequence floor")
        pairs = [pair for pair in pairs if pair[1]>sequence_floor]
    selected = pairs[-4:]
    require(3<=len(selected)<=4 and sum(p[3] for p in selected)>=.5,
            "Insufficient actual post-challenge media duration")
    header = ["#EXTM3U",f"#PLANIQ-GENERATION:{generation}",
              f"#EXT-X-VERSION:{max(7 if init else 3,version or 3)}",
              f"#EXT-X-TARGETDURATION:{target}",f"#EXT-X-MEDIA-SEQUENCE:{selected[0][1]}"]
    mapping = {}
    if init:
        header.append('#EXT-X-MAP:URI="init.mp4"')
        mapping["init.mp4"] = init
    for name,_,_,duration,stored in selected:
        header.extend((f"#EXTINF:{duration:.6f},",name))
        mapping[name]=stored
    header.append("#EXT-X-ENDLIST")
    return ("\n".join(header)+"\n").encode("ascii"),mapping,[selected[0][1],selected[-1][1]]


def snapshot(directory,generation,*,asset_root=ASSET_ROOT,sequence_floor=None,collect=None):
    raw = read_regular(directory,"index.m3u8",65536)
    playlist,mapping,sequence = manifest_snapshot(raw,generation,sequence_floor=sequence_floor)
    items = browser_assets(asset_root)+[asset("index.m3u8",playlist)]
    total=sum(item["size"] for item in items)
    require(total<=MAX_TOTAL,"Browser media total exceeds bound")
    media={}
    for name,stored in mapping.items():
        remaining=min(MAX_ITEM,MAX_TOTAL-total)
        require(remaining>0,"Browser media total exceeds bound")
        raw_media=read_regular(directory,stored,remaining)
        items.append(asset(name,raw_media))
        total+=len(raw_media)
        if collect is not None:
            media[name]=raw_media
    if collect is not None:
        collect.update(media)
    return {"assets":items,"playlist":playlist.decode("ascii"),"media":mapping,
        "sequence":sequence,"manifest_sha256":digest(raw)}


def context(session,client_id,*,runtime_commit,now,execution=False,observation=None):
    from scripts.clientflow_qualification_live_runtime import observe_live_runtime
    require(isinstance(runtime_commit,str) and re.fullmatch(r"[a-f0-9]{40}",runtime_commit),
            "Exact backend runtime required")
    if execution:
        require(os.environ.get("RENDER_GIT_COMMIT")==runtime_commit,
                "Browser qualification execution requires current backend runtime")
    status = session.exec(select(LivestreamV2AgentStatus).where(
        LivestreamV2AgentStatus.client_id==client_id)).one_or_none()
    if (status is None or not isinstance(status.status_payload,dict)
            or type(status.status_payload.get(CAPABILITY)) is not int
            or status.status_payload[CAPABILITY]!=1):
        return None
    with _phase("installation_identity"):
        latest,policy = (resolve(session,client_id,execution=execution) if observation is None
                         else observation.installation(session,client_id,runtime_commit=runtime_commit,
                                                       now=now,execution=execution))
    if policy.target["target_release_sequence"] < FIRST_SCOPED_SEQUENCE:
        return None
    with _phase("exercise_scope"):
        require(qualification_clients(session,policy,{client_id})=={client_id},
                "Browser job not in exact reviewed release exercise")
    with _phase("live_same_boot"):
        live = (observe_live_runtime(session,client_id,policy,now,
                **({"execution_observation": True} if execution else {})) if observation is None
                else observation.live(session,client_id,runtime_commit=runtime_commit,
                                      now=now,execution=execution))
        require(live[0]["state"]=="PASS", "Live installation identity differs")
    # A verified sleep is not a failed browser or permission to wake it.
    # Do not issue/claim/continue a graphical machine job while asleep.
    # Read-only observation of previously earned evidence remains independent.
    if execution:
        with _phase("display_sleep"):
            require(live[1].get("diagnostic") != PLANNED_DISPLAY_SLEEP,
                    "Display sleep intentionally stopped kiosk")
    with _phase("live_configuration"):
        require(live[5]["state"]=="PASS", "Live configuration identity differs")
    with _phase("livestream_credential"):
        creds = session.exec(select(LivestreamV2Credential).where(
            LivestreamV2Credential.client_id==client_id,LivestreamV2Credential.revoked_at.is_(None)
        ).limit(2)).all()
        require(len(creds)==1 and status.status_payload.get(LIVESTREAM_STATUS_BINDING)==livestream_status_binding(creds[0]),
                "Exact Livestream credential missing")
    cred = creds[0]
    return {"client_id":client_id,"deployment_id":latest.id,"release_id":policy.target["target_release_id"],
        "bundle_sha256":policy.target["bundle_sha256"],"runtime_commit":runtime_commit,
        "boot_id":live[0]["evidence"]["boot_id"],"credential_id":cred.id,
        "token_version":cred.token_version,"installation_completed_at":utc(latest.completed_at).isoformat()}


def capture_geometry(status,generation,now):
    geometry = status.status_payload.get("capture_geometry")
    require(isinstance(geometry,dict) and set(geometry)=={"generation_id","width","height","changes","observed_at"}
        and geometry["generation_id"]==generation.id and type(geometry["changes"]) is int and geometry["changes"]==0
        and all(type(geometry[k]) is int and 16<=geometry[k]<=8192 for k in ("width","height"))
        and geometry["width"]*geometry["height"]<=32*1024*1024
        and type(geometry["observed_at"]) in (int,float) and math.isfinite(geometry["observed_at"])
        and utc(now).timestamp()-45 <= geometry["observed_at"] <= utc(now).timestamp()+2
        and geometry["observed_at"] >= utc(generation.created_at).timestamp()-2,
        "Fresh stable negotiated source geometry missing")
    return {k:geometry[k] for k in ("width","height")}


def _jobs(session,bound):
    from .clientflow_qualification_epoch_history import epoch_predicate, valid_epoch, MAX_HISTORY
    after = datetime.fromisoformat(bound["installation_completed_at"]).replace(tzinfo=None)
    rows = session.exec(select(LivestreamV2Command).where(
        LivestreamV2Command.client_id==bound["client_id"],LivestreamV2Command.command_type==COMMAND,
        LivestreamV2Command.created_at>=after, epoch_predicate(LivestreamV2Command.payload, bound)
    ).order_by(LivestreamV2Command.created_at.desc(),LivestreamV2Command.id.desc()).limit(MAX_HISTORY+1)).all()
    require(len(rows)<=MAX_HISTORY,"Current browser qualification epoch history exceeded")
    for row in rows:
        require(isinstance(row.payload,dict) and valid_epoch(row.payload.get("binding")),
                "Invalid browser qualification attempt")
    rows = [row for row in rows if row.payload.get("binding")==bound]
    require(len(rows)<=MAX_ATTEMPTS,"Browser qualification attempt bound exceeded")
    return rows

def _viewer(session,row):
    viewers = session.exec(select(LivestreamV2Viewer).where(
        LivestreamV2Viewer.client_id==row.client_id,LivestreamV2Viewer.viewer_id==row.id
    ).limit(2)).all()
    require(len(viewers)==1 and viewers[0].principal_key=="machine-qualification:"+row.id
            and viewers[0].source==SOURCE,"Machine viewer identity differs")
    return viewers[0]


def close(session,row,now,*,success=False,result=None,reason="worker_failed"):
    require(reason in FAILURE_PHASES, "Invalid browser qualification closure reason")
    viewer = _viewer(session,row)
    require(not success or viewer.ended_at is None,"Qualification viewer already ended")
    if viewer.ended_at is None:
        viewer.ended_at = utc(now).replace(tzinfo=None)
        viewer.end_reason = "qualification_complete" if success else "qualification_closed"
        session.add(viewer)
    row.state = VERIFIED if success else FAILED
    row.result = result if success else None
    if not success:
        row.payload = {**row.payload, "failure_phase": reason}
        logging.getLogger("uvicorn.error").info(
            "machine_browser_qualification_closed phase=%s", reason)
    row.claim_token_digest = None
    row.lease_expires_at = None
    row.completed_at = row.updated_at = utc(now).replace(tzinfo=None)
    session.add(row)
    # A rollback after close may invalidate the staging copy early; it can
    # never grant evidence or allow a later job to read another job's media.
    _snapshot_media.discard(row.id)


def _deadline(row):
    return utc(row.created_at)+timedelta(seconds=JOB_SECONDS)


def _credential(bound,credential):
    require(credential is not None and credential.id==bound["credential_id"]
        and credential.client_id==bound["client_id"] and credential.token_version==bound["token_version"]
        and credential.revoked_at is None,"Qualification credential differs")


def marker_for_nonce(nonce):
    """Balanced synthetic pattern, unique to this server-owned browser job."""
    if not isinstance(nonce,str) or not re.fullmatch(r"[a-f0-9]{64}",nonce):
        raise ValueError("Invalid browser qualification nonce")
    for retry in range(256):
        raw=hashlib.sha256(f"clientflow-hls-marker-v1:{nonce}:{retry}".encode("ascii")).digest()
        marker=format(int.from_bytes(raw[:3],"big"),"024b")
        if 6<=marker.count("1")<=18:
            return marker
    raise ValueError("Unable to derive balanced browser qualification marker")


def _header(row):
    payload = row.payload
    return {"job_id":row.id,"nonce":payload["nonce"],"generation_id":payload["generation_id"],
            **payload["geometry"],"assets":payload["snapshot"]["assets"]}


def _fingerprint(header):
    return digest(json.dumps(header["assets"],sort_keys=True,separators=(",",":"),
        ensure_ascii=True).encode("ascii"))


def validate_result(row,result):
    header = _header(row)
    require(isinstance(result,dict) and set(result)=={"job_id","nonce","generation_id","asset_sha256","metrics"}
        and result["job_id"]==row.id and result["nonce"]==header["nonce"]
        and result["generation_id"]==header["generation_id"] and result["asset_sha256"]==_fingerprint(header),
        "Actual browser challenge identity differs")
    metrics = result["metrics"]
    require(isinstance(metrics,dict) and set(metrics)=={"width","height","presented_frames",
        "media_advance_ms","decoded_frames","nonuniform_frames","marker_frames","object_fit"}
        and all(type(metrics[k]) is int for k in ("width","height","presented_frames","media_advance_ms","decoded_frames","nonuniform_frames","marker_frames"))
        and (metrics["width"],metrics["height"])==(header["width"],header["height"])
        and 3<=metrics["marker_frames"]==metrics["nonuniform_frames"]<=metrics["presented_frames"]<=metrics["decoded_frames"]<=2000
        and 200<=metrics["media_advance_ms"]<=20000 and metrics["object_fit"]=="contain",
        "Actual browser presentation or native proportions differ")
    return {"asset_sha256":result["asset_sha256"],"generation_id":result["generation_id"],
            "metrics":dict(metrics)}



# The Shout coordinator owns overlay admission and its authenticated reply.
# This lane owns the exact HLS generation and the single machine viewer.
SHARED_VISUAL_BINDING = ("client_id","deployment_id","release_id","bundle_sha256",
                         "runtime_commit","boot_id","installation_completed_at")


def has_active_job(session, client_id):
    """Read under the shared client lock before reserving another machine lane."""
    return session.exec(select(LivestreamV2Command.id).where(
        LivestreamV2Command.client_id == client_id,
        LivestreamV2Command.command_type == COMMAND,
        LivestreamV2Command.state.in_(ACTIVE)).limit(1)).first() is not None


def visual_candidate(session,client_id,*,runtime_commit,now,observation=None):
    """Under the shared client lock, select one eligible, unbound HLS job."""
    from . import livestream_v2 as media
    from scripts.clientflow_qualification_live_runtime import _livestream_publication
    rows=session.exec(select(LivestreamV2Command).where(
        LivestreamV2Command.client_id==client_id,LivestreamV2Command.command_type==COMMAND,
        LivestreamV2Command.state==WAITING).limit(2)).all()
    require(len(rows)<=1,"Ambiguous visual browser job")
    if not rows:
        return None
    row=rows[0]
    phase="marker_budget"
    publication_diagnostic = {}
    try:
        require("visual" not in row.payload and utc(now)+timedelta(seconds=75)<_deadline(row),
                "Visual browser marker already bound or insufficient budget")
        phase="marker_viewer"
        require(not media.explicit_stop_latched(session,client_id)
                and _viewer(session,row).ended_at is None and media.active_viewer_count(session,client_id)==1,
                "Visual browser viewer unavailable")
        phase="marker_binding"
        bound=context(session,client_id,runtime_commit=runtime_commit,now=now,execution=True,
                      **({"observation":observation} if observation is not None else {}))
        require(bound==row.payload["binding"],"Visual browser binding differs")
        phase="marker_generation"
        generation=media.current_generation(session,client_id)
        require(generation is not None and generation.id==row.payload["generation_id"]
                and generation.state=="running","Visual browser generation differs")
        phase="marker_geometry"
        status=session.exec(select(LivestreamV2AgentStatus).where(
            LivestreamV2AgentStatus.client_id==client_id)).one_or_none()
        # The request clock predates the client lock and these SQL reads.
        # Evaluate fresh server-stamped samples at their actual observation
        # instant; never add skew tolerance or extend the original job budget.
        sampled_at=datetime.now(timezone.utc)
        require(sampled_at>=utc(now),"Marker observation clock regressed")
        geometry=capture_geometry(status,generation,sampled_at)
        phase="marker_budget"
        require(sampled_at+timedelta(seconds=75)<_deadline(row),
                "Insufficient remaining marker budget")
        phase="marker_publication"
        _livestream_publication(status,[generation],client_id=client_id,now=sampled_at,
            completed_at=datetime.fromisoformat(bound["installation_completed_at"]),
            diagnostic=publication_diagnostic)
        phase="marker_sequence"
        require(type(generation.last_sequence) is int and generation.last_sequence>=0,
                "Visual browser sequence floor missing")
    except DENIED:
        logging.getLogger("uvicorn.error").info(
            "machine_livestream_marker_pending phase=%s publication=%s",phase,
            publication_diagnostic.get("phase","not_sampled"))
        return None
    return row,geometry,generation.last_sequence


def bind_visual(session,candidate,sid,rd_bound,marker):
    row,geometry,floor=candidate
    bound=row.payload["binding"]
    require(all(bound[k]==rd_bound[k] for k in SHARED_VISUAL_BINDING)
            and marker==marker_for_nonce(row.payload["nonce"]) and "visual" not in row.payload,
            "Visual challenge binding differs")
    row.payload={**row.payload,"geometry":geometry,"visual":{
        "session_id":sid,"challenge_sha256":digest(marker.encode("ascii")),
        "sequence_floor":floor}}
    session.add(row)


def _visual_row(session,client_id,sid):
    rows=session.exec(select(LivestreamV2Command).where(
        LivestreamV2Command.client_id==client_id,LivestreamV2Command.command_type==COMMAND,
        LivestreamV2Command.state==WAITING).limit(2)).all()
    require(len(rows)<=1,"Ambiguous visual snapshot job")
    return next((row for row in rows if row.payload.get("visual",{}).get("session_id")==sid),None)


def stage_visual_snapshot(session,rd_row,rd_bound,proof,now):
    """Stage only existing published media after an authenticated overlay receipt.

    No persistent media store or longer HLS retention. Keep only the exact
    selected bytes in one bounded process-local copy while the existing
    agent claims and downloads its assets. A missing marker still fails.
    """
    from . import livestream_v2 as media
    from .routers.livestream_media import safe_client_dir
    from scripts.clientflow_qualification_live_runtime import _livestream_publication
    row=_visual_row(session,rd_row.client_id,rd_row.id)
    if row is None:
        return
    try:
        with _phase("snapshot_binding"):
            bound=context(session,row.client_id,runtime_commit=rd_bound["runtime_commit"],now=now,execution=True)
            generation=media.current_generation(session,row.client_id)
            marker=row.payload["visual"]
            require(bound==row.payload["binding"] and all(bound[k]==rd_bound[k] for k in SHARED_VISUAL_BINDING)
                    and marker["challenge_sha256"]==proof["challenge_sha256"]
                    and utc(row.created_at)<=utc(rd_row.created_at)<=utc(now)<_deadline(row)
                    and generation is not None and generation.id==row.payload["generation_id"]
                    and generation.state=="running" and not media.explicit_stop_latched(session,row.client_id)
                    and _viewer(session,row).ended_at is None and media.active_viewer_count(session,row.client_id)==1,
                    "Visual snapshot scope changed")
        with _phase("snapshot_geometry"):
            status=session.exec(select(LivestreamV2AgentStatus).where(
                LivestreamV2AgentStatus.client_id==row.client_id)).one_or_none()
            require(capture_geometry(status,generation,now)==row.payload["geometry"],
                    "Visual snapshot geometry changed")
        with _phase("snapshot_publication"):
            publication=_livestream_publication(status,[generation],client_id=row.client_id,now=now,
                completed_at=datetime.fromisoformat(bound["installation_completed_at"]))
        with _phase("snapshot_assets"):
            immutable_media={}
            snap=snapshot(Path(safe_client_dir(str(row.client_id))),generation.id,
                sequence_floor=max(marker["sequence_floor"], publication["observed_sequence_range"][0]-1),
                collect=immutable_media)
        with _phase("snapshot_sequence"):
            first,last=snap["sequence"]
            require(marker["sequence_floor"]<first<=last<=generation.last_sequence
                    and publication["observed_sequence_range"][0]<=first,
                    "Visual snapshot predates challenge")
        with _phase("snapshot_cache"):
            _snapshot_media.store(row.id,generation.id,snap,immutable_media,
                ttl=min(SNAPSHOT_CACHE_SECONDS,(_deadline(row)-utc(now)).total_seconds()))
    except DENIED as exc:
        close(session,row,now,reason=pending_phase(exc))
        return
    row.payload={**row.payload,"snapshot":snap,"snapshot_memory":True,
                 "visual_snapshot_at":utc(now).isoformat()}
    row.state=READY
    row.updated_at=utc(now).replace(tzinfo=None)
    session.add(row)


def verify_visual_binding(session,row,*,now,completed_at,execution=False,observation=None):
    """Revalidate the independent server-owned visual journal on claim/finish/read.

    Fresh execution identity is distinct from the original journal time bounds.
    Historical observation never advances its supplied clock.
    """
    from . import clientflow_visual_shout_qualification as visual
    from .remote_desktop_session_models import RemoteDesktopSession
    marker=row.payload["visual"]
    require(isinstance(marker,dict) and set(marker)=={"session_id","challenge_sha256","sequence_floor"}
            and marker["challenge_sha256"]==digest(marker_for_nonce(row.payload["nonce"]).encode("ascii"))
            and type(marker["sequence_floor"]) is int and marker["sequence_floor"]>=0,
            "Visual browser marker binding differs")
    bound=row.payload["binding"]
    with _phase("visual_identity"):
        rd_bound=visual.context(session,row.client_id,runtime_commit=bound["runtime_commit"],now=now,
            **({"execution": True} if execution else {}),
            **({"observation": observation} if observation is not None else {}))
        require(rd_bound is not None and all(bound[k]==rd_bound[k] for k in SHARED_VISUAL_BINDING),
                "Visual browser installation or boot differs")
    rd_row=session.get(RemoteDesktopSession,marker["session_id"])
    starts=visual.events(session,marker["session_id"],visual.START)
    proofs=visual.events(session,marker["session_id"],visual.PROOF)
    require(rd_row is not None and rd_row.id==marker["session_id"] and len(starts)==len(proofs)==1,
            "Independent visual browser journal missing")
    visual.verify(rd_row,starts[0],proofs[0],rd_bound,now=now,reason=visual.LS_REASON)
    stamp=utc(datetime.fromisoformat(row.payload["visual_snapshot_at"]))
    snap=row.payload["snapshot"]
    sequence=snap["sequence"]
    require(starts[0].details["challenge_sha256"]==marker["challenge_sha256"]
            and utc(row.created_at)<=utc(rd_row.created_at)<=utc(proofs[0].created_at)<=stamp
            <=utc(completed_at)<=min(_deadline(row),utc(now))
            and isinstance(sequence,list) and len(sequence)==2
            and all(type(n) is int for n in sequence) and marker["sequence_floor"]<sequence[0]<=sequence[1]
            and 3<=sequence[1]-sequence[0]+1<=4,
            "Visual browser journal chronology or sequence differs")
    generation=row.payload["generation_id"]
    # Re-bind the stored sequence range to the actual ordered asset descriptors
    # and exact generation-namespaced files, not only a claimed range.
    names=[item["name"] for item in snap["assets"]]
    media=[name for name in names if name.startswith("segment-")]
    require(len(media)==sequence[1]-sequence[0]+1
            and all(re.fullmatch(r"segment-[0-9]{9}\.(?:ts|m4s)",name) for name in media)
            and [int(name[8:17]) for name in media]==list(range(sequence[0],sequence[1]+1))
            and len({name.rsplit(".",1)[1] for name in media})==1
            and ("init.mp4" in names)==media[0].endswith(".m4s")
            and snap["media"]=={name:f"g-{generation}-{name}" for name in names
                                if name.startswith("segment-") or name=="init.mp4"}
            and len(names)==len(set(names)),
            "Visual browser snapshot sequence or generation differs")
    # The original Shout verifier observes marker removal; do not claim a
    # configured kiosk surface until its independent post-overlay proof exists.
    return marker["session_id"],rd_row.disconnected_at


def _require_job_geometry(session,row,generation,now):
    status = session.exec(select(LivestreamV2AgentStatus).where(
        LivestreamV2AgentStatus.client_id==row.client_id)).one_or_none()
    require(status is not None, "Current Livestream source geometry missing")
    require(capture_geometry(status,generation,now)==row.payload["geometry"],
            "Browser qualification source geometry changed")


def _validate_running(session,row,credential,claim,now,*,verify_geometry=True):
    from . import livestream_v2 as ls
    with _phase("active_claim"):
        require(row is not None and row.command_type==COMMAND and row.state==RUNNING
            and row.claim_token_digest and isinstance(claim,str)
            and secrets.compare_digest(row.claim_token_digest,digest(claim.encode("ascii")))
            and row.lease_expires_at is not None and utc(now)<utc(row.lease_expires_at)
            and utc(now)<_deadline(row),"Browser qualification claim unavailable")
    bound = row.payload["binding"]
    with _phase("active_credential"):
        _credential(bound,credential)
    with _phase("active_viewer"):
        require(_viewer(session,row).ended_at is None,"Qualification viewer already ended")
    with _phase("active_binding"):
        require(context(session,row.client_id,runtime_commit=bound["runtime_commit"],now=now,execution=True)==bound,
                "Browser qualification installation changed")
    with _phase("active_generation"):
        generation = ls.current_generation(session,row.client_id)
        require(generation is not None and generation.id==row.payload["generation_id"]
            and generation.state=="running" and not ls.explicit_stop_latched(session,row.client_id),
            "Browser qualification generation changed")
    if verify_geometry:
        with _phase("active_viewer"):
            require(ls.active_viewer_count(session,row.client_id)==1,
                    "Qualification viewer no longer exclusive")
        with _phase("active_geometry"):
            _require_job_geometry(session,row,generation,now)
    return generation


def claim(session,credential,now,*,request_started=None):
    started=time.monotonic()
    request_started=started if request_started is None else request_started
    managed.lock_system_client(session,credential.client_id)
    with _phase("job_history"):
        rows = session.exec(select(LivestreamV2Command).where(LivestreamV2Command.client_id==credential.client_id,
            LivestreamV2Command.command_type==COMMAND,
            LivestreamV2Command.state.in_((READY,RUNNING))).limit(2)).all()
        require(len(rows)<=1,"Ambiguous browser qualification jobs")
    if not rows:
        return None
    row=rows[0]
    replay=row.state==RUNNING
    # Ordinary polls while a worker is running are cheap. Only a response
    # lost before the first asset was delivered can be recovered, once.
    if replay and (row.lease_expires_at is None or utc(now)>=utc(row.lease_expires_at)
            or not _snapshot_media.pending_claim(row)):
        return None
    with _phase("active_credential"):
        bound=row.payload["binding"]
        _credential(bound,credential)
    with _phase("active_claim"):
        require(utc(now)<_deadline(row),"Expired browser qualification job")
    # One locked transaction shares the exact installation and same-boot
    # observation; Livestream and independent Shout credentials/journals
    # are still validated separately.
    with ExecutionObservation(session,row.client_id,bound["runtime_commit"],now) as observation:
        with _phase("active_binding"):
            require(context(session,row.client_id,runtime_commit=bound["runtime_commit"],now=now,
                            execution=True,observation=observation)==bound,"Changed browser qualification job")
        from . import livestream_v2 as ls
        with _phase("active_generation"):
            generation=ls.current_generation(session,row.client_id)
            require(generation is not None and generation.id==row.payload["generation_id"]
                    and generation.state=="running" and not ls.explicit_stop_latched(session,row.client_id),
                    "Browser qualification generation changed")
        with _phase("active_viewer"):
            require(_viewer(session,row).ended_at is None and ls.active_viewer_count(session,row.client_id)==1,
                    "Qualification viewer no longer exclusive")
        with _phase("active_geometry"):
            _require_job_geometry(session,row,generation,now)
        with _phase("visual_journal"):
            verify_visual_binding(session,row,now=now,completed_at=now,execution=True,observation=observation)
    if not _snapshot_available(row):
        close(session,row,now,reason="snapshot_retired")
        return None
    expires=(utc(row.lease_expires_at) if replay else
             min(_deadline(row),utc(now)+timedelta(seconds=CLAIM_SECONDS)))
    # Do not consume a READY job if the existing HTTP response budget is
    # already spent. No actual lease or job deadline is extended.
    with _phase("active_claim"):
        finished=time.monotonic()
        require(utc(now)+timedelta(seconds=finished-started)<min(expires,_deadline(row)),
                "Browser qualification claim unavailable")
        if finished-request_started>=CLAIM_RESPONSE_BUDGET_SECONDS:
            logging.getLogger("uvicorn.error").info("machine_browser_claim_pending phase=response_budget")
            return None
    header=_header(row)
    if replay:
        raw=_snapshot_media.pending_claim(row,consume=True)
        if raw is None:
            return None
        logging.getLogger("uvicorn.error").info("machine_browser_claim_response_recovered")
        return {"header":header,"claim_token":raw}
    raw=secrets.token_urlsafe(32)
    row.claim_token_digest=digest(raw.encode("ascii"))
    row.lease_expires_at=expires.replace(tzinfo=None)
    row.state=RUNNING
    row.attempts=1
    row.updated_at=utc(now).replace(tzinfo=None)
    session.add(row)
    _snapshot_media.remember_claim(row,raw)
    return {"header":header,"claim_token":raw}

def _read_exact_asset(row,snap,descriptor,asset_root):
    from .routers.livestream_media import safe_client_dir
    name=descriptor["name"]
    with _phase("asset_read"):
        if name=="index.m3u8":
            raw=snap["playlist"].encode("ascii")
        elif name in {"hls.js","frame.mjs","proof.mjs"}:
            raw=read_regular(asset_root,name,2*1024*1024)
        elif "snapshot_memory" in row.payload:
            require(row.payload["snapshot_memory"] is True,"Invalid immutable snapshot marker")
            raw=_snapshot_media.read(row.id,row.payload["generation_id"],snap,name)
        else:
            raw=read_regular(Path(safe_client_dir(str(row.client_id))),snap["media"][name],MAX_ITEM)
    with _phase("asset_digest"):
        require(asset(name,raw)==descriptor,"Browser qualification media rotated or changed")
    return raw


def _check_transfer_deadline(row,now,started):
    # A fresh execution observation cannot extend the pre-existing claim/job.
    with _phase("active_claim"):
        finished=utc(now)+timedelta(seconds=time.monotonic()-started)
        require(finished<min(utc(row.lease_expires_at),_deadline(row)),
                "Browser qualification claim unavailable")
    # A successfully validated asset request proves receipt of the offer.
    # Never re-offer a claim after its consumer has started reading.
    _snapshot_media.forget_claim(row.id)


def read_asset(session,row,credential,claim_token,name,now,*,asset_root=ASSET_ROOT):
    started=time.monotonic()
    managed.lock_system_client(session,credential.client_id)
    session.refresh(row)
    _validate_running(session,row,credential,claim_token,now)
    with _phase("asset_descriptor"):
        snap=row.payload["snapshot"]
        descriptor=next((x for x in snap["assets"] if x["name"]==name),None)
        require(descriptor is not None,"Unlisted browser qualification asset")
    raw=_read_exact_asset(row,snap,descriptor,asset_root)
    _check_transfer_deadline(row,now,started)
    return raw


def read_bundle(session,row,credential,claim_token,now,*,asset_root=ASSET_ROOT):
    """One transaction for the complete ordered, hash-bound snapshot.

    No repeated installation/pool checkout per asset, no new media retention,
    no authority after the original lease. The caller releases its Session
    before returning bytes over HTTP.
    """
    started=time.monotonic()
    managed.lock_system_client(session,credential.client_id)
    session.refresh(row)
    _validate_running(session,row,credential,claim_token,now)
    with _phase("asset_descriptor"):
        snap=row.payload["snapshot"]
        descriptors=snap["assets"]
        require(isinstance(descriptors,list) and 7<=len(descriptors)<=9
                and all(isinstance(item,dict) and set(item)=={"name","size","sha256"}
                        and isinstance(item["name"],str) and type(item["size"]) is int
                        and 0<item["size"]<=MAX_ITEM
                        and isinstance(item["sha256"],str)
                        and re.fullmatch(r"[a-f0-9]{64}",item["sha256"])
                        for item in descriptors),"Invalid bundle descriptors")
        names=[item["name"] for item in descriptors]
        fixed={"hls.js","frame.mjs","proof.mjs","index.m3u8"}
        segments=[name for name in names if re.fullmatch(r"segment-[0-9]{9}\.(?:ts|m4s)",name)]
        require(len(set(names))==len(names) and fixed<=set(names)
                and 3<=len(segments)<=4
                and len({name.rsplit(".",1)[1] for name in segments})==1
                and ("init.mp4" in names)==segments[0].endswith(".m4s")
                and set(names)==fixed|set(segments)|({"init.mp4"} if "init.mp4" in names else set())
                and [int(name[8:17]) for name in segments]==list(range(int(segments[0][8:17]),
                    int(segments[0][8:17])+len(segments)))
                and sum(item["size"] for item in descriptors)<=MAX_TOTAL,
                "Invalid exact bundle bounds")
    data=b"".join(_read_exact_asset(row,snap,item,asset_root) for item in descriptors)
    _check_transfer_deadline(row,now,started)
    return data


class CompletionAcknowledgment:
    """One transient digest-only ticket; never a source of qualification.

    An acknowledgment is possible ONLY for the exact independently validated
    durable VERIFIED row. A rolled-back or failed job cannot be acknowledged.
    No extra durable rows, token, proof bytes or deadline extension.
    """
    def __init__(self):
        self._lock=threading.Lock()
        self._entry=None

    def remember(self,row,claim_digest,expires):
        ticket=(row.id,claim_digest,expires,row.completed_at,
                digest(json.dumps(row.payload["binding"],sort_keys=True).encode("ascii")),
                digest(json.dumps(row.result,sort_keys=True).encode("ascii")))
        with self._lock:
            self._entry=ticket

    def matches(self,row,claim_token,proof,now):
        with self._lock:
            ticket=self._entry
            if ticket is not None and utc(now)>=ticket[2]:
                self._entry=None
                ticket=None
        return (ticket is not None and row.state==VERIFIED and row.command_type==COMMAND
                and row.claim_token_digest is None and row.lease_expires_at is None and row.id==ticket[0]
                and isinstance(claim_token,str)
                and secrets.compare_digest(ticket[1],digest(claim_token.encode("ascii")))
                and utc(now)<_deadline(row)
                and row.completed_at==ticket[3]
                and digest(json.dumps(row.payload["binding"],sort_keys=True).encode("ascii"))==ticket[4]
                and proof==row.result
                and digest(json.dumps(proof,sort_keys=True).encode("ascii"))==ticket[5])


_completion_ack=CompletionAcknowledgment()


def finish(session,row,credential,claim_token,now,*,result=None):
    started=time.monotonic()
    managed.lock_system_client(session,credential.client_id)
    session.refresh(row)
    # A retry cannot create a second proof or re-open an ended viewer.
    # It acknowledges only the exact committed result, current credential
    # and original claim digest within the unchanged original lease.
    if row.state==VERIFIED and result is not None:
        with _phase("active_credential"):
            _credential(row.payload["binding"],credential)
        with _phase("result_validation"):
            proof=validate_result(row,result)
        with _phase("active_claim"):
            finished=utc(now)+timedelta(seconds=time.monotonic()-started)
            require(_completion_ack.matches(row,claim_token,proof,finished),
                    "Browser qualification acknowledgment unavailable")
        return
    # A failed job may still close after source geometry changed; success may not.
    _validate_running(session,row,credential,claim_token,now,verify_geometry=result is not None)
    if result is None:
        with _phase("result_cleanup"):
            close(session,row,now)
        return
    with _phase("quiescence"):
        managed.require_quiescent_release_authority(session,now=now)
    with _phase("visual_journal"):
        verify_visual_binding(session,row,now=now,completed_at=now,execution=True)
    with _phase("result_validation"):
        proof=validate_result(row,result)
    # Preserve the original claim/job deadline through all revalidation.
    with _phase("active_claim"):
        finished=utc(now)+timedelta(seconds=time.monotonic()-started)
        require(finished<min(utc(row.lease_expires_at),_deadline(row)),
                "Browser qualification claim unavailable")
    with _phase("result_cleanup"):
        claim_digest=row.claim_token_digest
        expires=min(utc(row.lease_expires_at),_deadline(row))
        close(session,row,now,success=True,result=proof)
        # Safe before commit: matches additionally requires the exact durable
        # VERIFIED state and result, so rollback cannot manufacture an ack.
        if row.state==VERIFIED:
            _completion_ack.remember(row,claim_digest,expires)


def observe(session,client_id,*,runtime_commit,now,execution=False,observation=None):
    options = {**({"execution": True} if execution else {}),
               **({"observation": observation} if observation is not None else {})}
    bound=context(session,client_id,runtime_commit=runtime_commit,now=now,**options)
    if bound is None:
        return None
    rows=_jobs(session,bound)
    if not rows or rows[0].state!=VERIFIED:
        return None
    row=rows[0]
    require(not any(old.state==VERIFIED for old in rows[1:])
        and row.attempts==1 and row.completed_at is not None
        and utc(row.created_at)<=utc(row.completed_at)<=min(_deadline(row),utc(now))
        and row.claim_token_digest is None and row.lease_expires_at is None,
        "Browser qualification journal differs")
    viewer=_viewer(session,row)
    require(viewer.ended_at==row.completed_at and viewer.end_reason=="qualification_complete",
            "Machine viewer cleanup missing")
    stored=row.result
    require(isinstance(stored,dict) and set(stored)=={"asset_sha256","generation_id","metrics"},
            "Missing server-normalized actual browser proof")
    normalized=validate_result(row,{"job_id":row.id,"nonce":row.payload["nonce"],**stored})
    require(normalized==stored,"Browser qualification result differs")
    sid,restored_after=verify_visual_binding(session,row,now=now,completed_at=row.completed_at,**options)
    from . import clientflow_visual_shout_qualification as visual
    if not visual.surface_after(session,client_id,now=now,after=restored_after,
            **options, **({"runtime_commit": runtime_commit} if observation is not None else {})):
        return None
    return {"job_id":row.id,"deployment_id":bound["deployment_id"],"boot_id":bound["boot_id"],
        "runtime_commit":runtime_commit,"generation_id":stored["generation_id"],
        "actual_browser_frames_verified":True,"native_proportions_verified":True,
        "nonuniform_browser_frames_verified":True,"expected_content_verified":True,
        "visual_challenge_session_id":sid,"configured_browser_surface_observed_after_marker":True,
        "decoded_geometry":stored["metrics"],"operator_ui_verified":False,
        "live_visibility_and_concurrent_rd_verified":False}


def tick(session,*,runtime_commit,now):
    _snapshot_media.prune()
    from . import livestream_v2 as ls
    from .clientflow_machine_install import current_install_policy
    from .clientflow_fleet_successor_planning import MAX_REVIEW_CLIENTS
    primary=current_install_policy()
    approved=set(session.exec(select(Client.id).where(Client.status=="approved",Client.deleted_at.is_(None))
        .limit(MAX_REVIEW_CLIENTS+1)).all())
    require(len(approved)<=MAX_REVIEW_CLIENTS,"Browser qualification fleet bound exceeded")
    selected=(qualification_clients(session,primary,approved)
              if primary.target["target_release_sequence"]>=FIRST_SCOPED_SEQUENCE else set())
    active=session.exec(select(LivestreamV2Command).where(LivestreamV2Command.command_type==COMMAND,
        LivestreamV2Command.state.in_(ACTIVE)).limit(2)).all()
    require(len(active)<=1,"Multiple active browser qualification jobs")
    if active:
        row=active[0]
        managed.lock_system_client(session,row.client_id)
        session.refresh(row)
        if row.state not in ACTIVE:
            return
        # Cleanup is still available if the release/boot/credential changed.
        if row.client_id not in selected:
            close(session,row,now,reason="scope_removed")
            return
        if utc(now)>=_deadline(row):
            close(session,row,now,reason="job_deadline")
            return
        if row.state==RUNNING and (row.lease_expires_at is None or utc(now)>=utc(row.lease_expires_at)):
            close(session,row,now,reason="claim_expired")
            return
        if row.state==READY and not _snapshot_available(row):
            close(session,row,now,reason="snapshot_retired")
            return
        try:
            with _phase("active_binding"):
                bound=context(session,row.client_id,runtime_commit=runtime_commit,now=now,execution=True)
                require(bound==row.payload["binding"],"Browser job scope changed")
            with _phase("active_generation"):
                generation=ls.current_generation(session,row.client_id)
                require(generation is not None and generation.id==row.payload["generation_id"]
                        and generation.state in {"starting","running"}
                        and not ls.explicit_stop_latched(session,row.client_id),"Browser job generation changed")
                if row.state in {READY,RUNNING}:
                    require(generation.state=="running","Browser qualification generation stopped running")
            if row.state in {READY,RUNNING}:
                with _phase("active_geometry"):
                    _require_job_geometry(session,row,generation,now)
        except DENIED as exc:
            close(session,row,now,reason=pending_phase(exc))
            return
        viewer=_viewer(session,row)
        if viewer.ended_at is not None:
            close(session,row,now,reason="viewer_ended")
            return
        viewer.last_seen_at=utc(now).replace(tzinfo=None)
        session.add(viewer)
        # The authenticated graphical coordinator stages the snapshot only
        # after an exact nonce-bound Shout receipt. No arbitrary playback job.
        if ls.active_viewer_count(session,row.client_id)!=1:
            close(session,row,now,reason="viewer_not_exclusive")
            return False
        # Signal only a still-unbound WAITING job. The caller publishes this
        # wake-up after commit; the visual lane repeats its own admission.
        return row.state == WAITING and "visual" not in row.payload
    if len(selected)!=1:
        return
    cid=next(iter(selected))
    managed.lock_system_client(session,cid)
    bound=context(session,cid,runtime_commit=runtime_commit,now=now,execution=True)
    if bound is None:
        return
    with _phase("quiescence"):
        managed.require_quiescent_release_authority(session,now=now)
    with _phase("job_history"):
        rows=_jobs(session,bound)
    if (len(rows)>=MAX_ATTEMPTS or any(row.state==VERIFIED for row in rows)
            or rows and (rows[0].completed_at is None
                or utc(now)<utc(rows[0].completed_at)+timedelta(seconds=COOLDOWN_SECONDS))):
        return
    # An explicit human stop is never overridden. Never add a machine viewer
    # to an already active operator session. Ordinary start/stop remains intact.
    if ls.explicit_stop_latched(session,cid) or ls.active_viewer_count(session,cid)>0:
        return
    generation=ls.current_generation(session,cid)
    if generation is not None and generation.state not in {"starting","running"}:
        return
    # The marker lane has its own cooldown and a shared RD session inventory.
    # Do not consume a finite HLS attempt until that lane can admit a marker.
    from . import clientflow_visual_shout_qualification as visual
    with _phase("visual_admission"):
        if not visual.livestream_ready(session, bound, now=now):
            return
    with _phase("locked_browser_assets"):
        browser_assets()  # missing assets must not start any capture
    if generation is None:
        with _phase("generation_start"):
            generation,_=ls.request_start(session,cid,source=SOURCE)
    identity=str(uuid.uuid4())
    stamp=utc(now).replace(tzinfo=None)
    row=LivestreamV2Command(id=identity,client_id=cid,command_type=COMMAND,
        payload={"binding":bound,"generation_id":generation.id,"nonce":secrets.token_hex(32)},
        state=WAITING,attempts=0,available_at=stamp,created_at=stamp,updated_at=stamp)
    viewer=LivestreamV2Viewer(client_id=cid,viewer_id=identity,principal_key="machine-qualification:"+identity,
        source=SOURCE,created_at=stamp,last_seen_at=stamp)
    session.add(row)
    session.add(viewer)
    return True
