"""Short-lived, exact-epoch machine browser key establishment.

The canonical GitHub workflow proves possession of an ephemeral Ed25519 key.
No human user, session cookie, JWT, release grant or PASS is minted. The
one-use challenge is in memory and invalidated on process restart. Both
sides of the exchange resolve the actual reviewed physical installation.
"""
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
import hashlib
import json
import logging
import os
import re
import secrets
import threading
import time

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

DOMAIN = b"clientflow/machine-browser-key/v1\x00"
DIGEST = re.compile(r"[a-f0-9]{64}")
SIGNATURE = re.compile(r"[a-f0-9]{128}")
COMMIT = re.compile(r"[a-f0-9]{40}")
RUN_ID = re.compile(r"[1-9][0-9]{0,18}")
TTL_SECONDS = 60
READ_TTL_SECONDS = 180
MAX_READS = 2
JOURNAL_LOCK_ATTEMPTS = 2
READ_DOMAIN = b"clientflow/machine-browser-read/v1\x00"
_lock = threading.Lock()
_pending = None
_verified = None


class Pending(RuntimeError):
    pass


class Busy(RuntimeError):
    pass


class Denied(ValueError):
    pass


def require(ok):
    if not ok:
        raise Denied("Invalid machine browser identity")


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False).encode("ascii")


def caller(claims, token):
    """Call only after verification of the dedicated OIDC audience/workflow."""
    require(isinstance(token, str) and 0 < len(token) <= 16384
            and isinstance(claims.get("sha"), str) and COMMIT.fullmatch(claims["sha"])
            and isinstance(claims.get("run_id"), str) and RUN_ID.fullmatch(claims["run_id"])
            and type(claims.get("exp")) is int and int(time.time()) < claims["exp"])
    return {"runtime_commit": claims["sha"], "run_id": claims["run_id"],
            "token_sha256": hashlib.sha256(token.encode("ascii")).hexdigest(),
            "expires_at": claims["exp"]}


class _ClientLockConflict(Pending):
    """The pre-write lock hit SQLSTATE 40001, never an uncertain receipt write."""


class _JournalScopeMismatch(Denied):
    """The authenticated client's lock is not the selected exercise scope."""


def _lock_journal_client(session, client_id, lock):
    from sqlalchemy.exc import DBAPIError
    try:
        lock(session, client_id)
    except DBAPIError as exc:
        # Only PostgreSQL serialization failure at this exact pre-write
        # operation is retryable. Disconnects, lock/statement timeouts and
        # errors during journal flush/commit are deliberately excluded.
        if (not exc.connection_invalidated
                and (getattr(exc.orig, "sqlstate", None) or getattr(exc.orig, "pgcode", None)) == "40001"):
            raise _ClientLockConflict("Journal client lock changed") from exc
        raise


@contextmanager
def live_scope(commit, *, journal=False, journal_client_id=None, journal_expires_at=None):
    """Yield exactly one full scope; retry a rolled-back pre-write lock once.

    The client is from the already authenticated Status actor or the
    verified internal OIDC lease, not an authority from a request body.
    Reconcile it with the independently selected exercise in every attempt.
    """
    if journal:
        require(type(journal_client_id) is int and 0 < journal_client_id <= 2147483647)
        require(journal_expires_at is None or type(journal_expires_at) is int)
    else:
        require(journal_client_id is None and journal_expires_at is None)
    for attempt in range(JOURNAL_LOCK_ATTEMPTS if journal else 1):
        if journal_expires_at is not None and int(time.time()) >= journal_expires_at:
            raise Pending("Qualification lease expired")
        with ExitStack() as stack:
            # Entering a failed context unwinds its Session/transaction/
            # connection before returning here. No retry may occur after
            # this scope has been handed off, including on commit failure.
            try:
                resolved = stack.enter_context(_live_scope_once(
                    commit, journal=journal, journal_client_id=journal_client_id))
            except _ClientLockConflict:
                if not journal or attempt + 1 >= JOURNAL_LOCK_ATTEMPTS:
                    logging.getLogger("uvicorn.error").info("machine_browser_scope_pending phase=client_lock_serialization")
                    raise Pending("Journal lock unavailable") from None
                logging.getLogger("uvicorn.error").info("machine_browser_journal_lock_retry phase=client_lock_serialization")
                continue
            yield resolved
            return


