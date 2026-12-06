"""Version-neutral unsigned candidate admission for reviewed managed releases.

Historical source gates remain immutable. A future candidate uses the exact
reviewed predecessor and all ordinary archive registrations; it acquires no
approval, installation, promotion or rollback authority.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
# Use trusted verifier modules, never execute a separately checked-out
# candidate repository's backend code in the audit process.
for location in (str(ROOT), str(ROOT / "backend")):
    if location not in sys.path:
        sys.path.insert(0, location)

REGISTRY = "backend/service1/clientflow_managed_release_registry.json"
CATALOG = "backend/service1/clientflow_release_catalog.json"
POLICY = "backend/service1/clientflow_release_security_policy.json"
INPUT = "client/release/release-input.json"
RUNTIME_LOCK = "client/release/runtime-platform-inputs.lock.json"
VERSION = re.compile(r"(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\Z")
RID = re.compile(r"clientflow-(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)-seq-[1-9]\d*\Z")
FIRST_GENERAL_SEQUENCE = 1260


def require(ok, message):
    if not ok:
        raise ValueError(message)


def document(repo, relative, limit=2_000_000):
    path = repo / relative
    require(not path.is_symlink() and path.is_file()
            and 0 < path.stat().st_size <= limit, "Missing or unsafe source document")

    def unique(pairs):
        data = {}
        for key, value in pairs:
            require(key not in data, "Duplicate source document field")
            data[key] = value
        return data

    def nonfinite(_):
        raise ValueError("Nonfinite source document value")

    data = json.loads(path.read_bytes(), object_pairs_hook=unique, parse_constant=nonfinite)
    require(isinstance(data, dict), "Invalid source document")
    return data


def identity(repo):
    path = repo / "client/VERSION"
    require(path.is_file() and not path.is_symlink() and 0 < path.stat().st_size <= 128,
            "Missing candidate version")
    version = path.read_text(encoding="ascii").strip()
    inputs = document(repo, INPUT, 4096)
    require(VERSION.fullmatch(version) and type(inputs.get("schema_version")) is int
            and inputs["schema_version"] == 1 and type(inputs.get("release_sequence")) is int
            and inputs["release_sequence"] > 0, "Invalid release input")
    return version, inputs


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def reviewed_predecessor(repo):
    from service1.clientflow_managed_release_registry import validate_registry
    from service1.clientflow_fleet_review_chain import reviewed_chain
    from service1.clientflow_qualification_planning import qualification_pending
    from service1.clientflow_rollback_archive_reference import load_reference

    observed = validate_registry(document(repo, REGISTRY))
    # Exact full reviewed registry, not merely a matching version or list of
    # artifacts. This also permits immutable historical replay after promotion.
    matches = [entry["review"]["registry_draft"] for entry in reviewed_chain()
               if canonical(entry["review"]["registry_draft"]) == canonical(observed)]
    require(len(matches) == 1, "Unreviewed predecessor registry")
    registry = matches[0]
    active = registry["active"]
    require(active["enabled"] is False and len(registry["retained_release_ids"]) == 3
            and not qualification_pending(registry), "Predecessor is not a closed three-package baseline")
    highest = max(registry["releases"], key=lambda row: row["snapshot"]["target_release_sequence"])
    require(highest["snapshot"]["target_release_id"] == active["target_release_id"],
            "Unreconciled predecessor high-water")
    reference = load_reference(registry)
    refs = {row["snapshot"]["target_release_id"]: row for row in reference["verified"]}
    require(len(refs) == len(registry["releases"]), "Incomplete reviewed archive scope")
    return registry, refs


def closed_catalog(repo, registry):
    from service1.clientflow_managed_release_registry import validate_closed_managed_catalog

    return validate_closed_managed_catalog(registry, document(repo, CATALOG))


def general_candidate(repo):
    version, inputs = identity(repo)
    sequence = inputs["release_sequence"]
    require(sequence >= FIRST_GENERAL_SEQUENCE, "Historical identity requires its original gate")
    registry, refs = reviewed_predecessor(repo)
    closed_catalog(repo, registry)
    rows = registry["releases"]
    require(sequence == max(row["snapshot"]["target_release_sequence"] for row in rows) + 1
            and all(tuple(map(int, version.split("."))) >
                    tuple(map(int, row["snapshot"]["target_version"].split("."))) for row in rows),
            "Candidate version and sequence must advance reviewed high-water")
    rid = f"clientflow-{version}-seq-{sequence}"
    lock = repo / f"backend/service1/clientflow_{sequence}_successor_approval.json"
    require(not lock.exists() and not lock.is_symlink(), "Candidate approval identity already registered")
    runtime = document(repo, RUNTIME_LOCK)
    require(set(inputs) == {"schema_version", "release_sequence", "minimum_ubuntu_lts",
                            "architecture", "runtime_python"}
            and inputs["minimum_ubuntu_lts"] == "26.04" and inputs["architecture"] == "amd64"
            and runtime.get("architecture") == inputs["architecture"]
            and isinstance(inputs["runtime_python"], str) and VERSION.fullmatch(inputs["runtime_python"])
            and runtime.get("runtime_python") == inputs["runtime_python"],
            "Candidate platform input contract changed")
    policy = document(repo, POLICY, 16384)
    revoked = policy.get("revoked_release_ids")
    require(set(policy) == {"schema_version", "revision", "minimum_safe_release_sequence",
                            "revoked_release_ids"}
            and type(policy["schema_version"]) is int and policy["schema_version"] == 1
            and type(policy["revision"]) is int and policy["revision"] > 0
            and type(policy["minimum_safe_release_sequence"]) is int
            and policy["minimum_safe_release_sequence"] > 0
            and isinstance(revoked, list) and len(revoked) <= 200
            and all(isinstance(value, str) and RID.fullmatch(value) for value in revoked)
            and len(set(revoked)) == len(revoked), "Invalid central release security policy")
    archived = set(registry.get("archived_qualification_ids", []))
    ordinary = [row for row in rows if row["snapshot"]["target_release_id"] not in archived]
    # Do not silently drop an ordinary source after a security change. A
    # separate reviewed support-disposition change must precede that build.
    require(rid not in revoked and sequence >= policy["minimum_safe_release_sequence"]
            and bool(ordinary) and all(row["release"]["status"] == "supported"
                and row["snapshot"]["target_release_id"] in refs
                and row["snapshot"]["target_release_id"] not in revoked
                and row["snapshot"]["target_release_sequence"] >= policy["minimum_safe_release_sequence"]
                for row in ordinary), "Ordinary source scope conflicts with security policy")
    return registry, sorted(ordinary, key=lambda row: row["snapshot"]["target_release_sequence"]), refs
