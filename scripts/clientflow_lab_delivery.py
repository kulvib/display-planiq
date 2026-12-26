"""Fetch the assisted VM input via the exact archived updater, using disposable TLS and DPoP."""

from pathlib import Path
import json
import os
import secrets
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "backend"), str(ROOT / "client/release/lib")]
from scripts import clientflow_lab_reboot as lab
from scripts import verify_clientflow_direct_candidate as historical
from scripts.clientflow_legacy_preparation import checked_library
from service1.clientflow_managed_release_registry import require

# Run in the source interpreter with the original transport. Never give it
# a GitHub token, server private key, or host environment.
WORKER = """
from pathlib import Path
import sys, json, runpy
library, helper = map(Path, sys.argv[1:])
sys.path.insert(0,str(library))
from clientflow_release.updater_state import DeploymentSnapshot
from clientflow_release.updater_transport import UpdaterHTTPError
config = json.load(sys.stdin)
client = runpy.run_path(str(helper))["Client"](config, library)
transport = client.transport
snapshot = DeploymentSnapshot.from_backend(dict(client.target, id=client.operations[0]))
token = transport.issue_access_token()
ticket = transport.authorize_artifact(token, snapshot)
with (client.directory / "delivered.tar").open("xb") as out:
    if transport.download_artifact(ticket, snapshot, out) != (snapshot.bundle_size, snapshot.bundle_sha256):
        raise RuntimeError("Unbound artifact")
with (client.directory / "replay.tar").open("xb") as replay:
    try:
        transport.download_artifact(ticket, snapshot, replay)
    except UpdaterHTTPError as exc:
        if exc.status != 403 or replay.tell() != 0:
            raise RuntimeError("Unexpected rejection")
    else:
        raise RuntimeError("Duplicate ticket accepted")
"""


def deliver(directory, lane):
    require(
        os.geteuid() != 0
        and not any(
            os.environ.get(k) for k in ("GITHUB_TOKEN", "GH_TOKEN", "CLIENTFLOW_ARCHIVE_READ_TOKEN")
        )
        and os.environ.get("GITHUB_EVENT_NAME") == "pull_request"
        and os.environ.get("GITHUB_REPOSITORY") == historical.REPOSITORY,
        "Wrong delivery environment",
    )
    lab.vm.check_directory(directory)
    os.environ.update(
        SECRET_KEY=secrets.token_urlsafe(48),
        DATABASE_URL="sqlite://",
        ENVIRONMENT="development",
        HLS_BASE_DIR=str(directory / "hls"),
    )
    from scripts.clientflow_isolated_authority import authority

    plan = lab.matrix()
    (sid,) = [s for s in lab.sources(plan, lane) if lab.vm.preparation(plan, s) == lab.vm.ASSISTED]
    source, target = plan.sources[sid], plan.target
    archive = directory / "media" / (sid + ".tar")
    final = directory / "media" / (plan.target_id + ".tar")
    lab.vm.verified_file(final, target["bundle_sha256"], size=target["bundle_size"])
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        work = Path(tmp)
        manifest, payload, size, digest, handle = historical.open_verified_bundle(archive)
        with handle:
            require(
                (size, digest, manifest["release_id"])
                == (source["bundle_size"], source["bundle_sha256"], sid),
                "Source archive changed",
            )
            root = historical.extract_verified_payload(
                payload, work / "src", expected_root=manifest["payload"]["root"]
            )
            payload.assert_unchanged()
        library = checked_library(root, source)
        historical.prepare_runtime(root, manifest)
        with authority(work, source, target, final) as (exchange, settings):
            config = dict(
                settings=settings, operations=exchange.operations, binding=exchange.binding, target=target
            )
            subprocess.run(
                [
                    root / "runtime/bin/python",
                    "-IB",
                    "-c",
                    WORKER,
                    library,
                    ROOT / "scripts/clientflow_isolated_client.py",
                ],
                cwd=work,
                input=json.dumps(config),
                text=True,
                timeout=220,
                check=True,
                env=dict(PATH="/usr/bin:/bin", LANG="C.UTF-8", PIP_NO_INDEX="1"),
            )
            # The authority must reject the duplicate request, with no second download.
            require(
                exchange.failed
                and exchange.downloads == 1
                and exchange.ticket is None
                and not exchange.events,
                "Unexpected delivery history",
            )
            received = work / "delivered.tar"
            lab.vm.verified_file(received, target["bundle_sha256"], size=target["bundle_size"])
            receipt = dict(
                operation=exchange.operations[0],
                credential_sha256=lab.fingerprint(exchange.credential),
                edge_sha256=lab.fingerprint(plan.edge(sid)),
                successful_downloads=1,
                replay_status=403,
                commit=os.environ["GITHUB_SHA"],
            )
        from scripts.clientflow_lab_route import exercise

        route = exercise(directory, plan, sid, root, os.environ["GITHUB_SHA"])
        with (directory / "route.json").open("x") as out:
            json.dump(route, out)
        print("PR_RETAINED_ROUTE=" + json.dumps(route, sort_keys=True), flush=True)
        received.chmod(0o400)
        os.link(received, directory / "assisted.tar")
    with (directory / "delivery.json").open("x") as f:
        json.dump(receipt, f)


if __name__ == "__main__":
    os.umask(0o077)
    deliver(Path(sys.argv[1]), int(sys.argv[2]))
