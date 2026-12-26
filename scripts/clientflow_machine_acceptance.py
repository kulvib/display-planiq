#!/usr/bin/env python3
"""Independent machine decision for a closed standard. No report or ID inputs.

The read-only observer is just a scheduling hint. Re-acquire canonical CI,
locked store, authenticated fleet, installation, recovery and browser proofs.
Only --record writes here. A separate operator CLI may record proposal review.
No mode issues an order or applies a plan.
"""
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "backend"), str(ROOT / "client/release/lib")]

from sqlalchemy import text
from sqlmodel import Session, select
from service1 import clientflow_machine_acceptance as acceptance
from service1 import clientflow_managed_rollout as managed
from service1 import clientflow_machine_install as machine
from service1.client_domain_models import ClientDomainStatus
from service1.clientflow_machine_recovery_exercise import FIRST_SCOPED_SEQUENCE, qualification_clients
from service1.clientflow_qualification_installation import resolve
from service1.clientflow_qualification_summary import MAX_REVIEW_CLIENTS
from service1.clientflow_release_artifacts import _artifact_root
from service1.clientflow_release_security_policy import read_release_security_policy
from service1.clientflow_rotation_planning import fingerprint
from scripts.clientflow_automated_qualification import observe_fleet_qualification
from scripts.clientflow_qualification_source_ci import matches_source_observation, observe_source_ci
from scripts.publish_clientflow_release import _open_secure_directory

STORE = Path("/var/data/clientflow-release-artifacts/store")
require = managed.require


def _now():
    return datetime.now(timezone.utc)


def _identity(session, policy, runtime):
    approved = set(session.exec(select(managed.Client.id).where(
        managed.Client.status == "approved", managed.Client.deleted_at.is_(None)
    ).order_by(managed.Client.id).limit(MAX_REVIEW_CLIENTS + 1)).all())
    require(0 < len(approved) <= MAX_REVIEW_CLIENTS
            and policy.target["target_release_sequence"] >= FIRST_SCOPED_SEQUENCE,
            "Unsupported fleet scope")
    selected = qualification_clients(session, policy, approved)
    require(len(selected) == 1, "Missing exact exercise")
    cid, = selected
    require(cid in approved, "Unapproved exercise")
    epoch = managed.latest_order(session, cid)
    statuses = session.exec(select(ClientDomainStatus.domain, ClientDomainStatus.boot_id,
        ClientDomainStatus.credential_id).where(ClientDomainStatus.client_id == cid)
        .order_by(ClientDomainStatus.domain)).all()
    require(epoch is not None and epoch.completed_at is not None
            and [r[0] for r in statuses] == ["display", "status", "system"]
            and len({r[1] for r in statuses}) == 1 and statuses[0][1],
            "Missing coherent boot or installation")
    return {"runtime_commit": runtime, "release": dict(policy.target), "revision": policy.revision,
            "client_id": cid, "boot_id": statuses[0][1], "installation_epoch": epoch.id,
            "fleet_sha256": fingerprint(sorted(approved)),
            "credential_set_sha256": fingerprint([tuple(row) for row in statuses]),
            "registry_sha256": fingerprint(managed.load_registry()),
            "security_sha256": fingerprint(read_release_security_policy())}


def _already_observed(engine, policy, runtime):
    # Only an optimization. A hit can suppress work but never yields a proposal.
    with Session(engine, autoflush=False) as session:
        acceptance.require_no_human_decision(session, policy.target)
        from service1.clientflow_closed_selection import applicable_selection, require_observed_control

        if applicable_selection(managed.load_registry(), managed.load_catalog()) is not None:
            # The deployed target has no source proposal left to record.
            # Verify its receipt, never copy a decision to a different runtime.
            require_observed_control(session, policy)
            return True
        scope = _identity(session, policy, runtime)
        return acceptance.previous(session, policy, scope) is not None


