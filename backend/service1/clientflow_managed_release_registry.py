"""Reviewed, immutable ClientFlow release registrations.

The source-controlled manifest records approved bytes, explicit compatibility
edges and retained artifacts. It does not activate a catalog, grant fresh
install, or create orders. Historical transition registrations are append-only.
"""
from __future__ import annotations

from copy import deepcopy
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re

REGISTRY_PATH = Path(__file__).with_name("clientflow_managed_release_registry.json")
REGISTRY_SHA256 = "d65b7c949babdf5fe659439f355859383d0e91136cffc6d5abc80483a9f4a527"
_SHA = re.compile(r"[0-9a-f]{64}")
_COMMIT = re.compile(r"[0-9a-f]{40}")
_VERSION = re.compile(r"(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)")
_SNAPSHOT_KEYS = frozenset({
    "target_release_id", "target_version", "target_release_sequence",
    "bundle_sha256", "bundle_size", "release_approval_reference",
    "release_candidate_sha256", "source_commit",
})


class RegistryDenied(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise RegistryDenied(reason)


def _version(value):
    require(isinstance(value, str) and _VERSION.fullmatch(value), "Ugyldig releaseversion")
    return tuple(map(int, value.split(".")))


def validate_registry(document):
    base_keys = {"schema_version", "active", "retained_release_ids", "releases", "transitions"}
    require(isinstance(document, dict) and set(document) in (
        base_keys, base_keys | {"archived_qualification_ids"}
    ) and type(document["schema_version"]) is int and document["schema_version"] == 1,
        "Ugyldigt release-register")
    rows = document["releases"]
    require(isinstance(rows, list) and 1 <= len(rows) <= 500, "Ugyldig registerstørrelse")
    ids, versions, sequences = {}, set(), set()
    for row in rows:
        require(isinstance(row, dict) and set(row) == {"snapshot", "release", "approval"},
                "Ugyldig release-registrering")
        snap, release, approval = row["snapshot"], row["release"], row["approval"]
        require(isinstance(snap, dict) and set(snap) == _SNAPSHOT_KEYS
                and isinstance(release, dict) and isinstance(approval, dict), "Ugyldig releasebinding")
        version, seq, rid = snap["target_version"], snap["target_release_sequence"], snap["target_release_id"]
        _version(version)
        require(type(seq) is int and seq > 0 and rid == f"clientflow-{version}-seq-{seq}"
                and rid not in ids and version not in versions and seq not in sequences, "Tvetydig releaseidentitet")
        require(all(isinstance(snap[k], str) and _SHA.fullmatch(snap[k])
                    for k in ("bundle_sha256", "release_candidate_sha256"))
                and isinstance(snap["source_commit"], str) and _COMMIT.fullmatch(snap["source_commit"])
                and type(snap["bundle_size"]) is int and snap["bundle_size"] > 0
                and isinstance(snap["release_approval_reference"], str)
                and 0 < len(snap["release_approval_reference"]) <= 200, "Ugyldigt artifact-bevis")
        require(release.get("release_id") == release.get("revision") == rid
                and release.get("version") == version and type(release.get("release_sequence")) is int
                and release["release_sequence"] == seq
                and release.get("artifact_type") == "runtime_release"
                and release.get("install_modes") == ["in_place_update"]
                and release.get("installable") is False and release.get("update_allowed") is True
                and release.get("rollback_allowed") is False
                and release.get("requires_explicit_downgrade") is False
                and release.get("requires_reboot") is True, "Ugyldig update-only-politik")
        minimum = _version(release.get("min_current_version"))
        maximum = _version(release.get("max_current_version"))
        require(minimum <= maximum < _version(version), "Ugyldig fremadrettet kompatibilitet")
        ubuntu = release.get("ubuntu_compatibility")
        require(isinstance(ubuntu, dict) and ubuntu.get("policy") == "ubuntu-desktop-lts-minimum"
                and ubuntu.get("requires_platform_preflight") is True
                and ubuntu.get("architecture") == "amd64" and ubuntu.get("desktop") == "gnome"
                and ubuntu.get("display_stack") == "wayland"
                and isinstance(ubuntu.get("certified_versions"), list)
                and bool(ubuntu["certified_versions"])
                and all(isinstance(v, str) and re.fullmatch(r"\d{2}\.04", v) for v in ubuntu["certified_versions"]),
                "Ugyldig platformscertificering")
        require(set(approval) == {"approval_run_id", "github_release_tag", "installer_sha256"}
                and type(approval["approval_run_id"]) is int and approval["approval_run_id"] > 0
                and isinstance(approval["github_release_tag"], str)
                and bool(approval["github_release_tag"])
                and isinstance(approval["installer_sha256"], str)
                and _SHA.fullmatch(approval["installer_sha256"]), "Ugyldig godkendelse")
        ids[rid] = row
        versions.add(version)
        sequences.add(seq)
    retained = document["retained_release_ids"]
    require(isinstance(retained, list) and 1 <= len(retained) <= 3
            and all(isinstance(rid, str) and rid in ids for rid in retained)
            and len(set(retained)) == len(retained), "Ugyldig lagerretention")
    edges = document["transitions"]
    require(isinstance(edges, list) and 1 <= len(edges) <= 1000, "Ugyldige releaseovergange")
    keys = set()
    for edge in edges:
        require(isinstance(edge, dict) and set(edge) == {
            "source_release_id", "target_release_id", "revision"
        }, "Ugyldig releaseovergang")
        source, target, revision = edge["source_release_id"], edge["target_release_id"], edge["revision"]
        require(isinstance(source, str) and source in ids and isinstance(target, str) and target in ids
                and type(revision) is int and revision > 0, "Ukendt overgang")
        src, dst = ids[source]["snapshot"], ids[target]["snapshot"]
        release = ids[target]["release"]
        require(src["target_release_sequence"] < dst["target_release_sequence"]
                and _version(release["min_current_version"]) <= _version(src["target_version"])
                <= _version(release["max_current_version"]), "Ikke certificeret releaseovergang")
        key = (source, target, revision)
        require(key not in keys, "Dubleret releaseovergang")
        keys.add(key)
    active = document["active"]
    require(isinstance(active, dict) and set(active) == {
        "source_release_id", "target_release_id", "revision", "enabled"
    } and type(active["enabled"]) is bool and type(active["revision"]) is int
        and isinstance(active["source_release_id"], str) and isinstance(active["target_release_id"], str)
        and (active["source_release_id"], active["target_release_id"], active["revision"]) in keys
        and {active["source_release_id"], active["target_release_id"]} <= set(retained), "Aktiv overgang mangler")
    # Explicit reviewed disposition only. Never infer archive-only status from
    # a release sequence or a historical rollback. The current registry without
    # this field keeps its original exact schema and behavior.
    archived = document.get("archived_qualification_ids", [])
    require(isinstance(archived, list)
            and all(isinstance(rid, str) and rid in ids for rid in archived)
            and len(archived) == len(set(archived))
            and not set(archived) & set(retained), "Invalid archived qualification inventory")
    for rid in archived:
        require(any(target == rid for _, target, _ in keys)
                and not any(source == rid for source, _, _ in keys),
                "Archive-only qualification cannot be an update source")
    # The catalog's primary source and target remain publication pins. Other
    # explicitly certified sources are installed identities, not package pins.
    return document


@lru_cache(maxsize=1)
def _load():
    require(not REGISTRY_PATH.is_symlink() and REGISTRY_PATH.is_file()
            and REGISTRY_PATH.stat().st_size <= 2_000_000, "Release-register mangler")
    raw = REGISTRY_PATH.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == REGISTRY_SHA256, "Release-register matcher ikke godkendte bytes")
    return validate_registry(json.loads(raw))


