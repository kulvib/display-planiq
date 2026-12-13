"""Agent-owned transport adapter; not yet invoked by a live browser worker.

Never hand the Status-domain bearer or lease to the isolated browser.
The caller owns the eventual private loopback server and cleanup.
"""
import json
import re
import ssl
from urllib.request import HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request, build_opener
from urllib.error import HTTPError

from .constants import Domain

MAX_RESPONSE = 20000
DIGEST = re.compile(r"[a-f0-9]{64}")


class Pending(RuntimeError):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError("Local qualification redirect denied")


def read_projection(transport, sequence, lease=None):
    credential = transport.credential
    if (credential.domain != Domain.STATUS or credential.backend_url.rstrip("/") != "https://api.display.planiq.dk"
            or type(credential.client_id) is not int or credential.client_id <= 0
            or type(sequence) is not int or sequence not in (1, 2)
            or (sequence == 1 and lease is not None)
            or (sequence == 2 and (not isinstance(lease, str) or not DIGEST.fullmatch(lease)))):
        raise ValueError("Local qualification request denied")
    context = ssl.create_default_context(cafile=credential.tls_ca_file)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    opener = build_opener(ProxyHandler({}), HTTPSHandler(context=context), NoRedirect())
    path = f"/api/status-agent/clients/{credential.client_id}/qualification/control-room/read"
    url = credential.backend_url.rstrip("/") + path
    body = json.dumps({"sequence": sequence, "lease": lease}, separators=(",", ":")).encode("ascii")
    request = Request(url, data=body, method="POST", headers={"Authorization": "Bearer " + transport.access_token(),
        "Accept": "application/json", "Content-Type": "application/json", "Cache-Control": "no-store"})
    try:
        with opener.open(request, timeout=15) as response:
            if response.status != 200 or response.geturl() != url or response.headers.get_content_type() != "application/json":
                raise ValueError("Local qualification response denied")
            raw = response.read(MAX_RESPONSE + 1)
    except HTTPError as exc:
        if exc.code == 409:
            raise Pending("Local qualification pending") from None
        raise RuntimeError("Local qualification denied") from None
    if len(raw) > MAX_RESPONSE:
        raise ValueError("Local qualification response exceeds bound")
    value = json.loads(raw)
    if (not isinstance(value, dict) or set(value) != {"lease", "projection"}
            or not isinstance(value["lease"], str) or not DIGEST.fullmatch(value["lease"])
            or (sequence == 2 and value["lease"] != lease)):
        raise ValueError("Local qualification lease differs")
    projection = value["projection"]
    if (not isinstance(projection, dict) or projection.get("sequence") != sequence
            or projection.get("scope", {}).get("client_id") != credential.client_id
            or any(projection.get(k) is not False for k in
                   ("browser_qualification", "physical_qualification", "deployment_authorized", "promotion_authorized"))):
        raise ValueError("Local qualification projection differs")
    return value["lease"], projection


def read_assets(transport, lease, runtime_commit):
    """Fetch only the exact current backend build for the active read lease."""
    from .local_control_room_assets import MAX_ARCHIVE, validate_archive

    credential = transport.credential
    if (credential.domain != Domain.STATUS or credential.backend_url.rstrip("/") != "https://api.display.planiq.dk"
            or type(credential.client_id) is not int or not 0 < credential.client_id <= 2147483647
            or not isinstance(lease, str) or not DIGEST.fullmatch(lease)
            or not isinstance(runtime_commit, str) or not re.fullmatch(r"[a-f0-9]{40}", runtime_commit)):
        raise ValueError("Local qualification asset request denied")
    context = ssl.create_default_context(cafile=credential.tls_ca_file)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    opener = build_opener(ProxyHandler({}), HTTPSHandler(context=context), NoRedirect())
    url = (credential.backend_url.rstrip("/") +
           f"/api/status-agent/clients/{credential.client_id}/qualification/control-room/assets")
    request = Request(url, data=json.dumps({"lease": lease}).encode("ascii"), method="POST",
        headers={"Authorization": "Bearer " + transport.access_token(),
                 "Accept": "application/octet-stream", "Content-Type": "application/json",
                 "Cache-Control": "no-store"})
    try:
        with opener.open(request, timeout=15) as response:
            if (response.status != 200 or response.geturl() != url
                    or response.headers.get_content_type() != "application/octet-stream"
                    or response.headers.get_all("X-ClientFlow-Runtime-Commit") != [runtime_commit]):
                raise ValueError("Local qualification asset response denied")
            digests = response.headers.get_all("X-ClientFlow-Asset-SHA256")
            lengths = response.headers.get_all("Content-Length")
            if (not digests or len(digests) != 1 or not DIGEST.fullmatch(digests[0])
                    or not lengths or len(lengths) != 1 or not re.fullmatch(r"[1-9][0-9]{0,7}", lengths[0])
                    or not 0 < int(lengths[0]) <= MAX_ARCHIVE):
                raise ValueError("Local qualification asset metadata denied")
            raw = response.read(MAX_ARCHIVE + 1)
    except HTTPError as exc:
        if exc.code == 409:
            raise Pending("Local qualification pending") from None
        raise RuntimeError("Local qualification asset denied") from None
    return validate_archive(raw, size=int(lengths[0]), sha256=digests[0])
