#!/usr/bin/env python3
"""Source-reviewed single-node startup rotation coordinator.

The checked-in review selects the exact closed successor. No environment
switch enables it. A fresh, independently restored backup review is a separate
source-pinned prerequisite before production mutation.
Root owns mount/journal; PostgreSQL authority stays with display_app via peer
auth on the existing local Unix socket. No PostgreSQL TCP or credentials.
"""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import grp
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import select
import stat
import subprocess
import sys
import tempfile
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "backend"))

from service1.clientflow_managed_release_registry import (  # noqa: E402
    load_registry, release_record, validate_successor_registry,
)
from service1.clientflow_rotation_journal import (  # noqa: E402
    JournalDenied, MAX_JOURNAL, _read_record, completion_present, intent_document, present,
    read_exact, receipt_name, terminal_receipt,
)
from service1.clientflow_rotation_filesystem import _verify  # noqa: E402
from service1.clientflow_rotation_planning import fingerprint, plan_rotation, review_generalized_rotation  # noqa: E402
from service1.clientflow_rotation_retirement import (  # noqa: E402
    expected_post_rotation, retirement_completed, retire_completed,
)
from service1.clientflow_rotation_transaction import (  # noqa: E402
    DIR_FLAGS, RECEIPT_SCHEMA, PersistentRotation, checked_directory, verify_inherited_mount,
    verify_mount_lock,
)

MOUNT = Path("/var/data/clientflow-release-artifacts")
REVIEW = ROOT / "backend/service1/clientflow_1254_rotation_review.json"
REVIEW_SHA256 = "b9c3200d4307e4564264d41666b2963f53c975b05a746f288ec171b15bb15165"
# No future ordinary release has been reviewed yet. A source change must
# introduce both the exact review document and its SHA-256 pin. No env toggle.
GENERAL_REVIEW = ROOT / "backend/service1/clientflow_general_rotation_review.json"
GENERAL_REVIEW_SHA256 = "b55a3529a9397f79c7250780983a1e76f24eb4f8967c8fc52c9ada0801d095f5"
# Preserve the completed prior rotation and its original receipt. A later
# source-reviewed successor has a separate pin; no file/flag can enable it.
NEXT_REVIEW = ROOT / "backend/service1/clientflow_next_rotation_review.json"
NEXT_REVIEW_SHA256 = "5e179672eb6867bb81b36e5a8c092377532bed071a9a53e7897a16a18891a4a3"
# Restore-only source baseline for the exact forthcoming 1255 transition.
# The live registry remains unchanged. This pin cannot start a forward
# rotation; a separate source-reviewed general activation is required.
RESTORE_1255_REVIEW = ROOT / "backend/service1/clientflow_1255_restore_review.json"
RESTORE_1255_REVIEW_SHA256 = "b55a3529a9397f79c7250780983a1e76f24eb4f8967c8fc52c9ada0801d095f5"
# A distinct source change must pin the post-rotation review. No environment
# flag or previously successful rotation grants permission to retire bytes.
RETIREMENT_REVIEW = ROOT / "backend/service1/clientflow_general_retirement_review.json"
RETIREMENT_REVIEW_SHA256 = None
# The completed, independently observed artifact-only transaction. This is
# a source scope, NOT a stored approval or a reusable survey assertion.
AUTO_RETIREMENT_PLAN = "c9bec64661df14cc3ec43efba2e81b475f78e066b8036a1168c7107f7ac06622"
AUTO_RETIREMENT_OBSERVED_SOURCE = "fdd8908dfc94a0f0528ccad9862bdac1ae784496"
# The journal-aware baseline 8824def7f4ffd91a55295263fbe2b107a8894aa4
# was verified LIVE on Render at 2026-12-04T16:56:14Z, with the
# JOURNAL_AWARE_BASELINE receipt at 16:56:03Z. Keep immutable journal bindings.
AUTO_RETIREMENT_EXECUTION_ENABLED = True
OLD = "480bda3606b2670f8dab1e333de963fda917793da0ec0d6db9311f7d97c58fb6"
NEW = "81d07459041120d1364b7cdaf1536165ed13e93e19dd5e366f4c5ce6c9796602"
# Exact non-authorizing append-only registration observed by the live
# 69F-I32P proposal. The historical rotation receipt still binds NEW.
ORDINARY_1255_REGISTRATION = "8a6430f5e4685e89476605ee5da3aeb6872d9c1d7587aeaa96c7a12da4f84c52"
DB_URL = "postgresql:///display?host=/run/display-postgres"
MAX_MESSAGE = 512 * 1024
TIMEOUT = 45


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def _survey_map(value):
    require(isinstance(value, dict) and 0 < len(value) <= 1000
            and all(isinstance(cid, str) and re.fullmatch(r"[1-9][0-9]{0,9}", cid)
                    for cid in value), "Invalid reviewed fleet inventory")
    return {int(cid): item for cid, item in value.items()}


