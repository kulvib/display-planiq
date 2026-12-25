#!/usr/bin/env python3
"""Replay every approved archive against the FINAL approved TAR on disposable Linux.

Download and execution are separate steps. No credentials, real service manager
or client settings are supplied to historical code. This is one layer of proof.
"""
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "backend"), str(ROOT / "scripts"),
                str(ROOT / "client/release/lib")]

from scripts import verify_clientflow_direct_candidate as historical
from scripts.verify_clientflow_managed_archive import download, registered_metadata, verify_download
from service1.clientflow_fleet_review_chain import reviewed_entry_for
from service1.clientflow_managed_release_registry import load_registry, release_record, require
from service1.clientflow_release_security_policy import read_release_security_policy
from service1.clientflow_rotation_planning import fingerprint

CHECKS = (
    "staging_transaction_verified", "idempotency_verified", "wrong_hash_denied",
    "predecessor_preserved", "high_water_verified", "isolated_activation_transaction_verified",
    "isolated_automatic_recovery_verified", "wrong_activation_authority_denied",
    "simulated_health_boundary_order_verified", "identity_fixture_preserved",
    "historical_failure_journal_verified",
)


def scope():
    registry = load_registry()
    entry = reviewed_entry_for(fingerprint(registry))
    active = registry["active"]
    target = active["target_release_id"]
    security = read_release_security_policy()
    require(active["enabled"] is False and entry["review"]["registry_draft"] == registry
            and entry["review"]["incoming"] == release_record(registry, target)["snapshot"],
            "Unreviewed or open transition")
    sources = [r["snapshot"]["target_release_id"] for r in entry["predecessor"]["releases"]
               if r["snapshot"]["target_release_id"] not in registry["archived_qualification_ids"]]
    edges = [e for e in registry["transitions"] if e["revision"] == active["revision"]]
    require(sources and len(edges) == len(set(sources)) == len(sources)
            and all(e["target_release_id"] == target for e in edges)
            and set(sources) == {e["source_release_id"] for e in edges},
            "Incomplete direct upgrade coverage")
    refs = {r["snapshot"]["target_release_id"]: r for r in entry["reference"]["verified"]}
    rows = [release_record(registry, rid) for rid in [*sources, target]]
    for row in rows:
        snap = row["snapshot"]
        rid = snap["target_release_id"]
        require(snap == refs[rid]["snapshot"] and row["release"]["status"] == "supported"
                and rid not in security["revoked_release_ids"]
                and snap["target_release_sequence"] >= security["minimum_safe_release_sequence"],
                "Unsupported or revoked archive")
    binding = {"protocol": "isolated-dpop-runtime-v2", "registry_sha256": fingerprint(registry), "security_sha256": fingerprint(security),
               "review_sha256": entry["evidence_sha256"], "revision": active["revision"],
               "target": rows[-1]["snapshot"], "sources": sources}
    return rows, refs, binding


def verify_file(path, row, reference):
    require(path.is_file() and not path.is_symlink() and path.stat().st_nlink == 1,
            "Expected one regular archive")
    actual = verify_download(path, row)
    require(actual == {k: reference[k] for k in ("manifest_sha256", "source_tree_sha256")}
            and row["snapshot"] == reference["snapshot"], "Archive content changed")


def fetch(directory, rows, refs):
    directory.mkdir(mode=0o700, exist_ok=False)
    for row in rows:
        snap = row["snapshot"]
        reference = refs[snap["target_release_id"]]
        before = registered_metadata(row)
        require(all(reference[k] == v for k, v in before.items()), "Archive metadata changed")
        path = historical.path_for(directory, row)
        download(before["asset_id"], path, snap["bundle_size"])
        verify_file(path, row, reference)
        require(registered_metadata(row) == before, "Archive replaced during download")


def expected_pair(source, target):
    seq = source["target_release_sequence"]
    return {"source_release_id": source["target_release_id"],
            "candidate_sha256": target["release_candidate_sha256"],
            "test_bundle_sha256": target["bundle_sha256"],
            "unsigned_stage_denied": False, "historical_runtime_seal_present": seq >= 1255,
            "historical_health_error_type": "TransactionError" if seq in (1250, 1251, 1252)
            else "HealthCheckError", **dict.fromkeys(CHECKS, True),
            "activation_verified": False, "direct_forward_certified": False}


