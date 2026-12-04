"""Server archive transport contract; real approved bytes exercised in CI."""
from copy import deepcopy
import hashlib
import io
import json
import time

import pytest

from service1 import clientflow_retention_live_archive as live
from service1.clientflow_managed_release_registry import load_registry
from service1.clientflow_retention_archive_reference import (
    ArchiveReferenceDenied, load_reference, load_runtime_reference, digest,
)
from scripts.tests.qualification_registry_fixture import pre_1255_registration_registry


class Response:
    def __init__(self, data=b"", *, code=200, headers=None):
        self.body = io.BytesIO(data)
        self.code = code
        self.headers = headers if headers is not None else {"Content-Length": str(len(data))}
        self.closed = False

    def read1(self, size):
        return self.body.read(size)

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


class Opener:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests = []

    def open(self, request, *, timeout):
        self.requests.append(request)
        assert 0 < timeout <= live.READ_TIMEOUT
        return self.responses.pop(0)


def expected(data=b"approved bytes"):
    return {"asset_id": 42, "snapshot": {"bundle_size": len(data),
                "bundle_sha256": hashlib.sha256(data).hexdigest()}}


@pytest.mark.parametrize("redirect", [False, True])
def test_exact_bytes_and_no_token_on_redirect(redirect):
    data = b"approved bytes"
    final = Response(data)
    initial = Response(code=302, headers={"Location": "https://release-assets.githubusercontent.com/a?sig=temporary"})
    opener = Opener(*([initial, final] if redirect else [final]))
    live._verify_asset_bytes(opener, "fixture-secret", expected(data), time.monotonic()+10)
    assert opener.requests[0].get_header("Authorization") == "Bearer fixture-secret"
    assert final.closed
    if redirect:
        assert initial.closed
        assert opener.requests[1].get_header("Authorization") is None


@pytest.mark.parametrize("url", ["http://release-assets.githubusercontent.com/a",
    "https://release-assets.githubusercontent.com.evil.example/a",
    "https://release-assets.githubusercontent.com@evil.example/a",
    "https://release-assets.githubusercontent.com:443/a", "https://127.0.0.1/a"])
def test_redirect_allowlist(url):
    response = Response(code=302, headers={"Location": url})
    opener = Opener(response)
    with pytest.raises(live.LiveArchiveDenied):
        live._verify_asset_bytes(opener, "fixture-secret", expected(), time.monotonic()+10)
    assert len(opener.requests) == 1 and response.closed


@pytest.mark.parametrize("response", [Response(b"wrong bytes!!"), Response(b"short"),
    Response(b"approved bytes with extra"), Response(b"approved bytes", code=206),
    Response(b"approved bytes", headers={"Content-Encoding": "gzip"})])
def test_bad_stream_denied(response):
    with pytest.raises(live.LiveArchiveDenied):
        live._verify_asset_bytes(Opener(response), "", expected(), time.monotonic()+10)


def test_live_report_exact_registered_scope_and_freshness(monkeypatch):
    registry = pre_1255_registration_registry()
    ids = registry["retained_release_ids"]
    rows = {r["snapshot"]["target_release_id"]: r for r in load_reference(registry)["verified"]}
    calls = []
    monkeypatch.setattr(live, "_verify_metadata",
                        lambda opener, token, row, deadline: calls.append(("meta", row["snapshot"]["target_release_id"])))
    monkeypatch.setattr(live, "_verify_asset_bytes",
                        lambda opener, token, row, deadline: calls.append(("bytes", row["snapshot"]["target_release_id"])))
    observed = live.verify_live_archive(registry, ids, token="fixture", opener=Opener())
    report = observed.current_report(registry_sha256=digest(registry), required_ids=ids)
    assert report["verified"] == [rows[rid] for rid in sorted(ids)]
    assert not report["deletion_authorized"]
    assert calls == [(kind, rid) for rid in sorted(ids) for kind in ("meta", "bytes")] + [
        ("meta", rid) for rid in sorted(ids)]
    with pytest.raises(live.LiveArchiveDenied, match="scope"):
        observed.current_report(registry_sha256="f"*64, required_ids=ids)
    stale = live.LiveArchiveObservation(json.dumps(report), time.monotonic()-live.FRESH_SECONDS-1)
    with pytest.raises(live.LiveArchiveDenied, match="expired"):
        stale.current_report(registry_sha256=digest(registry), required_ids=ids)
    with pytest.raises(live.LiveArchiveDenied):
        live.verify_live_archive(registry, ids[:2], opener=Opener())
    with pytest.raises(live.LiveArchiveDenied):
        live.verify_live_archive(registry, [ids[0], ids[0], ids[1]], opener=Opener())