def reviewed_generalized_transition(data):
    """Compile the exact future ordinary rotation without fixed sequences.

    Source review is necessary but never substitutes for the live database,
    authenticated fresh client inventory, artifact bytes or mount lock.
    """
    fields = {
        "schema_version", "activation_enabled", "old_registry", "new_registry",
        "expected_control", "expected_installations", "expected_high_water",
        "archive_evidence", "security_policy", "production_preflight",
    }
    require(isinstance(data, dict) and set(data) in (
        fields | {"activation_backup_review"}, fields | {"rotation_safety_mode"})
        and type(data["schema_version"]) is int and data["schema_version"] == 2
        and type(data["activation_enabled"]) is bool, "Invalid generalized startup review")
    artifact_only = "rotation_safety_mode" in data
    if artifact_only:
        require(data["rotation_safety_mode"] == "artifact_transaction_v1",
                "Unknown release artifact safety contract")
    current, proposed = data["old_registry"], data["new_registry"]
    validate_successor_registry(current, proposed)
    require(current["active"]["enabled"] is False, "Reviewed source must be closed")
    stable = current["active"]["target_release_id"]
    stable_snapshot = release_record(current, stable)["snapshot"]
    control = data["expected_control"]
    require(control == {"stable_release_id": stable, "stable_bundle_sha256": stable_snapshot["bundle_sha256"],
        "revision": current["active"]["revision"] + 1,
        "cutover_enabled": False, "fleet_open": False, "fresh_install_open": False}
        and type(control["revision"]) is int
        and all(control[k] is False for k in ("cutover_enabled","fleet_open","fresh_install_open")),
        "Generalized closed control differs")
    installed = _survey_map(data["expected_installations"])
    high_water = _survey_map(data["expected_high_water"])
    require(set(installed) == set(high_water)
        and all(isinstance(rid, str) for rid in installed.values())
        and all(type(value) is int and 0 < value <= 2147483647 for value in high_water.values()),
        "Reviewed installation/high-water scope differs")
    archive = data["archive_evidence"]
    require(isinstance(archive, dict) and set(archive) == {"run_id","source_commit","verified","unclassified_tags"}
        and type(archive["run_id"]) is int and archive["run_id"] > 0
        and isinstance(archive["source_commit"], str) and re.fullmatch(r"[a-f0-9]{40}", archive["source_commit"])
        and isinstance(archive["verified"], list) and 1 <= len(archive["verified"]) <= 12
        and isinstance(archive["unclassified_tags"], list)
        and len(archive["unclassified_tags"]) <= 1000
        and all(isinstance(tag, str) and 0 < len(tag) <= 200 for tag in archive["unclassified_tags"]),
        "Invalid generalized archive review")
    observed = {}
    for item in archive["verified"]:
        require(isinstance(item, dict) and set(item) == {"snapshot","downloaded_bytes_verified","approval_run_id",
                "asset_id","github_release_id","tag"} and item["downloaded_bytes_verified"] is True,
                "Missing independent archive review")
        snap = item["snapshot"]
        rid = snap["target_release_id"]
        row = release_record(proposed, rid)
        tag = "clientflow-" + snap["target_version"] + "-" + str(snap["target_release_sequence"]) + "-approved-transport"
        require(rid not in observed and snap == row["snapshot"]
                and item["tag"] == row["approval"]["github_release_tag"] == tag
                and type(item["approval_run_id"]) is int
                and item["approval_run_id"] == row["approval"]["approval_run_id"]
                and all(type(item[k]) is int and item[k] > 0 for k in ("asset_id","github_release_id")),
                "Reviewed archive identity differs")
        observed[rid] = snap
    required_archive = (set(current["retained_release_ids"]) | set(proposed["retained_release_ids"])
                        | set(proposed.get("archived_qualification_ids", [])))
    require(required_archive <= set(observed), "Incomplete reviewed archive inventory")
    proof = data["production_preflight"]
    proof_keys = {"deployed_source","acceptance_id","machine_recovery",
                  "exact_active_store_verified","quiescent_authority_verified","client_inventory_verified"}
    require(isinstance(proof, dict) and set(proof) in (proof_keys, proof_keys | {"inventory_protocol"})
            and isinstance(proof["deployed_source"], str) and re.fullmatch(r"[a-f0-9]{40}", proof["deployed_source"])
            and isinstance(proof["acceptance_id"], str) and re.fullmatch(r"[a-f0-9-]{36}", proof["acceptance_id"])
            and all(proof[k] is True for k in ("exact_active_store_verified","quiescent_authority_verified","client_inventory_verified"))
            and isinstance(proof["machine_recovery"], dict)
            and proof["machine_recovery"].get("kind") in {"incoming_failed_update","outgoing_qualification_restore"}
            and type(proof["machine_recovery"].get("client_id")) is int
            and proof["machine_recovery"]["client_id"] in installed,
            "Generalized physical recovery review missing")
    security = data["security_policy"]
    require(isinstance(security, dict) and set(security) == {"schema_version","revision","minimum_safe_release_sequence","revoked_release_ids"}
            and type(security["schema_version"]) is int and security["schema_version"] == 1
            and type(security["revision"]) is int and security["revision"] > 0,
            "Reviewed security policy missing")
    plan = review_generalized_rotation(current, proposed, inventory_complete=True,
        installed_high_water=high_water, stable_release_id=stable, control_revision=control["revision"],
        installed=installed, verified_render={rid: observed[rid] for rid in current["retained_release_ids"]},
        verified_archive=observed, verified_staged={proposed["active"]["target_release_id"]: observed[proposed["active"]["target_release_id"]]},
        required_artifacts=[stable], security_policy=security, database_blockers=[],
        unclassified_archive_tags=archive["unclassified_tags"],
        qualification_recovery=proof["machine_recovery"])
    require(not plan["blockers"], "Reviewed generalized rotation has blockers")
    if "inventory_protocol" in proof:
        from service1.clientflow_rotation_legacy_inventory import CLIENT_ID, PROTOCOL, require_scope
        require(proof["inventory_protocol"] == PROTOCOL
                and set(installed) == {CLIENT_ID}
                and set(plan.get("qualified_retry_targets", {})) == {str(CLIENT_ID)},
                "Legacy inventory protocol requires exact reviewed retry")
        require_scope(current)
        require_scope(proposed)
        plan = {**plan, "inventory_protocol": PROTOCOL}
    if artifact_only:
        # Keep historical plans and receipts byte-identical. This new contract
        # applies only to a chained ordinary artifact transaction, never to an
        # historical rotation, migration, database restore or qualification retry.
        require("inventory_protocol" not in plan and not plan.get("qualified_retry_targets"),
                "Artifact-only rotation cannot use legacy qualification")
        plan = {**plan, "rotation_safety_mode": data["rotation_safety_mode"],
            "execution_gates_outstanding": [
                gate if gate != "independent_restore_verified" else
                "verified_predecessor_receipt_and_reversible_artifact_transaction"
                for gate in plan["execution_gates_outstanding"]]}
        require_artifact_only_predecessor(data, plan)
    if data["activation_enabled"]:
        require_rotation_safety(data, plan)
    return data, plan, observed, installed


def reviewed_transition():
    if GENERAL_REVIEW_SHA256 is not None:
        require(isinstance(GENERAL_REVIEW_SHA256, str) and re.fullmatch(r"[a-f0-9]{64}", GENERAL_REVIEW_SHA256)
                and not GENERAL_REVIEW.is_symlink() and GENERAL_REVIEW.is_file()
                and GENERAL_REVIEW.stat().st_size <= MAX_MESSAGE, "Invalid generalized review pin")
        raw = GENERAL_REVIEW.read_bytes()
        require(hashlib.sha256(raw).hexdigest() == GENERAL_REVIEW_SHA256, "Generalized startup review changed")
        document = json.loads(raw)
        require("rotation_safety_mode" not in document, "Historical review contract is immutable")
        return reviewed_generalized_transition(document)
    require(not GENERAL_REVIEW.exists() and not GENERAL_REVIEW.is_symlink(), "Unpinned generalized startup review")
    return reviewed_historical_transition()


def require_artifact_only_predecessor(data, plan):
    """Bind a new artifact-only plan to the original completed predecessor.
    
    This compiles source identities only; the actual predecessor receipt and
    store must still be verified under the mount fence at startup.
    """
    previous, prior_plan, _, _ = reviewed_transition()
    require(previous["schema_version"] == 2 and previous["activation_enabled"] is True
            and data["schema_version"] == 2 and data["old_registry"] == previous["new_registry"]
            and plan["current_registry_fingerprint"] == prior_plan["proposed_registry_fingerprint"]
            and plan["control_revision"] == prior_plan["control_revision"] + 1
            and plan["stable_release_id"] == prior_plan["incoming"]
            and "inventory_protocol" not in plan,
            "Next rotation must extend the exact completed generalized predecessor")
    return previous, prior_plan


def next_predecessor_review(data, plan):
    """Require the historical completed transaction for any pinned successor."""
    if NEXT_REVIEW_SHA256 is None:
        return None
    # Historical contracts and tests remain valid after adding a new pin.
    # Only the next edge (or its explicit safety mode) needs the chained proof.
    previous, prior_plan, _, _ = reviewed_transition()
    if (data.get("rotation_safety_mode") != "artifact_transaction_v1"
            and plan["current_registry_fingerprint"] != prior_plan["proposed_registry_fingerprint"]):
        return None
    return require_artifact_only_predecessor(data, plan)


def require_rotation_safety(data, plan):
    """New file-only release rotations do not depend on operator backups.

    Historical evidence remains immutable. No new schema or environment switch
    can authorize a different registry, skip the startup fence or modify DB
    records. The actual archive, store, receipt and DB locks are still required.
    """
    if "rotation_safety_mode" not in data:
        return require_activation_backup(data)
    require(data["rotation_safety_mode"] == plan.get("rotation_safety_mode") == "artifact_transaction_v1"
            and data["schema_version"] == 2 and "activation_backup_review" not in data
            and NEXT_REVIEW_SHA256 is not None and not plan["blockers"],
            "Artifact-only activation requires exact pinned successor")
    require_artifact_only_predecessor(data, plan)
    require(data == read_pinned_next_review(),
            "Artifact-only activation differs from exact pinned successor")
    return {"rotation_safety_mode": "artifact_transaction_v1"}


def read_pinned_next_review():
    if NEXT_REVIEW_SHA256 is None:
        require(not NEXT_REVIEW.exists() and not NEXT_REVIEW.is_symlink(),
                "Unpinned next rotation review")
        return None
    require(isinstance(NEXT_REVIEW_SHA256, str) and re.fullmatch(r"[a-f0-9]{64}", NEXT_REVIEW_SHA256)
            and not NEXT_REVIEW.is_symlink() and NEXT_REVIEW.is_file()
            and NEXT_REVIEW.stat().st_size <= MAX_MESSAGE, "Invalid next rotation review pin")
    raw = NEXT_REVIEW.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == NEXT_REVIEW_SHA256, "Next rotation review changed")
    return json.loads(raw)


def reviewed_next_transition():
    data = read_pinned_next_review()
    if data is None:
        return None
    result = reviewed_generalized_transition(data)
    require_artifact_only_predecessor(data, result[1])
    return result


