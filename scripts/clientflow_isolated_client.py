"""Run with the verified source's interpreter and updater library, without CI credentials."""
from datetime import datetime, timezone
from pathlib import Path
import secrets
import subprocess
from uuid import uuid4

from clientflow_release import updater_transport
from clientflow_release.updater_config import UpdaterConfig
from clientflow_release.updater_state import DeploymentSnapshot


PROBE = """
from importlib.metadata import version
from pathlib import Path
import sys
import clientflow_runtime
root, active, rid, expected, challenge, fault = sys.argv[1:]
release = Path(active).resolve(strict=True)
sys.path.insert(0, str(release / "release/lib"))
from clientflow_release import transaction as tx
layout = tx.Layout(Path(root))
if (layout.root == Path("/") or release != layout.releases / rid or
        not Path(tx.__file__).resolve().is_relative_to(release) or
        not Path(clientflow_runtime.__file__).resolve().is_relative_to(release) or
        clientflow_runtime.__version__ != expected or version("clientflow-runtime") != expected):
    raise RuntimeError("runtime mismatch")
tx._health_check(layout, rid, timeout=30)
print(challenge, rid, flush=True)
if fault == "fail":
    sys.exit(71)
"""


def runtime_health(layout, rid, expected, fault):
    challenge = secrets.token_hex(32)
    result = subprocess.run([str(layout.active / "runtime/bin/python"), "-I", "-B", "-c", PROBE,
        str(layout.root), str(layout.active), rid, expected, challenge, "fail" if fault else "check"],
        timeout=90, capture_output=True, text=True, check=False)
    if result.stdout.strip() != challenge + " " + rid or result.returncode != (71 if fault else 0):
        raise RuntimeError("Unexpected active runtime probe")
    return result.returncode == 0


class Client:
    def __init__(self, config, library):
        if not Path(updater_transport.__file__).resolve().is_relative_to(Path(library).resolve()):
            raise RuntimeError("Unexpected updater transport")
        self.target = config["target"]
        self.operations = config["operations"]
        self.binding = config["binding"]
        settings = config["settings"].copy()
        for key in ("private_key", "state_root", "ca_file"):
            settings[key] = Path(settings[key])
        self.transport = updater_transport.UpdaterTransport(UpdaterConfig(**settings))
        self.directory = settings["state_root"]

    def download(self, attempt):
        self.operation = self.operations[attempt]
        snapshot = DeploymentSnapshot.from_backend(dict(self.target, id=self.operation))
        token = self.transport.issue_access_token()
        ticket = self.transport.authorize_artifact(token, snapshot)
        path = self.directory / (self.operation + ".tar")
        with path.open("xb") as out:
            actual = self.transport.download_artifact(ticket, snapshot, out)
        if actual != (snapshot.bundle_size, snapshot.bundle_sha256):
            raise RuntimeError("Authenticated download mismatch")
        return str(path)

    def report(self, event):
        token = self.transport.issue_access_token()
        eid = str(uuid4())
        response = self.transport.report_event(token, dict(deployment_id=self.operation, event_id=eid,
            event_type=event, occurred_at=datetime.now(timezone.utc).isoformat(), payload=self.binding))
        if response["deployment"] != {"accepted": eid, "id": self.operation}:
            raise RuntimeError("Wrong isolation receipt")
