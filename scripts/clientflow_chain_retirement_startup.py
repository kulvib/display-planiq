"""Root/peer startup integration for retirement of completed fleet history.

No live HTTP endpoint or manual delete CLI. The entrypoint lifetime fence
remains held, the store lock is exclusive, and the peer holds PostgreSQL
authority relation locks. Only a fresh authenticated survey can start new
retirement. A pending intent can resume its exact previously admitted scope
after revalidating the same durable dependency digest and remote archive.
"""
from __future__ import annotations

from datetime import datetime, timezone
import fcntl
import os
from pathlib import Path
import pwd
import subprocess
import sys
import tempfile

from scripts import clientflow_closed_correction_startup as legacy
from service1.clientflow_chain_retirement import (
    compile_scope, journal_scope, observe_scope, retire_scope, verify_alias_graph,
)
from service1.clientflow_managed_release_registry import (
    load_registry, release_record, require_closed_managed_binding,
)
from service1.clientflow_rotation_journal import present
from service1.clientflow_rotation_planning import fingerprint
from service1.clientflow_rotation_transaction import DIR_FLAGS, verify_inherited_mount

WORKER = "--chain-retirement-worker"


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def reviewed_scopes(current_plan):
    """Compile the completed prefix, including the historical prepared alias.

    The older 1256 rotation has its own existing completed retirement protocol;
    it is not reinterpreted or added to the new journal namespace.
    """
    from scripts import clientflow_rotation_startup as startup
    from scripts import clientflow_fleet_successor_startup as fleet
    from service1.clientflow_rotation_retirement import prepared_alias_required

    historical, plan, _, _ = startup.reviewed_transition()
    require(historical["activation_enabled"] is True, "Historical rotation is not enabled")
    archived = set(historical["new_registry"].get("archived_qualification_ids", [])) - set(
        historical["old_registry"].get("archived_qualification_ids", []))
    qualifier = next(iter(archived), None)
    require(len(archived) <= 1, "Historical qualification scope differs")
    scopes = [compile_scope(plan, historical["expected_control"],
                            prepared_alias=prepared_alias_required(plan, qualifier))]
    _, correction, plan = legacy.reviewed_scope()
    scopes.append(compile_scope(plan, correction["current_control"]))
    for _, review, plan in fleet.scopes():
        scopes.append(compile_scope(plan, review["current_control"]))
        if plan == current_plan:
            require(len({item["token"] for item in scopes}) == len(scopes),
                    "Duplicate retirement scope")
            return scopes
    raise RuntimeError("Unknown current fleet retirement plan")


def active_snapshots(registry):
    return {rid: release_record(registry, rid)["snapshot"]
            for rid in registry["retained_release_ids"]}


def selected_current(token):
    from scripts import clientflow_fleet_successor_startup as fleet
    registry = load_registry()
    matches = [(old, review, plan) for old, review, plan in fleet.scopes()
               if fingerprint(plan) == token
               and review["registry_draft"] == registry]
    require(len(matches) == 1, "Unreviewed current retirement registry")
    return registry, *matches[0]


def before_rotation(mount, store, plan, *, artifact_owner):
    """Do not admit another rotation while earlier retirement is incomplete.

    Already completed journals must match their original immutable receipts.
    Existing legacy backlog is drained on the current completed binding,
    never by pre-pruning protected packages for an incoming candidate.
    """
    scopes = reviewed_scopes(plan)
    require(not journal_scope(mount, scopes), "Pending retirement must finish first")
    for scope in scopes[:-1]:
        state = observe_scope(mount, store, scope, artifact_owner=artifact_owner)
        require(state["completed"], "Completed predecessor retirement required")


def _archive_scope(registry, review, scopes):
    # Retained aliases survive under their independently rehashed active
    # name. Only non-retained bytes can lose their last local link here.
    retained = set(registry["retained_release_ids"])
    required = {row["snapshot"]["target_release_id"]: row["snapshot"]
                for scope in scopes for row in scope["rows"]
                if row["snapshot"]["target_release_id"] not in retained}
    rows = [row for row in review["archive_reference_draft"]
            if row["snapshot"]["target_release_id"] in required]
    require(len(rows) == len(required)
            and {row["snapshot"]["target_release_id"]: row["snapshot"] for row in rows}
                == required
            and all(release_record(registry, rid)["snapshot"] == snap
                    for rid, snap in required.items()), "Retirement archive scope differs")
    return rows, required


