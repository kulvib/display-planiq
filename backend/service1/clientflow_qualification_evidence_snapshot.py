"""Bounded in-process publication of the existing independent observer's output.

This is not a browser receipt, fresh authorization or persistent promotion grant.
Only the runtime observer publishes; the OIDC route can only read a safe projection.
"""
from copy import deepcopy
from datetime import datetime, timezone
import re
import threading
import time

from .clientflow_qualification_summary import aggregate_counts

MAX_AGE_SECONDS = 600
COMMIT = re.compile(r"[a-f0-9]{40}")
RELEASE = re.compile(r"clientflow-\d+\.\d+\.\d+-seq-[1-9]\d*")
HISTORY_STATES = (
    "complete_same_active_actor", "partial_verified_in_scope",
    "no_verified_receipt_in_scope", "bounded_incomplete", "unavailable",
)
KEY_STATES = ("configured", "missing", "invalid")
_lock = threading.Lock()
_snapshot = None
_refresh_requested = False


def require(ok, message):
    if not ok:
        raise ValueError(message)


def validate_browser_readiness(value, count):
    require(isinstance(value, dict) and set(value) == {"manual_key", "historical_orders"}
            and value["manual_key"] in KEY_STATES, "Invalid browser readiness")
    counts = value["historical_orders"]
    require(isinstance(counts, dict) and set(counts) == set(HISTORY_STATES)
            and all(type(n) is int and 0 <= n <= count for n in counts.values())
            and sum(counts.values()) == count, "Invalid historical receipt coverage")
    return value


def project(report, *, commit, now):
    require(isinstance(report, dict) and report.get("mode") == "automatic_machine_qualification_observation"
            and isinstance(commit, str) and COMMIT.fullmatch(commit)
            and report.get("runtime_commit") == commit
            and isinstance(report.get("source_commit"), str) and COMMIT.fullmatch(report["source_commit"])
            and isinstance(report.get("release_id"), str) and RELEASE.fullmatch(report["release_id"]),
            "Unexpected qualification identity")
    observed_at = datetime.fromisoformat(report["observed_at"])
    require(observed_at.tzinfo is not None and now.tzinfo is not None
            and 0 <= (now - observed_at).total_seconds() <= MAX_AGE_SECONDS,
            "Stale qualification observation")
    counts = aggregate_counts(report)
    require(report.get("qualification_counts") == counts, "Qualification counts differ")
    readiness = validate_browser_readiness(report["operator_browser_readiness"], counts["observed_clients"])
    # Do not export individual client IDs, actors, receipts, rollback details,
    # credentials, or raw observations. Preserve the recovery-scope contract.
    keys = ("runtime_commit", "source_commit", "release_id", "observed_at", "observed_client_count",
            "checks", "release_recovery", "qualification_scope", "blockers", "all_required_checks_passed",
            "kiosk_diagnostics", "calendar_diagnostics", "rd_diagnostics", "isolated_browser_read_receipts", "unattended_browser_candidate", "promotion_authorized", "deployment_authorized")
    result = {key: deepcopy(report[key]) for key in keys if key in report}
    result["qualification_counts"] = counts
    result["operator_browser_readiness"] = deepcopy(readiness)
    result["mode"] = "read_only_oidc_qualification_evidence"
    return result


def request_refresh():
    """Coalesce committed evidence notifications, not a proof or authority."""
    global _refresh_requested
    with _lock:
        _refresh_requested = True


def take_refresh_request():
    """Consume before starting an observer; concurrent notifications survive."""
    global _refresh_requested
    with _lock:
        requested = _refresh_requested
        _refresh_requested = False
        return requested


def clear():
    global _snapshot
    with _lock:
        _snapshot = None


def publish(report, *, commit):
    global _snapshot
    value = project(report, commit=commit, now=datetime.now(timezone.utc))
    with _lock:
        _snapshot = (time.monotonic(), value)


def read(commit):
    with _lock:
        if _snapshot is None:
            return None
        published, value = _snapshot
        if value["runtime_commit"] != commit or not 0 <= time.monotonic() - published <= MAX_AGE_SECONDS:
            return None
        observed = datetime.fromisoformat(value["observed_at"])
        if not 0 <= (datetime.now(timezone.utc) - observed).total_seconds() <= MAX_AGE_SECONDS:
            return None
        return deepcopy(value)
