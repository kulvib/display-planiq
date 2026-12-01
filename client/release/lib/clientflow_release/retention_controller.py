"""Root-only, restartable orchestration of the authenticated retention API.

One durable operation ID, one retirement plan, one coordinator binding.
No access token is persisted. Re-read central status on recovery; never
infer closure from a timeout, revoked credential, or missing directory.
The caller holds the existing privileged ControllerLock across run_once.
"""
from __future__ import annotations

from copy import deepcopy
import json
import os
from pathlib import Path
import time

from . import install_coordinator, transaction as txn
from .filesystem import atomic_write_json, fsync_directory, load_secure_json
from .local_retention import (
    require, validate_plan, _digest, _trusted, _exclusive_existing, _state,
    _idle_preflight, _inventory, _reserved_evidence_locked, _assert_runtime_source_unpinned,
    run_retention_preflight, retire_local_release,
)
from .updater_transport import UpdaterHTTPError

AUTO_FLAG = "CLIENTFLOW_LOCAL_RETENTION_AUTO_START"
RETRY_INTERVAL_SECONDS = 3600
JOURNAL_LIMIT = 1024 * 1024
GRANT_MAX_AGE_SECONDS = 60
JOURNAL_KEYS = {"schema_version", "client_id", "credential_id", "context",
                "reservation", "report", "grant", "receipt", "closure"}


def journal_path(layout):
    return layout.state_root / "retention-operation.json"


def has_pending(layout):
    path = journal_path(layout)
    return path.exists() or path.is_symlink()


def _coord_root(layout):
    return layout.path("/var/lib/clientflow/install-coordinator")


def _binding(plan):
    return {"schema_version": 1, "owner": "update_clientflow", "operation_id": plan["operation_id"]}


def _save(layout, data):
    _trusted(layout.state_root, owner=os.geteuid(), directory=True, private=True)
    require(len(json.dumps(data).encode()) <= JOURNAL_LIMIT - 8192,
            "Retention operation journal exceeds bound")
    atomic_write_json(journal_path(layout), data, mode=0o600)


def _load(layout, config):
    _trusted(layout.state_root, owner=os.geteuid(), directory=True, private=True)
    _trusted(journal_path(layout), owner=os.geteuid(), private=True)
    data = load_secure_json(journal_path(layout), max_bytes=JOURNAL_LIMIT)
    require(set(data) == JOURNAL_KEYS and data["schema_version"] == 1
            and data["client_id"] == config.client_id
            and isinstance(data["credential_id"], str) and bool(data["credential_id"])
            and isinstance(data["context"], dict)
            and set(data["context"]) == {"inventory", "plan", "archive", "journal_sha256", "execution_enabled"}
            and data["context"]["execution_enabled"] is True,
            "Retention operation journal identity differs; operator recovery required")
    validate_plan(data["context"]["plan"])
    previous = True
    abandoned = isinstance(data["closure"], dict) and "actor_user_id" in data["closure"]
    if abandoned:
        require(isinstance(data["reservation"], dict) and data["grant"] is None
                and data["receipt"] is None, "Incomplete abandonment journal")
    for name in ("reservation", "report", "grant", "receipt", "closure"):
        if name == "closure" and abandoned:
            continue
        value = data[name]
        require(value is None or (previous and isinstance(value, dict)),
                "Incomplete retention operation journal")
        previous = value is not None
    return data


def _reservation(data, response):
    context = data["context"]
    plan = context["plan"]
    require(isinstance(response, dict) and response.get("state") in {
        "reserved", "execution_fenced", "reconciled", "abandoned"}
        and response.get("deletion_authorized") is False
        and isinstance(response.get("reservation"), dict), "Invalid central reservation")
    doc = response["reservation"]
    expected_after = deepcopy(context["inventory"])
    expected_after["records"] = [row for row in expected_after["records"]
                                 if row["target_release_id"] != plan["release_id"]]
    require(response.get("reservation_sha256") == _digest(doc)
            and doc.get("operation_id") == plan["operation_id"]
            and doc.get("client_id") == data["client_id"]
            and doc.get("credential_id") == data["credential_id"]
            and doc.get("before") == context["inventory"]
            and doc.get("before_sha256") == _digest(context["inventory"])
            and doc.get("expected_after") == expected_after
            and doc.get("after_sha256") == _digest(expected_after)
            and doc.get("retire_release_ids") == [plan["release_id"]]
            and doc.get("archive_reference_sha256") == context["archive"]["reference_sha256"]
            and doc.get("runtime_reference_sha256") == context["archive"]["runtime_reference"]["reference_sha256"]
            and doc.get("deletion_authorized") is False,
            "Central retention reservation differs from durable local plan")
    result = {"reservation": doc, "reservation_sha256": response["reservation_sha256"],
              "state": "reserved", "deletion_authorized": False}
    require(data["reservation"] is None or result == data["reservation"],
            "Central reservation changed")
    return result


