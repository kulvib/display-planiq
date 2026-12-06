"""Default-closed one-client qualification order and authenticated local arm.

Never grant ordinary fleet, enrollment or manual rollback authority. A prepared
order is invisible to the updater until its bound credential arms the exact
receipt. Expiry blocks download/activation, not reports from an active recovery.
"""
from __future__ import annotations

from datetime import timedelta
import hashlib
import json
import os

from sqlmodel import select

from . import clientflow_managed_rollout as managed
from .clientflow_qualification_planning import (
    QUALIFICATION_EVENT, qualification_order_payload, registered_qualification,
    registered_incoming_qualification,
)
from .clientflow_update_models import ClientFlowUpdateCredential
from .models import User

ENABLE_FLAG = "CLIENTFLOW_QUALIFICATION_ENABLED"
MODE_FLAG = "CLIENTFLOW_QUALIFICATION_MODE"
CLIENT_FLAG = "CLIENTFLOW_QUALIFICATION_CLIENT_ID"
WINDOW_EVENT = "qualification_window_bound"
ARM_EVENT = "qualification_client_armed"
WINDOW_SECONDS = 1800


def qualification_mode():
    mode = os.environ.get(MODE_FLAG, "outgoing")
    managed.require(mode in {"outgoing", "incoming"}, "Unknown qualification mode")
    return mode


def incoming_client_id():
    raw = os.environ.get(CLIENT_FLAG, "")
    managed.require(raw.isascii() and raw.isdecimal() and len(raw) <= 10,
                    "Explicit incoming test client required")
    value = int(raw)
    managed.require(0 < value <= 2147483647 and str(value) == raw,
                    "Invalid incoming test client")
    return value


def require_qualification_client(client_id):
    if qualification_mode() == "incoming":
        managed.require(type(client_id) is int and client_id == incoming_client_id(),
                        "Incoming qualification is restricted to the designated test client")


def current_qualification():
    primary = managed.current_policy()
    mode = qualification_mode()
    registry = managed.load_registry()
    if mode == "incoming":
        incoming_client_id()
        source, target, revision = registered_incoming_qualification(registry)
        managed.require(primary.enabled is False and source["snapshot"] == primary.source
                        and target["snapshot"] == primary.target and revision == primary.revision,
                        "Incoming qualification edge is not current")
    else:
        source, target, revision = registered_qualification(registry)
        managed.require(primary.enabled is False and source["snapshot"] == primary.target
                        and revision == primary.revision + 1, "Qualification edge is not current")
    return primary, managed.ReleasePolicy(source["snapshot"], target["snapshot"],
                                          target["release"], revision, False)


def require_enabled_control(session, *, lock=False):
    managed.require(os.environ.get(ENABLE_FLAG) == "1", "Releasekvalificering er lukket")
    primary, policy = current_qualification()
    managed.require_managed_interlocks()
    control = managed.require_control_binding(session, primary, lock=lock)
    managed.require_transition_security(policy)
    return primary, policy, control


def require_creation(session, *, snapshot, client_id, requested_by_user_id,
                     allow_downgrade, expected_source_version, expected_organization_id):
    from .clientflow_deployments import utcnow
    from .clientflow_qualification_artifact import open_qualification_artifact
    managed.require(type(requested_by_user_id) is int and requested_by_user_id > 0
                    and allow_downgrade is False, "Særskilt kvalificeringsbestilling kræves")
    actor = session.get(User, requested_by_user_id)
    managed.require(actor is not None and actor.is_superadmin is True and actor.is_active is True,
                    "Aktiv superadministrator kræves")
    managed.lock_system_client(session, client_id)
    primary, policy, _ = require_enabled_control(session, lock=True)
    require_qualification_client(client_id)
    managed.require_snapshot(policy, snapshot)
    managed.require(expected_source_version == policy.source["target_version"],
                    "Kvalificering matcher ikke kildeversion")
    managed.require_quiescent_release_authority(session, now=utcnow())
    client = managed.require_client(session, client_id, policy)
    managed.require(client.organization_id == expected_organization_id,
                    "Kvalificering matcher ikke organisation")
    managed.require_store(primary)
    _, handle = open_qualification_artifact(policy.target)
    handle.close()
    return managed.authorization_payload(policy)


