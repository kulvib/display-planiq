"""Default-closed ClientFlow planning (61B-1).

Review, pause and cancellation are strictly PLAN intentions: target rows are
never approved or consumed here, and no deployment/fresh-install handler
reads these decisions as authorization. Gates stay closed until a separately
reviewed physical pilot and cutover.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from uuid import uuid4, UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import and_
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from ..audit import add_audit_log, commit_audit_log
from ..auth import get_current_superadmin_user, get_current_superadmin_user_for_io, verify_password, oauth2_scheme
from ..clientflow_pilot_1245 import _approved_lock, ClientFlowPilot1245Denied
from ..clientflow_release_readiness import planning_readiness
from ..clientflow_release_pilot_stage_1246 import staged_pilot_summary, validated_catalog_mode, PilotStageDenied
from ..clientflow_pilot_1246 import ClientFlowPilot1246Denied
from ..clientflow_release_pilot_stage_1247 import (
    staged_pilot_summary_1247, validated_catalog_mode_1247, PilotStage1247Denied,
)
from ..clientflow_pilot_1247 import ClientFlowPilot1247Denied
from ..clientflow_release_pilot_stage_1248 import (
    staged_pilot_summary_1248, validated_catalog_mode_1248, PilotStage1248Denied,
)
from ..clientflow_pilot_1248 import ClientFlowPilot1248Denied
from ..clientflow_release_admin_models import (
    ClientFlowReleaseControl,
    ClientFlowRolloutTarget,
    ClientFlowRolloutWave,
    ClientFlowPhysicalAcceptance,
)
from ..clientflow_releases import ClientFlowCatalogError, load_catalog, compare_versions
from ..clientflow_pilot_1251 import Pilot1251Denied, require_closed_baseline, SUCCESSOR_ID, SUCCESSOR_VERSION, SUCCESSOR_SEQUENCE
from ..clientflow_closed_standard_1251 import require_closed_standard_control
from ..clientflow_pilot_1250 import Pilot1250Denied
from ..clientflow_standard_release import BASELINE_ID, BASELINE_VERSION, BASELINE_SEQUENCE, StandardReleaseDenied, validate_baseline_catalog
from ..db import get_session
from ..client_domain_models import ClientDomainCredential, ClientDomainStatus
from ..clientflow_update_models import ClientFlowDeployment, ClientFlowDeploymentEvent
from ..clientflow_rollout_scope import RolloutScope, require_organization_binding
from ..models import Client, Organization, User
from ..rate_limit import assert_key_not_limited, clear_key_rate_limit, record_key_attempt
from ..realtime_wakeup import queue_release_admin_wakeup

router = APIRouter(prefix="/clientflow/release-administration", tags=["clientflow-release-administration"])
_BUNDLE_SHA256 = "28c4836536279d04381ad299937c59fce5315df1e817984b0377abdd7c86d6a5"
_RELEASE_ID = "clientflow-1.3.44-seq-1245"
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _canonical_status_version(raw_version: str | None, active_credential_id: str | None) -> str | None:
    """Accept only versions reported by an active, matching Status credential.

    Keep this aligned with the deploy controller's benign v/V normalization;
    never synthesize a version from the legacy Client table.
    """
    if active_credential_id is None or not isinstance(raw_version, str):
        return None
    version = raw_version.strip().lstrip("vV")
    return version if re.fullmatch(r"\d+\.\d+\.\d+", version) else None


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"


def _bound_control(session: Session, *, lock: bool = False) -> ClientFlowReleaseControl:
    query = select(ClientFlowReleaseControl).where(ClientFlowReleaseControl.id == 1)
    if lock:
        query = query.with_for_update()
    row = session.exec(query).first()
    if row is None:
        raise HTTPException(status_code=503, detail="Releaseadministrationens sikkerhedspolitik mangler")
    try:
        catalog = load_catalog()
        catalog_mode = (
            validated_catalog_mode_1248(active_catalog=catalog)
            if catalog.get("catalog_sequence") == 1248
            else validated_catalog_mode_1247(active_catalog=catalog)
            if catalog.get("catalog_sequence") == 1247
            else validated_catalog_mode(active_catalog=catalog)
        )
        approval = _approved_lock()
    except (ClientFlowCatalogError, ClientFlowPilot1245Denied,
            ClientFlowPilot1246Denied, PilotStageDenied,
            ClientFlowPilot1247Denied, PilotStage1247Denied,
            ClientFlowPilot1248Denied, PilotStage1248Denied) as exc:
        raise HTTPException(status_code=503, detail="Releasekatalogets kryptografiske autoritet er utilgængelig") from exc
    stable = catalog.get("releases")
    if (
        not isinstance(stable, list)
        or len(stable) != {
            "update_only_1246_pilot_catalog": 2,
            "update_only_1247_pilot_catalog": 3,
            "update_only_1248_pilot_catalog": 3,
        }.get(catalog_mode, 1)
        or catalog.get("latest_stable") != "1.3.44"
        or catalog.get("default_install_version") != "1.3.44"
        or stable[0].get("status") != "stable"
        or stable[0].get("install_modes") != ["fresh_install", "in_place_update"]
        or stable[0].get("rollback_allowed") is not False
        or row.stable_release_id != stable[0].get("release_id")
        or row.stable_bundle_sha256 != approval.get("approved_bundle_sha256")
        or row.stable_bundle_sha256 != _BUNDLE_SHA256
        or row.stable_release_id != _RELEASE_ID
        or _SHA256.fullmatch(row.stable_bundle_sha256) is None
        or row.revision < 1
        or row.cutover_enabled is not False
        or row.fresh_install_open is not False
        or row.fleet_open is not False
    ):
        raise HTTPException(status_code=503, detail="Releaseadministrationen er endnu ikke godkendt til cutover")
    # Do not conceal a drifted/authorized state behind a hardcoded false in
    # the admin UI. This remains a strictly inert planning control plane.
    if (
        session.exec(select(ClientFlowRolloutTarget.id).where(
            ClientFlowRolloutTarget.state.in_(["approved", "consumed"])
        ).limit(1)).first() is not None
        or session.exec(select(ClientFlowRolloutWave.id).where(
            ClientFlowRolloutWave.state.in_(["approved", "running", "completed", "failed"])
        ).limit(1)).first() is not None
        or session.exec(select(ClientFlowPhysicalAcceptance.id).limit(1)).first() is not None
    ):
        raise HTTPException(status_code=503, detail="Uventet udrulningsautorisation eller pilotaccept; planlægning spærret")
    return row


def _require_actor(request: Request, user: User) -> None:
    actor = getattr(request.state, "real_actor", None) or user
    if getattr(request.state, "impersonation_active", False) or actor.id != user.id:
        raise HTTPException(status_code=409, detail="Afslut bruger-skift før releaseadministration")
    if not user.is_superadmin:
        raise HTTPException(status_code=403, detail="Kun superadministrator")


def _reauth(request: Request, session: Session, user: User, password: str) -> tuple[int, str, int]:
    _require_actor(request, user)
    key = f"user:{int(user.id)}"
    assert_key_not_limited(
        bucket="clientflow-release-admin-password", key=key,
        max_attempts=5, window_seconds=300,
        detail="For mange mislykkede godkendelser; prøv senere",
    )
    # Snapshot only in memory. Never persist password/hash/session version
    # in an order receipt, journal or audit row.
    authenticated = (int(user.id), user.hashed_password, user.token_version)
    if not verify_password(password, authenticated[1]):
        record_key_attempt(bucket="clientflow-release-admin-password", key=key, window_seconds=300)
        commit_audit_log(
            session, action="clientflow_release_admin_reauthentication_failed",
            request=request, actor=user, target_user=user,
            entity_type="clientflow_release_control", entity_id=1,
            status="failed", severity="warning", details={"reason": "wrong_password"},
        )
        raise HTTPException(status_code=403, detail="Adgangskoden er forkert")
    clear_key_rate_limit(bucket="clientflow-release-admin-password", key=key)
    return authenticated


def _require_locked_reauth(session: Session, actor_id: int, authenticated) -> User:
    """Revalidate the actor after client and release-control locks.

    No second password hash computation or rate-limit reset. A password
    change, session-version change or disabled/demoted actor denies new
    work; a previously committed receipt is still historical evidence.
    """
    from ..clientflow_managed_rollback_preparation import _actor
    actor = _actor(session, actor_id)
    if authenticated != (int(actor.id), actor.hashed_password, actor.token_version):
        raise HTTPException(status_code=409, detail="Administratorens sikkerhedstilstand er ændret; log ind igen")
    return actor


class RolloutDraftCreate(BaseModel):
    kind: str = Field(pattern="^(pilot|controlled)$")
    client_ids: list[int] = Field(min_length=1, max_length=25)
    source_version: str = Field(min_length=5, max_length=40, pattern=r"^\d+\.\d+\.\d+$")
    reason: str = Field(min_length=12, max_length=500)
    expires_in_hours: int = Field(ge=1, le=168)
    expected_revision: int = Field(ge=1)
    password: str = Field(min_length=1, max_length=256)

    @field_validator("reason")
    @classmethod
    def clean_reason(cls, value: str) -> str:
        clean = " ".join(value.split()).strip()
        if len(clean) < 12:
            raise ValueError("Begrundelse skal være mindst 12 tegn")
        return clean

    @field_validator("client_ids")
    @classmethod
    def unique_clients(cls, values: list[int]) -> list[int]:
        if any(type(v) is not int or v <= 0 for v in values) or len(values) != len(set(values)):
            raise ValueError("Klient-ID'er skal være positive, entydige heltal")
        return values


class PlanDecision(BaseModel):
    password: str = Field(min_length=1, max_length=256)
    expected_revision: int = Field(ge=1)



class RolloutPreviewRequest(BaseModel):
    """Read-only plan validation. Never an installation or a release approval."""

    client_ids: list[int] = Field(min_length=1, max_length=25)
    source_version: str = Field(min_length=5, max_length=40, pattern=r"^\d+\.\d+\.\d+$")
    target_release_id: str = Field(min_length=1, max_length=100)
    expected_revision: int = Field(ge=1)

    @field_validator("client_ids")
    @classmethod
    def unique_clients(cls, values: list[int]) -> list[int]:
        if any(type(v) is not int or v <= 0 for v in values) or len(values) != len(set(values)):
            raise ValueError("Klient-ID'er skal være positive, entydige heltal")
        return values


def _verify_live_planning_sources(session: Session, client_ids: list[int], source_version: str) -> None:
    """One bounded Status-domain query. No legacy version fallback or client writes.

    The proof is valid ONLY for creating an inert plan. A future installation
    must perform a separate, fresh client/credential/version attestation.
    """
    if compare_versions(source_version, "1.3.44") >= 0:
        raise HTTPException(status_code=409, detail="Kildeversionen skal være ældre end den stabile release")
    rows = session.exec(
        select(
            Client.id, Client.status, Client.deleted_at,
            ClientDomainStatus.agent_version, ClientDomainCredential.id,
        )
        .join(
            ClientDomainStatus,
            and_(ClientDomainStatus.client_id == Client.id,
                 ClientDomainStatus.domain == "status"),
            isouter=True,
        )
        .join(
            ClientDomainCredential,
            and_(ClientDomainCredential.id == ClientDomainStatus.credential_id,
                 ClientDomainCredential.client_id == Client.id,
                 ClientDomainCredential.domain == "status",
                 ClientDomainCredential.revoked_at.is_(None)),
            isouter=True,
        )
        .where(Client.id.in_(client_ids))
    ).all()
    if len(rows) != len(client_ids):
        raise HTTPException(status_code=409, detail="En eller flere valgte klienter findes ikke længere")
    for client_id, state, deleted_at, version, credential_id in rows:
        if state != "approved" or deleted_at is not None:
            raise HTTPException(status_code=409, detail="En valgt klient er ikke længere aktiv og godkendt")
        if _canonical_status_version(version, credential_id) != source_version:
            raise HTTPException(status_code=409, detail="Klientens senest rapporterede version har ændret sig; opdater listen")


@router.post("/preview")
def preview_rollout_plan(
    payload: RolloutPreviewRequest, request: Request, response: Response,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_superadmin_user),
):
    """Bounded server-side preview; cannot create an approval, plan or command."""
    _require_actor(request, user)
    _no_store(response)
    control = _bound_control(session)
    if control.revision != payload.expected_revision or control.stable_release_id != payload.target_release_id:
        raise HTTPException(status_code=409, detail="Releasepolitikken har ændret sig; hent den igen")
    _verify_live_planning_sources(session, payload.client_ids, payload.source_version)
    return {
        "planning_eligible": True,
        "deployment_authorized": False,
        "release_approved_for_deployment": False,
        "client_ids": sorted(payload.client_ids),
        "source_version": payload.source_version,
        "target_release_id": control.stable_release_id,
        "policy_revision": control.revision,
        "kind": "pilot" if len(payload.client_ids) == 1 else "controlled",
    }


def _wave_json(row: ClientFlowRolloutWave, client_ids: list[int]) -> dict:
    return {
        "id": row.id, "kind": row.kind, "state": row.state,
        "release_id": row.release_id, "bundle_sha256": row.bundle_sha256,
        "source_version": row.source_version, "client_ids": client_ids,
        "reason": row.reason, "created_at": row.created_at,
        "expires_at": row.expires_at, "revision": row.revision,
        "reviewed_for_planning": row.approved_at is not None,
        "reviewed_at": row.approved_at,
        # A reviewed plan is NEVER deployment authorization (target stays draft).
        "deployment_authorized": False,
    }


def _release_inventory(session: Session) -> dict:
    # One bounded, read-only inventory query on explicit superadmin refresh.
    # Client.client_version is a legacy column. The Status agent writes the
    # canonical version to client_domain_status; other Client pages project it
    # only in-memory. Never persist that projection or infer it from a wave.
    # Also verify that the status row belongs to an active, matching credential
    # so revoked or cross-client telemetry cannot appear as a selectable version.
    inventory_rows = session.exec(
        select(
            Client.id, Client.name, Client.locality, Client.organization_id,
            ClientDomainStatus.agent_version, ClientDomainStatus.reported_at,
            Organization.name.label("organization_name"),
            ClientDomainCredential.id.label("active_status_credential_id"),
        )
        .join(Organization, Client.organization_id == Organization.id, isouter=True)
        .join(
            ClientDomainStatus,
            and_(ClientDomainStatus.client_id == Client.id,
                 ClientDomainStatus.domain == "status"),
            isouter=True,
        )
        .join(
            ClientDomainCredential,
            and_(ClientDomainCredential.id == ClientDomainStatus.credential_id,
                 ClientDomainCredential.client_id == Client.id,
                 ClientDomainCredential.domain == "status",
                 ClientDomainCredential.revoked_at.is_(None)),
            isouter=True,
        )
        .where(Client.status == "approved", Client.deleted_at.is_(None))
        .order_by(Organization.name, Client.name, Client.id)
        .limit(1001)
    ).all()
    available_clients = [
        {
            "id": row[0], "name": row[1], "locality": row[2],
            "organization_id": row[3], "organization_name": row[6],
            "reported_version": _canonical_status_version(row[4], row[7]),
            "version_reported_at": row[5] if row[7] is not None else None,
        }
        for row in inventory_rows[:1000]
    ]
    # Event-triggered read only: one indexed, bounded query on the existing
    # superadmin page request. No background polling, no new Neon writes.
    # Source is the durable deployment state machine (never an inert wave plan).
    deployment_rows = session.exec(
        select(ClientFlowDeployment, Client.name)
        .join(Client, ClientFlowDeployment.client_id == Client.id)
        .where(ClientFlowDeployment.completed_at.is_not(None))
        .order_by(ClientFlowDeployment.completed_at.desc(), ClientFlowDeployment.id.desc())
        .limit(20)
    ).all()
    from .. import clientflow_managed_rollout as managed
    def deployment_summary(item, name):
        return {
            "id": item.id,
            "client_id": item.client_id,
            "client_name": name,
            "target_version": item.target_version,
            "target_release_id": item.target_release_id,
            "state": item.state,
            "requested_at": item.requested_at,
            "state_updated_at": item.state_updated_at,
            "completed_at": item.completed_at,
            "observed_release_id": item.observed_release_id,
            "failure_code": item.failure_code,
            "failure_message": (item.failure_message or "")[:240] or None,
        }
    recent_deployments = [deployment_summary(item, name) for item, name in deployment_rows]
    # Active work is independent of the last 20 historical entries. The
    # partial unique active-client index bounds this to one row per client.
    # An oversized inventory must not be presented as complete.
    active_rows = session.exec(
        select(ClientFlowDeployment, Client.name)
        .join(Client, ClientFlowDeployment.client_id == Client.id)
        .where(ClientFlowDeployment.completed_at.is_(None))
        .order_by(ClientFlowDeployment.requested_at, ClientFlowDeployment.id)
        .limit(1001)
    ).all()
    active_summaries = [deployment_summary(item, name) for item, name in active_rows[:1000]]
    managed_ids = [item.id for item, _ in active_rows[:1000] if managed.is_managed(item)]
    if managed_ids:
        from ..clientflow_update_models import ClientFlowDeploymentEvent
        admitted = set(session.exec(select(ClientFlowDeploymentEvent.deployment_id).where(
            ClientFlowDeploymentEvent.deployment_id.in_(managed_ids),
            ClientFlowDeploymentEvent.event_type == managed.SLOT_EVENT)).all())
        for row in active_summaries:
            if row["id"] in managed_ids:
                row["queue_status"] = "admitted" if row["id"] in admitted else "queued"
    return {
        "active_deployments": active_summaries,
        "active_deployments_complete": len(active_rows) <= 1000,
        "recent_deployments": recent_deployments,
        "available_clients": available_clients,
        "client_inventory_complete": len(inventory_rows) <= 1000,
    }


def _standard_baseline_status(session: Session, catalog: dict) -> dict:
    # Read-only: do not infer permission from a catalog or a DB flag.
    # Actual authorization is separately rechecked by the new order endpoint.
    try:
        validate_baseline_catalog(catalog)
    except StandardReleaseDenied as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    control = session.get(ClientFlowReleaseControl, 1)
    bound = bool(control is not None and control.stable_release_id == BASELINE_ID
                 and _SHA256.fullmatch(control.stable_bundle_sha256 or ""))
    successor_review = False
    if bound:
        try:
            require_closed_baseline(catalog, control.model_dump(), control.revision)
            successor_review = True
        except (Pilot1251Denied, Pilot1250Denied, StandardReleaseDenied):
            pass
    return {
        **_release_inventory(session),
        "phase": "standard_baseline",
        "successor_pilot_review_available": successor_review,
        "revision": control.revision if bound else None,
        "cutover_enabled": control.cutover_enabled if bound else False,
        "fleet_open": control.fleet_open if bound else False,
        "stable_release_id": BASELINE_ID, "stable_version": BASELINE_VERSION,
        "available_releases": [{"release_id": BASELINE_ID, "version": BASELINE_VERSION,
                                "status": "stable", "deployment_authorized": False}],
        "standard_order_review_available": bool(bound and control.cutover_enabled is True
                                                and control.fleet_open is True),
        "authorization_active": False,
        "rollback_available": False,
        "fresh_install_open": False,
        "waves": [],
    }


def _qualification_review_fields(session):
    from ..clientflow_qualification_authority import (
        require_enabled_control, qualification_mode, incoming_client_id,
    )
    try:
        _, policy, control = require_enabled_control(session)
        if qualification_mode() == "incoming":
            return {"qualification_review_available": True, "qualification_scope": {
                "mode": "incoming", "client_id": incoming_client_id(),
                "source_release_id": policy.source["target_release_id"],
                "source_version": policy.source["target_version"],
                "target_release_id": policy.target["target_release_id"],
                "target_version": policy.target["target_version"],
                "revision": control.revision}}
        return {"qualification_review_available": True}
    except (ValueError, RuntimeError, OSError):
        return {"qualification_review_available": False}


def _closed_1251_status(session: Session, catalog: dict) -> dict:
    control = session.get(ClientFlowReleaseControl, 1)
    if control is None:
        raise HTTPException(status_code=503, detail="Releasebinding mangler")
    try:
        mode = require_closed_standard_control(catalog, control.model_dump(), allow_predecessor=True)
    except (Pilot1251Denied, Pilot1250Denied, StandardReleaseDenied) as exc:
        raise HTTPException(status_code=503, detail="Lukket 1251-reference kunne ikke verificeres") from exc
    from .. import clientflow_managed_rollout as managed
    policy = managed.current_policy()
    managed_available = False
    try:
        managed.require_control(session, policy)
        managed_available = True
    except (ValueError, RuntimeError, OSError):
        pass
    return {
        **_release_inventory(session),
        **_qualification_review_fields(session),
        "managed_rollout": {"review_available": managed_available,
            "target_release_id": policy.target["target_release_id"],
            "target_version": policy.target["target_version"],
            "source_version": policy.source["target_version"],
            "source_versions": managed.source_versions(policy),
            "compatibility": managed.compatibility_projection(policy),
            "revision": policy.revision, "max_clients": managed.MAX_ORDER_CLIENTS,
            "max_concurrent": managed.MAX_CONCURRENT_DEPLOYMENTS},
        "phase": "standard_baseline",
        "successor_pilot_review_available": False,
        "closed_standard_transition_pending": mode == "pending",
        "revision": control.revision,
        "cutover_enabled": False, "fleet_open": False,
        "stable_release_id": SUCCESSOR_ID, "stable_version": SUCCESSOR_VERSION,
        "available_releases": [{"release_id": SUCCESSOR_ID, "version": SUCCESSOR_VERSION,
                                "status": "stable", "deployment_authorized": False}],
        "standard_order_review_available": False, "authorization_active": False,
        "rollback_available": False, "fresh_install_open": False, "waves": [],
    }


def _managed_update_blocker(policy, stable, pending, available):
    """Advisory explanation of the existing verified authority decision."""
    if available:
        return None
    if pending:
        return "standard_binding_pending"
    if not policy.enabled:
        return ("no_newer_release" if stable["target_release_id"] == policy.target["target_release_id"]
                else "transition_closed")
    return "control_not_verified"


def _managed_standard_status(session, catalog):
    from .. import clientflow_managed_rollout as managed
    from ..clientflow_local_repair import pending_repair_inventory
    from ..clientflow_managed_rollback_preparation import pending_rollback_inventory, rollback_execution_capacity
    from ..clientflow_managed_rollback_delivery import delivery_enabled
    from ..clientflow_managed_rollback_closure import recent_rollback_history
    control = session.get(ClientFlowReleaseControl, 1)
    if control is None:
        raise HTTPException(status_code=503, detail="Releasebinding mangler")
    try:
        policy = managed.current_policy()
        pending = False
        if not policy.enabled and catalog.get("catalog_sequence") == policy.target["target_release_sequence"]:
            from ..clientflow_managed_release_registry import closed_promotion_mode
            managed.require_managed_interlocks()
            pending = closed_promotion_mode(managed.load_registry(), catalog, control.model_dump()) == "pending"
        stable = policy.source if pending else managed.require_managed_binding(catalog, control)
    except (ValueError, RuntimeError, OSError) as exc:
        raise HTTPException(status_code=503, detail="Managed standardbinding kunne ikke verificeres") from exc
    available = False
    try:
        managed.require_control(session, policy)
        available = True
    except (ValueError, RuntimeError, OSError):
        pass
    return {**_release_inventory(session), **pending_repair_inventory(session),
        **pending_rollback_inventory(session, include_queue=True),
        **recent_rollback_history(session),
        "rollback_execution_capacity": rollback_execution_capacity(session),
        "rollback_execution_enabled": delivery_enabled(),
        "phase": "standard_baseline", "managed_catalog": True,
        "closed_standard_transition_pending": pending,
        "stable_release_id": stable["target_release_id"], "stable_version": stable["target_version"],
        "revision": control.revision, "cutover_enabled": False, "fleet_open": False,
        "authorization_active": False, "standard_order_review_available": False,
        "successor_pilot_review_available": False, "fresh_install_open": False, "rollback_available": False,
        "available_releases": [{"release_id": stable["target_release_id"],
            "version": stable["target_version"], "status": "stable", "deployment_authorized": False}],
        **_qualification_review_fields(session),
        "managed_rollout": {"review_available": available,
            "review_blocker": _managed_update_blocker(policy, stable, pending, available),
            "target_release_id": policy.target["target_release_id"],
            "target_version": policy.target["target_version"], "source_version": policy.source["target_version"],
            "source_versions": managed.source_versions(policy),
            "compatibility": managed.compatibility_projection(policy), "revision": policy.revision,
            "max_clients": managed.MAX_ORDER_CLIENTS, "max_concurrent": managed.MAX_CONCURRENT_DEPLOYMENTS},
        "waves": []}


@router.get("")
def read_release_administration(
    request: Request,
    response: Response,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_superadmin_user),
):
    _require_actor(request, user)
    _no_store(response)
    try:
        catalog = load_catalog()
    except ClientFlowCatalogError as exc:
        raise HTTPException(status_code=503, detail="Releasekatalogets kryptografiske autoritet er utilgængelig") from exc
    if catalog.get("managed_closed_standard") is True:
        return {**_managed_standard_status(session, catalog), "receipt_actor_id": int(user.id)}
    if catalog.get("catalog_sequence") == SUCCESSOR_SEQUENCE:
        return _closed_1251_status(session, catalog)
    if catalog.get("catalog_sequence") == BASELINE_SEQUENCE:
        return _standard_baseline_status(session, catalog)
    control = _bound_control(session)
    # A read-only, fail-closed gate matrix reuses the already verified
    # singleton/catalog; it never creates an extra DB query on kiosk hotpaths.
    release_readiness = planning_readiness(
        release_id=control.stable_release_id,
        bundle_sha256=control.stable_bundle_sha256,
        catalog=load_catalog(),
        approval_bundle_sha256=_approved_lock()["approved_bundle_sha256"],
        control_revision=control.revision,
        cutover_enabled=control.cutover_enabled,
        fleet_open=control.fleet_open,
        fresh_install_open=control.fresh_install_open,
        physical_acceptance=False,
        exact_update_only_pilot_catalog=(
            validated_catalog_mode_1248(active_catalog=load_catalog()) == "update_only_1248_pilot_catalog"
            if load_catalog().get("catalog_sequence") == 1248
            else validated_catalog_mode_1247(active_catalog=load_catalog()) == "update_only_1247_pilot_catalog"
            if load_catalog().get("catalog_sequence") == 1247
            else validated_catalog_mode(active_catalog=load_catalog()) == "update_only_1246_pilot_catalog"
        ),
    )
    try:
        staged_pilot = (
            staged_pilot_summary_1248(active_catalog=load_catalog())
            if load_catalog().get("catalog_sequence") == 1248
            else staged_pilot_summary_1247(active_catalog=load_catalog())
            if load_catalog().get("catalog_sequence") == 1247
            else staged_pilot_summary(active_catalog=load_catalog())
        )
    except (PilotStageDenied, ClientFlowPilot1246Denied,
            PilotStage1247Denied, ClientFlowPilot1247Denied,
            PilotStage1248Denied, ClientFlowPilot1248Denied) as exc:
        raise HTTPException(status_code=503, detail="Pilotkandidatens godkendte kildestatus kan ikke verificeres") from exc
    waves = session.exec(
        select(ClientFlowRolloutWave)
        .order_by(ClientFlowRolloutWave.created_at.desc())
        .limit(50)
    ).all()
    if waves:
        targets = session.exec(
            select(ClientFlowRolloutTarget)
            .where(ClientFlowRolloutTarget.wave_id.in_([w.id for w in waves]))
            .order_by(ClientFlowRolloutTarget.client_id)
        ).all()
    else:
        targets = []
    ids: dict[str, list[int]] = {}
    for target in targets:
        ids.setdefault(target.wave_id, []).append(target.client_id)
    return {
        **_release_inventory(session),
        "available_releases": [{
            "release_id": control.stable_release_id,
            "version": "1.3.44", "status": "stable",
            "bundle_sha256": control.stable_bundle_sha256,
            "deployment_authorized": False,
        }],
        "phase": "additive_draft_only",  # 61A compatibility: all targets remain drafts.
        "planning_review_available": True,
        "authorization_active": False,
        "stable_release_id": control.stable_release_id,
        "stable_version": "1.3.44",
        "bundle_sha256": control.stable_bundle_sha256,
        "fresh_install_open": False,
        "fleet_open": False,
        "cutover_enabled": False,
        "physical_pilot_accepted": False,
        "revision": control.revision,
        "waves": [_wave_json(w, ids.get(w.id, [])) for w in waves],
        "release_readiness": release_readiness,
        "staged_pilot_candidate": staged_pilot,
    }


@router.post("/drafts", status_code=201)
def create_rollout_draft(
    payload: RolloutDraftCreate,
    request: Request,
    response: Response,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_superadmin_user),
):
    _no_store(response)
    _reauth(request, session, user, payload.password)
    control = _bound_control(session, lock=True)
    if control.revision != payload.expected_revision:
        raise HTTPException(status_code=409, detail="Releasepolitikken har ændret sig; hent den igen")
    # All candidates are only PLANS. No hard-coded pilot identity: operators
    # must verify the actual physical device at the separate pilot gate.
    if payload.kind == "pilot" and len(payload.client_ids) != 1:
        raise HTTPException(status_code=409, detail="En pilotplan må kun have én klient")
    if payload.kind == "controlled" and len(payload.client_ids) < 2:
        raise HTTPException(status_code=409, detail="En kontrolleret bølge kræver mindst to klienter")
    # Identical authoritative verification is repeated under the locked policy,
    # even if the UI preview passed earlier. A preview is never authorization.
    _verify_live_planning_sources(session, payload.client_ids, payload.source_version)
    now = _utcnow()
    wave = ClientFlowRolloutWave(
        id=str(uuid4()), kind=payload.kind, state="draft",
        release_id=control.stable_release_id, bundle_sha256=control.stable_bundle_sha256,
        source_version=payload.source_version, reason=payload.reason,
        created_by_user_id=int(user.id), created_at=now,
        expires_at=now + timedelta(hours=payload.expires_in_hours), revision=1,
    )
    session.add(wave)
    # The target rows reference this wave through a non-deferrable FK.  Without
    # an ORM relationship SQLAlchemy may flush targets before their parent,
    # which SQLite (FK checks off by default) misses but PostgreSQL rejects.
    # Flush ONLY the parent now; the transaction still commits atomically below.
    session.flush()
    for client_id in payload.client_ids:
        session.add(ClientFlowRolloutTarget(
            id=str(uuid4()), wave_id=wave.id, client_id=client_id,
            state="draft", created_at=now, expires_at=wave.expires_at,
        ))
    add_audit_log(
        session, action="clientflow_rollout_draft_created", request=request,
        actor=user, entity_type="clientflow_rollout_wave", entity_label=wave.id,
        severity="warning", details={
            "wave_id": wave.id, "kind": wave.kind,
            "release_id": wave.release_id, "bundle_sha256": wave.bundle_sha256,
            "client_ids": payload.client_ids, "expiry": wave.expires_at.isoformat(),
            "phase": "inert_draft_only",
        },
    )
    queue_release_admin_wakeup(session)
    session.commit()
    return _wave_json(wave, payload.client_ids)


def _locked_plan(session: Session, wave_id: str, expected_revision: int, control: ClientFlowReleaseControl):
    if not re.fullmatch(r"[0-9a-fA-F-]{36}", wave_id):
        raise HTTPException(status_code=404, detail="Udrulningsplanen findes ikke")
    wave = session.exec(
        select(ClientFlowRolloutWave).where(ClientFlowRolloutWave.id == wave_id).with_for_update()
    ).first()
    if wave is None:
        raise HTTPException(status_code=404, detail="Udrulningsplanen findes ikke")
    if wave.revision != expected_revision:
        raise HTTPException(status_code=409, detail="Udrulningsplanen er ændret; hent den igen")
    if wave.release_id != control.stable_release_id or wave.bundle_sha256 != control.stable_bundle_sha256:
        raise HTTPException(status_code=409, detail="Planens release afviger fra låst stabil version")
    targets = session.exec(
        select(ClientFlowRolloutTarget)
        .where(ClientFlowRolloutTarget.wave_id == wave.id)
        .order_by(ClientFlowRolloutTarget.client_id)
        .with_for_update()
    ).all()
    if not targets or any(t.state != "draft" or t.consumed_deployment_id is not None for t in targets):
        raise HTTPException(status_code=409, detail="Planmålene er ikke længere inaktive kladder")
    return wave, targets


def _plan_audit(session: Session, request: Request, user: User, wave: ClientFlowRolloutWave, action: str, targets: list[ClientFlowRolloutTarget]):
    add_audit_log(
        session, action=action, request=request,
        actor=user, entity_type="clientflow_rollout_wave", entity_label=wave.id,
        severity="warning", details={
            "wave_id": wave.id, "revision": wave.revision,
            "state": wave.state, "client_ids": [t.client_id for t in targets],
            "release_id": wave.release_id, "bundle_sha256": wave.bundle_sha256,
            "planning_only": True, "deployment_authorized": False,
        },
    )


@router.post("/drafts/{wave_id}/review")
def review_rollout_plan(
    wave_id: str, payload: PlanDecision, request: Request, response: Response,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_superadmin_user),
):
    """Record review intent without creating approved targets or permissions."""
    _no_store(response)
    _reauth(request, session, user, payload.password)
    control = _bound_control(session, lock=True)
    wave, targets = _locked_plan(session, wave_id, payload.expected_revision, control)
    if wave.state != "draft" or wave.approved_at is not None or wave.expires_at <= _utcnow():
        raise HTTPException(status_code=409, detail="Kun en aktiv, ikke-gennemgået kladde kan gennemgås")
    for target in targets:
        client = session.get(Client, target.client_id)
        if client is None or client.status != "approved" or client.deleted_at is not None:
            raise HTTPException(status_code=409, detail="Klientens godkendelse eller status er ændret")
    # Deliberately keep wave.state='draft' and target.state='draft'.
    # Existing 61A cutover and live deployments never authorize this review.
    wave.approved_at = _utcnow()
    wave.approved_by_user_id = int(user.id)
    wave.revision += 1
    _plan_audit(session, request, user, wave, "clientflow_rollout_plan_reviewed", targets)
    queue_release_admin_wakeup(session)
    session.commit()
    return {"id": wave.id, "state": wave.state, "revision": wave.revision,
            "reviewed_for_planning": True, "deployment_authorized": False}


@router.post("/drafts/{wave_id}/pause")
def pause_rollout_plan(
    wave_id: str, payload: PlanDecision, request: Request, response: Response,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_superadmin_user),
):
    _no_store(response)
    _reauth(request, session, user, payload.password)
    control = _bound_control(session, lock=True)
    wave, targets = _locked_plan(session, wave_id, payload.expected_revision, control)
    if wave.state != "draft" or wave.approved_at is None or wave.expires_at <= _utcnow():
        raise HTTPException(status_code=409, detail="Kun en gennemgået, aktiv plan kan sættes på pause")
    wave.state = "paused"
    wave.revision += 1
    _plan_audit(session, request, user, wave, "clientflow_rollout_plan_paused", targets)
    queue_release_admin_wakeup(session)
    session.commit()
    return {"id": wave.id, "state": "paused", "revision": wave.revision, "deployment_authorized": False}


@router.post("/drafts/{wave_id}/resume")
def resume_rollout_plan(
    wave_id: str, payload: PlanDecision, request: Request, response: Response,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_superadmin_user),
):
    _no_store(response)
    _reauth(request, session, user, payload.password)
    control = _bound_control(session, lock=True)
    wave, targets = _locked_plan(session, wave_id, payload.expected_revision, control)
    if wave.state != "paused" or wave.approved_at is None or wave.expires_at <= _utcnow():
        raise HTTPException(status_code=409, detail="Kun en gyldig, pauset plan kan genoptages")
    for target in targets:
        client = session.get(Client, target.client_id)
        if client is None or client.status != "approved" or client.deleted_at is not None:
            raise HTTPException(status_code=409, detail="Klientens godkendelse eller status er ændret")
    wave.state = "draft"  # NEVER approved: this is still an inert reviewed plan.
    wave.revision += 1
    _plan_audit(session, request, user, wave, "clientflow_rollout_plan_resumed", targets)
    queue_release_admin_wakeup(session)
    session.commit()
    return {"id": wave.id, "state": "draft", "revision": wave.revision,
            "reviewed_for_planning": True, "deployment_authorized": False}


@router.post("/drafts/{wave_id}/cancel")
def cancel_rollout_draft(
    wave_id: str, payload: PlanDecision, request: Request, response: Response,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_superadmin_user),
):
    _no_store(response)
    _reauth(request, session, user, payload.password)
    control = _bound_control(session, lock=True)
    wave, targets = _locked_plan(session, wave_id, payload.expected_revision, control)
    if wave.state not in ("draft", "paused"):
        raise HTTPException(status_code=409, detail="Kun en inaktiv, uforbrugt plan kan annulleres")
    wave.state = "cancelled"
    wave.revision += 1
    for target in targets:
        target.state = "revoked"
    _plan_audit(session, request, user, wave, "clientflow_rollout_draft_cancelled", targets)
    queue_release_admin_wakeup(session)
    session.commit()
    return {"id": wave.id, "state": "cancelled", "revision": wave.revision,
            "deployment_authorized": False}



# No legacy draft/planning mutations or version-specific catalog fallback in
# the running administration API. Historic router remains offline-test-only.
managed_router = APIRouter(prefix="/clientflow/release-administration",
                           tags=["clientflow-release-administration"])


@managed_router.get("/live-browser-checkpoint/{client_id}")
async def live_browser_checkpoint(
    client_id: int,
    request: Request,
    response: Response,
    challenge: str | None = None,
    user: User = Depends(get_current_superadmin_user_for_io),
    token: str = Depends(oauth2_scheme),
):
    """Bounded live observation; optional server integrity envelope."""
    import os
    from sqlalchemy import text
    from sqlalchemy.exc import SQLAlchemyError
    from starlette.concurrency import run_in_threadpool
    from ..auth import get_access_token_session_binding, require_active_browser_auth_session_binding
    from ..db import engine, IS_PRODUCTION
    from ..clientflow_machine_install import DB_URL
    from ..rate_limit import enforce_key_rate_limit
    from .. import clientflow_operator_browser_checkpoint as checkpoint
    from ..clientflow_operator_checkpoint_diagnostics import CheckpointTrace
    from .native_rdp_tunnel import operator_checkpoint_identity

    _require_actor(request, user)
    _no_store(response)
    await run_in_threadpool(enforce_key_rate_limit, bucket="clientflow-live-browser-checkpoint",
                            key=str(user.id), max_attempts=20, window_seconds=60)
    runtime = os.environ.get("RENDER_GIT_COMMIT", "")
    if (not IS_PRODUCTION or engine.dialect.name != "postgresql"
            or os.environ.get("DATABASE_URL") != DB_URL
            or not re.fullmatch(r"[a-f0-9]{40}", runtime)):
        raise HTTPException(503, "Live-kvalifikation er ikke tilgængelig")
    binding = get_access_token_session_binding(token, user)
    user_id, version = int(user.id), int(user.token_version or 0)

    trace = CheckpointTrace()

    def read(relay):
        trace.mark("snapshot_acquire")
        with engine.connect() as conn:
            with conn.begin():
                trace.mark("snapshot_configure")
                conn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
                conn.execute(text("SET LOCAL statement_timeout = '10s'"))
                conn.execute(text("SET LOCAL lock_timeout = '2s'"))
                if conn.execute(text("SHOW transaction_read_only")).scalar_one() != "on":
                    raise ValueError("Read-only checkpoint transaction required")
                trace.mark("snapshot_auth")
                with Session(bind=conn, autoflush=False) as session:
                    current = session.get(User, user_id)
                    if current is None or not current.is_active or not current.is_superadmin:
                        raise HTTPException(403, "Kun aktiv superadministrator")
                    verified = require_active_browser_auth_session_binding(session, token=token, user=current)
                    if verified != binding or int(current.token_version or 0) != version:
                        raise HTTPException(401, "Sessionen er ændret")
                    trace.mark("snapshot_observe")
                    result = checkpoint.observe(session, client_id, user_id=user_id,
                        auth_binding=binding, runtime_commit=runtime,
                        now=datetime.now(timezone.utc), relay=relay, trace=trace)
                    trace.mark("snapshot_release")
                    return result

    try:
        # The in-memory relay/control registries are event-loop owned.
        # The blocking PostgreSQL work runs in a worker; reject replacement
        # or closure during that observation rather than exporting stale data.
        trace.mark("relay_before")
        relay = operator_checkpoint_identity(client_id, user_id, binding, version)
        result = await run_in_threadpool(read, relay)
        trace.mark("relay_after")
        if operator_checkpoint_identity(client_id, user_id, binding, version) != relay:
            raise ValueError("Native relay changed during checkpoint")
        if challenge is not None:
            trace.mark("seal")
            from .. import clientflow_operator_browser_receipt as receipt
            return receipt.seal(challenge,result)
        return result
    except (*checkpoint.DENIED, SQLAlchemyError) as exc:
        trace.denied(exc, database=isinstance(exc, SQLAlchemyError))
        raise HTTPException(409, "Live-kvalifikationens aktuelle evidens mangler") from None


@managed_router.get("/live-browser-order-receipts/{client_id}")
def live_browser_order_receipts(client_id: int, request: Request, response: Response,
    user: User = Depends(get_current_superadmin_user_for_io), token: str = Depends(oauth2_scheme)):
    """Find only this active actor's existing receipts in a read-only snapshot."""
    import os
    from sqlalchemy import text
    from sqlalchemy.exc import SQLAlchemyError
    from ..auth import get_access_token_session_binding, require_active_browser_auth_session_binding
    from ..db import IS_PRODUCTION, engine
    from ..clientflow_machine_install import DB_URL
    from ..rate_limit import enforce_key_rate_limit
    from ..clientflow_qualification_installation import resolve
    from .. import clientflow_operator_browser_receipt as receipt
    from .. import clientflow_operator_order_receipts as orders
    import hashlib

    _require_actor(request,user)
    _no_store(response)
    enforce_key_rate_limit(bucket="clientflow-live-browser-order-receipts",
                           key=str(user.id),max_attempts=6,window_seconds=600)
    if (not IS_PRODUCTION or engine.dialect.name!="postgresql"
            or os.environ.get("DATABASE_URL")!=DB_URL
            or not re.fullmatch(r"[a-f0-9]{40}",os.environ.get("RENDER_GIT_COMMIT",""))):
        raise HTTPException(503,"Browserkvitteringshistorik er ikke tilgængelig")
    binding=get_access_token_session_binding(token,user)
    user_id,version=int(user.id),int(user.token_version or 0)
    try:
        public_key = receipt.key_bytes()
        if public_key is None:
            raise HTTPException(503,"Browserkvitteringshistorik er ikke tilgængelig")
        with engine.connect() as conn:
            with conn.begin():
                conn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
                conn.execute(text("SET LOCAL statement_timeout = '10s'"))
                conn.execute(text("SET LOCAL lock_timeout = '2s'"))
                if conn.execute(text("SHOW transaction_read_only")).scalar_one()!="on":
                    raise ValueError("Read-only order history required")
                with Session(bind=conn,autoflush=False) as session:
                    current=session.get(User,user_id)
                    if current is None or not current.is_active or not current.is_superadmin:
                        raise HTTPException(403,"Kun aktiv superadministrator")
                    verified=require_active_browser_auth_session_binding(session,token=token,user=current)
                    if verified!=binding or int(current.token_version or 0)!=version:
                        raise HTTPException(401,"Sessionen er ændret")
                    resolve(session,client_id)
                    result = orders.discover(session,client_id,user_id,now=datetime.now(timezone.utc))
        # Content-free admission metadata, exposed only after the actual
        # active ordinary login and selected-client read have been verified.
        if receipt.key_bytes() != public_key:
            raise ValueError("Trusted browser key changed during admission")
        response.headers["X-ClientFlow-Operator-Key-Id"] = hashlib.sha256(public_key).hexdigest()
        response.headers["X-ClientFlow-Runtime-Commit"] = os.environ["RENDER_GIT_COMMIT"]
        return result
    except (*receipt.DENIED,SQLAlchemyError):
        raise HTTPException(409,"Browserkvitteringshistorik kunne ikke verificeres") from None


class LiveBrowserReceiptBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    report: dict
    signature: str = Field(pattern=r"^[a-f0-9]{128}$")


@managed_router.post("/live-browser-receipt/{client_id}")
async def live_browser_receipt(
    client_id: int,
    body: LiveBrowserReceiptBody,
    request: Request,
    response: Response,
    user: User = Depends(get_current_superadmin_user_for_io),
    token: str = Depends(oauth2_scheme),
):
    """Record only a separately trusted runner's exact signed observation."""
    import asyncio
    import os
    from concurrent.futures import TimeoutError as FutureTimeout
    from sqlalchemy import text
    from sqlalchemy.exc import SQLAlchemyError
    from starlette.concurrency import run_in_threadpool
    from ..auth import get_access_token_session_binding, require_active_browser_auth_session_binding
    from ..db import engine, IS_PRODUCTION
    from ..clientflow_machine_install import DB_URL
    from ..rate_limit import enforce_key_rate_limit
    from .. import clientflow_operator_browser_receipt as receipt
    from .native_rdp_tunnel import operator_checkpoint_identity

    _require_actor(request,user)
    _no_store(response)
    await run_in_threadpool(enforce_key_rate_limit,bucket="clientflow-live-browser-receipt",
                            key=str(user.id),max_attempts=4,window_seconds=600)
    runtime=os.environ.get("RENDER_GIT_COMMIT","")
    if (not IS_PRODUCTION or engine.dialect.name!="postgresql"
            or os.environ.get("DATABASE_URL")!=DB_URL
            or not re.fullmatch(r"[a-f0-9]{40}",runtime)):
        raise HTTPException(503,"Betroet browserkvalifikation er ikke tilgængelig")
    # Bound the nested shape before canonical signature processing.
    if len(await request.body())>16384:
        raise HTTPException(413,"Browserkvitteringen er for stor")
    binding=get_access_token_session_binding(token,user)
    user_id,version=int(user.id),int(user.token_version or 0)
    loop = asyncio.get_running_loop()

    async def current_relay():
        return operator_checkpoint_identity(client_id,user_id,binding,version)

    def write(relay):
        with Session(engine) as session:
            session.execute(text("SET LOCAL statement_timeout = '10s'"))
            session.execute(text("SET LOCAL lock_timeout = '2s'"))
            current=session.get(User,user_id)
            if current is None or not current.is_active or not current.is_superadmin:
                raise HTTPException(403,"Kun aktiv superadministrator")
            verified=require_active_browser_auth_session_binding(session,token=token,user=current)
            if verified!=binding or int(current.token_version or 0)!=version:
                raise HTTPException(401,"Sessionen er ændret")
            result=receipt.record(session,client_id,user_id=user_id,auth_binding=binding,
                runtime_commit=runtime,relay=relay,report=body.report,signature=body.signature,
                now=datetime.now(timezone.utc))
            # Flush before the final live relay snapshot, and do not access
            # the event-loop-owned registry directly from this worker.
            session.flush()
            # Do not let an unexpectedly blocked loop keep the Client row
            # locked indefinitely. Failure to obtain a current relay snapshot
            # within the existing database lock budget is a denial, never PASS.
            snapshot = asyncio.run_coroutine_threadsafe(current_relay(), loop)
            try:
                live = snapshot.result(timeout=2.0)
            except FutureTimeout:
                snapshot.cancel()
                raise ValueError("Native relay snapshot unavailable before receipt commit") from None
            if live != relay:
                raise ValueError("Native relay changed before receipt commit")
            session.commit()
            return result
    try:
        if receipt.key_bytes() is None:
            raise HTTPException(503,"Betroet browsernøgle er ikke registreret")
        relay=operator_checkpoint_identity(client_id,user_id,binding,version)
        if relay is None:
            raise ValueError("No current ordinary relay")
        result = await run_in_threadpool(write,relay)
        # Notification is emitted only after the trusted journal commit.
        from ..clientflow_qualification_evidence_snapshot import request_refresh
        request_refresh()
        return result
    except (*receipt.DENIED, SQLAlchemyError):
        raise HTTPException(409,"Browserkvitteringen kunne ikke verificeres") from None


