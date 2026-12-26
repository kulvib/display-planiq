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

from clientflow_release_format.archive import payload_source_tree_sha256  # noqa: E402
from clientflow_release_format.bundle import open_verified_bundle_structure  # noqa: E402
from clientflow_release_format.constants import INSTALL_MODE_UPDATE, MAX_BUNDLE_BYTES  # noqa: E402
from scripts.verify_clientflow_github_archive_metadata import verify_release  # noqa: E402
from service1.clientflow_managed_release_registry import (  # noqa: E402
    load_registry, validate_registry, release_record, closed_managed_catalog,
    validate_successor_registry,
)
from service1.clientflow_successor_planning import propose_successor  # noqa: E402
from copy import deepcopy

ORDINARY_CANDIDATE_FILE = "backend/service1/clientflow_1255_successor_approval.json"
ORDINARY_CANDIDATE_SHA256 = "18d8cf2183add881b11aadff55adff0db460f73514234cc3b78425cc5f702689"
ORDINARY_CANDIDATE_ID = "clientflow-1.4.5-seq-1255"
NEXT_CANDIDATE_FILE = "backend/service1/clientflow_1256_successor_approval.json"
NEXT_CANDIDATE_SHA256 = "21ac908949617914876a3b2bfd005439e1026cc4f5d346dd8a20649bcb60555b"
NEXT_CANDIDATE_ID = "clientflow-1.4.6-seq-1256"
NEXT_ROTATION_DRAFT_FILE = "backend/service1/clientflow_1256_rotation_review.stage.json"
NEXT_ROTATION_DRAFT_SHA256 = "eea05acf3a79545a8957274e2dd4fba182a1503c5d21f7ff53ed88976c23a005"
NEXT_ROLLBACK_REFERENCE_FILE = "backend/service1/clientflow_1256_rollback_archive_reference.stage.json"
NEXT_ROLLBACK_REFERENCE_SHA256 = "c37e0fb1750c5867cb93da8f834ef368788b4d50273da8d55c8a775f721d7307"
SUCCESSOR_FILE = "backend/service1/clientflow_1254_successor_approval.json"
SUCCESSOR_SHA256 = "60bdbee5048af890443d3a26e20c436803bb9c5e2ed0f2cc8338ef44adddc055"
CURRENT_REGISTRY_SHA256 = "607576b7fa1a10392e7f80886faf9509ead9862210092609b7dc9d52de58b6fa"
HISTORICAL_REGISTRY_FILE = "backend/service1/clientflow_managed_release_registry_1252_closed.stage.json"
CLOSED_CATALOG_FILE = "backend/service1/clientflow_release_catalog_1252_closed.stage.json"
CLOSED_CATALOG_SHA256 = "5637e0c5de50c0310da4a2b4a3af150156a3903c452acdd5da2883e26e968c9c"
INCOMING = "clientflow-1.4.4-seq-1254"
QUALIFICATION = "clientflow-1.4.3-seq-1253"
STABLE = "clientflow-1.4.2-seq-1252"

REPOSITORY = "kulvib/display-planiq"
TAG = re.compile(r"clientflow-(\d+\.\d+\.\d+)-([1-9]\d*)-approved-transport")


