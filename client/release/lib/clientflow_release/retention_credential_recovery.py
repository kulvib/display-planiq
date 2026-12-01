"""Root-only, journal-bound recovery of the updater's revoked credential.

The operator verifies the new key fingerprint out of band and enters the
short-lived code without echo. The old identity is never reactivated.
A staged receipt survives interruption between publishing the key and its
metadata. No retention mutation or installation-claim release occurs here.
Caller holds the canonical ControllerLock.
"""
from __future__ import annotations

from copy import deepcopy
import getpass
import os
from pathlib import Path
import re
from types import SimpleNamespace
import uuid
import warnings

from . import install_coordinator, retention_controller as rc, transaction as txn
from .enrollment import validate_backend_url
from .filesystem import atomic_write_bytes, atomic_write_json, fsync_directory, load_secure_json
from .local_retention import require, _trusted, _digest
from .update_auth import generate_update_key, public_material, UPDATE_TOKEN_AUDIENCE
from .updater_config import UpdaterConfig
from .updater_transport import UpdaterTransport


def _paths(layout, *, operation_kind="retention"):
    require(operation_kind in {"retention","rollback"},"Unknown credential recovery kind")
    root = layout.path("/etc/clientflow/update")
    outer = root / (operation_kind+"-recovery")
    return root, outer, outer / "update"


def _private_json(path):
    _trusted(path, owner=os.geteuid(), private=True)
    return load_secure_json(path, max_bytes=65536)


def _uuid(value):
    try:
        return isinstance(value, str) and str(uuid.UUID(value)) == value
    except (ValueError, TypeError, AttributeError):
        return False


def _baseline(value):
    require(isinstance(value, dict) and value.get("schema_version") == 1
            and type(value.get("client_id")) is int and value["client_id"] > 0
            and _uuid(value.get("credential_id"))
            and isinstance(value.get("key_id"), str) and re.fullmatch(r"[a-f0-9]{32}", value["key_id"])
            and value.get("algorithm") == "Ed25519"
            and value.get("token_audience") == UPDATE_TOKEN_AUDIENCE
            and all(isinstance(value.get(k), str) and value[k] for k in ("access_token_issuer", "access_token_audience"))
            and validate_backend_url(value.get("backend_url", "")) == value["backend_url"],
            "Invalid local update credential metadata")
    return value


def _journal(layout, client_id, *, operation_kind="retention"):
    if operation_kind=="rollback":
        from .rollback_credential_recovery import journal
        return journal(layout,client_id)
    require(operation_kind=="retention","Unknown credential recovery kind")
    data = rc._load(layout, SimpleNamespace(client_id=client_id))
    require(_uuid(data["credential_id"]), "Invalid original retention credential")
    plan = data["context"]["plan"]
    binding = install_coordinator.snapshot(root=rc._coord_root(layout))
    require(binding == rc._binding(plan) or (binding is None and data["closure"] is not None),
            "Exact local retention claim required")
    return data


def _save(stage, state):
    atomic_write_json(stage / "stage.json", state, mode=0o600)