def verify_next_predecessor(fd, data, plan):
    predecessor = next_predecessor_review(data, plan)
    if predecessor is None:
        return None
    previous, prior_plan = predecessor
    require(completion_present(fd, prior_plan), "Next rotation requires completed predecessor")
    verify_completion_receipt(fd, prior_plan, previous["expected_control"],
                              prior_plan["proposed_registry_fingerprint"])
    return predecessor


def require_next_worker_scope(data, plan, binding, *, restoring):
    if next_predecessor_review(data, plan) is not None:
        require(binding != plan["current_registry_fingerprint"] or restoring is True,
                "Next rotation predecessor is restore-only")


def runtime_reviewed_transition():
    """Choose the deployed review without granting forward authority.

    Historical CI/source reviews retain their existing contract. The exact
    preregistered 1255 source has a source-pinned restore-only review, allowing
    rollback to this image with an existing valid new rotation intent.
    """
    binding = fingerprint(load_registry())
    next_review = reviewed_next_transition()
    if next_review is not None:
        data, plan, _, _ = next_review
        require(binding in (plan["current_registry_fingerprint"],
                            plan["proposed_registry_fingerprint"],
                            enabled_successor_fingerprint(data)), "Unreviewed next runtime registry")
        return next_review
    if GENERAL_REVIEW_SHA256 is None and binding == ORDINARY_1255_REGISTRATION:
        require(not GENERAL_REVIEW.exists() and not GENERAL_REVIEW.is_symlink(),
                "Unpinned generalized startup review")
        require(not RESTORE_1255_REVIEW.is_symlink() and RESTORE_1255_REVIEW.is_file()
                and RESTORE_1255_REVIEW.stat().st_size <= MAX_MESSAGE,
                "Missing 1255 restore review")
        raw = RESTORE_1255_REVIEW.read_bytes()
        require(hashlib.sha256(raw).hexdigest() == RESTORE_1255_REVIEW_SHA256,
                "1255 restore review changed")
        data, plan, archive, installed = reviewed_generalized_transition(json.loads(raw))
        require(data["activation_enabled"] is True
                and plan["current_registry_fingerprint"] == binding
                and plan["inventory_protocol"] == "legacy_update_v1"
                and plan["proposed_registry_fingerprint"] ==
                    "2aaca7d090904edb63f79545094d73cb3201334aa2aa4b7012f4e72c8ce6a341",
                "1255 restore review scope differs")
        return data, plan, archive, installed
    return reviewed_transition()


def reviewed_historical_transition():
    """Read the immutable predecessor review even after a new review is pinned."""
    require(not REVIEW.is_symlink() and REVIEW.is_file() and REVIEW.stat().st_size <= MAX_MESSAGE,
            "Missing startup review")
    raw = REVIEW.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == REVIEW_SHA256, "Startup review changed")
    data = json.loads(raw)
    require(data["schema_version"] == 1 and type(data["activation_enabled"]) is bool,
            "Invalid startup review")
    current, proposed = data["old_registry"], data["new_registry"]
    validate_successor_registry(current, proposed)
    require((fingerprint(current), fingerprint(proposed)) == (OLD, NEW),
            "Unknown startup transition")
    observed = {row["snapshot"]["target_release_id"]: row["snapshot"]
                for row in data["archive_evidence"]["verified"]
                if row["downloaded_bytes_verified"] is True}
    require(len(observed) == len(data["archive_evidence"]["verified"]) == 5
            and set(observed) == {row["snapshot"]["target_release_id"] for row in proposed["releases"]}
            and all(snap == release_record(proposed, rid)["snapshot"] for rid, snap in observed.items()),
            "Review archive evidence differs")
    baseline = data["production_preflight"]
    proof = baseline["machine_recovery"]
    stable = data["expected_control"]["stable_release_id"]
    archived = proposed["archived_qualification_ids"]
    require(baseline["exact_active_store_verified"] is True
            and baseline["private_qualification_verified"] is True
            and baseline["quiescent_authority_verified"] is True
            and baseline["client_inventory_verified"] is True
            and proof["kind"] == "outgoing_qualification_restore"
            and proof["restored_release_id"] == stable
            and proof["restored_bundle_sha256"] == observed[stable]["bundle_sha256"]
            and archived == [proof["failed_release_id"]]
            and proof["failed_bundle_sha256"] == observed[archived[0]]["bundle_sha256"]
            and proof["policy_revision"] == proposed["active"]["revision"],
            "Reviewed production evidence differs")
    installations = {int(cid): rid for cid, rid in data["expected_installations"].items()}
    require(len(installations) == len(data["expected_installations"]) and
            all(cid > 0 for cid in installations), "Invalid installation inventory")
    # Deterministic contract from the independently audited snapshots. These
    # are not fresh live observations; execution must obtain those separately.
    plan = plan_rotation(current, proposed,
        stable_release_id=data["expected_control"]["stable_release_id"],
        control_revision=data["expected_control"]["revision"], installed=installations,
        verified_render={rid: observed[rid] for rid in current["retained_release_ids"]},
        verified_archive=observed,
        verified_staged={proposed["active"]["target_release_id"]: observed[proposed["active"]["target_release_id"]]},
        required_artifacts=[data["expected_control"]["stable_release_id"]],
        security_policy={"minimum_safe_release_sequence": 1239, "revoked_release_ids": []},
        database_blockers=[], unclassified_archive_tags=data["archive_evidence"]["unclassified_tags"])
    require(not plan["blockers"], "Reviewed rotation has blockers")
    return data, plan, observed, installations



def require_activation_backup(data):
    """Missing fresh restore evidence is a hard stop, not an operator env override."""
    backup = data.get("activation_backup_review")
    artifact_check = "retained_artifacts_verified" if data["schema_version"] == 2 else "qualification_artifact_verified"
    require(isinstance(backup, dict) and set(backup) == {
        "source_commit", "zip_sha256", "stage_manifest_sha256",
        "isolated_database_restore_verified", artifact_check,
        "stage_bytes_verified", "offsite_operator_confirmed", "stable_release_id",
        "control_revision", "retained_release_ids",
    }, "Fresh activation backup review missing")
    require(backup["source_commit"] == data["production_preflight"]["deployed_source"]
            and all(isinstance(backup[k], str) and len(backup[k]) == 64
                    and all(c in "0123456789abcdef" for c in backup[k])
                    for k in ("zip_sha256", "stage_manifest_sha256"))
            and all(backup[k] is True for k in ("isolated_database_restore_verified",
                artifact_check, "stage_bytes_verified", "offsite_operator_confirmed"))
            and backup["stable_release_id"] == data["expected_control"]["stable_release_id"]
            and type(backup["control_revision"]) is int
            and backup["control_revision"] == data["expected_control"]["revision"]
            and backup["retained_release_ids"] == data["old_registry"]["retained_release_ids"],
            "Fresh backup review does not match the production baseline")
    return backup


def automatic_retirement_review(data, plan):
    """Compile the exact machine contract; execution must obtain fresh evidence."""
    if (fingerprint(plan) != AUTO_RETIREMENT_PLAN
            or data.get("rotation_safety_mode") != "artifact_transaction_v1"
            or data.get("activation_enabled") is not True):
        return None
    require_rotation_safety(data, plan)
    return {"schema_version": 3, "execution_enabled": AUTO_RETIREMENT_EXECUTION_ENABLED,
            "rotation_plan_sha256": fingerprint(plan),
            "deployed_source": AUTO_RETIREMENT_OBSERVED_SOURCE,
            "post_rotation": expected_post_rotation(plan)}


