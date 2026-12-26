"""Source-reviewed fleet successor startup using the existing durable engine.

Root owns the inherited mount/store locks; display_app owns the local peer
PostgreSQL transaction. No browser, environment flag or journal can select
an unreviewed release. The currently deployed registry remains authoritative.
"""
from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
import pwd
import sys
import tempfile

from scripts import clientflow_closed_correction_startup as legacy
from service1.clientflow_closed_selection import (
    SUCCESSOR_REGISTRY, applicable_selection, require_predecessor_receipt, selection,
)
from service1.clientflow_closed_correction_transaction import (
    ClosedCorrectionRotation, _control_row, classify_binding,
    expected_forward_receipt, filesystem_plan,
)
from service1.clientflow_fleet_review_chain import reviewed_chain
from service1.clientflow_fleet_successor_planning import (
    MAX_REVIEW_CLIENTS, validate_live_fleet_dependencies,
)
from service1.clientflow_managed_release_registry import (
    load_registry, require_closed_managed_binding,
)
from service1.clientflow_rotation_journal import (
    completion_present, intent_document, present, read_exact,
)
from service1.clientflow_rotation_planning import fingerprint
from service1.clientflow_rotation_transaction import verify_inherited_mount

MODES = ("fleet-successor", "fleet-successor-restore")
WORKER = "--fleet-successor-worker"


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def scopes():
    return [(entry["predecessor"], entry["review"],
             filesystem_plan(entry["predecessor"], entry["review"]))
            for entry in reviewed_chain()]


def selected_scope(fd, *, binding, artifact_owner):
    """Recognize exact forward or restore, otherwise leave legacy routing alone.

    A future journal may only be restored by its exact predecessor. A
    completed forward receipt cannot be interpreted as predecessor clearance.
    """
    for old, review, plan in reversed(scopes()):
        if binding == plan["proposed_registry_fingerprint"]:
            if present(fd):
                read_exact(fd, intent_document(plan, plan["rotation_snapshots"]))
            return MODES[0], old, review, plan
        if binding != plan["current_registry_fingerprint"]:
            continue
        if present(fd) and legacy.pending_is_correction(fd, plan):
            return MODES[1], old, review, plan
        if completion_present(fd, plan):
            from scripts import clientflow_rotation_startup as startup
            startup.verify_completed_store(fd, plan, review["current_control"], binding,
                                           artifact_owner=artifact_owner)
        # A restore completion has been verified, or this review has not
        # started. The previous completed review may still own this binding.
    return None


def verify_predecessors(fd, plan):
    from scripts import clientflow_rotation_startup as startup
    _, historical, prior_plan = legacy.reviewed_scope()
    startup.verify_completion_receipt(fd, prior_plan, historical["current_control"],
                                      prior_plan["proposed_registry_fingerprint"])
    previous = prior_plan["proposed_registry_fingerprint"]
    for _, review, item in scopes():
        require(item["current_registry_fingerprint"] == previous,
                "Fleet predecessor chain differs")
        if item == plan:
            return
        startup.verify_completion_receipt(fd, item, review["current_control"],
                                          item["proposed_registry_fingerprint"])
        previous = item["proposed_registry_fingerprint"]
    raise RuntimeError("Unknown reviewed fleet plan")


def entry_scope(mount, fd, *, artifact_owner):
    selected = selected_scope(fd, binding=fingerprint(load_registry()),
                              artifact_owner=artifact_owner)
    if selected is None:
        return None
    _, _, _, plan = selected
    verify_inherited_mount(mount, fd)
    version = mount / "postgres/data/PG_VERSION"
    require(version.is_file() and not version.is_symlink(),
            "Fleet successor requires existing PostgreSQL cluster")
    verify_predecessors(fd, plan)
    from scripts import clientflow_rotation_startup as startup
    startup.verify_retirement_journals(fd, plan, None)
    from scripts import clientflow_chain_retirement_startup as retirement
    from service1.clientflow_chain_retirement import journal_scope
    pending = journal_scope(fd, retirement.reviewed_scopes(plan))
    require(not pending or (selected[0] == MODES[0]
                and completion_present(fd, plan) and not present(fd)),
            "Pending retirement must resume on its completed binding")
    return selected


def resume_state(fd, review, plan):
    pending = present(fd)
    completed = completion_present(fd, plan)
    if pending:
        read_exact(fd, intent_document(plan, plan["rotation_snapshots"]))
    if completed:
        from scripts import clientflow_rotation_startup as startup
        startup.verify_completion_receipt(fd, plan, review["current_control"],
                                          plan["proposed_registry_fingerprint"])
    return "pending" if pending else "completed" if completed else "new"


