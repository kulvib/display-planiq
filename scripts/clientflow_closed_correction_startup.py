"""Closed correction startup: root file locks plus display_app peer transaction.

Source-reviewed activation is restricted to the exact closed correction.
No environment flag or API can activate it. The predecessor can restore
only its exact interrupted intent.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import os
from pathlib import Path
import pwd
import subprocess
import sys
import tempfile

from service1.clientflow_closed_correction_planning import classify_binding
from service1.clientflow_closed_correction_transaction import (
    ClosedCorrectionRotation, _control_row, apply_peer_verified_control_revision,
    expected_forward_receipt, filesystem_plan,
)
from service1.clientflow_managed_release_registry import load_registry, require_closed_managed_binding
from service1.clientflow_rotation_journal import (
    JournalDenied, completion_present, intent_document, present, read_exact,
)
from service1.clientflow_rotation_planning import fingerprint
from service1.clientflow_rotation_transaction import verify_inherited_mount

CORRECTION_EXECUTION_ENABLED = True
OLD = "541392831becfc15c55d4d68abdb9c8872a1ad8b5ae835dd443c8e7232985f72"
NEW = "08feda652ea665a5ab50cbe4b4709e3aba674b57210e63aaca2434ecf7be2b2b"
PROOF_ENV = "DISPLAY_RUNTIME_CLOSED_CORRECTION_PROOF"
COMPLETE = "DISPLAY_CLOSED_CORRECTION=COMPLETE"
RESTORED = "DISPLAY_CLOSED_CORRECTION=RESTORED"
MODES = ("correction", "correction-restore")
PRIOR_ARCHIVE_SHA = "c37e0fb1750c5867cb93da8f834ef368788b4d50273da8d55c8a775f721d7307"


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def reviewed_scope():
    from scripts import clientflow_rotation_startup as startup
    from scripts.review_clientflow_1257_correction import compile_review
    from service1.clientflow_rollback_archive_reference import _load_reference
    previous = startup.read_pinned_next_review()
    require(isinstance(previous, dict) and fingerprint(previous["new_registry"]) == OLD,
            "Original reviewed registry differs")
    old = previous["new_registry"]
    reference = _load_reference(old, startup.ROOT /
        "backend/service1/clientflow_1256_rollback_archive_reference.stage.json", PRIOR_ARCHIVE_SHA)
    from service1.clientflow_managed_release_registry import closed_managed_catalog
    review = compile_review(registry=old, archive_reference=reference,
        catalog=closed_managed_catalog(old, old["active"]["source_release_id"]))
    require(review["old_registry_fingerprint"] == OLD and review["draft_registry_fingerprint"] == NEW,
            "Closed correction scope changed")
    return old, review, filesystem_plan(old, review)


def pending_is_correction(fd, plan):
    if not present(fd):
        return False
    try:
        read_exact(fd, intent_document(plan, plan["rotation_snapshots"]))
    except JournalDenied:
        return False
    return True


def durable_resume_state(fd, review, plan):
    """Recognize only the exact root-owned journal or forward receipt.

    Staging alone is not evidence of previous admission. The journal was
    published after the locked fresh inventory gate; a forward receipt
    additionally proves completion of that journal's filesystem operation.
    """
    pending = present(fd)
    completed = completion_present(fd, plan)
    if pending:
        read_exact(fd, intent_document(plan, plan["rotation_snapshots"]))
    if completed:
        from scripts import clientflow_rotation_startup as startup
        startup.verify_completion_receipt(fd, plan, review["current_control"], NEW)
    return "pending" if pending else "completed" if completed else "new"


def entry_mode(mount, fd, *, artifact_owner):
    """Return None for unchanged legacy startup; recognize only exact correction."""
    from scripts import clientflow_rotation_startup as startup
    binding = fingerprint(load_registry())
    if binding not in (OLD, NEW):
        return None
    _, review, plan = reviewed_scope()
    if binding == OLD and not present(fd):
        if not completion_present(fd, plan):
            return None
        # A restore receipt permits the old verified store. A forward receipt
        # must never be treated as an old-registry startup clearance.
        startup.verify_completed_store(fd, plan, review["current_control"], OLD,
                                       artifact_owner=artifact_owner)
        return None
    if binding == OLD and not pending_is_correction(fd, plan):
        return None  # original coordinator still fences its own journals
    if binding == NEW:
        require(CORRECTION_EXECUTION_ENABLED is True, "Closed correction activation not reviewed")
    verify_inherited_mount(mount, fd)
    version = mount / "postgres/data/PG_VERSION"
    require(version.is_file() and not version.is_symlink(),
            "Correction requires existing PostgreSQL cluster")
    previous, previous_plan, _, _ = startup.reviewed_next_transition()
    require(previous_plan["proposed_registry_fingerprint"] == OLD,
            "Correction predecessor review differs")
    startup.verify_completion_receipt(fd, previous_plan, previous["expected_control"], OLD)
    startup.verify_retirement_journals(fd, plan, None)
    if binding == NEW and present(fd):
        require(pending_is_correction(fd, plan), "Unrelated pending rotation")
    return "correction" if binding == NEW else "correction-restore"


def archive_subset(review, plan):
    ids = set(plan["before"]) | set(plan["after"])
    rows = [row for row in review["archive_reference_draft"]
            if row["snapshot"]["target_release_id"] in ids]
    require(len(rows) == len(ids), "Incomplete correction archive scope")
    return rows, {row["snapshot"]["target_release_id"]: row["snapshot"] for row in rows}


def verify_live_authority(conn, old, review, plan, *, restoring, completed, verified_archive, resuming=False):
    """Observe actual PostgreSQL under held relation locks, not historical fixture."""
    from sqlmodel import Session, select
    from service1 import clientflow_managed_rollout as managed
    from service1.clientflow_release_security_policy import read_release_security_policy
    from service1.clientflow_rotation_inventory import collect_authenticated_surveys, latest_survey_id
    from scripts.audit_clientflow_managed_retention import installed_observation, MAX_CLIENTS
    binding = fingerprint(load_registry())
    control = _control_row(conn)
    state = classify_binding(review, binding, control)["state"]
    require(type(restoring) is bool and type(completed) is bool
            and restoring == (binding == OLD)
            and type(resuming) is bool and not (restoring and (completed or resuming))
            and not (completed and resuming)
            and (restoring or CORRECTION_EXECUTION_ENABLED is True),
            "Invalid correction execution scope")
    expected = archive_subset(review, plan)[1]
    require(verified_archive == ({} if restoring or completed or resuming else expected),
            "Independent archive scope differs")
    managed.require_managed_interlocks()
    require(os.environ.get("CLIENTFLOW_QUALIFICATION_ENABLED", "0") == "0",
            "Historical qualification authority must remain closed")
    if state == "new_registry_closed":
        require(completed, "Rebound control requires durable receipt")
        require_closed_managed_binding(review["registry_draft"], managed.load_catalog(), control)
        return
    require_closed_managed_binding(old, managed.load_catalog(), control)
    security = read_release_security_policy()
    require(all(snap["target_release_sequence"] >= security["minimum_safe_release_sequence"]
                and rid not in security["revoked_release_ids"]
                for rid, snap in plan["rotation_snapshots"].items()
                if rid != plan["outgoing"]), "Correction conflicts with central security policy")
    with Session(bind=conn, autoflush=False) as session:
        now = datetime.now(timezone.utc)
        managed.require_quiescent_release_authority(session, now=now)
        clients = session.exec(select(managed.Client).order_by(managed.Client.id).limit(MAX_CLIENTS+1)).all()
        cid = review["engineering_client_id"]
        require([client.id for client in clients] == [cid], "Correction client scope changed")
        installed = installed_observation(session, clients[0], old, now=now)
        source = review["engineering_source"]
        require(installed["release_id"] == source["target_release_id"]
                and installed["evidence"] == "durable_installation",
                "Durable installed predecessor differs")
        if restoring or completed or resuming:
            # Resume the root-verified durable intent/receipt, not a new order.
            # Security, quiescence and durable installed identity still apply.
            return
        require(installed["online"] is True, "Fresh online installed predecessor required")
        database = {"database_snapshot_complete": True, "blockers": [],
            "clients": {cid: installed}, "required_artifacts": [control["stable_release_id"]],
            "stable_release_id": control["stable_release_id"], "control_revision": control["revision"],
            "retained_contract": old["retained_release_ids"]}
        survey_id = latest_survey_id(session, source_registry_fingerprint=OLD)
        survey = collect_authenticated_surveys(session, old, database, survey_id=survey_id,
            source_registry_fingerprint=OLD, now=now)
        require(survey["installed"] == {cid: source["target_release_id"]}
                and survey["installed_high_water"] == {cid: source["target_release_sequence"]},
                "Fresh authenticated correction inventory differs")


def serve_locked(conn, transaction, review, plan, *, restoring, completed, observe, read, write):
    """Strict one-transaction protocol; missing final commit means rollback."""
    receipt = None
    try:
        write({"ready": True})
        while True:
            command = read()
            if command is None:
                return
            if command == {"observe": True}:
                write(observe())
            elif isinstance(command, dict) and set(command) == {"rebind"}:
                require(not restoring and receipt is None
                        and observe()["registry_fingerprint"] == plan["proposed_registry_fingerprint"],
                        "Unexpected correction rebind")
                candidate = command["rebind"]
                require(candidate == expected_forward_receipt(review, plan), "Correction receipt differs")
                result = apply_peer_verified_control_revision(conn, review, plan, candidate,
                    now=datetime.now(timezone.utc))
                receipt = candidate
                write(result)
            elif isinstance(command, dict) and set(command) == {"commit"}:
                require(not restoring and receipt is not None
                        and command["commit"] == receipt["completion_receipt_sha256"]
                        and observe()["control"] == review["proposed_control"],
                        "Correction commit without exact receipt and new closed control")
                transaction.commit()
                write({"committed": True})
                return
            elif command == {"close": True}:
                require(receipt is None and (restoring or completed),
                        "Close cannot commit a pending correction")
                transaction.rollback()
                write({"closed": True})
                return
            else:
                raise RuntimeError("Unknown correction authority command")
    finally:
        if transaction.is_active:
            transaction.rollback()


def require_root_peer_parent():
    from scripts import clientflow_rotation_startup as startup
    parent = Path("/proc") / str(os.getppid())
    command = (parent / "cmdline").read_bytes().split(b"\0")
    require(parent.stat().st_uid == 0
            and os.fsencode(startup.ROOT / "scripts/clientflow_rotation_startup.py") in command
            and b"--execute" in command and b"9" in command,
            "Correction peer requires root startup parent")


def worker():
    from scripts import clientflow_rotation_startup as startup
    from scripts.clientflow_rotation_lock_review import lock_authority
    from service1.db import IS_PRODUCTION, engine
    require(os.geteuid() == pwd.getpwnam("display_app").pw_uid and IS_PRODUCTION
            and os.environ.get("DATABASE_URL") == startup.DB_URL,
            "Local correction peer authority required")
    require_root_peer_parent()
    old, review, plan = reviewed_scope()
    request = startup.read_message(sys.stdin.buffer)
    require(isinstance(request, dict) and set(request) == {
        "plan_sha256", "restoring", "completed", "resuming", "verified_archive"}
        and request["plan_sha256"] == fingerprint(plan), "Correction peer request differs")
    with engine.connect() as conn:
        transaction = conn.begin()
        try:
            lock_authority(conn)
            verify_live_authority(conn, old, review, plan, restoring=request["restoring"],
                completed=request["completed"], verified_archive=request["verified_archive"],
                resuming=request["resuming"])
            binding = fingerprint(load_registry())

            def observe():
                require(transaction.is_active and conn.in_transaction() and not conn.invalidated
                        and fingerprint(load_registry()) == binding, "Correction authority lock lost")
                control = _control_row(conn)
                classify_binding(review, binding, control)
                return {"registry_fingerprint": binding, "control": control}

            serve_locked(conn, transaction, review, plan, restoring=request["restoring"],
                completed=request["completed"], observe=observe,
                read=lambda: startup.read_message(sys.stdin.buffer, timeout=300),
                write=lambda value: startup.write_message(sys.stdout.buffer, value))
        finally:
            if transaction.is_active:
                transaction.rollback()


class Peer:
    def __init__(self, process):
        self.process = process
        self.finished = False

    def request(self, value):
        from scripts import clientflow_rotation_startup as startup
        require(not self.finished and self.process.poll() is None, "Correction worker disconnected")
        startup.write_message(self.process.stdin, value)
        return startup.read_message(self.process.stdout)

    def __call__(self):
        result = self.request({"observe": True})
        require(isinstance(result, dict) and set(result) == {"registry_fingerprint", "control"},
                "Invalid correction authority observation")
        return result

    def finish(self, value, expected):
        require(self.request(value) == expected, "Correction worker final acknowledgement missing")
        self.finished = True
        require(self.process.wait(timeout=45) == 0, "Correction worker failed")


@contextmanager
def peer_scope(command, request):
    process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, bufsize=0, close_fds=True)
    peer = Peer(process)
    try:
        require(peer.request(request) == {"ready": True}, "Correction worker not ready")
        yield peer
        require(peer.finished, "Correction peer transaction not closed")
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        process.stdin.close()
        process.stdout.close()


def execute(fd, *, mode):
    from scripts import clientflow_rotation_startup as startup
    require(startup.ROOT == Path("/opt/display") and os.geteuid() == 0
            and os.environ.get("DATABASE_URL") == startup.DB_URL, "Root correction startup required")
    startup.require_startup_parent(fd)
    owner = pwd.getpwnam("display_app").pw_uid
    require(mode in MODES and entry_mode(startup.MOUNT, fd, artifact_owner=owner) == mode,
            "Correction preflight changed")
    old, review, plan = reviewed_scope()
    restoring = mode == "correction-restore"
    resume_state = "new" if restoring else durable_resume_state(fd, review, plan)
    completed = resume_state == "completed"
    resuming = resume_state == "pending"
    with tempfile.TemporaryDirectory(prefix="clientflow-correction-archive-", dir="/tmp") as tmp:
        stage = Path(tmp)
        require(stage.stat().st_dev != startup.MOUNT.stat().st_dev, "Archive staging must be off mount")
        verified = {}
        if not restoring and not completed and not resuming:
            rows, expected = archive_subset(review, plan)
            verified = startup.verify_fresh_archives(
                {"new_registry": review["registry_draft"], "archive_evidence": {"verified": rows}}, stage)
            require(verified == expected, "Fresh correction archive bytes differ")
        request = {"plan_sha256": fingerprint(plan), "restoring": restoring,
                   "completed": completed, "resuming": resuming, "verified_archive": verified}
        command = ["gosu", "display_app", sys.executable, "-u",
                   str(startup.ROOT / "scripts/clientflow_rotation_startup.py"), "--closed-correction-worker"]
        with ClosedCorrectionRotation(startup.MOUNT, old, review, inherited_mount_fd=fd,
                artifact_owner=owner, authority_scope=lambda: peer_scope(command, request)) as rotation:
            peer = rotation.authority
            if restoring:
                rotation.restore_original()
                peer.finish({"close": True}, {"closed": True})
                print(RESTORED)
                return
            receipt = rotation.complete_files(stage / (plan["incoming"] + ".tar"))
            result = peer.request({"rebind": receipt})
            require(isinstance(result, dict) and result.get("state") in (
                "already_rebound", "rebound_in_transaction")
                and result.get("receipt_sha256") == receipt["completion_receipt_sha256"]
                and result.get("ordinary_distribution_authorized") is False
                and rotation.verify_forward_receipt() == receipt
                and peer()["control"] == review["proposed_control"],
                "Correction post-CAS proof differs")
            peer.finish({"commit": receipt["completion_receipt_sha256"]}, {"committed": True})
            print(COMPLETE)
