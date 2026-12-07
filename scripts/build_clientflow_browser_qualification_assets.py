"""Materialize only the lockfile-pinned Hls.js browser qualification assets.

Build-time only. No package install, lifecycle scripts or runtime downloads.
The normal frontend dependency and qualification decoder use the same archive.
"""
import argparse
import base64
import hashlib
import io
import json
from pathlib import Path
import re
import tarfile
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

ROOT = Path(__file__).resolve().parents[1]
MAX_ARCHIVE = 32 * 1024 * 1024
MAX_ASSET = 2 * 1024 * 1024


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError("Unexpected package redirect")


def extract_hls(raw, integrity):
    if (not isinstance(integrity, str) or not integrity.startswith("sha512-")
            or len(raw) > MAX_ARCHIVE
            or base64.b64encode(hashlib.sha512(raw).digest()).decode() != integrity[7:]):
        raise ValueError("Hls.js archive differs from reviewed lockfile")
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as archive:
        result = {}
        for name, destination in (("package/dist/hls.min.js", "hls.js"),
                                  ("package/LICENSE", "HLS-LICENSE")):
            matches = [member for member in archive.getmembers() if member.name == name]
            if len(matches) != 1 or not matches[0].isfile() or not 0 < matches[0].size <= MAX_ASSET:
                raise ValueError("Invalid locked Hls.js package member")
            with archive.extractfile(matches[0]) as stream:
                result[destination] = stream.read(MAX_ASSET + 1)
            if len(result[destination]) != matches[0].size:
                raise ValueError("Truncated locked Hls.js package member")
        return result


def build(root, output):
    package = json.loads((root / "frontend/package.json").read_text())
    lock = json.loads((root / "frontend/package-lock.json").read_text())
    entry = lock["packages"]["node_modules/hls.js"]
    version = entry["version"]
    if (not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version)
            or package["dependencies"]["hls.js"] != version
            or entry["resolved"] != f"https://registry.npmjs.org/hls.js/-/hls.js-{version}.tgz"):
        raise ValueError("Hls.js frontend dependency is not exactly pinned")
    opener = build_opener(ProxyHandler({}), NoRedirect())
    with opener.open(Request(entry["resolved"]), timeout=60) as response:
        raw = response.read(MAX_ARCHIVE + 1)
    assets = extract_hls(raw, entry["integrity"])
    source = root / "frontend/src/pages/clientdetailspage"
    assets["frame.mjs"] = (source / "livestreamFrameObservation.mjs").read_bytes()
    assets["proof.mjs"] = (source / "livestreamBrowserQualification.mjs").read_bytes()
    output.mkdir(parents=True, exist_ok=False)
    for name, data in assets.items():
        if not 0 < len(data) <= MAX_ASSET:
            raise ValueError("Browser qualification asset size differs")
        (output / name).write_bytes(data)
    (output / "assets.json").write_text(json.dumps({
        "hls_version": version, "hls_integrity": entry["integrity"],
        "sha256": {name: hashlib.sha256(data).hexdigest() for name, data in assets.items()},
    }, sort_keys=True) + "\n")
    print("BROWSER_QUALIFICATION_ASSETS=PASS")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    build(ROOT, parser.parse_args().output)
