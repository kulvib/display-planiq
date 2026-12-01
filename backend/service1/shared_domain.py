"""Shared ClientFlow control-plane primitives for status/display/system.

Livestream, Terminal and Remote Desktop own isolated authentication/control
planes and must never pass through this module.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import os
import secrets
import uuid
from typing import Any

import jwt
from fastapi import HTTPException
from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlmodel import Session, select

from .auth import SECRET_KEY, verify_password
from .client_domain_models import ClientCommand, ClientDomainCredential, ClientDomainStatus
from .display_control import apply_display_command_failure, display_agent_supports_commands
from .models import Client
from .realtime_wakeup import queue_release_version_observation

SHARED_DOMAINS = frozenset({"status", "display", "system"})
COMMAND_DOMAINS = frozenset({"display", "system"})
DOMAIN_TOKEN_TTL_SECONDS = min(
    max(60, int(os.getenv("CLIENTFLOW_DOMAIN_TOKEN_TTL_SECONDS", "600"))),
    3600,
)
DOMAIN_TOKEN_ISSUER = (
    os.getenv("CLIENTFLOW_DOMAIN_TOKEN_ISSUER") or "planiq-display-api"
).strip()
DOMAIN_TOKEN_ALGORITHM = "HS256"


@dataclass(frozen=True)
class SharedAgentAuthorization:
    """One-request authorization result from the canonical joined DB check.

    The parent Client is deliberately returned from the same SELECT that
    revalidates credential revocation/token-version and client lifecycle.
    Hot-path callers can therefore reuse already-authorized client state
    without a second Client SELECT or any cross-request cache.
    """

    credential: ClientDomainCredential
    client: Client


@dataclass(frozen=True)
class SharedStatusReceipt:
    client_id: int
    domain: str
    observed_state: str
    reported_at: datetime


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _validate_domain(domain: str, *, commands: bool = False) -> str:
    allowed = COMMAND_DOMAINS if commands else SHARED_DOMAINS
    if domain not in allowed:
        raise HTTPException(status_code=404, detail="Domæne-endpoint ikke fundet")
    return domain


def _validate_credential_id(value: str) -> str:
    try:
        return str(uuid.UUID(str(value)))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=401, detail="Ugyldigt credential") from exc


def authenticate_shared_credential(
    session: Session,
    *,
    client_id: int,
    credential_id: str,
    domain: str,
    client_secret: str,
) -> ClientDomainCredential:
    _validate_domain(domain)
    credential_id = _validate_credential_id(credential_id)
    credential = session.exec(
        select(ClientDomainCredential)
        .join(Client, Client.id == ClientDomainCredential.client_id)
        .where(
            ClientDomainCredential.id == credential_id,
            ClientDomainCredential.client_id == client_id,
            ClientDomainCredential.domain == domain,
            ClientDomainCredential.revoked_at.is_(None),
            Client.id == client_id,
            func.lower(Client.status) == "approved",
        )
    ).first()
    if credential is None:
        raise HTTPException(status_code=401, detail="Ugyldigt credential")
    try:
        verified = verify_password(client_secret, credential.secret_hash)
    except Exception:
        verified = False
    if not verified:
        raise HTTPException(status_code=401, detail="Ugyldigt credential")
    credential.last_used_at = utcnow()
    session.add(credential)
    return credential


def create_shared_domain_token(credential: ClientDomainCredential) -> tuple[str, datetime]:
    _validate_domain(credential.domain)
    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(seconds=DOMAIN_TOKEN_TTL_SECONDS)
    audience = f"clientflow-domain:{credential.domain}"
    scope = f"clientflow:{credential.domain}"
    claims = {
        "iss": DOMAIN_TOKEN_ISSUER,
        "sub": f"client:{credential.client_id}:{credential.id}",
        "principal": "client_domain",
        "client_id": credential.client_id,
        "credential_id": credential.id,
        "domain": credential.domain,
        "scope": scope,
        "aud": audience,
        "token_version": credential.token_version,
        "iat": int(now.timestamp()),
        "nbf": int(now.timestamp()),
        "exp": int(expires_at.timestamp()),
        "jti": str(uuid.uuid4()),
    }
    token = jwt.encode(claims, SECRET_KEY, algorithm=DOMAIN_TOKEN_ALGORITHM)
    return token, expires_at


def issue_shared_domain_token_response(
    session: Session,
    *,
    client_id: int,
    credential_id: str,
    domain: str,
    client_secret: str,
) -> dict[str, Any]:
    credential = authenticate_shared_credential(
        session,
        client_id=client_id,
        credential_id=credential_id,
        domain=domain,
        client_secret=client_secret,
    )
    token, expires_at = create_shared_domain_token(credential)
    return {
        "access_token": token,
        "token_type": "bearer",
        "expires_in": DOMAIN_TOKEN_TTL_SECONDS,
        "client_id": credential.client_id,
        "credential_id": credential.id,
        "domain": credential.domain,
        "audience": f"clientflow-domain:{credential.domain}",
        "scope": f"clientflow:{credential.domain}",
        "issuer": DOMAIN_TOKEN_ISSUER,
        "token_version": credential.token_version,
        "expires_at": expires_at,
    }




def verify_shared_agent_wake_token(authorization: str | None, *, client_id: int, domain: str) -> dict[str, Any]:
    """Cryptographically validate a wake-only agent token without a DB read.

    Wake channels carry no command payload and cannot claim/renew/complete work.
    Revocation therefore remains enforced on every durable queue operation while
    this bounded token allows idle wake traffic to stay off Postgres.
    """
    _validate_domain(domain)
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Bearer token mangler")
    token = authorization[7:].strip()
    try:
        claims = jwt.decode(
            token,
            SECRET_KEY,
            algorithms=[DOMAIN_TOKEN_ALGORITHM],
            audience=f"clientflow-domain:{domain}",
            issuer=DOMAIN_TOKEN_ISSUER,
            options={
                "require": [
                    "exp", "iat", "nbf", "jti", "sub", "client_id",
                    "credential_id", "domain", "scope", "token_version",
                ]
            },
        )
    except jwt.PyJWTError as exc:
        raise HTTPException(status_code=401, detail="Ugyldigt domæne-agent token") from exc
    credential_id = str(claims.get("credential_id") or "")
    if (
        claims.get("principal") != "client_domain"
        or claims.get("domain") != domain
        or claims.get("scope") != f"clientflow:{domain}"
        or int(claims.get("client_id") or 0) != int(client_id)
        or claims.get("sub") != f"client:{client_id}:{credential_id}"
    ):
        raise HTTPException(status_code=403, detail="Token tilhører et andet domæne eller klient")
    return claims

def require_shared_agent_context(
    session: Session,
    authorization: str | None,
    *,
    client_id: int,
    domain: str,
) -> SharedAgentAuthorization:
    """Validate one agent request and return its already-authorized Client.

    Revocation, token-version, approval and deletion remain database-authoritative
    on every request.  This only avoids throwing away the Client row that the
    authorization JOIN has already read.
    """
    _validate_domain(domain)
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Bearer token mangler")
    token = authorization[7:].strip()
    try:
        claims = jwt.decode(
            token,
            SECRET_KEY,
            algorithms=[DOMAIN_TOKEN_ALGORITHM],
            audience=f"clientflow-domain:{domain}",
            issuer=DOMAIN_TOKEN_ISSUER,
            options={
                "require": [
                    "exp", "iat", "nbf", "jti", "sub", "client_id",
                    "credential_id", "domain", "scope", "token_version",
                ]
            },
        )
    except jwt.PyJWTError as exc:
        raise HTTPException(status_code=401, detail="Ugyldigt domæne-agent token") from exc

    credential_id = str(claims.get("credential_id") or "")
    if (
        claims.get("principal") != "client_domain"
        or claims.get("domain") != domain
        or claims.get("scope") != f"clientflow:{domain}"
        or int(claims.get("client_id") or 0) != int(client_id)
        or claims.get("sub") != f"client:{client_id}:{credential_id}"
    ):
        raise HTTPException(status_code=403, detail="Token tilhører et andet domæne eller klient")

    authorized = session.exec(
        select(ClientDomainCredential, Client)
        .join(Client, Client.id == ClientDomainCredential.client_id)
        .where(
            ClientDomainCredential.id == credential_id,
            ClientDomainCredential.client_id == client_id,
            ClientDomainCredential.domain == domain,
            ClientDomainCredential.revoked_at.is_(None),
            ClientDomainCredential.token_version == int(claims["token_version"]),
            Client.id == client_id,
            func.lower(Client.status) == "approved",
            Client.deleted_at.is_(None),
        )
    ).first()
    if authorized is None:
        raise HTTPException(status_code=401, detail="Credential er tilbagekaldt, forældet eller klienten er deaktiveret")
    credential, client = authorized
    return SharedAgentAuthorization(credential=credential, client=client)


def require_shared_agent_token(
    session: Session,
    authorization: str | None,
    *,
    client_id: int,
    domain: str,
) -> ClientDomainCredential:
    """Compatibility wrapper for callers that only need the credential."""
    return require_shared_agent_context(
        session,
        authorization,
        client_id=client_id,
        domain=domain,
    ).credential


def upsert_shared_status(
    session: Session,
    *,
    credential: ClientDomainCredential,
    schema_version: int,
    observed_state: str,
    status_payload: dict[str, Any],
    agent_version: str | None,
    boot_id: str | None,
) -> SharedStatusReceipt:
    """Persist liveness/status in one DB statement on supported production/test DBs.

    ``(client_id, domain)`` is unique.  PostgreSQL and SQLite can therefore use
    an atomic INSERT .. ON CONFLICT DO UPDATE instead of a SELECT followed by
    INSERT/UPDATE on every 15-second heartbeat.  Other SQLAlchemy dialects keep
    the conservative ORM fallback.
    """
    if schema_version != 1:
        raise HTTPException(status_code=422, detail="Status schema_version understøttes ikke")

    reported_at = utcnow()
    normalized_state = observed_state[:80]
    normalized_agent_version = agent_version[:80] if agent_version else None
    normalized_boot_id = boot_id[:128] if boot_id else None
    values = {
        "id": str(uuid.uuid4()),
        "client_id": credential.client_id,
        "domain": credential.domain,
        "schema_version": schema_version,
        "observed_state": normalized_state,
        "status_payload": status_payload,
        "agent_version": normalized_agent_version,
        "boot_id": normalized_boot_id,
        "credential_id": credential.id,
        "reported_at": reported_at,
    }
    update_values = {key: value for key, value in values.items() if key != "id"}
    dialect_name = session.get_bind().dialect.name
    if dialect_name in {"postgresql", "sqlite"}:
        insert_factory = postgresql_insert if dialect_name == "postgresql" else sqlite_insert
        statement = insert_factory(ClientDomainStatus.__table__).values(**values)
        statement = statement.on_conflict_do_update(
            index_elements=["client_id", "domain"],
            set_=update_values,
        )
        session.execute(statement)
    else:
        row = session.exec(
            select(ClientDomainStatus).where(
                ClientDomainStatus.client_id == credential.client_id,
                ClientDomainStatus.domain == credential.domain,
            )
        ).first()
        if row is None:
            row = ClientDomainStatus(**values)
        else:
            for key, value in update_values.items():
                setattr(row, key, value)
        session.add(row)

    if credential.domain == "status":
        queue_release_version_observation(
            session, client_id=credential.client_id, credential_id=credential.id,
            agent_version=normalized_agent_version,
        )
    return SharedStatusReceipt(
        client_id=credential.client_id,
        domain=credential.domain,
        observed_state=normalized_state,
        reported_at=reported_at,
    )


def _claim_digest(claim_token: str) -> str:
    return hashlib.sha256(claim_token.encode("utf-8")).hexdigest()


def _clear_claim(row: ClientCommand) -> None:
    row.claim_token_hash = None
    row.claimed_by_credential_id = None
    row.claimed_at = None
    row.lease_expires_at = None


def _load_active_command_rows(
    session: Session,
    *,
    client_id: int,
    domain: str,
) -> list[ClientCommand]:
    """Lock the active queue once so an idle claim needs one queue SELECT.

    The previous claim path selected active rows for reconciliation and then
    selected the candidate again.  A single ordered FOR UPDATE read preserves
    the same serialized per-client/domain queue semantics while avoiding the
    duplicate database round-trip on every agent poll.
    """
    return list(
        session.exec(
            select(ClientCommand)
            .where(
                ClientCommand.client_id == client_id,
                ClientCommand.domain == domain,
                ClientCommand.status.in_(["queued", "claimed"]),
            )
            .order_by(ClientCommand.available_at, ClientCommand.requested_at, ClientCommand.id)
            .with_for_update()
        ).all()
    )


def _reconcile_command_state(
    session: Session,
    *,
    client_id: int,
    domain: str,
    now: datetime,
    rows: list[ClientCommand] | None = None,
) -> list[ClientCommand]:
    # Scope reconciliation to exactly one shared command domain/client.
    active_rows = rows if rows is not None else _load_active_command_rows(
        session,
        client_id=client_id,
        domain=domain,
    )
    current_boot_id = None
    needs_boot_id = domain == "system" and any(
        row.command_type in {"reboot", "update_os", "update_firmware"}
        for row in active_rows
    )
    if needs_boot_id:
        client = session.get(Client, client_id)
        current_boot_id = str(getattr(client, "last_boot_id", "") or "") if client is not None else None
    system_recovery_capable: bool | None = None
    for row in active_rows:
        if row.expires_at <= now:
            row.status = "expired"
            row.completed_at = now
            row.error_code = "command_expired"
            row.error_message = "Kommandoens udløbstidspunkt er passeret"
            _clear_claim(row)
            session.add(row)
            if row.command_type == "rotation_inventory":
                from .realtime_wakeup import queue_release_admin_wakeup
                queue_release_admin_wakeup(session)
            if domain == "display" and row.command_type in {"detect_resolution", "apply_resolution"}:
                apply_display_command_failure(
                    session, client_id=client_id, command_id=row.id, error_message=row.error_message
                )
            continue
        if domain == "system" and row.command_type == "reboot":
            payload = row.payload if isinstance(row.payload, dict) else {}
            requested_boot = str(payload.get("requested_boot_id") or "")
            if requested_boot and current_boot_id and requested_boot != current_boot_id:
                if (
                    row.status == "queued"
                    and payload.get("recovery_only") is True
                    and str(payload.get("recovery_boot_id") or "") == current_boot_id
                ):
                    # This *already* is a fail-closed recovery-only replay.
                    # A second reconciliation must not cancel it before claim.
                    continue
                # The canonical Status agent observed a new boot. A queued
                # reboot from the preceding boot must *never* be executed now.
                # Do not equate a changed boot with a successful System command:
                # an unrelated local reboot could have occurred.
                if row.status == "claimed" and not payload.get("recovery_only"):
                    if system_recovery_capable is None:
                        status_row = session.exec(
                            select(ClientDomainStatus).where(
                                ClientDomainStatus.client_id == client_id,
                                ClientDomainStatus.domain == "system",
                            )
                        ).first()
                        status_payload = (
                            status_row.status_payload if status_row is not None
                            and isinstance(status_row.status_payload, dict) else {}
                        )
                        system_recovery_capable = bool(
                            status_payload.get("safe_reboot_recovery") is True
                            and status_row is not None
                            and status_row.observed_state == "online"
                            and str(status_row.boot_id or "") == current_boot_id
                        )
                    if system_recovery_capable and row.attempt_count < row.max_attempts:
                        # Only new brokers advertising the capability may be
                        # asked to replay the *same* id in recovery-only mode.
                        # They refuse to create a new journal entry if absent.
                        row.payload = {
                            **payload,
                            "recovery_only": True,
                            "recovery_boot_id": current_boot_id,
                        }
                        row.status = "queued"
                        row.available_at = now
                        _clear_claim(row)
                        session.add(row)
                        continue
                # Legacy 1.3.38 agents do not implement recovery-only: fail
                # closed rather than risk a second reboot. An already-queued
                # request also cannot be attributed to the new boot.
                row.status = "failed" if row.status == "claimed" else "cancelled"
                row.completed_at = now
                row.error_code = "reboot_completion_unverified_after_boot"
                row.error_message = (
                    "Ny opstart registreret, men kommandokvittering fra broker kan ikke bekræftes; "
                    "forældet genstart må ikke udføres igen"
                )
                _clear_claim(row)
                session.add(row)
                continue
        if row.status == "claimed" and domain == "system" and row.command_type in {"update_os", "update_firmware"}:
            payload = row.payload if isinstance(row.payload, dict) else {}
            requested_boot_id = str(payload.get("requested_boot_id") or "")
            if requested_boot_id and current_boot_id and current_boot_id != requested_boot_id:
                # Status is the boot authority. Requeue immediately after a real
                # boot so the System agent can reclaim the exact command and let
                # the broker complete from its durable reboot_requested journal.
                if row.attempt_count >= row.max_attempts:
                    row.status = "failed"
                    row.completed_at = now
                    row.error_code = "boot_recovery_attempts_exhausted"
                    row.error_message = "System-opdatering kunne ikke genoptages efter reboot"
                else:
                    row.status = "queued"
                    row.available_at = now
                _clear_claim(row)
                session.add(row)
                continue
        if row.status == "claimed" and row.lease_expires_at is not None and row.lease_expires_at <= now:
            if row.attempt_count >= row.max_attempts:
                row.status = "failed"
                row.completed_at = now
                row.error_code = "lease_attempts_exhausted"
                row.error_message = "Kommandoens lease udløb og max_attempts er nået"
            else:
                row.status = "queued"
                row.available_at = now
            _clear_claim(row)
            session.add(row)
            if row.status == "failed" and domain == "display" and row.command_type in {"detect_resolution", "apply_resolution"}:
                apply_display_command_failure(
                    session, client_id=client_id, command_id=row.id, error_message=row.error_message
                )
    return active_rows


def claim_shared_command(
    session: Session,
    *,
    credential: ClientDomainCredential,
    lease_seconds: int,
) -> dict[str, Any]:
    domain = _validate_domain(credential.domain, commands=True)
    lease_seconds = min(max(int(lease_seconds), 10), 300)
    now = utcnow()
    active_rows = _load_active_command_rows(
        session,
        client_id=credential.client_id,
        domain=domain,
    )
    if not active_rows:
        return {"claimed": None}

    # Preserve the previous fail-closed Display capability gate, but do not
    # read the status row on the overwhelmingly common empty-queue poll.
    if domain == "display":
        status = session.exec(
            select(ClientDomainStatus).where(
                ClientDomainStatus.client_id == credential.client_id,
                ClientDomainStatus.domain == "display",
            )
        ).first()
        if status is None or not display_agent_supports_commands(status.agent_version):
            return {"claimed": None}

    _reconcile_command_state(
        session,
        client_id=credential.client_id,
        domain=domain,
        now=now,
        rows=active_rows,
    )
    # A System agent can resume before the canonical Status agent has posted
    # the new boot. The System-agent's authenticated boot report is a *veto*
    # (never completion authority): don't send a queued reboot addressed to
    # a previous boot, even briefly during this cross-domain handover.
    system_reported_boot: str | None = None
    if domain == "system" and any(
        row.status == "queued" and row.command_type == "reboot" for row in active_rows
    ):
        system_status = session.exec(
            select(ClientDomainStatus).where(
                ClientDomainStatus.client_id == credential.client_id,
                ClientDomainStatus.domain == "system",
            )
        ).first()
        system_reported_boot = str(system_status.boot_id or "") if system_status else None

    # Revalidate capability at delivery, not only when the operator queued it.
    # No extra read for ordinary System polls or other command types.
    rollback_channel = False
    rollback_actions = {"rollback_recovery_prepare", "rollback_recovery_install"}
    if domain == "system" and any(row.status == "queued" and row.command_type in rollback_actions for row in active_rows):
        from .clientflow_retention_remote_recovery import _channel
        rollback_channel = _channel(session, credential.client_id, operation_kind="rollback")

    def survey_matches(candidate: ClientCommand) -> bool:
        if candidate.command_type != "rotation_inventory":
            return True
        if domain != "system":
            return False
        from .clientflow_rotation_inventory import claim_allowed
        return claim_allowed(session, candidate, credential)

    def boot_matches_reboot_command(candidate: ClientCommand) -> bool:
        if domain != "system" or candidate.command_type != "reboot":
            return True
        payload = candidate.payload if isinstance(candidate.payload, dict) else {}
        expected = str(
            (payload.get("recovery_boot_id") if payload.get("recovery_only") is True
             else payload.get("requested_boot_id")) or ""
        )
        return bool(expected and system_reported_boot == expected)

    row = next(
        (
            candidate
            for candidate in active_rows
            if candidate.status == "queued"
            and candidate.available_at <= now
            and candidate.expires_at > now
            and candidate.attempt_count < candidate.max_attempts
            and boot_matches_reboot_command(candidate)
            and survey_matches(candidate)
            and (candidate.command_type not in rollback_actions or (domain == "system" and rollback_channel))
        ),
        None,
    )
    if row is None:
        return {"claimed": None}

    claim_token = secrets.token_urlsafe(32)
    row.status = "claimed"
    row.claim_token_hash = _claim_digest(claim_token)
    row.claimed_by_credential_id = credential.id
    row.claimed_at = now
    row.lease_expires_at = now + timedelta(seconds=lease_seconds)
    row.attempt_count += 1
    session.add(row)
    if row.command_type == "rotation_inventory":
        from .realtime_wakeup import queue_release_admin_wakeup
        queue_release_admin_wakeup(session)
    return {
        "claimed": {
            "command": {
                "id": row.id,
                "client_id": row.client_id,
                "domain": row.domain,
                "command_type": row.command_type,
                "schema_version": row.schema_version,
                "payload": row.payload,
                "requested_at": row.requested_at,
                "available_at": row.available_at,
                "expires_at": row.expires_at,
                "attempt_count": row.attempt_count,
                "max_attempts": row.max_attempts,
            },
            "claim_token": claim_token,
            "lease_expires_at": row.lease_expires_at,
        }
    }


def _require_claimed_command(
    session: Session,
    *,
    credential: ClientDomainCredential,
    command_id: str,
    claim_token: str,
) -> ClientCommand:
    domain = _validate_domain(credential.domain, commands=True)
    row = session.exec(
        select(ClientCommand)
        .where(
            ClientCommand.id == command_id,
            ClientCommand.client_id == credential.client_id,
            ClientCommand.domain == domain,
        )
        .with_for_update()
    ).first()
    now = utcnow()
    if (
        row is None
        or row.status != "claimed"
        or row.claimed_by_credential_id != credential.id
        or not row.claim_token_hash
        or not secrets.compare_digest(row.claim_token_hash, _claim_digest(claim_token))
    ):
        raise HTTPException(status_code=409, detail="Command claim er ikke længere gyldigt")
    if row.expires_at <= now or row.lease_expires_at is None or row.lease_expires_at <= now:
        raise HTTPException(status_code=409, detail="Command lease er udløbet")
    return row


def renew_shared_command(
    session: Session,
    *,
    credential: ClientDomainCredential,
    command_id: str,
    claim_token: str,
    lease_seconds: int,
) -> dict[str, Any]:
    row = _require_claimed_command(
        session,
        credential=credential,
        command_id=command_id,
        claim_token=claim_token,
    )
    lease_seconds = min(max(int(lease_seconds), 10), 300)
    row.lease_expires_at = min(
        utcnow() + timedelta(seconds=lease_seconds),
        row.expires_at,
    )
    session.add(row)
    return {"renewed": True, "lease_expires_at": row.lease_expires_at}


def complete_shared_command(
    session: Session,
    *,
    credential: ClientDomainCredential,
    command_id: str,
    claim_token: str,
    result: dict[str, Any],
) -> dict[str, Any]:
    row = _require_claimed_command(
        session,
        credential=credential,
        command_id=command_id,
        claim_token=claim_token,
    )
    if row.command_type == "rotation_inventory":
        from .clientflow_rotation_inventory import authenticated_completion
        try:
            result = authenticated_completion(session, row, credential, result)
        except (ValueError, RuntimeError, OSError, KeyError, TypeError) as exc:
            raise HTTPException(status_code=409, detail="Rotation inventory could not be authenticated") from exc
    row.status = "succeeded"
    row.result = result
    row.error_code = None
    row.error_message = None
    row.completed_at = utcnow()
    _clear_claim(row)
    session.add(row)
    return {"completed": True, "status": row.status}


def fail_shared_command(
    session: Session,
    *,
    credential: ClientDomainCredential,
    command_id: str,
    claim_token: str,
    error_code: str,
    error_message: str,
    retryable: bool,
) -> dict[str, Any]:
    row = _require_claimed_command(
        session,
        credential=credential,
        command_id=command_id,
        claim_token=claim_token,
    )
    now = utcnow()
    row.error_code = error_code[:120] or "command_failed"
    row.error_message = error_message[:2000]
    if retryable and row.attempt_count < row.max_attempts and row.expires_at > now:
        row.status = "queued"
        # Small bounded delay prevents a failing local broker from hot-looping.
        row.available_at = min(now + timedelta(seconds=min(30, 2 ** row.attempt_count)), row.expires_at)
        row.completed_at = None
    else:
        row.status = "failed"
        row.completed_at = now
    _clear_claim(row)
    session.add(row)
    if row.command_type == "rotation_inventory":
        from .realtime_wakeup import queue_release_admin_wakeup
        queue_release_admin_wakeup(session)
    return {"failed": True, "status": row.status}