def load_registry():
    return deepcopy(_load())


def release_record(document, release_id):
    rows = [row for row in document["releases"] if row["snapshot"]["target_release_id"] == release_id]
    require(len(rows) == 1, "Entydig registreret release mangler")
    return deepcopy(rows[0])


def transition_record(document, *, source, target, revision):
    require(type(revision) is int and {"source_release_id": source, "target_release_id": target,
            "revision": revision} in document["transitions"], "Historisk releaseovergang mangler")
    return release_record(document, source), release_record(document, target)


def validate_successor_registry(previous, proposed):
    """Pure review gate: preserve all old evidence across future promotion."""
    validate_registry(previous)
    validate_registry(proposed)
    for row in previous["releases"]:
        require(release_record(proposed, row["snapshot"]["target_release_id"]) == row,
                "Historisk godkendelse må ikke ændres")
    require(all(edge in proposed["transitions"] for edge in previous["transitions"]),
            "Historisk releaseovergang må ikke fjernes")
    require(proposed["active"]["revision"] > previous["active"]["revision"],
            "Ny registerrevision kræves")
    require(proposed["active"]["enabled"] is False, "Promoveringsforslag skal være lukket")
    old_archived = set(previous.get("archived_qualification_ids", []))
    new_archived = set(proposed.get("archived_qualification_ids", []))
    require(old_archived <= new_archived, "Archived qualification disposition is immutable")
    added = new_archived - old_archived
    from .clientflow_qualification_planning import pending_qualification_edges
    pending = pending_qualification_edges(previous)
    # A successor may retain the exact pending candidate, or explicitly
    # archive it instead. Never silently lose a pending qualification edge.
    if pending:
        require(len(pending) == 1, "Ambiguous pending qualification")
        pending_id = pending[0]["target_release_id"]
        incoming = proposed["active"]["target_release_id"]
        require((incoming == pending_id and not added)
                or (incoming != pending_id and added == {pending_id}),
                "Pending qualification disposition required")
    else:
        require(not added, "Only a pending qualification may be archived")
    return proposed


