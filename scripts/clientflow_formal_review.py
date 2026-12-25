"""I668. Independent evidence for a closed standard proposal.

A historical rehearsal is not a live deployment. A closed standard is not
authority for ordinary updates. No HTTP, uploaded JSON or arbitrary client
input is accepted. The caller owns the locked store and I667 transaction.
"""
from datetime import datetime, timezone
import re

from sqlmodel import select

from scripts import clientflow_qualification_source_ci as github
from scripts.audit_clientflow_managed_retention import collect_database
from scripts.review_clientflow_promotion_readiness import active_superadmin_count
from service1 import clientflow_machine_install as machine
from service1 import clientflow_managed_rollout as managed
from service1 import clientflow_machine_recovery_retry as recovery
from service1.clientflow_machine_acceptance import utc
from service1.clientflow_qualification_summary import MAX_REVIEW_CLIENTS
from service1.clientflow_rotation_planning import fingerprint
from service1.clientflow_update_models import ClientFlowDeploymentEvent
from service1.native_rdp_admission import matches_completed_update

require = managed.require
WORKFLOW = "release-approved-direct.yml"
STEPS = ("Check scope and canonical CI", "Verify registered GitHub archives",
         "Prepare isolated authentication runtime",
         "Execute each historical updater against the approved target", "Preserve exact transaction evidence")
EVENTS = ("download_started", "bundle_verified", "staged", "activation_started",
          "health_check_started", "succeeded")


def archive_binding(policy, registry, matrix):
    return {"protocol": "isolated-dpop-runtime-v2", "registry_sha256": fingerprint(registry), "security_sha256": matrix["security_sha256"],
            "review_sha256": matrix["review_sha256"], "revision": policy.revision,
            "target": policy.target, "sources": matrix["source_ids"]}


def observe_replay(runtime, binding):
    """Acquire the latest exact main attempt and immutable artifact metadata.

    A green run with skipped execution has no value. Do not select an older
    successful attempt on failure. Never download or execute artifact contents.
    """
    require(re.fullmatch(r"[a-f0-9]{40}", runtime), "Missing exact runtime")
    path = f"/actions/workflows/{WORKFLOW}/runs?head_sha={runtime}&branch=main&per_page=100"
    runs = github._bounded_rows(github._get(path), "workflow_runs")
    if not runs:
        return None
    require(all(github._positive(r["id"]) for r in runs)
            and len({r["id"] for r in runs}) == len(runs), "Ambiguous workflow inventory")
    run = max(runs, key=lambda r: r["id"])
    rid, attempt = run["id"], run["run_attempt"]
    require(run["head_sha"] == runtime and run["head_branch"] == "main"
            and run["path"] == ".github/workflows/" + WORKFLOW
            and run["event"] in ("workflow_dispatch", "workflow_run")
            and run["repository"]["full_name"] == run["head_repository"]["full_name"] == github.REPOSITORY
            and github._positive(attempt), "Archive workflow identity differs")
    if (run["status"], run["conclusion"]) != ("completed", "success"):
        return None
    base = f"/actions/runs/{rid}"
    jobs = github._bounded_rows(github._get(f"{base}/attempts/{attempt}/jobs?per_page=100"), "jobs")
    require(len(jobs) == 1, "Unexpected replay jobs")
    job = jobs[0]
    require(job["run_id"] == rid and job["head_sha"] == runtime and job["run_attempt"] == attempt
            and job["name"] == "Replay approved direct archives" and job["status"] == "completed"
            and job["conclusion"] == "success" and github._positive(job["id"]), "Replay job differs")
    steps = [s for s in job["steps"] if s["name"] in STEPS]
    if tuple(s["name"] for s in steps) != STEPS or any(
            s["status"] != "completed" or s["conclusion"] != "success" for s in steps):
        return None
    name = f"approved-direct-{attempt}-{fingerprint(binding)}"
    records = github._bounded_rows(github._get(f"{base}/artifacts?per_page=100"), "artifacts")
    matches = [r for r in records if r["name"] == name]
    require(len(matches) == 1, "Exact archive report missing or duplicated")
    item = matches[0]
    require(item["expired"] is False and item["workflow_run"]["id"] == rid
            and item["workflow_run"]["head_sha"] == runtime and github._positive(item["id"])
            and github._positive(item["size_in_bytes"]) and item["size_in_bytes"] <= 2_000_000
            and re.fullmatch("sha256:[a-f0-9]{64}", item["digest"])
            and datetime.fromisoformat(item["expires_at"]) > datetime.now(timezone.utc),
            "Expired or mismatched replay artifact")
    fresh = github._bounded_rows(github._get(path), "workflow_runs")
    latest = max(fresh, key=lambda r: r["id"])
    require(all(latest[k] == run[k] for k in ("id", "run_attempt", "head_sha", "status", "conclusion")),
            "Replay changed during review")
    return {"run_id": rid, "attempt": attempt, "job_id": job["id"], "artifact_id": item["id"],
            "expires_at": item["expires_at"], "digest": item["digest"], "binding_sha256": fingerprint(binding), "runtime": runtime}


