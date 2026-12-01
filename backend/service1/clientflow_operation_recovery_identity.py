"""Shared identity lineage guard for operation-scoped credential recovery.

No token issuance, signing or operation authorization. The caller must hold
the client lock and establish its own immutable operation and actor binding.
A recovery for one operation must not replace the identity of another.
"""
from sqlmodel import select

from .clientflow_update_models import ClientFlowUpdateCredential


def require_revoked_predecessor(session, *, client_id, original_id, bound_successor, require):
    original=session.get(ClientFlowUpdateCredential,original_id)
    require(original is not None and original.client_id==client_id and original.revoked_at is not None,
            "Original credential must remain revoked")
    credentials=session.exec(select(ClientFlowUpdateCredential.id).where(
        ClientFlowUpdateCredential.client_id==client_id,
        ClientFlowUpdateCredential.revoked_at.is_(None)).limit(1)).all()
    require(not credentials,"Active credential must not be replaced by operation recovery")
    latest=session.exec(select(ClientFlowUpdateCredential).where(
        ClientFlowUpdateCredential.client_id==client_id).order_by(
        ClientFlowUpdateCredential.created_at.desc(),ClientFlowUpdateCredential.id.desc()).limit(1)).first()
    require(latest is not None and latest.revoked_at is not None
            and (latest.id==original_id or bound_successor(latest.id)),
            "Latest revoked identity is not bound to this recovery operation")
    return latest