def _load_stage(layout, *, create, operation_kind="retention"):
    require(layout.root != Path("/") or os.geteuid() == 0, "Retention credential recovery requires root")
    root, outer, stage = _paths(layout,operation_kind=operation_kind)
    _trusted(root, owner=os.geteuid(), directory=True, private=True)
    if not outer.exists() and not outer.is_symlink():
        require(create, "Prepare the recovery key first")
        outer.mkdir(mode=0o700)
        fsync_directory(root)
    _trusted(outer, owner=os.geteuid(), directory=True, private=True)
    if not stage.exists() and not stage.is_symlink():
        require(create, "Prepare the recovery key first")
        stage.mkdir(mode=0o700)
        fsync_directory(outer)
    _trusted(stage, owner=os.geteuid(), directory=True, private=True)
    require(set(p.name for p in stage.iterdir()) <= {"stage.json", "private-key.pem", "credential.json"},
            "Unrecognized recovery stage content")
    state_path = stage / "stage.json"
    if not state_path.exists() and not state_path.is_symlink():
        require(create and not any(stage.iterdir()), "Unrecognized incomplete recovery stage")
        baseline = _baseline(_private_json(root / "credential.json"))
        data = _journal(layout, baseline["client_id"],operation_kind=operation_kind)
        state = {"schema_version": 1, "operation_id": data["context"]["plan"]["operation_id"],
                 "original_credential_id": data["credential_id"], "baseline": baseline,
                 "key_id": None, "receipt": None}
        if operation_kind=="rollback":
            state["request_sha256"]=data["reservation"]["reservation_sha256"]
        _save(stage, state)
    else:
        state = _private_json(state_path)
        require(set(state) == {"schema_version", "operation_id", "original_credential_id",
                               "baseline", "key_id", "receipt"} | ({"request_sha256"} if operation_kind=="rollback" else set()) and state["schema_version"] == 1,
                "Invalid recovery stage")
        baseline = _baseline(state["baseline"])
        data = _journal(layout, baseline["client_id"],operation_kind=operation_kind)
        if state["operation_id"] != data["context"]["plan"]["operation_id"]:
            require(create and state["receipt"] is not None
                    and not (stage / "private-key.pem").exists() and not (stage / "private-key.pem").is_symlink()
                    and set(p.name for p in stage.iterdir()) == {"stage.json"}
                    and _private_json(root / "credential.json") == state["receipt"],
                    "Recovery stage belongs to another operation")
            live_key = root / "private-key.pem"
            _trusted(live_key, owner=os.geteuid(), private=True)
            require(public_material(live_key)[1] == state["key_id"], "Previous recovery key differs")
            state = {"schema_version": 1, "operation_id": data["context"]["plan"]["operation_id"],
                     "original_credential_id": data["credential_id"], "baseline": state["receipt"],
                     "key_id": None, "receipt": None}
            if operation_kind=="rollback":
                state["request_sha256"]=data["reservation"]["reservation_sha256"]
            _save(stage, state)
        require(state["original_credential_id"] == data["credential_id"],
                "Recovery stage belongs to another operation")
    if operation_kind=="rollback":
        require(state["request_sha256"]==data["reservation"]["reservation_sha256"],
                "Rollback recovery request hash differs")
    return root, outer, stage, state, data


def _staged_key(stage, state, *, create):
    key = stage / "private-key.pem"
    if not key.exists() and not key.is_symlink():
        require(create and state["key_id"] is None and state["receipt"] is None,
                "Staged recovery private key is missing")
        generate_update_key(key)
    _trusted(key, owner=os.geteuid(), private=True)
    pem, key_id, _, _ = public_material(key)
    require(key_id != state["baseline"]["key_id"] and
            (state["key_id"] is None or state["key_id"] == key_id),
            "Recovery key fingerprint differs")
    if state["key_id"] is None:
        state["key_id"] = key_id
        _save(stage, state)
    return key, pem


def prepare(*, layout=txn.Layout(),operation_kind="retention"):
    _, _, stage, state, _ = _load_stage(layout, create=True,operation_kind=operation_kind)
    if state["receipt"] is not None and not (stage / "private-key.pem").exists():
        require(_private_json(_paths(layout,operation_kind=operation_kind)[0] / "credential.json") == state["receipt"], "Recovery receipt differs")
        return {"status": "recovery_credential_already_installed", "client_id": state["baseline"]["client_id"],
                "operation_id": state["operation_id"], "key_id": state["key_id"], "credential_installed": True}
    _staged_key(stage, state, create=True)
    return {"status": "recovery_key_prepared", "client_id": state["baseline"]["client_id"],
            "operation_id": state["operation_id"], "key_id": state["key_id"],
            "credential_installed": False}


