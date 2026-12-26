"""Export committed guest code for an offline disposable VM. Never copy a host environment."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "backend")]
from service1.clientflow_distribution import NO_GRANT
from service1.clientflow_managed_release_registry import require

FILES = {
    "backend/requirements.lock.txt",
    "scripts/clientflow_distribution_vm.py",
    "scripts/clientflow_distribution_guest.py",
    "scripts/clientflow_lab_guest.py",
    "scripts/clientflow_lab_registered.py",
    "scripts/clientflow_lab_domains.py",
    "scripts/clientflow_lab_desktop.py",
    "scripts/clientflow_lab_graphics.py",
    "scripts/clientflow_lab_seat.py",
    "scripts/clientflow_lab_api.py",
    "scripts/clientflow_lab_customer.py",
    "client/bootstrap/clientflow-fresh-install",
    "client/bootstrap/clientflow-factory-prepare",
    "client/bootstrap/clientflow_bootstrap_common.py",
    "frontend/public/brand/planiq-display/planiq-display-mark.png",
    "frontend/public/brand/planiq-display/planiq-display-mark-on-dark.png",
    "frontend/public/brand/planiq-display/planiq-display-desktop-wallpaper-3840x2160.png",
    "client/runtime/clientflow_runtime/display_resolution.py",
    "scripts/clientflow_lab_install.py",
    "scripts/clientflow_lab_transaction.py",
    "scripts/clientflow_legacy_preparation.py",
    "scripts/clientflow_isolated_authority.py",
    "scripts/clientflow_isolated_client.py",
    "scripts/distribution-lab/clientflow-disposable-proof.service",
}
REQUIRED = FILES | {
    "backend/service1/clientflow_distribution.py",
    "backend/service1/clientflow_fresh_install_auth.py",
    "client/release/lib/clientflow_release/cli.py",
    "backend/service1/clientflow_distribution_1273.json",
    "backend/service1/clientflow_managed_release_registry.json",
    "backend/service1/clientflow_release_security_policy.json",
    "backend/service1/clientflow_update_auth.py",
    "backend/clientflow_release_format/bundle.py",
    "client/release/lib/clientflow_release/transaction.py",
    "client/release/lib/clientflow_release/update_auth.py",
}


def allowed(path):
    return path in FILES or bool(
        re.fullmatch(
            r"(?:backend/(?:service1|service1/routers|clientflow_release_format)|client/release/lib/clientflow_release)/[A-Za-z0-9_]+\.py"
            r"|backend/service1/clientflow_[A-Za-z0-9_.-]+\.json",
            path,
        )
    )


def git(*args):
    return subprocess.check_output(
        ["git", "--no-replace-objects", *args],
        cwd=ROOT,
        timeout=60,
        env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": ""},
    )


def build(destination):
    from scripts.clientflow_distribution_vm import runner_digest, check_directory

    check_directory(destination.parent)
    commit = git("rev-parse", "--verify", "HEAD^{commit}").decode().strip()
    require(re.fullmatch("[0-9a-f]{40}", commit), "Expected exact commit")
    names = sorted(
        name for name in git("ls-tree", "-r", "--name-only", commit).decode().splitlines() if allowed(name)
    )
    require(REQUIRED <= set(names), "Incomplete lab checkout")
    raw = git("archive", "--format=tar", commit, "--", *names)
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
        members = [member for member in archive if not member.isdir()]
        require(
            sorted(m.name for m in members) == names and all(m.isfile() for m in members),
            "Lab inventory changed",
        )
        for member in members:
            path = ROOT / member.name
            require(
                path.resolve(strict=True) == path
                and path.is_file()
                and path.read_bytes() == archive.extractfile(member).read(),
                "Dirty guest source",
            )
        # Confirm the exported tree can resolve the full pinned plan without
        # PYTHONPATH, host packages from the checkout, or a .git directory.
        with tempfile.TemporaryDirectory(dir=destination.parent) as temp:
            archive.extractall(temp, filter="data")
            result = subprocess.check_output(
                [sys.executable, "-IB", "scripts/clientflow_distribution_vm.py"],
                cwd=temp,
                timeout=60,
                env={"PATH": "/usr/bin:/bin", "LC_ALL": "C.UTF-8"},
            )
            plan = json.loads(result)
            require(
                plan["runner_sha256"] == runner_digest() and len(plan["sources"]) == 22,
                "Unusable guest export",
            )
    with tempfile.NamedTemporaryFile(dir=destination.parent) as output:
        output.write(raw)
        output.flush()
        os.fsync(output.fileno())
        os.link(output.name, destination)
    return dict(
        commit=commit,
        kit_sha256=hashlib.sha256(raw).hexdigest(),
        runner_sha256=plan["runner_sha256"],
        file_count=len(names),
        includes_system_image=False,
        counts_as_live=False,
        **NO_GRANT,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(build(args.output), sort_keys=True))