def validate_retirement_review(review, data, plan):
    require(data["schema_version"] == 2 and data["activation_enabled"] is True
            and plan["mode"] == "review_only_generalized_rotation" and not plan["blockers"],
            "Retirement requires an enabled ordinary rotation review")
    artifact_only = plan.get("rotation_safety_mode") == "artifact_transaction_v1"
    if artifact_only:
        require(data.get("rotation_safety_mode") == "artifact_transaction_v1",
                "Artifact-only retirement contract differs")
    if isinstance(review, dict) and review.get("schema_version") == 3:
        expected = automatic_retirement_review(data, plan)
        require(artifact_only and expected is not None and review == expected
                and type(review["schema_version"]) is int and type(review["execution_enabled"]) is bool,
                "Automatic retirement scope differs")
        return review
    fields = {"schema_version", "execution_enabled", "rotation_plan_sha256",
              "deployed_source", "survey_id", "post_rotation"}
    require(isinstance(review, dict) and set(review) == (
        fields if artifact_only else fields | {"backup_review"})
        and type(review["schema_version"]) is int
        and review["schema_version"] == (2 if artifact_only else 1)
        and type(review["execution_enabled"]) is bool
        and review["rotation_plan_sha256"] == fingerprint(plan)
        and isinstance(review["deployed_source"], str)
        and re.fullmatch(r"[a-f0-9]{40}", review["deployed_source"]),
        "Retirement review binding differs")
    try:
        require(isinstance(review["survey_id"], str)
                and str(uuid.UUID(review["survey_id"])) == review["survey_id"],
                "Invalid retirement survey identity")
    except (ValueError, TypeError, AttributeError) as exc:
        raise RuntimeError("Invalid retirement survey identity") from exc
    post = review["post_rotation"]
    require(post == expected_post_rotation(plan) and type(post["control_revision"]) is int,
            "Separate post-rotation review required")
    if artifact_only:
        # Execution still revalidates the completed receipt, current inventory,
        # exact active bytes and fresh remote archive under the authority locks.
        return review
    backup = review["backup_review"]
    require(isinstance(backup, dict) and set(backup) == {
        "source_commit", "zip_sha256", "stage_manifest_sha256", "isolated_database_restore_verified",
        "retained_artifacts_verified", "stage_bytes_verified", "offsite_operator_confirmed",
        "stable_release_id", "control_revision", "retained_release_ids",
    } and backup["source_commit"] == review["deployed_source"]
        and all(isinstance(backup[k], str) and re.fullmatch(r"[a-f0-9]{64}", backup[k])
                for k in ("zip_sha256", "stage_manifest_sha256"))
        and all(backup[k] is True for k in ("isolated_database_restore_verified",
                "retained_artifacts_verified", "stage_bytes_verified", "offsite_operator_confirmed"))
        and backup["stable_release_id"] == plan["stable_release_id"]
        and type(backup["control_revision"]) is int
        and backup["control_revision"] == plan["control_revision"]
        and backup["retained_release_ids"] == data["new_registry"]["retained_release_ids"],
        "Post-rotation independent backup review differs")
    return review


def reviewed_retirement(data, plan):
    if RETIREMENT_REVIEW_SHA256 is None:
        require(not RETIREMENT_REVIEW.exists() and not RETIREMENT_REVIEW.is_symlink(),
                "Unpinned retirement review")
        return None
    require(isinstance(RETIREMENT_REVIEW_SHA256, str)
            and re.fullmatch(r"[a-f0-9]{64}", RETIREMENT_REVIEW_SHA256)
            and not RETIREMENT_REVIEW.is_symlink() and RETIREMENT_REVIEW.is_file()
            and RETIREMENT_REVIEW.stat().st_size <= MAX_MESSAGE, "Invalid retirement review pin")
    raw = RETIREMENT_REVIEW.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == RETIREMENT_REVIEW_SHA256, "Retirement review changed")
    return validate_retirement_review(json.loads(raw), data, plan)


def startup_retirement_review(fd, data, plan):
    """Select the automatic contract only after exact forward completion."""
    explicit = reviewed_retirement(data, plan)
    if explicit is not None:
        return explicit
    automatic = automatic_retirement_review(data, plan)
    if (automatic is not None and not present(fd) and completion_present(fd, plan)
            and fingerprint(load_registry()) in (plan["proposed_registry_fingerprint"],
                                                  enabled_successor_fingerprint(data))):
        return automatic
    return None


def reviewed_archive_map(data):
    return {item["snapshot"]["target_release_id"]: item["snapshot"]
            for item in data["archive_evidence"]["verified"]}


def verify_retirement_completion(fd, data, plan, review, *, artifact_owner):
    return retirement_completed(fd, plan, data["old_registry"], data["new_registry"],
        reviewed_archive=reviewed_archive_map(data), post_rotation=review["post_rotation"],
        control=data["expected_control"], artifact_owner=artifact_owner)


def prepare_render_mount(mount, fd, data):
    """Narrow normalization of the exact observed Render mount under fd 9.

    No recursive chmod/chown, no changes to PostgreSQL/store, and no
    normalization of arbitrary writable mounts. Clearing setgid prevents
    new private 0700 directories from inheriting mode 2700.
    """
    if data["schema_version"] == 2:
        verify_inherited_mount(mount, fd)
        return False  # no future mount permission normalization from historical pins
    info = verify_mount_lock(mount, fd)
    if not info.st_mode & 0o022:
        return False
    baseline = data["production_preflight"]
    require(os.geteuid() == 0 and info.st_uid == baseline["mount_uid"] == 0
            and info.st_gid == baseline["mount_gid"] == 1000
            and stat.S_IMODE(info.st_mode) == int(baseline["mount_mode"], 8) == 0o2775,
            "Unexpected writable mount; refuse normalization")
    # No ACLs or application memberships may expand the reviewed group.
    require(not {"system.posix_acl_access", "system.posix_acl_default"} & set(os.listxattr(fd)),
            "Mount ACL requires review")
    for user in ("root", "display_app", "postgres"):
        account = pwd.getpwnam(user)
        require(info.st_gid not in os.getgrouplist(user, account.pw_gid),
                "Mount group used by runtime account")
    try:
        group = grp.getgrgid(info.st_gid)
    except KeyError:
        pass
    else:
        require(not group.gr_mem, "Mount group membership requires review")
    require(not any(entry.pw_gid == info.st_gid for entry in pwd.getpwall()),
            "Mount group is a primary group")
    # The exact observed directories are rechecked before changing the mount.
    for name, owner, modes in (("postgres", 0, (0o2755, 0o755)),
            ("store", pwd.getpwnam("display_app").pw_uid, (0o2755, 0o755))):
        child = os.open(name, DIR_FLAGS, dir_fd=fd)
        try:
            meta = checked_directory(child, owner=owner)
            require(meta.st_dev == info.st_dev and stat.S_IMODE(meta.st_mode) in modes,
                    "Unexpected persistent child directory")
        finally:
            os.close(child)
    os.fchmod(fd, 0o755)
    os.fsync(fd)
    after = verify_inherited_mount(mount, fd)
    require((after.st_dev, after.st_ino, after.st_uid, after.st_gid) ==
            (info.st_dev, info.st_ino, info.st_uid, info.st_gid)
            and stat.S_IMODE(after.st_mode) == 0o755, "Mount normalization failed")
    return True


def verify_reviewed_recovery(session, data):
    """Re-prove the historical physical acceptance under the live DB lock.

    The prior policy remains an immutable historical edge after activation.
    Never read observed_release_id as rollback evidence: the authenticated
    rollback events and acceptance's bound machine proof are authoritative.
    """
    from service1 import clientflow_managed_rollout as managed
    from service1.clientflow_qualification_evidence import require_acceptance_recovery
    from service1.clientflow_local_repair import require_completed
    from service1.clientflow_release_admin_models import ClientFlowPhysicalAcceptance
    from service1.clientflow_update_models import ClientFlowDeployment
    evidence = data["production_preflight"]
    old = data["old_registry"]
    active = old["active"]
    source = release_record(old, active["source_release_id"])
    target = release_record(old, active["target_release_id"])
    policy = managed.ReleasePolicy(source["snapshot"], target["snapshot"],
        target["release"], active["revision"], active["enabled"])
    acceptance = session.get(ClientFlowPhysicalAcceptance, evidence["acceptance_id"])
    require(acceptance is not None and acceptance.decision == "accepted"
            and acceptance.client_id == evidence["machine_recovery"]["client_id"]
            and acceptance.release_id == target["snapshot"]["target_release_id"]
            and acceptance.bundle_sha256 == target["snapshot"]["bundle_sha256"],
            "Reviewed physical acceptance missing or changed")
    actual = require_acceptance_recovery(session, acceptance, policy)
    require(actual == evidence["machine_recovery"], "Authenticated recovery proof changed")
    if data["schema_version"] == 2:
        return actual  # general quiescence revalidates every unresolved recovery separately
    failure = session.get(ClientFlowDeployment, evidence["original_failure_id"])
    require(failure is not None and failure.client_id == acceptance.client_id
            and failure.state == "recovery_failed", "Original failure history missing")
    require_completed(session, failure)
    return actual