def _config(layout, stage, state, key):
    value = deepcopy(state["receipt"] or state["baseline"])
    value["key_id"] = state["key_id"]
    path = stage / "credential.json"
    atomic_write_json(path, value, mode=0o600)
    ca = value.get("tls_ca_file")
    if ca:
        require(isinstance(ca, str) and ca.startswith("/"), "Invalid recovery CA path")
        ca = layout.path(ca)
        _trusted(ca, owner=os.geteuid())
    return UpdaterConfig.from_paths(credential_file=path, private_key=key,
        state_root=layout.path("/var/lib/clientflow/updater"), ca_file_override=ca)


def _receipt(state, response):
    baseline = state["baseline"]
    require(isinstance(response, dict) and response.get("client_id") == baseline["client_id"]
            and _uuid(response.get("id")) and response["id"] != state["original_credential_id"]
            and _uuid(response.get("rotated_from_credential_id"))
            and response["rotated_from_credential_id"] != response["id"]
            and response.get("key_id") == state["key_id"]
            and response.get("revoked_at") is None
            and all(response.get(k) == baseline[k] for k in (
                "algorithm", "token_audience", "access_token_issuer", "access_token_audience")),
            "Replacement credential receipt differs")
    return {**baseline, "credential_id": response["id"], "key_id": response["key_id"]}


def _verify_binding(transport, data, *, operation_kind="retention"):
    if operation_kind=="rollback":
        from .rollback_credential_recovery import verify_binding
        return verify_binding(transport,data)
    require(operation_kind=="retention","Unknown credential recovery kind")
    operation_id = data["context"]["plan"]["operation_id"]
    token = transport.issue_access_token()
    reservation = data["reservation"]
    if reservation is None:
        inventory = data["context"]["inventory"]
        reply = transport.reserve_local_retention(token, operation_id=operation_id, inventory=inventory,
            expected_inventory_sha256=_digest(inventory), recover_only=True)
        reservation = rc._reservation(data, reply)
        token = transport.issue_access_token()
    reply = transport.local_retention_status(token, operation_id=operation_id,
        reservation_sha256=reservation["reservation_sha256"])
    require(rc._reservation(data, reply) == reservation
            and reply["state"] in {"execution_fenced", "abandoned", "reconciled"},
            "Replacement credential not bound to the exact recoverable reservation")


def _prompt():
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        return getpass.getpass("Retention recovery code (not echoed): ").strip()


def install(*, layout=txn.Layout(), code_provider=_prompt, transport_factory=UpdaterTransport,
            checkpoint=lambda _: None, recover_receipt=False,operation_kind="retention"):
    root, outer, stage, state, data = _load_stage(layout, create=False,operation_kind=operation_kind)
    staged_key = stage / "private-key.pem"
    if not staged_key.exists() and not staged_key.is_symlink() and state["receipt"] is not None:
        # A previous invocation may have completed the pair and been killed
        # during staging cleanup. Verify the installed pair, never regenerate.
        require(_private_json(root / "credential.json") == state["receipt"], "Recovery cleanup identity differs")
        key = root / "private-key.pem"
        _trusted(key, owner=os.geteuid(), private=True)
        pem, observed, _, _ = public_material(key)
        require(observed == state["key_id"], "Recovery cleanup key differs")
    else:
        key, pem = _staged_key(stage, state, create=False)
    if state["receipt"] is None:
        config = _config(layout, stage, state, key)
        transport = transport_factory(config)
        response = None
        if recover_receipt:
            from .updater_transport import UpdaterHTTPError
            try:
                response = (transport.recover_rollback_credential_receipt(state["operation_id"],pem)
                            if operation_kind=="rollback" else
                            transport.recover_retention_credential_receipt(state["operation_id"],pem))
            except UpdaterHTTPError as exc:
                if exc.status != 401:
                    raise
        if response is None:
            code = code_provider()
            require(isinstance(code, str) and re.fullmatch(r"cfup_[A-Za-z0-9_-]{43}", code),
                    "Invalid recovery code format")
            try:
                response = transport.provision_retention_credential(code, pem)
            finally:
                code = None
        state["receipt"] = _receipt(state, response)
        _save(stage, state)
        checkpoint("receipt_durable")
    else:
        saved = _baseline(state["receipt"])
        require(saved["credential_id"] != state["original_credential_id"]
                and saved == {**state["baseline"], "credential_id": saved["credential_id"],
                              "key_id": state["key_id"]}, "Invalid durable credential receipt")
    config = _config(layout, stage, state, key)
    _verify_binding(transport_factory(config), data,operation_kind=operation_kind)
    checkpoint("binding_verified")
    # Both files are root-only atomic replacements. A crash between them may
    # briefly make the service fail closed; the durable staged key and receipt
    # remain available for the same command to retry under ControllerLock.
    if key != root / "private-key.pem":
        atomic_write_bytes(root / "private-key.pem", key.read_bytes(), mode=0o600)
    checkpoint("key_published")
    atomic_write_json(root / "credential.json", state["receipt"], mode=0o600)
    checkpoint("credential_published")
    installed = UpdaterConfig.from_paths(credential_file=root / "credential.json",
        private_key=root / "private-key.pem", state_root=config.state_root, ca_file_override=config.ca_file)
    require(installed.credential_id == config.credential_id and installed.key_id == config.key_id,
            "Installed replacement credential differs")
    # Do not remove the only resume evidence before the pair is durable.
    for name in ("credential.json", "private-key.pem"):
        path = stage / name
        if path.exists() or path.is_symlink():
            _trusted(path, owner=os.geteuid(), private=True)
            path.unlink()
            fsync_directory(stage)
    return {"status": "recovery_credential_installed", "operation_id": state["operation_id"],
            "client_id": config.client_id, "credential_id": config.credential_id,
            "key_id": config.key_id,
            ("rollback_completed" if operation_kind == "rollback" else "retention_completed"): False}