@contextmanager
def _observer(session, write):
    """The producer sees the same PostgreSQL snapshot but cannot write."""
    if not write:
        yield session
        return
    snapshot = session.execute(text("SELECT pg_export_snapshot()")).scalar_one()
    require(re.fullmatch(r"[0-9A-F]+-[0-9A-F]+-[0-9]+", snapshot), "Invalid server snapshot")
    with Session(session.get_bind(), autoflush=False) as reader, reader.begin():
        reader.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        reader.execute(text(f"SET TRANSACTION SNAPSHOT '{snapshot}'"))
        reader.execute(text("SET LOCAL statement_timeout = '30s'"))
        reader.execute(text("SET LOCAL lock_timeout = '2s'"))
        require(reader.execute(text("SHOW transaction_read_only")).scalar_one() == "on",
                "Evidence transaction must be read only")
        yield reader


def _evaluate(session, *, policy, runtime, ci, runtime_ci, write, formal=False, replay=None):
    require(matches_source_observation(runtime_ci, runtime), "Unverified runtime CI")
    registry = managed.load_registry()
    scope = _identity(session, policy, runtime)
    cid = scope["client_id"]
    if write:
        managed.lock_system_client(session, cid)
    control = managed.require_control_binding(session, policy, lock=write)
    acceptance.require_no_human_decision(session, policy.target)
    epoch, installed = resolve(session, cid, execution=write)
    require(installed.target == policy.target and installed.revision == policy.revision
            and epoch.id == scope["installation_epoch"], "Installed release changed")
    compatibility = acceptance.verified_compatibility(registry, policy)
    require(compatibility["security_sha256"] == scope["security_sha256"], "Security policy changed")
    observed = _now()
    with _observer(session, write) as reader:
        report, = observe_fleet_qualification(reader, {cid}, expected_runtime_commit=runtime,
                                               store_verified=True, now=observed, source_ci=ci)
    proof = acceptance.evidence_binding(report, policy=policy, epoch=epoch, runtime=runtime,
                                       now=observed, ci=ci)
    require(proof["boot_id"] == scope["boot_id"], "Boot identity changed")
    # Original recovery may be on a different incoming edge from the final
    # local return. The observer replays that edge, never the global default.
    proposal = acceptance.closed_proposal(registry, control.model_dump(), policy)
    identity = {"scope": scope, "evidence": proof, "compatibility": compatibility,
                "proposal_sha256": fingerprint(proposal), "runtime_ci_sha256": fingerprint(runtime_ci),
                "runtime_ci_run": runtime_ci["run_id"], "runtime_ci_attempt": runtime_ci["run_attempt"]}
    state, decision = acceptance.record(session, policy, identity, report, write=write, now=_now())
    if formal:
        from scripts.clientflow_formal_review import review
        require(not write and state == "already_recorded", "Existing decision required")
        return review(session, policy=policy, registry=registry, identity=identity,
                      decision=decision, proposal=proposal, replay=replay, report=report, now=_now())
    return {"state": state, "decision_sha256": decision,
            "prepared_sources": compatibility["preparation_count"], "direct_forward_certified": False,
            "review": proposal, "promotion_authorized": False, "deployment_authorized": False}