@managed_router.get("")
def read_managed_release_administration(
    request: Request,
    response: Response,
    session: Session = Depends(get_session),
    user: User = Depends(get_current_superadmin_user),
):
    _require_actor(request, user)
    _no_store(response)
    try:
        catalog = load_catalog()
    except ClientFlowCatalogError as exc:
        raise HTTPException(status_code=503, detail="Releasekatalogets kryptografiske autoritet er utilgængelig") from exc
    if catalog.get("managed_closed_standard") is not True:
        raise HTTPException(status_code=503, detail="Managed standardkatalog kræves")
    return {**_managed_standard_status(session, catalog), "receipt_actor_id": int(user.id)}



class RetentionAbandonRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    reservation_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    password: str = Field(min_length=1, max_length=1024)
    confirmed: bool


class RotationInventoryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    survey_id: str = Field(pattern=r"^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$")
    expected_registry_fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")


@managed_router.get("/rotation-inventory")
def rotation_inventory_registry(request: Request, response: Response,
                                session: Session = Depends(get_session),
                                user: User = Depends(get_current_superadmin_user)):
    from ..clientflow_managed_release_registry import load_registry
    from ..clientflow_rotation_planning import fingerprint
    from ..clientflow_rotation_inventory import latest_batch_status
    _require_actor(request, user)
    _no_store(response)
    try:
        registry = load_registry()
        pin = fingerprint(registry)
        return {"registry_fingerprint": pin,
                "closed_registry": registry["active"]["enabled"] is False,
                "latest_batch": latest_batch_status(session, source_registry_fingerprint=pin),
                "rotation_authorized": False, "deletion_authorized": False}
    except (ValueError, RuntimeError, OSError) as exc:
        raise HTTPException(status_code=409, detail="Releaseinventar kunne ikke verificeres") from exc
    finally:
        session.rollback()


