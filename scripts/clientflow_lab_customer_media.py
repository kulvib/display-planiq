"""Build the signed local APT snapshot and the offline API kit inside lane 3."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
from service1.clientflow_managed_release_registry import require

ROOT = Path(__file__).resolve().parents[1]


def package(directory, inputs):
    # The only Python executable comes from the approved, hash-locked runtime.
    # Reuse the hash-locked dependency install already made for this lane.
    require(
        os.geteuid() != 0
        and os.environ.get("LANE") == "3"
        and os.environ.get("GITHUB_EVENT_NAME") == "pull_request",
        "Unexpected builder",
    )
    deps = directory.parent / "cf-delivery/lib/python3.13/site-packages"
    require((deps / "sqlmodel").is_dir() and (deps / "uvicorn").is_dir(), "Missing server packages")
    python = inputs / "python-runtime-amd64.tar"
    lock = json.loads((ROOT / "client/release/runtime-platform-inputs.lock.json").read_bytes())
    (item,) = [i for i in lock["artifacts"] if i["file"] == python.name]
    with python.open("rb") as f:
        require(hashlib.file_digest(f, "sha256").hexdigest() == item["sha256"], "Wrong interpreter")
    out = directory / "api.tar"
    with tempfile.TemporaryDirectory() as tmp, tarfile.open(out, "x") as tar:
        staging = Path(tmp)
        env = dict(PATH="/usr/bin:/bin", LANG="C.UTF-8", GNUPGHOME=tmp)

        def run(*cmd):
            return subprocess.check_output(cmd, cwd=directory / "graphics", env=env, timeout=125)

        (staging / "Packages").write_bytes(run("apt-ftparchive", "packages", "."))
        # Flat repository. The digest covers all package metadata, including
        # the SHA-256 of every deb on the verified desktop media.
        data = (staging / "Packages").read_bytes()
        require(
            data.count(b"\nSHA256: ") == len(list((directory / "graphics").glob("*.deb"))) > 0,
            "Incomplete index",
        )
        from email.utils import formatdate

        (staging / "Release").write_text(
            "Origin: ClientFlow disposable VM\nDate: "
            + formatdate(usegmt=True)
            + "\nSHA256:\n "
            + hashlib.sha256(data).hexdigest()
            + f" {len(data)} Packages\n"
        )
        run(
            "gpg",
            "--batch",
            "--pinentry-mode",
            "loopback",
            "--passphrase",
            "",
            "--quick-generate-key",
            "Disposable VM <lab@local.invalid>",
            "ed25519",
            "sign",
            "1d",
        )
        run("gpg", "--batch", "--clearsign", "-o", str(staging / "InRelease"), str(staging / "Release"))
        (staging / "archive.gpg").write_bytes(run("gpg", "--export"))
        for name in ("Packages", "InRelease", "archive.gpg"):
            tar.add(staging / name, arcname=name)

        def regular(info):
            if "__pycache__" in info.name or info.name.endswith(".pyc"):
                return None
            require(info.isfile() or info.isdir(), "Unexpected backend entry")
            info.mode = 0o755 if info.isdir() or info.mode & 0o111 else 0o644
            return info

        tar.add(deps, arcname="deps", filter=regular)
        tar.add(python, arcname=python.name)
    with out.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()
