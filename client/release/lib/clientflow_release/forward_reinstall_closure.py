"""Retain the latest acknowledged selected rollback for exact forward reentry.

This is evidence, not an executable grant. Write only after authenticated
closure has completed and before deleting the original preparation journal.
The signed reinstall permit later binds the exact digest of this receipt.
One bounded root-private file per client, no unbounded receipt archive.
"""
import os

from clientflow_release_format.forward_reinstall_permit import require
from .filesystem import atomic_write_json, load_secure_json
from .local_retention import _digest, _trusted


def receipt_path(layout):
    return layout.state_root / "last-selected-rollback-closure.json"


def preserve_receipt(layout, *, operation, ack):
    doc = operation["request"]
    if doc.get("schema_version") != 2:
        return
    closure = ack["closure"]
    require(ack["closure_sha256"] == _digest(closure)
            and closure["operation_id"] == doc["operation_id"]
            and closure["request_sha256"] == operation["request_sha256"]
            and closure["local_claim_released"] is True
            and closure["closure_authorized"] is True,
            "Reinstall closure receipt differs")
    _trusted(layout.state_root, owner=os.geteuid(), directory=True, private=True)
    path = receipt_path(layout)
    if path.exists() or path.is_symlink():
        _trusted(path, owner=os.geteuid(), private=True)
    atomic_write_json(path, ack, mode=0o600)


def require_closed_receipt(layout, payload):
    try:
        _trusted(layout.state_root, owner=os.geteuid(), directory=True, private=True)
        path = receipt_path(layout)
        _trusted(path, owner=os.geteuid(), private=True)
        ack = load_secure_json(path, max_bytes=65536, forbidden_mode_bits=0o077)
        closure = ack["closure"]
        installation = closure["installation"]
        snap = installation["snapshot"]
        require(set(ack) == {"closure", "closure_sha256"}
                and ack["closure_sha256"] == _digest(closure) == payload["rollback_closure_sha256"]
                and closure["operation_id"] == payload["rollback_operation_id"]
                and closure["local_claim_released"] is True
                and closure["closure_authorized"] is True
                and snap["target_release_id"] == payload["from_release_id"]
                and snap["target_release_sequence"] == payload["from_sequence"]
                and installation["highest_release_sequence"] == payload["highest_release_sequence"]
                and installation["previous_release_id"] == payload["to_release_id"],
                "Reinstall acknowledged rollback receipt differs")
    except (OSError, KeyError, TypeError, ValueError, RuntimeError) as exc:
        from clientflow_release_format.rollback_permit import RollbackPermitError
        raise RollbackPermitError("Reinstall requires exact durable rollback closure receipt") from exc
    return ack
