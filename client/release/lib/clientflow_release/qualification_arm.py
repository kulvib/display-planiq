"""Root-controller arming of an already authorized release exercise.

No new local fault mechanism or credential. The existing sealed health guard
persists the same receipt as the attended path. The stable unprivileged
updater remains unchanged. A lost POST response never deletes the receipt.
"""
from __future__ import annotations

import os
from pathlib import Path
import runpy

from . import install_coordinator
from .filesystem import load_secure_json
from .transaction import (
    TransactionLock, TransactionError, load_state, _read_active_release_id,
    _validate_prepared_release_tree,
)


def require(condition, reason):
    if not condition:
        raise TransactionError(reason)


def maybe_arm(controller, access_token):
    discover = getattr(controller.transport, "pending_qualification_arm", None)
    if not callable(discover):
        return None  # older transport contract
    offer = discover(access_token)
    if offer is None:
        return None
    layout = controller.layout
    require(layout.root != Path("/") or os.geteuid() == 0,
            "Qualification receipt requires root")
    coordinator = controller._installation_lock_root()
    # Same lock order as the stable System preparation transaction. No
    # network operation under either local lock. No persistent coordinator
    # claim before backend admission; a later activation must claim its own
    # exact operation as in the ordinary update transaction.
    with TransactionLock(layout), install_coordinator._locked(coordinator):
        if install_coordinator._load(coordinator) is not None:
            return None
        state = load_state(layout)
        active = _read_active_release_id(layout)
        require(isinstance(active, str) and state.get("active_release_id") == active
            and all(state.get(key) is None for key in
                    ("activation_intent", "retention_intent", "staged_release_id")),
            "Qualification source is not an idle installed release")
        source_root = layout.releases / active
        manifest = load_secure_json(source_root / "release-manifest.json", forbidden_mode_bits=0o022)
        require(manifest.get("release_id") == active, "Qualification source manifest differs")
        _validate_prepared_release_tree(source_root, manifest)
        # Builder packages this existing guard into the sealed release.
        # Execute it in a non-main namespace; its CLI is not invoked.
        guard = runpy.run_path(str(source_root / "client-runtime/libexec/qualification-health-guard.py"))
        document = guard["validate_receipt"](offer)
        require(document["client_id"] == controller.config.client_id
            and document["source_release_id"] == active
            and state["installed"].get(active, {}).get("bundle_sha256") == document["source_bundle_sha256"]
            and type(state.get("highest_release_sequence")) is int
            and state["highest_release_sequence"] == int(active.rsplit("-seq-", 1)[1]),
            "Exact qualification source, client or high-water differs")
        digest = guard["persist_receipt"](layout.root, document)
    result = controller.transport.arm_qualification(access_token, document["deployment_id"], digest)
    require(result == {"deployment_id": document["deployment_id"], "armed": True},
            "Qualification arm acknowledgement differs")
    return {"status": "qualification_armed", "deployment_id": document["deployment_id"],
            "release_id": document["target_release_id"]}
