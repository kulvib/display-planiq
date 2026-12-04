"""Automatic qualification rollback inventory, never order or signing authority.

Use the actual latest authenticated root inventory, the durable installed
release and already verified retained bytes. Distinguish availability,
physical pair review and the explicit forward edge needed for equal
high-water reinstallation. A local candidate is not executable merely
because its directory and manifest are reported.
"""
from __future__ import annotations

from service1 import clientflow_managed_rollout as managed
from service1 import clientflow_machine_install as machine
from service1 import clientflow_rotation_inventory as survey
from service1 import clientflow_rollback_pair_policy as pairs
from service1 import clientflow_selected_rollback as selected
from service1 import clientflow_forward_reinstall as reinstall
from service1 import clientflow_rollback_signing as signing
from service1.clientflow_release_security_policy import (
    read_release_security_policy, require_centrally_eligible_release,
)
from service1.clientflow_rollback_readiness import approved_source_trust, require_matching_signer
from service1.clientflow_rollback_archive_reference import load_reference
from scripts.audit_clientflow_managed_retention import collect_database

STATES = frozenset({"waiting_installation", "waiting_quiescence", "waiting_inventory",
                    "unverified", "observed"})
BLOCKERS = frozenset({"source_protocol_closed", "exact_pair_not_reviewed",
    "forward_edge_missing", "reinstall_protocol_closed", "signer_not_verified",
    "local_payload_requires_verification"})


def _empty(state):
    return {"state": state, "candidates": [], "rollback_authorized": False,
            "reinstall_authorized": False}


def project(registry, policy, *, inventory, archive, verified_store,
            ubuntu_version, security, trust, signer, released_sources, reinstall_released):
    """Pure projection of verified observations, never a reusable permit."""
    source = policy.target
    active = registry["active"]
    managed.require(active["enabled"] is False
        and active["revision"] == policy.revision
        and active["target_release_id"] == source["target_release_id"],
        "Closed qualification scope differs")
    registered = {row["snapshot"]["target_release_id"]: row for row in registry["releases"]}
    retained = set(registry["retained_release_ids"])
    managed.require(verified_store == {rid: registered[rid]["snapshot"] for rid in retained},
        "Exact retained store required")
    archive_rows = {row["snapshot"]["target_release_id"]: row for row in archive["verified"]}
    managed.require(len(archive_rows) == len(archive["verified"])
        and all(row["downloaded_bytes_verified"] is True
                and row["snapshot"] == registered[rid]["snapshot"] for rid,row in archive_rows.items()),
        "Reviewed archive identity differs")
    local = {row["target_release_id"]: row for row in inventory["records"]}
    managed.require(len(local) == len(inventory["records"])
        and inventory["active_release_id"] == source["target_release_id"]
        and inventory["highest_release_sequence"] == source["target_release_sequence"]
        and source["target_release_id"] in local
        and local[source["target_release_id"]].get("manifest_sha256")
            == archive_rows[source["target_release_id"]]["manifest_sha256"]
        and {k:v for k,v in local[source["target_release_id"]].items() if k != "manifest_sha256"} == source,
        "Exact observed source and high-water required")
    archived = set(registry.get("archived_qualification_ids", []))
    reentry = {edge["source_release_id"] for edge in registry["transitions"]
        if edge["target_release_id"] == source["target_release_id"]
        and edge["revision"] == policy.revision}
    candidates = []
    for rid,row in registered.items():
        snap = row["snapshot"]
        sequence = snap["target_release_sequence"]
        if (sequence >= source["target_release_sequence"] or rid in archived
                or ubuntu_version not in row["release"]["ubuntu_compatibility"]["certified_versions"]):
            continue
        try:
            require_centrally_eligible_release(release_id=rid, release_sequence=sequence)
        except (ValueError, RuntimeError):
            continue
        reference = archive_rows.get(rid)
        if reference is None or reference["snapshot"] != snap:
            continue
        observed = local.get(rid)
        local_match = (observed is not None
            and observed.get("manifest_sha256") == reference["manifest_sha256"]
            and {k:v for k,v in observed.items() if k != "manifest_sha256"} == snap)
        if rid not in retained and not local_match:
            continue
        kind = "server" if rid in retained else "local"
        reviewed = pairs.REVIEWED_SERVER_PAIRS if kind == "server" else pairs.REVIEWED_LOCAL_PAIRS
        blockers = []
        if kind not in released_sources:
            blockers.append("source_protocol_closed")
        if (source["bundle_sha256"],snap["bundle_sha256"]) not in reviewed:
            blockers.append("exact_pair_not_reviewed")
        if rid not in reentry:
            blockers.append("forward_edge_missing")
        if reinstall_released is not True:
            blockers.append("reinstall_protocol_closed")
        try:
            managed.require(trust is not None and signer is not None, "Signer unavailable")
            require_matching_signer(trust, **signer, policy_revision=security["revision"],
                minimum_safe_release_sequence=security["minimum_safe_release_sequence"],
                target_sequence=sequence)
        except (ValueError, RuntimeError, TypeError, KeyError):
            blockers.append("signer_not_verified")
        if kind == "local":
            blockers.append("local_payload_requires_verification")
        candidates.append({"sequence":sequence, "source":kind,
            "local_reported":local_match, "blockers":blockers})
    return {"state":"observed", "candidates":sorted(candidates,key=lambda row:row["sequence"],reverse=True),
            "rollback_authorized":False,"reinstall_authorized":False}


