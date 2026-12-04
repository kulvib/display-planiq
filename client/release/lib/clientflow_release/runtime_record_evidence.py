"""Narrow, read-only comparison of relocated Python console-script metadata.

The original preparation seal stays byte-exact. Historical RECORD digests
for pre-relocation scripts cannot be verified without the original staging
path. This separate evidence checks every other byte and normalizes only
the two fields for the exact known generated console scripts. It does not
grant deletion or attest to the unknown historical pre-relocation hash.
"""
from __future__ import annotations

import base64
import csv
import hashlib
import io
import json
import os
import posixpath
import re
import stat

from . import transaction as txn
from .runtime_prepare import (
    ACTIVE_RUNTIME_PYTHON, CLIENTFLOW_ENTRYPOINTS, generated_entrypoint_headers,
)

SCHEMA = "clientflow-relocated-record-v1"
MAX_RECORD_BYTES = 2 * 1024 * 1024
MAX_SCRIPT_BYTES = 64 * 1024
HASH = re.compile(r"sha256=[A-Za-z0-9_-]{43}")
SIZE = re.compile(r"(?:0|[1-9][0-9]{0,9})")


def require(condition, reason):
    if not condition:
        raise txn.TransactionError(reason)


def _record_bytes(rows):
    out = io.StringIO(newline="")
    csv.writer(out).writerows(rows)
    return out.getvalue().encode("utf-8")


def _hash(data):
    return "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode("ascii").rstrip("=")


def _identity(info):
    # Reading may legitimately update atime; it is not content mutation.
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid,
            info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _read(path, limit, mode):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
            and info.st_nlink == 1 and stat.S_IMODE(info.st_mode) == mode
            and 0 < info.st_size <= limit, "Unsafe relocation evidence file")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        require(_identity(os.fstat(fd)) == _identity(info), "Relocation evidence file changed")
        with os.fdopen(os.dup(fd), "rb") as stream:
            raw = stream.read(limit + 1)
        require(len(raw) == info.st_size and _identity(os.fstat(fd)) == _identity(info),
                "Relocation evidence file changed during read")
        return raw
    finally:
        os.close(fd)


def normalize_record(runtime, manifest, *, original_python=None):
    """Return canonical RECORD bytes after exact known script-row relocation.

    For fresh reconstruction the original path is known and every original
    script hash AND size must match. For an installed historical tree its
    prior hash cannot be independently recovered. Require canonical CSV,
    exact paths, valid hash syntax, common original interpreter length and
    compare the full relocated tree against independent reconstruction.
    """
    python = manifest["runtime"]["python"]
    version = manifest["version"]
    require(isinstance(python, str) and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", python)
            and isinstance(version, str) and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version),
            "Invalid relocation reference identity")
    site = "lib/python" + ".".join(python.split(".")[:2]) + "/site-packages"
    dist = f"clientflow_runtime-{version}.dist-info/RECORD"
    record_path = site + "/" + dist
    raw = _read(runtime / record_path, MAX_RECORD_BYTES, 0o444)
    try:
        rows = list(csv.reader(io.StringIO(raw.decode("utf-8"), newline=""), strict=True))
    except (UnicodeError, csv.Error) as exc:
        raise txn.TransactionError("Invalid relocation RECORD CSV") from exc
    require(0 < len(rows) <= 20000 and all(len(row) == 3 for row in rows)
            and _record_bytes(rows) == raw, "Noncanonical relocation RECORD")
    names = [row[0] for row in rows]
    require(len(set(names)) == len(names) and names == sorted(names),
            "Ambiguous relocation RECORD rows")
    expected = {"../../../bin/" + name: name for name in CLIENTFLOW_ENTRYPOINTS}
    require(set(expected) <= set(names) and dist in names, "Missing generated entrypoint RECORD rows")
    fixed = ("#!" + ACTIVE_RUNTIME_PYTHON + "\n").encode("utf-8")
    lengths = set()
    normalized = []
    for path, digest, size in rows:
        require(bool(path) and len(path) <= 1024 and not path.startswith("/")
                and "\\" not in path and not any(ord(ch) < 32 for ch in path),
                "Unsafe relocation RECORD path")
        resolved = posixpath.normpath(site + "/" + path)
        require(not resolved.startswith("../") and resolved not in {".", ".."}
                and not resolved.startswith("/"), "Relocation RECORD path escapes runtime")
        if path not in expected:
            # Never discard, rewrite, reorder or ignore any other metadata.
            # Exact equality against the independently reconstructed tree
            # covers these rows, including RECORD's own empty hash.
            require(".." not in path.split("/"), "Unexpected external RECORD path")
            if path == dist:
                require(digest == size == "", "RECORD self row differs")
            normalized.append([path, digest, size])
            continue
        require(HASH.fullmatch(digest) and SIZE.fullmatch(size), "Invalid generated script RECORD fields")
        script = _read(runtime / "bin" / expected[path], MAX_SCRIPT_BYTES, 0o555)
        require(script.startswith(fixed), "Relocated script shebang differs")
        body = script[len(fixed):]
        original_header_length = int(size) - len(body)
        require(len("/runtime/bin/python") + 3 < original_header_length <= 4160,
                "Invalid original interpreter header length")
        lengths.add(original_header_length)
        if original_python is not None:
            originals = [header + body for header in generated_entrypoint_headers(original_python)]
            require(sum(digest == _hash(original) and int(size) == len(original)
                        for original in originals) == 1,
                    "Fresh generated script RECORD differs from pre-relocation bytes")
        normalized.append([path, _hash(script), str(len(script))])
    require(len(lengths) == 1, "Inconsistent original generated script interpreter lengths")
    return record_path, raw, _record_bytes(normalized)


def relocation_evidence(release_root, manifest, *, original_python=None):
    # The original whole-tree verifier checks ownership, sealed modes,
    # entry/size bounds and links. Keep its algorithm and meaning unchanged.
    before = txn._prepared_runtime_digest(release_root)
    runtime = release_root / "runtime"
    record_path, raw, canonical = normalize_record(runtime, manifest, original_python=original_python)
    entries = {}
    for path in sorted(runtime.rglob("*")):
        relative = path.relative_to(runtime).as_posix()
        info = path.lstat()
        mode = stat.S_IMODE(info.st_mode)
        if stat.S_ISDIR(info.st_mode):
            entries[relative] = ["directory", mode]
        elif stat.S_ISREG(info.st_mode):
            size, digest = txn.sha256_file(path)
            if relative == record_path:
                require(size == len(raw) and digest == hashlib.sha256(raw).hexdigest(),
                        "RECORD changed during relocation comparison")
                size, digest = len(canonical), hashlib.sha256(canonical).hexdigest()
            entries[relative] = ["file", mode, size, digest]
        else:
            raise txn.TransactionError("Unsafe runtime relocation entry")
    require(txn._prepared_runtime_digest(release_root) == before,
            "Runtime changed during relocation comparison")
    encoded = json.dumps(entries, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
    return {"schema": SCHEMA, "record_path": record_path,
            "original_runtime_sha256": before,
            "original_record_sha256": hashlib.sha256(raw).hexdigest(),
            "relocated_runtime_sha256": hashlib.sha256(SCHEMA.encode() + b"\0" + encoded).hexdigest(),
            "normalized_script_rows": len(CLIENTFLOW_ENTRYPOINTS),
            "pre_relocation_hashes_verified": original_python is not None}
