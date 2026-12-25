"""One closed transition, gated by separate shell and Git approvals.

Only the existing privileged startup peer can apply the change. The caller
owns the transaction and store lock through the final acknowledgment.
"""
from datetime import datetime

from sqlalchemy import update
from sqlmodel import select

from service1 import clientflow_closed_selection as closed
from service1 import clientflow_machine_acceptance as acceptance
from service1 import clientflow_managed_rollout as managed
from service1.audit import add_audit_log
from service1.clientflow_closed_correction_transaction import _control_row
from service1.clientflow_managed_release_registry import closed_promotion_mode
from service1.clientflow_qualification_summary import MAX_REVIEW_CLIENTS
from service1.clientflow_release_security_policy import read_release_security_policy
from service1.clientflow_rotation_planning import fingerprint
from service1.models import AuditLog

require = managed.require


def _append(session, policy, action, label, details):
    add_audit_log(session, action=action, entity_type=closed.ENTITY,
                  entity_id=policy.target["target_release_sequence"], entity_label=label,
                  severity="critical", is_critical=True, details=details)
    session.flush()


def _review(session, policy, label):
    rows = session.exec(select(AuditLog).where(
        AuditLog.entity_type == "clientflow_closed_catalog_proposal",
        AuditLog.entity_id == policy.target["target_release_sequence"],
        AuditLog.action == "clientflow_closed_catalog_proposal_reviewed",
        AuditLog.entity_label == label).limit(2)).all()
    require(len(rows) == 1 and rows[0].status == "success" and rows[0].is_critical
            and rows[0].actor_user_id is None and rows[0].details["review_sha256"] == label
            and rows[0].details["promotion_authorized"] is False, "Prior operator review required")
    return rows[0].details


def authorize(session, result, change, proposal, *, now):
    """Called after exact formal re-evaluation in the operator transaction."""
    policy = managed.current_policy()
    label = result["review_sha256"]
    replay = result["replay"]
    require(change["operator_review"] == "already_recorded" and change["review_sha256"] == label
            and proposal == result["proposal_sha256"] and result["closed_review_ready"] is True
            and result["isolated_authenticated_update_count"] == result["isolated_authenticated_recovery_count"]
            == len(result["paths"]) > 0 and datetime.fromisoformat(replay["expires_at"]) > now,
            "Prior exact review and unexpired matrix required")
    review = _review(session, policy, label)
    require(review["proposal_sha256"] == proposal and review["archive_replay"] == replay,
            "Operator review changed")
    details = {"schema_version": 1, "review_sha256": label, "proposal_sha256": proposal,
               "authority": "render_operator_closed_only", "review_event_sha256": fingerprint(review),
               "installations_sha256": result["installations_sha256"], "control": change["control"],
               "prior_control": change["prior_control"], "promotion_authorized": True,
               "deployment_authorized": False, "ordinary_distribution_authorized": False}
    prior = closed.event(session, policy, closed.AUTHORIZATION, label)
    if prior is None:
        _append(session, policy, closed.AUTHORIZATION, label, details)
    else:
        require(fingerprint(prior) == fingerprint(details), "Conflicting closed authorization")
    return {"selection": {"review_sha256": label, "proposal_sha256": proposal,
                          "authorization_sha256": fingerprint(details)},
            "catalog": change["catalog"], "ordinary_distribution_blockers": result["ordinary_distribution_blockers"],
            "control_changed": False, "deployment_authorized": False}