def _grant(data, response):
    plan = data["context"]["plan"]
    reservation = data["reservation"]
    report = data["report"]
    require(isinstance(response, dict) and response.get("mode") == "local_retention_execution_grant"
            and response.get("client_id") == data["client_id"]
            and response.get("credential_id") == data["credential_id"]
            and response.get("operation_id") == plan["operation_id"]
            and response.get("reservation_sha256") == reservation["reservation_sha256"]
            and response.get("deletion_authorized") is True
            and response.get("live_archive_availability_verified") is True,
            "Retention grant identity differs")
    fence = response.get("fence")
    require(isinstance(fence, dict) and fence.get("operation_id") == plan["operation_id"]
            and fence.get("reservation_sha256") == reservation["reservation_sha256"]
            and fence.get("deletion_authorized") is False
            and isinstance(fence.get("integrity"), dict)
            and fence.get("integrity_sha256") == _digest(fence["integrity"]),
            "Retention execution fence differs")
    proof = fence["integrity"]
    require(proof.get("schema_version") == 2 and proof.get("operation_id") == plan["operation_id"]
            and proof.get("registry_sha256") == reservation["reservation"]["registry_sha256"]
            and proof.get("archive_reference_sha256") == report["archive_reference_sha256"]
            and proof.get("runtime_reference_sha256") == report["runtime_reference_sha256"]
            and proof.get("local") == {row["release_id"]: row for row in report["verified"]},
            "Retention fence does not bind exact local proof")
    require(data["grant"] is None or response == data["grant"], "Retention grant changed")
    return response


def _closure(data, closure):
    doc = data["reservation"]["reservation"]
    require(isinstance(closure, dict) and set(closure) == {
        "operation_id", "reservation_sha256", "after_sha256", "local_receipt_sha256"}
        and closure["operation_id"] == doc["operation_id"]
        and closure["reservation_sha256"] == data["reservation"]["reservation_sha256"]
        and closure["after_sha256"] == doc["after_sha256"]
        and data["receipt"] is not None and closure["local_receipt_sha256"] == _digest(data["receipt"]),
        "Retention terminal acknowledgement differs")
    return closure


def _claim(layout, data):
    plan = data["context"]["plan"]
    root = _coord_root(layout)
    with _exclusive_existing(layout) as owner, install_coordinator._locked(root):
        current = install_coordinator._load(root)
        if current == _binding(plan):
            return
        require(current is None and data["reservation"] is None,
                "Retention coordination binding missing or occupied")
        from .local_retention import _quiescent_state
        state = _quiescent_state(layout, owner=owner)
        require(_digest(state) == data["context"]["journal_sha256"]
                and _inventory(state, layout, owner=owner) == data["context"]["inventory"],
                "Local release state changed before retention claim")
        install_coordinator._save(root, _binding(plan))


def _abandonment(data, closure):
    doc = data["reservation"]["reservation"]
    require(isinstance(closure, dict) and set(closure) == {
        "operation_id", "reservation_sha256", "before_sha256", "actor_user_id"}
        and closure["operation_id"] == doc["operation_id"]
        and closure["reservation_sha256"] == data["reservation"]["reservation_sha256"]
        and closure["before_sha256"] == doc["before_sha256"]
        and type(closure["actor_user_id"]) is int and closure["actor_user_id"] > 0
        and data["grant"] is None and data["receipt"] is None,
        "Retention abandonment differs")
    return closure


def _accept_abandonment(layout, data, status, checkpoint):
    require(status.get("state") == "abandoned" and status.get("fence") is None,
            "Unfenced abandonment required")
    closure = _abandonment(data, status.get("closure"))
    plan = data["context"]["plan"]
    with _exclusive_existing(layout) as owner:
        state = _state(layout, plan, owner=owner)
        require(_digest(state) == data["context"]["journal_sha256"]
                and _inventory(state, layout, owner=owner) == data["context"]["inventory"],
                "Local state differs from abandoned reservation")
        data["closure"] = closure
        _save(layout, data)
    checkpoint("abandonment_durable")
    return _finish(layout, data, abandoned=True)