@managed_router.post("/rotation-inventory")
def request_rotation_inventory(payload: RotationInventoryRequest, request: Request,
                               response: Response, session: Session = Depends(get_session),
                               user: User = Depends(get_current_superadmin_user)):
    from ..clientflow_rotation_inventory import queue_surveys
    _require_actor(request, user)
    _no_store(response)
    try:
        result = queue_surveys(session, survey_id=payload.survey_id,
            expected_registry_fingerprint=payload.expected_registry_fingerprint, actor_user_id=int(user.id))
        session.commit()
        return result
    except (ValueError, RuntimeError, OSError) as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail="Samlet releaseinventar kunne ikke bestilles") from exc


@managed_router.get("/rotation-inventory/{survey_id}")
def read_rotation_inventory(survey_id: str, request: Request, response: Response,
                            session: Session = Depends(get_session),
                            user: User = Depends(get_current_superadmin_user)):
    from ..clientflow_rotation_inventory import batch_status
    _require_actor(request, user)
    _no_store(response)
    try:
        return batch_status(session, survey_id)
    except (ValueError, RuntimeError, OSError) as exc:
        raise HTTPException(status_code=409, detail="Releaseinventar kunne ikke verificeres") from exc
    finally:
        session.rollback()


@managed_router.get("/retention/clients/{client_id}")
def read_pending_retention(client_id: int, request: Request, response: Response,
                           operation_id: str | None = None,
                           session: Session = Depends(get_session),
                           user: User = Depends(get_current_superadmin_user)):
    from ..clientflow_retention_reservation import operator_status
    _require_actor(request, user)
    _no_store(response)
    try:
        result = operator_status(session, client_id=client_id, operation_id=operation_id)
        if result["operation"] is not None:
            from ..clientflow_retention_remote_recovery import status as remote_status
            result["operation"]["remote_recovery"] = remote_status(session, result["operation"])
        session.rollback()
        return result
    except (ValueError, RuntimeError) as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail="Retentionstatus kunne ikke verificeres") from exc