def test_metadata_requires_exact_pinned_release_asset_and_tag():
    registry = pre_1255_registration_registry()
    row = load_reference(registry)["verified"][0]
    s = row["snapshot"]
    release = {"id": row["github_release_id"], "tag_name": row["tag"], "draft": False,
        "prerelease": True, "target_commitish": s["source_commit"], "assets": [{
            "id": row["asset_id"], "name": f"clientflow-approved-{s['target_version']}-{s['target_release_sequence']}.tar",
            "state": "uploaded", "size": s["bundle_size"], "digest": "sha256:"+s["bundle_sha256"]}]}
    tag = {"ref": "refs/tags/"+row["tag"], "object": {"type": "commit", "sha": s["source_commit"]}}
    def response(value):
        return Response(json.dumps(value).encode())
    live._verify_metadata(Opener(response(release), response(tag)), "fixture", row, time.monotonic()+10)
    for key, value in (("id", 1), ("digest", "sha256:"+"f"*64), ("size", 1)):
        bad = deepcopy(release)
        bad["assets"][0][key] = value
        with pytest.raises(live.LiveArchiveDenied):
            live._verify_metadata(Opener(response(bad)), "", row, time.monotonic()+10)
    tag["object"]["sha"] = "f"*40
    with pytest.raises(live.LiveArchiveDenied):
        live._verify_metadata(Opener(response(release), response(tag)), "", row, time.monotonic()+10)


def test_pending_registration_does_not_inherit_historical_archive_or_runtime_authority():
    from service1.clientflow_qualification_planning import (
        registered_incoming_qualification, registered_qualification,
    )
    from service1.clientflow_managed_release_registry import RegistryDenied

    from scripts.tests.qualification_registry_fixture import reviewed_1255_transition
    registry, rotated = reviewed_1255_transition()
    live_registry = load_registry()
    assert live_registry["releases"][:-1] == rotated["releases"]
    assert live_registry["transitions"][:-1] == rotated["transitions"]
    source, target, revision = registered_qualification(registry)
    assert source["snapshot"]["target_release_sequence"] == 1254
    assert target["snapshot"]["target_release_sequence"] == 1255
    assert revision == 5
    with pytest.raises(RegistryDenied, match="Existing qualification"):
        registered_incoming_qualification(registry)
    with pytest.raises(ArchiveReferenceDenied, match="Archive reference registry differs"):
        load_reference(registry)
    with pytest.raises(ArchiveReferenceDenied, match="Archive reference registry differs"):
        load_runtime_reference(registry)
    with pytest.raises(ArchiveReferenceDenied, match="Archive reference registry differs"):
        live.verify_live_archive(registry, registry["retained_release_ids"], opener=Opener())



def test_rotated_1255_does_not_inherit_historical_archive_or_runtime_authority():
    registry = load_registry()
    assert registry["active"]["revision"] == 6 and registry["active"]["enabled"] is False
    with pytest.raises(ArchiveReferenceDenied, match="Archive reference registry differs"):
        load_reference(registry)
    with pytest.raises(ArchiveReferenceDenied, match="Archive reference registry differs"):
        load_runtime_reference(registry)
    with pytest.raises(ArchiveReferenceDenied, match="Archive reference registry differs"):
        live.verify_live_archive(registry, registry["retained_release_ids"], opener=Opener())