def marker(session, deployment):
    if not managed.is_managed(deployment):
        return None
    rows = managed._events(session, deployment.id, QUALIFICATION_EVENT)
    if not rows:
        return None
    policy = managed.historical_order_policy(session, deployment)
    expected = qualification_order_payload(source=policy.source, target=policy.target,
        revision=policy.revision, client_id=deployment.client_id)
    managed.require(len(rows) == 1 and rows[0].credential_id is None and rows[0].payload == expected,
                    "Kvalificeringsautorisation er ugyldig")
    if deployment.requested_by_user_id is None:
        from . import clientflow_machine_recovery_exercise as exercise
        managed.require(exercise.order_binding(session, deployment, policy) is not None,
                        "Machine recovery exercise review missing")
    return policy


def _window_payload(deployment, credential_id):
    return {"credential_id": credential_id, "expires_at":
            (deployment.requested_at + timedelta(seconds=WINDOW_SECONDS)).isoformat()}


def record_authority(session, deployment, evidence):
    from .clientflow_deployments import append_event
    credentials = session.exec(select(ClientFlowUpdateCredential.id).where(
        ClientFlowUpdateCredential.client_id == deployment.client_id,
        ClientFlowUpdateCredential.revoked_at.is_(None)).limit(2)).all()
    managed.require(len(credentials) == 1, "Entydig Update-identitet mangler")
    if deployment.requested_by_user_id is None:
        from . import clientflow_machine_install as machine
        from . import clientflow_machine_recovery_exercise as exercise
        binding = evidence[machine.ORDER_FIELD]
        managed.require(exercise.FIELD in binding
                        and binding["credential_id"] == credentials[0],
                        "Machine recovery exercise credential differs")
    append_event(session, deployment_id=deployment.id, event_type=QUALIFICATION_EVENT,
        payload=qualification_order_payload(source=evidence["source"], target=evidence["target"],
            revision=evidence["policy_revision"], client_id=deployment.client_id))
    append_event(session, deployment_id=deployment.id, event_type=WINDOW_EVENT,
                 payload=_window_payload(deployment, credentials[0]))


def credential_binding(session, deployment, credential_id=None):
    rows = managed._events(session, deployment.id, WINDOW_EVENT)
    managed.require(len(rows) == 1 and rows[0].credential_id is None
                    and isinstance(rows[0].payload, dict), "Kvalificeringsvindue mangler")
    bound = rows[0].payload.get("credential_id")
    managed.require(isinstance(bound, str) and bool(bound)
                    and rows[0].payload == _window_payload(deployment, bound)
                    and (credential_id is None or credential_id == bound),
                    "Kvalificering matcher ikke oprindelig Update-identitet")
    return bound


def receipt(deployment, policy):
    return {"schema_version": 1, "mode": "fail_before_stable_promotion",
            "deployment_id": deployment.id, "client_id": deployment.client_id,
            "source_release_id": policy.source["target_release_id"],
            "source_bundle_sha256": policy.source["bundle_sha256"],
            "target_release_id": policy.target["target_release_id"],
            "target_bundle_sha256": policy.target["bundle_sha256"]}


def receipt_digest(document):
    return hashlib.sha256(json.dumps(document, sort_keys=True,
        separators=(",", ":"), ensure_ascii=True).encode("ascii")).hexdigest()


def arm_payload(deployment, policy, receipt_sha256):
    managed.require(receipt_sha256 == receipt_digest(receipt(deployment, policy)),
                    "Lokal armeringskvittering matcher ikke bestilling")
    return {"deployment_id": deployment.id, "bundle_sha256": deployment.bundle_sha256,
            "receipt_sha256": receipt_sha256}


def armed(session, deployment, policy):
    rows = managed._events(session, deployment.id, ARM_EVENT)
    if not rows:
        return False
    bound = credential_binding(session, deployment)
    managed.require(len(rows) == 1 and rows[0].credential_id == bound
                    and isinstance(rows[0].payload, dict)
                    and rows[0].payload == arm_payload(deployment, policy, rows[0].payload.get("receipt_sha256")),
                    "Lokal armering matcher ikke kvalificeringsbestilling")
    managed.require(managed.has_slot(session, deployment), "Kvalificering mangler adgangsslot")
    return True


def visible_to_updater(session, deployment, credential_id):
    if not managed.is_managed(deployment):
        return True
    if deployment.requested_by_user_id is None:
        from .clientflow_machine_install import visible_to_updater as machine_visible
        managed.require_credential(session, deployment, credential_id)
        return machine_visible(session, deployment, credential_id)
    policy = marker(session, deployment)
    if policy is None:
        return True
    credential_binding(session, deployment, credential_id)
    return armed(session, deployment, policy)


