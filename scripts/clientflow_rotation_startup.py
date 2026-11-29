#!/usr/bin/env python3
"""Source-reviewed single-node startup rotation coordinator.

The checked-in review is initially disabled. No environment switch enables
it. A later reviewed source change must activate the exact successor registry
and review, after actual live inventory/backup/physical evidence is checked.
Root owns mount/journal; PostgreSQL authority stays with display_app via peer
auth on the existing local Unix socket. No PostgreSQL TCP or credentials.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import pwd
import select
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "backend"))

from service1.clientflow_managed_release_registry import (  # noqa: E402
    load_registry, release_record, validate_successor_registry,
)
from service1.clientflow_rotation_journal import intent_document, present, read_exact  # noqa: E402
from service1.clientflow_rotation_planning import fingerprint, plan_rotation  # noqa: E402
from service1.clientflow_rotation_transaction import (  # noqa: E402
    PersistentRotation, verify_inherited_mount,
)

MOUNT = Path("/var/data/clientflow-release-artifacts")
REVIEW = ROOT / "backend/service1/clientflow_1254_rotation_review.json"
REVIEW_SHA256 = "b4dbad3540accc4a08b48408df232d4d837850abae22c644a6ca2a8486ed3d18"
OLD = "480bda3606b2670f8dab1e333de963fda917793da0ec0d6db9311f7d97c58fb6"
NEW = "81d07459041120d1364b7cdaf1536165ed13e93e19dd5e366f4c5ce6c9796602"
DB_URL = "postgresql:///display?host=/run/display-postgres"
MAX_MESSAGE = 512 * 1024
TIMEOUT = 45


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def reviewed_transition():
    require(not REVIEW.is_symlink() and REVIEW.is_file() and REVIEW.stat().st_size <= MAX_MESSAGE,
            "Missing startup review")
    raw = REVIEW.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == REVIEW_SHA256, "Startup review changed")
    data = json.loads(raw)
    require(data["schema_version"] == 1 and type(data["activation_enabled"]) is bool,
            "Invalid startup review")
    current, proposed = data["old_registry"], data["new_registry"]
    validate_successor_registry(current, proposed)
    require((fingerprint(current), fingerprint(proposed)) == (OLD, NEW),
            "Unknown startup transition")
    observed = {row["snapshot"]["target_release_id"]: row["snapshot"]
                for row in data["archive_evidence"]["verified"]
                if row["downloaded_bytes_verified"] is True}
    require(len(observed) == len(data["archive_evidence"]["verified"]) == 5
            and set(observed) == {row["snapshot"]["target_release_id"] for row in proposed["releases"]}
            and all(snap == release_record(proposed, rid)["snapshot"] for rid, snap in observed.items()),
            "Review archive evidence differs")
    installations = {int(cid): rid for cid, rid in data["expected_installations"].items()}
    require(len(installations) == len(data["expected_installations"]) and
            all(cid > 0 for cid in installations), "Invalid installation inventory")
    # Deterministic contract from the independently audited snapshots. These
    # are not fresh live observations; execution must obtain those separately.
    plan = plan_rotation(current, proposed,
        stable_release_id=data["expected_control"]["stable_release_id"],
        control_revision=data["expected_control"]["revision"], installed=installations,
        verified_render={rid: observed[rid] for rid in current["retained_release_ids"]},
        verified_archive=observed,
        verified_staged={proposed["active"]["target_release_id"]: observed[proposed["active"]["target_release_id"]]},
        required_artifacts=[data["expected_control"]["stable_release_id"]],
        security_policy={"minimum_safe_release_sequence": 1239, "revoked_release_ids": []},
        database_blockers=[], unclassified_archive_tags=data["archive_evidence"]["unclassified_tags"])
    require(not plan["blockers"], "Reviewed rotation has blockers")
    return data, plan, observed, installations


def startup_mode(mount, fd, data, plan, binding):
    verify_inherited_mount(mount, fd)
    require(binding in (OLD, NEW), "Unreviewed deployed registry")
    if not data["activation_enabled"]:
        require(binding == OLD, "New registry requires explicit source activation")
        return "ordinary"
    # Both registry directions require the exact reviewed intent. Never allow
    # a malformed marker to reach PostgreSQL startup. An old binding without
    # a journal remains ordinary; the new binding must reconcile its store.
    if present(fd):
        read_exact(fd, intent_document(plan, plan["rotation_snapshots"]))
        return "rotation"
    return "rotation" if binding == NEW else "ordinary"


def write_message(stream, value):
    raw = json.dumps(value, separators=(",", ":"), ensure_ascii=True).encode() + b"\n"
    require(len(raw) <= MAX_MESSAGE, "Authority message too large")
    stream.write(raw)
    stream.flush()


def read_message(stream, timeout=TIMEOUT):
    """Unbuffered bounded line protocol; never wait forever on a partial line."""
    deadline = time.monotonic() + timeout
    chunks = bytearray()
    while len(chunks) <= MAX_MESSAGE:
        remaining = deadline - time.monotonic()
        require(remaining > 0 and bool(select.select([stream], [], [], remaining)[0]),
                "Authority response timeout")
        # A buffered stream could hide bytes from select. Both sides use raw
        # unbuffered file objects and messages are strictly request/response.
        chunk = os.read(stream.fileno(), min(4096, MAX_MESSAGE + 1 - len(chunks)))
        if not chunk:
            require(not chunks, "Truncated authority message")
            return None
        chunks.extend(chunk)
        if b"\n" in chunks:
            require(chunks.endswith(b"\n") and chunks.count(b"\n") == 1,
                    "Unexpected authority framing")
            return json.loads(chunks)
    raise RuntimeError("Authority message too large")


@contextmanager
def peer_scope(command, request):
    """Run a separate unprivileged peer-auth process with a held transaction."""
    process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, bufsize=0, close_fds=True)
    try:
        write_message(process.stdin, request)
        require(read_message(process.stdout) == {"ready": True}, "Authority worker not ready")

        def observe():
            require(process.poll() is None, "Authority worker exited")
            write_message(process.stdin, {"observe": True})
            result = read_message(process.stdout)
            require(isinstance(result, dict) and set(result) == {"registry_fingerprint", "control"},
                    "Authority worker refused observation")
            return result

        yield observe
        write_message(process.stdin, {"close": True})
        require(read_message(process.stdout) == {"closed": True}, "Authority worker did not close")
        require(process.wait(timeout=TIMEOUT) == 0, "Authority worker failed")
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        process.stdin.close()
        process.stdout.close()


def serve_authority(scope, incoming, outgoing):
    """Release the authority transaction before acknowledging clean closure."""
    with scope as observe:
        write_message(outgoing, {"ready": True})
        while True:
            command = read_message(incoming, timeout=300)
            if command is None:
                return
            if command == {"close": True}:
                break
            require(command == {"observe": True}, "Unknown authority command")
            write_message(outgoing, observe())
    write_message(outgoing, {"closed": True})


def worker():
    from service1.db import IS_PRODUCTION, engine
    from scripts.clientflow_rotation_lock_review import locked_rotation_authority
    require(os.geteuid() == pwd.getpwnam("display_app").pw_uid and IS_PRODUCTION
            and os.environ.get("DATABASE_URL") == DB_URL, "Local peer authority required")
    data, plan, expected, installations = reviewed_transition()
    require(data["activation_enabled"], "Startup rotation is not activated")
    incoming = sys.stdin.buffer
    outgoing = sys.stdout.buffer
    request = read_message(incoming)
    require(request == {"plan_sha256": fingerprint(plan), "verified_archive": expected},
            "Unexpected authority request")
    serve_authority(locked_rotation_authority(engine, data["old_registry"], data["new_registry"], plan,
        verified_archive=request["verified_archive"], external_installations=installations), incoming, outgoing)


def verify_fresh_archives(data, stage):
    """Fetch exact approved public bytes; no tokens, no archive mutations.

    The earlier independent CI audit verified provenance, tag, embedded bundle
    and hashes. Revalidate actual remote bytes and bundle structure before any
    filesystem transaction. A private-repo migration needs a reviewed
    authenticated archive reader; public downloads then fail closed.
    """
    from scripts.reconcile_clientflow_1251_store import verify_archive
    from scripts.verify_clientflow_managed_archive import verify_download
    result = {}
    for item in data["archive_evidence"]["verified"]:
        snap = item["snapshot"]
        rid = snap["target_release_id"]
        row = release_record(data["new_registry"], rid)
        tag = row["approval"]["github_release_tag"]
        pin = {"archive_url": "https://github.com/kulvib/display-planiq/releases/download/"
               + tag + "/clientflow-approved-" + snap["target_version"] + "-"
               + str(snap["target_release_sequence"]) + ".tar",
               "sha256": snap["bundle_sha256"], "size": snap["bundle_size"]}
        path = stage / (rid + ".tar")
        with path.open("xb") as target:
            verify_archive(pin, destination=target)
            target.flush()
            os.fsync(target.fileno())
        verify_download(path, row)
        result[rid] = snap
        if rid != data["new_registry"]["active"]["target_release_id"]:
            path.unlink()
    return result


def execute_startup(fd):
    require(ROOT == Path("/opt/display") and os.geteuid() == 0 and os.getppid() == 1
            and os.environ.get("DATABASE_URL") == DB_URL
            and os.environ.get("CLIENTFLOW_QUALIFICATION_ENABLED", "0") == "0",
            "Single-node startup context required")
    data, plan, expected, _ = reviewed_transition()
    binding = fingerprint(load_registry())
    require(startup_mode(MOUNT, fd, data, plan, binding) == "rotation",
            "No reviewed rotation at startup")
    require((Path("/tmp").stat().st_dev != MOUNT.stat().st_dev), "Archive staging must be off mount")
    # Never infer permission from a receipt or a locally present TAR.
    with tempfile.TemporaryDirectory(prefix="clientflow-startup-archive-", dir="/tmp") as tmp:
        stage = Path(tmp)
        verified = verify_fresh_archives(data, stage)
        require(verified == expected, "Fresh independent archive bytes differ")
        request = {"plan_sha256": fingerprint(plan), "verified_archive": verified}
        command = ["gosu", "display_app", sys.executable, "-u", str(Path(__file__)), "--authority-worker"]
        with PersistentRotation(MOUNT, plan,
                authority_scope=lambda: peer_scope(command, request),
                artifact_owner=pwd.getpwnam("display_app").pw_uid,
                inherited_mount_fd=fd) as rotation:
            state = rotation.observe()
            if not state["pending_intent"] and not state["completion_present"]:
                # Fresh source-controlled activation only. A complete staged
                # copy is reused, and an interrupted partial is safely resumed.
                rotation.stage_from(stage / (plan["incoming"] + ".tar"))
            result = rotation.recover(begin=True)
            require(result["pending_intent_cleared"] is True
                    and result["registry_sha256"] == binding,
                    "Rotation completion not bound to deployed registry")
            expected_ids = plan["after"] if binding == NEW else plan["before"]
            require(set(rotation._observe("active")) == set(expected_ids),
                    "Final startup inventory differs")
    require(not present(fd), "Rotation journal still pending")
    print("DISPLAY_ROTATION_STARTUP_FILESYSTEM=COMPLETE")


def main():
    try:
        if sys.argv[1:] == ["--authority-worker"]:
            worker()
            return 0
        require(len(sys.argv) == 3 and sys.argv[2] == "9", "Invalid startup invocation")
        require(os.geteuid() == 0 and ROOT == Path("/opt/display"), "Root entrypoint required")
        fd = int(sys.argv[2])
        if sys.argv[1] == "--preflight":
            data, plan, _, _ = reviewed_transition()
            print(startup_mode(MOUNT, fd, data, plan, fingerprint(load_registry())))
        elif sys.argv[1] == "--execute":
            execute_startup(fd)
        else:
            raise RuntimeError("Unknown startup mode")
        return 0
    except Exception as exc:
        # Never log connection strings, user records or credentials.
        print("DISPLAY_ROTATION_STARTUP=STOP:" + type(exc).__name__, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