@contextmanager
def _live_scope_once(commit, *, journal=False, journal_client_id=None):
    """Resolve actual exercise; only receipt finalization may write its journal."""
    from sqlalchemy import text
    from sqlmodel import Session, select
    from .db import engine, IS_PRODUCTION
    from . import clientflow_machine_install as machine, clientflow_managed_rollout as managed
    from . import clientflow_machine_recovery_exercise as exercise
    from . import clientflow_qualification_evidence_snapshot as snapshot
    from . import clientflow_native_rdp_qualification as rd
    from . import clientflow_livestream_browser_qualification as ls
    from .clientflow_operator_browser_checkpoint import epoch_digest
    from .clientflow_qualification_installation import ExecutionObservation
    from .clientflow_fleet_successor_planning import MAX_REVIEW_CLIENTS

    if (not IS_PRODUCTION or os.environ.get("RENDER_GIT_COMMIT") != commit
            or os.environ.get("DATABASE_URL") != machine.DB_URL or engine.dialect.name != "postgresql"):
        logging.getLogger("uvicorn.error").info("machine_browser_scope_pending phase=runtime")
        raise Pending("Exact runtime unavailable")
    observed = snapshot.read(commit)
    if (observed is None or observed.get("observed_client_count") != 1
            or observed.get("qualification_scope", {}).get("mode") != "reviewed_release_exercise"):
        logging.getLogger("uvicorn.error").info("machine_browser_scope_pending phase=observer_snapshot")
        raise Pending("Exact qualification observation unavailable")
    phase="transaction"
    try:
        with engine.connect() as conn, conn.begin():
            conn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ " +
                              ("READ WRITE" if journal else "READ ONLY")))
            conn.execute(text("SET LOCAL statement_timeout = '10s'"))
            conn.execute(text("SET LOCAL lock_timeout = '2s'"))
            if conn.execute(text("SHOW transaction_read_only")).scalar_one() != ("off" if journal else "on"):
                raise Pending("Exact transaction mode unavailable")
            with Session(bind=conn, autoflush=False) as session:
                # The exact authenticated client is locked before ANY fleet
                # or exercise SELECT establishes the repeatable-read snapshot.
                # A conflict at this first row lock still needs a fresh
                # transaction, never a weakened isolation level.
                if journal:
                    phase="client_lock"
                    _lock_journal_client(session, journal_client_id, managed.lock_system_client)
                phase="exercise_scope"
                policy = machine.current_install_policy()
                approved = set(session.exec(select(managed.Client.id).where(
                    managed.Client.status == "approved", managed.Client.deleted_at.is_(None)
                ).order_by(managed.Client.id).limit(MAX_REVIEW_CLIENTS + 1)).all())
                if (len(approved) > MAX_REVIEW_CLIENTS or policy.enabled is not False
                        or policy.target["target_release_sequence"] < exercise.FIRST_SCOPED_SEQUENCE):
                    raise Pending("Closed reviewed exercise unavailable")
                selected = exercise.qualification_clients(session, policy, approved)
                if len(selected) != 1:
                    raise Pending("Unique reviewed exercise unavailable")
                cid = next(iter(selected))
                if journal and cid != journal_client_id:
                    raise _JournalScopeMismatch("Authenticated client is not the reviewed exercise")
                # The repeatable-read snapshot is pinned by the client lock
                # for writers or the fleet SELECT for readers. Sample time
                # after those reads; do not extend any receipt deadline.
                now = datetime.now(timezone.utc)
                with ExecutionObservation(session,cid,commit,now) as observation:
                    phase="installation"
                    epoch, exact_policy = observation.installation(session,cid,runtime_commit=commit,
                                                                     now=now,execution=True)
                    if (exact_policy.target != policy.target
                            or exact_policy.target["target_release_id"] != observed["release_id"]
                            or exact_policy.target["source_commit"] != observed["source_commit"]):
                        raise Pending("Current release differs")
                    phase="quiescence"
                    managed.require_quiescent_release_authority(session, now=now)
                    phase="rd_identity"
                    rd_bound = rd.context(session,cid,runtime_commit=commit,now=now,
                                          execution=True,observation=observation)
                    phase="livestream_identity"
                    ls_bound = ls.context(session,cid,runtime_commit=commit,now=now,
                                          execution=True,observation=observation)
                    phase="graphical_binding"
                    if rd_bound is None or ls_bound is None or rd_bound["deployment_id"] != epoch.id:
                        raise Pending("Current graphical identity unavailable")
                    identity = epoch_digest(rd_bound, ls_bound, exact_policy.revision)
                scope = {"runtime_commit": commit, "release_id": exact_policy.target["target_release_id"],
                         "source_commit": exact_policy.target["source_commit"], "client_id": cid,
                         "epoch": identity}
                phase="scoped_operation"
                yield session, exact_policy, epoch, rd_bound, scope, now
    except (_ClientLockConflict, _JournalScopeMismatch):
        # Only the pre-write client lock may be retried by live_scope.
        raise
    except (ValueError, RuntimeError, OSError, TypeError, KeyError, AttributeError) as exc:
        # Fixed stage only: no IDs, credentials, exception text or projections.
        logging.getLogger("uvicorn.error").info("machine_browser_scope_pending phase=%s",phase)
        raise Pending("Live exercise unavailable") from exc