def archive_subset(review, plan):
    return legacy.archive_subset(review, plan)


def locked_database(session, old, review, *, now):
    """Observe the old control while the new registry may already be loaded.

    The ordinary audit intentionally requires an active exact control. During
    the intermediate startup state we explicitly bind the old reviewed
    catalog/control and reuse its durable installation observer instead.
    """
    from sqlmodel import select
    from service1 import clientflow_managed_rollout as managed
    from scripts.audit_clientflow_managed_retention import installed_observation
    managed.require_quiescent_release_authority(session, now=now)
    clients = session.exec(select(managed.Client).order_by(managed.Client.id)
                           .limit(MAX_REVIEW_CLIENTS + 1)).all()
    require(len(clients) <= MAX_REVIEW_CLIENTS, "Fleet inventory bound exceeded")
    catalog = managed.load_catalog()
    require(catalog == review["catalog_unchanged"], "Reviewed catalogue changed")
    control = review["current_control"]
    required = {control["stable_release_id"]} | {row["release_id"] for row in catalog["releases"]}
    return {"database_snapshot_complete": True, "blockers": [],
            "clients": {client.id: installed_observation(session, client, old, now=now)
                        for client in clients},
            "required_artifacts": sorted(required),
            "stable_release_id": control["stable_release_id"],
            "control_revision": control["revision"],
            "retained_contract": old["retained_release_ids"]}


def verify_live_authority(conn, old, review, plan, *, restoring, completed, resuming,
                          verified_archive, available_bytes):
    from sqlmodel import Session
    from service1 import clientflow_managed_rollout as managed
    from service1.clientflow_release_security_policy import read_release_security_policy
    from service1.clientflow_rotation_inventory import collect_authenticated_surveys, latest_survey_id
    binding = fingerprint(load_registry())
    control = _control_row(conn)
    state = classify_binding(review, binding, control)["state"]
    require(all(type(flag) is bool for flag in (restoring, completed, resuming))
            and restoring == (binding == plan["current_registry_fingerprint"])
            and not (restoring and (completed or resuming)) and not (completed and resuming),
            "Invalid fleet execution scope")
    fresh = not (restoring or completed or resuming)
    require(verified_archive == (archive_subset(review, plan)[1] if fresh else {}),
            "Independent fleet archive scope differs")
    managed.require_managed_interlocks()
    require(os.environ.get("CLIENTFLOW_QUALIFICATION_ENABLED", "0") == "0",
            "Historical qualification authority must remain closed")
    catalog = managed.load_catalog()
    if plan["proposed_registry_fingerprint"] == SUCCESSOR_REGISTRY:
        # The outer peer owns the lock and transaction through the final CAS.
        with Session(bind=conn, autoflush=False, join_transaction_mode="rollback_only") as session:
            require_predecessor_receipt(session, review["registry_draft"], catalog)
            session.commit()
    security = read_release_security_policy()
    protected = plan["before"] if restoring else plan["after"]
    require(all(plan["rotation_snapshots"][rid]["target_release_sequence"]
                    >= security["minimum_safe_release_sequence"]
                and rid not in security["revoked_release_ids"] for rid in protected),
            "Fleet rotation conflicts with central security policy")
    if state == "new_registry_closed":
        require(completed, "Rebound control requires durable receipt")
        require_closed_managed_binding(review["registry_draft"], catalog, control)
        return
    require_closed_managed_binding(old, catalog, control)
    with Session(bind=conn, autoflush=False) as session:
        now = datetime.now(timezone.utc)
        database = locked_database(session, old, review, now=now)
        require(set(database["required_artifacts"]) <= set(protected),
                "Protected fleet artifact dependency changed")
        if not fresh:
            # Root has independently matched the immutable intent/receipt.
            # Resume is not a new order. Never use old evidence to authorize
            # a different journal or an unstaged new rotation.
            prepared = {edge["source_release_id"] for edge in review["provisional_closed_edges"]}
            require(all(row["evidence"] == "durable_installation"
                        and row["release_id"] in prepared
                        and row["release_id"] not in security["revoked_release_ids"]
                        for row in database["clients"].values()),
                    "Durable fleet installation differs during resume")
            return
        pin = plan["current_registry_fingerprint"]
        sid = latest_survey_id(session, source_registry_fingerprint=pin)
        survey = collect_authenticated_surveys(session, old, database, survey_id=sid,
            source_registry_fingerprint=pin, now=now)
        result = validate_live_fleet_dependencies(old, review, database=database,
            survey=survey, verified_archive=verified_archive, security_policy=security,
            available_bytes=available_bytes)
        require(result["fresh_dependencies_verified"] is True,
                "Fresh fleet dependency evidence missing")


