#!/usr/bin/env python3
"""Read-only, independent GitHub archive evidence. Never publish or prune."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "backend"))

from clientflow_release_format.bundle import verify_bundle_structure  # noqa: E402
from clientflow_release_format.constants import INSTALL_MODE_UPDATE, MAX_BUNDLE_BYTES  # noqa: E402
from scripts.verify_clientflow_github_archive_metadata import verify_release  # noqa: E402
from service1.clientflow_managed_release_registry import load_registry  # noqa: E402

REPOSITORY = "kulvib/display-planiq"
TAG = re.compile(r"clientflow-(\d+\.\d+\.\d+)-([1-9]\d*)-approved-transport")


class ArchiveDenied(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise ArchiveDenied(reason)


def api(endpoint):
    result = subprocess.run(["gh", "api", "--method", "GET", endpoint],
                            capture_output=True, check=True, timeout=60)
    require(len(result.stdout) <= 16 * 1024 * 1024, "API response exceeds bound")
    return json.loads(result.stdout)


def metadata(row, get=api):
    snap, approval = row["snapshot"], row["approval"]
    tag = approval["github_release_tag"]
    match = TAG.fullmatch(tag)
    require(match is not None and match[1] == snap["target_version"]
            and int(match[2]) == snap["target_release_sequence"], "Registry tag identity mismatch")
    prefix = f"repos/{REPOSITORY}"
    release = get(f"{prefix}/releases/tags/{tag}")
    require(release.get("draft") is False, "Release is not published")
    asset = verify_release(release, expected_tag=tag,
        expected_asset_name=f"clientflow-approved-{match[1]}-{match[2]}.tar",
        expected_source_sha=snap["source_commit"], expected_sha256=snap["bundle_sha256"],
        expected_size=snap["bundle_size"])
    release_id = release.get("id")
    require(type(release_id) is int and release_id > 0, "Invalid release API identity")
    ref = get(f"{prefix}/git/ref/tags/{tag}")
    require(ref.get("ref") == f"refs/tags/{tag}"
            and ref.get("object", {}).get("type") == "commit"
            and ref["object"].get("sha") == snap["source_commit"],
            "Actual Git tag differs from registered source")
    run = get(f"{prefix}/actions/runs/{approval['approval_run_id']}")
    require(run.get("id") == approval["approval_run_id"]
            and run.get("head_sha") == snap["source_commit"]
            and run.get("path") == ".github/workflows/release-approve.yml"
            and run.get("event") == "workflow_dispatch"
            and run.get("status") == "completed" and run.get("conclusion") == "success"
            and (run.get("head_repository") or {}).get("full_name") == REPOSITORY,
            "Canonical approval run provenance mismatch")
    return {"github_release_id": release_id, "asset_id": asset["asset_id"],
            "tag": tag, "approval_run_id": approval["approval_run_id"]}


def download(asset_id, destination, expected_size):
    require(type(asset_id) is int and asset_id > 0, "Invalid asset ID")
    require(type(expected_size) is int and 0 < expected_size <= MAX_BUNDLE_BYTES,
            "Invalid asset size")
    # Linux CI: bound downloaded bytes even if the API returns unexpected data.
    # No shell, no user-supplied URL and no credential in arguments or output.
    with destination.open("xb") as stream:
        subprocess.run(["prlimit", f"--fsize={expected_size}:{expected_size}",
            "--", "gh", "api", "--method", "GET",
            "-H", "Accept: application/octet-stream",
            f"repos/{REPOSITORY}/releases/assets/{asset_id}"],
            stdout=stream, stderr=subprocess.PIPE, check=True, timeout=300)
    require(destination.stat().st_size == expected_size, "Downloaded asset size differs")


def verify_download(path, row):
    snap, approval = row["snapshot"], row["approval"]
    manifest, size, digest = verify_bundle_structure(
        path, require_deployable=True, required_install_mode=INSTALL_MODE_UPDATE)
    require((size, digest) == (snap["bundle_size"], snap["bundle_sha256"])
            and manifest.get("release_id") == snap["target_release_id"]
            and manifest.get("version") == snap["target_version"]
            and manifest.get("release_sequence") == snap["target_release_sequence"]
            and manifest.get("source") == {"commit": snap["source_commit"], "dirty": False}
            and manifest.get("release_approval") == {
                "reference": snap["release_approval_reference"],
                "candidate_sha256": snap["release_candidate_sha256"]}
            and manifest.get("fresh_installer", {}).get("sha256") == approval["installer_sha256"],
            "Downloaded TAR differs from approved registration")


def verify_one(row, directory, *, get=api, fetch=download):
    before = metadata(row, get)
    snap = row["snapshot"]
    path = directory / (snap["target_release_id"] + ".tar")
    try:
        fetch(before["asset_id"], path, snap["bundle_size"])
        verify_download(path, row)
        require(metadata(row, get) == before, "Archive identity changed during verification")
        return {**before, "snapshot": dict(snap), "downloaded_bytes_verified": True}
    finally:
        path.unlink(missing_ok=True)


def inventory(registry, get=api):
    """Bounded listing including legacy assets; never interpret absence as deletion authority."""
    known = {row["approval"]["github_release_tag"] for row in registry["releases"]}
    found = set()
    for page in range(1, 11):
        rows = get(f"repos/{REPOSITORY}/releases?per_page=100&page={page}")
        require(isinstance(rows, list) and len(rows) <= 100, "Invalid release page")
        for row in rows:
            require(isinstance(row, dict) and isinstance(row.get("tag_name"), str),
                    "Malformed archive listing")
            tag = row["tag_name"]
            if TAG.fullmatch(tag):
                require(tag not in found, "Duplicate archive tag in listing")
                found.add(tag)
        if len(rows) < 100:
            return {"registered_archive_tags": sorted(found & known),
                    "unclassified_approved_archive_tags": sorted(found - known)}
    raise ArchiveDenied("Archive pagination bound exceeded")


def audit(registry, *, release_ids=None, get=api, fetch=download):
    rows = {r["snapshot"]["target_release_id"]: r for r in registry["releases"]}
    if release_ids is None:
        selected = list(registry["retained_release_ids"])
        from service1.clientflow_qualification_planning import qualification_pending, registered_qualification
        if qualification_pending(registry):
            _, candidate, _ = registered_qualification(registry)
            selected.append(candidate["snapshot"]["target_release_id"])
    else:
        selected = list(release_ids)
    require(1 <= len(selected) <= 12 and len(set(selected)) == len(selected)
            and all(rid in rows for rid in selected), "Unknown or excessive archive selection")
    listing = inventory(registry, get)
    evidence = []
    with tempfile.TemporaryDirectory(prefix="clientflow-archive-audit-") as stage:
        for rid in selected:
            require(rows[rid]["approval"]["github_release_tag"] in listing["registered_archive_tags"],
                    "Selected archive not present in listing")
            evidence.append(verify_one(rows[rid], Path(stage), get=get, fetch=fetch))
    # Bind the evidence to the exact reviewed registry, without calling this a
    # reusable execution token. A subsequent operation must revalidate live state.
    fingerprint = hashlib.sha256(json.dumps(registry, sort_keys=True,
        separators=(",", ":")).encode()).hexdigest()
    return {"mode": "read_only_github_archive_verification",
            "repository": REPOSITORY, "observed_at": datetime.now(timezone.utc).isoformat(),
            "registry_fingerprint": fingerprint, **listing, "verified": evidence,
            "independent_github_bytes_observed": True,
            "independent_database_restore_verified": False,
            "deletion_authorized": False, "publication_authorized": False,
            "promotion_authorized": False, "deployment_authorized": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release-id", action="append",
                        help="Registered release to verify; default: retained releases and pending qualification")
    args = parser.parse_args()
    try:
        result = audit(load_registry(), release_ids=args.release_id)
        print(json.dumps(result, indent=2, sort_keys=True))
        print("PHASE_69_GITHUB_ARCHIVE_BYTES=PASS")
        return 0
    except Exception as exc:
        print("PHASE_69_GITHUB_ARCHIVE_BYTES=STOP:" + type(exc).__name__, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
