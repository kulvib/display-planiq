#!/usr/bin/env python3
"""Read-only Google Chrome stable candidate discovery for the release authority.

No package installation, apt configuration, release publication or client command.
The signing key, signed index and exact package bytes must agree before a
candidate lock can be proposed. All network inputs are bounded and fail closed.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import gzip
import hashlib
import io
import json
from pathlib import Path
import re
import subprocess
import tempfile
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from prepare_clientflow_runtime_input_transport import _fetch_exact, prepare_transport
from fetch_clientflow_runtime_inputs import fetch
from clientflow_build_transport import read_binding, candidate_binding

ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / "client/release/runtime-platform-inputs.lock.json"
TRANSPORT = ROOT / "client/release/automatic-build-transport.json"
BASE = "https://dl.google.com/linux/chrome/deb/"
KEY = "https://dl.google.com/linux/linux_signing_key.pub"
# Google Linux Software Repositories: independently published primary
# fingerprint, not a fingerprint learned from the downloaded key.
FINGERPRINT = "EB4C1BFD4F042F6DDDCCEC917721F63BD38B4796"
PACKAGE = "google-chrome-stable"
ARCH = "amd64"
VERSION = re.compile(r"[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}-[1-9][0-9]{0,5}")
SHA = re.compile(r"[0-9a-f]{64}")
MAX_INDEX = 16 * 1024 * 1024
MAX_PACKAGE = 256 * 1024 * 1024


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("Unexpected upstream redirect")


def read_url(url, maximum):
    if url != KEY and not url.startswith(BASE):
        raise ValueError("Unexpected metadata origin")
    with build_opener(NoRedirect()).open(
        Request(url, headers={"User-Agent": "ClientFlow-Chrome-Maintenance/1"}), timeout=30
    ) as response:
        data = response.read(maximum + 1)
    if not data or len(data) > maximum:
        raise ValueError("Metadata size outside bound")
    return data


def run(args, *, timeout=60):
    return subprocess.run(args, check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, timeout=timeout).stdout


def signed_release(work):
    """Use only the explicitly pinned Google primary key and its subkeys."""
    home = work / "gnupg"
    home.mkdir(mode=0o700)
    keyfile = work / "google.asc"
    keyfile.write_bytes(read_url(KEY, 1024 * 1024))
    gpg = ["gpg", "--no-options", "--batch", "--homedir", str(home)]
    run(gpg + ["--import", str(keyfile)])
    exported = run(gpg + ["--export", FINGERPRINT])
    if not exported:
        raise ValueError("Pinned Google signing key absent")
    keyring = work / "google.gpg"
    keyring.write_bytes(exported)
    verify = ["gpgv", "--homedir", str(home), "--keyring", str(keyring), "--status-fd", "1"]
    output = work / "Release"
    try:
        payload = read_url(BASE + "dists/stable/InRelease", 1024 * 1024)
    except HTTPError as exc:
        if exc.code != 404:
            raise
        # The detached form is equivalent; never fall back from a bad signature.
        output.write_bytes(read_url(BASE + "dists/stable/Release", 1024 * 1024))
        signature = work / "Release.gpg"
        signature.write_bytes(read_url(BASE + "dists/stable/Release.gpg", 1024 * 1024))
        status = run(verify + [str(signature), str(output)])
    else:
        signed = work / "InRelease"
        signed.write_bytes(payload)
        status = run(verify + ["--output", str(output), str(signed)])
    validate_signature_status(status)
    return output.read_bytes()


def validate_signature_status(raw):
    lines = [line.split() for line in raw.decode("ascii", errors="strict").splitlines()
             if line.startswith("[GNUPG:] ")]
    # GnuPG doc/DETAILS: KEYEXPIRED can describe an unused expired subkey.
    # EXPKEYSIG identifies expiration of the actual signing key. Require
    # successful gpgv (run() checks exit status), one GOODSIG and one VALIDSIG
    # for the same signer, with the reviewed primary and strong digest.
    bad = {"BADSIG", "ERRSIG", "EXPSIG", "EXPKEYSIG", "REVKEYSIG", "NO_PUBKEY",
           "SIGEXPIRED", "NODATA", "FAILURE", "ERROR", "UNEXPECTED"}
    if any(len(line) < 2 for line in lines):
        raise ValueError("Malformed GnuPG status")
    codes = {line[1] for line in lines}
    rejected = sorted(codes & bad)
    if rejected:
        raise ValueError("Invalid Google repository signature: " + ",".join(rejected))
    valid = [line for line in lines if line[1] == "VALIDSIG"]
    good = [line for line in lines if line[1] == "GOODSIG"]
    if (len(valid) != 1 or len(valid[0]) not in (11, 12)
            or len(good) != 1 or len(good[0]) < 3
            or not re.fullmatch(r"[A-F0-9]{40}", valid[0][2])
            or not re.fullmatch(r"(?:[A-F0-9]{16}|[A-F0-9]{40})", good[0][2])
            or not valid[0][2].endswith(good[0][2])
            or (valid[0][-1] if len(valid[0]) == 12 else valid[0][2]) != FINGERPRINT
            or valid[0][9] not in {"8", "9", "10"}):
        raise ValueError("Untrusted Google repository signature: missing or mismatched good/valid signer")
    if "KEYEXPIRED" in codes:
        print("CHROME_SIGNER_DIAGNOSTIC=unused_or_unspecified_expired_key; actual signer verified")


def records(data):
    """Parse bounded Debian control paragraphs; reject duplicate fields."""
    result = []
    for block in re.split(r"\n[ \t]*\n", data.decode("utf-8").strip()):
        row = {}
        last = None
        for line in block.splitlines():
            if line.startswith((" ", "\t")):
                if last is None:
                    raise ValueError("Invalid control continuation")
                row[last] += "\n" + line.strip()
            else:
                key, sep, value = line.partition(":")
                if not sep or not re.fullmatch(r"[A-Za-z0-9-]+", key) or key in row:
                    raise ValueError("Invalid or duplicate control field")
                row[key] = value.strip()
                last = key
        if row:
            result.append(row)
    return result


def release_index(raw, now):
    rows = records(raw)
    if len(rows) != 1:
        raise ValueError("Invalid signed Release")
    row = rows[0]
    if (row.get("Suite") != "stable" or row.get("Codename") != "stable"
            or ARCH not in row.get("Architectures", "").split()
            or "main" not in row.get("Components", "").split()):
        raise ValueError("Wrong signed repository scope")
    stamp = parsedate_to_datetime(row["Date"])
    if stamp.tzinfo is None or not now - timedelta(days=30) <= stamp <= now + timedelta(minutes=5):
        raise ValueError("Signed repository date outside freshness bound")
    if "Valid-Until" in row:
        expires = parsedate_to_datetime(row["Valid-Until"])
        if expires.tzinfo is None or not stamp <= now <= expires:
            raise ValueError("Signed repository expired")
    indexes = {}
    for entry in row["SHA256"].splitlines():
        if not entry.strip():
            continue
        digest, size, name = entry.split()
        if name in indexes or not SHA.fullmatch(digest) or not size.isdecimal():
            raise ValueError("Invalid signed index inventory")
        indexes[name] = (int(size), digest)
    for name in ("main/binary-amd64/Packages.gz", "main/binary-amd64/Packages"):
        if name in indexes:
            size, digest = indexes[name]
            if not 0 < size <= MAX_INDEX:
                raise ValueError("Signed package index exceeds limit")
            return name, size, digest
    raise ValueError("Signed amd64 package index missing")


def checked_index(raw, name, size, digest):
    if len(raw) != size or hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("Signed index size/hash mismatch")
    if name.endswith(".gz"):
        with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
            raw = stream.read(MAX_INDEX + 1)
    if not raw or len(raw) > MAX_INDEX:
        raise ValueError("Decoded package index outside bound")
    return raw


def version_tuple(version):
    if not isinstance(version, str) or not VERSION.fullmatch(version):
        raise ValueError("Unexpected Chrome Debian version")
    return tuple(int(part) for part in re.split(r"[.-]", version))


def package_entry(row):
    version = row["Version"]
    version_tuple(version)
    filename = f"{PACKAGE}_{version}_{ARCH}.deb"
    path = f"pool/main/g/{PACKAGE}/{filename}"
    if (row.get("Package") != PACKAGE or row.get("Architecture") != ARCH
            or row.get("Filename") != path or not SHA.fullmatch(row.get("SHA256", ""))
            or not row.get("Size", "").isdecimal() or not 0 < int(row["Size"]) <= MAX_PACKAGE):
        raise ValueError("Unexpected signed Chrome package metadata")
    return {"file": filename, "package": PACKAGE, "version": version,
            "architecture": ARCH, "size": int(row["Size"]), "sha256": row["SHA256"]}


def select_candidate(raw, current):
    rows = [package_entry(row) for row in records(raw) if row.get("Package") == PACKAGE]
    if len(rows) != 1:
        raise ValueError("Ambiguous or missing stable amd64 package")
    candidate = rows[0]
    before, after = version_tuple(current["version"]), version_tuple(candidate["version"])
    if after < before:
        raise ValueError("Upstream version behind reviewed lock")
    if after == before:
        if candidate != current:
            raise ValueError("Same-version package differs from reviewed lock")
        return None
    return candidate


def candidate_lock(lock, candidate):
    if lock.get("schema_version") != 1 or lock.get("architecture") != ARCH:
        raise ValueError("Unexpected runtime platform lock")
    rows = lock.get("platform_artifacts")
    if (not isinstance(rows, list) or len(rows) != 1
            or rows[0].get("package") != PACKAGE or rows[0].get("architecture") != ARCH):
        raise ValueError("Exact reviewed Chrome platform lock required")
    current = rows[0]
    if current != package_entry({"Package": PACKAGE, "Architecture": ARCH,
            "Version": current["version"], "Filename": "pool/main/g/" + PACKAGE + "/" + current["file"],
            "Size": str(current["size"]), "SHA256": current["sha256"]}):
        raise ValueError("Invalid reviewed Chrome lock entry")
    return current, {**lock, "platform_artifacts": [candidate]} if candidate else lock


def verify_deb(path, candidate):
    for field, key in (("Package", "package"), ("Version", "version"), ("Architecture", "architecture")):
        actual = run(["dpkg-deb", "--field", str(path), field]).decode("utf-8").strip()
        if actual != candidate[key]:
            raise ValueError("Downloaded Chrome package metadata mismatch")


def write_json(path, value):
    with path.open("x", encoding="utf-8") as handle:
        json.dump(value, handle, sort_keys=True, indent=2)
        handle.write("\n")


def observe(output, *, source_commit, build_candidate_transport=False, observation_run_id=None):
    if not re.fullmatch(r"[0-9a-f]{40}", source_commit):
        raise ValueError("Exact source commit required")
    lock_bytes = LOCK.read_bytes()
    lock = json.loads(lock_bytes)
    current, _ = candidate_lock(lock, None)
    lock_sha = hashlib.sha256(lock_bytes).hexdigest()
    output.mkdir(parents=True, mode=0o700, exist_ok=False)
    report = {"schema_version": 1, "source_commit": source_commit, "lock_sha256": lock_sha,
              "locked_version": current["version"], "release_authorized": False,
              "deployment_authorized": False, "physical_qualification": False}
    with tempfile.TemporaryDirectory(prefix="clientflow-chrome-review-") as work_name:
        work = Path(work_name)
        raw_release = signed_release(work)
        name, size, digest = release_index(raw_release, datetime.now(timezone.utc))
        raw_index = checked_index(read_url(BASE + "dists/stable/" + name, size), name, size, digest)
        candidate = select_candidate(raw_index, current)
        report.update(repository_sha256=hashlib.sha256(raw_release).hexdigest(),
                      index_sha256=digest, signing_primary_fingerprint=FINGERPRINT)
        if candidate is None:
            report["state"] = "CURRENT_LOCK_MATCHES_SIGNED_STABLE"
        else:
            url = BASE + "pool/main/g/" + PACKAGE + "/" + candidate["file"]
            deb = work / candidate["file"]
            _fetch_exact(url, deb, expected_size=candidate["size"], expected_sha256=candidate["sha256"])
            verify_deb(deb, candidate)
            _, proposed = candidate_lock(lock, candidate)
            proposed_path = output / "candidate-platform-lock.json"
            write_json(proposed_path, proposed)
            report.update(state="VERIFIED_CANDIDATE_REQUIRES_REVIEW", candidate=candidate, package_url=url)
            if build_candidate_transport:
                transport = read_binding(LOCK, TRANSPORT, "kulvib/display-planiq")
                base = work / "base.tar"
                fetch(transport["base_url"], transport["base_sha256"], base)
                size, sha = prepare_transport(base_archive=base, lock_path=proposed_path,
                    platform_urls={candidate["file"]: url}, output=output / "candidate-runtime-inputs.tar")
                report.update(candidate_transport={"size": size, "sha256": sha,
                    "lock_sha256": hashlib.sha256(proposed_path.read_bytes()).hexdigest()})
                if observation_run_id is not None:
                    recipe = candidate_binding(proposed_path, transport, size, sha,
                                               source_commit, observation_run_id)
                    recipe_path = output / "candidate-automatic-build-transport.json"
                    write_json(recipe_path, recipe)
                    # Verify the generated document with the canonical consumer.
                    read_binding(proposed_path, recipe_path, "kulvib/display-planiq")
                    report["candidate_transport"]["review_binding_sha256"] = hashlib.sha256(
                        recipe_path.read_bytes()).hexdigest()
    write_json(output / "chrome-maintenance.json", report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--prepare-transport", action="store_true")
    parser.add_argument("--observation-run-id", type=int)
    args = parser.parse_args()
    report = observe(args.output, source_commit=args.source_commit,
                     build_candidate_transport=args.prepare_transport,
                     observation_run_id=args.observation_run_id)
    print("CHROME_MAINTENANCE=" + report["state"])
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