def verify_completion_receipt(fd, plan, control, binding):
    """Verify immutable historical receipt independently of today's store."""
    require(binding in (plan["current_registry_fingerprint"], plan["proposed_registry_fingerprint"]),
            "Unknown completion registry binding")
    snapshots = plan["rotation_snapshots"]
    forward = binding == plan["proposed_registry_fingerprint"]
    ids = plan["after"] if forward else plan["before"]
    active = {rid: snapshots[rid] for rid in ids}
    staged = {plan["incoming"]: snapshots[plan["incoming"]]}
    parked = {plan["outgoing"]: snapshots[plan["outgoing"]]}
    verified = False
    for parked_set in ([parked] if forward else [parked, {}]):
        expected = terminal_receipt(plan, snapshots, active=active, staged=staged,
            parked=parked_set, registry_fingerprint=binding, control=control,
            disposition="forward" if forward else "restore", schema=RECEIPT_SCHEMA)
        try:
            _read_record(fd, receipt_name(plan), expected)
        except JournalDenied:
            continue
        verified = True
        break
    require(verified, "Completion receipt differs from deployed registry")


def verify_completed_store(fd, plan, control, binding, *, artifact_owner, under_lock=None):
    """Verify exact terminal receipt and actual active bytes; no mutation."""
    verify_completion_receipt(fd, plan, control, binding)
    snapshots = plan["rotation_snapshots"]
    ids = (plan["after"] if binding == plan["proposed_registry_fingerprint"]
           else plan["before"])
    store = os.open("store", DIR_FLAGS, dir_fd=fd)
    try:
        info = checked_directory(store, owner=artifact_owner)
        require(info.st_dev == os.fstat(fd).st_dev, "Store on different device")
        fcntl.flock(store, fcntl.LOCK_EX | fcntl.LOCK_NB)
        names = set(os.listdir(store))
        if ".managed-publication" in names:
            private = os.open(".managed-publication", DIR_FLAGS, dir_fd=store)
            try:
                require(checked_directory(private, owner=artifact_owner, private=True).st_dev
                        == info.st_dev, "Qualification directory on different device")
            finally:
                os.close(private)
            names.remove(".managed-publication")
        require(names == {rid + ".tar" for rid in ids}, "Completed active inventory differs")
        for rid in ids:
            _verify(store, rid + ".tar", snapshots[rid], owners={0, artifact_owner})
        current = os.stat("store", dir_fd=fd, follow_symlinks=False)
        require((current.st_dev, current.st_ino) == (info.st_dev, info.st_ino),
                "Store changed during startup verification")
        if under_lock is not None:
            under_lock(store)
    finally:
        os.close(store)


def enabled_successor_fingerprint(data):
    """Only the exact one-bit successor policy change; never a new rotation."""
    proposed = data["new_registry"]
    require(proposed["active"]["enabled"] is False, "Reviewed successor must be closed")
    return fingerprint({**proposed, "active": {**proposed["active"], "enabled": True}})


def verify_retirement_journals(fd, plan, retirement):
    """Fence unfinished retirement across source redeploys and future rotations.

    Names and metadata are only a scope check. The current review's exact
    immutable records are validated by verify_retirement_completion.
    Historical completed records are preserved, not reinterpreted.
    """
    intents, completions = set(), set()
    for name in os.listdir(fd):
        if not name.startswith(".clientflow-rotation-retirement-"):
            continue
        match = re.fullmatch(r"\.clientflow-rotation-retirement-(intent|completed)-([a-f0-9]{64})\.json", name)
        require(match is not None, "Unknown retirement journal name")
        info = os.stat(name, dir_fd=fd, follow_symlinks=False)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
                and stat.S_IMODE(info.st_mode) == 0o600 and 0 < info.st_size <= MAX_JOURNAL,
                "Unsafe retirement journal")
        (intents if match.group(1) == "intent" else completions).add(match.group(2))
    token = fingerprint(plan)
    require(completions <= intents, "Retirement completion without intent")
    require(not (intents - completions - {token}), "Unresolved prior retirement")
    require(token not in intents or retirement is not None, "Current retirement journal requires pinned review")


def legacy_1255_historical_review(data, plan):
    """Bind the next review to the immutable 1254 completion and exact append."""
    if data["schema_version"] != 2 or plan["current_registry_fingerprint"] != ORDINARY_1255_REGISTRATION:
        return None
    require(plan.get("inventory_protocol") == "legacy_update_v1", "1255 review requires legacy inventory protocol")
    historical, predecessor, _, _ = reviewed_historical_transition()
    require(historical["activation_enabled"] and predecessor["proposed_registry_fingerprint"] == NEW,
            "1255 requires completed historical rotation")
    registered = data["old_registry"]
    baseline = historical["new_registry"]
    expected = {**baseline,
        "releases": [*baseline["releases"], release_record(registered, "clientflow-1.4.5-seq-1255")],
        "transitions": [*baseline["transitions"], {"source_release_id": "clientflow-1.4.4-seq-1254",
            "target_release_id": "clientflow-1.4.5-seq-1255", "revision": 5}]}
    require(registered == expected and fingerprint(registered) == ORDINARY_1255_REGISTRATION,
            "1255 predecessor differs from exact append")
    return historical, predecessor


