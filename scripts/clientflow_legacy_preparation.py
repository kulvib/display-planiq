"""Direct preparation for the four pinned pre-seal predecessors in an isolated lab.

Only the original target transaction writes state. Never derive a replacement
receipt from an existing tree. This module has no install or activation command.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import stat

from service1.clientflow_distribution import matrix, DIGEST
from service1.clientflow_distribution_seals import MISSING, checked_record, review_matrix
from service1.clientflow_managed_release_registry import require
from service1.clientflow_rotation_planning import fingerprint

ROOT = Path(__file__).resolve().parents[1]
ASSISTED = "verified_target_preparation"
NATIVE = "native_preparation"


def preparation(plan, sid):
    reason = review_matrix(plan)[sid]
    require(reason in (None, MISSING), "Unknown preparation constraint")
    return ASSISTED if reason == MISSING else NATIVE


def checked_library(root, snapshot):
    library = root / "release/lib"
    expected = library / "clientflow_release/transaction.py"
    require(
        expected.resolve(strict=True) == expected
        and expected.is_file()
        and expected.stat().st_size <= 1024**2
        and hashlib.sha256(expected.read_bytes()).hexdigest()
        == checked_record(snapshot)["transaction_sha256"],
        "Unexpected transaction implementation",
    )
    return library


def match(record, snapshot):
    require(
        record["version"] == snapshot["target_version"]
        and record["release_sequence"] == snapshot["target_release_sequence"]
        and all(
            record[k] == snapshot[k]
            for k in (
                "bundle_sha256",
                "bundle_size",
                "release_candidate_sha256",
                "source_commit",
                "release_approval_reference",
            )
        ),
        "Release provenance differs",
    )


def context(layout, edge, operation):
    plan = matrix()
    sid = edge["source"]["target_release_id"]
    require(
        fingerprint(edge) == fingerprint(plan.edge(sid)) and preparation(plan, sid) == ASSISTED,
        "Not a reviewed legacy edge",
    )
    if layout.root == Path("/"):
        from scripts.clientflow_distribution_guest import isolated_request

        require(isolated_request()["edge"] == edge, "Missing isolated lab request")
    else:
        require(
            os.geteuid() != 0
            and layout.root.is_absolute()
            and layout.root.resolve(strict=True) == layout.root
            and layout.root.stat().st_uid == os.geteuid()
            and not layout.root.stat().st_mode & 0o077,
            "Unsafe test layout",
        )
    library = checked_library(ROOT / "client", plan.target)
    from clientflow_release import transaction as tx

    require(
        Path(tx.__file__).resolve() == library / "clientflow_release/transaction.py",
        "Wrong preparation interpreter",
    )
    coordinator = layout.path("/var/lib/clientflow/install-coordinator")
    require(
        tx.install_coordinator.snapshot(root=coordinator)
        == dict(schema_version=1, owner="update_clientflow", operation_id=operation),
        "Wrong operation binding",
    )
    state = tx.load_state(layout)
    require(
        tx._read_active_release_id(layout) == state["active_release_id"] == sid
        and state["activation_intent"] is None
        and state.get("retention_intent") is None,
        "Source busy or changed",
    )
    match(state["installed"][sid], edge["source"])
    checked_library(layout.releases / sid, edge["source"])
    return tx, state


def verify(layout, edge, operation):
    tx, state = context(layout, edge, operation)
    target = edge["target"]
    tid = target["target_release_id"]
    record = state["installed"][tid]
    match(record, target)
    require(
        state["staged_release_id"] == tid
        and state["highest_release_sequence"] == target["target_release_sequence"]
        and DIGEST.fullmatch(record.get("prepared_runtime_sha256", "")),
        "Missing target preparation",
    )
    root = layout.releases / tid
    checked_library(root, target)
    manifest = tx.load_secure_json(
        root / "release-manifest.json", max_bytes=8 * 1024**2, forbidden_mode_bits=0o022
    )
    tx._verify_live_runtime_seal(layout, tid, manifest)
    return record["prepared_runtime_sha256"]


def prepare(layout, edge, operation, artifact):
    tx, before = context(layout, edge, operation)
    source, target = edge["source"], edge["target"]
    sid, tid = source["target_release_id"], target["target_release_id"]
    info = artifact.lstat()
    require(
        stat.S_ISREG(info.st_mode)
        and info.st_nlink == 1
        and info.st_size == target["bundle_size"]
        and not info.st_mode & 0o022
        and before["highest_release_sequence"] == source["target_release_sequence"]
        and before["staged_release_id"] is None
        and tid not in before["installed"]
        and not os.path.lexists(layout.releases / tid),
        "Fresh preparation required",
    )
    result = tx.stage_bundle(
        artifact, layout=layout, release_id=tid, expected_bundle_sha256=target["bundle_sha256"]
    )
    require(
        result["status"] == "staged"
        and tx.load_state(layout)["installed"][sid] == before["installed"][sid],
        "Unexpected preparation result",
    )
    return verify(layout, edge, operation)


# This entry point receives no checkout paths or host control. The caller first
# verifies the entire retained TAR and extracts it to a new private directory.
_ARTIFACT_WORKER = """
from pathlib import Path
import json, os, sys
library, root, artifact, operation, encoded = sys.argv[1:]
if os.geteuid()==0 or Path(root)==Path("/") or Path(root).resolve()!=Path(root):
    raise RuntimeError("Not a disposable layout")
