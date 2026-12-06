"""Exact, default-closed machine recovery exercise admission.

Only an independently reviewed, ordinary retained source/target pair can
create a single physically attended exercise per release. No client ID
allowlist, legacy environment flag, private artifact or public creation API.
Review pins are append-only and historical validation is independent of
live execution authority. No exercise is currently pinned.
"""
from __future__ import annotations

from datetime import timedelta
import os
import re

from sqlmodel import select

from . import clientflow_managed_rollout as managed
from .clientflow_rotation_planning import fingerprint
from .clientflow_update_models import ClientFlowDeployment, ClientFlowDeploymentEvent

FIELD = "recovery_exercise"
# Append an exact independently verified guard/unit + ordinary archive
# identity only after reviewing the actual source and approved archive.
# Never add a placeholder or activate an existing completed release.
REVIEW_PINS = ()
KEYS = {"registry_sha256", "source_release_id", "target_release_id",
        "source_bundle_sha256", "target_bundle_sha256", "target_source_commit",
        "guard_sha256", "unit_sha256"}


def reviewed_for(policy, client_id):
    from . import clientflow_machine_install as machine
    from .clientflow_fleet_review_chain import reviewed_chain

    matches = [pin for pin in REVIEW_PINS
               if pin["target_release_id"] == policy.target["target_release_id"]
               and pin["source_release_id"] == policy.source["target_release_id"]]
    managed.require(len(matches) <= 1, "Ambiguous recovery exercise review")
    if not matches:
        return None
    pin = matches[0]
    scope = machine.fleet_scope(policy, client_id)
    managed.require(isinstance(pin, dict) and set(pin) == KEYS
        and scope is not None and policy.enabled is False
        and pin["registry_sha256"] == scope["registry"]
        and pin["source_bundle_sha256"] == policy.source["bundle_sha256"]
        and pin["target_bundle_sha256"] == policy.target["bundle_sha256"]
        and pin["target_source_commit"] == policy.target["source_commit"]
        and all(isinstance(pin[k], str) and re.fullmatch(r"[a-f0-9]{64}", pin[k])
                for k in ("guard_sha256", "unit_sha256")),
        "Exact reviewed recovery exercise identity differs")
    review = next(entry["review"] for entry in reviewed_chain()
                  if entry["review"]["draft_registry_fingerprint"] == scope["registry"])
    managed.require({scope["source"], scope["target"]} <=
                    set(review["registry_draft"]["retained_release_ids"]),
                    "Recovery exercise requires both retained releases")
    return {"schema_version": 1, "review_sha256": fingerprint(pin)}


def validate_binding(document, deployment, policy):
    expected = reviewed_for(policy, deployment.client_id)
    managed.require(expected is not None and isinstance(document, dict)
        and set(document) == set(expected)
        and type(document["schema_version"]) is int and document == expected,
        "Machine recovery exercise lacks exact immutable review")
    return document


def order_binding(session, deployment, policy):
    from . import clientflow_machine_install as machine
    events = managed._events(session, deployment.id, "managed_forward_authorized")
    managed.require(len(events) == 1 and events[0].credential_id is None
        and isinstance(events[0].payload, dict), "Machine order evidence missing")
    binding = events[0].payload.get(machine.ORDER_FIELD)
    managed.require(isinstance(binding, dict), "Machine order binding missing")
    if FIELD not in binding:
        return None
    validate_binding(binding[FIELD], deployment, policy)
    return binding


def available_binding(session, policy, client_id):
    """Call only under existing release/client/database authority locks."""
    from .clientflow_qualification_planning import QUALIFICATION_EVENT

    reviewed = reviewed_for(policy, client_id)
    if reviewed is None:
        return None
    # Preserve the first exercise permanently, regardless of its outcome.
    prior = session.exec(select(ClientFlowDeploymentEvent.id).join(
        ClientFlowDeployment, ClientFlowDeployment.id == ClientFlowDeploymentEvent.deployment_id
    ).where(ClientFlowDeployment.target_release_id == policy.target["target_release_id"],
        ClientFlowDeploymentEvent.event_type == QUALIFICATION_EVENT).limit(1)).first()
    return reviewed if prior is None else None


def require_pre_activation(session, deployment, policy, *, lock=False):
    """Permit arming only on the current reviewed, closed machine runtime."""
    from . import clientflow_machine_install as machine
    from . import clientflow_qualification_authority as qualification
    from .clientflow_deployments import utcnow

    binding = order_binding(session, deployment, policy)
    managed.require(binding is not None and deployment.requested_by_user_id is None
        and binding["authority"] == machine.AUTHORITY
        and deployment.completed_at is None
        and deployment.state in machine.PREACTIVATION
        and os.environ.get(qualification.ENABLE_FLAG, "0") == "0",
        "Machine recovery exercise is not open")
    machine.require_current_scope(policy)
    managed.require_managed_interlocks()
    managed.require_control_binding(session, policy, lock=lock)
    managed.require_transition_security(policy)
    managed.require(utcnow() <= deployment.requested_at + timedelta(seconds=qualification.WINDOW_SECONDS),
                    "Machine recovery exercise window expired")
    qualification.credential_binding(session, deployment, binding["credential_id"])
    managed.require_scope_binding(session, deployment)
    managed.require_credential(session, deployment, binding["credential_id"])
    return policy


def require_arm_history(session, deployment, policy):
    """Historic machine arm, activation and restoration must be ordered."""
    from . import clientflow_qualification_authority as qualification

    binding = order_binding(session, deployment, policy)
    managed.require(binding is not None, "Machine recovery exercise binding missing")
    arms = managed._events(session, deployment.id, qualification.ARM_EVENT)
    windows = managed._events(session, deployment.id, qualification.WINDOW_EVENT)
    activation = managed._credential_event(session, deployment, "activation_started")
    start = managed._credential_event(session, deployment, "rollback_started")
    finish = managed._credential_event(session, deployment, "rolled_back")
    managed.require(len(arms) == len(windows) == 1
        and arms[0].credential_id == activation.credential_id == start.credential_id
            == finish.credential_id == binding["credential_id"]
        and deployment.requested_at <= windows[0].received_at <= arms[0].received_at
            <= activation.received_at <= start.received_at
            <= deployment.completed_at <= finish.received_at
        and activation.received_at <= deployment.requested_at + timedelta(seconds=qualification.WINDOW_SECONDS),
        "Machine recovery arming or activation chronology differs")
