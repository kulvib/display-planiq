"""Technical release acceptance. Never create a human attestation or activate a catalog.

Only the internal worker evaluates a fresh transaction. An audit row is historical
evidence of that decision, never a bearer credential or a reusable authorization.
"""
from datetime import datetime, timezone
from uuid import UUID

from sqlmodel import select

from . import clientflow_managed_rollout as managed
from .clientflow_fleet_review_chain import REVIEW_PINS, pinned_document, reviewed_entry_for
from .clientflow_fleet_successor_planning import matrix_sources
from .clientflow_managed_release_registry import (
    closed_managed_catalog, release_record, require_closed_managed_binding,
)
from .clientflow_qualification_summary import MACHINE_REQUIRED, FUNCTIONAL_REQUIRED
from .clientflow_release_admin_models import ClientFlowPhysicalAcceptance
from .clientflow_release_security_policy import read_release_security_policy
from .clientflow_rotation_planning import fingerprint
from .models import AuditLog

ACTION = "clientflow_machine_technical_acceptance"
ENTITY = "clientflow_machine_release"
GATES = MACHINE_REQUIRED + FUNCTIONAL_REQUIRED
MAX_AGE = 120
require = managed.require


def verified_compatibility(registry, policy):
    """Cover every eligible predecessor, not just installed or retained versions."""
    entry = reviewed_entry_for(fingerprint(registry))
    review = entry["review"]
    prior = entry["predecessor"]
    target = policy.target
    security = read_release_security_policy()
    pins = [(name, sha) for name, sha, _ in REVIEW_PINS if sha == entry["evidence_sha256"]]
    require(len(pins) == 1 and review["registry_draft"] == registry
            and review["incoming"] == target and policy.enabled is False,
            "Unreviewed release transition")
    evidence = pinned_document(*pins[0])
    pairs = evidence["matrix_pairs"]
    require(evidence["archive_report"]["matrix_pairs"] == pairs
            and evidence["archive_report"]["matrix_run_id"] == evidence["matrix_run_id"]
            and evidence["archive_report"]["candidate_approval"] ==
            release_record(registry, target["target_release_id"])["approval"],
            "Archive does not bind this matrix")
    prepared = matrix_sources(prior, target, pairs, security)
    expected = {s["target_release_id"] for r in prior["releases"] for s in [r["snapshot"]]
                if s["target_release_id"] not in prior.get("archived_qualification_ids", [])
                and s["target_release_id"] not in security["revoked_release_ids"]
                and s["target_release_sequence"] >= security["minimum_safe_release_sequence"]}
    edges = [e for e in registry["transitions"] if e["revision"] == policy.revision]
    require(expected and set(prepared) == expected
            and len(edges) == len(expected)
            and {e["source_release_id"] for e in edges} == expected
            and all(e["target_release_id"] == target["target_release_id"] for e in edges)
            and review["direct_forward_certified"] is False
            and review["ordinary_certified_sources"] == [],
            "Missing, substituted or unreviewed compatibility edge")
    return {"preparation_count": len(prepared), "source_ids": prepared,
            "matrix_run_id": evidence["matrix_run_id"], "matrix_sha256": fingerprint(pairs),
            "security_sha256": fingerprint(security), "review_sha256": entry["evidence_sha256"],
            "direct_forward_certified": False}


def require_no_human_decision(session, target):
    # A recorded refusal must never be bypassed by switching authority.
    row = session.exec(select(ClientFlowPhysicalAcceptance.id).where(
        ClientFlowPhysicalAcceptance.release_id == target["target_release_id"],
        ClientFlowPhysicalAcceptance.bundle_sha256 == target["bundle_sha256"]).limit(1)).first()
    require(row is None, "Separate human decision exists")