class ArchiveDenied(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise ArchiveDenied(reason)


class MissingRun(ArchiveDenied):
    """Only an explicit GitHub run 404, never an unavailable transport."""


def api(endpoint):
    run = re.fullmatch(rf"repos/{REPOSITORY}/actions/runs/([1-9][0-9]*)", endpoint)
    args = ["gh", "api", "--method", "GET"]
    if run:
        args.append("--include")
    result = subprocess.run([*args, endpoint], capture_output=True, check=False, timeout=60)
    data = result.stdout
    require(len(data) <= 16 * 1024 * 1024, "API response exceeds bound")
    if run:
        headers, separator, data = data.replace(b"\r\n", b"\n").partition(b"\n\n")
        status = headers.split(b"\n", 1)[0].split()
        require(separator and len(status) >= 2 and status[0].startswith(b"HTTP/"),
                "Malformed GitHub run response")
        if result.returncode == 1 and status[1] == b"404":
            error = json.loads(data)
            if error.get("message") == "Not Found" and error.get("status") == "404":
                raise MissingRun(int(run[1]))
        require(status[1] == b"200", "GitHub run lookup failed")
    result.check_returncode()
    return json.loads(data)


def reviewed_receipt(row, identity):
    # load_reference validates the digest-pinned review chain against *all*
    # registrations. Neither a missing run nor the supplied row is a receipt.
    from service1.clientflow_rollback_archive_reference import load_reference
    registry = load_registry()
    snap = row["snapshot"]
    registered = release_record(registry, snap["target_release_id"])
    require(registered["snapshot"] == snap and registered["approval"] == row["approval"],
            "Missing approval has no matching registration")
    reference = load_reference(registry)
    proofs = [item for item in reference["verified"] if item["snapshot"] == snap]
    require(len(proofs) == 1 and proofs[0]["downloaded_bytes_verified"] is True
            and all(proofs[0][key] == value for key, value in identity.items()),
            "Archive differs from reviewed byte receipt")
    print(f"REGISTERED_ARCHIVE_RECEIPT={snap['target_release_id']} "
          f"audit={reference['workflow_run_id']} approval={identity['approval_run_id']} "
          "reason=approval_run_404", flush=True)
    return proofs[0]


def metadata(row, get=api, *, approval_workflow_sha=None, _registered_receipts=None):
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
    identity = {"github_release_id": release_id, "asset_id": asset["asset_id"],
                "tag": tag, "approval_run_id": approval["approval_run_id"]}
    try:
        run = get(f"{prefix}/actions/runs/{approval['approval_run_id']}")
    except MissingRun as exc:
        # New approvals and unregistered candidates always require live success.
        if _registered_receipts is None or exc.args != (approval["approval_run_id"],):
            raise
        # A hidden repository or missing Actions permission can also give 404.
        workflow = get(f"{prefix}/actions/workflows/release-approve.yml")
        require(workflow.get("path") == ".github/workflows/release-approve.yml"
                and workflow.get("state") == "active"
                and workflow.get("name") == "Canonical ClientFlow release approval",
                "Cannot confirm access to approval workflow")
        _registered_receipts.append(reviewed_receipt(row, identity))
        return identity
    require(run.get("id") == approval["approval_run_id"]
            and run.get("head_sha") == (approval_workflow_sha or snap["source_commit"])
            and (approval_workflow_sha is None or run.get("head_branch") == "main")
            and run.get("path") == ".github/workflows/release-approve.yml"
            and run.get("event") == "workflow_dispatch"
            and run.get("status") == "completed" and run.get("conclusion") == "success"
            and (run.get("head_repository") or {}).get("full_name") == REPOSITORY,
            "Canonical approval run provenance mismatch")
    return identity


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


def verify_download(path, row, *, inspect=None):
    snap, approval = row["snapshot"], row["approval"]
    manifest, payload, size, digest, handle = open_verified_bundle_structure(
        path, require_deployable=True, required_install_mode=INSTALL_MODE_UPDATE)
    with handle:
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
        source_digest = payload_source_tree_sha256(payload, expected_root=manifest["payload"]["root"])
        manifest_digest = hashlib.sha256(json.dumps(manifest, sort_keys=True,
            separators=(",", ":")).encode()).hexdigest()
        if inspect is not None:
            inspect(row, manifest, payload)
            payload.assert_unchanged()
        return {"source_tree_sha256": source_digest, "manifest_sha256": manifest_digest}


def registered_metadata(row, get=api, *, receipts=None):
    """Use only the exact reviewed dispatch identity for a registered archive."""
    snap = row["snapshot"]
    kwargs = {}
    if snap["target_release_id"] == "clientflow-1.4.7-seq-1257":
        from scripts.verify_clientflow_1257_archive import TARGET, APPROVAL_SHA
        require(snap == TARGET["snapshot"] and row["approval"] == TARGET["approval"],
                "Corrected archive approval differs")
        kwargs["approval_workflow_sha"] = APPROVAL_SHA
    else:
        from service1.clientflow_fleet_review_chain import approval_dispatch_for
        dispatch = approval_dispatch_for(row)
        if dispatch is not None:
            kwargs["approval_workflow_sha"] = dispatch
    return metadata(row, get, _registered_receipts=[] if receipts is None else receipts, **kwargs)


def verify_one(row, directory, *, get=api, fetch=download, inspect=None):
    snap = row["snapshot"]
    receipts = []
    before = registered_metadata(row, get, receipts=receipts)
    path = directory / (snap["target_release_id"] + ".tar")
    try:
        fetch(before["asset_id"], path, snap["bundle_size"])
        evidence = (verify_download(path,row) if inspect is None
                    else verify_download(path,row,inspect=inspect))
        require(registered_metadata(row, get, receipts=receipts) == before,
                "Archive identity changed during verification")
        observed = {**before, **evidence, "snapshot": dict(snap), "downloaded_bytes_verified": True}
        require(all(proof == observed for proof in receipts), "Fresh bytes differ from reviewed receipt")
        return observed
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


def audit(registry, *, release_ids=None, get=api, fetch=download, inspect=None):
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
            kwargs = {"get":get,"fetch":fetch}
            if inspect is not None:
                kwargs["inspect"] = inspect
            evidence.append(verify_one(rows[rid], Path(stage), **kwargs))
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


def pinned_json(root, relative, digest):
    path = root / relative
    require(not path.is_symlink() and path.is_file() and path.stat().st_size <= 2_000_000,
            "Missing reviewed input")
    raw = path.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == digest, "Reviewed input digest changed")
    return json.loads(raw)


