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


def require_observed_control(session, policy):
    """Only for the qualification of an already authenticated installation."""
    from . import clientflow_managed_rollout as managed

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