def current_scope(commit):
    with live_scope(commit) as (_, _, _, _, scope, _):
        return scope


def _live(caller_identity):
    require(type(caller_identity["expires_at"]) is int and int(time.time()) < caller_identity["expires_at"])
    return current_scope(caller_identity["runtime_commit"])


def begin_observer_refresh():
    """Atomically exclude a new signed read while invalidating a snapshot.

    issue, verify, both reads and finalize use this exact lock. Never hold it
    during the observer subprocess. An expired challenge or lease cannot
    postpone work. An abandoned client has only its original lifetime.
    """
    from . import clientflow_qualification_evidence_snapshot as snapshot
    if not _lock.acquire(blocking=False):
        return False
    try:
        now = int(time.time())
        if ((_pending is not None and _pending["document"]["expires_at"] > now)
                or (_verified is not None and _verified["lease"]["expires_at"] > now)):
            return False
        # A concurrent issue after unlocking will find no snapshot and
        # cannot establish a scope until a complete new report is published.
        snapshot.clear()
        return True
    finally:
        _lock.release()


def issue(caller_identity, public_key):
    global _pending, _verified
    require(isinstance(public_key, str) and DIGEST.fullmatch(public_key))
    Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_key))
    if not _lock.acquire(blocking=False):
        raise Busy("Challenge occupied")
    try:
        now = int(time.time())
        if _pending is not None and _pending["document"]["expires_at"] > now:
            raise Busy("Challenge occupied")
        if _verified is not None and _verified["lease"]["expires_at"] > now:
            raise Busy("Verified read lease occupied")
        _verified = None
        _pending = None
        scope = _live(caller_identity)
        now = int(time.time())
        expiry = min(now + TTL_SECONDS, caller_identity["expires_at"])
        if expiry - now < 10:
            raise Pending("OIDC lifetime too short")
        document = {"schema_version": 1, "nonce": secrets.token_hex(32),
                    "public_key": public_key, "run_id": caller_identity["run_id"],
                    "expires_at": expiry, "scope": scope}
        # Never retain the bearer token, only the digest of this exact token.
        _pending = {"caller": dict(caller_identity), "document": document}
        return json.loads(canonical(document))
    finally:
        _lock.release()