def reviewed_1254_archive_registry(root=ROOT):
    """Select the immutable historical review, never a live retention permit.

    Accept only the exact pinned 1254 baseline and exact approved 1255 append.
    A later registry change requires a new review, not a projected subset.
    """
    historical = pinned_json(root, "backend/service1/clientflow_managed_release_registry_1254_closed.stage.json",
                             "096271a727fa6ca20753dc5ce2148b63ca7589a894a6f4aa17230ea6c687f8a5")
    validate_registry(historical)
    expected = deepcopy(historical)
    expected["releases"].append(pinned_json(root, ORDINARY_CANDIDATE_FILE, ORDINARY_CANDIDATE_SHA256))
    expected["transitions"].append({"source_release_id": INCOMING,
        "target_release_id": ORDINARY_CANDIDATE_ID, "revision": 5})
    validate_registry(expected)
    # Accept only the next exact closed rotation of the same immutable
    # records. This remains a historical audit, not a deployment selector.
    closed = deepcopy(expected)
    closed["active"] = {"source_release_id": INCOMING, "target_release_id": ORDINARY_CANDIDATE_ID,
                        "revision": 5, "enabled": False}
    closed["retained_release_ids"] = expected["retained_release_ids"][1:] + [ORDINARY_CANDIDATE_ID]
    from service1.clientflow_managed_release_registry import validate_successor_registry
    validate_successor_registry(expected, closed)
    opened = {**closed, "active": {**closed["active"], "enabled": True}}
    next_closed = propose_next_registry(root, registry=closed)
    from scripts.review_clientflow_1257_correction import is_exact_corrective_successor
    from service1.clientflow_fleet_review_chain import historical_base_for
    actual = historical_base_for(load_registry())
    require(actual in (expected, closed, opened, next_closed)
            or is_exact_corrective_successor(actual, next_closed),
            "Ordinary registration changed historical successor")
    return historical