sys.path.insert(0,library)
from clientflow_release import transaction as tx, bundle, runtime_prepare
from clientflow_release_format import constants
for module in (tx,bundle,runtime_prepare,constants):
    if not Path(module.__file__).resolve().is_relative_to(Path(library)):
        raise RuntimeError("Non-archive preparation module")
layout=tx.Layout(Path(root))
source,target=json.loads(encoded)
state=tx.load_state(layout)
rid=target["target_release_id"]
if (tx.install_coordinator.snapshot(root=layout.path("/var/lib/clientflow/install-coordinator")) !=
        dict(schema_version=1,owner="update_clientflow",operation_id=operation)
        or state["active_release_id"]!=source["target_release_id"]
        or state["highest_release_sequence"]!=source["target_release_sequence"]
        or state["staged_release_id"] is not None or rid in state["installed"]
        or os.path.lexists(layout.releases/rid)):
    raise RuntimeError("Changed original stage boundary")
result=tx.stage_bundle(Path(artifact),layout=layout,release_id=rid,
                       expected_bundle_sha256=target["bundle_sha256"])
if result["status"]!="staged":
    raise RuntimeError("Unexpected stage result")
"""


def prepare_from_artifact(layout, edge, operation, artifact):
    """Non-host exercise of delivery from the reviewed target's own release library."""
    import subprocess
    import sys
    import tempfile
    import json

    require(os.geteuid() != 0 and layout.root != Path("/"), "Disposable preparation only")
    tx, before = context(layout, edge, operation)
    source, target = edge["source"], edge["target"]
    metadata = artifact.lstat()
    require(
        stat.S_ISREG(metadata.st_mode)
        and metadata.st_nlink == 1
        and not metadata.st_mode & 0o022
        and metadata.st_size == target["bundle_size"]
        and artifact.resolve(strict=True) == artifact,
        "Untrusted bootstrap archive",
    )
    manifest, payload, size, digest, handle = tx.open_verified_bundle(
        artifact, require_deployable=True, required_install_mode=tx.INSTALL_MODE_UPDATE
    )
    with handle, tempfile.TemporaryDirectory(dir=layout.root) as tmp:
        require(
            (size, digest, manifest["release_id"])
            == (target["bundle_size"], target["bundle_sha256"], target["target_release_id"]),
            "Bootstrap archive differs",
        )
        root = tx.extract_verified_payload(
            payload, Path(tmp) / "media", expected_root=manifest["payload"]["root"]
        )
        payload.assert_unchanged()
        library = checked_library(root, target)
        subprocess.run(
            [
                sys.executable,
                "-IB",
                "-c",
                _ARTIFACT_WORKER,
                str(library),
                str(layout.root),
                str(artifact),
                operation,
                json.dumps([source, target]),
            ],
            cwd=tmp,
            stdin=subprocess.DEVNULL,
            timeout=360,
            check=True,
            env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "PIP_NO_INDEX": "1"},
        )
        payload.assert_unchanged()
    sid = source["target_release_id"]
    require(tx.load_state(layout)["installed"][sid] == before["installed"][sid], "Predecessor changed")
    return verify(layout, edge, operation)