def observe(session, client_id, policy, registry, *, verified_store, now):
    """Run inside the existing read-only transaction and shared store lock."""
    if client_id != machine.CLIENT_ID or policy.target["target_release_id"] != machine.TARGET_ID:
        return _empty("unverified")
    try:
        actual = machine.observe_existing_attempt(session)
        if actual is None or actual.get("deployment_state") != "succeeded":
            return _empty("waiting_installation")
        database = collect_database(session, registry, now=now)
        managed.require(database["database_snapshot_complete"] is True
            and set(database["clients"]) == {client_id}, "Exact test fleet required")
        if database["blockers"]:
            return _empty("waiting_quiescence")
        if database["clients"][client_id] != {
                "release_id":machine.TARGET_ID,"evidence":"durable_installation","online":True}:
            return _empty("waiting_installation")
        pin = survey.fingerprint(registry)
        try:
            survey_id = survey.latest_survey_id(session, source_registry_fingerprint=pin)
            reconciled, reports = survey.collect_authenticated_survey_reports(session, registry, database,
                survey_id=survey_id, source_registry_fingerprint=pin, now=now)
        except (ValueError, RuntimeError, OSError):
            return _empty("waiting_inventory")
        managed.require(reconciled["installed"] == {client_id:machine.TARGET_ID}
            and reconciled["installed_high_water"] == {client_id:policy.target["target_release_sequence"]},
            "Target inventory differs")
        archive = load_reference(registry)
        reference = next(row for row in archive["verified"] if row["snapshot"] == policy.target)
        record = managed.release_record(registry, machine.TARGET_ID)
        trust = signer = None
        try:
            trust = approved_source_trust(record, expected_manifest_sha256=reference["manifest_sha256"])
            signer = signing.configured_public_identity()
        except (ValueError, RuntimeError, OSError):
            pass
        client = session.get(managed.Client, client_id)
        return project(registry, policy, inventory=reports[client_id]["inventory"],
            archive=archive, verified_store=verified_store, ubuntu_version=client.ubuntu_version,
            security=read_release_security_policy(), trust=trust, signer=signer,
            released_sources={kind for kind in ("server","local") if selected.source_enabled(kind)},
            reinstall_released=(reinstall.REINSTALL_PROTOCOL_RELEASED is True and signing.managed_signing_enabled()))
    except (ValueError, RuntimeError, OSError, TypeError, KeyError, StopIteration, AttributeError):
        return _empty("unverified")


def log_summary(report):
    """Bounded diagnostic output: no raw inventory, credentials, or key bytes."""
    if (not isinstance(report, dict) or set(report) != {
            "state","candidates","rollback_authorized","reinstall_authorized"}
            or report["state"] not in STATES or report["rollback_authorized"] is not False
            or report["reinstall_authorized"] is not False
            or not isinstance(report["candidates"],list) or len(report["candidates"]) > 128
            or (report["state"] != "observed" and report["candidates"])):
        raise ValueError("Invalid rollback observation")
    rows = report["candidates"]
    if any(not isinstance(row,dict) or set(row) != {"sequence","source","local_reported","blockers"}
        or type(row["sequence"]) is not int or not 0 < row["sequence"] <= 2147483647
        or row["source"] not in {"server","local"} or type(row["local_reported"]) is not bool
        or not isinstance(row["blockers"],list) or len(row["blockers"]) > len(BLOCKERS)
        or any(not isinstance(b,str) or b not in BLOCKERS for b in row["blockers"])
        for row in rows):
        raise ValueError("Invalid rollback candidate observation")
    if len({row["sequence"] for row in rows}) != len(rows):
        raise ValueError("Duplicate rollback candidate")
    return ";".join(str(row["sequence"])+":"+row["source"]+":"+(",".join(row["blockers"]) or "none")
                    for row in rows) or "none"