def closed_proposal(registry, control, policy):
    """Return a reviewable closed catalog only. This function cannot apply it."""
    managed.require_transition_security(policy)
    active = registry["active"]
    require(active["enabled"] is False and policy.enabled is False
            and active["revision"] == policy.revision == control["revision"]
            and active["source_release_id"] == policy.source["target_release_id"]
            and active["target_release_id"] == policy.target["target_release_id"]
            and require_closed_managed_binding(registry, managed.load_catalog(), control) == policy.source,
            "Closed source differs")
    rid = active["target_release_id"]
    catalog = closed_managed_catalog(registry, rid)
    proposed = {"stable_release_id": rid, "stable_bundle_sha256": policy.target["bundle_sha256"],
                "revision": policy.revision + 1, "fleet_open": False,
                "fresh_install_open": False, "cutover_enabled": False}
    require(require_closed_managed_binding(registry, catalog, proposed) == policy.target,
            "Closed target differs")
    return {"catalog": catalog, "control": proposed, "mutation_authorized": False,
            "deployment_authorized": False, "promotion_authorized": False,
            "fresh_install_authorized": False, "rollback_authorized": False}


def utc(value):
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def evidence_binding(report, *, policy, epoch, runtime, now, ci):
    """Validate the internal verifier result before retaining a minimal identity."""
    from scripts.clientflow_qualification_runtime_observer import summarize
    from scripts.clientflow_qualification_source_ci import matches_source_observation

    target = policy.target
    summary = summarize(report, runtime_commit=runtime, release=target)
    require(report["schema_version"] == 1
            and report["mode"] == "read_only_general_release_machine_qualification"
            and report["observed_at"] == now.isoformat()
            and type(report["client_id"]) is int and report["client_id"] == epoch.client_id
            and type(report["policy_revision"]) is int and report["policy_revision"] == policy.revision
            and report["technical_checks_passed"] is True and summary["all_required_checks_passed"] is True
            and len(GATES) == len(set(GATES)) == 33
            and all(summary["checks"][name] == "PASS" for name in GATES)
            and summary["recovery_observation"] == "verified"
            and fingerprint({k: v for k, v in report.items() if k != "observation_sha256"})
            == report["observation_sha256"], "Incomplete machine qualification")
    rows = {r["check"]: r for r in report["checks"]}
    require(matches_source_observation(ci, target["source_commit"])
            and rows["exact_release_source_ci"]["evidence"] == ci,
            "Unverified source CI")
    boot = rows["live_domains_same_boot"]["evidence"]["boot_id"]
    calendar = rows["calendar_scheduled_sleep_wake_reboot"]["evidence"]
    require(str(UUID(boot)) == boot == calendar["boot_id"]
            and all(calendar[k] is True for k in ("calendar_reboot_verified",
                "scheduled_sleep_verified", "kiosk_restored_verified"))
            and utc(epoch.completed_at) <= datetime.fromisoformat(calendar["sleep_at"])
            < datetime.fromisoformat(calendar["scheduled_wake_at"])
            <= datetime.fromisoformat(calendar["reboot_accepted_at"]) <= now
            and utc(epoch.completed_at) < datetime.fromisoformat(calendar["new_boot_at"]) <= now,
            "Calendar is not bound to this installation")
    proofs = rows["authenticated_recovery"]["proofs"]
    return {"client_id": epoch.client_id, "installation_epoch": epoch.id,
            "completed_at": utc(epoch.completed_at).isoformat(), "boot_id": boot,
            "calendar_sha256": fingerprint(calendar),
            "recovery_sha256": fingerprint(sorted(proofs, key=lambda x: x["deployment_id"])),
            "source_ci_run": ci["run_id"], "source_ci_attempt": ci["run_attempt"],
            "source_ci_sha256": fingerprint(ci), "gate_sources": {k: rows[k]["source"] for k in GATES}}


def previous(session, policy, scope):
    query = select(AuditLog).where(
        AuditLog.entity_type == ENTITY, AuditLog.entity_id == policy.target["target_release_sequence"],
        AuditLog.action == ACTION)
    query = query.where(AuditLog.entity_label == fingerprint(scope))
    return session.exec(query.limit(2)).one_or_none()


