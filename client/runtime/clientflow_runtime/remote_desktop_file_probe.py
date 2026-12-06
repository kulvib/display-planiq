"""Bounded file-channel challenge using the production FileArea implementation.

Only a fixed-size, non-user payload in a private ephemeral directory beneath
the existing agent-owned staging root. No caller path, user-home access,
command execution or persistent test files.
"""
from __future__ import annotations

import base64
import hashlib
from pathlib import Path
import tempfile
import uuid

from .remote_desktop_files import FileArea

REQUEST = "machine_file_probe_v1"
RESULT = "machine_file_probe_result_v1"
ERROR = "machine_file_probe_error_v1"
CAPABILITY = "file_round_trip_probe"
SIZE = 64
NAME = "challenge.bin"


def run_file_probe(message, staging_root):
    if (not isinstance(message, dict)
            or set(message) != {"type", "session_id", "data", "size_bytes", "sha256"}
            or message["type"] != REQUEST
            or type(message["size_bytes"]) is not int or message["size_bytes"] != SIZE
            or not isinstance(message["data"], str) or len(message["data"]) != 88
            or not isinstance(message["session_id"], str)
            or str(uuid.UUID(message["session_id"])) != message["session_id"]):
        raise ValueError("Invalid machine file challenge")
    raw = base64.b64decode(message["data"], validate=True)
    digest = hashlib.sha256(raw).hexdigest()
    if len(raw) != SIZE or digest != message["sha256"]:
        raise ValueError("Invalid machine file challenge bytes")
    session_id = message["session_id"]
    transfer_id = uuid.uuid4().hex
    # The ordinary agent's private staging root is already validated at
    # FileArea initialization. Never create a directory in kiosk home.
    with tempfile.TemporaryDirectory(prefix="qualification-", dir=staging_root) as tmp:
        base = Path(tmp)
        root = base / "files"
        root.mkdir(mode=0o700)
        area = FileArea(root, base / "uploads")
        try:
            offer = area.upload_offer(session_id, {
                "transfer_id": transfer_id, "path": NAME, "size_bytes": SIZE,
                "sha256": digest})
            if offer != {"accepted": True, "transfer_id": transfer_id}:
                raise ValueError("Machine file offer differs")
            for offset in (0, SIZE // 2):
                response = area.upload_chunk(session_id, {
                    "transfer_id": transfer_id, "offset": offset,
                    "data": base64.b64encode(raw[offset:offset+SIZE//2]).decode("ascii")})
                if response.get("accepted") is not True:
                    raise ValueError("Machine file chunk rejected")
            uploaded = area.upload_complete(session_id, {"transfer_id": transfer_id})
            if uploaded != {"accepted": True, "transfer_id": transfer_id,
                             "path": NAME, "size_bytes": SIZE, "sha256": digest}:
                raise ValueError("Machine file commit differs")
            # Return the real FileArea download frames, never the request
            # buffer or a caller-provided digest in lieu of readback.
            frames = list(area.download_messages(session_id, transfer_id, NAME))
            if len(frames) != 3:
                raise ValueError("Unexpected machine file download framing")
            removed = area.operation("file_delete_request", {"path": NAME})
            if removed != {"operation": "delete", "path": NAME}:
                raise ValueError("Machine file cleanup differs")
        finally:
            area.close_session(session_id)
    return {"type": RESULT, "session_id": session_id, "frames": frames, "cleanup": True}
