#!/usr/bin/env python3
"""Attended one-time read-only survey for the immutable 1254 source.

Execute only from a separately source-pinned file on Viborg1 after the
authenticated 1255 outgoing recovery and closed 1254 promotion. Uses the
existing Update DPoP credential and sends no secret bytes to stdout.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import uuid

SOURCE = "clientflow-1.4.4-seq-1254"
TARGET = "clientflow-1.4.5-seq-1255"
PREVIOUS = "clientflow-1.4.2-seq-1252"
SOURCE_SHA = "47506835d899e7e6f826c80281862adff20056174721e182c81126042fb18637"
TARGET_SHA = "2b00fdeae09e28fd216f114a6dba53ec02607c63c8af9040e06124b7b2baa57a"


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


@contextmanager
def existing_lock(path, mode):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    try:
        meta = os.fstat(fd)
        require(stat.S_ISREG(meta.st_mode) and meta.st_uid == 0
                and not meta.st_mode & 0o077, "Unsafe existing lock")
        fcntl.flock(fd, mode | fcntl.LOCK_NB)
        current = path.lstat()
        require((meta.st_dev, meta.st_ino) == (current.st_dev, current.st_ino), "Lock replaced")
        yield
    finally:
        os.close(fd)


def collect():
    require(os.geteuid() == 0 and sys.stdin.isatty(), "Attended root console required")
    active = Path("/opt/clientflow/active")
    require(active.is_symlink() and active.resolve(strict=True) == Path("/opt/clientflow/releases") / SOURCE,
            "Wrong installed source")
    sys.path.insert(0, str(active / "release/lib"))
    from clientflow_release import transaction as txn
    from clientflow_release import install_coordinator
    from clientflow_release.filesystem import load_secure_json

    layout = txn.Layout()
    controller = Path("/var/lib/clientflow/update-controller")
    coord = Path("/var/lib/clientflow/install-coordinator")
    with existing_lock(controller / "controller.lock", fcntl.LOCK_EX), \
         existing_lock(coord / "coordinate.lock", fcntl.LOCK_EX), \
         existing_lock(layout.lock_file, fcntl.LOCK_SH):
        require(install_coordinator._load(coord) is None, "Installation coordinator occupied")
        state = txn.load_state(layout)
        require(txn._definition_client_id(layout, None) == 3
                and txn._read_active_release_id(layout) == SOURCE
                and state["active_release_id"] == SOURCE and state["previous_release_id"] is None
                and type(state["highest_release_sequence"]) is int and state["highest_release_sequence"] == 1255
                and state["staged_release_id"] is None and state["activation_intent"] is None
                and not state.get("rollback_reports", {}) and not state.get("retention_intent"),
                "Exact idle restored release state required")
        cs = load_secure_json(controller / "state.json", max_bytes=1024*1024)
        require(cs.get("schema_version") == 1 and cs.get("phase") == "idle"
                and cs.get("deployment") is None and cs.get("previous_release_id") is None
                and cs.get("reboot_boundary") is None, "Controller not idle")
        advisory = txn.release_inventory(layout)
        require(advisory["blockers"] == [] and advisory["deletion_authorized"] is False
                and advisory["registered_count"] == advisory["directory_count"]
                and all(row["manifest_matches_journal"] for row in advisory["releases"]),
                "Local inventory incomplete")
        records = []
        for rid, record in sorted(state["installed"].items()):
            root = layout.releases / rid
            manifest = load_secure_json(root / "release-manifest.json", forbidden_mode_bits=0o022)
            require(txn._manifest_digest(manifest) == record["manifest_sha256"]
                    and manifest["release_id"] == rid, "Local manifest differs")
            provenance = txn._manifest_provenance(manifest, bundle_size=record["bundle_size"],
                                                  bundle_sha256=record["bundle_sha256"])
            txn._assert_record_provenance(record, provenance)
            if rid in {SOURCE, TARGET, PREVIOUS}:
                txn._validate_prepared_release_tree(root, manifest)
            records.append({"target_release_id": rid, "target_version": record["version"],
                            "target_release_sequence": record["release_sequence"],
                            **provenance, "manifest_sha256": record["manifest_sha256"]})
        require(state["installed"][SOURCE]["bundle_sha256"] == SOURCE_SHA
                and state["installed"][TARGET]["bundle_sha256"] == TARGET_SHA
                and txn.load_state(layout) == state
                and install_coordinator._load(coord) is None, "Local approved retry differs")
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        require(str(uuid.UUID(boot)) == boot, "Invalid boot identity")
        require(PREVIOUS in state["installed"], "Historical predecessor record missing")
        inventory = {"active_release_id": SOURCE, "previous_release_id": None,
                     "highest_release_sequence": 1255, "records": records}
        digest = hashlib.sha256(json.dumps(inventory, sort_keys=True, separators=(",", ":"),
            ensure_ascii=True, allow_nan=False).encode()).hexdigest()
        return {"boot_id": boot, "observed_at": datetime.now(timezone.utc).isoformat(),
                "inventory_sha256": digest, "inventory": inventory}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--deployment-id", required=True)
    parser.add_argument("--registry-fingerprint", required=True)
    args = parser.parse_args()
    require(str(uuid.UUID(args.deployment_id)) == args.deployment_id
            and re.fullmatch(r"[a-f0-9]{64}", args.registry_fingerprint), "Exact review binding required")
    body = {**collect(), "registry_fingerprint": args.registry_fingerprint}
    from clientflow_release.updater_config import UpdaterConfig
    from clientflow_release.updater_transport import UpdaterTransport
    config = UpdaterConfig.from_paths(credential_file=Path("/etc/clientflow/update/credential.json"),
        private_key=Path("/etc/clientflow/update/private-key.pem"), state_root=Path("/var/lib/clientflow/updater"))
    require(config.client_id == 3, "Wrong Update credential")
    transport = UpdaterTransport(config)
    result = transport._json_request(method="POST",
        path="/api/clientflow-update/deployments/"+args.deployment_id+"/legacy-rotation-inventory",
        payload=body, access_token=transport.issue_access_token())
    require(isinstance(result, dict) and set(result) == {"survey_id", "registry_fingerprint",
                "inventory_sha256", "protocol", "rotation_authorized", "deletion_authorized"}
            and str(uuid.UUID(result["survey_id"])) == result["survey_id"]
            and result["registry_fingerprint"] == args.registry_fingerprint
            and result["inventory_sha256"] == body["inventory_sha256"]
            and result["protocol"] == "legacy_update_v1"
            and result["rotation_authorized"] is False and result["deletion_authorized"] is False,
            "Legacy survey receipt differs")
    print(json.dumps(result, sort_keys=True))
    print("AUTHENTICATED_LEGACY_INVENTORY=PASS")
    print("CLIENT_STATE_CHANGED=NO")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("LEGACY_ROTATION_INVENTORY_STOP:"+type(exc).__name__, file=sys.stderr)
        raise SystemExit(1)
