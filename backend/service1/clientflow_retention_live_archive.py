"""Independent, bounded GitHub archive read from the server trust boundary.

No archive credentials on clients. No disk spool, polling, cached availability,
or deletion grant. Do not hold database locks while reading remote bytes.
The previously audited exact bundle digest binds the manifest and source-tree
evidence; the current stream must independently match every byte.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
import ssl
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import (
    HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request, build_opener,
)

from clientflow_release_format.constants import MAX_BUNDLE_BYTES
from .clientflow_retention_archive_reference import (
    load_reference, verified_rows, digest, REFERENCE_SHA256,
)

REPOSITORY = "kulvib/display-planiq"
API = "https://api.github.com/repos/" + REPOSITORY
ASSET_HOSTS = frozenset({"release-assets.githubusercontent.com", "objects.githubusercontent.com"})
METADATA_LIMIT = 4 * 1024 * 1024
READ_TIMEOUT = 15
MAX_SECONDS = 240
FRESH_SECONDS = 60
MAX_TOTAL_BYTES = 3 * MAX_BUNDLE_BYTES
_GATE = threading.Lock()


class LiveArchiveDenied(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise LiveArchiveDenied(reason)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _opener():
    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return build_opener(ProxyHandler({}), _NoRedirect(), HTTPSHandler(context=context))


def _asset_url(url):
    require(isinstance(url, str) and len(url) <= 8192, "Invalid archive redirect")
    parts = urlsplit(url)
    require(parts.scheme == "https" and parts.hostname in ASSET_HOSTS
            and parts.netloc == parts.hostname and not parts.fragment
            and parts.path.startswith("/"), "Untrusted archive redirect")
    return url


def _token_headers(token, accept):
    headers = {"Accept": accept, "Accept-Encoding": "identity",
               "User-Agent": "PlanIQ-ClientFlow-Archive-Verification",
               "X-GitHub-Api-Version": "2022-11-28"}
    if token:
        require(isinstance(token, str) and len(token) <= 4096
                and all(33 <= ord(ch) <= 126 for ch in token), "Invalid server archive credential")
        headers["Authorization"] = "Bearer " + token
    return headers


def _open(opener, request, deadline):
    remaining = deadline - time.monotonic()
    require(remaining > 0, "Archive verification deadline exceeded")
    try:
        return opener.open(request, timeout=min(READ_TIMEOUT, remaining))
    except HTTPError as exc:
        # Never include a signed redirect URL, token or response body in errors.
        if exc.code == 302:
            return exc
        exc.close()
        raise LiveArchiveDenied("GitHub archive request denied") from None
    except (OSError, URLError, ValueError):
        raise LiveArchiveDenied("GitHub archive request unavailable") from None


def _chunks(response, limit, deadline):
    require(response.headers.get("Content-Encoding", "identity").lower() == "identity",
            "Unexpected archive content encoding")
    declared = response.headers.get("Content-Length")
    require(declared is None or (declared.isdecimal() and int(declared) <= limit),
            "Archive response exceeds declared bound")
    count = 0
    while True:
        require(time.monotonic() < deadline, "Archive verification deadline exceeded")
        chunk = response.read1(min(1024 * 1024, limit - count + 1))
        if not chunk:
            break
        count += len(chunk)
        require(count <= limit, "Archive response exceeds byte bound")
        yield chunk
    require(declared is None or count == int(declared), "Archive response truncated")


def _metadata(opener, token, endpoint, deadline):
    request = Request(API + endpoint, headers=_token_headers(token, "application/vnd.github+json"))
    with _open(opener, request, deadline) as response:
        require(response.code == 200, "GitHub metadata redirect denied")
        raw = b"".join(_chunks(response, METADATA_LIMIT, deadline))
    try:
        result = json.loads(raw)
    except (ValueError, UnicodeError):
        raise LiveArchiveDenied("Malformed GitHub metadata") from None
    require(isinstance(result, dict), "Malformed GitHub metadata")
    return result


def _verify_metadata(opener, token, expected, deadline):
    snap = expected["snapshot"]
    tag = expected["tag"]
    release = _metadata(opener, token, "/releases/tags/" + tag, deadline)
    require(release.get("id") == expected["github_release_id"]
            and release.get("tag_name") == tag and release.get("draft") is False
            and release.get("prerelease") is True
            and release.get("target_commitish") == snap["source_commit"],
            "Live GitHub release identity differs")
    assets = release.get("assets")
    require(isinstance(assets, list) and len(assets) == 1 and isinstance(assets[0], dict),
            "Live archive asset inventory differs")
    asset = assets[0]
    name = f"clientflow-approved-{snap['target_version']}-{snap['target_release_sequence']}.tar"
    require(asset.get("id") == expected["asset_id"] and asset.get("name") == name
            and asset.get("state") == "uploaded"
            and type(asset.get("size")) is int and asset["size"] == snap["bundle_size"]
            and asset.get("digest") == "sha256:" + snap["bundle_sha256"],
            "Live GitHub asset identity differs")
    tag_ref = _metadata(opener, token, "/git/ref/tags/" + tag, deadline)
    require(tag_ref.get("ref") == "refs/tags/" + tag
            and isinstance(tag_ref.get("object"), dict)
            and tag_ref["object"].get("type") == "commit"
            and tag_ref["object"].get("sha") == snap["source_commit"],
            "Live GitHub tag identity differs")


def _verify_asset_bytes(opener, token, expected, deadline):
    snap = expected["snapshot"]
    size = snap["bundle_size"]
    require(type(size) is int and 0 < size <= MAX_BUNDLE_BYTES, "Invalid archive size")
    request = Request(API + "/releases/assets/" + str(expected["asset_id"]),
                      headers=_token_headers(token, "application/octet-stream"))
    response = _open(opener, request, deadline)
    if response.code == 302:
        try:
            url = _asset_url(response.headers.get("Location"))
        finally:
            response.close()
        # The signed CDN URL is itself a temporary capability. No bearer
        # token, API headers, cookies or automatic redirects may follow it.
        response = _open(opener, Request(url, headers={"Accept-Encoding": "identity"}), deadline)
    with response:
        require(response.code == 200, "Unexpected archive download status")
        count = 0
        checksum = hashlib.sha256()
        for chunk in _chunks(response, size, deadline):
            count += len(chunk)
            checksum.update(chunk)
    require(count == size and checksum.hexdigest() == snap["bundle_sha256"],
            "Live GitHub asset bytes differ from approved archive")


@dataclass(frozen=True)
class LiveArchiveObservation:
    report_json: str
    finished_monotonic: float

    def current_report(self, *, registry_sha256, required_ids):
        age = time.monotonic() - self.finished_monotonic
        require(0 <= age <= FRESH_SECONDS, "Live archive observation expired")
        report = json.loads(self.report_json)
        require(report["registry_fingerprint"] == registry_sha256
                and report["reference_sha256"] == REFERENCE_SHA256
                and {row["snapshot"]["target_release_id"] for row in report["verified"]} == set(required_ids)
                and len(report["verified"]) == len(required_ids),
                "Live archive observation scope differs")
        return report


def verify_live_archive(registry, release_ids, *, token=None, opener=None):
    """Observe exactly three approved assets; no authority or state mutation.

    The server supplies the repository-scoped read credential, never an HTTP
    request body. This object is process-local, not a reusable client permit.
    A later operation must recheck the observation under its own DB locks.
    """
    require(isinstance(release_ids, (list, tuple, set)) and len(release_ids) == 3
            and all(isinstance(rid, str) for rid in release_ids)
            and len(set(release_ids)) == 3, "Exactly three distinct archive releases required")
    reference = load_reference(registry)
    by_id = verified_rows(registry, reference["verified"])
    require(set(release_ids) <= set(by_id), "Unregistered live archive release")
    selected = [by_id[rid] for rid in sorted(release_ids)]
    require(sum(row["snapshot"]["bundle_size"] for row in selected) <= MAX_TOTAL_BYTES,
            "Live archive verification exceeds total byte bound")
    require(_GATE.acquire(blocking=False), "Another live archive verification is running")
    try:
        if token is None:
            token = os.environ.get("CLIENTFLOW_ARCHIVE_READ_TOKEN", "")
        opener = opener or _opener()
        deadline = time.monotonic() + MAX_SECONDS
        for row in selected:
            _verify_metadata(opener, token, row, deadline)
            _verify_asset_bytes(opener, token, row, deadline)
        # Recheck the whole set after all streams, not just each item.
        for row in selected:
            _verify_metadata(opener, token, row, deadline)
        require(time.monotonic() < deadline, "Archive verification deadline exceeded")
        report = {"mode": "read_only_github_archive_verification", "repository": REPOSITORY,
            "registry_fingerprint": digest(registry), "reference_sha256": REFERENCE_SHA256,
            "observed_at": datetime.now(timezone.utc).isoformat(),
            "independent_github_bytes_observed": True, "deletion_authorized": False,
            "verified": deepcopy(selected)}
        return LiveArchiveObservation(json.dumps(report, sort_keys=True, separators=(",", ":")),
                                      time.monotonic())
    except (OSError, URLError):
        raise LiveArchiveDenied("Live archive stream unavailable") from None
    finally:
        _GATE.release()


def main():
    from .clientflow_managed_release_registry import load_registry
    registry = load_registry()
    ids = registry["retained_release_ids"]
    observation = verify_live_archive(registry, ids)
    print(json.dumps(observation.current_report(registry_sha256=digest(registry), required_ids=ids),
                     sort_keys=True))
    print("SERVER_LIVE_ARCHIVE_BYTES=PASS_NOT_AUTHORIZED")


if __name__ == "__main__":
    main()