def verify(caller_identity, nonce, signature):
    global _pending, _verified
    require(isinstance(nonce, str) and DIGEST.fullmatch(nonce)
            and isinstance(signature, str) and SIGNATURE.fullmatch(signature))
    if not _lock.acquire(blocking=False):
        raise Busy("Challenge occupied")
    try:
        record = _pending
        require(record is not None and record["caller"] == caller_identity
                and record["document"]["nonce"] == nonce)
        # Consume this exact challenge once, including a failed proof. Other
        # callers cannot consume a challenge that does not belong to them.
        _pending = None
        document = record["document"]
        require(int(time.time()) < document["expires_at"])
        try:
            Ed25519PublicKey.from_public_bytes(bytes.fromhex(document["public_key"])).verify(
                bytes.fromhex(signature), DOMAIN + canonical(document))
        except InvalidSignature:
            raise Denied("Invalid key possession proof") from None
        if _live(caller_identity) != document["scope"]:
            raise Pending("Qualification epoch changed")
        require(int(time.time()) < document["expires_at"])
        now = int(time.time())
        expiry = min(now + READ_TTL_SECONDS, caller_identity["expires_at"])
        if expiry - now < 30:
            raise Pending("OIDC lifetime too short for browser reads")
        lease = {"id": secrets.token_hex(32), "expires_at": expiry, "max_reads": MAX_READS}
        _verified = {"lease": lease, "scope": document["scope"],
                     "public_key": document["public_key"], "next_sequence": 1,
                     "caller": dict(caller_identity), "reads": []}
        return {"schema_version": 1, "scope": document["scope"], "lease": dict(lease),
                "key_possession_verified": True, "human_session_created": False, "browser_qualification": False,
                "deployment_authorized": False, "promotion_authorized": False}
    finally:
        _lock.release()


def read_projection(commit, lease_id, sequence, signature):
    """Only two exact signed reads, no user credential or generic API access.

    Consume the sequence before reading; recheck the complete installation
    and boot inside the SAME transaction as the real application projections.
    A denied/stale read never establishes a browser or physical PASS.
    """
    global _verified
    require(isinstance(lease_id, str) and DIGEST.fullmatch(lease_id)
            and type(sequence) is int and 1 <= sequence <= MAX_READS
            and isinstance(signature, str) and SIGNATURE.fullmatch(signature))
    if not _lock.acquire(blocking=False):
        raise Busy("Read lease occupied")
    phase="signed_read_admission"
    consumed=False
    try:
        record = _verified
        require(record is not None and record["lease"]["id"] == lease_id
                and record["scope"]["runtime_commit"] == commit
                and int(time.time()) < record["lease"]["expires_at"]
                and record["next_sequence"] == sequence)
        signed = {"lease": record["lease"], "scope": record["scope"],
                  "operation": "read_administration", "sequence": sequence}
        try:
            Ed25519PublicKey.from_public_bytes(bytes.fromhex(record["public_key"])).verify(
                bytes.fromhex(signature), READ_DOMAIN + canonical(signed))
        except InvalidSignature:
            raise Denied("Invalid read proof") from None
        record["next_sequence"] += 1
        # A failed or uncertain live read invalidates all remaining reads.
        _verified = None
        consumed=True
        phase="current_live_scope"
        from .clientflow_machine_browser_projection import observe
        with live_scope(commit) as (session, policy, epoch, bound, scope, now):
            if scope != record["scope"]:
                raise Pending("Qualification epoch changed")
            phase="application_projection"
            result = observe(session, policy, epoch, bound, scope, now=now)
        phase="response_binding"
        require(int(time.time()) < record["lease"]["expires_at"])
        response = {"schema_version": 4, "scope": scope, "sequence": sequence,
                    "sampled_at": now.isoformat(), "projection": result,
                    "browser_qualification": False, "deployment_authorized": False,
                    "promotion_authorized": False}
        # Hash the exact JSONResponse bytes, not a separately reconstructed
        # JavaScript object. The runner obtains these bytes from Chromium CDP.
        from fastapi.responses import JSONResponse
        from . import clientflow_machine_browser_read_receipt as receipt
        entry = receipt.read_metadata(response,
            hashlib.sha256(JSONResponse(response).body).hexdigest())
        if sequence == 2:
            phase="automatic_refresh_advance"
            if not receipt.advances_read(record["reads"][0],entry):
                raise Pending("Fresh automatic status observation unavailable")
            phase="stable_release_history"
            if (record["reads"][0]["history_sha256"]!=entry["history_sha256"]
                    or record["reads"][0]["release_surface_sha256"]!=entry["release_surface_sha256"]):
                raise Pending("Stable release surface changed")
        record["reads"].append(entry)
        _verified = record
        return response
    except (ValueError,RuntimeError,OSError,TypeError,KeyError,AttributeError):
        if consumed:
            logging.getLogger("uvicorn.error").info("machine_browser_read_pending phase=%s sequence=%d",phase,sequence)
        raise
    finally:
        _lock.release()