def remote(request, *, layout=txn.Layout(), transport_factory=UpdaterTransport,
           operation_kind="retention"):
    """Fixed-function root broker request, no human-entered key or code.

    The caller selects the protocol; the request cannot switch operation kind.
    Rollback recovery is bound to the exact original request digest.
    """
    require(operation_kind in {"retention", "rollback"}, "Invalid remote recovery kind")
    preparing = operation_kind + "_recovery_prepare"
    installing = operation_kind + "_recovery_install"
    hash_field = "request_sha256" if operation_kind == "rollback" else "reservation_sha256"
    require(isinstance(request, dict) and request.get("action") in {preparing, installing},
            "Invalid remote recovery action")
    expected = {"action", "client_id", "operation_id", hash_field}
    if request["action"] == installing:
        expected |= {"key_id", "receipt_only"} if request.get("receipt_only") is True else {"key_id", "code"}
    require(set(request) == expected and type(request["client_id"]) is int and request["client_id"] > 0
            and _uuid(request["operation_id"]) and isinstance(request[hash_field], str)
            and re.fullmatch(r"[a-f0-9]{64}", request[hash_field]), "Invalid remote recovery identity")
    data = _journal(layout, request["client_id"], operation_kind=operation_kind)
    reservation = data["reservation"]
    require(data["context"]["plan"]["operation_id"] == request["operation_id"] and
            ((operation_kind == "retention" and reservation is None) or
             (reservation is not None and reservation["reservation_sha256"] == request[hash_field])),
            "Remote recovery reservation differs")
    if request["action"] == preparing:
        return prepare(layout=layout, operation_kind=operation_kind)
    require(isinstance(request["key_id"], str) and re.fullmatch(r"[a-f0-9]{32}", request["key_id"]),
            "Invalid remote recovery key")
    _, _, stage, state, _ = _load_stage(layout, create=False, operation_kind=operation_kind)
    require(state["key_id"] == request["key_id"], "Remote recovery key differs")
    def code_provider():
        require(request.get("receipt_only") is not True, "Committed recovery receipt required")
        return request["code"]
    return install(layout=layout, code_provider=code_provider,
                   transport_factory=transport_factory, recover_receipt=True, operation_kind=operation_kind)