def _binding(identity):
    # A green re-run is verified anew. Keep the original CI attempts in
    # the audit without creating another decision for the same installation.
    return {**{k: v for k, v in identity.items() if not k.startswith("runtime_ci_")},
            "evidence": {k: v for k, v in identity["evidence"].items()
                         if not k.startswith("source_ci_")}}


def record(session, policy, identity, report, *, write, now):
    """Idempotence under the worker's serializable transaction and advisory lock."""
    from .audit import add_audit_log

    observed = datetime.fromisoformat(report["observed_at"])
    require(0 <= (now - observed).total_seconds() <= MAX_AGE, "Expired observation")
    key = fingerprint(identity)
    last = previous(session, policy, identity["scope"])
    if last is not None:
        original = last.details["identity"]
        require(last.actor_user_id is None and last.status == "success"
                and last.is_critical and last.details["identity_sha256"] == fingerprint(original)
                and _binding(original) == _binding(identity)
                and last.details["schema_version"] == 1 and last.details["gate_count"] == 33
                and all(last.details[k] is False for k in ("promotion_authorized",
                        "deployment_authorized", "human_attestation_created"))
                and last.details["decision"] == "technical_acceptance",
                "Conflicting machine decision")
        return "already_recorded", last.details["identity_sha256"]
    require(write, "Matching machine acceptance missing")
    add_audit_log(session, action=ACTION, entity_type=ENTITY,
                  entity_id=policy.target["target_release_sequence"],
                  entity_label=fingerprint(identity["scope"]), severity="critical",
                  is_critical=True, details={
                      "schema_version": 1, "decision": "technical_acceptance",
                      "identity": identity, "identity_sha256": key,
                      "gate_count": len(GATES), "observed_at": report["observed_at"],
                      "observation_sha256": report["observation_sha256"],
                      "promotion_authorized": False, "deployment_authorized": False,
                      "human_attestation_created": False})
    session.flush()
    return "recorded", key


def attempt_once():
    """Called from the existing serial maintenance slot, after a complete observation."""
    import json
    import logging
    import os
    from pathlib import Path
    import re
    import subprocess
    import sys

    logger = logging.getLogger("uvicorn.error")
    runtime = os.environ.get("RENDER_GIT_COMMIT", "")
    script = Path("/opt/display/scripts/clientflow_machine_acceptance.py")
    if not script.is_file() or not re.fullmatch("[a-f0-9]{40}", runtime):
        return
    try:
        job = subprocess.run([sys.executable, "-B", str(script), "--record"],
                             timeout=150, capture_output=True, text=True, check=False)
        if job.returncode:
            reason = job.stderr.strip()
            if not re.fullmatch("MACHINE_ACCEPTANCE_PENDING=[a-zA-Z0-9_]{1,80}", reason):
                reason = "unavailable"
            logger.info("machine_acceptance_pending runtime=%s reason=%s", runtime, reason)
            return
        result = json.loads(job.stdout)
        if result == {"state": "unchanged", "promotion_authorized": False, "deployment_authorized": False}:
            return
        require(result["state"] in ("recorded", "already_recorded")
                and re.fullmatch("[0-9a-f]{64}", result["decision_sha256"])
                and type(result["prepared_sources"]) is int and result["prepared_sources"] > 0
                and all(result[k] is False for k in ("promotion_authorized", "deployment_authorized",
                                                     "direct_forward_certified")), "Unexpected worker output")
        logger.info("machine_technical_acceptance runtime=%s state=%s decision=%s prepared_sources=%s "
                    "direct_forward_certified=false promotion_authorized=false deployment_authorized=false",
                    runtime, result["state"], result["decision_sha256"], result["prepared_sources"])
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        logger.info("machine_acceptance_pending runtime=%s reason=worker_unavailable", runtime)