def _closed_peer(conn, transaction, selected):
    from sqlmodel import Session
    from scripts import clientflow_rotation_startup as startup
    from scripts.clientflow_closed_promotion import apply_locked

    with Session(bind=conn, autoflush=False, join_transaction_mode="rollback_only") as session:
        proof = apply_locked(session, selected, now=datetime.now(timezone.utc))
        session.commit()  # flush only, outer transaction still owned by the peer
    require(transaction.is_active and conn.in_transaction(), "Closed peer lost transaction")
    startup.write_message(sys.stdout.buffer, {"ready": True})
    require(startup.read_message(sys.stdin.buffer) == {"commit_closed": fingerprint(selected)}
            and selection() == selected and _control_row(conn) == proof["control"],
            "Closed commit not confirmed")
    transaction.commit()
    startup.write_message(sys.stdout.buffer, {"committed_closed": fingerprint(selected)})


def _closed_startup(fd, owner, review, plan, selected, command, request):
    from scripts import clientflow_rotation_startup as startup
    from scripts import clientflow_chain_retirement_startup as retirement

    def under_lock(store):
        scopes = retirement.reviewed_scopes(plan)
        require(not retirement.journal_scope(fd, scopes), "Pending retirement")
        observations = retirement.verify_alias_graph(fd, store, scopes,
            retirement.active_snapshots(load_registry()), artifact_owner=owner)
        require(len(observations) == len(scopes) > 0 and all(row["completed"] for row in observations),
                "Incomplete retirement")
        with legacy.peer_scope(command, request) as peer:
            require(selection() == selected and not present(fd)
                    and os.path.samestat(os.fstat(store), os.stat("store", dir_fd=fd, follow_symlinks=False)),
                    "Closed selection or store changed")
            peer.finish({"commit_closed": fingerprint(selected)}, {"committed_closed": fingerprint(selected)})

    startup.verify_completed_store(fd, plan, review["current_control"],
        plan["proposed_registry_fingerprint"], artifact_owner=owner, under_lock=under_lock)


def promotion_for(review):
    # Both processes select the same protocol from the pinned forward review.
    # A restore loads the predecessor registry but owns the successor journal.
    registry = review["registry_draft"]
    if fingerprint(registry) == SUCCESSOR_REGISTRY:
        from service1.clientflow_managed_rollout import load_catalog
        return applicable_selection(registry, load_catalog())
    return selection()


def worker():
    from scripts import clientflow_rotation_startup as startup
    from scripts.clientflow_rotation_lock_review import lock_authority
    from service1.db import IS_PRODUCTION, engine
    require(os.geteuid() == pwd.getpwnam("display_app").pw_uid and IS_PRODUCTION
            and os.environ.get("DATABASE_URL") == startup.DB_URL,
            "Local fleet peer authority required")
    legacy.require_root_peer_parent()
    request = startup.read_message(sys.stdin.buffer)
    require(isinstance(request, dict) and set(request) == {
        "plan_sha256", "restoring", "completed", "resuming", "verified_archive", "available_bytes"},
        "Invalid fleet peer request")
    matches = [(old, review, plan) for old, review, plan in scopes()
               if fingerprint(plan) == request["plan_sha256"]]
    require(len(matches) == 1, "Unknown fleet peer plan")
    old, review, plan = matches[0]
    with engine.connect() as conn:
        transaction = conn.begin()
        try:
            lock_authority(conn)
            selected = promotion_for(review)
            if selected is not None:
                require(request["completed"] is True and request["restoring"] is False
                        and request["resuming"] is False and request["verified_archive"] == {}
                        and plan["proposed_registry_fingerprint"] == fingerprint(load_registry()),
                        "Unexpected promotion request")
                _closed_peer(conn, transaction, selected)
                return
            verify_live_authority(conn, old, review, plan, restoring=request["restoring"],
                completed=request["completed"], resuming=request["resuming"],
                verified_archive=request["verified_archive"], available_bytes=request["available_bytes"])
            binding = fingerprint(load_registry())

            def observe():
                require(transaction.is_active and conn.in_transaction() and not conn.invalidated
                        and fingerprint(load_registry()) == binding, "Fleet authority lock lost")
                control = _control_row(conn)
                classify_binding(review, binding, control)
                return {"registry_fingerprint": binding, "control": control}

            legacy.serve_locked(conn, transaction, review, plan, restoring=request["restoring"],
                completed=request["completed"], observe=observe,
                read=lambda: startup.read_message(sys.stdin.buffer, timeout=300),
                write=lambda value: startup.write_message(sys.stdout.buffer, value))
        finally:
            if transaction.is_active:
                transaction.rollback()


