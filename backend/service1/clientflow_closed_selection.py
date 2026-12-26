"""Exact source-reviewed selection. No environment switch, API or order authority."""
import json
from pathlib import Path
import re

from .clientflow_rotation_planning import fingerprint

FILE = Path(__file__).with_name("clientflow_closed_selection.json")
ENTITY = "clientflow_closed_promotion"
AUTHORIZATION = "clientflow_closed_promotion_authorized"
COMPLETION = "clientflow_closed_promotion_committed"


def selection():
    if not FILE.exists() and not FILE.is_symlink():
        return None
    if FILE.is_symlink() or not FILE.is_file() or FILE.stat().st_size > 1024:
        raise ValueError("Invalid closed selection file")
    data = json.loads(FILE.read_bytes(), object_pairs_hook=_unique)
    if (not isinstance(data, dict) or set(data) != {"review_sha256", "authorization_sha256", "proposal_sha256"}
            or any(not isinstance(s, str) or not re.fullmatch("[a-f0-9]{64}", s) for s in data.values())):
        raise ValueError("Invalid closed selection")
    return data


def _unique(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("Duplicate selection")
    return result


def event(session, policy, action, label):
    from sqlmodel import select
    from .models import AuditLog
    from .clientflow_managed_rollout import require

    rows = session.exec(select(AuditLog).where(AuditLog.entity_type == ENTITY,
        AuditLog.entity_id == policy.target["target_release_sequence"], AuditLog.action == action,
        AuditLog.entity_label == label).limit(2)).all()
    require(len(rows) <= 1, "Duplicate closed audit")
    if not rows:
        return None
    row, = rows
    require(row.status == "success" and row.actor_user_id is None and row.is_critical
            and isinstance(row.details, dict), "Invalid closed audit")
    return row.details


def receipt(selected, registry, catalog, control):
    return {"schema_version": 1, "selection": selected, "registry_sha256": fingerprint(registry),
            "catalog_sha256": fingerprint(catalog), "control": control, "deployment_authorized": False,
            "ordinary_distribution_authorized": False, "human_attestation_created": False}


# Separate the durable 1273 decision from the authority to execute it.
# The reviewed successor retains 1273 as closed standard. Its registration
# advances the control once more, without promoting 1274.
PROMOTED_REGISTRY = "a069fec8856e50eabaa268ed8eaf47e32066b1e6a175eda04652fdaccfc8f96e"
SUCCESSOR_REGISTRY = "843e93413d5800e84d0ce1066cfda70c781d78a47107261d63d84a1ca1fe0209"
PROMOTED_SELECTION = "1ace7e83915affb3e677387fe02e4d565b56abe95e335f8373c6171ae2eea587"


def predecessor_promotion(registry, catalog, selected):
    """Return only the exact, separately pinned, already reviewed handoff."""
    from .clientflow_fleet_review_chain import reviewed_entry_for
    from .clientflow_managed_release_registry import require, require_closed_managed_binding

    entry = reviewed_entry_for(SUCCESSOR_REGISTRY)
    old, review = entry["predecessor"], entry["review"]
    prior, proposed = review["current_control"], review["proposed_control"]
    require(fingerprint(registry) == SUCCESSOR_REGISTRY == fingerprint(review["registry_draft"])
            and fingerprint(old) == PROMOTED_REGISTRY
            and fingerprint(selected) == PROMOTED_SELECTION
            and fingerprint(catalog) == fingerprint(review["catalog_unchanged"])
            and prior["stable_release_id"] == old["active"]["target_release_id"]
            and proposed == dict(prior, revision=prior["revision"] + 1)
            and registry["active"]["enabled"] is False,
            "Unreviewed predecessor promotion")
    require_closed_managed_binding(old, catalog, prior)
    require_closed_managed_binding(registry, catalog, proposed)
    proposal = dict(catalog=catalog, control=prior, mutation_authorized=False,
                    deployment_authorized=False, promotion_authorized=False,
                    fresh_install_authorized=False, rollback_authorized=False)
    require(fingerprint(proposal) == selected["proposal_sha256"], "Wrong predecessor proposal")
    return entry


def applicable_selection(registry, catalog):
    """Never replay the previous promotion under a different release identity."""
    selected = selection()
    if fingerprint(registry) == SUCCESSOR_REGISTRY:
        predecessor_promotion(registry, catalog, selected)
        return None
    return selected


def require_predecessor_receipt(session, registry, catalog):
    """Check the original two durable audit rows, including their release key."""
    from .clientflow_managed_release_registry import require, transition_record
    from .clientflow_managed_rollout import ReleasePolicy

    selected = selection()
    entry = predecessor_promotion(registry, catalog, selected)
    old = entry["predecessor"]
    active = old["active"]
    source, target = transition_record(old, source=active["source_release_id"],
        target=active["target_release_id"], revision=active["revision"])
    policy = ReleasePolicy(source["snapshot"], target["snapshot"], target["release"],
                           active["revision"], active["enabled"])
    label = selected["review_sha256"]
    approval = event(session, policy, AUTHORIZATION, label)
    completion = event(session, policy, COMPLETION, label)
    prior = entry["review"]["current_control"]
    require(approval is not None and fingerprint(approval) == selected["authorization_sha256"]
            and approval["review_sha256"] == label and approval["control"] == prior
            and approval["proposal_sha256"] == selected["proposal_sha256"]
            and fingerprint(completion) == fingerprint(receipt(selected, old, catalog, prior)),
            "Missing exact predecessor authorization or completion")


def require_observed_control(session, policy):
    """Only for the qualification of an already authenticated installation."""
    from . import clientflow_managed_rollout as managed

    registry = managed.load_registry()
    if fingerprint(registry) == SUCCESSOR_REGISTRY:
        control = managed.require_control_binding(session, policy)
        require_predecessor_receipt(session, registry, managed.load_catalog())
        return control
    selected = selection()
    if selected is None:
        return managed.require_control_binding(session, policy)
    primary = managed.current_policy()
    control = session.get(managed.ClientFlowReleaseControl, 1)
    catalog = managed.load_catalog()
    managed.require(control is not None and primary.enabled is False and policy in managed.active_policies(primary)
                    and managed.require_managed_binding(catalog, control) == primary.target,
                    "Unverified closed target")
    managed.require_transition_security(policy)
    values = control.model_dump(include={"revision", "stable_release_id", "stable_bundle_sha256",
                                        "fleet_open", "fresh_install_open", "cutover_enabled"})
    label = selected["review_sha256"]
    approval = event(session, primary, AUTHORIZATION, label)
    committed = event(session, primary, COMPLETION, label)
    managed.require(approval is not None and fingerprint(approval) == selected["authorization_sha256"]
                    and approval["proposal_sha256"] == selected["proposal_sha256"]
                    and approval["control"] == values and approval["review_sha256"] == label
                    and committed == receipt(selected, managed.load_registry(), catalog, values),
                    "Missing exact closed transition")
    return control