def event_chain(order, events, credential, now):
    by_kind = {item.event_type: item for item in events}
    require(len(events) == len(by_kind) == len(EVENTS) and set(by_kind) == set(EVENTS)
            and len({e.id for e in events}) == len(EVENTS) and credential
            and all(e.credential_id == credential and e.deployment_id == order.id for e in events),
            "Ambiguous or cross-credential direct update")
    times = [utc(by_kind[k].received_at) for k in EVENTS]
    require(utc(order.requested_at) <= times[0] and times == sorted(times)
            and times[-2] <= utc(order.completed_at) <= times[-1] <= now, "Invalid update chronology")
    return fingerprint([{"event": k, "id": by_kind[k].id, "received_at": times[i].isoformat(),
                         "payload": by_kind[k].payload} for i, k in enumerate(EVENTS)])


def observed_edge(session, client_id, policy, now):
    """Only the original completed machine update represents its source.

    Server/local returns remain mandatory qualification evidence but never
    enlarge coverage. bound_order checks the independently armed recovery
    and the authenticated retry parent if this was the successful retry.
    """
    rows = machine.installation_rows(session, target_id=policy.target["target_release_id"],
                                     client_id=client_id)
    if not rows:
        return None
    require(len(rows) <= 3, "Unbounded update history")
    initial = rows[0]
    require(initial.requested_by_user_id is None and initial.allow_downgrade is False
            and matches_completed_update(initial, client_id=client_id, artifact=policy.target),
            "Unverified original update")
    edge = managed.historical_order_policy(session, initial)
    require(edge.target == policy.target and edge.revision == policy.revision
            and edge in managed.active_policies(policy), "Unreviewed source edge")
    binding = machine.bound_order(session, initial)
    require(binding["authority"] == machine.AUTHORITY, "Reinstall is not direct update evidence")
    managed.require_success_evidence(session, initial, edge)
    events = session.exec(select(ClientFlowDeploymentEvent).where(
        ClientFlowDeploymentEvent.deployment_id == initial.id,
        ClientFlowDeploymentEvent.event_type.in_(EVENTS)).limit(len(EVENTS)+1)).all()
    digest = event_chain(initial, events, binding["credential_id"], now)
    return {"source": edge.source["target_release_id"], "journal_sha256": digest,
            "failed_deployment_id": binding.get(recovery.FIELD, {}).get("failed_deployment_id"),
            "recovery_sha256": (binding[recovery.FIELD]["recovery_journal_sha256"]
                                if recovery.FIELD in binding else None)}