def startup_mode(mount, fd, data, plan, binding, *, artifact_owner=None, retirement=None):
    verify_inherited_mount(mount, fd, require_owner=data["activation_enabled"])
    old, new = plan["current_registry_fingerprint"], plan["proposed_registry_fingerprint"]
    if data["schema_version"] == 2:
        verify_retirement_journals(fd, plan, retirement)
    next_predecessor = verify_next_predecessor(fd, data, plan)
    if next_predecessor is not None and not present(fd) and not completion_present(fd, plan):
        previous, prior_plan = next_predecessor
        require(artifact_owner is not None, "Artifact owner required")
        verify_completed_store(fd, prior_plan, previous["expected_control"],
                               prior_plan["proposed_registry_fingerprint"],
                               artifact_owner=artifact_owner)
    predecessor = legacy_1255_historical_review(data, plan)
    if predecessor is not None:
        historical, prior_plan = predecessor
        require(completion_present(fd, prior_plan), "1255 requires completed historical rotation")
        verify_completion_receipt(fd, prior_plan, historical["expected_control"], NEW)
        # Before any new journal/receipt, the old binding must still expose
        # exactly the predecessor's store. Do not compare old bytes once the
        # new transaction has begun: its own intent/receipt owns reconciliation.
        if binding == old and not present(fd) and not completion_present(fd, plan):
            require(artifact_owner is not None, "Artifact owner required")
            verify_completed_store(fd, prior_plan, historical["expected_control"], NEW,
                                   artifact_owner=artifact_owner)
            return "ordinary"
    if retirement is not None:
        validate_retirement_review(retirement, data, plan)
        require(binding in (new, enabled_successor_fingerprint(data))
                and not present(fd) and completion_present(fd, plan),
                "Retirement requires completed forward rotation")
        require(artifact_owner is not None, "Artifact owner required")
        verify_completed_store(fd, plan, data["expected_control"], new,
                               artifact_owner=artifact_owner)
        complete = verify_retirement_completion(fd, data, plan, retirement,
                                                artifact_owner=artifact_owner)
        require(binding == new or complete, "Enabled successor requires completed retirement")
        # A distinct source-pinned pause may reopen ONLY the closed, verified
        # active store without deleting anything. This permits a fresh survey
        # after an expired report or interruption; no freshness bypass is
        # permitted for the retirement executor itself.
        # Automatic retirement is optional maintenance before the API starts.
        # A stale survey may defer it, but enabled ordering still needs its receipt.
        return "ordinary" if (complete or not retirement["execution_enabled"]
                              or retirement["schema_version"] == 3) else "rotation"
    # The next private candidate registration is not a rotation. Admit only
    # the exact reviewed append on top of the completed historical receipt;
    # never call its executor with the new registry or accept a pending journal.
    if binding == ORDINARY_1255_REGISTRATION and predecessor is None:
        require(data["schema_version"] == 1 and new == NEW
                and data["activation_enabled"] and not present(fd)
                and completion_present(fd, plan) and artifact_owner is not None,
                "Ordinary registration requires completed historical rotation")
        registered = load_registry()
        baseline = data["new_registry"]
        expected = {**baseline,
            "releases": [*baseline["releases"], release_record(registered, "clientflow-1.4.5-seq-1255")],
            "transitions": [*baseline["transitions"], {"source_release_id": "clientflow-1.4.4-seq-1254",
                "target_release_id": "clientflow-1.4.5-seq-1255", "revision": 5}]}
        require(registered == expected and fingerprint(registered) == binding,
                "Ordinary registration differs from append-only review")
        verify_completed_store(fd, plan, data["expected_control"], new, artifact_owner=artifact_owner)
        return "ordinary"
    # A subsequent source-reviewed rollout may enable only this exact successor
    # after rotation has durably finished. The receipt always binds the original
    # closed registry; an enabled policy must never enter the rotation executor.
    if binding not in (old, new) and binding == enabled_successor_fingerprint(data):
        # The completed 1255 rotation already owns three active artifacts.
        # Ordinary ordering does not require deleting redundant parked/staged
        # copies. This exact source-reviewed transition preserves every byte.
        # Other generalized successors retain the retirement requirement.
        # The terminal receipt, active bytes and journal fences remain mandatory.
        retained_1255 = (data["schema_version"] == 2
            and new == "2aaca7d090904edb63f79545094d73cb3201334aa2aa4b7012f4e72c8ce6a341"
            and binding == "997291fa4de8d5dfd13d69c1d01422442517cca46ac8fd0ff48825a5e8dcf34f")
        require(data["schema_version"] == 1 or retained_1255,
                "Ordinary successor requires pinned completed retirement review")
        require(data["activation_enabled"] and not present(fd)
                and completion_present(fd, plan), "Enabled successor requires completed rotation")
        require(artifact_owner is not None, "Artifact owner required")
        verify_completed_store(fd, plan, data["expected_control"], new,
                               artifact_owner=artifact_owner)
        return "ordinary"
    require(binding in (old, new), "Unreviewed deployed registry")
    if not data["activation_enabled"]:
        require(binding == old, "New registry requires explicit source activation")
        if predecessor is not None or next_predecessor is not None:
            require(not present(fd) and not completion_present(fd, plan),
                    "Pending or completed generalized rotation requires its active review")
        return "ordinary"
    # Never allow a malformed marker to reach PostgreSQL startup.
    if present(fd):
        read_exact(fd, intent_document(plan, plan["rotation_snapshots"]))
        return "rotation"
    if completion_present(fd, plan):
        require(artifact_owner is not None, "Artifact owner required")
        verify_completed_store(fd, plan, data["expected_control"], binding,
                               artifact_owner=artifact_owner)
        return "ordinary"
    return "rotation" if binding == new else "ordinary"


def write_message(stream, value, timeout=TIMEOUT):
    raw = json.dumps(value, separators=(",", ":"), ensure_ascii=True).encode() + b"\n"
    require(len(raw) <= MAX_MESSAGE, "Authority message too large")
    fd = stream.fileno()
    blocking = os.get_blocking(fd)
    deadline = time.monotonic() + timeout
    os.set_blocking(fd, False)
    try:
        view = memoryview(raw)
        while view:
            remaining = deadline - time.monotonic()
            require(remaining > 0 and bool(select.select([], [fd], [], remaining)[1]),
                    "Authority request timeout")
            try:
                written = os.write(fd, view)
            except BlockingIOError:
                continue
            require(written > 0, "Authority pipe write failed")
            view = view[written:]
    except BrokenPipeError as exc:
        raise RuntimeError("Authority worker not ready or disconnected") from exc
    finally:
        os.set_blocking(fd, blocking)


def read_message(stream, timeout=TIMEOUT):
    """Unbuffered bounded line protocol; never wait forever on a partial line."""
    deadline = time.monotonic() + timeout
    chunks = bytearray()
    while len(chunks) <= MAX_MESSAGE:
        remaining = deadline - time.monotonic()
        require(remaining > 0 and bool(select.select([stream], [], [], remaining)[0]),
                "Authority response timeout")
        # A buffered stream could hide bytes from select. Both sides use raw
        # unbuffered file objects and messages are strictly request/response.
        chunk = os.read(stream.fileno(), min(4096, MAX_MESSAGE + 1 - len(chunks)))
        if not chunk:
            require(not chunks, "Truncated authority message")
            return None
        chunks.extend(chunk)
        if b"\n" in chunks:
            require(chunks.endswith(b"\n") and chunks.count(b"\n") == 1,
                    "Unexpected authority framing")
            return json.loads(chunks)
    raise RuntimeError("Authority message too large")


@contextmanager
def peer_scope(command, request):
    """Run a separate unprivileged peer-auth process with a held transaction."""
    process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, bufsize=0, close_fds=True)
    try:
        write_message(process.stdin, request)
        require(read_message(process.stdout) == {"ready": True}, "Authority worker not ready")

        def observe():
            require(process.poll() is None, "Authority worker exited")
            write_message(process.stdin, {"observe": True})
            result = read_message(process.stdout)
            require(isinstance(result, dict) and set(result) == {"registry_fingerprint", "control"},
                    "Authority worker refused observation")
            return result

        yield observe
        write_message(process.stdin, {"close": True})
        require(read_message(process.stdout) == {"closed": True}, "Authority worker did not close")
        require(process.wait(timeout=TIMEOUT) == 0, "Authority worker failed")
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        process.stdin.close()
        process.stdout.close()


def serve_authority(scope, incoming, outgoing):
    """Release the authority transaction before acknowledging clean closure."""
    with scope as observe:
        write_message(outgoing, {"ready": True})
        while True:
            command = read_message(incoming, timeout=300)
            if command is None:
                return
            if command == {"close": True}:
                break
            require(command == {"observe": True}, "Unknown authority command")
            write_message(outgoing, observe())
    write_message(outgoing, {"closed": True})


def worker():
    from service1.db import IS_PRODUCTION, engine
    from scripts.clientflow_rotation_lock_review import locked_rotation_authority
    require(os.geteuid() == pwd.getpwnam("display_app").pw_uid and IS_PRODUCTION
            and os.environ.get("DATABASE_URL") == DB_URL, "Local peer authority required")
    data, plan, expected, installations = runtime_reviewed_transition()
    require(data["activation_enabled"], "Startup rotation is not activated")
    require_rotation_safety(data, plan)
    incoming = sys.stdin.buffer
    outgoing = sys.stdout.buffer
    request = read_message(incoming)
    standard_request = {"plan_sha256": fingerprint(plan), "verified_archive": expected}
    retirement = reviewed_retirement(data, plan)
    if retirement is None:
        automatic = automatic_retirement_review(data, plan)
        if automatic is not None and request == {
                **standard_request, "retirement_review_sha256": fingerprint(automatic)}:
            retirement = automatic
    binding = fingerprint(load_registry())
    retiring = (retirement is not None and retirement["execution_enabled"] is True
                and request == {**standard_request, "retirement_review_sha256": fingerprint(retirement)}
                and binding == plan["proposed_registry_fingerprint"])
    restoring = (retirement is None and data["schema_version"] == 2 and
                 request == {"plan_sha256": fingerprint(plan), "restore_only": True}
                 and binding == plan["current_registry_fingerprint"])
    require(retiring if retirement is not None else restoring or request == standard_request,
            "Unexpected authority request")
    if GENERAL_REVIEW_SHA256 is None and binding == ORDINARY_1255_REGISTRATION:
        require(restoring, "1255 baseline is restore-only")
    require_next_worker_scope(data, plan, binding, restoring=restoring)
    extra = {"restore_only": True} if restoring else {}
    if data["schema_version"] == 2 and not restoring:
        # Fresh authenticated reports are selected under the live database lock,
        # not committed to GitHub or accepted from the root process pipe.
        extra = {"external_high_water": _survey_map(data["expected_high_water"]),
                 "require_authenticated_survey": True}
        if retiring:
            extra.update(retirement_only=True, authenticated_survey_id=retirement.get("survey_id"))
    serve_authority(locked_rotation_authority(engine, data["old_registry"], data["new_registry"], plan,
        verified_archive=expected if restoring else request["verified_archive"], external_installations=installations,
        verify_history=lambda session: verify_reviewed_recovery(session, data), **extra), incoming, outgoing)