def _finish(layout, data, *, abandoned=False):
    plan = data["context"]["plan"]
    root = _coord_root(layout)
    # Terminal acknowledgement is durable BEFORE claim release. A crash
    # after releasing it must not claim it again or unlock a different owner.
    with install_coordinator._locked(root):
        current = install_coordinator._load(root)
        if current == _binding(plan):
            install_coordinator._save(root, None)
    journal_path(layout).unlink()
    fsync_directory(layout.state_root)
    return {"status": "retention_abandoned" if abandoned else "retention_completed", "operation_id": plan["operation_id"],
            "release_id": plan["release_id"], "central_reconciled": not abandoned,
            **({"central_abandoned": True} if abandoned else {})}


def _retirement_state(layout, plan):
    with _exclusive_existing(layout) as owner:
        state = _state(layout, plan, owner=owner)
        intent = state.get("retention_intent")
        receipt = {"schema_version": 1, "plan": plan, "status": "retired"}
        if intent is None and state.get("retention_last_completed") == receipt:
            return "completed"
        if intent is None:
            require(plan["release_id"] in state["installed"], "Retention candidate missing")
            return "before_rename"
        require(isinstance(intent, dict) and intent.get("plan") == plan,
                "Unrelated local retention intent")
        source = layout.releases / plan["release_id"]
        quarantine = layout.releases / (".retire-" + plan["operation_id"])
        if intent.get("phase") == "prepared" and source.is_dir() and not quarantine.exists():
            return "before_rename"
        require(intent.get("phase") in {"prepared", "detached"} and not source.exists()
                and not source.is_symlink(), "Invalid retention recovery location")
        return "after_rename"


def _proof(layout, data):
    plan = data["context"]["plan"]
    with _exclusive_existing(layout) as owner:
        state = _state(layout, plan, owner=owner)
        return _reserved_evidence_locked(plan, data["context"]["archive"], data["reservation"],
                                         layout=layout, owner=owner, state=state)


def _resume(transport, config, layout, data, checkpoint):
    plan = data["context"]["plan"]
    if data["closure"] is not None:
        if "actor_user_id" in data["closure"]:
            _abandonment(data, data["closure"])
            return _finish(layout, data, abandoned=True)
        _closure(data, data["closure"])
        return _finish(layout, data)
    _claim(layout, data)
    checkpoint("claim_durable")
    if data["reservation"] is None:
        token = transport.issue_access_token()
        recovery = {"recover_only": True} if data["credential_id"] != config.credential_id else {}
        response = transport.reserve_local_retention(token, operation_id=plan["operation_id"],
            inventory=data["context"]["inventory"], expected_inventory_sha256=_digest(data["context"]["inventory"]), **recovery)
        checkpoint("reservation_response")
        require(response.get("state") in {"reserved", "abandoned"},
                "Unexpected central operation state before local report")
        data["reservation"] = _reservation(data, response)
        _save(layout, data)
        checkpoint("reservation_durable")
    reservation = data["reservation"]
    args = {"operation_id": plan["operation_id"], "reservation_sha256": reservation["reservation_sha256"]}
    token = transport.issue_access_token()
    status = transport.local_retention_status(token, **args)
    _reservation(data, status)
    if status["state"] == "abandoned":
        return _accept_abandonment(layout, data, status, checkpoint)
    require(status["state"] in {"reserved", "execution_fenced", "reconciled"},
            "Retention operation abandoned; operator recovery required")
    phase = _retirement_state(layout, plan)
    if phase == "before_rename":
        require(status["state"] in {"reserved", "execution_fenced"} and data["receipt"] is None,
                "Central and local retention state differ")
        report = _proof(layout, data)
        require(data["report"] is None or data["report"] == report, "Local retention proof changed")
        data["report"] = report
        _save(layout, data)
        checkpoint("report_durable")
        # A pre-rename retry always gets a fresh live-archive grant. Lost
        # execute responses replay the exact report and committed fence.
        token = transport.issue_access_token()
        recovery = {"reservation_credential_id": data["credential_id"]} if data["credential_id"] != config.credential_id else {}
        grant = transport.authorize_local_retention(token, **args, local_report=report, **recovery)
        received = time.monotonic()
        checkpoint("grant_response")
        data["grant"] = _grant(data, grant)
        _save(layout, data)
        checkpoint("grant_durable")

        def before_rename(state, owner):
            observed = _reserved_evidence_locked(plan, data["context"]["archive"], reservation,
                                                 layout=layout, owner=owner, state=state)
            return observed == report and 0 <= time.monotonic()-received <= GRANT_MAX_AGE_SECONDS
    else:
        require(data["grant"] is not None and data["report"] is not None
                and status["state"] in {"execution_fenced", "reconciled"}
                and status.get("fence") == _grant(data, data["grant"])["fence"],
                "Exact central fence required for retention recovery")
        require(status["state"] != "reconciled" or phase == "completed",
                "Central closure precedes local completion")

        def before_rename(_state, _owner):
            return False  # recovery may finish the existing quarantine only

    receipt = retire_local_release(plan, layout=layout,
        verify_authority=lambda observed: observed == plan and _grant(data, data["grant"]) == data["grant"],
        before_rename=before_rename, checkpoint=checkpoint)
    require(data["receipt"] is None or receipt == data["receipt"], "Local receipt changed")
    data["receipt"] = receipt
    _save(layout, data)
    checkpoint("local_receipt_durable")
    with _exclusive_existing(layout) as owner:
        state = _state(layout, plan, owner=owner)
        inventory = _inventory(state, layout, owner=owner)
        require(inventory == reservation["reservation"]["expected_after"]
                and state.get("retention_last_completed") == receipt,
                "Terminal local retention inventory differs")
    token = transport.issue_access_token()
    terminal = transport.reconcile_local_retention(token, **args, inventory=inventory, local_receipt=receipt)
    checkpoint("closure_response")
    require(terminal.get("state") == "reconciled" and terminal.get("deletion_authorized") is False,
            "Invalid retention terminal response")
    data["closure"] = _closure(data, terminal.get("closure"))
    _save(layout, data)
    checkpoint("closure_durable")
    return _finish(layout, data)