def assess(policy, registry, matrix, fleet, replay, observed, exercise_id, admins):
    binding = archive_binding(policy, registry, matrix)
    sources = matrix["source_ids"]
    target = policy.target["target_release_id"]
    clients = fleet["clients"]
    require(type(admins) is int and admins >= 0 and 0 < len(clients) <= MAX_REVIEW_CLIENTS
            and exercise_id in clients and set(observed) <= set(clients)
            and matrix["preparation_count"] == len(sources) == len(set(sources)) > 0
            and policy.enabled is False and matrix["direct_forward_certified"] is False,
            "Unbounded or ambiguous review")
    if replay is not None:
        require(replay["binding_sha256"] == fingerprint(binding), "Approved archive scope differs")
    held = set(registry["retained_release_ids"])
    require(len(held) == 3 and set(fleet["retained_contract"]) == held
            and fleet["database_snapshot_complete"] is True and fleet["blockers"] == []
            and fleet["stable_release_id"] == policy.source["target_release_id"]
            and fleet["control_revision"] == policy.revision and set(fleet["required_artifacts"]) <= held,
            "Release dependencies differ")
    blockers = []
    if not admins:
        blockers.append("active_superadministrator_missing")
    if replay is None:
        blockers.append("approved_archive_replay_missing")
    eligible = set(sources) | {target}
    if any(v["release_id"] not in eligible or v["evidence"] != "durable_installation"
           or type(v["online"]) is not bool for v in clients.values()):
        blockers.append("unverified_fleet_member")
    if clients[exercise_id]["release_id"] != target or clients[exercise_id]["online"] is not True:
        blockers.append("exercise_client_not_live_on_target")
    journals = set()
    live_sources = set()
    recovery_sources = set()
    for cid, proof in observed.items():
        sid = proof["source"]
        digest = proof["journal_sha256"]
        require(sid in sources and clients[cid]["release_id"] == target
                and re.fullmatch("[a-f0-9]{64}", digest) and digest not in journals,
                "Repeated or unrelated direct proof")
        journals.add(digest)
        live_sources.add(sid)
        if proof["recovery_sha256"] is not None:
            require(re.fullmatch("[a-f0-9]{64}", proof["recovery_sha256"]), "Invalid recovery binding")
            recovery_sources.add(sid)
    if exercise_id not in observed or observed[exercise_id]["recovery_sha256"] is None:
        blockers.append("exercise_recovery_and_retry_missing")
    missing = [sid for sid in sources if sid not in live_sources]
    # Even successful historic transactions cannot certify ordinary direct
    # updates. Remaining live operational coverage stays explicit per source.
    distribution = list(blockers)
    if missing:
        distribution.append("missing_authenticated_direct_updates")
    if recovery_sources != set(sources):
        distribution.append("incomplete_live_recovery_coverage")
    return {"closed_review_blockers": blockers, "ordinary_distribution_blockers": distribution,
            "fleet_count": len(clients), "offline_count": sum(v["online"] is False for v in clients.values()),
            "installations_sha256": fingerprint({cid: [item["release_id"], item["evidence"]]
                                                   for cid, item in clients.items()}),
            "fleet_sha256": fingerprint(clients), "journal_set_sha256": fingerprint(observed),
            "authenticated_update_count": len(live_sources),
            "isolated_authenticated_update_count": len(sources) if replay is not None else 0,
            "isolated_authenticated_recovery_count": len(sources) if replay is not None else 0,
            "live_recovery_count": len(recovery_sources),
            "approved_replay_count": len(sources) if replay is not None else 0,
            "missing_authenticated_sources": missing, "replay": replay,
            "paths": [{"source": sid, "retained": sid in held, "prepared": True,
                       "isolated_authenticated_update": replay is not None,
                       "isolated_authenticated_recovery": replay is not None,
                       "approved_replay": replay is not None, "authenticated_update": sid in live_sources,
                       "authenticated_recovery": sid in recovery_sources} for sid in sources],
            "closed_review_ready": not blockers, "direct_forward_certified": False,
            "ordinary_distribution_authorized": False, "promotion_authorized": False}


def review(session, *, policy, registry, identity, decision, proposal, replay, report, now):
    scope = identity["scope"]
    require(replay is None or replay["runtime"] == scope["runtime_commit"], "Runtime changed")
    fleet = collect_database(session, registry, now=now)
    clients = fleet["clients"]
    require(len(clients) <= MAX_REVIEW_CLIENTS and fingerprint(sorted(clients)) == scope["fleet_sha256"],
            "Fleet changed during review")
    observed = {}
    for cid, item in clients.items():
        if item["release_id"] == policy.target["target_release_id"]:
            proof = observed_edge(session, cid, policy, now)
            if proof is not None:
                observed[cid] = proof
    exercise = observed.get(scope["client_id"])
    if exercise and exercise["recovery_sha256"] is not None:
        source = managed.release_record(registry, exercise["source"])["snapshot"]
        row, = (r for r in report["checks"] if r["check"] == "authenticated_recovery")
        expected = {"kind": "incoming_failed_update", "client_id": scope["client_id"],
                    "deployment_id": exercise["failed_deployment_id"],
                    "failed_release_id": policy.target["target_release_id"],
                    "failed_bundle_sha256": policy.target["bundle_sha256"],
                    "restored_release_id": exercise["source"],
                    "restored_bundle_sha256": source["bundle_sha256"],
                    "policy_revision": policy.revision}
        require(row["proofs"].count(expected) == 1, "Qualified recovery and original retry differ")
    assessment = assess(policy, registry, identity["compatibility"], fleet, replay, observed,
                        scope["client_id"], active_superadmin_count(session))
    from service1.clientflow_machine_acceptance import GATES
    evidence = identity["evidence"]
    require(len(GATES) == 33 and set(evidence["gate_sources"]) == set(GATES)
            and all(isinstance(evidence["gate_sources"][k], str) and evidence["gate_sources"][k] for k in GATES)
            and all(re.fullmatch("[0-9a-f]{64}", evidence[k]) for k in ("calendar_sha256", "recovery_sha256")),
            "Missing qualification references")
    result = {"schema_version": 2, "runtime": scope["runtime_commit"], "technical_decision": decision,
              "qualified_gates": list(GATES), "gate_sources_sha256": fingerprint(evidence["gate_sources"]),
              "calendar_sha256": evidence["calendar_sha256"], "recovery_sha256": evidence["recovery_sha256"],
              "retained_release_ids": sorted(registry["retained_release_ids"]),
              "proposal_sha256": fingerprint(proposal), "source": policy.source["target_release_id"],
              "target": policy.target["target_release_id"], "bundle_sha256": policy.target["bundle_sha256"],
              "current_revision": policy.revision, "proposed_revision": proposal["control"]["revision"],
              "security_sha256": scope["security_sha256"], "registry_sha256": scope["registry_sha256"],
              "runtime_ci_sha256": identity["runtime_ci_sha256"],
              "source_ci_sha256": identity["evidence"]["source_ci_sha256"],
              **assessment, "mutation_authorized": False, "deployment_authorized": False}
    return {**result, "review_sha256": fingerprint(result)}


