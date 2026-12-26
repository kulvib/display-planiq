"""Reusable explicit managed update authority; no per-client pilot identity.

The bootstrap registration bridges the existing closed standard. Policy
remains disabled until recovery, admission and UI integration are accepted.
No new release may fall through to a generic legacy order.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import os
from collections.abc import Mapping

from sqlmodel import select

from .clientflow_closed_standard_1251 import require_closed_standard_control
from .clientflow_pilot_1251 import successor_snapshot
from .clientflow_pilot_1252 import candidate_snapshot
from .clientflow_managed_release_registry import (load_registry, release_record, transition_record,
    require_closed_managed_binding, closed_promotion_mode, plan_closed_promotion)
from .clientflow_release_admin_models import ClientFlowReleaseControl
from .clientflow_release_security_policy import require_centrally_eligible_release
from .clientflow_releases import load_catalog
from .clientflow_update_models import ClientFlowDeployment, ClientFlowDeploymentEvent, ClientFlowUpdateCredential
from .client_presence import load_client_presence
from .models import Client, EnrollmentToken
from .enrollment_models import ClientEnrollmentReceipt
from .system_control import active_system_command, lock_system_client

MANAGED_AUTHORITY = "managed_forward_update_v1"
MAX_ORDER_CLIENTS = 200
MAX_CONCURRENT_DEPLOYMENTS = 4
SLOT_EVENT = "managed_slot_admitted"
SCOPE_EVENT = "managed_scope_bound"


class ManagedRolloutDenied(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise ManagedRolloutDenied(reason)


@dataclass(frozen=True)
class ReleasePolicy:
    source: Mapping
    target: Mapping
    release: Mapping
    revision: int
    enabled: bool


def current_policy() -> ReleasePolicy:
    registry = load_registry()
    active = registry["active"]
    source, target = transition_record(registry, source=active["source_release_id"],
        target=active["target_release_id"], revision=active["revision"])
    # The first registration independently cross-checks the previously
    # approved immutable artifacts. Subsequent registrations use the same schema.
    if active["revision"] == 3:
        require(source["snapshot"] == successor_snapshot() and target["snapshot"] == candidate_snapshot(),
                "Bootstrap-register matcher ikke godkendte releases")
    return ReleasePolicy(source["snapshot"], target["snapshot"], target["release"],
                         active["revision"], active["enabled"])


def active_policies(primary=None):
    primary = primary or current_policy()
    registry = load_registry()
    result = [primary]
    for edge in registry["transitions"]:
        if (edge["target_release_id"] != primary.target["target_release_id"]
                or edge["revision"] != primary.revision
                or edge["source_release_id"] == primary.source["target_release_id"]):
            continue
        source, target = transition_record(registry, source=edge["source_release_id"],
            target=edge["target_release_id"], revision=edge["revision"])
        require(target["snapshot"] == primary.target, "Aktiv releasebinding er tvetydig")
        result.append(ReleasePolicy(source["snapshot"], target["snapshot"],
            target["release"], primary.revision, primary.enabled))
    return result


def source_versions(primary=None):
    return sorted(p.source["target_version"] for p in active_policies(primary))


def compatibility_projection(primary=None):
    """Registered direct transitions only; never installation or rollback authority."""
    primary = primary or current_policy()
    retained = set(load_registry()["retained_release_ids"])
    policies = sorted(active_policies(primary), key=lambda p: p.source["target_release_sequence"])
    return {
        "target_release_id": primary.target["target_release_id"],
        "revision": primary.revision,
        "deployment_authorized": False,
        "requires_reboot": primary.release["requires_reboot"] is True,
        "sources": [
            {"release_id": p.source["target_release_id"],
             "version": p.source["target_version"],
             "retained_in_registry": p.source["target_release_id"] in retained}
            for p in policies
        ],
    }


def policy_for_source(version, primary=None):
    policies = [p for p in active_policies(primary) if p.source["target_version"] == version]
    require(len(policies) == 1, "Klienten har ikke en kompatibel kildeversion")
    return policies[0]


def policy_for_client(session, client_id, primary=None):
    client = session.get(Client, client_id)
    require(client is not None, "Klient findes ikke")
    session.refresh(client)
    return policy_for_source(load_client_presence(session, client).status.agent_version, primary)


def registered_managed_target(release_id, version, sequence):
    registry = load_registry()
    targets = {edge["target_release_id"] for edge in registry["transitions"]}
    for row in registry["releases"]:
        snapshot = row["snapshot"]
        if snapshot["target_release_id"] in targets and (
                release_id == snapshot["target_release_id"] or version == snapshot["target_version"]
                or sequence == snapshot["target_release_sequence"]):
            return True
    return False


def matches_target(policy, release_id, version, sequence):
    target = policy.target
    return (release_id == target["target_release_id"] or version == target["target_version"]
            or sequence == target["target_release_sequence"])


def require_snapshot(policy, snapshot):
    require(all(type(snapshot.get(k)) is type(v) and snapshot.get(k) == v
                for k, v in policy.target.items()), "Målrelease matcher ikke godkendte bytes")


def require_control(session, policy, *, lock=False):
    require(policy.enabled is True, "Managed udrulning afventer samlet sikkerhedsaccept")
    return require_control_binding(session, policy, lock=lock)


def require_control_binding(session, policy, *, lock=False):
    """Read-only preflight can verify a closed policy without opening it."""
    query = select(ClientFlowReleaseControl).where(ClientFlowReleaseControl.id == 1)
    if lock:
        query = query.with_for_update()
    control = session.exec(query).one_or_none()
    require(control is not None, "Releasekontrol mangler")
    if lock:
        session.refresh(control)
    primary = current_policy()
    require(policy in active_policies(primary), "Releaseovergang er ikke aktiv")
    require(control.revision == primary.revision
            and control.stable_release_id == primary.source["target_release_id"]
            and control.stable_bundle_sha256 == primary.source["bundle_sha256"],
            "Releasekontrol er ændret")
    catalog = load_catalog()
    if catalog.get("managed_closed_standard") is True:
        require_managed_binding(catalog, control)
    else:
        require(require_closed_standard_control(catalog, control.model_dump()) == "bound",
                "Eksakt standardbinding mangler")
    require_transition_security(policy)
    return control


def require_transition_security(policy):
    for snapshot in (policy.source, policy.target):
        require_centrally_eligible_release(release_id=snapshot["target_release_id"],
                                          release_sequence=snapshot["target_release_sequence"])
    require(policy.target["target_release_sequence"] > policy.source["target_release_sequence"],
            "Kun fremadrettet opdatering")


def require_managed_interlocks():
    from .clientflow_pilot_1250 import CONFLICTING_FLAGS
    require(os.environ.get("CLIENTFLOW_FRESH_INSTALL_SUSPENDED") == "1"
            and os.environ.get("CLIENTFLOW_SIGNED_ROLLBACK_ENABLED", "false").strip().lower() == "false"
            and not any(os.environ.get(flag) for flag in CONFLICTING_FLAGS),
            "Lukkede installation- og rollback-interlocks mangler")


def require_managed_binding(catalog, control):
    require_managed_interlocks()
    snapshot = require_closed_managed_binding(load_registry(), catalog, control.model_dump())
    require_centrally_eligible_release(release_id=snapshot["target_release_id"],
        release_sequence=snapshot["target_release_sequence"])
    return snapshot


def review_activation(session):
    """Read-only preflight for the reviewed registry flag change.

    No mutation, no order and no offline-client dependency attestation.
    Rotation must have its independent dependency proof before this review.
    """
    from .clientflow_deployments import unacknowledged_recovery_failure
    policy = current_policy()
    require(policy.enabled is False, "Aktiveringsreview kræver lukket politik")
    control = require_control_binding(session, policy)
    from .clientflow_rollback_reentry import require_reentry, reviewed_pairs
    from .clientflow_release_security_policy import read_release_security_policy
    pairs = reviewed_pairs()
    if pairs:
        require_reentry(load_registry(), security_policy=read_release_security_policy(), pairs=pairs)
    require(session.exec(select(ClientFlowDeployment.id).where(
        ClientFlowDeployment.completed_at.is_(None)).limit(1)).first() is None,
        "Aktive deployments forhindrer aktivering")
    artifact = require_store(policy)
    clients = session.exec(select(Client).where(Client.deleted_at.is_(None))
        .order_by(Client.id).limit(1001)).all()
    require(len(clients) <= 1000, "Klientinventar overstiger reviewgrænse")
    eligible = []
    blocked = []
    for client in clients:
        require(unacknowledged_recovery_failure(session, client_id=client.id) is None,
                "Uafklaret klientrecovery forhindrer aktivering")
        try:
            candidate = policy_for_client(session, client.id, policy)
            require_client(session, client.id, candidate, lock=False)
        except (ValueError, RuntimeError, OSError):
            blocked.append(client.id)
            continue
        eligible.append(client.id)
    require(bool(eligible), "Ingen verificeret kompatibel klient")
    return {"revision": control.revision, "stable_release_id": control.stable_release_id,
        "target_release_id": artifact["target_release_id"], "bundle_sha256": artifact["bundle_sha256"],
        "retained_release_ids": load_registry()["retained_release_ids"],
        "eligible_client_ids": eligible, "blocked_client_ids": blocked,
        "store_verified": True, "policy_enabled": False, "deployment_authorized": False,
        "fresh_install_authorized": False, "rollback_authorized": False,
        "offline_local_dependency_attested": False}


def require_quiescent_release_authority(session, *, now, batch=False):
    """No outstanding deployment, install, legacy wave or rollback authority."""
    from sqlalchemy import exists
    from .clientflow_release_admin_models import ClientFlowRolloutTarget, ClientFlowRolloutWave
    from .clientflow_update_models import ClientFlowUpdateProvisioningToken
    from .clientflow_rollback_models import ClientFlowRollbackPermit
    from .clientflow_deployments import utcnow
    from .client_domain_models import ClientCommand
    from .system_control import SYSTEM_DOMAIN, SYSTEM_ACTIVE_STATUSES
    from .clientflow_retention_reservation import require_no_pending
    require_no_pending(session)
    now = now.replace(tzinfo=None)
    acknowledgement = exists(select(ClientFlowDeploymentEvent.id).where(
        ClientFlowDeploymentEvent.deployment_id == ClientFlowDeployment.id,
        ClientFlowDeploymentEvent.event_type == "operator_recovery_acknowledged"))
    checks = [
        (select(ClientFlowDeployment.id).where(ClientFlowDeployment.completed_at.is_(None)),
         "Aktive deployments forhindrer promovering"),
        (select(ClientFlowDeployment.id).where(ClientFlowDeployment.state == "recovery_failed",
             ~acknowledgement), "Uafklaret recovery forhindrer promovering"),
        (select(EnrollmentToken.id).where(EnrollmentToken.used_at.is_(None),
             EnrollmentToken.revoked_at.is_(None), EnrollmentToken.expires_at > now), "Aktiv enrollment"),
        (select(ClientEnrollmentReceipt.install_id).where(ClientEnrollmentReceipt.completed_at.is_(None),
             ClientEnrollmentReceipt.expires_at > now), "Uafsluttet enrollment"),
        (select(ClientFlowUpdateProvisioningToken.id).where(ClientFlowUpdateProvisioningToken.used_at.is_(None),
             ClientFlowUpdateProvisioningToken.revoked_at.is_(None),
             ClientFlowUpdateProvisioningToken.expires_at > now), "Aktiv provisioning"),
        (select(ClientFlowRollbackPermit.id).where(ClientFlowRollbackPermit.state == "issued",
             ClientFlowRollbackPermit.expires_at > now), "Aktiv rollback-tilladelse"),
        (select(ClientFlowRolloutTarget.id).where(ClientFlowRolloutTarget.state.in_(["approved", "consumed"])),
         "Historisk rollout-autoritet"),
        (select(ClientFlowRolloutWave.id).where(ClientFlowRolloutWave.state.in_(["approved", "running"])),
         "Aktiv historisk rollout"),
        (select(ClientFlowRolloutWave.id).where(ClientFlowRolloutWave.state.in_(["draft", "paused"]),
             ClientFlowRolloutWave.expires_at > now), "Uafsluttet historisk rollout"),
        (select(ClientCommand.id).where(ClientCommand.domain == SYSTEM_DOMAIN,
             ClientCommand.status.in_(tuple(SYSTEM_ACTIVE_STATUSES)), ClientCommand.expires_at > utcnow()),
         "Aktiv System-handling"),
    ]
    if batch:
        # One statement for the ten negative predicates on the locked
        # coordinated path. EXISTS stops at the first blocker per predicate.
        # Keep the original denial order, retention check and recovery audit.
        flags = session.exec(select(*(query.exists() for query, _ in checks))).one()
        for blocked, (_, reason) in zip(flags, checks, strict=True):
            require(blocked is False, reason)
    else:
        for query, reason in checks:
            require(session.exec(query.limit(1)).first() is None, reason)
    from .clientflow_local_repair import require_completed
    failures = session.exec(select(ClientFlowDeployment).where(
        ClientFlowDeployment.state == "recovery_failed").limit(1001)).all()
    require(len(failures) <= 1000, "Recoveryhistorik kræver sikker afklaring")
    for failure in failures:
        if is_managed(failure):
            require_completed(session, failure)


def require_physical_target(session, client_id, policy):
    from .clientflow_deployments import unacknowledged_recovery_failure, active_deployment
    client = session.get(Client, client_id)
    require(client is not None and client.status == "approved" and client.deleted_at is None,
            "Fysisk accepteret klient mangler")
    session.refresh(client)
    require(client.ubuntu_version in policy.release["ubuntu_compatibility"]["certified_versions"],
            "Fysisk klient har ikke certificeret platform")
    require(active_deployment(session, client_id=client.id) is None
            and active_system_command(session, client.id) is None
            and unacknowledged_recovery_failure(session, client_id=client.id) is None,
            "Fysisk klient har uafklaret deployment eller systemhandling")
    presence = load_client_presence(session, client).status
    require(presence.is_online and presence.agent_version == policy.target["target_version"],
            "Fysisk klient rapporterer ikke accepteret version")
    require_target_evidence(session, client, policy)
    return client


def record_physical_acceptance(session, *, client_id, tester_id, reviewer_id, expected_revision,
                               expected_release_id, expected_bundle_sha256, pilot_reference,
                               recovery_reference, now, approval_mode="independent", recovery_deployment_id=None):
    """Reviewed human attestation, not an automated physical/recovery proof."""
    from uuid import uuid4
    from .models import User
    from .audit import add_audit_log
    from .clientflow_release_admin_models import ClientFlowPhysicalAcceptance
    from .clientflow_release_governance_policy import physical_evidence_payload
    policy = current_policy()
    require(policy.enabled is False and expected_revision == policy.revision
            and expected_release_id == policy.target["target_release_id"]
            and expected_bundle_sha256 == policy.target["bundle_sha256"],
            "Accept kræver lukket eksakt releasepolitik")
    for actor_id in (tester_id, reviewer_id):
        actor = session.get(User, actor_id)
        require(actor is not None and actor.is_superadmin is True and actor.is_active is True,
                "Fysisk accept kræver aktive superadministratorer")
    evidence = physical_evidence_payload(client_id=client_id, release_id=expected_release_id,
        bundle_sha256=expected_bundle_sha256, tested_by_user_id=tester_id,
        reviewer_user_id=reviewer_id, observed_version=policy.target["target_version"],
        pilot_reference=pilot_reference, recovery_reference=recovery_reference,
        approval_mode=approval_mode)
    require_store(policy)
    lock_system_client(session, client_id)
    require_control_binding(session, policy, lock=True)
    require_physical_target(session, client_id, policy)
    from .clientflow_qualification_evidence import require_selected_recovery
    evidence["machine_recovery"] = require_selected_recovery(
        session, client_id, policy, recovery_deployment_id)
    require(session.exec(select(ClientFlowPhysicalAcceptance.id).where(
        ClientFlowPhysicalAcceptance.release_id == expected_release_id,
        ClientFlowPhysicalAcceptance.bundle_sha256 == expected_bundle_sha256).limit(1)).first() is None,
        "Fysisk accept er allerede registreret")
    row = ClientFlowPhysicalAcceptance(id=str(uuid4()), release_id=expected_release_id,
        bundle_sha256=expected_bundle_sha256, client_id=client_id, actor_user_id=reviewer_id,
        decision="accepted", evidence=evidence, created_at=now.replace(tzinfo=None))
    session.add(row)
    add_audit_log(session, action="clientflow_managed_physical_acceptance",
        actor=session.get(User, reviewer_id), entity_type="clientflow_physical_acceptance",
        entity_id=client_id, entity_label=expected_release_id, severity="critical", is_critical=True,
        details={"acceptance_id": row.id, "policy_revision": policy.revision, **evidence,
                 "human_attestation": True, "deployment_authorized": False})
    session.flush()
    return row


def review_promotion(session, *, now, lock=False):
    """Read-only proposal, or a repeatable dependency check under apply locks."""
    from .clientflow_release_admin_models import ClientFlowPhysicalAcceptance
    policy = current_policy()
    require(policy.enabled is False, "Luk nye bestillinger før promovering")
    if lock:
        # Match the order path: sorted client locks, then singleton control.
        ids = session.exec(select(Client.id).order_by(Client.id).limit(1001)).all()
        require(len(ids) <= 1000, "Klientinventar overstiger reviewgrænse")
        for client_id in ids:
            lock_system_client(session, client_id)
    query = select(ClientFlowReleaseControl).where(ClientFlowReleaseControl.id == 1)
    if lock:
        query = query.with_for_update()
    control = session.exec(query).one_or_none()
    require(control is not None, "Releasekontrol mangler")
    if lock:
        session.refresh(control)
        require(session.exec(select(Client.id).order_by(Client.id).limit(1001)).all() == ids,
                "Klientinventar ændret")
    catalog = load_catalog()
    registry = load_registry()
    require_managed_interlocks()
    control_snapshot = control.model_dump()
    mode = "source"
    if catalog.get("managed_closed_standard") is True and catalog.get("catalog_sequence") == policy.target["target_release_sequence"]:
        mode = closed_promotion_mode(registry, catalog, control_snapshot)
    else:
        require_control_binding(session, policy)
    require_quiescent_release_authority(session, now=now)
    rows = session.exec(select(ClientFlowPhysicalAcceptance).where(
        ClientFlowPhysicalAcceptance.release_id == policy.target["target_release_id"],
        ClientFlowPhysicalAcceptance.bundle_sha256 == policy.target["bundle_sha256"]).limit(2)).all()
    require(len(rows) == 1, "Entydig fysisk accept mangler")
    acceptance = rows[0]
    require_physical_target(session, acceptance.client_id, policy)
    from .clientflow_qualification_evidence import require_acceptance_recovery
    recovery_proof = require_acceptance_recovery(session, acceptance, policy)
    for snapshot in (policy.source, policy.target):
        require_centrally_eligible_release(release_id=snapshot["target_release_id"],
                                          release_sequence=snapshot["target_release_sequence"])
    if mode == "bound":
        # Reconstruct only the exact prior closed binding for idempotent review.
        control_snapshot = {**control_snapshot, "stable_release_id": policy.source["target_release_id"],
            "stable_bundle_sha256": policy.source["bundle_sha256"], "revision": policy.revision}
    result = plan_closed_promotion(registry, control_snapshot, acceptance.model_dump(), now=now)
    require_store(policy)
    return {**result, "verified_artifact_store": True, "mode": mode,
            "database_dependencies_verified": True, "machine_recovery": recovery_proof}


def apply_closed_promotion(session, *, now, expected_acceptance_id, expected_revision):
    """Operator-only, explicit Git catalog first, no filesystem mutation."""
    from .audit import add_audit_log
    result = review_promotion(session, now=now, lock=True)
    require(result["mode"] in {"pending", "bound"}, "Git-reviewet målkatalog skal være aktivt")
    require(result["physical_acceptance_id"] == expected_acceptance_id
            and result["control"]["revision"] == expected_revision,
            "Promoveringsaccept eller revision er ændret")
    require(load_catalog() == result["catalog"], "Aktivt katalog matcher ikke promoveringsforslag")
    if result["mode"] == "bound":
        return {**result, "control_changed": False}
    control = session.get(ClientFlowReleaseControl, 1)
    for key, value in result["control"].items():
        setattr(control, key, value)
    control.updated_at = now.replace(tzinfo=None)
    control.updated_by_user_id = None
    require_managed_binding(load_catalog(), control)
    session.add(control)
    add_audit_log(session, action="clientflow_managed_closed_standard_promoted",
        entity_type="clientflow_release_control", entity_id=1,
        entity_label=control.stable_release_id, severity="critical", is_critical=True,
        details={"authority": "render_operator_shell", "acceptance_id": expected_acceptance_id,
                 **result["control"], "deployment_authorized": False, "fresh_install_authorized": False})
    session.flush()
    return {**result, "control_changed": True}


def require_store(policy):
    from .clientflow_release_artifacts import _artifact_root
    from .clientflow_releases import deployment_release_snapshot
    registry = load_registry()
    ids = registry["retained_release_ids"]
    root = _artifact_root()
    names = {path.name for path in root.iterdir()
             if path.name.startswith("clientflow-") and path.name.endswith(".tar")}
    require(names == {rid + ".tar" for rid in ids}, "Eksakt registreret lager mangler")
    for rid in ids:
        record = release_record(registry, rid)
        release, expected = record["release"], record["snapshot"]
        actual = {**deployment_release_snapshot(release),
                  "target_version": release["version"], "target_release_sequence": release["release_sequence"]}
        require(actual == expected, "Lagerets artifact matcher ikke godkendelse")
    target = release_record(registry, policy.target["target_release_id"])["snapshot"]
    require_snapshot(policy, target)
    return target


def select_targets(policy, targets):
    ids = set()
    require(1 <= len(targets) <= MAX_ORDER_CLIENTS, f"Vælg 1–{MAX_ORDER_CLIENTS} klienter")
    for target in targets:
        require(type(target.client_id) is int and target.client_id > 0 and target.client_id not in ids,
                "Ugyldigt eller dubleret klient-ID")
        policy_for_source(target.expected_source_version, policy)
        ids.add(target.client_id)
    return sorted(targets, key=lambda target: target.client_id)


def latest_order(session, client_id):
    return session.exec(select(ClientFlowDeployment).where(ClientFlowDeployment.client_id == client_id)
        .order_by(ClientFlowDeployment.requested_at.desc(), ClientFlowDeployment.id.desc()).limit(1)).first()


def _credential_event(session, deployment, event_type):
    """Historical signed evidence stays valid across ordinary key rotation."""
    rows = session.exec(select(ClientFlowDeploymentEvent).where(
        ClientFlowDeploymentEvent.deployment_id == deployment.id,
        ClientFlowDeploymentEvent.event_type == event_type).limit(2)).all()
    require(len(rows) == 1 and rows[0].credential_id is not None,
            "Entydigt updater-bevis mangler")
    credential = session.get(ClientFlowUpdateCredential, rows[0].credential_id)
    require(credential is not None and credential.client_id == deployment.client_id,
            "Updater-bevis matcher ikke klient")
    # For machine orders, historical evidence must also match the immutable
    # order-time identity. Revocation after completion does not erase history.
    if isinstance(deployment, ClientFlowDeployment) and deployment.requested_by_user_id is None and is_managed(deployment):
        from .clientflow_machine_install import require_bound_credential
        require_bound_credential(session, deployment, rows[0].credential_id)
    return rows[0]


def require_restored_source(session, deployment, policy):
    """Terminal failure is not by itself proof of a restored installation."""
    historical = historical_order_policy(session, deployment)
    require(historical.source == policy.source, "Recovery gendanner ikke forventet kilde")
    policy = historical
    require(deployment.completed_at is not None, "Deployment er ikke afsluttet")
    if deployment.state in {"failed", "cancelled"}:
        # Backend state machine only allows these before activation.
        return
    if deployment.state == "recovery_failed":
        from .clientflow_local_repair import require_completed
        require_completed(session, deployment)
        return  # installation proof only; not automatic recovery qualification
    require(deployment.state == "rolled_back", "Genopretning er ikke verificeret")
    start = _credential_event(session, deployment, "rollback_started")
    finish = _credential_event(session, deployment, "rolled_back")
    for event in (start, finish):
        require(event.payload.get("failed_release_id") == policy.target["target_release_id"]
                and event.payload.get("restored_release_id") == policy.source["target_release_id"],
                f"Recovery matcher ikke autoriseret forgænger {policy.source['target_release_id']}")
    require(start.credential_id == finish.credential_id, "Recovery-identitet er ændret")


def require_source_evidence(session, client, policy, *, exclude_deployment_id=None, check_forward_highwater=True):
    from .native_rdp_admission import matches_completed_update, matches_completed_enrollment
    # Inspect only the bounded tail through the newest success. Never skip
    # ambiguous or failed recovery to select an older convenient success.
    query = select(ClientFlowDeployment).where(ClientFlowDeployment.client_id == client.id)
    if exclude_deployment_id is not None:
        query = query.where(ClientFlowDeployment.id != exclude_deployment_id)
    history = session.exec(query.order_by(
        ClientFlowDeployment.requested_at.desc(), ClientFlowDeployment.id.desc()).limit(101)).all()
    for row in history:
        if row.state == "succeeded":
            from .clientflow_managed_rollback_closure import installation_after
            rollback = installation_after(session,row)
            if rollback is not None:
                require(rollback["snapshot"] == policy.source,
                        "Kilderelease matcher ikke afsluttet rollback")
                if check_forward_highwater:
                    sequence = policy.target["target_release_sequence"]
                    if sequence == rollback["highest_release_sequence"]:
                        from .clientflow_forward_reinstall import review_order
                        return review_order(session, client, row, policy)
                    require(sequence > rollback["highest_release_sequence"],
                            "Fremadrettet release skal overstige rollback high-water")
                return
            require(row.allow_downgrade is False and matches_completed_update(
                row, client_id=client.id, artifact=dict(policy.source)),
                "Kilderelease mangler verificeret deployment")
            if is_managed(row):
                require_success_evidence(session, row, historical_order_policy(session, row))
            return
        require_restored_source(session, row, policy)
    require(len(history) < 101, "Deploymenthistorik kræver sikker afklaring")
    token = session.get(EnrollmentToken, client.enrollment_token_id) if client.enrollment_token_id is not None else None
    receipts = session.exec(select(ClientEnrollmentReceipt).where(
        ClientEnrollmentReceipt.client_id == client.id).limit(2)).all()
    require(len(receipts) == 1 and matches_completed_enrollment(
        token, receipts[0], client=client, artifact=dict(policy.source)), "Kilderelease mangler installationsbevis")


def require_installed_evidence(session, client, snapshot):
    policy = current_policy()
    require_source_evidence(session, client, replace(policy, source=snapshot),check_forward_highwater=False)


def registered_runtime_record(client, version, *, expected=None):
    """Runtime admission verifies immutable identity, not availability of a TAR."""
    registry = load_registry()
    rows = [row for row in registry["releases"]
            if row["snapshot"]["target_version"] == version]
    require(len(rows) == 1, "Entydig registreret runtime mangler")
    record = rows[0]
    snapshot = record["snapshot"]
    require(expected is None or snapshot == expected, "Runtime matcher ikke registreret identitet")
    require(client.ubuntu_version in record["release"]["ubuntu_compatibility"]["certified_versions"],
            "Ikke certificeret platform")
    require_centrally_eligible_release(release_id=snapshot["target_release_id"],
        release_sequence=snapshot["target_release_sequence"])
    return record


def require_target_evidence(session, client, policy):
    from .native_rdp_admission import matches_completed_update
    latest = latest_order(session, client.id)
    if latest is not None and latest.state == "succeeded":
        from .clientflow_managed_rollback_closure import installation_after
        rollback = installation_after(session,latest)
        if rollback is not None:
            require(rollback["snapshot"]==policy.target,"Målrelease matcher ikke afsluttet rollback")
            return
    if latest is not None and latest.state == "rolled_back":
        from .clientflow_qualification_evidence import require_restored_target_tail
        require_restored_target_tail(session, client, latest, policy)
        return
    if latest is not None and latest.state == "recovery_failed":
        # A finalized local repair may restore an already installed target.
        # The complete history still has to reach its original signed success.
        require_installed_evidence(session, client, policy.target)
        return
    require(matches_completed_update(latest, client_id=client.id, artifact=dict(policy.target)),
            "Målrelease mangler verificeret deployment")
    historical = historical_order_policy(session, latest)
    require(historical.target == policy.target, "Målrelease matcher ikke historisk bevis")
    require_success_evidence(session, latest, historical)


def require_success_evidence(session, latest, policy):
    require(latest.observed_previous_release_id == policy.source["target_release_id"],
            "Målrelease mangler eksakt forgænger")
    event = _credential_event(session, latest, "succeeded")
    require(event.payload.get("observed_release_id") == policy.target["target_release_id"]
            and type(event.payload.get("observed_release_sequence")) is int
            and event.payload["observed_release_sequence"] == policy.target["target_release_sequence"]
            and event.payload.get("observed_previous_release_id") == policy.source["target_release_id"],
            "Målrelease mangler signeret resultatbevis")


def require_client(session, client_id, policy, *, lock=True, queue_offline=False):
    from .clientflow_deployments import active_deployment, unacknowledged_recovery_failure
    from .clientflow_retention_reservation import require_no_pending
    require_no_pending(session, client_id=client_id)
    if policy.enabled:
        from .clientflow_distribution_seals import require_supported_preparation
        require_supported_preparation(policy)
    require_transition_security(policy)
    client = session.get(Client, client_id)
    require(client is not None, "Klient findes ikke")
    session.refresh(client)
    require(client.status == "approved" and client.deleted_at is None, "Klient er ikke godkendt")
    require(client.ubuntu_version in policy.release["ubuntu_compatibility"]["certified_versions"],
            "Klienten mangler certificeret Ubuntu-version")
    presence = load_client_presence(session, client).status
    if queue_offline is True and presence.is_online is False:
        # Only a durable waiting order. The authenticated slot claim below
        # still needs a fresh matching online Status agent and valid source.
        require(lock is True and policy.enabled is True and presence.agent_version in
                (None, policy.source["target_version"]), "Modstridende offlineversion")
        registered_runtime_record(client, policy.source["target_version"], expected=policy.source)
    else:
        require(presence.is_online and presence.agent_version == policy.source["target_version"],
                "Frisk kompatibel Status-version mangler")
    credentials = session.exec(select(ClientFlowUpdateCredential.id).where(
        ClientFlowUpdateCredential.client_id == client_id,
        ClientFlowUpdateCredential.revoked_at.is_(None)).limit(2)).all()
    require(len(credentials) == 1, "Entydig Update-identitet mangler")
    require(active_system_command(session, client_id) is None
            and active_deployment(session, client_id=client_id, for_update=lock) is None
            and unacknowledged_recovery_failure(session, client_id=client_id) is None,
            "Aktiv System-handling, deployment eller uafklaret recovery")
    require_source_evidence(session, client, policy)
    return client


def authorization_payload(policy):
    return {"authority": MANAGED_AUTHORITY, "source": dict(policy.source),
            "target": dict(policy.target), "policy_revision": policy.revision}


def authorize_creation(session, *, snapshot, client_id, requested_by_user_id, allow_downgrade, authority,
                       expected_source_version=None, expected_organization_id=None, machine_context=None,
                       queue_offline=False):
    require(queue_offline is False or (queue_offline is True and authority == MANAGED_AUTHORITY
            and machine_context is None and type(requested_by_user_id) is int and requested_by_user_id > 0),
            "Kun en almindelig, godkendt bestilling kan vente offline")
    from . import clientflow_machine_install as machine
    if authority == machine.AUTHORITY:
        return machine.require_creation(session, snapshot=snapshot, client_id=client_id,
            requested_by_user_id=requested_by_user_id, allow_downgrade=allow_downgrade,
            expected_source_version=expected_source_version,
            expected_organization_id=expected_organization_id, machine_context=machine_context)
    if authority == machine.REINSTALL_AUTHORITY:
        return machine.require_reinstall_creation(session, snapshot=snapshot, client_id=client_id,
            requested_by_user_id=requested_by_user_id, allow_downgrade=allow_downgrade,
            expected_source_version=expected_source_version,
            expected_organization_id=expected_organization_id, machine_context=machine_context)
    require(machine_context is None, "Machine context cannot authorize a human order")
    from .clientflow_qualification_planning import QUALIFICATION_AUTHORITY
    if authority == QUALIFICATION_AUTHORITY:
        from .clientflow_qualification_authority import require_creation
        return require_creation(session, snapshot=snapshot, client_id=client_id,
            requested_by_user_id=requested_by_user_id, allow_downgrade=allow_downgrade,
            expected_source_version=expected_source_version,
            expected_organization_id=expected_organization_id)
    policy = current_policy()
    managed = registered_managed_target(snapshot["target_release_id"], snapshot["target_version"],
                                        snapshot["target_release_sequence"])
    if not managed:
        require(authority is None and expected_source_version is None and expected_organization_id is None,
                "Managed autorisation matcher ikke releaseidentitet")
        return None
    require(authority == MANAGED_AUTHORITY and type(requested_by_user_id) is int
            and requested_by_user_id > 0 and allow_downgrade is False, "Særskilt managed bestilling kræves")
    require_snapshot(policy, snapshot)
    lock_system_client(session, client_id)
    require_control(session, policy, lock=True)
    policy = policy_for_source(expected_source_version, policy)
    if queue_offline:
        client = require_client(session, client_id, policy, queue_offline=True)
    else:
        client = require_client(session, client_id, policy)
    require((expected_organization_id is None or (type(expected_organization_id) is int and expected_organization_id > 0))
            and client.organization_id == expected_organization_id, "Bestillingens organisation er ændret")
    result = authorization_payload(policy)
    from . import clientflow_forward_reinstall as reinstall
    if reinstall.REINSTALL_PROTOCOL_RELEASED is True:
        evidence = require_source_evidence(session, client, policy)
        if evidence is not None:
            result[reinstall.ORDER_FIELD] = evidence
    return result


def require_order_evidence(session, deployment, policy):
    require(deployment.allow_downgrade is False, "Ugyldig managed bestilling")
    require_snapshot(policy, {key: getattr(deployment, key, None) for key in policy.target})
    events = session.exec(select(ClientFlowDeploymentEvent).where(
        ClientFlowDeploymentEvent.deployment_id == deployment.id,
        ClientFlowDeploymentEvent.event_type == "managed_forward_authorized").limit(2)).all()
    require(len(events) == 1 and events[0].credential_id is None
            and isinstance(events[0].payload, dict), "Managed autorisationsbevis mangler")
    from . import clientflow_forward_reinstall as reinstall
    payload = dict(events[0].payload)
    from . import clientflow_machine_install as machine
    if machine.ORDER_FIELD in payload:
        machine.validate_binding(payload.pop(machine.ORDER_FIELD), deployment, policy,
            reinstall_binding=payload.get(reinstall.ORDER_FIELD))
    else:
        require(type(deployment.requested_by_user_id) is int and deployment.requested_by_user_id > 0,
                "Ugyldig managed bestilling")
    if reinstall.ORDER_FIELD in payload:
        reinstall.validate_order_binding(payload.pop(reinstall.ORDER_FIELD), policy)
    require(payload == authorization_payload(policy), "Managed autorisationsbevis mangler")


def historical_order_policy(session, deployment):
    events = _events(session, deployment.id, "managed_forward_authorized")
    require(len(events) == 1 and events[0].credential_id is None, "Historisk autorisationsbevis mangler")
    payload = events[0].payload
    require(isinstance(payload, dict) and isinstance(payload.get("source"), dict)
            and isinstance(payload.get("target"), dict), "Ugyldigt historisk autorisationsbevis")
    source, target = transition_record(load_registry(),
        source=payload["source"].get("target_release_id"),
        target=payload["target"].get("target_release_id"), revision=payload.get("policy_revision"))
    policy = ReleasePolicy(source["snapshot"], target["snapshot"], target["release"],
        payload["policy_revision"], False)
    require_order_evidence(session, deployment, policy)
    return policy


def require_observation(session, deployment, event_type, payload):
    policy = historical_order_policy(session, deployment)
    if event_type == "succeeded":
        require(payload.get("observed_release_id") == policy.target["target_release_id"]
                and type(payload.get("observed_release_sequence")) is int
                and payload["observed_release_sequence"] == policy.target["target_release_sequence"]
                and payload.get("observed_previous_release_id") == policy.source["target_release_id"],
                f"Success matcher ikke autoriseret forgænger {policy.source['target_release_id']}")
    elif event_type in {"rollback_started", "rolled_back"}:
        require(payload.get("failed_release_id") == policy.target["target_release_id"]
                and payload.get("restored_release_id") == policy.source["target_release_id"],
                f"Recovery matcher ikke autoriseret forgænger {policy.source['target_release_id']}")
    elif event_type == "health_check_started":
        require(payload.get("release_id") == policy.target["target_release_id"],
                "Health-check matcher ikke autoriseret release")


def is_managed(deployment, policy=None):
    return registered_managed_target(deployment.target_release_id, deployment.target_version,
                                     deployment.target_release_sequence)


def _events(session, deployment_id, event_type):
    return session.exec(select(ClientFlowDeploymentEvent).where(
        ClientFlowDeploymentEvent.deployment_id == deployment_id,
        ClientFlowDeploymentEvent.event_type == event_type).limit(2)).all()


def require_scope_binding(session, deployment, client=None):
    if client is None:
        client = session.get(Client, deployment.client_id)
    require(client is not None, "Klient findes ikke")
    session.refresh(client)
    require(client.status == "approved" and client.deleted_at is None,
            "Klient er ikke godkendt")
    scopes = _events(session, deployment.id, SCOPE_EVENT)
    require(len(scopes) == 1 and scopes[0].credential_id is None
            and scopes[0].payload == {"organization_id": client.organization_id},
            "Klientens organisation er ændret")


def has_slot(session, deployment):
    rows = _events(session, deployment.id, SLOT_EVENT)
    if not rows:
        return False
    require(len(rows) == 1 and rows[0].credential_id is None
            and rows[0].payload == {"authority": MANAGED_AUTHORITY}, "Ugyldigt købevis")
    return True


def require_slot(session, deployment):
    if is_managed(deployment):
        require(has_slot(session, deployment), "Deployment afventer udrulningskø")


def queue_has_capacity(session):
    from sqlalchemy import exists, or_
    admitted = exists(select(ClientFlowDeploymentEvent.id).where(
        ClientFlowDeploymentEvent.deployment_id == ClientFlowDeployment.id,
        ClientFlowDeploymentEvent.event_type == SLOT_EVENT))
    busy = session.exec(select(ClientFlowDeployment.id).where(
        ClientFlowDeployment.completed_at.is_(None),
        or_(ClientFlowDeployment.state != "authorized", admitted))
        .limit(MAX_CONCURRENT_DEPLOYMENTS)).all()
    return len(busy) < MAX_CONCURRENT_DEPLOYMENTS


def admit_queued_deployment(session, deployment, credential_id):
    """Claim on authenticated updater demand, never on a background timer.

    Existing active rows are durable queue entries. A server-owned event reserves
    a slot until terminal completion. A lost connection never releases a slot
    automatically: activation may already be running on the host.
    """
    from .clientflow_deployments import append_event, deployment_for_update
    policy = current_policy()
    if not is_managed(deployment, policy):
        return True
    if deployment.requested_by_user_id is None:
        from .clientflow_machine_install import visible_to_updater
        require_credential(session, deployment, credential_id)
        return visible_to_updater(session, deployment, credential_id)
    from .clientflow_qualification_authority import marker, visible_to_updater
    if marker(session, deployment) is not None:
        require_credential(session, deployment, credential_id)
        return deployment.completed_at is None and visible_to_updater(session, deployment, credential_id)
    if has_slot(session, deployment):
        # Recovery/reporting must remain possible if new orders are suspended.
        historical_order_policy(session, deployment)
        require_credential(session, deployment, credential_id)
        return deployment.completed_at is None
    # Cheap optimistic capacity check avoids locking the control row on every
    # waiting updater poll. Repeat under the singleton lock before admission.
    if not queue_has_capacity(session):
        return False
    lock_system_client(session, deployment.client_id)
    require_control(session, policy, lock=True)
    deployment = deployment_for_update(session, deployment.id)
    session.refresh(deployment)
    if deployment.completed_at is not None:
        return False
    historical = historical_order_policy(session, deployment)
    policy = policy_for_source(historical.source["target_version"], policy)
    require_transition_security(policy)
    require_order_evidence(session, deployment, policy)
    require_credential(session, deployment, credential_id)
    if has_slot(session, deployment):
        return True
    require(deployment.state == "authorized", "Manglende købevis for aktiv deployment")
    client = session.get(Client, deployment.client_id)
    require_scope_binding(session, deployment, client)
    # A previously admitted deployment follows the recovery path above.
    # Only an unclaimed, human-authorized request can expire on reconnect.
    from .clientflow_distribution_fleet import order_window
    from .clientflow_deployments import utcnow
    if not order_window(session, deployment, now=utcnow()):
        return False
    from .clientflow_distribution_seals import require_supported_preparation
    require_supported_preparation(policy)
    from .clientflow_retention_reservation import require_no_pending
    require_no_pending(session, client_id=deployment.client_id)
    if active_system_command(session, deployment.client_id) is not None:
        return False
    presence = load_client_presence(session, client).status
    if (not presence.is_online or presence.agent_version != policy.source["target_version"]
            or client.ubuntu_version not in policy.release["ubuntu_compatibility"]["certified_versions"]):
        return False
    if not queue_has_capacity(session):
        return False
    evidence = require_source_evidence(session, client, policy, exclude_deployment_id=deployment.id)
    from .clientflow_forward_reinstall import require_bound_source
    require_bound_source(session, deployment, policy, client=client,
                         credential_id=credential_id, evidence=evidence)
    append_event(session, deployment_id=deployment.id, event_type=SLOT_EVENT,
                 payload={"authority": MANAGED_AUTHORITY})
    session.flush()
    return True


def require_access(session, deployment):
    policy = current_policy()
    if not is_managed(deployment, policy):
        return
    if deployment.requested_by_user_id is None:
        from .clientflow_machine_install import require_access as machine_access
        machine_access(session, deployment)
        return
    from .clientflow_qualification_authority import marker, require_access as qualification_access
    qualified = marker(session, deployment)
    if qualified is not None:
        qualification_access(session, deployment, qualified)
        return
    require_control(session, policy)
    historical = historical_order_policy(session, deployment)
    policy = policy_for_source(historical.source["target_version"], policy)
    require_transition_security(policy)
    require_order_evidence(session, deployment, policy)
    require_slot(session, deployment)
    require_scope_binding(session, deployment)


def require_credential(session, deployment, credential_id):
    credential = session.get(ClientFlowUpdateCredential, credential_id) if credential_id is not None else None
    require(credential is not None and credential.client_id == deployment.client_id
            and credential.revoked_at is None, "Aktiv Update-identitet matcher ikke deployment")
    if is_managed(deployment) and deployment.requested_by_user_id is None:
        from .clientflow_machine_install import require_bound_credential
        require_bound_credential(session, deployment, credential_id)
        return
    from .clientflow_qualification_authority import marker, credential_binding
    if marker(session, deployment) is not None:
        credential_binding(session, deployment, credential_id)