@managed_router.post("/retention/clients/{client_id}/{operation_id}/abandon")
def abandon_pending_retention(client_id: int, operation_id: str, payload: RetentionAbandonRequest,
                              request: Request, response: Response,
                              session: Session = Depends(get_session),
                              user: User = Depends(get_current_superadmin_user)):
    from ..clientflow_retention_reservation import operator_status, abandon_unissued
    _no_store(response)
    _reauth(request, session, user, payload.password)
    if payload.confirmed is not True:
        raise HTTPException(status_code=409, detail="Annullering skal bekræftes")
    try:
        prior = operator_status(session, client_id=client_id, operation_id=operation_id)["operation"]
        closure = abandon_unissued(session, client_id=client_id, operation_id=operation_id,
                                   reservation_sha256=payload.reservation_sha256, actor_user_id=int(user.id))
        if prior["state"] != "abandoned":
            client = session.get(Client, client_id)
            add_audit_log(session, action="clientflow_retention_abandoned", request=request,
                          actor=user, target_organization_id=client.organization_id,
                          entity_type="client", entity_id=client_id, entity_label=client.name,
                          severity="critical", is_critical=True,
                          details={"operation_id": operation_id,
                                   "reservation_sha256": payload.reservation_sha256})
            queue_release_admin_wakeup(session)
        session.commit()
        return {"state": "abandoned", "closure": closure, "deletion_authorized": False}
    except (ValueError, RuntimeError) as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail="Retention kan ikke annulleres sikkert") from exc