def prepare_closed_change(result, *, expected_review, expected_revision):
    """Second read under a fresh lock. Produce a Git change for review only."""
    from service1.clientflow_managed_release_registry import closed_managed_catalog
    from service1.clientflow_machine_acceptance import closed_proposal
    digest = fingerprint({k: v for k, v in result.items() if k != "review_sha256"})
    require(result["review_sha256"] == digest == expected_review
            and result["closed_review_ready"] is True and result["closed_review_blockers"] == []
            and result["replay"] is not None and type(expected_revision) is int
            and expected_revision == result["proposed_revision"]
            and all(result[k] is False for k in ("mutation_authorized", "promotion_authorized",
                "ordinary_distribution_authorized", "deployment_authorized")), "Review unavailable or changed")
    policy = managed.current_policy()
    registry = managed.load_registry()
    require(result["registry_sha256"] == fingerprint(registry)
            and result["target"] == policy.target["target_release_id"]
            and result["source"] == policy.source["target_release_id"]
            and result["bundle_sha256"] == policy.target["bundle_sha256"]
            and result["current_revision"] == policy.revision == expected_revision - 1
            and managed.load_catalog() == closed_managed_catalog(registry, result["source"]),
            "Closed catalog changed")
    prior = {"revision": policy.revision, "stable_release_id": result["source"],
             "stable_bundle_sha256": policy.source["bundle_sha256"], "fresh_install_open": False,
             "fleet_open": False, "cutover_enabled": False}
    proposal = closed_proposal(registry, prior, policy)
    require(fingerprint(proposal) == result["proposal_sha256"], "Proposal changed")
    return {"mode": "closed_change_for_review", "review_sha256": digest,
            "technical_decision": result["technical_decision"], "prior_control": prior,
            "ordinary_distribution_blockers": result["ordinary_distribution_blockers"],
            "requires_separate_authorization": True, **proposal}


def record_closed_review(session, result, *, expected_review, expected_revision):
    """Record operator approval of the exact Git proposal, never of an order.

    This event cannot replace physical acceptance or rebind live control.
    The CLI replays the review before this call under the writer lock.
    """
    from service1.audit import add_audit_log
    from service1.models import AuditLog
    change = prepare_closed_change(result, expected_review=expected_review, expected_revision=expected_revision)
    action = "clientflow_closed_catalog_proposal_reviewed"
    entity = "clientflow_closed_catalog_proposal"
    sequence = change["catalog"]["catalog_sequence"]
    details = {"schema_version": 1, "authority": "render_operator_shell",
               "runtime": result["runtime"], "review_sha256": expected_review,
               "proposal_sha256": result["proposal_sha256"], "revision": expected_revision,
               "decision_sha256": result["technical_decision"], "bundle_sha256": result["bundle_sha256"],
               "archive_replay": result["replay"], "registry_sha256": result["registry_sha256"],
               "security_sha256": result["security_sha256"], "fleet_sha256": result["fleet_sha256"],
               "journal_set_sha256": result["journal_set_sha256"],
               "promotion_authorized": False, "ordinary_distribution_authorized": False,
               "human_attestation_created": False, "deployment_authorized": False}
    prior = session.exec(select(AuditLog).where(
        AuditLog.entity_type == entity, AuditLog.entity_id == sequence,
        AuditLog.action == action, AuditLog.entity_label == expected_review).limit(2)).one_or_none()
    if prior is not None:
        require(prior.status == "success" and prior.is_critical and prior.actor_user_id is None
                and fingerprint(prior.details) == fingerprint(details), "Conflicting closed proposal")
        return {**change, "operator_review": "already_recorded"}
    add_audit_log(session, action=action, entity_type=entity, entity_id=sequence,
                  entity_label=expected_review, severity="critical", is_critical=True, details=details)
    session.flush()
    return {**change, "operator_review": "recorded"}
