"""Ephemeral PR compatibility exercise. No publish, production keys or artifact handoff."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "backend")]
from scripts import clientflow_general_candidate_contract as contract
from scripts import clientflow_lab_reboot as lab
from scripts import materialize_clientflow_runtime_inputs as inputs
from scripts import verify_clientflow_direct_candidate as historical
from service1.clientflow_managed_release_registry import require


def partition(plan, rows, lane):
    # Reuse the media already fetched for this lane. Only one lane needs
    # to replay the current target as a predecessor of the PR candidate.
    expected = {**plan.sources, plan.target_id: plan.target}
    by_id = {row["snapshot"]["target_release_id"]: row for row in rows}
    require(
        len(by_id) == len(rows)
        and lab.fingerprint({k: row["snapshot"] for k, row in by_id.items()}) == lab.fingerprint(expected),
        "Candidate sources differ from the full verified archive inventory",
    )
    selected = lab.sources(plan, lane)
    if lane == lab.LANES - 1:
        selected.append(plan.target_id)
    return [by_id[sid] for sid in selected]


def locked_inputs(archive, snapshot, work):
    # Recover only hash-locked files from the verified predecessor. Never
    # copy its product wheel, installed runtime, updater or installer.
    manifest, payload, size, digest, handle = historical.open_verified_bundle(archive)
    with handle:
        require(
            (size, digest) == (snapshot["bundle_size"], snapshot["bundle_sha256"])
            and manifest["release_id"] == snapshot["target_release_id"],
            "Wrong base media",
        )
        extracted = historical.extract_verified_payload(
            payload, work / "base", expected_root=manifest["payload"]["root"]
        )
        payload.assert_unchanged()
    _, locked = inputs._load_lock(ROOT / contract.RUNTIME_LOCK)
    source = extracted / "runtime-inputs"
    result = work / "inputs"
    result.mkdir()
    for name, info in locked.items():
        relative = inputs._member_path(name, info)
        item = source / relative
        require(
            item.resolve(strict=True) == item
            and item.is_file()
            and inputs._sha256_file(item) == (info["size"], info["sha256"]),
            "Platform input changed",
        )
        dest = result / relative
        dest.parent.mkdir(exist_ok=True)
        dest.write_bytes(item.read_bytes())
    return result


def build(work, archive, plan, commit, version, sequence, *, fixture_repo=None):
    repo = fixture_repo or ROOT
    runtime = locked_inputs(archive, plan.target, work)
    out = work / "out"
    subprocess.run(
        [
            sys.executable,
            "-B",
            "scripts/build_clientflow_release.py",
            "--runtime-inputs",
            str(runtime),
            "--output-dir",
            str(out),
        ],
        cwd=repo,
        check=True,
        timeout=300,
        env=dict(
            os.environ,
            PIP_NO_INDEX="1",
            PIP_DISABLE_PIP_VERSION_CHECK="1",
            SOURCE_DATE_EPOCH=subprocess.check_output(
                ["git", "show", "-s", "--format=%ct", "HEAD"], cwd=ROOT, text=True
            ).strip(),
        ),
    )
    rid = f"clientflow-{version}-seq-{sequence}"
    candidate = out / (rid + "-candidate.tar")
    installer = out / f"clientflow-installer-{version}.pyz"
    digest = historical.sha256_file(candidate)[1]
    reference = ("CI-TEST-ONLY/SIGNED/" if fixture_repo else "CI-TEST-ONLY/PR/") + rid
    bundle = work / "CI-TEST-ONLY.tar"
    manifest = historical.approve_bundle(
        candidate,
        bundle,
        approval_reference=reference,
        expected_candidate_sha256=digest,
        expected_installer_sha256=historical.sha256_file(installer)[1],
        expected_source_commit=commit,
    )
    require(
        manifest["release_id"] == rid
        and manifest["release_sequence"] == sequence
        and manifest["version"] == version,
        "Unexpected test target",
    )
    size, sha = historical.sha256_file(bundle)
    target = dict(
        release_id=rid,
        release_sequence=sequence,
        source_commit=commit,
        candidate_sha256=digest,
        test_reference=reference,
        test_bundle_sha256=sha,
    )
    snapshot = dict(
        target_release_id=rid,
        target_release_sequence=sequence,
        target_version=version,
        source_commit=commit,
        release_candidate_sha256=digest,
        release_approval_reference=reference,
        bundle_size=size,
        bundle_sha256=sha,
    )
    return candidate, installer, bundle, target, snapshot


# Import the PYZ in a clean interpreter, before any checkout libraries.
FRESH = r"""
import json, os, sys, tempfile
from pathlib import Path
package, bundle, repo = map(Path, sys.argv[1:])
sys.path[:0] = [str(package), str(repo), str(repo / "backend")]
from scripts import clientflow_lab_install as lab
from scripts.clientflow_isolated_client import runtime_health
lab.require(os.geteuid() != 0 and Path(lab.cli.__file__) == package / "clientflow_release/cli.py",
            "Wrong installer")
snapshot = json.load(sys.stdin)
with tempfile.TemporaryDirectory(dir="/tmp", prefix="") as tmp:
    work = Path(tmp)
    layout = lab.tx.Layout(work / "clean")
    layout.root.mkdir(mode=0o700)
    lab.install(layout, snapshot, bundle, work, runtime_health)
    print(lab.verify_installed(layout, snapshot, runtime_health))