class RetentionRecoveryCredentialRequest(RetentionAbandonRequest):
    expected_key_id: str = Field(pattern=r"^[a-f0-9]{32}$")


@managed_router.post("/retention/clients/{client_id}/{operation_id}/recover-credential")
def authorize_retention_credential_recovery(client_id: int, operation_id: str,
                                             payload: RetentionRecoveryCredentialRequest, request: Request,
                                             response: Response, session: Session = Depends(get_session),
                                             user: User = Depends(get_current_superadmin_user)):
    from ..clientflow_update_auth import create_provisioning_token, ClientFlowUpdateAuthError
    _no_store(response)
    _reauth(request, session, user, payload.password)
    if payload.confirmed is not True:
        raise HTTPException(status_code=409, detail="Credential-recovery skal bekræftes")
    client = session.get(Client, client_id)
    if client is None:
        raise HTTPException(status_code=404, detail="Klient findes ikke")
    try:
        token, code = create_provisioning_token(session, client=client, created_by_user_id=int(user.id),
            retention_operation_id=operation_id, reservation_sha256=payload.reservation_sha256,
            expected_key_id=payload.expected_key_id)
        add_audit_log(session, action="clientflow_retention_credential_recovery_authorized",
                      request=request, actor=user, target_organization_id=client.organization_id,
                      entity_type="client", entity_id=client_id, entity_label=client.name,
                      severity="critical", is_critical=True,
                      details={"operation_id": operation_id, "reservation_sha256": payload.reservation_sha256,
                               "token_id": token.id, "expected_key_id": payload.expected_key_id})
        expires_at = token.expires_at
        session.commit()
        return {"code": code, "expires_at": expires_at, "purpose": "recovery",
                "operation_id": operation_id, "expected_key_id": payload.expected_key_id,
                "deletion_authorized": False}
    except (ClientFlowUpdateAuthError, ValueError, RuntimeError) as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail="Credential-recovery kunne ikke autoriseres") from exc



class RetentionRemotePrepareRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    reservation_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


@managed_router.post("/retention/clients/{client_id}/{operation_id}/remote-prepare")
def prepare_remote_retention_recovery(client_id: int, operation_id: str,
                                     payload: RetentionRemotePrepareRequest, request: Request,
                                     response: Response, session: Session = Depends(get_session),
                                     user: User = Depends(get_current_superadmin_user)):
    from ..clientflow_retention_remote_recovery import prepare
    _require_actor(request, user)
    _no_store(response)
    try:
        row = prepare(session, client_id=client_id, operation_id=operation_id,
                      reservation_sha256=payload.reservation_sha256, actor_user_id=int(user.id))
        command_id = row.id
        session.commit()
        return {"operation_id": operation_id, "command_id": command_id, "deletion_authorized": False}
    except (ValueError, RuntimeError) as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail="Remote recovery kunne ikke klargøres") from exc


@managed_router.post("/retention/clients/{client_id}/{operation_id}/remote-authorize")
def authorize_remote_retention_recovery(client_id: int, operation_id: str,
                                       payload: RetentionAbandonRequest, request: Request,
                                       response: Response, session: Session = Depends(get_session),
                                       user: User = Depends(get_current_superadmin_user)):
    from ..clientflow_retention_remote_recovery import authorize
    _no_store(response)
    _reauth(request, session, user, payload.password)
    if payload.confirmed is not True:
        raise HTTPException(status_code=409, detail="Credential-recovery skal bekræftes")
    try:
        row = authorize(session, client_id=client_id, operation_id=operation_id,
            reservation_sha256=payload.reservation_sha256, actor_user_id=int(user.id))
        command_id = row.id
        client = session.get(Client, client_id)
        add_audit_log(session, action="clientflow_retention_remote_recovery_authorized",
                      request=request, actor=user, target_organization_id=client.organization_id,
                      entity_type="client", entity_id=client_id, entity_label=client.name,
                      severity="critical", is_critical=True,
                      details={"operation_id": operation_id, "command_id": command_id,
                               "reservation_sha256": payload.reservation_sha256})
        session.commit()
        return {"operation_id": operation_id, "command_id": command_id, "deletion_authorized": False}
    except (ValueError, RuntimeError) as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail="Remote recovery kunne ikke autoriseres") from exc



@managed_router.get("/rollback/clients/{client_id}/preview")
def preview_managed_rollback(client_id: int, request: Request, response: Response,
                             session: Session = Depends(get_session),
                             user: User = Depends(get_current_superadmin_user)):
    from ..clientflow_rollback_readiness import review_managed_rollback
    _require_actor(request, user)
    _no_store(response)
    try:
        result = review_managed_rollback(session, client_id=client_id)
        return result
    finally:
        session.rollback()



class RollbackInventoryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    survey_id: str = Field(pattern=r"^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$")


@managed_router.post("/rollback/clients/{client_id}/inventory")
def request_rollback_inventory(client_id: int, payload: RollbackInventoryRequest,
                               request: Request, response: Response,
                               session: Session = Depends(get_session),
                               user: User = Depends(get_current_superadmin_user)):
    from ..clientflow_rollback_inventory import queue_inventory
    _require_actor(request, user)
    _no_store(response)
    try:
        result = queue_inventory(session, client_id=client_id, survey_id=payload.survey_id,
                                 actor_user_id=int(user.id))
        session.commit()
        return result
    except (ValueError, RuntimeError, OSError) as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail="Klientens releaseinventar kunne ikke bestilles") from exc


@managed_router.get("/rollback/clients/{client_id}/inventory/{survey_id}")
def read_rollback_inventory(client_id: int, survey_id: str, request: Request,
                            response: Response, session: Session = Depends(get_session),
                            user: User = Depends(get_current_superadmin_user)):
    from ..clientflow_rollback_inventory import read_inventory
    _require_actor(request, user)
    _no_store(response)
    try:
        return read_inventory(session, client_id=client_id, survey_id=survey_id,
                              actor_user_id=int(user.id))
    except (ValueError, RuntimeError, OSError) as exc:
        raise HTTPException(status_code=409, detail="Klientens releaseinventar kunne ikke verificeres") from exc
    finally:
        session.rollback()


class SelectedRollbackOrder(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    request_id: str = Field(pattern=r"^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$")
    survey_id: str = Field(pattern=r"^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$")
    source_id: str = Field(pattern=r"^clientflow-[0-9]+\.[0-9]+\.[0-9]+-seq-[1-9][0-9]*$", max_length=160)
    target_id: str = Field(pattern=r"^clientflow-[0-9]+\.[0-9]+\.[0-9]+-seq-[1-9][0-9]*$", max_length=160)
    expected_organization_id: int | None = Field(gt=0)
    expected_revision: int = Field(ge=1)
    reason: str = Field(min_length=3, max_length=500)
    password: str = Field(min_length=1, max_length=1024)
    confirmed: bool


@managed_router.post("/rollback/clients/{client_id}/orders")
def create_selected_rollback_order(client_id: int, payload: SelectedRollbackOrder,
                                   request: Request, response: Response,
                                   session: Session = Depends(get_session),
                                   user: User = Depends(get_current_superadmin_user)):
    from ..clientflow_selected_rollback import create
    _no_store(response)
    authenticated = _reauth(request, session, user, payload.password)
    if payload.confirmed is not True:
        raise HTTPException(status_code=409, detail="Rollback skal bekræftes")
    try:
        actor_id = int(user.id)
        result = create(session, client_id=client_id, actor_user_id=actor_id,
                        **payload.model_dump(exclude={"password", "confirmed"}),
                        reauthenticate=lambda: _require_locked_reauth(session, actor_id, authenticated))
        add_audit_log(session, action="clientflow_selected_rollback_requested", request=request, actor=user,
                      entity_type="client", entity_id=client_id, severity="critical", is_critical=True,
                      details={"operation_id": result["request"]["operation_id"],
                               "request_sha256": result["request_sha256"]})
        session.commit()
        return result
    except (ValueError, RuntimeError, OSError) as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail="Valgt rollback kunne ikke bestilles") from exc


