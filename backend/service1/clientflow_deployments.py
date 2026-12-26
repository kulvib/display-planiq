"""State-machine primitives for first-class ClientFlow deployments."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Mapping
import uuid

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from .clientflow_release_security_policy import (
    require_centrally_eligible_release,
)
from .realtime_wakeup import queue_release_admin_wakeup
from .clientflow_update_models import (
    CLIENTFLOW_DEPLOYMENT_CANCELLABLE_STATES,
    CLIENTFLOW_DEPLOYMENT_TERMINAL_STATES,
    ClientFlowDeployment,
    ClientFlowDeploymentEvent,
)


class ClientFlowDeploymentConflict(RuntimeError):
    pass


class ClientFlowDeploymentNotFound(RuntimeError):
    pass


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def active_deployment(session: Session, *, client_id: int, for_update: bool = False) -> ClientFlowDeployment | None:
    statement = select(ClientFlowDeployment).where(
        ClientFlowDeployment.client_id == client_id,
        ClientFlowDeployment.completed_at.is_(None),
    )
    if for_update:
        statement = statement.with_for_update()
    return session.exec(statement).first()


def unacknowledged_recovery_failure(session: Session, *, client_id: int) -> ClientFlowDeployment | None:
    """A terminal recovery_failed is NOT proof that the host was restored.

    Do not allow a new deployment until a superadministrator has verified the
    actual machine and recorded a separate, auditable recovery acknowledgement.
    This is separate from the active deployment unique index: recovery_failed
    deliberately has completed_at set, so the index alone cannot protect us.
    """
    failures = session.exec(
        select(ClientFlowDeployment)
        .where(
            ClientFlowDeployment.client_id == client_id,
            ClientFlowDeployment.state == "recovery_failed",
        )
        .order_by(ClientFlowDeployment.requested_at.asc(), ClientFlowDeployment.id.asc())
    ).all()
    from . import clientflow_managed_rollout as managed
    from .clientflow_local_repair import require_completed
    for failure in failures:
        if managed.is_managed(failure):
            try:
                require_completed(session, failure)
            except (ValueError, RuntimeError, OSError):
                return failure
            continue
        ack = session.exec(
            select(ClientFlowDeploymentEvent.id).where(
                ClientFlowDeploymentEvent.deployment_id == failure.id,
                ClientFlowDeploymentEvent.event_type == "operator_recovery_acknowledged",
            ).limit(1)
        ).first()
        if ack is None:
            return failure
    return None


def acknowledge_recovery(
    session: Session, *, deployment_id: str, actor_user_id: int,
    restored_version: str, reason: str,
) -> ClientFlowDeployment:
    """Append an operator attestation; never alter the immutable terminal event.

    The router separately requires fresh online canonical Status and a physical
    verification of local release-state and the no-daemon-reload boundary.
    """
    deployment = deployment_for_update(session, deployment_id)
    if deployment.state != "recovery_failed":
        raise ClientFlowDeploymentConflict("Kun recovery_failed kan kvitteres")
    from .clientflow_managed_rollout import is_managed
    if is_managed(deployment):
        raise ClientFlowDeploymentConflict("Managed recovery kræver særskilt autentificeret reparationsbevis")
    if active_deployment(session, client_id=deployment.client_id, for_update=True) is not None:
        raise ClientFlowDeploymentConflict("En anden ClientFlow-deployment skal afsluttes først")
    if restored_version == deployment.target_version:
        raise ClientFlowDeploymentConflict("Den fejlede målversion kan ikke attesteres som rollback")
    existing = session.exec(
        select(ClientFlowDeploymentEvent.id).where(
            ClientFlowDeploymentEvent.deployment_id == deployment.id,
            ClientFlowDeploymentEvent.event_type == "operator_recovery_acknowledged",
        ).limit(1)
    ).first()
    if existing is not None:
        raise ClientFlowDeploymentConflict("Recovery er allerede kvitteret; historik bevares")
    append_event(
        session,
        deployment_id=deployment.id,
        event_type="operator_recovery_acknowledged",
        payload={
            "restored_version": restored_version,
            "verified_local_state": True,
            "actor_user_id": actor_user_id,
            "reason": reason,
        },
    )
    return deployment


def deployment_for_update(session: Session, deployment_id: str) -> ClientFlowDeployment:
    row = session.exec(
        select(ClientFlowDeployment)
        .where(ClientFlowDeployment.id == deployment_id)
        .with_for_update()
    ).one_or_none()
    if row is None:
        raise ClientFlowDeploymentNotFound(deployment_id)
    return row


def _utc_naive(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def append_event(
    session: Session,
    *,
    deployment_id: str,
    event_type: str,
    payload: Mapping[str, object] | None = None,
    credential_id: str | None = None,
    occurred_at: datetime | None = None,
    event_id: str | None = None,
) -> ClientFlowDeploymentEvent:
    event = ClientFlowDeploymentEvent(
        id=str(uuid.UUID(event_id)) if event_id else str(uuid.uuid4()),
        deployment_id=deployment_id,
        credential_id=credential_id,
        event_type=str(event_type),
        occurred_at=_utc_naive(occurred_at),
        received_at=utcnow(),
        payload=dict(payload or {}),
    )
    session.add(event)
    if event_type != "observation":
        queue_release_admin_wakeup(session)
    return event


def create_authorized_deployment(
    session: Session,
    *,
    client_id: int,
    requested_by_user_id: int | None,
    target_release_id: str,
    target_version: str,
    target_release_sequence: int,
    bundle_sha256: str,
    bundle_size: int,
    release_approval_reference: str,
    allow_downgrade: bool,
    reason: str | None,
    release_candidate_sha256: str | None = None,
    source_commit: str | None = None,
    managed_authority: str | None = None,
    managed_expected_source_version: str | None = None,
    managed_expected_organization_id: int | None = None,
    machine_context: dict | None = None,
    queue_offline: bool = False,
) -> ClientFlowDeployment:
    # Keep historical paths unchanged; a managed target must have its
    # own reviewed authority and exact durable source/target binding.
    from .clientflow_managed_rollout import authorize_creation
    from .clientflow_retention_reservation import require_no_pending
    from .system_control import lock_system_client
    try:
        lock_system_client(session, client_id)
        require_no_pending(session, client_id=client_id)
        managed_evidence = authorize_creation(session, snapshot={
            "target_release_id": target_release_id, "target_version": target_version,
            "target_release_sequence": target_release_sequence, "bundle_sha256": bundle_sha256,
            "bundle_size": bundle_size, "release_approval_reference": release_approval_reference,
            "release_candidate_sha256": release_candidate_sha256, "source_commit": source_commit,
        }, client_id=client_id, requested_by_user_id=requested_by_user_id,
            allow_downgrade=allow_downgrade, authority=managed_authority,
            expected_source_version=managed_expected_source_version,
            expected_organization_id=managed_expected_organization_id, machine_context=machine_context,
            **({"queue_offline": True} if queue_offline is True else {}))
    except (ValueError, RuntimeError) as exc:
        raise ClientFlowDeploymentConflict(str(exc)) from exc
    if active_deployment(session, client_id=client_id, for_update=True) is not None:
        raise ClientFlowDeploymentConflict("Klienten har allerede en aktiv ClientFlow-deployment")
    if unacknowledged_recovery_failure(session, client_id=client_id) is not None:
        raise ClientFlowDeploymentConflict(
            "Tidligere ClientFlow recovery_failed kræver dokumenteret lokal genopretning og superadministrator-kvittering"
        )

    now = utcnow()
    deployment = ClientFlowDeployment(
        id=str(uuid.uuid4()),
        client_id=client_id,
        target_release_id=target_release_id,
        target_version=target_version,
        target_release_sequence=target_release_sequence,
        bundle_sha256=bundle_sha256,
        bundle_size=bundle_size,
        release_approval_reference=release_approval_reference,
        release_candidate_sha256=release_candidate_sha256,
        source_commit=source_commit,
        allow_downgrade=allow_downgrade,
        reason=reason,
        requested_by_user_id=requested_by_user_id,
        requested_at=now,
        state="authorized",
        state_updated_at=now,
        completed_at=None,
    )
    session.add(deployment)
    append_event(
        session,
        deployment_id=deployment.id,
        event_type="authorized",
        payload={
            "target_release_id": target_release_id,
            "target_version": target_version,
            "target_release_sequence": target_release_sequence,
            "bundle_sha256": bundle_sha256,
            "bundle_size": bundle_size,
            "release_approval_reference": release_approval_reference,
            "allow_downgrade": allow_downgrade,
        },
    )
    if managed_evidence is not None:
        from .clientflow_managed_rollout import SCOPE_EVENT
        append_event(session, deployment_id=deployment.id,
                     event_type="managed_forward_authorized", payload=managed_evidence)
        append_event(session, deployment_id=deployment.id, event_type=SCOPE_EVENT,
                     payload={"organization_id": managed_expected_organization_id})
        from .clientflow_qualification_planning import QUALIFICATION_AUTHORITY
        if managed_authority == QUALIFICATION_AUTHORITY:
            from .clientflow_qualification_authority import record_authority
            record_authority(session, deployment, managed_evidence)
        from . import clientflow_machine_install as machine
        if managed_authority in {machine.AUTHORITY, machine.REINSTALL_AUTHORITY}:
            from .clientflow_machine_recovery_exercise import FIELD as RECOVERY_EXERCISE_FIELD
            binding = managed_evidence[machine.ORDER_FIELD]
            if RECOVERY_EXERCISE_FIELD in binding:
                # The exact machine order is durable but invisible until the
                # attended root receipt is authenticated and a slot committed.
                from .clientflow_qualification_authority import record_authority
                record_authority(session, deployment, managed_evidence)
            else:
                from .clientflow_managed_rollout import SLOT_EVENT, MANAGED_AUTHORITY
                append_event(session, deployment_id=deployment.id, event_type=SLOT_EVENT,
                             payload={"authority": MANAGED_AUTHORITY})
    try:
        session.flush()
    except IntegrityError as exc:
        # The partial unique index is the final authority for concurrent admin
        # requests that race after the application-level row check.
        raise ClientFlowDeploymentConflict(
            "Klienten har allerede en aktiv ClientFlow-deployment"
        ) from exc
    return deployment


def cancel_deployment(session: Session, *, deployment_id: str, reason: str | None = None) -> ClientFlowDeployment:
    deployment = deployment_for_update(session, deployment_id)
    if deployment.state not in CLIENTFLOW_DEPLOYMENT_CANCELLABLE_STATES:
        raise ClientFlowDeploymentConflict(
            f"Deployment kan ikke annulleres fra state {deployment.state!r}"
        )
    now = utcnow()
    previous_state = deployment.state
    deployment.state = "cancelled"
    deployment.state_updated_at = now
    deployment.completed_at = now
    session.add(deployment)
    append_event(
        session,
        deployment_id=deployment.id,
        event_type="cancelled",
        payload={"previous_state": previous_state, "reason": reason},
    )
    return deployment


def authorize_activation(
    session: Session,
    *,
    deployment_id: str,
    credential_id: str | None = None,
    event_id: str | None = None,
    occurred_at: datetime | None = None,
) -> ClientFlowDeployment:
    """Atomic STAGED -> ACTIVATING gate used immediately before local mutation.

    No network work or local client mutation is performed here. Exact forward
    reinstallation additionally verifies the server's approved signer artifact.
    The updater must receive a successful transaction result before it mutates
    the active runtime. Once ACTIVATING is committed, cancellation is forbidden.
    """
    from .clientflow_managed_rollout import require_access, require_credential, is_managed
    from .system_control import lock_system_client
    observed = session.get(ClientFlowDeployment, deployment_id)
    if observed is not None and is_managed(observed):
        # Serialize client/organization changes with managed activation.
        lock_system_client(session, observed.client_id)
    deployment = deployment_for_update(session, deployment_id)
    session.refresh(deployment)
    existing = _idempotent_event(
        session,
        event_id=event_id,
        deployment_id=deployment_id,
        credential_id=credential_id,
        event_type="activation_started",
    )
    if existing is not None:
        return deployment
    try:
        if is_managed(deployment):
            require_access(session, deployment)
            require_credential(session, deployment, credential_id)
            from .clientflow_forward_reinstall import require_activation_ready
            require_activation_ready(session, deployment, credential_id)
        require_centrally_eligible_release(
            release_id=deployment.target_release_id,
            release_sequence=deployment.target_release_sequence,
        )
    except (ValueError, RuntimeError, OSError) as exc:
        raise ClientFlowDeploymentConflict(str(exc)) from exc
    if deployment.state != "staged" or deployment.completed_at is not None:
        raise ClientFlowDeploymentConflict(
            f"Deployment er ikke klar til activation (state={deployment.state!r})"
        )
    deployment.state = "activating"
    deployment.state_updated_at = utcnow()
    session.add(deployment)
    append_event(
        session,
        deployment_id=deployment.id,
        event_type="activation_started",
        payload={"previous_state": "staged"},
        credential_id=credential_id,
        occurred_at=occurred_at,
        event_id=event_id,
    )
    return deployment


def _idempotent_event(
    session: Session,
    *,
    event_id: str | None,
    deployment_id: str,
    credential_id: str | None,
    event_type: str,
) -> ClientFlowDeploymentEvent | None:
    if not event_id:
        return None
    normalized = str(uuid.UUID(event_id))
    existing = session.get(ClientFlowDeploymentEvent, normalized)
    if existing is None:
        return None
    if (
        existing.deployment_id != deployment_id
        or existing.credential_id != credential_id
        or existing.event_type != event_type
    ):
        raise ClientFlowDeploymentConflict("Event-id er allerede brugt til en anden deployment-event")
    return existing


def report_updater_event(
    session: Session,
    *,
    deployment_id: str,
    credential_id: str,
    event_id: str,
    event_type: str,
    payload: Mapping[str, object] | None = None,
    occurred_at: datetime | None = None,
) -> tuple[ClientFlowDeployment, ClientFlowDeploymentEvent, bool]:
    """Apply one authenticated updater observation through backend-owned transitions."""
    deployment = deployment_for_update(session, deployment_id)
    data = dict(payload or {})
    from . import clientflow_managed_rollout as managed
    managed_order = managed.is_managed(deployment)
    if managed_order:
        try:
            managed.require_slot(session, deployment)
            managed.require_credential(session, deployment, credential_id)
            managed.require_observation(session, deployment, event_type, data)
            if event_type in {"health_check_started", "succeeded", "rollback_started",
                              "rolled_back", "recovery_failed"}:
                from .clientflow_forward_reinstall import require_issued
                require_issued(session, deployment, credential_id)
        except (ValueError, RuntimeError) as exc:
            raise ClientFlowDeploymentConflict(str(exc)) from exc
    existing = _idempotent_event(
        session,
        event_id=event_id,
        deployment_id=deployment_id,
        credential_id=credential_id,
        event_type=event_type,
    )
    if existing is not None:
        if managed_order and existing.payload != data:
            raise ClientFlowDeploymentConflict("Managed event replay matcher ikke original payload")
        return deployment, existing, True

    transitions: dict[str, dict[str, str]] = {
        "download_started": {"authorized": "downloading"},
        "bundle_verified": {"downloading": "verified"},
        "staged": {"verified": "staged"},
        "health_check_started": {"activating": "health_check"},
        "succeeded": {"health_check": "succeeded"},
        "failed": {
            "authorized": "failed",
            "downloading": "failed",
            "verified": "failed",
            "staged": "failed",
        },
        "rollback_started": {"activating": "rolling_back", "health_check": "rolling_back"},
        "rolled_back": {"rolling_back": "rolled_back"},
        "recovery_failed": {
            "activating": "recovery_failed",
            "health_check": "recovery_failed",
            "rolling_back": "recovery_failed",
        },
    }
    if event_type not in transitions:
        if event_type != "observation":
            raise ClientFlowDeploymentConflict(f"Ukendt updater event_type {event_type!r}")
    else:
        next_state = transitions[event_type].get(deployment.state)
        if next_state is None:
            raise ClientFlowDeploymentConflict(
                f"Event {event_type!r} er ikke gyldig fra state {deployment.state!r}"
            )
        if managed_order and event_type == "rolled_back":
            # The authenticated terminal report must complete the original
            # rollback-start observation, not invent a different restored ID
            # or silently cross to a re-provisioned updater credential.
            starts = session.exec(select(ClientFlowDeploymentEvent).where(
                ClientFlowDeploymentEvent.deployment_id == deployment.id,
                ClientFlowDeploymentEvent.event_type == "rollback_started",
            ).limit(2)).all()
            if (len(starts) != 1 or starts[0].credential_id != credential_id
                    or starts[0].payload.get("failed_release_id") != data["failed_release_id"]
                    or starts[0].payload.get("restored_release_id") != data["restored_release_id"]):
                raise ClientFlowDeploymentConflict("Managed recovery mangler matchende rollback-start")
        if event_type == "succeeded":
            observed_release_id = str(data.get("observed_release_id") or "").strip()
            try:
                observed_sequence = int(data.get("observed_release_sequence"))
            except (TypeError, ValueError) as exc:
                raise ClientFlowDeploymentConflict("succeeded kræver observed_release_sequence") from exc
            if (
                observed_release_id != deployment.target_release_id
                or observed_sequence != deployment.target_release_sequence
            ):
                raise ClientFlowDeploymentConflict(
                    "succeeded observation matcher ikke den autoriserede target release"
                )
            deployment.observed_release_id = observed_release_id
            deployment.observed_release_sequence = observed_sequence
            previous = str(data.get("observed_previous_release_id") or "").strip() or None
            deployment.observed_previous_release_id = previous
        if event_type in {"failed", "recovery_failed"}:
            deployment.failure_code = str(data.get("failure_code") or "update_failed")[:100]
            deployment.failure_message = str(data.get("failure_message") or "")[:4000] or None
        deployment.state = next_state
        deployment.state_updated_at = utcnow()
        if next_state in CLIENTFLOW_DEPLOYMENT_TERMINAL_STATES:
            deployment.completed_at = deployment.state_updated_at
        session.add(deployment)

    event = append_event(
        session,
        deployment_id=deployment.id,
        event_type=event_type,
        payload=data,
        credential_id=credential_id,
        occurred_at=occurred_at,
        event_id=event_id,
    )
    session.flush()
    return deployment, event, False


def is_terminal_state(state: str) -> bool:
    return state in CLIENTFLOW_DEPLOYMENT_TERMINAL_STATES