def verify_fresh_archives(data, stage):
    """Fetch exact approved public bytes; no tokens, no archive mutations.

    The earlier independent CI audit verified provenance, tag, embedded bundle
    and hashes. Revalidate actual remote bytes and bundle structure before any
    filesystem transaction. A private-repo migration needs a reviewed
    authenticated archive reader; public downloads then fail closed.
    """
    from scripts.reconcile_clientflow_1251_store import verify_archive
    from scripts.verify_clientflow_managed_archive import verify_download
    result = {}
    for item in data["archive_evidence"]["verified"]:
        snap = item["snapshot"]
        rid = snap["target_release_id"]
        row = release_record(data["new_registry"], rid)
        tag = row["approval"]["github_release_tag"]
        pin = {"archive_url": "https://github.com/kulvib/display-planiq/releases/download/"
               + tag + "/clientflow-approved-" + snap["target_version"] + "-"
               + str(snap["target_release_sequence"]) + ".tar",
               "sha256": snap["bundle_sha256"], "size": snap["bundle_size"]}
        path = stage / (rid + ".tar")
        with path.open("xb") as target:
            verify_archive(pin, destination=target)
            target.flush()
            os.fsync(target.fileno())
        verify_download(path, row)
        result[rid] = snap
        if rid != data["new_registry"]["active"]["target_release_id"]:
            path.unlink()
    return result


def require_startup_parent(fd):
    # Render may use an init process, so do not assume the entrypoint is PID 1.
    parent = Path("/proc") / str(os.getppid())
    command = (parent / "cmdline").read_bytes().split(b"\0")
    info = (parent / "fd" / "9").stat()
    inherited = os.fstat(fd)
    require(parent.stat().st_uid == 0
            and b"/opt/display/backend/scripts/start_single_node.sh" in command
            and (info.st_dev, info.st_ino) == (inherited.st_dev, inherited.st_ino),
            "Root startup parent and mount descriptor required")


def execute_startup(fd):
    require(ROOT == Path("/opt/display") and os.geteuid() == 0
            and os.environ.get("DATABASE_URL") == DB_URL
            and os.environ.get("CLIENTFLOW_QUALIFICATION_ENABLED", "0") == "0",
            "Single-node startup context required")
    require_startup_parent(fd)
    data, plan, expected, _ = runtime_reviewed_transition()
    binding = fingerprint(load_registry())
    owner = pwd.getpwnam("display_app").pw_uid
    retirement = reviewed_retirement(data, plan)
    require(startup_mode(MOUNT, fd, data, plan, binding, artifact_owner=owner,
                         retirement=retirement) == "rotation",
            "No reviewed rotation at startup")
    require_rotation_safety(data, plan)
    if data["schema_version"] == 2 and binding == plan["current_registry_fingerprint"]:
        # Only a previously started exact transaction may use this route.
        # It never fetches/stages a new archive, removes the last copy, or
        # publishes the proposed registry. An incompatible terminal receipt
        # is deliberately not overwritten by recover().
        read_exact(fd, intent_document(plan, plan["rotation_snapshots"]))
        request = {"plan_sha256": fingerprint(plan), "restore_only": True}
        command = ["gosu", "display_app", sys.executable, "-u", str(Path(__file__)), "--authority-worker"]
        with PersistentRotation(MOUNT, plan,
                authority_scope=lambda: peer_scope(command, request),
                artifact_owner=owner, inherited_mount_fd=fd) as rotation:
            rotation._assert_authority(binding)
            result = rotation.recover(begin=False)
            require(result["pending_intent_cleared"] is True
                    and result["registry_sha256"] == binding
                    and set(rotation._observe("active")) == set(plan["before"]),
                    "Original store restoration not verified")
        require(not present(fd), "Rotation journal still pending")
        print("DISPLAY_ROTATION_STARTUP_FILESYSTEM=RESTORED_ORIGINAL")
        return
    require((Path("/tmp").stat().st_dev != MOUNT.stat().st_dev), "Archive staging must be off mount")
    # Never infer permission from a receipt or a locally present TAR.
    with tempfile.TemporaryDirectory(prefix="clientflow-startup-archive-", dir="/tmp") as tmp:
        stage = Path(tmp)
        verified = verify_fresh_archives(data, stage)
        require(verified == expected, "Fresh independent archive bytes differ")
        prior_review = legacy_1255_historical_review(data, plan)
        historical_archives = None
        if prior_review is not None and retirement is None and not present(fd) and not completion_present(fd, plan):
            from scripts.clientflow_historical_storage_retirement import verify_historical_archives
            historical_archives = verify_historical_archives()
        request = {"plan_sha256": fingerprint(plan), "verified_archive": verified}
        if retirement is not None:
            request["retirement_review_sha256"] = fingerprint(retirement)
        command = ["gosu", "display_app", sys.executable, "-u", str(Path(__file__)), "--authority-worker"]
        with PersistentRotation(MOUNT, plan,
                authority_scope=lambda: peer_scope(command, request),
                artifact_owner=owner, inherited_mount_fd=fd) as rotation:
            if retirement is not None:
                # A retirement never stages, publishes or recovers a forward
                # rotation. It requires the already completed exact receipt.
                rotation._assert_authority(plan["proposed_registry_fingerprint"])
                result = retire_completed(rotation, data["old_registry"], data["new_registry"],
                    verified_archive=verified, post_rotation=retirement["post_rotation"])
                require(result["github_archive_mutated"] is False
                        and result["database_mutated"] is False
                        and result["deployment_authorized"] is False,
                        "Retirement exceeded reviewed scope")
            else:
                if not present(fd) and not completion_present(fd, plan):
                    # Fresh source-controlled activation only. A complete staged
                    # copy is reused, and an interrupted partial is safely resumed.
                    if prior_review is not None:
                        from scripts.clientflow_historical_storage_retirement import retire_historical_storage
                        historical, prior_plan = prior_review
                        verify_completion_receipt(fd, prior_plan, historical["expected_control"], NEW)
                        retire_historical_storage(rotation, prior_plan, historical_archives)
                        rotation.stage_from_prepared(stage / (plan["incoming"] + ".tar"))
                    else:
                        rotation.stage_from(stage / (plan["incoming"] + ".tar"))
                result = rotation.recover(begin=True)
                require(result["pending_intent_cleared"] is True
                        and result["registry_sha256"] == binding,
                        "Rotation completion not bound to deployed registry")
                expected_ids = plan["after"] if binding == plan["proposed_registry_fingerprint"] else plan["before"]
                require(set(rotation._observe("active")) == set(expected_ids),
                        "Final startup inventory differs")
    require(not present(fd), "Rotation journal still pending")
    if retirement is not None:
        require(verify_retirement_completion(fd, data, plan, retirement, artifact_owner=owner),
                "Retirement completion not verified")
        print("DISPLAY_ROTATION_STARTUP_RETIREMENT=COMPLETE")
    else:
        if data.get("rotation_safety_mode") == "artifact_transaction_v1":
            verify_completed_store(fd, plan, data["expected_control"], binding, artifact_owner=owner)
            print("DISPLAY_NEXT_ROTATION_COMPLETE plan=" + fingerprint(plan)
                  + " registry=" + binding + " active_count=3")
        print("DISPLAY_ROTATION_STARTUP_FILESYSTEM=COMPLETE")