def execute(fd, *, mode):
    from scripts import clientflow_rotation_startup as startup
    require(startup.ROOT == Path("/opt/display") and os.geteuid() == 0
            and os.environ.get("DATABASE_URL") == startup.DB_URL,
            "Root fleet startup required")
    startup.require_startup_parent(fd)
    owner = pwd.getpwnam("display_app").pw_uid
    selected = entry_scope(startup.MOUNT, fd, artifact_owner=owner)
    require(selected is not None and selected[0] == mode, "Fleet startup scope changed")
    _, old, review, plan = selected
    restoring = mode == MODES[1]
    resume = "new" if restoring else resume_state(fd, review, plan)
    completed, resuming = resume == "completed", resume == "pending"
    selected_closed = promotion_for(review)
    if selected_closed is not None:
        require(completed and not restoring and not resuming, "Promotion cannot rotate or restore")
    with tempfile.TemporaryDirectory(prefix="clientflow-fleet-archive-", dir="/tmp") as tmp:
        stage = Path(tmp)
        require(stage.stat().st_dev != startup.MOUNT.stat().st_dev, "Archive staging must be off mount")
        verified = {}
        if not (restoring or completed or resuming):
            rows, expected = archive_subset(review, plan)
            verified = startup.verify_fresh_archives(
                {"new_registry": review["registry_draft"], "archive_evidence": {"verified": rows}}, stage)
            require(verified == expected, "Fresh fleet archive bytes differ")
        fs = os.fstatvfs(fd)
        request = {"plan_sha256": fingerprint(plan), "restoring": restoring,
                   "completed": completed, "resuming": resuming, "verified_archive": verified,
                   "available_bytes": fs.f_bavail * fs.f_frsize}
        command = ["gosu", "display_app", sys.executable, "-u",
                   str(startup.ROOT / "scripts/clientflow_rotation_startup.py"), WORKER]
        if selected_closed is not None:
            _closed_startup(fd, owner, review, plan, selected_closed, command, request)
            # The shell accepts exactly one registry proof on stdout.
            print("DISPLAY_CLOSED_PROMOTION=BOUND", file=sys.stderr)
            print("DISPLAY_FLEET_SUCCESSOR=COMPLETE:" + plan["proposed_registry_fingerprint"])
            return
        from scripts import clientflow_chain_retirement_startup as retirement
        if not (restoring or completed or resuming):
            # Earlier completed generations must be retired on their own
            # closed binding, never by pre-pruning protected active releases.
            import fcntl
            from service1.clientflow_rotation_transaction import DIR_FLAGS
            store = os.open("store", DIR_FLAGS, dir_fd=fd)
            try:
                fcntl.flock(store, fcntl.LOCK_EX | fcntl.LOCK_NB)
                retirement.before_rotation(fd, store, plan, artifact_owner=owner)
            finally:
                os.close(store)
        with ClosedCorrectionRotation(startup.MOUNT, old, review, inherited_mount_fd=fd,
                artifact_owner=owner, authority_scope=lambda: legacy.peer_scope(command, request)) as rotation:
            peer = rotation.authority
            if restoring:
                rotation.restore_original()
                peer.finish({"close": True}, {"closed": True})
                print("DISPLAY_FLEET_SUCCESSOR=RESTORED:" + plan["current_registry_fingerprint"])
                return
            receipt = rotation.complete_files(stage / (plan["incoming"] + ".tar"))
            require(receipt == expected_forward_receipt(review, plan), "Fleet receipt differs")
            result = peer.request({"rebind": receipt})
            require(isinstance(result, dict) and result.get("state") in (
                "already_rebound", "rebound_in_transaction")
                and result.get("receipt_sha256") == receipt["completion_receipt_sha256"]
                and result.get("ordinary_distribution_authorized") is False
                and rotation.verify_forward_receipt() == receipt
                and peer()["control"] == review["proposed_control"],
                "Fleet post-CAS proof differs")
            peer.finish({"commit": receipt["completion_receipt_sha256"]}, {"committed": True})
        # Release the transaction/store lock before the independent retirement
        # peer acquires its own locks. API has not started yet.
        retirement.run(fd, plan=plan, newly_completed=resume == "new")
        print("DISPLAY_FLEET_SUCCESSOR=COMPLETE:" + plan["proposed_registry_fingerprint"])
