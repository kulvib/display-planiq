#!/usr/bin/env python3
"""Resolve a reviewed immutable transport or a deterministic reconstruction.

Only exact source bytes are authority. A proposal from a PR is not a
release grant. The canonical build still checks source/CI and materializes
all locked members after this bounded preflight.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import tempfile
from urllib.parse import urlparse

from fetch_clientflow_runtime_inputs import MAX_BYTES, fetch
from prepare_clientflow_runtime_input_transport import prepare_transport

ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / "client/release/runtime-platform-inputs.lock.json"
BINDING = ROOT / "client/release/automatic-build-transport.json"
SHA = re.compile(r"[0-9a-f]{40}\Z")
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
VERSION = re.compile(r"[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}-[1-9][0-9]{0,5}\Z")
LEGACY = {"schema_version", "platform_lock_sha256", "runtime_inputs_url",
          "runtime_inputs_sha256", "verified_build_run_id"}
RECIPE = {"schema_version", "platform_lock_sha256", "base_runtime_inputs_url",
          "base_runtime_inputs_sha256", "runtime_inputs_sha256", "runtime_inputs_size",
          "review_source_commit", "review_observation_run_id"}


def matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _unique(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate_transport_field")
        value[key] = item
    return value


def _document(path):
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= 1_000_000:
        raise ValueError("unsafe_transport_binding")
    raw = path.read_bytes()
    value = json.loads(raw, object_pairs_hook=_unique)
    if not isinstance(value, dict):
        raise ValueError("invalid_transport_binding")
    return raw, value


def _canonical_url(url, repository):
    if not isinstance(url, str):
        raise ValueError("invalid_transport_binding")
    parsed = urlparse(url)
    prefix = f"/{repository}/releases/download/"
    if (parsed.scheme != "https" or parsed.netloc != "github.com"
            or not parsed.path.startswith(prefix) or parsed.params or parsed.query or parsed.fragment
            or not re.fullmatch(r"runtime-inputs-([0-9]+)-([0-9a-f]{40})-transport/"
                                r"clientflow-runtime-inputs-python-[0-9.]+-amd64-\1-\2\.tar",
                                parsed.path[len(prefix):])):
        raise ValueError("invalid_transport_binding")


def _platform(lock):
    rows = lock.get("platform_artifacts")
    if (lock.get("schema_version") != 1 or lock.get("architecture") != "amd64"
            or not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict)):
        raise ValueError("invalid_chrome_recipe_lock")
    row = rows[0]
    version = row.get("version")
    filename = f"google-chrome-stable_{version}_amd64.deb"
    if (set(row) != {"file", "package", "version", "architecture", "size", "sha256"}
            or row["package"] != "google-chrome-stable" or row["architecture"] != "amd64"
            or not matches(VERSION, version) or row["file"] != filename
            or not matches(DIGEST, row["sha256"])
            or type(row["size"]) is not int or not 0 < row["size"] <= 256 * 1024 * 1024):
        raise ValueError("invalid_chrome_recipe_lock")
    return filename, "https://dl.google.com/linux/chrome/deb/pool/main/g/google-chrome-stable/" + filename


def read_binding(lock_path, binding_path, repository):
    lock_raw, lock = _document(lock_path)
    _, record = _document(binding_path)
    if record.get("platform_lock_sha256") != hashlib.sha256(lock_raw).hexdigest():
        raise ValueError("transport_lock_changed")
    version = record.get("schema_version")
    if type(version) is not int or version not in (1, 2):
        raise ValueError("invalid_transport_binding")
    if not matches(DIGEST, record.get("runtime_inputs_sha256")):
        raise ValueError("invalid_transport_binding")
    if version == 1:
        if (set(record) != LEGACY or type(record["verified_build_run_id"]) is not int
                or record["verified_build_run_id"] <= 0):
            raise ValueError("invalid_transport_binding")
        url, digest = record["runtime_inputs_url"], record["runtime_inputs_sha256"]
        _canonical_url(url, repository)
        return {"mode": "direct", "request_url": url, "result_sha256": digest,
                "base_url": url, "base_sha256": digest}
    if (set(record) != RECIPE or not matches(DIGEST, record.get("base_runtime_inputs_sha256"))
            or not matches(SHA, record.get("review_source_commit"))
            or type(record["review_observation_run_id"]) is not int or record["review_observation_run_id"] <= 0
            or type(record["runtime_inputs_size"]) is not int or not 0 < record["runtime_inputs_size"] <= MAX_BYTES):
        raise ValueError("invalid_transport_binding")
    url = record["base_runtime_inputs_url"]
    _canonical_url(url, repository)
    name, platform_url = _platform(lock)
    return {"mode": "reconstruct", "request_url": url, "result_sha256": record["runtime_inputs_sha256"],
            "base_url": url, "base_sha256": record["base_runtime_inputs_sha256"],
            "result_size": record["runtime_inputs_size"], "platform_urls": {name: platform_url}}


def candidate_binding(lock_path, base, size, digest, source_commit, run_id):
    raw, lock = _document(lock_path)
    _platform(lock)
    if (not matches(SHA, source_commit) or type(run_id) is not int or run_id <= 0
            or type(size) is not int or not 0 < size <= MAX_BYTES or not matches(DIGEST, digest)):
        raise ValueError("invalid_candidate_transport_observation")
    return {"schema_version": 2, "platform_lock_sha256": hashlib.sha256(raw).hexdigest(),
            "base_runtime_inputs_url": base["base_url"],
            "base_runtime_inputs_sha256": base["base_sha256"],
            "runtime_inputs_sha256": digest, "runtime_inputs_size": size,
            "review_source_commit": source_commit, "review_observation_run_id": run_id}


def materialize_transport(lock_path, binding_path, repository, url, expected_sha256, output):
    # Historical direct builds may have explicitly chosen a different
    # transport URL: the canonical fetch and subsequent locked materializer
    # still enforce the exact supplied digest. A recipe never permits that.
    binding = read_binding(lock_path, binding_path, repository)
    if binding["mode"] == "direct":
        return fetch(url, expected_sha256, output)
    if (url, expected_sha256) != (binding["request_url"], binding["result_sha256"]):
        raise ValueError("request_differs_from_reviewed_transport_recipe")
    if output.exists() or output.is_symlink():
        raise ValueError("Runtime-input transport output already exists")
    with tempfile.TemporaryDirectory(prefix="clientflow-reviewed-build-transport-") as work_name:
        base = Path(work_name) / "base.tar"
        fetch(binding["base_url"], binding["base_sha256"], base)
        size, digest = prepare_transport(base_archive=base, lock_path=lock_path,
            platform_urls=binding["platform_urls"], output=output)
    if (size, digest) != (binding["result_size"], binding["result_sha256"]):
        output.unlink(missing_ok=True)
        raise ValueError("reconstructed_transport_differs_from_reviewed_bytes")
    return size, digest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--url", required=True)
    parser.add_argument("--expected-sha256", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--lock", type=Path, default=LOCK)
    parser.add_argument("--binding", type=Path, default=BINDING)
    args = parser.parse_args()
    size, digest = materialize_transport(args.lock, args.binding, args.repository,
        args.url, args.expected_sha256, args.output)
    print(f"runtime_inputs_transport_size={size}")
    print(f"runtime_inputs_transport_sha256={digest}")
    print("RESULT: RUNTIME INPUT TRANSPORT VERIFIED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