def _transaction(engine, *, policy, runtime, ci, runtime_ci, write, fd, started, formal=False, replay=None, operator=None):
    require(not (write and formal), "Formal review is read-only")
    require(operator is None or formal and not write, "Separate operator review required")
    recording = write or operator is not None
    with Session(engine, autoflush=False) as session, session.begin():
        session.execute(text("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE READ WRITE" if recording
                             else "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        session.execute(text("SET LOCAL statement_timeout = '30s'"))
        session.execute(text("SET LOCAL lock_timeout = '2s'"))
        if recording:
            # One decision writer per database, including overlapping workers
            # during restart. Serializable predicate reads protect the empty case.
            require(session.execute(text("SELECT pg_try_advisory_xact_lock(667, 1)")).scalar_one()
                    is True, "Decision already in progress")
        if operator is not None:
            # Exclude concurrent client orders and operator decisions. Keep
            # qualification strictly read-only, even for this audit append.
            from scripts.clientflow_formal_review import record_closed_review
            clients = session.exec(select(managed.Client.id).order_by(managed.Client.id)
                                   .limit(MAX_REVIEW_CLIENTS + 1).with_for_update()).all()
            require(0 < len(clients) <= MAX_REVIEW_CLIENTS, "Client inventory changed")
            managed.require_control_binding(session, policy, lock=True)
        with _observer(session, operator is not None) as reader:
            result = _evaluate(reader, policy=policy, runtime=runtime, ci=ci, runtime_ci=runtime_ci,
                               write=write, formal=formal, replay=replay)
        if operator is not None:
            change = record_closed_review(session, result, expected_review=operator[0],
                                          expected_revision=operator[1])
            if len(operator) == 3:
                from scripts.clientflow_closed_promotion import authorize
                change = authorize(session, result, change, operator[2], now=_now())
            result = change
        require(os.path.samestat(os.fstat(fd), STORE.stat(follow_symlinks=False))
                and 0 <= time.monotonic() - started <= acceptance.MAX_AGE,
                "Stale decision or replaced store")
    return result


def run(*, write, formal=False, operator=None):
    if operator is not None:
        require(formal and not write and os.geteuid() != 0
                and isinstance(operator, tuple) and len(operator) in (2, 3)
                and (len(operator) == 2 or re.fullmatch("[0-9a-f]{64}", operator[2]))
                and re.fullmatch("[0-9a-f]{64}", operator[0]) and type(operator[1]) is int,
                "Invalid operator review")
    require(not (write and formal), "Formal review is read-only")
    from service1.db import engine, IS_PRODUCTION

    runtime = os.environ.get("RENDER_GIT_COMMIT", "")
    require(ROOT == Path("/opt/display") and IS_PRODUCTION and _artifact_root() == STORE
            and re.fullmatch("[a-f0-9]{40}", runtime)
            and os.environ.get("DATABASE_URL") == machine.DB_URL
            and engine.dialect.name == "postgresql" and engine.url.database == "display"
            and engine.url.host is None and engine.url.query.get("host") == "/run/display-postgres",
            "Wrong acceptance runtime")
    policy = managed.current_policy()
    require(policy.enabled is False, "Orders must be closed")
    if write and _already_observed(engine, policy, runtime):
        return {"state": "unchanged", "promotion_authorized": False, "deployment_authorized": False}
    started = time.monotonic()
    # No network access while holding a store or database lock.
    ci = observe_source_ci(policy.target["source_commit"])
    runtime_ci = ci if runtime == policy.target["source_commit"] else observe_source_ci(runtime)
    replay = None
    if formal:
        from scripts.clientflow_formal_review import archive_binding, observe_replay
        registry = managed.load_registry()
        matrix = acceptance.verified_compatibility(registry, policy)
        replay = observe_replay(runtime, archive_binding(policy, registry, matrix))
    fd = _open_secure_directory(STORE)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        from scripts.audit_clientflow_release_retention import inspect_store
        from scripts.audit_clientflow_managed_retention import registered_store_observations
        registry = managed.load_registry()
        actual = registered_store_observations(inspect_store(STORE, require_three=True), registry)
        require(actual == {rid: managed.release_record(registry, rid)["snapshot"]
                           for rid in registry["retained_release_ids"]}, "Unverified artifact store")
        return _transaction(engine, policy=policy, runtime=runtime, ci=ci, runtime_ci=runtime_ci,
                            write=write, fd=fd, started=started, formal=formal, replay=replay, operator=operator)
    finally:
        os.close(fd)


def main():
    if sys.argv[1:] not in (["--review"], ["--record"]):
        return 2
    write = sys.argv[1] == "--record"
    try:
        result = run(write=write)
        if write:
            # Never log identifiers of clients, credentials, boots or orders.
            result.pop("review", None)
        print(json.dumps(result, sort_keys=True, allow_nan=False))
        return 0
    except Exception as exc:
        print("MACHINE_ACCEPTANCE_PENDING=" + type(exc).__name__, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