def review_successor(root=ROOT, *, get=api, fetch=download):
    """Audit real archived bytes first, then derive a NON-authorizing proposal.

    This runs without a production DB or store. The closed control below is a
    reviewed *expected* binding for planning, never an observed live snapshot.
    The active registry must match the independent closed proposal except for
    the separately reviewed enabled rollout flag.
    This routine never changes it or authorizes production rotation.
    """
    current = pinned_json(root, HISTORICAL_REGISTRY_FILE, CURRENT_REGISTRY_SHA256)
    validate_registry(current)
    candidate = pinned_json(root, SUCCESSOR_FILE, SUCCESSOR_SHA256)
    require(candidate["snapshot"]["target_release_id"] == INCOMING, "Wrong successor")
    catalog = pinned_json(root, CLOSED_CATALOG_FILE, CLOSED_CATALOG_SHA256)
    # This proposal reconstructs the historical 1252 -> 1254 review. The live
    # selector may now be the exact closed 1254 standard, but never a widened
    # selector. Its promotion is not certified by this historical byte audit.
    live_catalog_path = root / "backend/service1/clientflow_release_catalog.json"
    require(not live_catalog_path.is_symlink() and live_catalog_path.is_file()
            and live_catalog_path.stat().st_size <= 2_000_000, "Missing live catalogue")
    live_catalog = json.loads(live_catalog_path.read_bytes())
    reviewed_registry = reviewed_1254_archive_registry(root)
    allowed_catalogs = [catalog, closed_managed_catalog(reviewed_registry, INCOMING)]
    # Permit the exact later closed 1255 selector only with the already
    # independently reviewed 1255 append/rotation registry, never an open edge.
    from service1.clientflow_fleet_review_chain import historical_base_for
    deployed = historical_base_for(load_registry())
    if (deployed["active"]["target_release_id"] in (ORDINARY_CANDIDATE_ID, NEXT_CANDIDATE_ID, "clientflow-1.4.7-seq-1257")
            and deployed["active"]["enabled"] is False):
        promoted = pinned_json(root, "backend/service1/clientflow_release_catalog_1255_closed.stage.json", "12a014761926a19b844c4b8f6541cb2b6fd3731ee2517ec38fee5102b006abf4")
        require(promoted == closed_managed_catalog(deployed, ORDINARY_CANDIDATE_ID),
                "Closed 1255 catalogue differs from reviewed registry")
        allowed_catalogs.append(promoted)
    # Check the operator pair against the actual registry, never its reduced
    # historical projection. This audit grants no control or order authority.
    selection_path = "backend/service1/clientflow_closed_selection.json"
    if (root / selection_path).exists() or (root / selection_path).is_symlink():
        decision = pinned_json(root, selection_path, "ad9631668eb7a9895b47ee1ec44d13e523a587abab7e67f418322af88c03e66a")
        selected = pinned_json(root, "backend/service1/clientflow_release_catalog.json",
                               "bcf02e857debbc9279455a1833c50cef897899dc597d933c1da290245d93cf7d")
        actual = load_registry()
        from service1.clientflow_closed_selection import (
            PROMOTED_REGISTRY, SUCCESSOR_REGISTRY, predecessor_promotion,
        )
        from service1.clientflow_rotation_planning import fingerprint
        if fingerprint(actual) == SUCCESSOR_REGISTRY:
            predecessor_promotion(actual, selected, decision)
        else:
            require(fingerprint(actual) == PROMOTED_REGISTRY, "Unreviewed closed registry")
        require(actual["active"]["enabled"] is False
                and selected == live_catalog == closed_managed_catalog(actual, "clientflow-1.4.23-seq-1273"),
                "Closed selection and reviewed registry differ")
    else:
        require(live_catalog in allowed_catalogs, "Live catalogue differs from reviewed closed standards")
    # Catalog and compatibility remain closed; independently verify the
    # candidate plus every prior registration before using any snapshot.
    inventory_registry = deepcopy(current)
    inventory_registry["releases"].append(deepcopy(candidate))
    validate_registry(inventory_registry)
    selected = [row["snapshot"]["target_release_id"] for row in inventory_registry["releases"]]
    result = audit(inventory_registry, release_ids=selected, get=get, fetch=fetch)
    observed = {row["snapshot"]["target_release_id"]: row["snapshot"]
                for row in result["verified"] if row["downloaded_bytes_verified"] is True}
    require(set(observed) == set(selected) and len(result["verified"]) == len(selected),
            "Incomplete independent archive observation")
    stable = release_record(current, STABLE)["snapshot"]
    control = dict(stable_release_id=STABLE, stable_bundle_sha256=stable["bundle_sha256"],
        revision=4, cutover_enabled=False, fleet_open=False, fresh_install_open=False)
    security = json.loads((root / "backend/service1/clientflow_release_security_policy.json").read_bytes())
    # Security policy is not weakened here: require the actual reviewed bytes.
    require(security == {"schema_version": 1, "revision": 1,
        "minimum_safe_release_sequence": 1239, "revoked_release_ids": []},
        "Security policy changed; require new review")
    proposal = propose_successor(current, catalog=catalog, control=control, candidate=candidate,
        certified_sources=[STABLE], security_policy=security, verified_archive=observed,
        archive_pending_qualification=QUALIFICATION)
    require(proposal["registry"]["retained_release_ids"] == [
        "clientflow-1.4.1-seq-1251", STABLE, INCOMING]
        and proposal["archived_qualification_ids"] == [QUALIFICATION],
        "Unexpected successor retention")
    # The immutable historical review and the new live append are separate
    # scopes. A byte audit must not turn either into execution authority.
    actual = reviewed_1254_archive_registry(root)
    require(actual == proposal["registry"], "Historical registry differs from independently reviewed successor")
    return {"mode": "read_only_verified_successor_proposal", "archive": result,
            "proposal": proposal, "expected_control": control,
            "live_control_verified": False, "live_store_verified": False,
            "physical_successor_accepted": False, "rotation_authorized": False,
            "deletion_authorized": False, "deployment_authorized": False}