@managed_router.get("/rollback/clients/{client_id}/orders/{request_id}")
def read_selected_rollback_receipt(client_id: int, request_id: str, request: Request,
                                   response: Response, session: Session = Depends(get_session),
                                   user: User = Depends(get_current_superadmin_user)):
    from .. import clientflow_managed_rollback_preparation as prep
    from ..system_control import lock_system_client
    _require_actor(request, user)
    _no_store(response)
    try:
        lock_system_client(session, client_id)
        row, body = prep._get(session, client_id, request_id)
        doc = body["request"]
        target = session.get(Client, client_id)
        prep.require(doc.get("schema_version") == 2 and doc["actor_user_id"] == int(user.id)
                     and target is not None and target.organization_id == doc["organization_id"],
                     "Selected rollback receipt scope differs")
        return prep._status(session, row, body)
    except (ValueError, RuntimeError, OSError) as exc:
        raise HTTPException(status_code=404, detail="Rollbackkvittering ikke fundet") from exc
    finally:
        session.rollback()


class RollbackPreparationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    source_id: str = Field(pattern=r"^clientflow-[0-9]+\.[0-9]+\.[0-9]+-seq-[1-9][0-9]*$", max_length=160)
    target_id: str = Field(pattern=r"^clientflow-[0-9]+\.[0-9]+\.[0-9]+-seq-[1-9][0-9]*$", max_length=160)
    password: str = Field(min_length=1, max_length=1024)
    confirmed: bool


# Bounded synchronous preparation, not a fleet execution queue. Each client
# independently verifies immutable package trust and installed history.
MAX_ROLLBACK_BATCH = 4
ROLLBACK_BATCH_RECEIPT = "managed_rollback_batch_receipt_v1"


class RollbackBatchTarget(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    client_id: int = Field(gt=0)
    expected_organization_id: int | None = Field(gt=0)
    source_id: str = Field(pattern=r"^clientflow-[0-9]+\.[0-9]+\.[0-9]+-seq-[1-9][0-9]*$", max_length=160)
    target_id: str = Field(pattern=r"^clientflow-[0-9]+\.[0-9]+\.[0-9]+-seq-[1-9][0-9]*$", max_length=160)


class RollbackBatchCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    expected_revision: int = Field(strict=True, ge=1)
    organization_scope: RolloutScope
    targets: list[RollbackBatchTarget] = Field(min_length=1, max_length=MAX_ROLLBACK_BATCH)
    password: str = Field(min_length=1, max_length=1024)
    confirmed: bool = Field(strict=True)


def _rollback_batch_digest(payload):
    from ..clientflow_local_retention_review import digest
    value = payload.model_dump(mode="json", exclude={"password", "request_id"})
    value["targets"].sort(key=lambda target: target["client_id"])
    if payload.confirmed is not True or len({t.client_id for t in payload.targets}) != len(payload.targets):
        raise ValueError("Invalid rollback batch")
    return digest(value)


def _rollback_batch_receipt(session, request_id, actor_id, *, expected_digest=None,
                            event_type=ROLLBACK_BATCH_RECEIPT):
    row = session.get(ClientFlowDeploymentEvent, str(request_id))
    if row is None:
        return None
    if (row.event_type != event_type or row.credential_id is not None
            or row.payload.get("actor_user_id") != actor_id):
        raise HTTPException(status_code=404, detail="Rollbackkvittering ikke fundet")
    if expected_digest is not None and row.payload.get("request_sha256") != expected_digest:
        raise HTTPException(status_code=409, detail="Rollbackbestillingsidentiteten er allerede brugt")
    return row.payload["result"]


@managed_router.get("/rollback/batches/{request_id}")
def read_rollback_batch_receipt(request_id: UUID, request: Request, response: Response,
    session: Session = Depends(get_session), user: User = Depends(get_current_superadmin_user)):
    _require_actor(request, user)
    _no_store(response)
    result = _rollback_batch_receipt(session, request_id, int(user.id))
    if result is None:
        raise HTTPException(status_code=404, detail="Rollbackkvittering ikke fundet")
    return result


@managed_router.post("/rollback/batches", status_code=201)
def create_rollback_batch(payload: RollbackBatchCreate, request: Request, response: Response,
    session: Session = Depends(get_session), user: User = Depends(get_current_superadmin_user)):
    from .. import clientflow_managed_rollback_preparation as prep
    from ..clientflow_deployments import append_event
    from ..system_control import lock_system_client
    _no_store(response)
    authenticated = _reauth(request, session, user, payload.password)
    try:
        actor_id = int(user.id)
        identity = _rollback_batch_digest(payload)
        receipt = _rollback_batch_receipt(session, payload.request_id, actor_id, expected_digest=identity)
        if receipt is not None:
            return receipt
        targets = sorted(payload.targets, key=lambda target: target.client_id)
        # Match signing: sorted client locks -> release control -> actor.
        for target in targets:
            lock_system_client(session, target.client_id)
        receipt = _rollback_batch_receipt(session, payload.request_id, actor_id, expected_digest=identity)
        if receipt is not None:
            return receipt
        control, _ = prep._control(session)
        _require_locked_reauth(session, actor_id, authenticated)
        receipt = _rollback_batch_receipt(session, payload.request_id, actor_id, expected_digest=identity)
        if receipt is not None:
            return receipt
        prep.require(control.revision == payload.expected_revision, "Release control changed")
        for target in targets:
            client = session.get(Client, target.client_id)
            session.refresh(client)
            require_organization_binding(payload.organization_scope, target, client)
            # Never silently adopt an independent existing rollback operation.
            prep.require(prep.pending(session, client_id=target.client_id) is None,
                         "Client already has a rollback reservation")
        rows = []
        anchor = None
        for target in targets:
            value = prep.create(session, client_id=target.client_id, actor_user_id=actor_id,
                                source_id=target.source_id, target_id=target.target_id)
            doc = value["request"]
            prep.require(value["state"] == "requested" and value["rollback_authorized"] is False
                         and doc["control_revision"] == payload.expected_revision
                         and doc["organization_id"] == target.expected_organization_id,
                         "Rollback preparation binding differs")
            anchor = anchor or doc["deployment_id"]
            rows.append({"client_id": target.client_id, "organization_id": doc["organization_id"],
                         "operation_id": doc["operation_id"], "request_sha256": value["request_sha256"],
                         "source_id": target.source_id, "target_id": target.target_id})
            add_audit_log(session, action="clientflow_rollback_preparation_requested", request=request,
                          actor=user, target_organization_id=doc["organization_id"],
                          entity_type="client", entity_id=target.client_id, severity="critical",
                          is_critical=True, details={"batch_id": str(payload.request_id),
                          "operation_id": doc["operation_id"], "request_sha256": value["request_sha256"]})
        result = {"request_id": str(payload.request_id), "revision": payload.expected_revision,
                  "rollback_authorized": False, "preparations": rows}
        append_event(session, deployment_id=anchor, event_id=str(payload.request_id),
                     event_type=ROLLBACK_BATCH_RECEIPT,
                     payload={"actor_user_id": actor_id, "request_sha256": identity, "result": result})
        session.commit()
        return result
    except HTTPException:
        session.rollback()
        raise
    except (ValueError, RuntimeError, OSError, IntegrityError) as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail="Samlet rollbackforberedelse kunne ikke oprettes") from exc


class RollbackPreparationCancel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    request_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    password: str = Field(min_length=1, max_length=1024)
    confirmed: bool


@managed_router.get("/rollback/clients/{client_id}/preparations")
def read_rollback_preparation(client_id: int, request: Request, response: Response,
                              operation_id: str | None = None, session: Session = Depends(get_session),
                              user: User = Depends(get_current_superadmin_user)):
    from ..clientflow_managed_rollback_preparation import operator_status, enabled
    from ..clientflow_managed_rollback_delivery import delivery_enabled
    _require_actor(request,user)
    _no_store(response)
    try:
        result = operator_status(session,client_id=client_id,operation_id=operation_id)
        from ..clientflow_retention_remote_recovery import rollback_status, rollback_recovery_release
        if result["operation"] is not None and rollback_recovery_release() is not None:
            result["remote_recovery"] = rollback_status(session, client_id=client_id, operation=result["operation"])
        from ..clientflow_managed_rollback_authority import _now
        observed_at = _now()
        execution = (result.get("operation") or {}).get("execution") or {}
        approval_expired = (execution.get("state") == "approved"
                            and execution["expires_at"] <= observed_at)
        # Admin-only projection. Keep the sealed updater protocol unchanged.
        return {**result, "preparation_enabled":enabled(),"execution_enabled":delivery_enabled(),
                "observed_at": observed_at, "approval_expired": approval_expired}
    except (ValueError,RuntimeError) as exc:
        raise HTTPException(status_code=409,detail="Rollbackforberedelse kunne ikke verificeres") from exc
    finally:
        session.rollback()


class RollbackRemotePrepareRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    request_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


@managed_router.post("/rollback/clients/{client_id}/preparations/{operation_id}/remote-prepare")
def prepare_remote_rollback_recovery(client_id: int, operation_id: str, payload: RollbackRemotePrepareRequest,
                                     request: Request, response: Response, session: Session = Depends(get_session),
                                     user: User = Depends(get_current_superadmin_user)):
    from ..clientflow_retention_remote_recovery import prepare_rollback
    _require_actor(request, user)
    _no_store(response)
    try:
        row = prepare_rollback(session, client_id=client_id, operation_id=operation_id,
                               request_sha256=payload.request_sha256, actor_user_id=int(user.id))
        command_id = row.id
        session.commit()
        return {"operation_id":operation_id,"command_id":command_id,"rollback_authorized":False}
    except (ValueError, RuntimeError, OSError) as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail="Rollback-recovery kunne ikke klargøres") from exc