def run_once(transport, config, *, layout=txn.Layout(), start=False, checkpoint=lambda _: None):
    """Caller owns ControllerLock; resume regardless of the new-start flag."""
    require(layout.root != Path("/") or os.geteuid() == 0, "Retention requires root")
    if has_pending(layout):
        return _resume(transport, config, layout, _load(layout, config), checkpoint)
    if not start:
        return None
    result = run_retention_preflight(transport, client_id=config.client_id,
        credential_id=config.credential_id, layout=layout, _include_context=True)
    context = result["operation_context"]
    if context["execution_enabled"] is not True:
        return {"status": "retention_disabled"}
    data = {"schema_version": 1, "client_id": config.client_id, "credential_id": config.credential_id,
            "context": context, "reservation": None, "report": None, "grant": None,
            "receipt": None, "closure": None}
    with _idle_preflight(layout) as (owner, state):
        require(_digest(state) == context["journal_sha256"]
                and _inventory(state, layout, owner=owner) == context["inventory"]
                and not has_pending(layout), "Local release state changed before durable retention start")
        # Runtime state is separate from the release journal and inventory.
        # Recheck under the same lock before creating any durable reservation intent.
        _assert_runtime_source_unpinned(layout, context["plan"]["release_id"])
        _save(layout, data)
        checkpoint("operation_durable")
        # _idle_preflight already owns the short coordinator flock.
        install_coordinator._save(_coord_root(layout), _binding(context["plan"]))
    return _resume(transport, config, layout, data, checkpoint)


def maybe_start(transport, config, *, layout):
    """Optional bounded idle admission; never poll remote archives on idle."""
    if os.environ.get(AUTO_FLAG, "false").strip().lower() != "true":
        return None
    if not layout.state_file.is_file() or has_pending(layout):
        return None
    if install_coordinator.snapshot(root=_coord_root(layout)) is not None:
        return None
    state = txn.load_state(layout)
    if len(state.get("installed", {})) <= 2:
        return None
    stamp = layout.state_root / "retention-attempt.json"
    now = int(time.time())
    if stamp.exists() or stamp.is_symlink():
        _trusted(stamp, owner=os.geteuid(), private=True)
        previous = load_secure_json(stamp, max_bytes=4096).get("attempted_at")
        require(type(previous) is int and previous > 0, "Invalid retention retry marker")
        if now-previous < RETRY_INTERVAL_SECONDS:
            return None
    atomic_write_json(stamp, {"attempted_at": now}, mode=0o600)
    try:
        return run_once(transport, config, layout=layout, start=True)
    except UpdaterHTTPError as exc:
        # Only a pre-journal rejection is advisory. An ambiguous central
        # reservation or grant must keep its durable operation visible.
        if not has_pending(layout) and exc.status == 409:
            return None
        raise