def review_ordinary_candidate(root=ROOT, *, get=api, fetch=download):
    """Independently verify the approved ordinary candidate before registration.

    The additional record exists only in this temporary review inventory.
    No compatibility edge, order, retention change or recovery authority is
    created by archive verification.
    """
    actual = load_registry()
    reviewed = pinned_json(root, ORDINARY_CANDIDATE_FILE, ORDINARY_CANDIDATE_SHA256)
    require(reviewed["snapshot"]["target_release_id"] == ORDINARY_CANDIDATE_ID,
            "Wrong ordinary candidate identity")
    predecessor = pinned_json(root, SUCCESSOR_FILE, SUCCESSOR_SHA256)
    require(release_record(actual, INCOMING) == predecessor
            and reviewed["release"]["min_current_version"] ==
                reviewed["release"]["max_current_version"] == predecessor["snapshot"]["target_version"],
            "Ordinary candidate predecessor differs")
    inventory_registry = deepcopy(actual)
    registered = [r for r in actual["releases"]
                  if r["snapshot"]["target_release_id"] == ORDINARY_CANDIDATE_ID]
    if registered:
        require(registered == [reviewed], "Registered ordinary approval differs")
    else:
        require(reviewed["snapshot"]["target_release_sequence"] >
                max(r["snapshot"]["target_release_sequence"] for r in actual["releases"]),
                "Ordinary candidate must advance registered sequence")
        inventory_registry["releases"].append(deepcopy(reviewed))
    validate_registry(inventory_registry)
    report = audit(inventory_registry, release_ids=[ORDINARY_CANDIDATE_ID],
                   get=get, fetch=fetch)
    verified = report["verified"]
    require(len(verified) == 1 and verified[0]["snapshot"] == reviewed["snapshot"]
            and verified[0]["downloaded_bytes_verified"] is True,
            "Incomplete ordinary archive observation")
    return {**report, "mode": "read_only_ordinary_candidate_archive",
            "candidate_registered": bool(registered),
            "candidate_record_sha256": ORDINARY_CANDIDATE_SHA256,
            "registry_write_authorized": False, "recovery_authorized": False,
            "rotation_authorized": False}


