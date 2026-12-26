"""Read the pinned updater sources and exercise the real target receipt check offline."""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
MODULE = "client/release/lib/clientflow_release/transaction.py"
sys.path[:0] = [str(ROOT), str(ROOT / "backend"), str(ROOT / "client/release/lib")]

from service1.clientflow_distribution import matrix, NO_GRANT
from service1.clientflow_distribution_seals import checked_record, review_matrix
from service1.clientflow_managed_release_registry import require


def read_transaction(snapshot, directory):
    if directory is not None:
        source = directory / (str(snapshot["target_release_sequence"]) + ".py")
        require(
            not source.is_symlink() and source.is_file() and source.stat().st_size <= 1024**2,
            "Invalid archived source",
        )
        return source.read_bytes()
    # Full local history only. No network, branch selection or historical import.
    return subprocess.check_output(
        ["git", "--no-replace-objects", "cat-file", "blob", snapshot["source_commit"] + ":" + MODULE],
        cwd=ROOT,
        timeout=15,
        env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": ""},
    )


def inspect_producer(snapshot, raw):
    record = checked_record(snapshot)
    require(hashlib.sha256(raw).hexdigest() == record["transaction_sha256"], "Transaction bytes differ")
    (stage,) = [f for f in ast.parse(raw).body if isinstance(f, ast.FunctionDef) and f.name == "stage_bundle"]
    writes = any(
        isinstance(node, ast.Dict)
        and any(
            isinstance(key, ast.Constant)
            and key.value == "prepared_runtime_sha256"
            and isinstance(val, ast.Name)
            and val.id == "prepared_runtime_sha256"
            for key, val in zip(node.keys, node.values)
        )
        for node in ast.walk(stage)
    )
    require(writes is record["writes_preparation_seal"], "Preparation writer changed")
    return writes


def verify_consumer(target):
    """Synthetic state probes only, with the exact target module and no host operations."""
    path = ROOT / MODULE
    require(
        hashlib.sha256(path.read_bytes()).hexdigest() == checked_record(target)["transaction_sha256"],
        "Use the checked target verifier",
    )
    from clientflow_release import transaction as tx

    require(Path(tx.__file__).resolve() == path, "Unexpected target code")
    rid = target["target_release_id"]
    manifest = {"release_id": rid, "release_sequence": target["target_release_sequence"]}
    with tempfile.TemporaryDirectory() as work:
        layout = tx.Layout(Path(work))
        state = tx._initial_state()
        state["active_release_id"] = rid
        record = {"manifest_sha256": tx._manifest_digest(manifest)}
        state["installed"][rid] = record
        runtime = layout.releases / rid / "runtime"
        runtime.mkdir(parents=True)
        executable = runtime / "fixture"
        executable.write_bytes(b"synthetic preparation input")
        executable.chmod(0o444)
        runtime.chmod(0o555)
        try:

            def check(expected):
                tx.save_state(layout, state)
                before = layout.state_file.read_bytes()
                try:
                    tx._verify_live_runtime_seal(layout, rid, manifest)
                except tx.RuntimeIntegrityError as exc:
                    require(expected is not None and exc.reason == expected, "Unexpected receipt denial")
                else:
                    require(expected is None, "Missing or invalid preparation seal accepted")
                require(layout.state_file.read_bytes() == before, "Verifier mutated the receipt")

            check("seal_missing")
            record["prepared_runtime_sha256"] = "0" * 64
            check("seal_mismatch")
            # This newly created test fixture is never an installed runtime.
            record["prepared_runtime_sha256"] = tx._prepared_runtime_digest(runtime.parent)
            check(None)
        finally:
            runtime.chmod(0o755)
    return ["seal_missing", "seal_mismatch", "matching_fixture_accepted"]


def audit(directory=None):
    plan = matrix()
    status = review_matrix(plan)
    for row in [*plan.sources.values(), plan.target]:
        inspect_producer(row, read_transaction(row, directory))
    return {
        "target": plan.target_id,
        "sources_checked": len(status),
        "verifier_probes": verify_consumer(plan.target),
        "blocked": {k: v for k, v in status.items() if v},
        "counts_as_live": False,
        **NO_GRANT,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--transactions", type=Path, help="Local numbered source files for a shallow clone")
    report = audit(parser.parse_args().transactions)
    print(json.dumps(report, sort_keys=True))
    raise SystemExit(3 if report["blocked"] else 0)
