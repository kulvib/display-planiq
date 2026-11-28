"""Root-only, deployment-scoped qualification fault before stable promotion.

The normal boot and ordinary update path are inert. Only a root receipt for the
currently held update operation, candidate, source and exact installed bytes
causes the intentional startup failure. The original source controller owns
the rollback. No release file, symlink, coordinator or transaction is mutated.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import uuid

RID = re.compile(r"clientflow-\d+\.\d+\.\d+-seq-[1-9]\d*\Z")
SHA = re.compile(r"[a-f0-9]{64}\Z")
KEYS = {"schema_version", "mode", "deployment_id", "client_id", "source_release_id",
        "source_bundle_sha256", "target_release_id", "target_bundle_sha256"}


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def trusted_json(path, *, optional=False, limit=8*1024*1024):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        if optional:
            return None
        raise
    try:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
                and not info.st_mode & 0o077 and info.st_size <= limit,
                "Untrusted qualification input")
        with os.fdopen(os.dup(fd), "rb") as stream:
            raw = stream.read(limit+1)
        require(len(raw) <= limit, "Oversized qualification input")
        document = json.loads(raw)
        require(isinstance(document, dict), "Invalid qualification input")
        return document
    finally:
        os.close(fd)


def validate_receipt(document):
    require(isinstance(document, dict) and set(document) == KEYS
            and type(document["schema_version"]) is int and document["schema_version"] == 1
            and document["mode"] == "fail_before_stable_promotion"
            and type(document["client_id"]) is int and document["client_id"] > 0
            and str(uuid.UUID(document["deployment_id"])) == document["deployment_id"]
            and all(isinstance(document[k], str) and RID.fullmatch(document[k])
                    for k in ("source_release_id", "target_release_id"))
            and all(isinstance(document[k], str) and SHA.fullmatch(document[k])
                    for k in ("source_bundle_sha256", "target_bundle_sha256"))
            and int(document["target_release_id"].rsplit("-seq-",1)[1]) >
                int(document["source_release_id"].rsplit("-seq-",1)[1]),
            "Invalid qualification receipt")
    return document


def receipt_digest(document):
    return hashlib.sha256(json.dumps(validate_receipt(document), sort_keys=True,
        separators=(",", ":"), ensure_ascii=True).encode("ascii")).hexdigest()


def receipt_directory(root, *, create=False):
    directory = root / "var/lib/clientflow/qualification"
    if create:
        directory.mkdir(mode=0o700, exist_ok=True)
        parent_fd = os.open(directory.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(parent_fd)
        finally:
            os.close(parent_fd)
    if not directory.exists() and not directory.is_symlink() and not create:
        return None
    info = directory.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid()
            and stat.S_IMODE(info.st_mode) == 0o700, "Untrusted qualification directory")
    return directory


def active_release(root):
    active = root / "opt/clientflow/active"
    require(active.is_symlink(), "Missing active release link")
    target = active.resolve(strict=True)
    require(target.parent == (root / "opt/clientflow/releases").resolve(strict=True)
            and RID.fullmatch(target.name), "Invalid active release identity")
    return target


def should_fail(root=Path("/")):
    # Do not even read a receipt during ordinary boot or source restoration.
    coordinator = trusted_json(root / "var/lib/clientflow/install-coordinator/state.json", optional=True)
    if coordinator is None or coordinator.get("owner") != "update_clientflow":
        return False
    operation = coordinator.get("operation_id")
    require(str(uuid.UUID(operation)) == operation, "Invalid update operation")
    directory = receipt_directory(root)
    if directory is None:
        return False
    path = directory / (operation + ".json")
    if not path.exists() and not path.is_symlink():
        return False
    state = trusted_json(root / "var/lib/clientflow/release/state.json")
    intent = state.get("activation_intent")
    active = active_release(root)
    if not isinstance(intent, dict) or intent.get("release_id") != active.name:
        return False
    document = validate_receipt(trusted_json(path, limit=4096))
    identity = trusted_json(root / "etc/clientflow/identity.json")
    require(str(identity.get("CLIENT_ID", identity.get("client_id"))) == str(document["client_id"]),
            "Qualification receipt belongs to a different client")
    require(coordinator == {"schema_version":1,"owner":"update_clientflow","operation_id":operation}
            and document["deployment_id"] == operation and document["target_release_id"] == active.name
            and state.get("active_release_id") == document["source_release_id"]
            and state.get("staged_release_id") == document["target_release_id"]
            and intent.get("previous_release_id") == document["source_release_id"],
            "Qualification does not bind this activation")
    installed = state.get("installed", {})
    require(all(installed.get(document[side+"_release_id"], {}).get("bundle_sha256")
                    == document[side+"_bundle_sha256"] for side in ("source","target")),
            "Qualification receipt does not bind installed bytes")
    return True


def persist_receipt(root, document):
    validate_receipt(document)
    directory = receipt_directory(root, create=True)
    path = directory / (document["deployment_id"] + ".json")
    raw = (json.dumps(document, sort_keys=True, separators=(",", ":"))+"\n").encode("ascii")
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        require(trusted_json(path, limit=4096) == document, "Existing receipt differs; stop")
    else:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    return receipt_digest(document)


def prepare_and_arm(deployment_id, expected_client_id, expected_target_id, expected_target_sha):
    """Run on a physically attended host from a separately verified source file.

    Use the installed 1252-compatible Update transport. No credentials printed,
    no timer/service modifications, no local release state writes.
    """
    root = Path("/")
    require(os.geteuid() == 0 and sys.stdin.isatty(), "Root attended console required")
    require(str(uuid.UUID(deployment_id)) == deployment_id and expected_client_id > 0
            and RID.fullmatch(expected_target_id) and SHA.fullmatch(expected_target_sha),
            "Exact qualification identity required")
    active = active_release(root)
    sys.path.insert(0, str(active / "release/lib"))
    from clientflow_release.updater_config import UpdaterConfig
    from clientflow_release.updater_transport import UpdaterTransport
    from clientflow_release.transaction import Layout, _validate_prepared_release_tree
    from clientflow_release.filesystem import load_secure_json

    config = UpdaterConfig.from_paths(credential_file=Path("/etc/clientflow/update/credential.json"),
        private_key=Path("/etc/clientflow/update/private-key.pem"), state_root=Path("/var/lib/clientflow/updater"))
    require(config.client_id == expected_client_id, "Wrong Update identity")
    transport = UpdaterTransport(config)
    token = transport.issue_access_token()
    endpoint = "/api/clientflow-update/deployments/"+deployment_id+"/qualification-arm"
    document = validate_receipt(transport._json_request(method="GET", path=endpoint, access_token=token))
    require(document["deployment_id"] == deployment_id and document["client_id"] == expected_client_id
            and document["target_release_id"] == expected_target_id
            and document["target_bundle_sha256"] == expected_target_sha
            and document["source_release_id"] == active.name, "Backend order differs from reviewed identity")
    layout = Layout()
    state = trusted_json(layout.state_file)
    require(state.get("active_release_id") == active.name and state.get("activation_intent") is None
            and state.get("installed", {}).get(active.name, {}).get("bundle_sha256") == document["source_bundle_sha256"],
            "Unverified local source release")
    require(trusted_json(root / "var/lib/clientflow/install-coordinator/state.json", optional=True) is None,
            "Another installation is active")
    manifest = load_secure_json(active / "release-manifest.json", forbidden_mode_bits=0o022)
    _validate_prepared_release_tree(active, manifest)
    digest = persist_receipt(root, document)
    # Arm only after durable local receipt. If the response is lost, never
    # delete the receipt; inspect backend order and normal recovery state.
    result = transport._json_request(method="POST", path=endpoint, access_token=token,
                                    payload={"receipt_sha256":digest})
    require(result == {"deployment_id":deployment_id,"armed":True}, "Arming response not verified")
    print("QUALIFICATION_ARMED="+deployment_id, flush=True)


def main():
    require(os.geteuid() == 0, "Qualification guard requires root")
    if len(sys.argv) == 1:
        if should_fail():
            print("CLIENTFLOW_QUALIFICATION_EXPECTED_FAILURE_BEFORE_STABLE_PROMOTION", file=sys.stderr, flush=True)
            return 42
        return 0
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arm", action="store_true", required=True)
    parser.add_argument("--confirm-local-console", action="store_true", required=True)
    parser.add_argument("--deployment-id", required=True)
    parser.add_argument("--client-id", type=int, required=True)
    parser.add_argument("--target-release-id", required=True)
    parser.add_argument("--target-sha256", required=True)
    args = parser.parse_args()
    prepare_and_arm(args.deployment_id, args.client_id, args.target_release_id, args.target_sha256)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print("CLIENTFLOW_QUALIFICATION_STOP:"+type(exc).__name__, file=sys.stderr)
        raise SystemExit(1)