def dependency_digest(conn, registry, review):
    """Observe actual locked closed dependencies, not caller-supplied state."""
    from sqlmodel import Session
    from scripts.audit_clientflow_managed_retention import collect_database
    from service1 import clientflow_managed_rollout as managed
    from service1.clientflow_closed_correction_transaction import _control_row
    from service1.clientflow_release_security_policy import read_release_security_policy

    require(load_registry() == registry, "Retirement registry changed")
    control = _control_row(conn)
    require(control == review["proposed_control"], "Retirement requires committed closed control")
    managed.require_managed_interlocks()
    require(os.environ.get("CLIENTFLOW_QUALIFICATION_ENABLED", "0") == "0",
            "Historical qualification authority must remain closed")
    require_closed_managed_binding(registry, managed.load_catalog(), control)
    security = read_release_security_policy()
    retained = set(registry["retained_release_ids"])
    require(all(release_record(registry, rid)["snapshot"]["target_release_sequence"]
                    >= security["minimum_safe_release_sequence"]
                and rid not in security["revoked_release_ids"] for rid in retained),
            "Retained release conflicts with central signer policy")
    with Session(bind=conn, autoflush=False) as session:
        db = collect_database(session, registry, now=datetime.now(timezone.utc))
    require(db["database_snapshot_complete"] is True and not db["blockers"]
            and db["control_revision"] == control["revision"]
            and db["stable_release_id"] == control["stable_release_id"]
            and set(db["retained_contract"]) == retained
            and set(db["required_artifacts"]) <= retained
            and all(row["evidence"] == "durable_installation"
                    and isinstance(row["release_id"], str)
                    and row["release_id"] not in security["revoked_release_ids"]
                    for row in db["clients"].values()),
            "Current durable fleet dependencies block retirement")
    digest = fingerprint({"registry": fingerprint(registry), "control": control,
        "security": security, "required_artifacts": db["required_artifacts"],
        "installed": {str(cid): row["release_id"] for cid, row in db["clients"].items()}})
    return digest, db


def worker():
    from sqlmodel import Session
    from scripts import clientflow_rotation_startup as startup
    from scripts.clientflow_rotation_lock_review import lock_authority
    from service1.clientflow_rotation_inventory import (
        collect_authenticated_surveys, latest_survey_id,
    )
    from service1.db import IS_PRODUCTION, engine

    require(os.geteuid() == pwd.getpwnam("display_app").pw_uid and IS_PRODUCTION
            and os.environ.get("DATABASE_URL") == startup.DB_URL,
            "Local chain retirement peer required")
    legacy.require_root_peer_parent()
    request = startup.read_message(sys.stdin.buffer)
    require(isinstance(request, dict) and set(request) == {
        "plan_sha256", "tokens", "verified_archive", "resume_authority", "survey_source"},
        "Invalid chain retirement request")
    registry, old, review, plan = selected_current(request["plan_sha256"])
    scopes = reviewed_scopes(plan)
    tokens = request["tokens"]
    require(isinstance(tokens, list) and tokens and len(tokens) == len(set(tokens))
            and set(tokens) <= {scope["token"] for scope in scopes},
            "Unknown chain retirement scope")
    selected = [scope for scope in scopes if scope["token"] in tokens]
    _, expected = _archive_scope(registry, review, selected)
    require(request["verified_archive"] == expected, "Fresh retirement archive differs")
    resume = request["resume_authority"]
    with engine.connect() as conn:
        transaction = conn.begin()
        try:
            lock_authority(conn)
            digest, db = dependency_digest(conn, registry, review)
            binding = fingerprint(registry)
            if resume is not None:
                require(len(selected) == 1 and isinstance(resume, dict)
                        and set(resume) == {"registry_sha256", "dependency_sha256", "survey_id"}
                        and resume["registry_sha256"] == binding
                        and resume["dependency_sha256"] == digest
                        and request["survey_source"] is None,
                        "Pending retirement dependency changed")
                authority = resume
            else:
                source = request["survey_source"]
                require(source in (binding, fingerprint(old)),
                        "Unknown retirement survey source")
                with Session(bind=conn, autoflush=False) as session:
                    sid = latest_survey_id(session, source_registry_fingerprint=source)
                    survey = collect_authenticated_surveys(session, registry, db, survey_id=sid,
                        source_registry_fingerprint=source, now=datetime.now(timezone.utc))
                require(survey["installed"] == {cid: row["release_id"]
                            for cid, row in db["clients"].items()}
                        and survey["trusted_collection_required"] is True,
                        "Authenticated retirement fleet differs")
                authority = {"registry_sha256": binding,
                             "dependency_sha256": digest, "survey_id": sid}
            startup.write_message(sys.stdout.buffer, {"ready": True})
            while True:
                command = startup.read_message(sys.stdin.buffer, timeout=300)
                if command == {"observe": True}:
                    require(transaction.is_active and conn.in_transaction()
                            and not conn.invalidated and load_registry() == registry,
                            "Retirement authority transaction lost")
                    actual, _ = dependency_digest(conn, registry, review)
                    require(actual == digest, "Retirement dependency changed")
                    startup.write_message(sys.stdout.buffer, authority)
                elif command == {"close": True}:
                    transaction.rollback()
                    startup.write_message(sys.stdout.buffer, {"closed": True})
                    return
                else:
                    raise RuntimeError("Unknown chain retirement peer command")
        finally:
            if transaction.is_active:
                transaction.rollback()


