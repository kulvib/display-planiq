"""Read-only fresh installation boundary. Never resolve a closed order as an enrollment."""

from uuid import UUID

from sqlmodel import select

from .client_domain_models import ClientDomainCredential
from .clientflow_distribution import GATES, NO_GRANT, matrix
from .clientflow_distribution_fleet import utc
from .clientflow_managed_release_registry import require
from .clientflow_rotation_planning import fingerprint
from .clientflow_update_models import ClientFlowDeployment, ClientFlowUpdateCredential
from .enrollment_models import ClientEnrollmentReceipt, ClientSystemEncryptionKey
from .livestream_v2_models import LivestreamV2Credential
from .models import AuditLog, Client, EnrollmentToken
from .native_rdp_admission import matches_completed_enrollment
from .remote_desktop_v2_models import RemoteDesktopCredential
from .terminal_v2_models import TerminalCredential

DOMAINS = ("status", "display", "livestream", "remote_desktop", "terminal", "system")
BINDING = (
    "release_id",
    "version",
    "release_sequence",
    "bundle_sha256",
    "bundle_size",
    "approval_reference",
    "candidate_sha256",
    "source_commit",
)


def _one(session, statement):
    rows = session.exec(statement.limit(2)).all()
    require(len(rows) == 1, "Missing or ambiguous installation evidence")
    return rows[0]


def _epoch(session, client_id, target, *, now):
    """Use only the original enrollment and client approval, before any subsequent order."""
    require(type(client_id) is int and client_id > 0, "Invalid client")
    client = session.get(Client, client_id)
    require(
        client is not None
        and client.deleted_at is None
        and client.status == "approved"
        and client.enrollment_token_id is not None,
        "No approved enrollment",
    )
    require(
        session.exec(
            select(ClientFlowDeployment.id).where(ClientFlowDeployment.client_id == client_id).limit(1)
        ).first()
        is None,
        "An order supersedes the initial enrollment review",
    )
    token = session.get(EnrollmentToken, client.enrollment_token_id)
    receipt = _one(
        session, select(ClientEnrollmentReceipt).where(ClientEnrollmentReceipt.client_id == client_id)
    )
    require(
        matches_completed_enrollment(token, receipt, client=client, artifact=target)
        and str(UUID(receipt.install_id)) == receipt.install_id
        and utc(token.created_at) <= utc(token.used_at) == utc(receipt.created_at) <= utc(token.expires_at)
        and utc(receipt.created_at) <= utc(receipt.completed_at) <= utc(receipt.expires_at),
        "Wrong release, token or receipt",
    )

    def event(action):
        row = _one(
            session,
            select(AuditLog).where(
                AuditLog.entity_type == "client", AuditLog.entity_id == client_id, AuditLog.action == action
            ),
        )
        require(row.status == "success" and type(row.details) is dict, "Unverified enrollment event")
        return row

    claim, approval = event("client_enrolled"), event("client_approved")
    details = claim.details
    require(
        utc(receipt.created_at)
        <= utc(claim.created_at)
        <= utc(receipt.completed_at)
        <= utc(approval.created_at)
        <= utc(now)
        and claim.target_organization_id == token.organization_id
        and approval.target_organization_id == client.organization_id
        and approval.details["organization_id_before"] == token.organization_id
        and approval.details["organization_id_after"] == client.organization_id
        and approval.details["status_before"] == "pending"
        and approval.details["status_after"] == "approved"
        and approval.actor_user_id is not None
        and details["install_id"] == receipt.install_id
        and type(details["enrollment_token_id"]) is int
        and details["enrollment_token_id"] == token.id
        and details["credential_domains"] == list(DOMAINS),
        "Enrollment audit differs",
    )
    for field in BINDING:
        key = "fresh_install_" + field
        require(
            type(details[key]) is type(getattr(token, key)) and details[key] == getattr(token, key),
            "Release binding changed",
        )

    def active(model):
        return select(model).where(model.client_id == client_id, model.revoked_at.is_(None))

    update = _one(session, active(ClientFlowUpdateCredential))
    system = _one(session, active(ClientSystemEncryptionKey))
    require(
        update.key_id == details["update_auth_key_id"]
        and update.rotated_from_credential_id is None
        and utc(receipt.created_at) <= utc(update.created_at) <= utc(receipt.completed_at)
        and system.created_at == receipt.created_at,
        "Enrollment key changed",
    )
    shared = session.exec(active(ClientDomainCredential).limit(4)).all()
    require(len(shared) == 3, "Incomplete shared credentials")
    credentials = {row.domain: row for row in shared}
    require(set(credentials) == {"status", "display", "system"}, "Shared domains changed")
    credentials.update(
        livestream=_one(session, active(LivestreamV2Credential)),
        terminal=_one(session, active(TerminalCredential)),
        remote_desktop=_one(session, active(RemoteDesktopCredential)),
    )
    require(
        len({row.id for row in credentials.values()}) == len(DOMAINS)
        and all(row.created_at == receipt.created_at for row in credentials.values()),
        "Credentials do not belong to one installation",
    )
    return fingerprint(
        dict(
            client=client_id,
            organization=client.organization_id,
            install=receipt.install_id,
            target=target,
            completed=utc(receipt.completed_at).isoformat(),
            approved=utc(approval.created_at).isoformat(),
            system=system.id,
            update=update.id,
            credentials={name: row.id for name, row in credentials.items()},
        )
    )


def review(session, client_id, *, now):
    plan = matrix()
    epoch = _epoch(session, client_id, plan.target, now=now)
    # This is the start of a new observation, never a PASS, even for an
    # identical runtime and release. No parameter accepts a previous report.
    return dict(
        mode="fresh_enrollment_boundary",
        release_id=plan.target_id,
        epoch_sha256=epoch,
        observed_at=utc(now).isoformat(),
        required_checks=len(GATES),
        inherited_checks=0,
        qualification_complete=False,
        production_authorized=False,
        **NO_GRANT,
    )