@managed_router.post("/rollback/clients/{client_id}/preparations/{operation_id}/remote-authorize")
def authorize_remote_rollback_recovery(client_id: int, operation_id: str, payload: RollbackPreparationCancel,
                                       request: Request, response: Response, session: Session = Depends(get_session),
                                       user: User = Depends(get_current_superadmin_user)):
    from ..clientflow_retention_remote_recovery import authorize_rollback
    _no_store(response)
    _reauth(request, session, user, payload.password)
    if payload.confirmed is not True:
        raise HTTPException(status_code=409, detail="Credential-recovery skal bekræftes")
    try:
        row = authorize_rollback(session, client_id=client_id, operation_id=operation_id,
                                 request_sha256=payload.request_sha256, actor_user_id=int(user.id))
        command_id = row.id
        client = session.get(Client, client_id)
        add_audit_log(session, action="clientflow_rollback_remote_recovery_authorized",
                      request=request, actor=user, target_organization_id=client.organization_id,
                      entity_type="client", entity_id=client_id, entity_label=client.name,
                      severity="critical", is_critical=True,
                      details={"operation_id":operation_id,"command_id":command_id,
                               "request_sha256":payload.request_sha256})
        session.commit()
        return {"operation_id":operation_id,"command_id":command_id,"rollback_authorized":False}
    except (ValueError, RuntimeError, OSError) as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail="Rollback-recovery kunne ikke autoriseres") from exc


@managed_router.post("/rollback/clients/{client_id}/preparations")
def create_rollback_preparation(client_id: int, payload: RollbackPreparationCreate, request: Request,
                                response: Response, session: Session = Depends(get_session),
                                user: User = Depends(get_current_superadmin_user)):
    from ..clientflow_managed_rollback_preparation import create
    _no_store(response)
    _reauth(request,session,user,payload.password)
    if payload.confirmed is not True:
        raise HTTPException(status_code=409,detail="Rollbackforberedelse skal bekræftes")
    try:
        result=create(session,client_id=client_id,actor_user_id=int(user.id),
                      source_id=payload.source_id,target_id=payload.target_id)
        add_audit_log(session,action="clientflow_rollback_preparation_requested",request=request,actor=user,
                      entity_type="client",entity_id=client_id,severity="critical",is_critical=True,
                      details={"operation_id":result["request"]["operation_id"],"request_sha256":result["request_sha256"]})
        session.commit()
        return result
    except (ValueError,RuntimeError,OSError) as exc:
        session.rollback()
        raise HTTPException(status_code=409,detail="Rollbackforberedelse kunne ikke oprettes") from exc


@managed_router.post("/rollback/clients/{client_id}/preparations/{operation_id}/cancel")
def cancel_rollback_preparation(client_id: int, operation_id: str, payload: RollbackPreparationCancel,
                                request: Request,response: Response,session: Session = Depends(get_session),
                                user: User = Depends(get_current_superadmin_user)):
    from ..clientflow_managed_rollback_preparation import cancel
    _no_store(response)
    _reauth(request,session,user,payload.password)
    if payload.confirmed is not True:
        raise HTTPException(status_code=409,detail="Annullering skal bekræftes")
    try:
        result=cancel(session,client_id=client_id,operation_id=operation_id,actor_user_id=int(user.id),
                      request_sha256=payload.request_sha256)
        add_audit_log(session,action="clientflow_rollback_preparation_cancelled",request=request,actor=user,
                      entity_type="client",entity_id=client_id,severity="critical",is_critical=True,
                      details={"operation_id":operation_id,"request_sha256":payload.request_sha256})
        session.commit()
        return result
    except (ValueError,RuntimeError) as exc:
        session.rollback()
        raise HTTPException(status_code=409,detail="Rollbackforberedelse kunne ikke annulleres") from exc



class RollbackExecutionApproval(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    request_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    proof_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    reason: str = Field(min_length=3,max_length=500)
    password: str = Field(min_length=1,max_length=1024)
    confirmed: bool


@managed_router.post("/rollback/clients/{client_id}/preparations/{operation_id}/approve")
def approve_managed_rollback_execution(client_id: int, operation_id: str, payload: RollbackExecutionApproval,
                                        request: Request,response: Response,session: Session = Depends(get_session),
                                        user: User = Depends(get_current_superadmin_user)):
    from ..clientflow_managed_rollback_delivery import delivery_enabled
    from ..clientflow_managed_rollback_authority import approve
    _no_store(response)
    _reauth(request,session,user,payload.password)
    if payload.confirmed is not True or not delivery_enabled():
        raise HTTPException(status_code=409,detail="Rollbackudførelse er ikke aktiveret eller bekræftet")
    try:
        result=approve(session,client_id=client_id,operation_id=operation_id,
                       request_sha256=payload.request_sha256,proof_sha256=payload.proof_sha256,
                       actor_user_id=int(user.id),reason=payload.reason)
        add_audit_log(session,action="clientflow_managed_rollback_execution_approved",request=request,actor=user,
                      entity_type="client",entity_id=client_id,severity="critical",is_critical=True,
                      details={"operation_id":operation_id,"approval_sha256":result["approval_sha256"]})
        session.commit()
        return result
    except (ValueError,RuntimeError,OSError) as exc:
        session.rollback()
        raise HTTPException(status_code=409,detail="Rollbackudførelse kunne ikke godkendes") from exc


# Explicit proof-bound batch approval. This does not sign, deliver or renew
# a permit; the existing source-reviewed delivery gate remains mandatory.
ROLLBACK_BATCH_APPROVAL_RECEIPT = "managed_rollback_approval_batch_receipt_v1"


class RollbackBatchApprovalTarget(RollbackBatchTarget):
    operation_id: str = Field(pattern=r"^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$")
    request_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    proof_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class RollbackBatchApproval(RollbackBatchCreate):
    targets: list[RollbackBatchApprovalTarget] = Field(min_length=1, max_length=MAX_ROLLBACK_BATCH)
    reason: str = Field(min_length=3, max_length=500)


@managed_router.get("/rollback/approval-batches/{request_id}")
def read_rollback_batch_approval_receipt(request_id: UUID, request: Request, response: Response,
    session: Session = Depends(get_session), user: User = Depends(get_current_superadmin_user)):
    _require_actor(request, user)
    _no_store(response)
    result = _rollback_batch_receipt(session, request_id, int(user.id),
                                    event_type=ROLLBACK_BATCH_APPROVAL_RECEIPT)
    if result is None:
        raise HTTPException(status_code=404, detail="Rollbackgodkendelseskvittering ikke fundet")
    return result


@managed_router.post("/rollback/approval-batches", status_code=201)
def approve_rollback_batch(payload: RollbackBatchApproval, request: Request, response: Response,
    session: Session = Depends(get_session), user: User = Depends(get_current_superadmin_user)):
    from .. import clientflow_managed_rollback_preparation as prep
    from .. import clientflow_managed_rollback_authority as authority
    from ..clientflow_managed_rollback_delivery import delivery_enabled
    from ..clientflow_deployments import append_event
    from ..system_control import lock_system_client
    _no_store(response)
    authenticated = _reauth(request, session, user, payload.password)
    try:
        actor_id = int(user.id)
        identity = _rollback_batch_digest(payload)
        prep.require(len({t.operation_id for t in payload.targets}) == len(payload.targets),
                     "Duplicate rollback operations")
        receipt = _rollback_batch_receipt(session, payload.request_id, actor_id, expected_digest=identity,
                                        event_type=ROLLBACK_BATCH_APPROVAL_RECEIPT)
        if receipt is not None:
            return receipt
        prep.require(delivery_enabled(), "Rollback delivery is disabled")
        targets = sorted(payload.targets, key=lambda target: target.client_id)
        for target in targets:
            lock_system_client(session, target.client_id)
        receipt = _rollback_batch_receipt(session, payload.request_id, actor_id, expected_digest=identity,
                                        event_type=ROLLBACK_BATCH_APPROVAL_RECEIPT)
        if receipt is not None:
            return receipt
        control, _ = prep._control(session)
        _require_locked_reauth(session, actor_id, authenticated)
        receipt = _rollback_batch_receipt(session, payload.request_id, actor_id, expected_digest=identity,
                                        event_type=ROLLBACK_BATCH_APPROVAL_RECEIPT)
        if receipt is not None:
            return receipt
        prep.require(control.revision == payload.expected_revision, "Release control changed")
        approved = []
        anchor = None
        for target in targets:
            client = session.get(Client, target.client_id)
            session.refresh(client)
            require_organization_binding(payload.organization_scope, target, client)
            row, body = prep._get(session, target.client_id, target.operation_id)
            doc = body["request"]
            prep.require(doc["organization_id"] == target.expected_organization_id
                         and doc["control_revision"] == payload.expected_revision
                         and doc["source"]["target_release_id"] == target.source_id
                         and doc["target"]["target_release_id"] == target.target_id
                         and body["request_sha256"] == target.request_sha256
                         and authority._marker(session, row, body, authority.APPROVED) is None,
                         "Rollback approval target changed or already approved")
            value = authority.approve(session, client_id=target.client_id, operation_id=target.operation_id,
                request_sha256=target.request_sha256, proof_sha256=target.proof_sha256,
                actor_user_id=actor_id, reason=payload.reason)
            marker = authority._marker(session, row, body, authority.APPROVED)
            prep.require(value["rollback_authorized"] is False
                         and value["operation_id"] == target.operation_id and marker is not None,
                         "Rollback approval result differs")
            anchor = anchor or row.deployment_id
            approved.append({**target.model_dump(), "approval_sha256": value["approval_sha256"],
                             "expires_at": marker.payload["expires_at"]})
            add_audit_log(session, action="clientflow_managed_rollback_execution_approved", request=request,
                actor=user, target_organization_id=doc["organization_id"], entity_type="client",
                entity_id=target.client_id, severity="critical", is_critical=True,
                details={"batch_id": str(payload.request_id), "operation_id": target.operation_id,
                         "approval_sha256": value["approval_sha256"]})
        # Slow artifact checks must not commit an already expired approval.
        prep.require(all(item["expires_at"] > authority._now() for item in approved),
                     "Rollback approval expired before batch commit")
        result = {"request_id": str(payload.request_id), "revision": payload.expected_revision,
                  "rollback_authorized": False, "approvals": approved}
        append_event(session, deployment_id=anchor, event_id=str(payload.request_id),
            event_type=ROLLBACK_BATCH_APPROVAL_RECEIPT,
            payload={"actor_user_id": actor_id, "request_sha256": identity, "result": result})
        session.commit()
        return result
    except HTTPException:
        session.rollback()
        raise
    except (ValueError, RuntimeError, OSError, IntegrityError) as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail="Samlet rollbackgodkendelse kunne ikke oprettes") from exc
