"""Exercise the pinned pre-seal handoff with approved bytes on an unprivileged runner."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "backend"), str(ROOT / "client/release/lib")]
from scripts import clientflow_approved_direct as approved
from scripts import clientflow_legacy_preparation as bridge
from service1.clientflow_distribution import matrix, NO_GRANT
from service1.clientflow_managed_release_registry import require
from clientflow_release import transaction as tx

# Import only the library extracted from the approved historical TAR. The
# synthetic active link is set up before the target exists. No receipt edits.
HISTORICAL = """
from pathlib import Path
import json, os, sys
library, directory, archive, encoded, mode = sys.argv[1:]
sys.path.insert(0, library)
from clientflow_release import transaction
layout = transaction.Layout(Path(directory))
snap = json.loads(encoded)
rid = snap["target_release_id"]
if (os.geteuid() == 0 or layout.root == Path("/") or not layout.root.is_absolute()
        or Path(transaction.__file__).resolve() != Path(library) / "clientflow_release/transaction.py"):
    raise RuntimeError("Unexpected historical context")
def stage(digest):
    return transaction.stage_bundle(Path(archive), layout=layout, release_id=rid,
                                    expected_bundle_sha256=digest)["status"]
if mode == "fixture":
    if stage(snap["bundle_sha256"]) != "staged":
        raise RuntimeError("Source staging failed")
    state = transaction.load_state(layout)
    state["active_release_id"] = rid
    state["staged_release_id"] = None
    layout.active.symlink_to("releases/" + rid)
    transaction.save_state(layout, state)
elif mode == "resume":
    before = layout.state_file.read_bytes()
    try:
        stage("0"*64)
    except transaction.TransactionError:
        pass
    else:
        raise RuntimeError("Unexpected digest acceptance")
    if layout.state_file.read_bytes() != before:
        raise RuntimeError("Denial mutated state")
    for _ in range(2):
        if stage(snap["bundle_sha256"]) != "already_staged":
            raise RuntimeError("Historical handoff failed")
else:
    raise RuntimeError("Unexpected test")
"""


def exercise(archive, final, edge):
    source, target = edge["source"], edge["target"]
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="") as directory:
        layout = tx.Layout(Path(directory))
        manifest, payload, size, digest, handle = tx.open_verified_bundle(archive)
        with handle:
            require(
                (size, digest) == (source["bundle_size"], source["bundle_sha256"]), "Source identity changed"
            )
            root = tx.extract_verified_payload(
                payload, layout.root / "source", expected_root=manifest["payload"]["root"]
            )
            payload.assert_unchanged()
        library = bridge.checked_library(root, source)
        tx.prepare_runtime(root, manifest)

        def historical(mode, path, snapshot):
            subprocess.run(
                [
                    str(root / "runtime/bin/python"),
                    "-I",
                    "-B",
                    "-c",
                    HISTORICAL,
                    str(library),
                    directory,
                    str(path.absolute()),
                    json.dumps(snapshot),
                    mode,
                ],
                cwd=directory,
                timeout=360,
                check=True,
                stdin=subprocess.DEVNULL,
                env={
                    "PATH": "/usr/bin:/bin",
                    "LANG": "C.UTF-8",
                    "PIP_CONFIG_FILE": os.devnull,
                    "PIP_NO_INDEX": "1",
                },
            )

        try:
            historical("fixture", archive, source)
            operation = str(uuid.uuid4())
            binding = dict(
                root=layout.path("/var/lib/clientflow/install-coordinator"),
                owner="update_clientflow",
                operation_id=operation,
            )
            tx.install_coordinator.claim(**binding)
            original = bridge.prepare(layout, edge, operation, final)
            records = tx.load_state(layout)["installed"]
            historical("resume", final, target)
            require(
                bridge.verify(layout, edge, operation) == original
                and tx.load_state(layout)["installed"] == records,
                "Receipt changed on resume",
            )
            # A post-stage change must be rejected by the real 1273 verifier.
            saved = layout.state_file.read_bytes()
            runtime = layout.releases / target["target_release_id"] / "runtime"
            runtime.chmod(0o755)
            (runtime / "negative-control").write_bytes(b"synthetic extra file")
            (runtime / "negative-control").chmod(0o444)
            runtime.chmod(0o555)
            try:
                bridge.verify(layout, edge, operation)
            except tx.RuntimeIntegrityError as exc:
                require(
                    exc.reason == "seal_mismatch" and layout.state_file.read_bytes() == saved,
                    "Wrong integrity failure or receipt mutation",
                )
            else:
                raise RuntimeError("Changed test runtime accepted")
            tx.install_coordinator.release(**binding)
        finally:
            # Remove only this disposable, non-root fixture, including sealed directories.
            for path, _, _ in os.walk(directory, followlinks=False):
                os.chmod(path, 0o700)


def run(mode, directory, sources):
    require(os.geteuid() != 0, "Unprivileged runner required")
    plan = matrix()
    rows, refs, binding = approved.scope()
    require(
        binding["target"] == plan.target and set(binding["sources"]) == set(plan.sources),
        "Approved inventory differs",
    )
    if mode == "download":
        approved.fetch(directory, rows[-1:], refs)
        return
    require(
        sources
        and not any(
            os.environ.get(key) for key in ("GH_TOKEN", "GITHUB_TOKEN", "CLIENTFLOW_ARCHIVE_READ_TOKEN")
        ),
        "Credential-free offline replay required",
    )
    final = approved.historical.path_for(directory, rows[-1])
    approved.verify_file(final, rows[-1], refs[plan.target_id])
    selected = [s for s in plan.sources if bridge.preparation(plan, s) == bridge.ASSISTED]
    require(len(selected) == 4, "Legacy scope changed")
    for row in rows[:-1]:
        sid = row["snapshot"]["target_release_id"]
        if sid in selected:
            archive = approved.historical.path_for(sources, row)
            approved.verify_file(archive, row, refs[sid])
            exercise(archive, final, plan.edge(sid))
            print("LEGACY_PREPARATION_HANDOFF=PASS source=" + sid, flush=True)
    print(
        json.dumps(
            dict(
                prepared=selected,
                target=plan.target_id,
                counts_as_live=False,
                direct_forward_certified=False,
                **NO_GRANT,
            )
        )
    )


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["download", "replay"])
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--sources", type=Path)
    args = parser.parse_args()
    run(args.mode, args.directory, args.sources)
