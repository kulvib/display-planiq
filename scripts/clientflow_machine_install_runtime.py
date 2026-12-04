#!/usr/bin/env python3
"""Internal periodic one-attempt admission for the real general release.

Fetch canonical CI outside DB locks; hold the shared verified store handle
and short NOWAIT database authority transaction through durable order commit.
Never create a human attestation or intentionally inject a client fault.
"""
from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "backend"))

from sqlmodel import Session

from service1 import clientflow_machine_install as machine, clientflow_managed_rollout as managed
from service1.clientflow_deployments import create_authorized_deployment
from service1.clientflow_release_artifacts import _artifact_root
from service1.db import engine, IS_PRODUCTION
from scripts.audit_clientflow_managed_retention import registered_store_observations
from scripts.audit_clientflow_release_retention import inspect_store
from scripts.clientflow_qualification_source_ci import collect_source_ci
from scripts.clientflow_rotation_lock_review import lock_authority
from scripts.publish_clientflow_release import _open_secure_directory


def attempt():
    managed.require(ROOT == Path("/opt/display") and IS_PRODUCTION
        and engine.dialect.name == "postgresql" and machine.runtime_ready()
        and re.fullmatch(r"[a-f0-9]{40}", os.environ.get("RENDER_GIT_COMMIT", "")),
        "Machine installation requires the verified single-node runtime")
    policy = managed.current_policy()
    machine.require_current_scope(policy)
    if not machine.MACHINE_INSTALL_EXECUTION_ENABLED:
        return {"state": "history_compatible_baseline"}
    with Session(engine) as session:
        if machine.existing_attempt(session) is not None:
            return {"state": "already_attempted"}
    ci = collect_source_ci(policy.target["source_commit"])
    managed.require(ci is not None, "Original source CI unavailable")
    registry = managed.load_registry()
    root = _artifact_root()
    managed.require(root == Path("/var/data/clientflow-release-artifacts/store"), "Unexpected store")
    fd = _open_secure_directory(root)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        verified = registered_store_observations(inspect_store(root, require_three=True), registry)
        with engine.begin() as conn:
            lock_authority(conn)
            with Session(bind=conn, autoflush=False) as session:
                if machine.existing_attempt(session) is not None:
                    return {"state": "already_attempted"}
                client = session.get(managed.Client, machine.CLIENT_ID)
                managed.require(client is not None, "Designated physical test client missing")
                deployment = create_authorized_deployment(session, client_id=machine.CLIENT_ID,
                    requested_by_user_id=None, **policy.target, allow_downgrade=False,
                    reason="Automatisk installation til maskinkvalifikation",
                    managed_authority=machine.AUTHORITY,
                    managed_expected_source_version=policy.source["target_version"],
                    managed_expected_organization_id=client.organization_id,
                    machine_context={"store_fd": fd, "verified_store": verified, "source_ci": ci})
                session.flush()
                managed.require_slot(session, deployment)
                machine.bound_order(session, deployment)
                result = {"state": "ordered", "deployment_id": deployment.id}
        return result
    finally:
        os.close(fd)


def main():
    if sys.argv[1:] != ["--attempt-runtime"]:
        return 2
    try:
        print(json.dumps(attempt(), sort_keys=True))
        return 0
    except Exception as exc:
        # Never export exception text or raw client/credential records.
        print("MACHINE_INSTALLATION=WAIT:" + type(exc).__name__, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