def retire_if_ready(fd):
    """Attempt exact artifact cleanup before API startup, with no operator survey.

    A denied network/authority admission before any retirement write safely
    defers maintenance on the closed verified store. A failure during removal
    leaves the durable journal intact and fails startup; subsequent attempts
    may resume the exact transaction. Never swallow a changed receipt/store.
    """
    require(ROOT == Path("/opt/display") and os.geteuid() == 0
            and os.environ.get("DATABASE_URL") == DB_URL, "Single-node startup context required")
    require_startup_parent(fd)
    data, plan, expected, _ = runtime_reviewed_transition()
    review = startup_retirement_review(fd, data, plan)
    if review is None or review["schema_version"] != 3:
        return
    binding = fingerprint(load_registry())
    owner = pwd.getpwnam("display_app").pw_uid
    require(startup_mode(MOUNT, fd, data, plan, binding, artifact_owner=owner,
                         retirement=review) == "ordinary", "Closed completed rotation required")
    if verify_retirement_completion(fd, data, plan, review, artifact_owner=owner):
        print("DISPLAY_NEXT_RETIREMENT=COMPLETE")
        return
    if not review["execution_enabled"]:
        print("DISPLAY_NEXT_RETIREMENT=JOURNAL_AWARE_BASELINE")
        return
    require(binding == plan["proposed_registry_fingerprint"]
            and os.environ.get("CLIENTFLOW_QUALIFICATION_ENABLED", "0") == "0",
            "Automatic retirement requires closed successor")
    require(Path("/tmp").stat().st_dev != MOUNT.stat().st_dev, "Archive staging must be off mount")
    started = False
    phase = "archive"
    try:
        with tempfile.TemporaryDirectory(prefix="clientflow-auto-retirement-", dir="/tmp") as tmp:
            verified = verify_fresh_archives(data, Path(tmp))
            require(verified == expected, "Fresh independent archive bytes differ")
            phase = "locked_authority"
            request = {"plan_sha256": fingerprint(plan), "verified_archive": verified,
                       "retirement_review_sha256": fingerprint(review)}
            command = ["gosu", "display_app", sys.executable, "-u", str(Path(__file__)), "--authority-worker"]
            with PersistentRotation(MOUNT, plan, authority_scope=lambda: peer_scope(command, request),
                    artifact_owner=owner, inherited_mount_fd=fd) as rotation:
                rotation._assert_authority(binding)
                started = True
                result = retire_completed(rotation, data["old_registry"], data["new_registry"],
                    verified_archive=verified, post_rotation=review["post_rotation"])
                require(result["github_archive_mutated"] is False
                        and result["database_mutated"] is False
                        and result["deployment_authorized"] is False, "Retirement exceeded exact scope")
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError):
        if started:
            raise
        # A pending exact intent from a previous interruption is safe to
        # leave untouched while the closed active store serves fresh surveys.
        require(startup_mode(MOUNT, fd, data, plan, binding, artifact_owner=owner,
                             retirement=review) == "ordinary", "Deferred store not verified")
        print("DISPLAY_NEXT_RETIREMENT=DEFERRED_FRESH_EVIDENCE phase=" + phase, file=sys.stderr)
        return
    verify_completed_store(fd, plan, data["expected_control"], binding, artifact_owner=owner)
    require(verify_retirement_completion(fd, data, plan, review, artifact_owner=owner),
            "Automatic retirement receipt missing")
    print("DISPLAY_NEXT_RETIREMENT=COMPLETE")


def require_preflight_cluster(mount, fd, data, plan, binding):
    """Reject missing cluster/receipt before mount normalization or DB startup."""
    if next_predecessor_review(data, plan) is not None:
        require(binding in (plan["current_registry_fingerprint"], plan["proposed_registry_fingerprint"],
                            enabled_successor_fingerprint(data)), "Unreviewed next runtime registry")
        version = mount / "postgres/data/PG_VERSION"
        require(version.is_file() and not version.is_symlink(),
                "Next rotation requires existing PostgreSQL cluster")
        verify_mount_lock(mount, fd)
        verify_next_predecessor(fd, data, plan)
        if data["activation_enabled"]:
            require_rotation_safety(data, plan)
        return
    predecessor = legacy_1255_historical_review(data, plan)
    if predecessor is not None:
        require(binding in (plan["current_registry_fingerprint"], plan["proposed_registry_fingerprint"],
                            enabled_successor_fingerprint(data)), "Unreviewed 1255 runtime registry")
        version = mount / "postgres/data/PG_VERSION"
        require(version.is_file() and not version.is_symlink(),
                "1255 transition requires existing PostgreSQL cluster")
        verify_mount_lock(mount, fd)
        historical, prior_plan = predecessor
        require(completion_present(fd, prior_plan), "1255 requires completed historical rotation")
        verify_completion_receipt(fd, prior_plan, historical["expected_control"], NEW)
        if data["activation_enabled"]:
            require_activation_backup(data)
        return
    if data["activation_enabled"] and binding in (
            plan["proposed_registry_fingerprint"], enabled_successor_fingerprint(data),
            ORDINARY_1255_REGISTRATION):
        require_activation_backup(data)
        version = mount / "postgres/data/PG_VERSION"
        require(version.is_file() and not version.is_symlink(),
                "Activation requires existing PostgreSQL cluster")
        if binding == ORDINARY_1255_REGISTRATION:
            verify_mount_lock(mount, fd)
            require(data["schema_version"] == 1 and not present(fd) and completion_present(fd, plan),
                    "Ordinary registration requires completed historical rotation")


def main():
    try:
        if sys.argv[1:] == ["--authority-worker"]:
            worker()
            return 0
        from scripts import clientflow_closed_correction_startup as correction
        from scripts import clientflow_fleet_successor_startup as fleet
        from scripts import clientflow_chain_retirement_startup as retirement
        if sys.argv[1:] == [retirement.WORKER]:
            retirement.worker()
            return 0
        if sys.argv[1:] == [fleet.WORKER]:
            fleet.worker()
            return 0
        if sys.argv[1:] == ["--closed-correction-worker"]:
            correction.worker()
            return 0
        require(len(sys.argv) == 3 and sys.argv[2] == "9", "Invalid startup invocation")
        require(os.geteuid() == 0 and ROOT == Path("/opt/display"), "Root entrypoint required")
        fd = int(sys.argv[2])
        owner = pwd.getpwnam("display_app").pw_uid
        selected = fleet.entry_scope(MOUNT, fd, artifact_owner=owner)
        if selected is not None:
            mode = selected[0]
            if sys.argv[1] == "--preflight":
                print(mode)
            elif sys.argv[1] == "--execute":
                fleet.execute(fd, mode=mode)
            elif sys.argv[1] != "--retire-if-ready":
                raise RuntimeError("Unknown fleet startup mode")
            return 0
        mode = correction.entry_mode(MOUNT, fd, artifact_owner=owner)
        if mode in correction.MODES:
            if sys.argv[1] == "--preflight":
                print(mode)
            elif sys.argv[1] == "--execute":
                correction.execute(fd, mode=mode)
            elif sys.argv[1] != "--retire-if-ready":
                raise RuntimeError("Unknown correction startup mode")
            return 0
        if sys.argv[1] == "--preflight":
            data, plan, _, _ = runtime_reviewed_transition()
            binding = fingerprint(load_registry())
            retirement = startup_retirement_review(fd, data, plan)
            require_preflight_cluster(MOUNT, fd, data, plan, binding)
            if prepare_render_mount(MOUNT, fd, data):
                print("DISPLAY_ROTATION_MOUNT_NORMALIZED=PASS", file=sys.stderr)
            mode = startup_mode(MOUNT, fd, data, plan, binding,
                                artifact_owner=pwd.getpwnam("display_app").pw_uid,
                                retirement=retirement)
            if data.get("rotation_safety_mode") == "artifact_transaction_v1":
                print("DISPLAY_NEXT_ROTATION_STARTUP=" + mode.upper()
                      + " plan=" + fingerprint(plan) + " registry=" + binding, file=sys.stderr)
            print(mode)
        elif sys.argv[1] == "--execute":
            execute_startup(fd)
        elif sys.argv[1] == "--retire-if-ready":
            retire_if_ready(fd)
        else:
            raise RuntimeError("Unknown startup mode")
        return 0
    except Exception as exc:
        # Never log connection strings, user records or credentials.
        print("DISPLAY_ROTATION_STARTUP=STOP:" + type(exc).__name__, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