"""


def server_preparation(archive, reference, source):
    """Use a file-backed transport to exercise reconstruction, never publication."""
    from clientflow_release import transaction as tx
    from clientflow_release.local_retention import _digest
    from clientflow_release.server_rollback_stage import prepare_server_candidate
    from scripts.clientflow_legacy_preparation import match

    target = lab.matrix().target
    require(
        reference["snapshot"] == target and reference["downloaded_bytes_verified"] is True,
        "Unverified rollback reference",
    )
    lab.domains.check_edge(lab.matrix(), dict(source=target, target=source))
    doc = dict(
        schema_version=2,
        installation_source="server",
        rollback_authorized=False,
        source=source,
        target=target,
        target_manifest_sha256=reference["manifest_sha256"],
        target_source_tree_sha256=reference["source_tree_sha256"],
    )
    operation = dict(request=doc, request_sha256=_digest(doc))

    class Media:
        def download_rollback_artifact(self, request, output):
            require(request == operation, "Unexpected rollback request")
            with archive.open("rb") as stream:
                shutil.copyfileobj(stream, output)
            return historical.sha256_file(archive)

    with tempfile.TemporaryDirectory(dir="/tmp", prefix="") as workspace:
        with prepare_server_candidate(Media(), operation, private_workspace=workspace) as (root, record):
            match(record, target)
            seal = tx._verify_prepared_runtime_seal(root, record)
        require(not list(Path(workspace).iterdir()), "Server candidate left behind")
    return dict(
        request_sha256=operation["request_sha256"],
        source=source["target_release_id"],
        source_bundle_sha256=source["bundle_sha256"],
        target=target["target_release_id"],
        manifest_sha256=doc["target_manifest_sha256"],
        source_tree_sha256=doc["target_source_tree_sha256"],
        prepared_runtime_sha256=seal,
        transport="offline",
        rollback_authorized=False,
        activated=False,
    )


def replay(directory, lane):
    plan = lab.matrix()
    version, spec = contract.identity(ROOT)
    sequence = spec["release_sequence"]
    if (version, sequence) == (plan.target["target_version"], plan.target["target_release_sequence"]):
        print("No new PR source identity. Archive reboot only.")
        return
    _, rows, refs = contract.general_candidate(ROOT)
    selected = partition(plan, rows, lane)
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    require(
        commit == os.environ["GITHUB_SHA"] and os.environ["GITHUB_EVENT_NAME"] == "pull_request",
        "Wrong review source",
    )
    media = directory / "media"
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        candidate, installer, bundle, target, snapshot = build(
            Path(tmp), media / (plan.target_id + ".tar"), plan, commit, version, sequence
        )
        if lane in (0, 1):
            (chrome,) = (bundle.parent / "inputs").rglob("google-chrome-stable_*.deb")
            lab.graphics.prepare(directory, directory / lab.IMAGE, chrome)
        if lane == 2:
            # One extra NIC-less VM on a five-source lane, inside envelope lifetime.
            lab.service_guest(directory, snapshot, bundle, refs[plan.target_id])
        fresh = None
        if lane == lab.LANES - 1:
            from scripts import clientflow_lab_cycle

            lab.service_guest(directory, snapshot, bundle, refs[plan.target_id], fresh=True)
            clientflow_lab_cycle.run(media, refs, commit, snapshot, build, plan)
            rollback = server_preparation(media / (plan.target_id + ".tar"), refs[plan.target_id], snapshot)
            print("PR_ROLLBACK_PREPARATION=" + json.dumps(rollback, sort_keys=True), flush=True)
            fresh = subprocess.check_output(
                [sys.executable, "-IB", "-c", FRESH, str(installer), str(bundle), str(ROOT)],
                input=json.dumps(snapshot),
                text=True,
                timeout=360,
                env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "PIP_NO_INDEX": "1"},
            ).strip()
            require(lab.DIGEST.fullmatch(fresh), "Missing packaged fresh-install observation")
        cases = []
        for row in selected:
            sid = row["snapshot"]["target_release_id"]
            pair = historical.evaluate_one(
                row,
                refs[sid],
                historical.path_for(media, row),
                candidate,
                target["release_id"],
                target["candidate_sha256"],
                test_bundle=bundle,
                test_target=target,
            )
            print("PR_ARCHIVE_PAIR=" + json.dumps(pair, sort_keys=True), flush=True)
            require(
                pair["status"] == "PASS" and pair["source_release_id"] == sid,
                "PR compatibility failed for " + sid,
            )
            cases.append(sid)
    require(not os.path.lexists(tmp), "Test envelope was not destroyed")
    print(
        "PR_CANDIDATE_LANE="
        + json.dumps(
            dict(
                lane=lane,
                target=target,
                sources=cases,
                fresh_install_sha256=fresh,
                host_health_simulated=True,
                canonical_build=False,
                approval_authorized=False,
                **lab.DENIALS,
            ),
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    require(
        os.geteuid() != 0
        and not any(
            os.environ.get(k) for k in ("GH_TOKEN", "GITHUB_TOKEN", "CLIENTFLOW_ARCHIVE_READ_TOKEN")
        ),
        "Unsafe review environment",
    )
    root = Path(sys.argv[1])
    lab.vm.check_directory(root)
    replay(root, int(sys.argv[2]))