def propose_next_registry(root=ROOT, *, registry=None):
    """Derive a closed successor proposal without changing the live registry."""
    current = load_registry() if registry is None else deepcopy(registry)
    validate_registry(current)
    predecessor = pinned_json(root, ORDINARY_CANDIDATE_FILE, ORDINARY_CANDIDATE_SHA256)
    candidate = pinned_json(root, NEXT_CANDIDATE_FILE, NEXT_CANDIDATE_SHA256)
    require(current["active"] == {"source_release_id": INCOMING,
        "target_release_id": ORDINARY_CANDIDATE_ID, "revision": 5, "enabled": False}
        and current["retained_release_ids"] == [STABLE, INCOMING, ORDINARY_CANDIDATE_ID]
        and release_record(current, ORDINARY_CANDIDATE_ID) == predecessor,
        "Exact closed 1255 predecessor required")
    require(candidate["snapshot"]["target_release_id"] == NEXT_CANDIDATE_ID
        and candidate["release"]["min_current_version"] ==
            candidate["release"]["max_current_version"] == predecessor["snapshot"]["target_version"]
        and not any(row["snapshot"]["target_release_id"] == NEXT_CANDIDATE_ID
                    for row in current["releases"]), "Unexpected successor identity or scope")
    proposed = deepcopy(current)
    proposed["releases"].append(candidate)
    edge = {"source_release_id": ORDINARY_CANDIDATE_ID,
            "target_release_id": NEXT_CANDIDATE_ID, "revision": 6}
    proposed["transitions"].append(edge)
    proposed["active"] = {**edge, "enabled": False}
    proposed["retained_release_ids"] = [INCOMING, ORDINARY_CANDIDATE_ID, NEXT_CANDIDATE_ID]
    validate_successor_registry(current, proposed)
    require(closed_managed_catalog(current, ORDINARY_CANDIDATE_ID) ==
        closed_managed_catalog(proposed, ORDINARY_CANDIDATE_ID),
        "Closed standard selector must remain unchanged")
    return proposed


def next_review_registry_pair(root=ROOT):
    """The immutable predecessor remains a review input after register cutover."""
    draft = pinned_json(root, NEXT_ROTATION_DRAFT_FILE, NEXT_ROTATION_DRAFT_SHA256)
    current = draft["old_registry"]
    proposed = propose_next_registry(root, registry=current)
    from scripts.review_clientflow_1257_correction import is_exact_corrective_successor
    from service1.clientflow_fleet_review_chain import historical_base_for
    actual = historical_base_for(load_registry())
    require(draft["new_registry"] == proposed and (actual in (current, proposed)
            or is_exact_corrective_successor(actual, proposed)),
            "Runtime registry is outside the exact 1256 review")
    return current, proposed


def review_next_candidate(root=ROOT, *, get=api, fetch=download, dispatch_inputs=None):
    """Verify rotation and archived qualification identities; no live authority or cutover."""
    current, proposed = next_review_registry_pair(root)
    from scripts.review_clientflow_1257_correction import is_exact_corrective_successor
    from service1.clientflow_fleet_review_chain import historical_base_for
    actual = historical_base_for(load_registry())
    registered = actual == proposed or is_exact_corrective_successor(actual, proposed)
    ids = sorted(set(current["retained_release_ids"]) | set(proposed["retained_release_ids"])
                 | set(proposed.get("archived_qualification_ids", [])))
    if dispatch_inputs is None:
        report = audit(proposed, release_ids=ids, get=get, fetch=fetch)
    else:
        from scripts.verify_clientflow_rollback_dispatch import capture, ordinary_ids
        from service1.clientflow_rollback_archive_reference import verify_audit_rows
        require(registered, "Dispatch review requires registered exact 1256")
        selected = sorted(set(ids) | set(ordinary_ids(proposed)))
        dispatch_inputs.mkdir(mode=0o700,parents=False,exist_ok=False)
        report = audit(proposed,release_ids=selected,get=get,fetch=fetch,
            inspect=lambda row,manifest,payload:capture(dispatch_inputs,row,manifest,payload))
        verify_audit_rows(proposed,report,expected_ids=set(selected))
        # Keep the established rotation proof schema and exact historical scope.
        report["verified"] = [row for row in report["verified"]
                              if row["snapshot"]["target_release_id"] in ids]
    verified = report["verified"]
    require(len(verified) == len(ids)
        and {row["snapshot"]["target_release_id"] for row in verified} == set(ids)
        and all(row["downloaded_bytes_verified"] is True
                and row["snapshot"] == release_record(proposed, row["snapshot"]["target_release_id"])["snapshot"]
                for row in verified), "Incomplete next rotation archive evidence")
    return {**report, "mode": "read_only_1256_rotation_archive_review",
            "candidate_registered": registered, "candidate_record_sha256": NEXT_CANDIDATE_SHA256,
            "proposed_registry": proposed, "before": current["retained_release_ids"],
            "after": proposed["retained_release_ids"],
            "registry_write_authorized": False, "rotation_authorized": False,
            "recovery_authorized": False, "deletion_authorized": False,
            "publication_authorized": False, "promotion_authorized": False,
            "deployment_authorized": False, "fresh_install_authorized": False}