def finalize(caller_identity, report, signature):
    """Consume the exact completed lease, recheck scope, persist partial evidence.

    Only the original verified canonical workflow and its ephemeral key may
    finalize. The receipt is explicitly not a human or physical gate.
    """
    global _verified
    from . import clientflow_machine_browser_read_receipt as receipt

    if not _lock.acquire(blocking=False):
        raise Busy("Read lease occupied")
    try:
        record = _verified
        require(record is not None and record["caller"] == caller_identity
                and record["next_sequence"] == MAX_READS + 1
                and len(record["reads"]) == MAX_READS
                and int(time.time()) < record["lease"]["expires_at"])
        require(report.get("schema_version") == 4)
        receipt.validate_report(report, signature, record["public_key"])
        require(report["scope"] == record["scope"]
                and report["run_id"] == caller_identity["run_id"]
                and report["lease_sha256"] == hashlib.sha256(record["lease"]["id"].encode("ascii")).hexdigest()
                and report["response_sha256"] == [read["sha256"] for read in record["reads"]])
        # Consume before persistence. Ambiguous writes cannot be repeated.
        _verified = None
        with live_scope(caller_identity["runtime_commit"], journal=True,
                        journal_client_id=record["scope"]["client_id"],
                        journal_expires_at=record["lease"]["expires_at"]) as (session, policy, epoch, _, scope, now):
            if scope != record["scope"] or int(time.time()) >= record["lease"]["expires_at"]:
                raise Pending("Qualification epoch or lease changed")
            from .clientflow_machine_browser_projection import observe_release_surface
            surface = observe_release_surface(session, policy, epoch, scope, now=now)
            require(surface["history_sha256"] == report["machine_history_sha256"]
                    and surface["surface_sha256"] == report["release_surface_sha256"])
            result = receipt.record(session, scope, report, signature, record["public_key"],
                                    record["reads"], now=now)
            require(result.get("isolated_automatic_refresh_verified") is True
                    and result.get("machine_order_history_rendered_verified") is True
                    and result.get("machine_release_surface_rendered_verified") is True)
        # The journal transaction has exited successfully; request only a
        # new independent observation, not an upgrade of receipt authority.
        from .clientflow_qualification_evidence_snapshot import request_refresh
        request_refresh()
        return {"schema_version": 4, "isolated_browser_read_receipt_verified": True,
                "isolated_automatic_refresh_verified": True, "machine_order_history_rendered_verified": True,
                "machine_release_surface_rendered_verified": True,
                "browser_qualification": False, "physical_qualification": False,
                "deployment_authorized": False, "promotion_authorized": False}
    finally:
        _lock.release()
