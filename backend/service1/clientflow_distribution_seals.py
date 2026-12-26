"""Source preparation receipts required by the target's post-reboot verifier.

A matching producer is a necessary condition only. Never create a receipt for
an installed runtime or infer the value of its digest from the runtime itself.
"""

from functools import lru_cache
import hashlib
import json
from pathlib import Path

from .clientflow_managed_release_registry import require
from .clientflow_rotation_planning import fingerprint

TARGET = "clientflow-1.4.23-seq-1273"
REVIEW = Path(__file__).with_name("clientflow_distribution_1273.json")
REVIEW_SHA256 = "5335663bd8dca5b83073b71aff3baa441feb5aa89777689f6cdb035d2984a9d8"
MISSING = "source_does_not_record_required_runtime_seal"


@lru_cache(maxsize=1)
def _review():
    require(
        REVIEW.is_file() and not REVIEW.is_symlink() and REVIEW.stat().st_size <= 64 * 1024,
        "Missing preparation review",
    )
    raw = REVIEW.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == REVIEW_SHA256, "Preparation review changed")
    return json.loads(raw)


def checked_record(snapshot):
    entry = _review()["records"].get(snapshot["target_release_id"])
    require(
        entry is not None
        and entry["snapshot_sha256"] == fingerprint(snapshot)
        and type(entry["writes_preparation_seal"]) is bool,
        "Unreviewed preparation identity",
    )
    return dict(entry)


def review_matrix(plan):
    data = _review()
    require(
        plan.target_id == TARGET == data["target"]
        and plan.revision == data["revision"]
        and plan.registry_sha256 == data["registry_sha256"]
        and plan.security_sha256 == data["security_sha256"]
        and set(data["records"]) == {*plan.sources, plan.target_id},
        "Preparation review scope changed",
    )
    checked_record(plan.target)
    return {
        rid: None if checked_record(src)["writes_preparation_seal"] else MISSING
        for rid, src in plan.sources.items()
    }


def require_supported_preparation(policy):
    """Additional denial on new managed orders only. Do not obstruct in-flight recovery."""
    if policy.target["target_release_id"] == TARGET:
        checked_record(policy.target)
        require(checked_record(policy.source)["writes_preparation_seal"] is True, MISSING)