def closed_managed_catalog(document, stable_release_id):
    """Generate a closed selector, not fresh-install or update authority.

    Only a registered managed target or the current registered predecessor can
    be the closed standard. Old physical artifacts are not public selectors.
    """
    validate_registry(document)
    active = document["active"]
    require(stable_release_id in {active["source_release_id"], active["target_release_id"]}
            and stable_release_id in document["retained_release_ids"],
            "Standardrelease er ikke registreret og retained")
    record = release_record(document, stable_release_id)
    snap = record["snapshot"]
    require(snap["target_release_sequence"] >= 1252, "Historisk katalog kræver original adapter")
    release = {**record["release"], "status": "stable", "client_version": snap["target_version"],
               "installable": False, "update_allowed": False}
    return {"manifest_schema": 4, "channel": "canonical-release-catalog",
            "managed_closed_standard": True, "catalog_sequence": snap["target_release_sequence"],
            "latest_stable": snap["target_version"], "default_install_version": None,
            "retention_policy": {"max_selectable_versions": 1, "max_installable_versions": 0,
                                 "keep_blocked_metadata": False},
            "releases": [release]}


def validate_closed_managed_catalog(document, catalog):
    require(isinstance(catalog, dict) and isinstance(catalog.get("releases"), list)
            and len(catalog["releases"]) == 1 and isinstance(catalog["releases"][0], dict),
            "Ugyldigt managed standardkatalog")
    expected = closed_managed_catalog(document, catalog["releases"][0].get("release_id"))
    # Canonical JSON comparison also distinguishes true from 1.
    require(json.dumps(catalog, sort_keys=True) == json.dumps(expected, sort_keys=True),
            "Managed standardkatalog matcher ikke release-register")
    return release_record(document, expected["releases"][0]["release_id"])["snapshot"]


def require_closed_managed_binding(document, catalog, control):
    snapshot = validate_closed_managed_catalog(document, catalog)
    active = document["active"]
    source_bound = snapshot["target_release_id"] == active["source_release_id"]
    expected_revision = active["revision"] if source_bound else active["revision"] + 1
    require(source_bound or active["enabled"] is False,
            "Ny standard kræver lukket udrulningspolitik")
    require(control.get("stable_release_id") == snapshot["target_release_id"]
            and control.get("stable_bundle_sha256") == snapshot["bundle_sha256"]
            and type(control.get("revision")) is int and control["revision"] == expected_revision
            and all(control.get(flag) is False for flag in ("cutover_enabled", "fleet_open", "fresh_install_open")),
            "Managed standardbinding matcher ikke katalog")
    return snapshot


def closed_promotion_mode(document, catalog, control):
    """Recognize the exact Git-reviewed target catalog before/after DB rebind.

    Pending is *not* an active standard binding or update authority.
    """
    snapshot = validate_closed_managed_catalog(document, catalog)
    active = document["active"]
    require(active["enabled"] is False
            and snapshot["target_release_id"] == active["target_release_id"],
            "Promovering kræver lukket målkatalog")
    source = release_record(document, active["source_release_id"])["snapshot"]
    require(all(control.get(flag) is False for flag in (
        "cutover_enabled", "fleet_open", "fresh_install_open"))
        and type(control.get("revision")) is int, "Releaseporte er ikke lukkede")
    if (control.get("stable_release_id") == source["target_release_id"]
            and control.get("stable_bundle_sha256") == source["bundle_sha256"]
            and control["revision"] == active["revision"]):
        return "pending"
    require_closed_managed_binding(document, catalog, control)
    return "bound"


def plan_closed_promotion(document, control, acceptance, *, now):
    """Pure proposal, never changes the live catalog, DB or artifact store."""
    from .clientflow_release_governance_policy import require_approved_physical_evidence
    validate_registry(document)
    active = document["active"]
    source, target = transition_record(document, source=active["source_release_id"],
        target=active["target_release_id"], revision=active["revision"])
    src, dst = source["snapshot"], target["snapshot"]
    require(active["enabled"] is False and control.get("stable_release_id") == src["target_release_id"]
            and control.get("stable_bundle_sha256") == src["bundle_sha256"]
            and type(control.get("revision")) is int and control["revision"] == active["revision"]
            and all(control.get(flag) is False for flag in ("cutover_enabled", "fleet_open", "fresh_install_open")),
            "Promovering kræver lukket eksakt forgænger")
    require_approved_physical_evidence(acceptance=acceptance, release_id=dst["target_release_id"],
        bundle_sha256=dst["bundle_sha256"], now=now, allow_self_approval=True)
    require(acceptance["evidence"].get("observed_version") == dst["target_version"],
            "Fysisk accept matcher ikke målversion")
    catalog = closed_managed_catalog(document, dst["target_release_id"])
    proposed_control = {"stable_release_id": dst["target_release_id"],
        "stable_bundle_sha256": dst["bundle_sha256"], "revision": active["revision"] + 1,
        "cutover_enabled": False, "fleet_open": False, "fresh_install_open": False}
    require_closed_managed_binding(document, catalog, proposed_control)
    return {"catalog": catalog, "control": proposed_control,
            "physical_acceptance_id": acceptance.get("id"), "requires_live_dependency_review": True,
            "requires_verified_artifact_store": True, "mutation_authorized": False,
            "deployment_authorized": False, "fresh_install_authorized": False}
