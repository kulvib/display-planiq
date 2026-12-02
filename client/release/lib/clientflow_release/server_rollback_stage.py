"""Isolated Server rollback reconstruction from exact approved bytes.

No release-state mutation, publication, activation, high-water change or
authorization. The caller must own the operation and must later publish
through a durable, signed installation transaction. A temporary candidate
is removed on every normal exit; interrupted-process cleanup is a separate
durable recovery responsibility, not an implicit installation.
"""
from contextlib import contextmanager
import os
from pathlib import Path
import tempfile

from . import transaction as txn
from .filesystem import atomic_write_json
from .local_retention import _bounded_source_tree, _digest, _trusted, _tree, require


@contextmanager
def prepare_server_candidate(transport, operation, *, private_workspace):
    doc = operation["request"]
    require(doc.get("schema_version") == 2 and doc.get("installation_source") == "server"
            and doc.get("rollback_authorized") is False
            and operation["request_sha256"] == _digest(doc),
            "Server rollback preparation binding differs")
    target = doc["target"]
    owner = os.geteuid()
    workspace = Path(private_workspace)
    _trusted(workspace, owner=owner, directory=True, private=True)
    with tempfile.TemporaryDirectory(prefix="server-rollback-", dir=workspace) as directory:
        root = Path(directory)
        bundle = root / "approved.tar"
        with bundle.open("xb") as output:
            os.fchmod(output.fileno(), 0o600)
            size, digest = transport.download_rollback_artifact(operation, output)
        require(size == target["bundle_size"] and digest == target["bundle_sha256"],
                "Server rollback download identity differs")
        manifest, payload, bundle_size, bundle_sha, handle = txn.open_verified_bundle(bundle,
            require_deployable=True, required_install_mode=txn.INSTALL_MODE_UPDATE)
        try:
            provenance = txn._manifest_provenance(manifest, bundle_size=bundle_size, bundle_sha256=bundle_sha)
            snapshot = {"target_release_id": manifest["release_id"], "target_version": manifest["version"],
                "target_release_sequence": manifest["release_sequence"], **provenance}
            require(snapshot == target and txn._manifest_digest(manifest) == doc["target_manifest_sha256"],
                    "Server rollback manifest differs")
            candidate = txn.extract_verified_payload(payload, root / "payload",
                expected_root=manifest["payload"]["root"])
            payload.assert_unchanged()
            txn._validate_release_tree(candidate, manifest)
            require(_bounded_source_tree(candidate) == doc["target_source_tree_sha256"],
                    "Server rollback source tree differs")
            txn.prepare_runtime(candidate, manifest)
            atomic_write_json(candidate / "release-manifest.json", manifest, mode=0o444)
            txn._validate_prepared_release_tree(candidate, manifest)
            txn._make_immutable(candidate)
            _tree(candidate, owner=owner, device=root.lstat().st_dev)
            require(_bounded_source_tree(candidate) == doc["target_source_tree_sha256"],
                    "Server rollback prepared source tree differs")
            record = {"version": manifest["version"], "release_sequence": manifest["release_sequence"],
                "manifest_sha256": txn._manifest_digest(manifest), **provenance,
                "prepared_runtime_sha256": txn._prepared_runtime_digest(candidate)}
            yield candidate, record
        finally:
            handle.close()
