"""Stable updater authentication, reprovisioning and deployment reporting API."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Optional
import uuid

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field as PydanticField
from sqlmodel import Session

from ..audit import add_audit_log
from ..clientflow_artifact_auth import (
    ClientFlowArtifactAuthorizationError,
    authenticate_artifact_request,
    issue_artifact_access_token,
)
from ..clientflow_release_artifacts import (
    ClientFlowReleaseArtifactError,
    open_artifact_matches_deployment,
    verify_artifact_matches_deployment,
)
from ..auth import get_current_superadmin_user
from ..clientflow_deployments import (
    ClientFlowDeploymentConflict,
    ClientFlowDeploymentNotFound,
    active_deployment,
    authorize_activation,
    report_updater_event,
)
from ..clientflow_update_auth import (
    ClientFlowUpdateAuthError,
    UPDATE_ACCESS_TOKEN_AUDIENCE,
    UPDATE_ACCESS_TOKEN_ISSUER,
    UPDATE_TOKEN_AUDIENCE,
    active_update_credential,
    authenticate_update_request,
    canonical_update_public_key,
    consume_provisioning_token,
    consume_replay,
    create_provisioning_token,
    http_auth_error,
    issue_update_access_token,
    lock_update_identity_client,
    normalize_scopes,
    rotate_update_credential,
    utcnow,
    verify_client_assertion,
    verify_dpop_proof,
    verify_new_key_proof,
)
from ..clientflow_update_models import ClientFlowDeployment, ClientFlowUpdateCredential
from ..clientflow_local_retention_review import LocalRetentionReviewRequest
from ..clientflow_rotation_legacy_inventory import LegacyInventoryRequest
from .. import clientflow_retention_protocol as retention_protocol
from ..clientflow_managed_rollback_preparation import LocalPreparation
from ..clientflow_managed_rollback_delivery import GrantRequest as ManagedRollbackGrant, ResultRequest as ManagedRollbackResult
from ..db import get_session
from ..models import Client
from ..rate_limit import enforce_request_rate_limit
from .clientflow_deployments import ClientFlowDeploymentRead

router = APIRouter(tags=["clientflow-update"])
CLIENT_ASSERTION_TYPE = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"


class UpdateTokenRequest(BaseModel):
    client_assertion_type: str = PydanticField(min_length=1, max_length=200)
    client_assertion: str = PydanticField(min_length=40, max_length=16_384)
    scope: Optional[str] = PydanticField(default=None, max_length=500)
    include_active_deployment: bool = False


class UpdateTokenResponse(BaseModel):
    access_token: str
    token_type: str = "DPoP"
    expires_in: int
    scope: str
    active_deployment_included: bool = False
    active_deployment: Optional[ClientFlowDeploymentRead] = None


class UpdateProvisioningTokenRead(BaseModel):
    code: str
    expires_at: datetime
    purpose: str


class UpdateProvisionRequest(BaseModel):
    code: str = PydanticField(min_length=24, max_length=200)
    public_key_pem: str = PydanticField(min_length=80, max_length=4096)
    recovery_proof: str | None = PydanticField(default=None, min_length=40, max_length=16384)


class UpdateCredentialRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    client_id: int
    key_id: str
    algorithm: str
    created_at: datetime
    last_used_at: Optional[datetime] = None
    revoked_at: Optional[datetime] = None
    rotated_from_credential_id: Optional[str] = None
    token_audience: str = UPDATE_TOKEN_AUDIENCE
    access_token_issuer: str = UPDATE_ACCESS_TOKEN_ISSUER
    access_token_audience: str = UPDATE_ACCESS_TOKEN_AUDIENCE


class UpdateCredentialRotateRequest(BaseModel):
    public_key_pem: str = PydanticField(min_length=80, max_length=4096)
    new_key_proof: str = PydanticField(min_length=40, max_length=16_384)


class UpdateDeploymentEventRequest(BaseModel):
    event_id: str = PydanticField(min_length=36, max_length=36)
    event_type: str = PydanticField(min_length=1, max_length=80)
    occurred_at: Optional[datetime] = None
    payload: dict[str, Any] = PydanticField(default_factory=dict)


class UpdateActivationRequest(BaseModel):
    event_id: str = PydanticField(min_length=36, max_length=36)
    occurred_at: Optional[datetime] = None


class UpdateDeploymentReportResponse(BaseModel):
    deployment: ClientFlowDeploymentRead
    replayed: bool = False


class UpdateArtifactAuthorizationResponse(BaseModel):
    access_token: str
    token_type: str = "DPoP"
    expires_in: int
    release_id: str
    bundle_sha256: str
    bundle_size: int
    artifact_url: str


def _client_or_404(session: Session, client_id: int) -> Client:
    client = session.get(Client, client_id)
    if client is None:
        raise HTTPException(status_code=404, detail="Client not found")
    return client


def _require_active_approved_client(client: Client) -> None:
    if getattr(client, "deleted_at", None) is not None or str(getattr(client, "status", "")) != "approved":
        raise HTTPException(status_code=409, detail="Update credential kræver en aktiv godkendt klient")


def _credential_read(row: ClientFlowUpdateCredential) -> UpdateCredentialRead:
    return UpdateCredentialRead(
        id=row.id,
        client_id=row.client_id,
        key_id=row.key_id,
        algorithm=row.algorithm,
        created_at=row.created_at,
        last_used_at=row.last_used_at,
        revoked_at=row.revoked_at,
        rotated_from_credential_id=row.rotated_from_credential_id,
    )


def _principal(session: Session, request: Request, *, scope: str):
    try:
        principal = authenticate_update_request(session, request=request, required_scope=scope)
        # Replay consumption and last_used_at belong to authentication, not to
        # the later business transaction.  A rejected event must still consume
        # the one-time DPoP proof.
        session.commit()
        return principal
    except ClientFlowUpdateAuthError as exc:
        session.rollback()
        raise http_auth_error(exc) from exc


def _deployment_for_principal(
    session: Session,
    *,
    deployment_id: str,
    client_id: int,
) -> ClientFlowDeployment:
    row = session.get(ClientFlowDeployment, deployment_id)
    if row is None:
        raise HTTPException(status_code=404, detail="ClientFlow deployment blev ikke fundet")
    if int(row.client_id) != int(client_id):
        raise HTTPException(status_code=404, detail="ClientFlow deployment blev ikke fundet")
    return row


@router.post("/clientflow-update/token", response_model=UpdateTokenResponse)
def issue_clientflow_update_token(
    body: UpdateTokenRequest,
    request: Request,
    dpop: Optional[str] = Header(default=None, alias="DPoP"),
    session: Session = Depends(get_session),
):
    enforce_request_rate_limit(
        request,
        bucket="clientflow-update-token",
        max_attempts=120,
        window_seconds=60,
        detail="For mange ClientFlow update-auth forsøg",
    )
    if body.client_assertion_type != CLIENT_ASSERTION_TYPE:
        raise HTTPException(status_code=400, detail="client_assertion_type er ugyldig")
    if not dpop:
        raise HTTPException(status_code=401, detail="DPoP proof mangler")
    try:
        scopes = normalize_scopes(body.scope)
        credential, client, assertion_jti, assertion_exp = verify_client_assertion(
            session,
            assertion=body.client_assertion,
        )
        consume_replay(
            session,
            credential_id=credential.id,
            kind="client_assertion",
            jti=assertion_jti,
            expires_at=assertion_exp,
        )
        dpop_thumbprint = verify_dpop_proof(
            session,
            request=request,
            proof=dpop,
            credential=credential,
            access_token=None,
            # The client-assertion replay consumption immediately above already
            # performed the expired-row cleanup for this transaction.
            cleanup_expired_replay=False,
        )
        token, ttl = issue_update_access_token(
            credential=credential,
            client=client,
            scopes=scopes,
            dpop_thumbprint=dpop_thumbprint,
        )
        include_active = bool(body.include_active_deployment and "deployment:read" in scopes)
        bootstrap_deployment = (
            active_deployment(session, client_id=int(client.id))
            if include_active
            else None
        )
        if bootstrap_deployment is not None:
            from ..clientflow_qualification_authority import visible_to_updater
            try:
                if not visible_to_updater(session, bootstrap_deployment, credential.id):
                    bootstrap_deployment = None
            except (ValueError, RuntimeError):
                bootstrap_deployment = None
        # Materialize the public deployment projection before commit. SQLAlchemy
        # may expire ORM rows on commit; serializing afterwards could otherwise
        # trigger a hidden refresh SELECT on this hot idle path.
        bootstrap_payload = (
            ClientFlowDeploymentRead.model_validate(bootstrap_deployment)
            if bootstrap_deployment is not None
            else None
        )
        credential.last_used_at = utcnow()
        session.add(credential)
        session.commit()
        return UpdateTokenResponse(
            access_token=token,
            expires_in=ttl,
            scope=" ".join(sorted(scopes)),
            active_deployment_included=include_active,
            active_deployment=bootstrap_payload,
        )
    except ClientFlowUpdateAuthError as exc:
        session.rollback()
        raise http_auth_error(exc) from exc


@router.post(
    "/clients/{client_id}/clientflow-update-credential/provisioning-token",
    response_model=UpdateProvisioningTokenRead,
)
def create_clientflow_update_provisioning_token(
    client_id: int,
    request: Request,
    session: Session = Depends(get_session),
    user=Depends(get_current_superadmin_user),
):
    client = _client_or_404(session, client_id)
    _require_active_approved_client(client)
    try:
        token, code = create_provisioning_token(
            session,
            client=client,
            created_by_user_id=getattr(user, "id", None),
        )
    except ClientFlowUpdateAuthError as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    add_audit_log(
        session,
        action="clientflow_update_provisioning_authorized",
        request=request,
        actor=user,
        target_organization_id=client.organization_id,
        entity_type="client",
        entity_id=client.id,
        entity_label=client.name,
        severity="critical" if token.purpose == "recovery" else "warning",
        is_critical=token.purpose == "recovery",
        details={"client_id": client.id, "purpose": token.purpose, "token_id": token.id},
    )
    session.commit()
    return UpdateProvisioningTokenRead(code=code, expires_at=token.expires_at, purpose=token.purpose)


@router.post("/clients/{client_id}/clientflow-update-credential/revoke", response_model=UpdateCredentialRead)
def revoke_clientflow_update_credential(
    client_id: int,
    request: Request,
    session: Session = Depends(get_session),
    user=Depends(get_current_superadmin_user),
):
    _client_or_404(session, client_id)
    # Emergency revocation remains available during retention. Serialize it
    # against reservation creation, but do NOT close the outstanding ledger.
    try:
        client = lock_update_identity_client(session, client_id)
    except ClientFlowUpdateAuthError as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    credential = active_update_credential(session, client_id=client_id, for_update=True)
    if credential is None:
        raise HTTPException(status_code=404, detail="Aktiv ClientFlow update credential blev ikke fundet")
    credential.revoked_at = utcnow()
    session.add(credential)
    add_audit_log(
        session,
        action="clientflow_update_credential_revoked",
        request=request,
        actor=user,
        target_organization_id=client.organization_id,
        entity_type="client",
        entity_id=client.id,
        entity_label=client.name,
        severity="critical",
        is_critical=True,
        details={
            "client_id": client.id,
            "credential_id": credential.id,
            "key_id": credential.key_id,
        },
    )
    session.commit()
    session.refresh(credential)
    return _credential_read(credential)


@router.post("/clientflow-update/provision", response_model=UpdateCredentialRead)
def provision_clientflow_update_credential(
    body: UpdateProvisionRequest,
    request: Request,
    session: Session = Depends(get_session),
):
    enforce_request_rate_limit(
        request,
        bucket="clientflow-update-provision",
        max_attempts=20,
        window_seconds=60,
        detail="For mange ClientFlow update-provisioning forsøg",
    )
    from ..clientflow_update_auth import retention_provisioning_receipt
    from ..clientflow_retention_reservation import recovery_token_marker, RetentionReservationDenied
    try:
        receipt = retention_provisioning_receipt(session, code=body.code, public_key_pem=body.public_key_pem) if body.recovery_proof else None
        if receipt is not None:
            credential, token, client = receipt
        else:
            credential, token, client = consume_provisioning_token(
                session, code=body.code, public_key_pem=body.public_key_pem)
        recovery = recovery_token_marker(session, token) is not None
        if recovery:
            if not body.recovery_proof:
                raise ClientFlowUpdateAuthError("Retention recovery requires new-key proof")
            verify_dpop_proof(session, request=request, proof=body.recovery_proof, credential=credential,
                              access_token=None)
        elif body.recovery_proof:
            raise ClientFlowUpdateAuthError("Recovery proof requires retention-bound code")
        if receipt is not None:
            session.commit()
            session.refresh(credential)
            return _credential_read(credential)
        add_audit_log(
            session,
            action="clientflow_update_credential_provisioned",
            request=request,
            target_organization_id=client.organization_id,
            entity_type="client",
            entity_id=client.id,
            entity_label=client.name,
            severity="critical" if token.purpose == "recovery" else "warning",
            is_critical=token.purpose == "recovery",
            details={
                "client_id": client.id,
                "credential_id": credential.id,
                "key_id": credential.key_id,
                "purpose": token.purpose,
            },
        )
        session.commit()
        session.refresh(credential)
        return _credential_read(credential)
    except (ClientFlowUpdateAuthError, RetentionReservationDenied) as exc:
        session.rollback()
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc


@router.post("/clientflow-update/credential/rotate", response_model=UpdateCredentialRead)
def rotate_clientflow_update_credential(
    body: UpdateCredentialRotateRequest,
    request: Request,
    session: Session = Depends(get_session),
):
    principal = _principal(session, request, scope="credential:rotate")
    try:
        canonical_pem, _key_id, _jwk, _jkt = canonical_update_public_key(body.public_key_pem)
        verify_new_key_proof(
            request=request,
            proof=body.new_key_proof,
            new_public_key_pem=canonical_pem,
            current_credential_id=principal.credential.id,
        )
        successor = rotate_update_credential(
            session,
            current=principal.credential,
            new_public_key_pem=canonical_pem,
        )
        add_audit_log(
            session,
            action="clientflow_update_credential_rotated",
            request=request,
            target_organization_id=principal.client.organization_id,
            entity_type="client",
            entity_id=principal.client.id,
            entity_label=principal.client.name,
            severity="warning",
            details={
                "client_id": principal.client.id,
                "old_credential_id": principal.credential.id,
                "new_credential_id": successor.id,
                "new_key_id": successor.key_id,
            },
        )
        session.commit()
        session.refresh(successor)
        return _credential_read(successor)
    except ClientFlowUpdateAuthError as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post(
    "/clientflow-update/deployments/{deployment_id}/artifact-authorization",
    response_model=UpdateArtifactAuthorizationResponse,
)
def authorize_clientflow_artifact_download(
    deployment_id: str,
    request: Request,
    session: Session = Depends(get_session),
):
    principal = _principal(session, request, scope="artifact:authorize")
    deployment = _deployment_for_principal(
        session,
        deployment_id=deployment_id,
        client_id=int(principal.client.id),
    )
    release = {
        "release_id": deployment.target_release_id,
        "version": deployment.target_version,
        "release_sequence": deployment.target_release_sequence,
    }
    try:
        from ..clientflow_managed_rollout import require_access
        try:
            require_access(session, deployment)
        except (ValueError, RuntimeError) as exc:
            raise ClientFlowArtifactAuthorizationError(str(exc)) from exc
        from ..clientflow_qualification_authority import marker
        qualified = marker(session, deployment)
        if qualified is not None or deployment.requested_by_user_id is None:
            from ..clientflow_managed_rollout import require_credential
            try:
                require_credential(session, deployment, principal.credential.id)
            except (ValueError, RuntimeError) as exc:
                raise ClientFlowArtifactAuthorizationError(str(exc)) from exc
        if qualified is not None and deployment.requested_by_user_id is not None:
            from ..clientflow_qualification_artifact import open_qualification_artifact
            _, handle = open_qualification_artifact(qualified.target)
            handle.close()
        else:
            verify_artifact_matches_deployment(
                release,
                deployment_release_id=deployment.target_release_id,
                bundle_sha256=deployment.bundle_sha256,
                bundle_size=deployment.bundle_size,
                approval_reference=deployment.release_approval_reference,
            )
        token, ttl = issue_artifact_access_token(principal=principal, deployment=deployment)
    except ClientFlowReleaseArtifactError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ClientFlowArtifactAuthorizationError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return UpdateArtifactAuthorizationResponse(
        access_token=token,
        expires_in=ttl,
        release_id=deployment.target_release_id,
        bundle_sha256=deployment.bundle_sha256,
        bundle_size=deployment.bundle_size,
        artifact_url=f"/api/clientflow/release-artifacts/{deployment.target_release_id}",
    )


@router.get("/clientflow/release-artifacts/{release_id}")
def download_clientflow_release_artifact(
    release_id: str,
    request: Request,
    session: Session = Depends(get_session),
):
    try:
        principal = authenticate_artifact_request(
            session,
            request=request,
            release_id=release_id,
        )
        from ..clientflow_qualification_authority import marker
        qualified = marker(session, principal.deployment)
        # DPoP replay consumption and credential last_used belong to auth and
        # remain consumed even if the separately published artifact is missing.
        session.commit()
        deployment = principal.deployment
        if qualified is not None and deployment.requested_by_user_id is not None:
            from ..clientflow_qualification_artifact import open_qualification_artifact
            artifact, artifact_handle = open_qualification_artifact(qualified.target)
        else:
            artifact, artifact_handle = open_artifact_matches_deployment(
                {
                    "release_id": deployment.target_release_id,
                    "version": deployment.target_version,
                    "release_sequence": deployment.target_release_sequence,
                },
                deployment_release_id=deployment.target_release_id,
                bundle_sha256=deployment.bundle_sha256,
                bundle_size=deployment.bundle_size,
                approval_reference=deployment.release_approval_reference,
            )
    except ClientFlowArtifactAuthorizationError as exc:
        session.rollback()
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc
    except ClientFlowReleaseArtifactError as exc:
        session.rollback()
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    def stream_verified_artifact():
        try:
            while chunk := artifact_handle.read(1024 * 1024):
                yield chunk
        finally:
            artifact_handle.close()

    return StreamingResponse(
        stream_verified_artifact(),
        media_type="application/octet-stream",
        headers={
            "Cache-Control": "no-store, max-age=0",
            "Content-Disposition": f'attachment; filename="{artifact.release_id}.tar"',
            "Content-Length": str(artifact.bundle_size),
            "ETag": f'"sha256-{artifact.bundle_sha256}"',
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/clientflow-update/deployments/active", response_model=Optional[ClientFlowDeploymentRead])
def get_updater_active_deployment(
    request: Request,
    session: Session = Depends(get_session),
):
    principal = _principal(session, request, scope="deployment:read")
    deployment = active_deployment(session, client_id=int(principal.client.id))
    if deployment is None:
        return None
    from ..clientflow_managed_rollout import admit_queued_deployment
    try:
        admitted = admit_queued_deployment(session, deployment, principal.credential.id)
        session.commit()
        return deployment if admitted else None
    except (ValueError, RuntimeError):
        session.rollback()
        return None


@router.post(
    "/clientflow-update/deployments/{deployment_id}/events",
    response_model=UpdateDeploymentReportResponse,
)
def report_clientflow_update_event(
    deployment_id: str,
    body: UpdateDeploymentEventRequest,
    request: Request,
    session: Session = Depends(get_session),
):
    principal = _principal(session, request, scope="deployment:report")
    deployment = _deployment_for_principal(
        session,
        deployment_id=deployment_id,
        client_id=int(principal.client.id),
    )
    try:
        from ..clientflow_managed_rollout import require_slot
        require_slot(session, deployment)
        deployment, _event, replayed = report_updater_event(
            session,
            deployment_id=deployment_id,
            credential_id=principal.credential.id,
            event_id=str(uuid.UUID(body.event_id)),
            event_type=body.event_type,
            occurred_at=body.occurred_at,
            payload=body.payload,
        )
        session.commit()
        session.refresh(deployment)
        return UpdateDeploymentReportResponse(deployment=ClientFlowDeploymentRead.model_validate(deployment), replayed=replayed)
    except (ValueError, ClientFlowDeploymentConflict, ClientFlowDeploymentNotFound) as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post(
    "/clientflow-update/deployments/{deployment_id}/activation-start",
    response_model=ClientFlowDeploymentRead,
)
def start_clientflow_update_activation(
    deployment_id: str,
    body: UpdateActivationRequest,
    request: Request,
    session: Session = Depends(get_session),
):
    principal = _principal(session, request, scope="deployment:report")
    _deployment_for_principal(
        session,
        deployment_id=deployment_id,
        client_id=int(principal.client.id),
    )
    try:
        deployment = authorize_activation(
            session,
            deployment_id=deployment_id,
            credential_id=principal.credential.id,
            event_id=str(uuid.UUID(body.event_id)),
            occurred_at=body.occurred_at,
        )
        session.commit()
        session.refresh(deployment)
        return deployment
    except (ValueError, ClientFlowDeploymentConflict, ClientFlowDeploymentNotFound) as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc


class ForwardReinstallPermitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


@router.post("/clientflow-update/deployments/{deployment_id}/forward-reinstall-permit")
def issue_forward_reinstall_permit(deployment_id: str, body: ForwardReinstallPermitRequest,
                                   request: Request, response: Response,
                                   session: Session = Depends(get_session)):
    from ..clientflow_forward_reinstall import issue_for_deployment
    principal = _principal(session, request, scope="deployment:report")
    client_id, credential_id = int(principal.client.id), principal.credential.id
    _deployment_for_principal(session, deployment_id=deployment_id, client_id=client_id)
    response.headers["Cache-Control"] = "no-store"
    try:
        result = issue_for_deployment(session, client_id=client_id,
            credential_id=credential_id, deployment_id=deployment_id)
        session.commit()
        return result
    except (ValueError, RuntimeError, OSError) as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail="Exact reinstallation authorization denied",
                            headers={"Cache-Control": "no-store"}) from exc


class QualificationArmRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    receipt_sha256: str = PydanticField(pattern=r"^[a-f0-9]{64}$")


@router.get("/clientflow-update/qualification-arm/pending")
def discover_machine_qualification_arm(request: Request, response: Response,
                                       session: Session = Depends(get_session)):
    from ..clientflow_machine_recovery_exercise import pending_arm
    response.headers["Cache-Control"] = "no-store"
    principal = _principal(session, request, scope="deployment:report")
    deployment = active_deployment(session, client_id=int(principal.client.id))
    try:
        result = pending_arm(session, deployment, principal.credential.id)
        session.commit()
        return result
    except (ValueError, RuntimeError, OSError) as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail="Kvalificering kunne ikke verificeres") from exc


@router.get("/clientflow-update/deployments/{deployment_id}/qualification-arm")
def preview_qualification_arm(deployment_id: str, request: Request,
                              session: Session = Depends(get_session)):
    from ..clientflow_qualification_authority import preview_arm
    principal = _principal(session, request, scope="deployment:report")
    deployment = _deployment_for_principal(session, deployment_id=deployment_id,
                                          client_id=int(principal.client.id))
    try:
        result = preview_arm(session, deployment, principal.credential.id)
        session.commit()
        return result
    except (ValueError, RuntimeError, OSError) as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail="Kvalificering kunne ikke verificeres") from exc


@router.post("/clientflow-update/deployments/{deployment_id}/qualification-arm")
def arm_qualification(deployment_id: str, body: QualificationArmRequest, request: Request,
                      session: Session = Depends(get_session)):
    from ..clientflow_qualification_authority import arm
    principal = _principal(session, request, scope="deployment:report")
    deployment = _deployment_for_principal(session, deployment_id=deployment_id,
                                          client_id=int(principal.client.id))
    try:
        row = arm(session, deployment, principal.credential.id, body.receipt_sha256)
        result = {"deployment_id":row.id, "armed":True}
        session.commit()
        return result
    except (ValueError, RuntimeError, OSError) as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail="Kvalificering kunne ikke armeres") from exc


class LocalRepairReportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    journal_sha256: str = PydanticField(pattern=r"^[a-f0-9]{64}$")
    highest_release_sequence: int = PydanticField(strict=True, gt=0)
    proof_sha256: str = PydanticField(pattern=r"^[a-f0-9]{64}$")


class LocalRepairFinalizeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    proof_sha256: str = PydanticField(pattern=r"^[a-f0-9]{64}$")


@router.get("/clientflow-update/deployments/{deployment_id}/local-repair")
def preview_local_repair(deployment_id: str, request: Request,
                         session: Session = Depends(get_session)):
    from ..clientflow_local_repair import live
    principal = _principal(session, request, scope="deployment:report")
    deployment = _deployment_for_principal(session, deployment_id=deployment_id,
                                          client_id=int(principal.client.id))
    try:
        _, _, result = live(session, deployment, credential_id=principal.credential.id)
        return result
    except (ValueError, RuntimeError, OSError) as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail="Lokal reparation kunne ikke verificeres") from exc


@router.post("/clientflow-update/deployments/{deployment_id}/local-repair")
def report_local_repair(deployment_id: str, body: LocalRepairReportRequest, request: Request,
                        session: Session = Depends(get_session)):
    from ..clientflow_local_repair import report
    principal = _principal(session, request, scope="deployment:report")
    deployment = _deployment_for_principal(session, deployment_id=deployment_id,
                                          client_id=int(principal.client.id))
    try:
        result = report(session, deployment, principal.credential.id, **body.model_dump())
        session.commit()
        return result
    except (ValueError, RuntimeError, OSError) as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail="Lokal reparationsrapport afvist") from exc


@router.post("/clientflow-update/deployments/{deployment_id}/local-repair-finalize")
def finalize_local_repair(deployment_id: str, body: LocalRepairFinalizeRequest, request: Request,
                          session: Session = Depends(get_session)):
    from ..clientflow_local_repair import finalize
    principal = _principal(session, request, scope="deployment:report")
    deployment = _deployment_for_principal(session, deployment_id=deployment_id,
                                          client_id=int(principal.client.id))
    try:
        result = finalize(session, deployment, principal.credential.id, body.proof_sha256)
        session.commit()
        return result
    except (ValueError, RuntimeError, OSError) as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail="Lokal reparationsafslutning afvist") from exc


@router.get("/clientflow-update/deployments/{deployment_id}/pre-activation-terminal",
            response_model=ClientFlowDeploymentRead)
def read_pre_activation_terminal(deployment_id: str, request: Request,
                                 session: Session = Depends(get_session)):
    """Read-only proof for releasing an untouched local install reservation.

    A missing active deployment is not cancellation proof. Only this client's
    immutable terminal pre-activation result and its event authorize the local
    controller to close its matching reservation. No activation is granted.
    """
    from .. import clientflow_managed_rollout as managed
    principal = _principal(session, request, scope="deployment:read")
    row = _deployment_for_principal(session, deployment_id=deployment_id,
                                   client_id=int(principal.client.id))
    try:
        if managed.is_managed(row):
            managed.historical_order_policy(session, row)
            managed.require_credential(session, row, principal.credential.id)
        managed.require(row.state in {"failed", "cancelled"} and row.completed_at is not None,
                        "Deployment is not terminal before activation")
        for kind in ("activation_started", "health_check_started", "rollback_started",
                     "rolled_back", "succeeded", "recovery_failed"):
            managed.require(not managed._events(session, row.id, kind),
                            "Deployment has activation evidence")
        events = managed._events(session, row.id, row.state)
        managed.require(len(events) == 1, "Terminal event not unique")
        event = events[0]
        if row.state == "cancelled":
            managed.require(event.credential_id is None and event.payload.get("previous_state")
                            in {"authorized", "downloading", "verified", "staged"},
                            "Cancellation did not precede activation")
        else:
            managed.require(event.credential_id == principal.credential.id,
                            "Terminal failure credential mismatch")
        return ClientFlowDeploymentRead.model_validate(row)
    except (ValueError, RuntimeError, OSError) as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail="Terminal pre-activation proof denied") from exc


@router.get("/clientflow-update/deployments/{deployment_id}/rollback-terminal")
def read_rollback_terminal(deployment_id: str, request: Request,
                           session: Session = Depends(get_session)):
    """Read-only exact authenticated terminal rollback proof for lost responses."""
    from .. import clientflow_managed_rollout as managed
    principal = _principal(session, request, scope="deployment:read")
    row = _deployment_for_principal(session, deployment_id=deployment_id,
                                   client_id=int(principal.client.id))
    try:
        managed.require(row.state == "rolled_back" and row.completed_at is not None,
                        "Deployment has no terminal rollback")
        started = managed._events(session, row.id, "rollback_started")
        finished = managed._events(session, row.id, "rolled_back")
        managed.require(len(started) == len(finished) == 1
                        and started[0].credential_id == finished[0].credential_id == principal.credential.id,
                        "Rollback proof credential mismatch")
        payload = finished[0].payload
        restored = payload.get("restored_release_id")
        managed.require(isinstance(restored, str) and bool(restored)
                        and restored != row.target_release_id
                        and payload.get("failed_release_id") == row.target_release_id
                        and started[0].payload.get("failed_release_id") == row.target_release_id
                        and started[0].payload.get("restored_release_id") == restored,
                        "Rollback proof release mismatch")
        if managed.is_managed(row):
            managed.require_credential(session, row, principal.credential.id)
            managed.require_observation(session, row, "rollback_started", started[0].payload)
            managed.require_observation(session, row, "rolled_back", payload)
        return {"deployment": ClientFlowDeploymentRead.model_validate(row),
                "restored_release_id": restored}
    except (ValueError, RuntimeError, OSError) as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail="Terminal rollback proof denied") from exc


@router.get("/clientflow-update/deployments/{deployment_id}/qualification-staging-close")
def read_qualification_staging_close(deployment_id: str, request: Request,
                                     session: Session = Depends(get_session)):
    """Read-only compatibility proof for an immutable legacy source controller.

    Never turns recovery_failed or a human repair into automatic recovery.
    The client must separately verify its pre-arm anchor and local journal.
    """
    from .. import clientflow_managed_rollout as managed
    from .. import clientflow_qualification_authority as qualification
    from ..clientflow_qualification_evidence import classify_recovery
    from ..clientflow_deployments import unacknowledged_recovery_failure
    principal = _principal(session, request, scope="deployment:read")
    row = _deployment_for_principal(session, deployment_id=deployment_id,
                                   client_id=int(principal.client.id))
    try:
        primary = managed.current_policy()
        managed.require(not primary.enabled, "Ordinary rollout must remain closed")
        managed.require_managed_interlocks()
        managed.require_control_binding(session, primary)
        historical = managed.historical_order_policy(session, row)
        managed.require_credential(session, row, principal.credential.id)
        qualification.credential_binding(session, row, principal.credential.id)
        proof = classify_recovery(session, row, primary)
        managed.require(proof["kind"] == "outgoing_qualification_restore",
                        "Outgoing qualification recovery required")
        latest = managed.latest_order(session, row.client_id)
        managed.require(latest is not None and latest.id == row.id
                        and active_deployment(session, client_id=row.client_id) is None
                        and managed.active_system_command(session, row.client_id) is None
                        and unacknowledged_recovery_failure(session, client_id=row.client_id) is None,
                        "Another operation or unresolved recovery exists")
        client = session.get(Client, row.client_id)
        managed.require_scope_binding(session, row, client)
        presence = managed.load_client_presence(session, client).status
        managed.require(presence.is_online and presence.agent_version == historical.source["target_version"],
                        "Fresh restored source presence required")
        managed.registered_runtime_record(client, presence.agent_version, expected=historical.source)
        managed.require_installed_evidence(session, client, historical.source)
        return {"receipt": qualification.receipt(row, historical), "recovery": proof,
                "source": dict(historical.source), "target": dict(historical.target),
                "deployment_authorized": False}
    except (ValueError, RuntimeError, OSError) as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail="Qualification staging closure proof denied") from exc



@router.post("/clientflow-update/deployments/{deployment_id}/legacy-rotation-inventory")
def report_legacy_rotation_inventory(deployment_id: str, body: LegacyInventoryRequest, request: Request,
                                     response: Response, session: Session = Depends(get_session)):
    """One bounded compatibility observation using the existing Update DPoP identity."""
    from ..clientflow_rotation_legacy_inventory import record
    enforce_request_rate_limit(request, bucket="clientflow-legacy-rotation-inventory",
        max_attempts=20, window_seconds=60, detail="For many legacy rotation inventory requests")
    principal = _principal(session, request, scope="deployment:report")
    response.headers["Cache-Control"] = "no-store"
    try:
        result = record(session, client_id=int(principal.client.id), credential_id=principal.credential.id,
                        deployment_id=deployment_id, body=body, now=utcnow())
        session.commit()
        return result
    except (ValueError, RuntimeError, OSError, TypeError, KeyError) as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail="Legacy rotation inventory denied",
                            headers={"Cache-Control": "no-store"}) from exc


@router.post("/clientflow-update/local-retention/review")
def review_clientflow_local_retention(body: LocalRetentionReviewRequest, request: Request,
                                      response: Response, session: Session = Depends(get_session)):
    """Authenticated observation review, explicitly not a deletion permit."""
    from ..clientflow_local_retention_review import review_local_retention
    principal = _principal(session, request, scope="deployment:read")
    response.headers["Cache-Control"] = "no-store"
    try:
        result = review_local_retention(session, client_id=int(principal.client.id),
            credential_id=principal.credential.id, inventory=body)
        session.rollback()  # release review locks, never authorize mutation
        return result
    except (ValueError, RuntimeError, OSError) as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail="Local retention review denied",
                            headers={"Cache-Control": "no-store"}) from exc

@router.post("/clientflow-update/local-retention/preflight")
def preflight_clientflow_local_retention(body: LocalRetentionReviewRequest, request: Request,
                                         response: Response, session: Session = Depends(get_session)):
    """Read-only authenticated reference delivery; never create a reservation."""
    from .. import clientflow_managed_rollout as managed
    from ..clientflow_local_retention_review import review_local_retention
    from ..clientflow_retention_archive_reference import preflight_reference
    from ..clientflow_retention_reservation import select_retirement_candidate
    principal = _principal(session, request, scope="deployment:read")
    response.headers["Cache-Control"] = "no-store"
    try:
        review = review_local_retention(session, client_id=int(principal.client.id),
            credential_id=principal.credential.id, inventory=body)
        candidate = select_retirement_candidate(review)
        reference = preflight_reference(managed.load_registry(), body,
            [body.active_release_id, body.previous_release_id, candidate])
        if reference["registry_sha256"] != review["registry_sha256"]:
            raise ValueError("Archive reference review changed")
        session.rollback()
        return {"mode": "read_only_local_retention_preflight", "review": review,
                "retire_release_id": candidate, "archive_reference": reference,
                "execution_enabled": retention_protocol.enabled(),
                "reservation_created": False, "deletion_authorized": False}
    except (ValueError, RuntimeError, OSError) as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail="Local retention preflight denied",
                            headers={"Cache-Control": "no-store"}) from exc

def _retention_identity(session, request, response, *, scope):
    principal = _principal(session, request, scope=scope)
    response.headers["Cache-Control"] = "no-store"
    identity = {"client_id": int(principal.client.id), "credential_id": principal.credential.id}
    # Principal attributes may have refreshed expired ORM objects after auth.
    # No read transaction should survive external network I/O.
    session.rollback()
    return identity


def _retention_denied(session, detail, exc=None):
    session.rollback()
    error = HTTPException(status_code=409, detail=detail, headers={"Cache-Control": "no-store"})
    raise error from exc


@router.post("/clientflow-update/local-retention/reservations")
def reserve_clientflow_local_retention(body: retention_protocol.ReservationRequest, request: Request,
                                       response: Response, session: Session = Depends(get_session)):
    from ..clientflow_retention_reservation import reserve
    identity = _retention_identity(session, request, response, scope="deployment:report")
    try:
        result = reserve(session, **identity, operation_id=body.operation_id, inventory=body.inventory,
                         expected_inventory_sha256=body.expected_inventory_sha256,
                         allow_new=retention_protocol.enabled() and not body.recover_only)
        session.commit()
        return result
    except (ValueError, RuntimeError, OSError) as exc:
        _retention_denied(session, "Local retention reservation denied", exc)


@router.post("/clientflow-update/local-retention/reservations/{operation_id}/status")
def status_clientflow_local_retention(operation_id: str, body: retention_protocol.StatusRequest,
                                      request: Request, response: Response, session: Session = Depends(get_session)):
    from ..clientflow_retention_reservation import operation_status
    identity = _retention_identity(session, request, response, scope="deployment:read")
    try:
        result = operation_status(session, **identity, operation_id=operation_id,
                                  reservation_sha256=body.reservation_sha256)
        session.rollback()
        return result
    except (ValueError, RuntimeError, OSError) as exc:
        _retention_denied(session, "Local retention status denied", exc)


@router.post("/clientflow-update/local-retention/reservations/{operation_id}/execute")
def execute_clientflow_local_retention(operation_id: str, body: retention_protocol.ExecutionRequest,
                                       request: Request, response: Response, session: Session = Depends(get_session)):
    from ..clientflow_retention_reservation import execution_context, fence_execution
    from ..clientflow_retention_live_archive import verify_live_archive
    from ..rate_limit import enforce_key_rate_limit
    identity = _retention_identity(session, request, response, scope="deployment:report")
    if not retention_protocol.enabled():
        _retention_denied(session, "Local retention execution disabled")
    args = {**identity, "operation_id": operation_id, "reservation_sha256": body.reservation_sha256,
            "local_report": body.local_report.model_dump()}
    try:
        context = execution_context(session, **args)
        session.rollback()
        enforce_key_rate_limit(bucket="clientflow-retention-execution", key=str(identity["client_id"]),
                               max_attempts=6, window_seconds=300)
        # No DB transaction/locks held during the bounded server-only read.
        observation = verify_live_archive(context["registry"], context["required_ids"])
        if not retention_protocol.enabled():
            _retention_denied(session, "Local retention execution disabled")
        fence = fence_execution(session, **args, archive_observation=observation)
        session.commit()  # Never return a grant before the durable fence.
        return {"mode": "local_retention_execution_grant", "client_id": identity["client_id"],
                "credential_id": context["reservation_credential_id"], "operation_id": operation_id,
                "reservation_sha256": body.reservation_sha256, "fence": fence,
                "live_archive_availability_verified": True, "deletion_authorized": True}
    except (ValueError, RuntimeError, OSError) as exc:
        _retention_denied(session, "Local retention execution denied", exc)


@router.post("/clientflow-update/local-retention/reservations/{operation_id}/reconcile")
def reconcile_clientflow_local_retention(operation_id: str, body: retention_protocol.ReconcileRequest,
                                         request: Request, response: Response, session: Session = Depends(get_session)):
    from ..clientflow_retention_reservation import reconcile
    identity = _retention_identity(session, request, response, scope="deployment:report")
    # Disabling new handoffs must not prevent an already fenced operation
    # from reporting its exact terminal receipt.
    try:
        result = reconcile(session, **identity, operation_id=operation_id,
                           reservation_sha256=body.reservation_sha256,
                           inventory=body.inventory, local_receipt=body.local_receipt)
        session.commit()
        return {"state": "reconciled", "closure": result, "deletion_authorized": False}
    except (ValueError, RuntimeError, OSError) as exc:
        _retention_denied(session, "Local retention reconciliation denied", exc)



class RetentionCredentialReceiptRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    operation_id: retention_protocol.OperationID
    public_key_pem: str = PydanticField(min_length=80, max_length=4096)


@router.post("/clientflow-update/local-retention/recovery-credential-receipt", response_model=UpdateCredentialRead)
def read_retention_recovery_credential_receipt(body: RetentionCredentialReceiptRequest, request: Request,
                                               response: Response, session: Session = Depends(get_session)):
    from ..clientflow_retention_reservation import recovery_key_receipt, RetentionReservationDenied
    response.headers["Cache-Control"] = "no-store"
    enforce_request_rate_limit(request, bucket="clientflow-retention-key-receipt", max_attempts=20, window_seconds=60,
                               detail="For mange recoveryforsøg")
    try:
        credential = recovery_key_receipt(session, operation_id=body.operation_id, public_key_pem=body.public_key_pem)
        verify_dpop_proof(session, request=request, proof=request.headers.get("DPoP", ""),
                          credential=credential, access_token=None)
        session.commit()
        session.refresh(credential)
        return _credential_read(credential)
    except (ClientFlowUpdateAuthError, RetentionReservationDenied) as exc:
        session.rollback()
        raise HTTPException(status_code=401, detail="Recoverykvittering ikke verificeret") from exc



class RollbackPreparationStatusRequest(retention_protocol.Strict):
    operation_id: retention_protocol.OperationID | None = None


@router.post("/clientflow-update/managed-rollback/preparation/status")
def client_rollback_preparation_status(body: RollbackPreparationStatusRequest, request: Request,
                                        response: Response, session: Session = Depends(get_session)):
    from ..clientflow_managed_rollback_preparation import client_status
    identity = _retention_identity(session,request,response,scope="deployment:read")
    try:
        result=client_status(session,**identity,operation_id=body.operation_id,expire_selected=True)
        session.commit()  # May persist an unissued order's expiry cancellation, never clear its claim.
        return result
    except (ValueError,RuntimeError,OSError) as exc:
        _retention_denied(session,"Rollback preparation status denied",exc)


@router.post("/clientflow-update/managed-rollback/preparation/observe")
def client_rollback_preparation_observe(body: LocalPreparation, request: Request,response: Response,
                                         session: Session = Depends(get_session)):
    from ..clientflow_managed_rollback_preparation import observe
    identity = _retention_identity(session,request,response,scope="deployment:report")
    try:
        result=observe(session,**identity,report=body)
        session.commit()
        return result
    except (ValueError,RuntimeError,OSError) as exc:
        _retention_denied(session,"Rollback preparation observation denied",exc)



@router.get("/clientflow-update/managed-rollback/artifacts/{operation_id}/{request_sha256}")
def download_selected_rollback_artifact(operation_id: str, request_sha256: str, request: Request,
                                        response: Response, session: Session = Depends(get_session)):
    from ..clientflow_server_rollback_artifact import open_download
    identity = _retention_identity(session, request, response, scope="artifact:authorize")
    handle = None
    try:
        artifact, handle = open_download(session, **identity, operation_id=operation_id,
                                         request_sha256=request_sha256)
        session.rollback()
    except (ValueError, RuntimeError, OSError, KeyError) as exc:
        if handle is not None:
            handle.close()
        _retention_denied(session, "Server rollback artifact denied", exc)

    def stream():
        try:
            while chunk := handle.read(1024 * 1024):
                yield chunk
        finally:
            handle.close()

    return StreamingResponse(stream(), media_type="application/octet-stream", headers={
        "Cache-Control": "no-store, max-age=0",
        "Content-Length": str(artifact.bundle_size),
        "ETag": f'"sha256-{artifact.bundle_sha256}"',
        "X-Content-Type-Options": "nosniff",
    })


@router.post("/clientflow-update/managed-rollback/execution/grant")
def client_managed_rollback_grant(body: ManagedRollbackGrant, request: Request,
                                  response: Response, session: Session = Depends(get_session)):
    from ..clientflow_managed_rollback_delivery import grant
    identity = _retention_identity(session,request,response,scope="deployment:report")
    try:
        result=grant(session,**identity,report=body)
        session.commit()  # No envelope before durable fence and evidence.
        return result
    except (ValueError,RuntimeError,OSError) as exc:
        _retention_denied(session,"Managed rollback grant denied",exc)


@router.post("/clientflow-update/managed-rollback/execution/reconcile")
def client_managed_rollback_reconcile(body: ManagedRollbackResult, request: Request,
                                      response: Response, session: Session = Depends(get_session)):
    from ..clientflow_managed_rollback_delivery import reconcile
    identity = _retention_identity(session,request,response,scope="deployment:report")
    try:
        result=reconcile(session,**identity,report=body)
        session.commit()
        return result
    except (ValueError,RuntimeError,OSError) as exc:
        _retention_denied(session,"Managed rollback result denied",exc)



from ..clientflow_managed_rollback_closure import ClosureRequest as ManagedRollbackCleanup, ClosureReceipt as ManagedRollbackClosure


@router.post("/clientflow-update/managed-rollback/execution/cleanup")
def client_managed_rollback_cleanup(body: ManagedRollbackCleanup, request: Request,
                                    response: Response, session: Session = Depends(get_session)):
    from ..clientflow_managed_rollback_closure import authorize_cleanup
    identity = _retention_identity(session,request,response,scope="deployment:report")
    try:
        result=authorize_cleanup(session,**identity,report=body)
        session.commit()
        return result
    except (ValueError,RuntimeError,OSError) as exc:
        _retention_denied(session,"Managed rollback cleanup denied",exc)


@router.post("/clientflow-update/managed-rollback/execution/close")
def client_managed_rollback_close(body: ManagedRollbackClosure, request: Request,
                                  response: Response, session: Session = Depends(get_session)):
    from ..clientflow_managed_rollback_closure import finish
    identity = _retention_identity(session,request,response,scope="deployment:report")
    try:
        result=finish(session,**identity,report=body)
        session.commit()
        return result
    except (ValueError,RuntimeError,OSError) as exc:
        _retention_denied(session,"Managed rollback closure denied",exc)



from ..clientflow_managed_rollback_expiry import ExpiryRequest as ManagedRollbackExpiry


@router.post("/clientflow-update/managed-rollback/execution/expire")
def client_managed_rollback_expiry(body: ManagedRollbackExpiry,request: Request,
                                  response: Response,session: Session=Depends(get_session)):
    from ..clientflow_managed_rollback_expiry import reconcile_expired
    identity=_retention_identity(session,request,response,scope="deployment:report")
    try:
        result=reconcile_expired(session,**identity,report=body)
        session.commit()
        return result
    except (ValueError,RuntimeError,OSError) as exc:
        _retention_denied(session,"Managed rollback expiry denied",exc)



from ..clientflow_managed_rollback_preparation import CancellationReceipt as ManagedRollbackCancellationReceipt


@router.post("/clientflow-update/managed-rollback/preparation/cancellation-receipt")
def client_managed_rollback_cancellation_receipt(body: ManagedRollbackCancellationReceipt,request: Request,
                                                response: Response,session: Session=Depends(get_session)):
    from ..clientflow_managed_rollback_preparation import acknowledge_cancellation
    identity=_retention_identity(session,request,response,scope="deployment:report")
    try:
        result=acknowledge_cancellation(session,**identity,report=body)
        session.commit()
        return result
    except (ValueError,RuntimeError,OSError) as exc:
        _retention_denied(session,"Managed rollback cancellation receipt denied",exc)



@router.post("/clientflow-update/managed-rollback/recovery-credential-receipt",response_model=UpdateCredentialRead)
def read_rollback_recovery_credential_receipt(body: RetentionCredentialReceiptRequest,request: Request,
                                              response: Response,session: Session=Depends(get_session)):
    from ..clientflow_retention_reservation import recovery_key_receipt,RetentionReservationDenied
    response.headers["Cache-Control"]="no-store"
    enforce_request_rate_limit(request,bucket="clientflow-rollback-key-receipt",max_attempts=20,window_seconds=60,
                               detail="For mange recoveryforsøg")
    try:
        credential=recovery_key_receipt(session,operation_id=body.operation_id,public_key_pem=body.public_key_pem,
                                        operation_kind="rollback")
        verify_dpop_proof(session,request=request,proof=request.headers.get("DPoP",""),
                          credential=credential,access_token=None)
        session.commit()
        session.refresh(credential)
        return _credential_read(credential)
    except (ClientFlowUpdateAuthError,RetentionReservationDenied) as exc:
        session.rollback()
        raise HTTPException(status_code=401,detail="Rollback recoverykvittering ikke verificeret") from exc