def _verify_dependencies(session, policy, registry, approval, review, now):
    from scripts import clientflow_formal_review as formal
    from scripts.audit_clientflow_managed_retention import installed_observation
    from scripts.clientflow_machine_acceptance import _identity

    managed.require_quiescent_release_authority(session, now=now)
    acceptance.require_no_human_decision(session, policy.target)
    scope = _identity(session, policy, review["runtime"])
    original = acceptance.previous(session, policy, scope)
    require(original is not None and original.details["identity"]["scope"] == scope,
            "Exercise boot, installation or credentials changed")
    identity = original.details["identity"]
    # Revalidate the persisted decision. This does not produce a new measurement.
    require(original.is_critical and original.actor_user_id is None and original.status == "success"
            and original.details["gate_count"] == 33 and original.details["decision"] == "technical_acceptance"
            and original.details["identity_sha256"] == fingerprint(identity) == review["decision_sha256"]
            and identity["proposal_sha256"] == approval["proposal_sha256"]
            and identity["compatibility"] == acceptance.verified_compatibility(registry, policy)
            and all(original.details[k] is False for k in ("promotion_authorized",
                "deployment_authorized", "human_attestation_created")), "Technical evidence changed")
    replay = review["archive_replay"]
    require(datetime.fromisoformat(replay["expires_at"]) > now and replay["runtime"] == review["runtime"]
            and replay["binding_sha256"] == fingerprint(formal.archive_binding(policy, registry,
                identity["compatibility"])), "Archive authority stale")
    clients = session.exec(select(managed.Client).order_by(managed.Client.id).limit(MAX_REVIEW_CLIENTS+1)).all()
    require(0 < len(clients) <= MAX_REVIEW_CLIENTS and formal.active_superadmin_count(session) > 0,
            "Client or administrator scope changed")
    installations, journals = {}, {}
    for client in clients:
        item = installed_observation(session, client, registry, now=now)
        require(item["evidence"] == "durable_installation", "Unverified installation")
        installations[client.id] = [item["release_id"], item["evidence"]]
        if item["release_id"] == policy.target["target_release_id"]:
            edge = formal.observed_edge(session, client.id, policy, now)
            if edge:
                journals[client.id] = edge
    # A transport disconnect during a server restart is not a new installation.
    require(fingerprint(installations) == approval["installations_sha256"]
            and fingerprint(journals) == review["journal_set_sha256"], "Fleet or recovery journal changed")


def apply_locked(session, selected, *, now):
    """No commit here. Any peer loss before the root commit message rolls back."""
    policy, registry, catalog = managed.current_policy(), managed.load_registry(), managed.load_catalog()
    managed.require_managed_interlocks()
    managed.require_transition_security(policy)
    conn = session.connection()
    require(conn.dialect.name == "postgresql" and policy.enabled is False and len(registry["retained_release_ids"]) == 3,
            "Expected closed PostgreSQL binding")
    current = _control_row(conn)
    mode = closed_promotion_mode(registry, catalog, current)
    label = selected["review_sha256"]
    approval = closed.event(session, policy, closed.AUTHORIZATION, label)
    require(approval is not None and fingerprint(approval) == selected["authorization_sha256"]
            and approval["review_sha256"] == label and approval["promotion_authorized"] is True
            and approval["authority"] == "render_operator_closed_only"
            and approval["ordinary_distribution_authorized"] is approval["deployment_authorized"] is False,
            "Missing exact authorization")
    before, after = approval["prior_control"], approval["control"]
    proposal = dict(catalog=catalog, control=after, mutation_authorized=False, deployment_authorized=False,
                    promotion_authorized=False, fresh_install_authorized=False, rollback_authorized=False)
    require(closed_promotion_mode(registry, catalog, before) == "pending"
            and closed_promotion_mode(registry, catalog, after) == "bound"
            and set(before) == set(after) == set(current)
            and fingerprint(proposal) == selected["proposal_sha256"] == approval["proposal_sha256"],
            "Catalog and control proposal differ")
    proof = closed.receipt(selected, registry, catalog, after)
    previous = closed.event(session, policy, closed.COMPLETION, label)
    if mode == "bound":
        require(current == after and previous == proof, "Missing matching completion")
        return proof
    require(previous is None and current == before, "Mixed promotion state")
    review = _review(session, policy, label)
    require(fingerprint(review) == approval["review_event_sha256"]
            and review["registry_sha256"] == fingerprint(registry)
            and review["security_sha256"] == fingerprint(read_release_security_policy())
            and review["proposal_sha256"] == approval["proposal_sha256"], "Review scope changed")
    _verify_dependencies(session, policy, registry, approval, review, now)
    table = managed.ClientFlowReleaseControl.__table__
    changed = conn.execute(update(table).where(table.c.id == 1, *(table.c[k] == v for k, v in before.items()))
                           .values(**after, updated_at=now.replace(tzinfo=None), updated_by_user_id=None))
    require(changed.rowcount == 1 and _control_row(conn) == after, "Closed revision compare-and-swap failed")
    _append(session, policy, closed.COMPLETION, label, proof)
    return proof