def run(fd, *, plan, newly_completed):
    """Retire all known completed generations after durable control rebind."""
    from scripts import clientflow_rotation_startup as startup
    require(startup.ROOT == Path("/opt/display") and os.geteuid() == 0
            and os.environ.get("DATABASE_URL") == startup.DB_URL,
            "Root chain retirement startup required")
    startup.require_startup_parent(fd)
    verify_inherited_mount(startup.MOUNT, fd)
    registry, old, review, exact = selected_current(fingerprint(plan))
    require(exact == plan and not present(fd), "Rotation not durably closed")
    scopes = reviewed_scopes(plan)
    owner = pwd.getpwnam("display_app").pw_uid
    snapshots = active_snapshots(registry)
    store = os.open("store", DIR_FLAGS, dir_fd=fd)
    try:
        fcntl.flock(store, fcntl.LOCK_EX | fcntl.LOCK_NB)
        pending = journal_scope(fd, scopes)
        require(len(pending) <= 1, "Ambiguous pending chain retirement")
        observations = verify_alias_graph(fd, store, scopes, snapshots, artifact_owner=owner)
        work = [(scope, state) for scope, state in zip(scopes, observations)
                if not state["completed"]]
        if not work:
            print("DISPLAY_CHAIN_RETIREMENT=COMPLETE", file=sys.stderr)
            return
        if pending:
            # Finish only the previous exact admission first. A stale survey
            # never grants authority for a new scope after a crash.
            batches = [[pair for pair in work if pair[0]["token"] in pending],
                       [pair for pair in work if pair[0]["token"] not in pending]]
        else:
            batches = [work]
        for batch in batches:
            if not batch:
                continue
            selected = [scope for scope, _ in batch]
            resume = batch[0][1]["intent"]
            require(resume is None or len(batch) == 1, "Mixed retirement admission")
            source = None if resume else (
                fingerprint(old) if newly_completed else fingerprint(registry))
            rows, expected = _archive_scope(registry, review, selected)
            started = False
            try:
                with tempfile.TemporaryDirectory(prefix="clientflow-chain-retirement-", dir="/tmp") as tmp:
                    stage = Path(tmp)
                    require(stage.stat().st_dev != startup.MOUNT.stat().st_dev,
                            "Independent archive staging must be off mount")
                    verified = startup.verify_fresh_archives(
                        {"new_registry": registry, "archive_evidence": {"verified": rows}}, stage)
                    require(verified == expected, "Fresh remote retirement bytes differ")
                    request = {"plan_sha256": fingerprint(plan),
                               "tokens": [scope["token"] for scope in selected],
                               "verified_archive": verified,
                               "resume_authority": resume["authority"] if resume else None,
                               "survey_source": source}
                    command = ["gosu", "display_app", sys.executable, "-B", "-u",
                               str(startup.ROOT / "scripts/clientflow_rotation_startup.py"), WORKER]
                    with legacy.peer_scope(command, request) as peer:
                        def observe():
                            return peer.request({"observe": True})
                        authority = observe()
                        require(authority["registry_sha256"] == fingerprint(registry)
                                and (resume is None or authority == resume["authority"]),
                                "Retirement peer binding differs")
                        started = True
                        for scope in selected:
                            retire_scope(fd, store, scope, artifact_owner=owner,
                                active_snapshots=snapshots, verified_archive=verified,
                                authority=authority, observe_authority=observe)
                        peer.finish({"close": True}, {"closed": True})
            except (ValueError, RuntimeError, OSError, subprocess.SubprocessError):
                if started or resume is not None or journal_scope(fd, scopes):
                    raise
                # A pre-write denial safely defers only maintenance; the
                # verified closed ordinary store can continue to serve surveys.
                verify_alias_graph(fd, store, scopes, snapshots, artifact_owner=owner)
                print("DISPLAY_CHAIN_RETIREMENT=DEFERRED_FRESH_EVIDENCE", file=sys.stderr)
                return
        require(not journal_scope(fd, scopes)
                and all(state["completed"] for state in verify_alias_graph(
                    fd, store, scopes, snapshots, artifact_owner=owner)),
                "Chain retirement completion differs")
        print("DISPLAY_CHAIN_RETIREMENT=COMPLETE", file=sys.stderr)
    finally:
        os.close(store)