def exercise(archive, final, source, target):
    # The historic program also rejects an incorrect digest and activation
    # authority, checks high-water after recovery, and re-stages the same TAR.
    from scripts.clientflow_isolated_authority import authority
    with (tempfile.TemporaryDirectory(prefix="cf-", dir="/tmp") as workdir,
          tempfile.TemporaryDirectory(prefix="", dir="/tmp") as layout):
        work = Path(workdir)
        contract = {"release_id": target["target_release_id"],
                    "release_sequence": target["target_release_sequence"],
                    "source_commit": target["source_commit"],
                    "candidate_sha256": target["release_candidate_sha256"],
                    "test_bundle_sha256": target["bundle_sha256"],
                    "test_reference": target["release_approval_reference"]}
        require(max(historical.ordinary_stage_shebang_length(Path(layout), s["target_release_id"])
                    for s in (source, target)) <= 127, "Test path crosses shebang boundary")
        manifest, payload, size, digest, handle = historical.open_verified_bundle(archive)
        with handle:
            require((size, digest) == (source["bundle_size"], source["bundle_sha256"]),
                    "Source inode identity changed")
            root = historical.extract_verified_payload(payload, work / "src",
                expected_root=manifest["payload"]["root"])
            payload.assert_unchanged()
        historical.prepare_runtime(root, manifest)
        with authority(work, source, target, final) as (exchange, settings):
            contract["isolated"] = dict(helper=str(ROOT / "scripts/clientflow_isolated_client.py"),
                target=target, operations=exchange.operations, binding=exchange.binding, settings=settings)
            result = subprocess.run([str(root / "runtime/bin/python"), "-I", "-B", "-c",
                historical.STAGING_CODE, str(root / "release/lib"), str(archive), "", str(final),
                layout, json.dumps(source), json.dumps(contract)], cwd=work, timeout=900,
                env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1",
                     "PIP_CONFIG_FILE": os.devnull,
                     "PIP_NO_INDEX": "1"}, capture_output=True, text=True, check=False)
        require(result.returncode == 0, "Historical approved transaction failed")
        marker = "HISTORICAL_STAGING_EVIDENCE="
        lines = [s[len(marker):] for s in result.stdout.splitlines() if s.startswith(marker)]
        require(len(lines) == 1 and fingerprint(json.loads(lines[0])) ==
                fingerprint(expected_pair(source, target)), "Approved transaction proof differs")
        marker = "ISOLATED_RUNTIME_PROBES="
        probes = [json.loads(s[len(marker):]) for s in result.stdout.splitlines() if s.startswith(marker)]
        expected = [{"release": item["target_release_id"], "healthy": healthy}
                    for item, healthy in ((target, False), (source, True), (target, True))]
        require(fingerprint(probes) == fingerprint([expected]), "Active process health history differs")
        return {"source": source, "approved_bundle_sha256": target["bundle_sha256"],
                "historical_transaction": json.loads(lines[0]), "authenticated": exchange.evidence(),
                "runtime_probes": probes[0]}


def replay(directory, rows, refs, binding):
    require(not directory.is_symlink() and directory.is_dir()
            and set(directory.iterdir()) == {historical.path_for(directory, r) for r in rows},
            "Archive inventory differs")
    final = historical.path_for(directory, rows[-1])
    target = binding["target"]
    verify_file(final, rows[-1], refs[target["target_release_id"]])
    pairs = []
    failures = []
    for row in rows[:-1]:
        source = row["snapshot"]
        sid = source["target_release_id"]
        archive = historical.path_for(directory, row)
        try:
            verify_file(archive, row, refs[sid])
            pair = exercise(archive, final, source, target)
            pairs.append(pair)
            print("APPROVED_DIRECT_REPLAY=PASS source=" + sid, flush=True)
        except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
            failures.append(sid)
            print("APPROVED_DIRECT_REPLAY=FAILED source=" + sid + " type=" + type(exc).__name__, flush=True)
    verify_file(final, rows[-1], refs[target["target_release_id"]])
    require(not failures and [p["source"]["target_release_id"] for p in pairs] == binding["sources"],
            "Missing approved transaction")
    require(len({p["authenticated"]["credential_sha256"] for p in pairs}) == len(pairs)
            and len({p["authenticated"]["journal_sha256"] for p in pairs}) == len(pairs),
            "Repeated archive evidence")
    return {"schema_version": 2, "isolated_authenticated_count": len(pairs), "binding": binding, "pairs": pairs, "host_health_is_simulated": True,
            "direct_forward_certified": False, "promotion_authorized": False, "deployment_authorized": False}


def main():
    require(sys.argv[1:] in (["--download"], ["--replay"]) and os.geteuid() != 0
            and platform.system() == "Linux" and platform.machine() == "x86_64"
            and os.environ.get("GITHUB_REPOSITORY") == historical.REPOSITORY
            and os.environ.get("GITHUB_REF") == "refs/heads/main", "Unexpected replay scope")
    sha = os.environ["GITHUB_SHA"]
    require(historical.SHA.fullmatch(sha) and subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip() == sha, "Wrong checkout")
    temp = Path(os.environ["RUNNER_TEMP"]).resolve(strict=True)
    directory = temp / "approved-direct"
    rows, refs, binding = scope()
    if sys.argv[1] == "--download":
        fetch(directory, rows, refs)
        return
    require(not os.environ.get("GITHUB_TOKEN") and not os.environ.get("GH_TOKEN"),
            "Historical execution cannot use GitHub credentials")
    import secrets
    os.environ.update(SECRET_KEY=secrets.token_urlsafe(48), DATABASE_URL="sqlite://",
                      ENVIRONMENT="development", HLS_BASE_DIR=str(temp / "isolated-hls"))
    report = replay(directory, rows, refs, binding)
    report.update(runtime_commit=sha, run_id=int(os.environ["GITHUB_RUN_ID"]),
                  run_attempt=int(os.environ["GITHUB_RUN_ATTEMPT"]))
    with (temp / "approved-direct.json").open("x", encoding="utf-8") as out:
        json.dump(report, out, sort_keys=True, allow_nan=False)
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
        print("binding=" + fingerprint(binding), file=out)


if __name__ == "__main__":
    main()