def load_next_rotation_draft(root=ROOT):
    """The staged plan contains observed history, never a live activation pin."""
    from service1.clientflow_rotation_planning import fingerprint
    from service1.clientflow_retention_archive_reference import verified_rows
    from service1.clientflow_rollback_archive_reference import load_prior_1255_reference, load_reference
    draft = pinned_json(root, NEXT_ROTATION_DRAFT_FILE, NEXT_ROTATION_DRAFT_SHA256)
    current, proposed = next_review_registry_pair(root)
    require(draft["old_registry"] == current and draft["new_registry"] == proposed
            and draft["activation_enabled"] is False
            and draft.get("rotation_safety_mode") == "artifact_transaction_v1"
            and "activation_backup_review" not in draft, "Next rotation draft must be closed")
    reference = pinned_json(root, NEXT_ROLLBACK_REFERENCE_FILE, NEXT_ROLLBACK_REFERENCE_SHA256)
    expected = verified_rows(proposed, reference["verified"])
    prior = verified_rows(current, load_prior_1255_reference(current)["verified"])
    if load_registry() == proposed:
        require(load_reference(proposed) == reference, "Active rollback archive reference differs")
    require(all(expected[rid] == row for rid, row in prior.items())
            and set(expected) - set(prior) == {NEXT_CANDIDATE_ID}
            and reference["repository"] == REPOSITORY
            and reference["observed_registry_sha256"] == fingerprint(proposed)
            and reference["workflow_run_id"] == draft["archive_evidence"]["run_id"]
            and reference["source_commit"] == draft["archive_evidence"]["source_commit"],
            "Next archive reference must preserve every historical row")
    scope = set(current["retained_release_ids"]) | set(proposed["retained_release_ids"]) | set(proposed.get("archived_qualification_ids", []))
    compact = lambda row: {k: v for k, v in row.items() if k not in {"manifest_sha256", "source_tree_sha256"}}
    require({row["snapshot"]["target_release_id"]: row for row in draft["archive_evidence"]["verified"]}
            == {rid: compact(expected[rid]) for rid in scope},
            "Next draft archive rows differ")
    return draft, reference


def verify_next_rotation_draft_archive(audit_result, root=ROOT):
    """Compare exact independent CI downloads to the staged review/reference."""
    draft, reference = load_next_rotation_draft(root)
    expected = {row["snapshot"]["target_release_id"]: row for row in reference["verified"]}
    ids = {row["snapshot"]["target_release_id"] for row in draft["archive_evidence"]["verified"]}
    rows = audit_result["verified"]
    require(audit_result["repository"] == REPOSITORY
            and audit_result["independent_github_bytes_observed"] is True
            and audit_result["rotation_authorized"] is False
            and audit_result["proposed_registry"] == draft["new_registry"]
            and len(rows) == len(ids)
            and {row["snapshot"]["target_release_id"]: row for row in rows}
                == {rid: expected[rid] for rid in ids},
            "Fresh next rotation archive bytes differ from staged review")
    return {"draft_verified": True, "archive_reference_verified": True,
            "activation_authorized": False}


