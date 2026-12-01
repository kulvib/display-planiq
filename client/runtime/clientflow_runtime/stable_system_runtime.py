"""Read-only process-origin evidence for the independent System runtime.

This does not rehash the generation, authorize a recovery, or change units.
The root-owned receipt is established by the separate sealed preparation step.
A matching pair of processes is an observation, not physical acceptance.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import stat
import sys
import uuid

from .config import ConfigurationError, load_secure_json

ROOT = Path("/usr/lib/clientflow/system-runtime")
PROBE = "stable_system_runtime_probe"
RELEASE_ID = re.compile(r"clientflow-\d+\.\d+\.\d+-seq-[1-9]\d*\Z")
SHA256 = re.compile(r"[0-9a-f]{64}\Z")
FIELDS = {"schema_version", "release_id", "release_sequence", "manifest_sha256",
          "bundle_sha256", "prepared_runtime_sha256"}


def _trusted(path, *, owner, directory=False, sealed=True, executable=False):
    meta = path.lstat()
    if (meta.st_uid != owner or not (stat.S_ISDIR(meta.st_mode) if directory else stat.S_ISREG(meta.st_mode))
            or meta.st_mode & 0o022):
        raise ValueError("Untrusted stable System runtime path")
    if not directory and meta.st_nlink != 1:
        raise ValueError("Unexpected stable System runtime link")
    if sealed:
        modes = {0o555} if directory or executable else {0o444, 0o555}
        if stat.S_IMODE(meta.st_mode) not in modes:
            raise ValueError("Unsealed stable System runtime path")
    return meta


def observe_generation(*, root=ROOT, owner=0, executable=None, process_executable=None, module_file=None):
    """Observe the *running* interpreter and module, not an installed file alone."""
    try:
        executable = Path(sys.executable if executable is None else executable)
        process_executable = Path(os.readlink("/proc/self/exe") if process_executable is None else process_executable)
        module_file = Path(__file__ if module_file is None else module_file)
        relative = executable.relative_to(root)
        if (len(relative.parts) != 4 or relative.parts[1:] != ("runtime", "bin", "python")
                or not RELEASE_ID.fullmatch(relative.parts[0]) or process_executable != executable):
            return None
        generation = root / relative.parts[0]
        runtime = generation / "runtime"
        module_relative = module_file.relative_to(runtime)
        if module_relative.parts[-2:] != ("clientflow_runtime", "stable_system_runtime.py"):
            return None
        if root == ROOT:
            for parent in reversed(root.parents):
                _trusted(parent, owner=owner, directory=True, sealed=False)
        _trusted(root, owner=owner, directory=True, sealed=False)
        _trusted(generation, owner=owner, directory=True)
        for file in (executable, module_file):
            parent = generation
            for component in file.relative_to(generation).parts[:-1]:
                parent /= component
                _trusted(parent, owner=owner, directory=True)
            _trusted(file, owner=owner, executable=file == executable)
        receipt_path = generation / "generation.json"
        receipt_meta = _trusted(receipt_path, owner=owner)
        if stat.S_IMODE(receipt_meta.st_mode) != 0o444:
            return None
        receipt = load_secure_json(receipt_path, max_bytes=4096, forbidden_mode_bits=0o222)
        if (set(receipt) != FIELDS or type(receipt["schema_version"]) is not int or receipt["schema_version"] != 1
                or receipt["release_id"] != generation.name
                or type(receipt["release_sequence"]) is not int
                or receipt["release_sequence"] != int(generation.name.rsplit("-seq-", 1)[1])
                or any(not isinstance(receipt[k], str) or not SHA256.fullmatch(receipt[k])
                       for k in ("manifest_sha256", "bundle_sha256", "prepared_runtime_sha256"))):
            return None
        return receipt
    except (OSError, ValueError, ConfigurationError, KeyError, TypeError):
        return None


def broker_observation(request, *, dispatcher_trusted):
    if (set(request) != {"action", "nonce"} or request["action"] != PROBE
            or not isinstance(request["nonce"], str) or str(uuid.UUID(request["nonce"])) != request["nonce"]):
        raise ValueError("Invalid stable System observation request")
    receipt = observe_generation()
    trusted = bool(receipt is not None and dispatcher_trusted())
    return {"nonce": request["nonce"], "generation": receipt, "dispatcher_trusted": trusted,
            "recovery_channel_authorized": False}


def agent_observation(socket_path, *, rpc):
    local = observe_generation()
    if local is None:
        # No additional socket call on ordinary active-release installations.
        return None
    nonce = str(uuid.uuid4())
    try:
        observed = rpc(socket_path, {"action": PROBE, "nonce": nonce}, timeout=2)
        matches = (isinstance(observed, dict)
                   and set(observed) == {"nonce", "generation", "dispatcher_trusted", "recovery_channel_authorized"}
                   and observed["nonce"] == nonce and observed["generation"] == local
                   and observed["dispatcher_trusted"] is True
                   and observed["recovery_channel_authorized"] is False)
    except (OSError, RuntimeError, ValueError):
        matches = False
    return {"generation": local, "broker_matches": matches, "recovery_channel_authorized": False}