def require_pre_activation(session, deployment, historical, *, lock=False):
    from .clientflow_deployments import utcnow
    if deployment.requested_by_user_id is None:
        from . import clientflow_machine_recovery_exercise as exercise
        return exercise.require_pre_activation(session, deployment, historical, lock=lock)
    _, policy, _ = require_enabled_control(session, lock=lock)
    require_qualification_client(deployment.client_id)
    managed.require((historical.source, historical.target, historical.revision) ==
                    (policy.source, policy.target, policy.revision),
                    "Kvalificeringspolitik er ændret")
    managed.require(deployment.completed_at is None
                    and utcnow() <= deployment.requested_at + timedelta(seconds=WINDOW_SECONDS),
                    "Kvalificeringsvindue er udløbet")
    credential_binding(session, deployment)
    managed.require_scope_binding(session, deployment)
    return policy


def require_access(session, deployment, historical):
    require_pre_activation(session, deployment, historical)
    managed.require(armed(session, deployment, historical), "Klienten har ikke armeret kvalificering")


def preview_arm(session, deployment, credential_id):
    historical = marker(session, deployment)
    managed.require(historical is not None, "Ikke en kvalificeringsbestilling")
    credential_binding(session, deployment, credential_id)
    managed.require_credential(session, deployment, credential_id)
    policy = require_pre_activation(session, deployment, historical)
    managed.require(deployment.state == "authorized", "Bestilling kan ikke armeres")
    return receipt(deployment, policy)


def arm(session, deployment, credential_id, receipt_sha256):
    from .clientflow_deployments import append_event, deployment_for_update
    managed.lock_system_client(session, deployment.client_id)
    if deployment.requested_by_user_id is None:
        historical = marker(session, deployment)
        managed.require(historical is not None, "Not a machine recovery exercise")
        selected_policy = require_pre_activation(session, deployment, historical, lock=True)
    else:
        _, selected_policy, _ = require_enabled_control(session, lock=True)
        require_qualification_client(deployment.client_id)
    deployment = deployment_for_update(session, deployment.id)
    session.refresh(deployment)
    historical = marker(session, deployment)
    managed.require(historical is not None, "Ikke en kvalificeringsbestilling")
    managed.require((historical.source, historical.target, historical.revision) ==
                    (selected_policy.source, selected_policy.target, selected_policy.revision),
                    "Kvalificeringspolitik er ændret")
    credential_binding(session, deployment, credential_id)
    managed.require_credential(session, deployment, credential_id)
    data = arm_payload(deployment, historical, receipt_sha256)
    if armed(session, deployment, historical):
        rows = managed._events(session, deployment.id, ARM_EVENT)
        managed.require(rows[0].payload == data, "Armering matcher ikke original kvittering")
        return deployment
    policy = require_pre_activation(session, deployment, historical)
    managed.require(deployment.state == "authorized" and not managed.has_slot(session, deployment),
                    "Bestilling kan ikke armeres")
    client = session.get(managed.Client, deployment.client_id)
    presence = managed.load_client_presence(session, client).status
    managed.require(presence.is_online and presence.agent_version == policy.source["target_version"],
                    "Aktuel kildeversion matcher ikke kvalificering")
    managed.require_source_evidence(session, client, policy, exclude_deployment_id=deployment.id)
    managed.require(managed.queue_has_capacity(session), "Ingen ledig kvalificeringsslot")
    append_event(session, deployment_id=deployment.id, event_type=ARM_EVENT,
                 credential_id=credential_id, payload=data)
    append_event(session, deployment_id=deployment.id, event_type=managed.SLOT_EVENT,
                 payload={"authority": managed.MANAGED_AUTHORITY})
    session.flush()
    return deployment


def require_recovery_arm(session, deployment):
    """Historic proof; do not require live flag or unexpired window."""
    policy = marker(session, deployment)
    managed.require(policy is not None and armed(session, deployment, policy),
                    "Kvalificering mangler autentificeret armering")
    bound = credential_binding(session, deployment)
    if deployment.requested_by_user_id is None:
        from . import clientflow_machine_recovery_exercise as exercise
        exercise.require_arm_history(session, deployment, policy)
    for event_type in ("rollback_started", "rolled_back"):
        event = managed._credential_event(session, deployment, event_type)
        managed.require(event.credential_id == bound, "Recovery matcher ikke armeret Update-identitet")