def review_historical_inventory(root=ROOT, *, get=api, fetch=download):
    """Match the four old local manifests to actual approved archive bytes."""
    from service1.clientflow_historical_inventory import load_historical_inventory
    rows = load_historical_inventory(root / "backend/service1/clientflow_historical_inventory_review.json")
    verified = []
    with tempfile.TemporaryDirectory(prefix="clientflow-historical-audit-") as stage:
        for rid, row in rows.items():
            proof = verify_one(row, Path(stage), get=get, fetch=fetch)
            require(proof["downloaded_bytes_verified"] is True
                    and proof["snapshot"] == row["snapshot"]
                    and proof["manifest_sha256"] == row["manifest_sha256"],
                    "Historical local manifest differs from approved archive")
            verified.append(proof)
    return {"mode": "read_only_historical_inventory_archive",
            "verified": verified, "registry_write_authorized": False,
            "publication_authorized": False, "deployment_authorized": False,
            "rotation_authorized": False, "deletion_authorized": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release-id", action="append",
                        help="Registered release to verify; default: retained releases and pending qualification")
    parser.add_argument("--review-successor", action="store_true",
                        help="Verify actual 1254 and all predecessor archives; derive closed proposal only")
    parser.add_argument("--review-ordinary-candidate", action="store_true",
                        help="Independently verify approved 1255 archive without registering or deploying it")
    parser.add_argument("--review-next-candidate", action="store_true",
                        help="Verify 1256 and all exact rotation archives; derive a closed proposal only")
    parser.add_argument("--review-historical-inventory", action="store_true",
                        help="Verify legacy local manifests against approved GitHub archives")
    parser.add_argument("--dispatch-input-directory",type=Path,
                        help="Capture bounded dispatch inputs from the same verified archives")
    args = parser.parse_args()
    try:
        require(args.dispatch_input_directory is None or args.review_next_candidate,
                "Dispatch inputs require exact next-candidate archive review")
        require(sum(bool(v) for v in (args.review_successor, args.review_ordinary_candidate,
                                      args.review_next_candidate, args.review_historical_inventory, args.release_id)) <= 1,
                "Choose one audit mode")
        if args.review_historical_inventory:
            result = review_historical_inventory()
        elif args.review_next_candidate:
            result = review_next_candidate(dispatch_inputs=args.dispatch_input_directory)
            result["staged_rotation_review"] = verify_next_rotation_draft_archive(result)
        elif args.review_ordinary_candidate:
            result = review_ordinary_candidate()
        elif args.review_successor:
            result = review_successor()
        else:
            result = audit(load_registry(), release_ids=args.release_id)
        if args.review_successor:
            from service1.clientflow_retention_archive_reference import require_fresh_ci_match
            historical_registry = reviewed_1254_archive_registry()
            require_fresh_ci_match(historical_registry, result["archive"])
            from service1.clientflow_rollback_archive_reference import verify_audit_rows
            live = load_registry()
            if any(row["snapshot"]["target_release_id"] == ORDINARY_CANDIDATE_ID for row in live["releases"]):
                verify_audit_rows(live, result["archive"], expected_ids={
                    row["snapshot"]["target_release_id"] for row in historical_registry["releases"]})
        if args.review_ordinary_candidate and result["candidate_registered"]:
            from service1.clientflow_rollback_archive_reference import verify_audit_rows
            verify_audit_rows(load_registry(), result, expected_ids={ORDINARY_CANDIDATE_ID})
        print(json.dumps(result, indent=2, sort_keys=True))
        print("PHASE_69_GITHUB_ARCHIVE_BYTES=PASS")
        if args.review_successor:
            print("PHASE_69_VERIFIED_SUCCESSOR_PROPOSAL=PASS_NOT_AUTHORIZED")
        return 0
    except Exception as exc:
        print("PHASE_69_GITHUB_ARCHIVE_BYTES=STOP:" + type(exc).__name__, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
