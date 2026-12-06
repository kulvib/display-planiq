from __future__ import annotations

import fcntl
import os
from pathlib import Path
import sys

import pytest


ROOT = Path(__file__).resolve().parents[2]
CLIENT_RUNTIME = ROOT / "client/runtime"
if str(CLIENT_RUNTIME) not in sys.path:
    sys.path.insert(0, str(CLIENT_RUNTIME))

from clientflow_runtime import system_broker  # noqa: E402


LEGACY_RELEASE_ACTIONS = ("update_clientflow", "activate_release", "rollback_release")


def test_system_broker_has_no_parallel_clientflow_release_authority(monkeypatch):
    assert system_broker.ALLOWED_ACTIONS == {
        "update_os",
        "update_firmware",
        "reboot",
        "shutdown",
        "change_hostname",
        "change_password",
        "retention_recovery_prepare",
        "retention_recovery_install",
        "rollback_recovery_prepare",
        "rollback_recovery_install",
    }

    monkeypatch.setattr(system_broker, "_fixed_binary", lambda name: f"/usr/bin/{name}")
    command_id = "00000000-0000-4000-8000-000000000001"
    for action in LEGACY_RELEASE_ACTIONS:
        with pytest.raises(ValueError, match="ikke implementeret"):
            system_broker._prepare(action, {}, client_id=42, command_id=command_id)


def test_system_broker_retains_reboot_and_shutdown_fixed_function_contract(monkeypatch):
    monkeypatch.setattr(system_broker, "_fixed_binary", lambda name: f"/usr/bin/{name}")
    command_id = "00000000-0000-4000-8000-000000000001"

    assert system_broker._prepare("reboot", {}, client_id=42, command_id=command_id) == {
        "command": ["/usr/bin/systemctl", "--no-block", "--check-inhibitors=no", "reboot"],
        "timeout": 10,
    }
    assert system_broker._prepare("shutdown", {}, client_id=42, command_id=command_id) == {
        "command": ["/usr/bin/systemctl", "--no-block", "poweroff"],
        "timeout": 10,
    }


def _bind_temp_journal(monkeypatch, tmp_path, *, boot_id: str) -> None:
    state_dir = tmp_path / "system-broker"
    monkeypatch.setattr(system_broker, "STATE_DIR", state_dir)
    monkeypatch.setattr(system_broker, "JOURNAL_PATH", state_dir / "command-journal.json")
    monkeypatch.setattr(system_broker, "JOURNAL_LOCK_PATH", state_dir / "command-journal.lock")
    boot_id_path = tmp_path / "boot_id"
    boot_id_path.write_text(boot_id + "\n", encoding="ascii")
    monkeypatch.setattr(system_broker, "BOOT_ID_PATH", boot_id_path)


@pytest.mark.parametrize("action", ["reboot", "shutdown"])
def test_system_broker_recovers_disruptive_command_after_observed_boot_change(
    monkeypatch, tmp_path, action
):
    first_boot = "11111111-1111-4111-8111-111111111111"
    second_boot = "22222222-2222-4222-8222-222222222222"
    _bind_temp_journal(monkeypatch, tmp_path, boot_id=first_boot)
    command_id = "00000000-0000-4000-8000-000000000099"

    lock_fd, completed = system_broker._journal_begin(42, command_id, action)
    assert completed is None
    fcntl.flock(lock_fd, fcntl.LOCK_UN)
    os.close(lock_fd)

    system_broker.BOOT_ID_PATH.write_text(second_boot + "\n", encoding="ascii")
    lock_fd, completed = system_broker._journal_begin(42, command_id, action)
    try:
        assert completed == {
            "exit_code": 0,
            "recovered_after_boot_change": True,
            "previous_boot_id": first_boot,
            "observed_boot_id": second_boot,
        }
    finally:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        os.close(lock_fd)

    journal = system_broker._load_journal()
    entry = journal[f"42:{command_id}"]
    assert entry["state"] == "completed"
    assert entry["result"] == completed


def test_recovery_only_broker_refuses_new_reboot_when_journal_is_missing(monkeypatch, tmp_path):
    boot = "11111111-1111-4111-8111-111111111111"
    _bind_temp_journal(monkeypatch, tmp_path, boot_id=boot)
    command_id = "00000000-0000-4000-8000-000000000191"
    with pytest.raises(system_broker.SystemCommandInDoubt, match="recovery_journal_missing"):
        system_broker._journal_begin(42, command_id, "reboot", recovery_only=True)
    assert system_broker._load_journal() == {}


def test_recovery_only_broker_replays_exact_journal_without_exec(monkeypatch, tmp_path):
    old_boot = "11111111-1111-4111-8111-111111111111"
    next_boot = "22222222-2222-4222-8222-222222222222"
    _bind_temp_journal(monkeypatch, tmp_path, boot_id=old_boot)
    command_id = "00000000-0000-4000-8000-000000000192"
    lock_fd, completed = system_broker._journal_begin(42, command_id, "reboot")
    assert completed is None
    fcntl.flock(lock_fd, fcntl.LOCK_UN)
    os.close(lock_fd)
    system_broker.BOOT_ID_PATH.write_text(next_boot + "\n", encoding="ascii")
    lock_fd, recovered = system_broker._journal_begin(42, command_id, "reboot", recovery_only=True)
    try:
        assert recovered["recovered_after_boot_change"] is True
        assert recovered["previous_boot_id"] == old_boot
        assert recovered["observed_boot_id"] == next_boot
    finally:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        os.close(lock_fd)
    with pytest.raises(system_broker.SystemCommandInDoubt, match="recovery_journal_missing"):
        system_broker._journal_begin(42, "00000000-0000-4000-8000-000000000193", "reboot", recovery_only=True)


def test_system_broker_same_boot_keeps_disruptive_command_in_doubt(monkeypatch, tmp_path):
    boot_id = "11111111-1111-4111-8111-111111111111"
    _bind_temp_journal(monkeypatch, tmp_path, boot_id=boot_id)
    command_id = "00000000-0000-4000-8000-000000000098"

    lock_fd, completed = system_broker._journal_begin(42, command_id, "reboot")
    assert completed is None
    fcntl.flock(lock_fd, fcntl.LOCK_UN)
    os.close(lock_fd)

    with pytest.raises(system_broker.SystemCommandInDoubt, match="system_command_in_doubt"):
        system_broker._journal_begin(42, command_id, "reboot")


def test_system_broker_boot_change_never_auto_completes_non_disruptive_action(
    monkeypatch, tmp_path
):
    first_boot = "11111111-1111-4111-8111-111111111111"
    second_boot = "22222222-2222-4222-8222-222222222222"
    _bind_temp_journal(monkeypatch, tmp_path, boot_id=first_boot)
    command_id = "00000000-0000-4000-8000-000000000097"

    lock_fd, completed = system_broker._journal_begin(42, command_id, "change_hostname")
    assert completed is None
    fcntl.flock(lock_fd, fcntl.LOCK_UN)
    os.close(lock_fd)

    system_broker.BOOT_ID_PATH.write_text(second_boot + "\n", encoding="ascii")
    with pytest.raises(system_broker.SystemCommandInDoubt, match="system_command_in_doubt"):
        system_broker._journal_begin(42, command_id, "change_hostname")


@pytest.mark.parametrize("update_action", ["update_os", "update_firmware"])
def test_update_reboot_requested_journal_recovers_after_boot_change(monkeypatch, tmp_path, update_action):
    first_boot = "11111111-1111-4111-8111-111111111111"
    second_boot = "22222222-2222-4222-8222-222222222222"
    _bind_temp_journal(monkeypatch, tmp_path, boot_id=first_boot)
    command_id = "00000000-0000-4000-8000-000000000096"

    lock_fd, completed = system_broker._journal_begin(42, command_id, update_action)
    assert completed is None
    system_broker._journal_mark_reboot_requested(
        lock_fd,
        client_id=42,
        command_id=command_id,
        result={
            "exit_code": 0,
            "reboot_required": True,
            "reboot_requested": True,
            "requested_boot_id": first_boot,
        },
    )
    fcntl.flock(lock_fd, fcntl.LOCK_UN)
    os.close(lock_fd)

    system_broker.BOOT_ID_PATH.write_text(second_boot + "\n", encoding="ascii")
    lock_fd, completed = system_broker._journal_begin(42, command_id, update_action)
    try:
        assert completed["recovered_after_boot_change"] is True
        assert completed["reboot_required"] is True
        assert completed["previous_boot_id"] == first_boot
        assert completed["observed_boot_id"] == second_boot
    finally:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        os.close(lock_fd)


def test_update_reboot_boundary_never_returns_success_before_boot(monkeypatch):
    calls = []
    monkeypatch.setattr(system_broker, "_fixed_binary", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(
        system_broker,
        "_run",
        lambda command, **kwargs: calls.append((command, kwargs)) or {"exit_code": 0, "output": ""},
    )
    with pytest.raises(system_broker.SystemCommandInDoubt, match="system_reboot_returned_without_boot_boundary"):
        system_broker._cross_update_reboot_boundary()
    assert calls == [(["/usr/bin/systemctl", "--check-inhibitors=no", "reboot"], {"timeout": 7200})]


def test_power_transition_stops_browser_then_waits_status_then_final_status(monkeypatch):
    calls = []
    sleeps = []
    monkeypatch.setattr(system_broker, "call", lambda socket, payload, **kwargs: calls.append(payload) or {"ok": True})
    monkeypatch.setattr(system_broker.time, "sleep", lambda seconds: sleeps.append(seconds))
    system_broker._display_transition("reboot")
    assert [item["action"] for item in calls] == ["stop_browser", "record_system_transition", "record_system_transition"]
    assert calls[1]["payload"]["step"] == "shutdown_chrome"
    assert calls[2]["payload"]["step"] == "system_rebooting"
    assert sleeps == [5.0, 5.0]


def test_update_os_helper_uses_non_removing_health_gated_upgrade_and_never_calls_systemctl():
    helper = (ROOT / "client/libexec/update-os").read_text(encoding="utf-8")
    assert "DPkg::Lock::Timeout=120" in helper
    assert "--with-new-pkgs upgrade" in helper
    assert '"$DPKG" --audit' in helper
    assert '"$APT_GET" -o DPkg::Lock::Timeout=120 check' in helper
    assert "full-upgrade" not in helper
    assert "autoremove" not in helper
    assert "CLIENTFLOW_REBOOT_REQUIRED=1" in helper
    assert "systemctl" not in helper


def test_os_update_broker_allows_dpkg_suid_install_without_weakening_system_agent() -> None:
    broker = (ROOT / "client/systemd/clientflow-system-broker.service").read_text(encoding="utf-8")
    agent = (ROOT / "client/systemd/clientflow-system-agent.service").read_text(encoding="utf-8")
    assert "RestrictSUIDSGID=no" in broker
    assert "RestrictSUIDSGID=yes" not in broker
    assert "NoNewPrivileges=no" in broker
    assert "RestrictSUIDSGID=yes" in agent
    assert "NoNewPrivileges=yes" in agent


@pytest.mark.parametrize("unit", ["clientflow-system-broker.service", "clientflow-platform-prepare.service"])
def test_package_mutating_services_expose_modules_without_module_load_authority(unit):
    """Reproduce the 2026-11-08 dracut failure as a source/release contract."""
    values = {}
    for line in (ROOT / "client/systemd" / unit).read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            assert key not in values, f"Duplicate {unit}: {key}"
            values[key] = value
    assert values["User"] == "root"
    assert values["ProtectKernelModules"] == "no"  # Prevent masking /usr/lib/modules
    assert values["CapabilityBoundingSet"] == "~CAP_SYS_MODULE"
    assert values["SystemCallFilter"] == "~@module"
    assert values["NoNewPrivileges"] == "no"  # Required by apt's privilege drops


def test_unprivileged_system_agent_remains_kernel_module_sandboxed():
    agent = (ROOT / "client/systemd/clientflow-system-agent.service").read_text(encoding="utf-8")
    assert "ProtectKernelModules=yes" in agent
    assert "NoNewPrivileges=yes" in agent
    assert "RestrictSUIDSGID=yes" in agent



def test_recovery_envelope_is_bound_to_client_command_operation_and_key(tmp_path, monkeypatch):
    import base64
    import hashlib
    import json
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding, rsa
    from uuid import uuid4
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    path = tmp_path / "system-private-key.pem"
    path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                       serialization.NoEncryption()))
    path.chmod(0o600)
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(tmp_path))
    command_id, operation_id = str(uuid4()), str(uuid4())
    binding = {"client_id":42,"command_id":command_id,"operation_id":operation_id,
               "reservation_sha256":"a"*64,"key_id":"b"*32}
    code = "cfup_"+"c"*43
    digest = hashlib.sha256(json.dumps(binding,sort_keys=True,separators=(",",":")).encode("ascii")).digest()
    ciphertext = key.public_key().encrypt(digest+code.encode("ascii"),
        padding.OAEP(mgf=padding.MGF1(hashes.SHA256()),algorithm=hashes.SHA256(),
                     label=b"clientflow-retention-recovery-v1"))
    payload = {k:binding[k] for k in ("operation_id","reservation_sha256","key_id")}
    payload["encrypted_payload"]={"algorithm":"RSA-OAEP-SHA256","ciphertext_b64":base64.b64encode(ciphertext).decode("ascii")}
    assert code not in json.dumps(payload)
    decoded = json.loads(system_broker._retention_recovery_input("retention_recovery_install",payload,
                         client_id=42,command_id=command_id))
    assert decoded == {"action":"retention_recovery_install","client_id":42,
                       "operation_id":operation_id,"reservation_sha256":"a"*64,"key_id":"b"*32,"code":code}
    for change in ({"operation_id":str(uuid4())},{"reservation_sha256":"d"*64},{"key_id":"e"*32}):
        with pytest.raises(ValueError):
            system_broker._retention_recovery_input("retention_recovery_install",{**payload,**change},
                                                  client_id=42,command_id=command_id)
    for client, command in ((43,command_id),(42,str(uuid4()))):
        with pytest.raises(ValueError):
            system_broker._retention_recovery_input("retention_recovery_install",payload,
                                                  client_id=client,command_id=command)
    receipt = {k:payload[k] for k in ("operation_id","reservation_sha256","key_id")}
    receipt["receipt_only"] = True
    assert "code" not in json.loads(system_broker._retention_recovery_input("retention_recovery_install",receipt,
                                    client_id=42,command_id=command_id))


def test_rollback_recovery_envelope_matches_backend_and_denies_cross_protocol(tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace
    from uuid import uuid4
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from service1 import clientflow_retention_remote_recovery as central
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    path = tmp_path / "system-private-key.pem"
    path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                       serialization.NoEncryption()))
    path.chmod(0o600)
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(tmp_path))
    pem = key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    monkeypatch.setattr(central, "_active_system_encryption_key",
                        lambda *a, **k: SimpleNamespace(id="fixture-key", public_key_pem=pem.decode("ascii")))
    command_id, operation_id = str(uuid4()), str(uuid4())
    binding = {"client_id":42,"command_id":command_id,"operation_id":operation_id,
               "request_sha256":"a"*64,"key_id":"b"*32,"action":"rollback_recovery_install"}
    code = "cfup_"+"c"*43
    envelope, kid = central._encrypt(None, client_id=42, binding=binding, code=code, operation_kind="rollback")
    assert kid == "fixture-key"
    payload = {k:binding[k] for k in ("operation_id","request_sha256","key_id")}
    payload["encrypted_payload"] = envelope
    decoded = json.loads(system_broker._retention_recovery_input("rollback_recovery_install", payload,
                         client_id=42, command_id=command_id))
    assert decoded == {"action":"rollback_recovery_install","client_id":42,"operation_id":operation_id,
                       "request_sha256":"a"*64,"key_id":"b"*32,"code":code}
    for change in ({"operation_id":str(uuid4())},{"request_sha256":"d"*64},{"key_id":"e"*32}):
        with pytest.raises(ValueError):
            system_broker._retention_recovery_input("rollback_recovery_install",{**payload,**change},
                                                  client_id=42, command_id=command_id)
    with pytest.raises(ValueError):
        system_broker._retention_recovery_input("retention_recovery_install",
            {"operation_id":operation_id,"reservation_sha256":"a"*64,"key_id":"b"*32,"encrypted_payload":envelope},
            client_id=42, command_id=command_id)
    with pytest.raises(ValueError):
        system_broker._retention_recovery_input("rollback_recovery_install", payload,
                                               client_id=42, command_id=str(uuid4()))


def test_rollback_recovery_journal_rejects_changed_payload_even_after_completion(tmp_path, monkeypatch):
    from uuid import uuid4
    _bind_temp_journal(monkeypatch, tmp_path, boot_id="fixture-boot")
    command_id = str(uuid4())
    action = "rollback_recovery_prepare"
    kwargs = dict(client_id=42, command_id=command_id, action=action)
    fd, result = system_broker._journal_begin(**kwargs, request_sha256="a"*64)
    assert result is None
    system_broker._journal_finish(fd, **kwargs, result={"status":"fixture"}, error=None)
    with pytest.raises(system_broker.SystemCommandInDoubt, match="binding_mismatch"):
        system_broker._journal_begin(**kwargs, request_sha256="b"*64)
    fd, result = system_broker._journal_begin(**kwargs, request_sha256="a"*64)
    try:
        assert result == {"status":"fixture"}
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def test_rollback_helper_receipt_cannot_claim_operation_completion(monkeypatch):
    import json
    from uuid import uuid4
    operation_id, credential_id = str(uuid4()), str(uuid4())
    binding = {"client_id":42,"operation_id":operation_id,"key_id":"b"*32}
    valid = {"status":"recovery_credential_installed", **binding,
             "credential_id":credential_id,"rollback_completed":False}
    prepared = {"rollback_recovery":True, "recovery_binding":binding,
                "command":["fixture"],"timeout":180,"input_bytes":b"{}"}
    monkeypatch.setattr(system_broker, "_run", lambda *a, **k: {"output":json.dumps(valid)})
    assert system_broker._execute(prepared) == valid
    for changed in ({**valid,"rollback_completed":True},{**valid,"operation_id":str(uuid4())},
                    {**valid,"key_id":"a"*32},{**valid,"client_id":43}):
        monkeypatch.setattr(system_broker, "_run", lambda *a, **k: {"output":json.dumps(changed)})
        with pytest.raises(RuntimeError, match="rollback_recovery_helper_failed"):
            system_broker._execute(prepared)


def test_rollback_remote_producer_is_capability_gated_and_receipt_only_after_binding(monkeypatch):
    from types import SimpleNamespace
    from uuid import uuid4
    from service1 import clientflow_retention_remote_recovery as central
    from service1 import clientflow_managed_rollback_preparation as rollback
    from service1 import clientflow_retention_reservation as retention
    operation_id, credential_id = str(uuid4()), str(uuid4())
    request_hash, key_id = "a"*64, "b"*32
    client = SimpleNamespace(id=42)
    session = SimpleNamespace(get=lambda *args: client)
    document = {"operation_id":operation_id,"client_id":42}
    row = SimpleNamespace(id=operation_id)
    body = {"request":document,"request_sha256":request_hash}
    calls = []
    queued = []
    history = {}
    channel = {"available":False}
    bound = {"credential":None}
    monkeypatch.setattr(central, "lock_system_client", lambda *a: None)
    monkeypatch.setattr(rollback, "_actor", lambda *a: None)
    monkeypatch.setattr(rollback, "_get", lambda *a: (row, body))
    monkeypatch.setattr(rollback, "pending", lambda *a, **k: operation_id)
    monkeypatch.setattr(retention, "_require_client_scope", lambda *a: None)
    monkeypatch.setattr(retention, "pending_reservation", lambda *a, **k: None)
    monkeypatch.setattr(retention, "recovery_provision_context", lambda *a, **k: calls.append(k))
    monkeypatch.setattr(central, "_channel", lambda *a, **k: channel["available"] and k["operation_kind"]=="rollback")
    monkeypatch.setattr(central, "active_system_command", lambda *a, **k: None)
    monkeypatch.setattr(central, "_latest", lambda s,c,o,a: history.get(a))
    monkeypatch.setattr(central, "_active_bound", lambda *a, **k: bound["credential"])
    monkeypatch.setattr(central, "_queue", lambda s, **k: queued.append(k) or k)
    monkeypatch.setattr(central, "create_provisioning_token", lambda s, **k: (calls.append(k), "cfup_"+"c"*43))
    monkeypatch.setattr(central, "_encrypt", lambda s, **k: ({"ciphertext_b64":"fixture"}, "encryption-key"))
    args=dict(client_id=42, operation_id=operation_id, request_sha256=request_hash, actor_user_id=1)
    with pytest.raises(retention.RetentionReservationDenied, match="channel"):
        central.prepare_rollback(session, **args)
    assert not queued and not calls
    channel["available"]=True
    assert central.prepare_rollback(session, **args)["action"] == central.ROLLBACK_PREPARE
    with pytest.raises(retention.RetentionReservationDenied, match="key preparation"):
        central.authorize_rollback(session, **args)
    history[central.ROLLBACK_PREPARE]=SimpleNamespace(status="succeeded",
        payload={"operation_id":operation_id,"request_sha256":request_hash},
        result={"status":"recovery_key_prepared","client_id":42,"operation_id":operation_id,
                "key_id":key_id,"credential_installed":False})
    install=central.authorize_rollback(session, **args)
    assert install["action"]==central.ROLLBACK_INSTALL
    assert "encrypted_payload" in install["payload"] and "code" not in install["payload"]
    assert calls[-1]["rollback_operation_id"]==operation_id and "retention_operation_id" not in calls[-1]
    count=len(calls)
    bound["credential"]=SimpleNamespace(id=credential_id)
    resume=central.authorize_rollback(session, **args)
    assert resume["payload"]=={"operation_id":operation_id,"request_sha256":request_hash,
                               "key_id":key_id,"receipt_only":True}
    assert len(calls)==count
    history[central.ROLLBACK_INSTALL]=SimpleNamespace(status="succeeded",payload=resume["payload"],
        result={"status":"recovery_credential_installed","client_id":42,"operation_id":operation_id,
                "key_id":key_id,"credential_id":credential_id,"rollback_completed":False})
    assert central.authorize_rollback(session, **args) is history[central.ROLLBACK_INSTALL]
    assert len(calls)==count


def test_stable_system_runtime_probe_uses_running_interpreter_not_active_release(tmp_path):
    import json
    from clientflow_runtime import stable_system_runtime as stable
    root = tmp_path/"system-runtime"
    rid = "clientflow-1.4.5-seq-1255"
    generation = root/rid
    executable = generation/"runtime/bin/python"
    module = generation/"runtime/lib/python3.13/site-packages/clientflow_runtime/stable_system_runtime.py"
    executable.parent.mkdir(parents=True)
    module.parent.mkdir(parents=True)
    executable.write_bytes(b"fixture")
    module.write_bytes(b"fixture")
    executable.chmod(0o555)
    module.chmod(0o444)
    receipt={"schema_version":1,"release_id":rid,"release_sequence":1255,
             "manifest_sha256":"a"*64,"bundle_sha256":"b"*64,"prepared_runtime_sha256":"c"*64}
    (generation/"generation.json").write_text(json.dumps(receipt))
    (generation/"generation.json").chmod(0o444)
    for folder in (generation, *[p for p in generation.rglob("*") if p.is_dir()]):
        folder.chmod(0o555)
    kwargs=dict(root=root, owner=os.geteuid(), executable=executable, process_executable=executable,
                module_file=module)
    assert stable.observe_generation(**kwargs)==receipt
    assert stable.observe_generation(**{**kwargs,"process_executable":Path("/opt/clientflow/active/runtime/bin/python")}) is None
    assert stable.observe_generation(**{**kwargs,"module_file":Path(__file__)}) is None
    module.chmod(0o666)
    assert stable.observe_generation(**kwargs) is None


def test_stable_system_runtime_observation_does_not_authorize_recovery(monkeypatch):
    from clientflow_runtime import stable_system_runtime as stable
    receipt = {"release_id":"fixture"}
    monkeypatch.setattr(stable, "observe_generation", lambda:receipt)
    monkeypatch.setattr(system_broker, "_rollback_dispatcher_trusted", lambda:True)
    result = stable.agent_observation("/fixture", rpc=lambda path, request, **kw:system_broker.handle(request))
    assert result == {"generation":receipt,"broker_matches":True,"recovery_channel_authorized":False}
    for mutate in (lambda r:{**r,"nonce":"wrong"},lambda r:{**r,"generation":{"release_id":"other"}},
                   lambda r:{**r,"dispatcher_trusted":False},lambda r:{**r,"recovery_channel_authorized":True}):
        result = stable.agent_observation("/fixture", rpc=lambda p,q,**kw:mutate(system_broker.handle(q)))
        assert result["broker_matches"] is False and result["recovery_channel_authorized"] is False
    monkeypatch.setattr(stable, "observe_generation", lambda:None)
    assert stable.agent_observation("/fixture", rpc=lambda *a,**k:pytest.fail("Unexpected ordinary RPC")) is None
    with pytest.raises(ValueError):
        system_broker.handle({"action":stable.PROBE,"nonce":"invalid","payload":{}})


def test_rollback_recovery_gate_requires_reviewed_registry_pin_and_matching_processes(monkeypatch):
    from service1 import clientflow_retention_remote_recovery as central
    from service1 import clientflow_managed_release_registry as registry
    rid = "clientflow-1.4.5-seq-1255"
    snapshot={"target_release_id":rid,"target_release_sequence":1255,"bundle_sha256":"a"*64}
    monkeypatch.setattr(registry,"load_registry",lambda:{"retained_release_ids":[rid],"releases":[{"snapshot":snapshot}]})
    monkeypatch.delenv(central.ROLLBACK_RECOVERY_ENABLED,raising=False)
    assert central.rollback_recovery_release() is None
    monkeypatch.setenv(central.ROLLBACK_RECOVERY_ENABLED,"true")
    monkeypatch.setenv(central.ROLLBACK_RECOVERY_RELEASE,rid)
    monkeypatch.setenv(central.ROLLBACK_RECOVERY_BUNDLE,"b"*64)
    assert central.rollback_recovery_release() is None
    monkeypatch.setenv(central.ROLLBACK_RECOVERY_BUNDLE,"a"*64)
    assert central.rollback_recovery_release()==snapshot
    generation={"schema_version":1,"release_id":rid,"release_sequence":1255,"bundle_sha256":"a"*64,
                "manifest_sha256":"b"*64,"prepared_runtime_sha256":"c"*64}
    obs={"generation":generation,"broker_matches":True,"recovery_channel_authorized":False}
    assert central._rollback_generation_matches({"stable_system_runtime_observation":obs},snapshot)
    for invalid in ({**obs,"broker_matches":False},{**obs,"recovery_channel_authorized":True},
                    {**obs,"generation":{**generation,"bundle_sha256":"d"*64}},
                    {**obs,"generation":{**generation,"release_sequence":1254}}):
        assert not central._rollback_generation_matches({"stable_system_runtime_observation":invalid},snapshot)
    assert not central._rollback_generation_matches({"rollback_recovery_protocol":1,"stable_rollback_recovery":True},snapshot)
    monkeypatch.setattr(registry,"load_registry",lambda:{"retained_release_ids":[],"releases":[{"snapshot":snapshot}]})
    assert central.rollback_recovery_release() is None


def test_rollback_broker_refuses_command_from_active_release_runtime(monkeypatch):
    from uuid import uuid4
    from clientflow_runtime import stable_system_runtime
    monkeypatch.setattr(stable_system_runtime,"observe_generation",lambda:None)
    monkeypatch.setattr(system_broker,"_prepare",lambda *a,**k:pytest.fail("Unexpected privileged helper"))
    with pytest.raises(ValueError,match="stable System runtime"):
        system_broker.handle({"action":"rollback_recovery_prepare","payload":{},
                              "command_id":str(uuid4()),"schema_version":1,"client_id":42})


def test_rotation_inventory_fixed_helper_is_read_only_and_bound(monkeypatch, tmp_path):
    import json
    from types import SimpleNamespace
    from uuid import uuid4
    survey, command, credential, boot = [str(uuid4()) for _ in range(4)]
    payload={"survey_id":survey,"registry_fingerprint":"a"*64,"credential_id":credential,
             "credential_token_version":0,"organization_id":None,"boot_id":boot}
    request={"action":"rotation_inventory","client_id":42,"command_id":command,"schema_version":1,"payload":payload}
    helper=tmp_path/"fixture-helper"
    report={"schema_version":1,"client_id":42,"observed_at":"2026-12-01T10:00:00+00:00",
            "inventory":{},"inventory_sha256":"b"*64,"deletion_authorized":False}
    monkeypatch.setattr(system_broker,"_rotation_inventory_helper",lambda:helper)
    monkeypatch.setattr(system_broker,"_current_boot_id",lambda:boot)
    monkeypatch.setattr(system_broker,"_journal_begin",lambda *a,**k:pytest.fail("Survey must not create mutating journal"))
    calls=[]
    def execute(args,**kw):
        calls.append(args)
        # The sanitized environment must suppress writes before Python startup,
        # not rely on the script body or the broker's inherited environment.
        assert kw["env"] == {
            "PATH":"/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
            "LANG":"C.UTF-8","PYTHONDONTWRITEBYTECODE":"1"}
        assert kw["check"] is True and kw["timeout"] == 90
        return SimpleNamespace(stdout=json.dumps(report).encode())
    monkeypatch.setattr(system_broker.subprocess,"run",execute)
    result=system_broker.handle(request)
    assert result=={"survey_id":survey,"command_id":command,"registry_fingerprint":"a"*64,"boot_id":boot,"report":report}
    assert system_broker.handle(request)==result
    assert calls==[[str(helper),"rotation-inventory"]]*2
    for altered in ({**payload,"path":"/tmp/evil"}, {**payload,"boot_id":str(uuid4())},
                    {**payload,"credential_token_version":True}):
        with pytest.raises(ValueError):
            system_broker.handle({**request,"payload":altered})
    report["client_id"]=43
    with pytest.raises(RuntimeError,match="rotation_inventory_helper_failed"):
        system_broker.handle(request)


def test_rotation_inventory_real_interpreter_preserves_independent_client_trees(monkeypatch, tmp_path):
    """Run the actual subprocess boundary; no mocked Python launch or cache."""
    from uuid import uuid4

    monkeypatch.delenv("PYTHONDONTWRITEBYTECODE", raising=False)
    monkeypatch.setattr(system_broker, "_journal_begin",
                        lambda *a, **k: pytest.fail("Survey must not create mutating journal"))
    hosts = []
    for client_id in (101, 202, 303):
        host = tmp_path / str(client_id)
        host.mkdir()
        module = host / "fixture_inventory.py"
        report = {"schema_version": 1, "client_id": client_id,
                  "observed_at": "2026-12-01T10:00:00+00:00",
                  "inventory": {}, "inventory_sha256": "b"*64,
                  "deletion_authorized": False}
        module.write_text("REPORT = " + repr(report) + "\n", encoding="utf-8")
        helper = host / "fixture-helper"
        helper.write_text("#!" + sys.executable + "\n"
                          "import json, sys\n"
                          "from fixture_inventory import REPORT\n"
                          "assert sys.dont_write_bytecode\n"
                          "assert sys.argv[1:] == ['rotation-inventory']\n"
                          "print(json.dumps(REPORT))\n", encoding="utf-8")
        helper.chmod(0o755)
        survey, command, credential, boot = [str(uuid4()) for _ in range(4)]
        request = {"action": "rotation_inventory", "client_id": client_id,
                   "command_id": command, "schema_version": 1,
                   "payload": {"survey_id": survey, "registry_fingerprint": "a"*64,
                               "credential_id": credential, "credential_token_version": 0,
                               "organization_id": client_id, "boot_id": boot}}
        hosts.append((host, helper, boot, request, report))

    def snapshot(host):
        return {p.relative_to(host).as_posix(): (p.stat().st_mode, p.read_bytes())
                for p in host.rglob("*") if p.is_file()}

    before = [snapshot(host) for host, *_ in hosts]
    for _ in range(2):
        for host, helper, boot, request, report in hosts:
            monkeypatch.setattr(system_broker, "_rotation_inventory_helper", lambda: helper)
            monkeypatch.setattr(system_broker, "_current_boot_id", lambda: boot)
            result = system_broker.handle(request)
            assert result["report"] == report
            assert result["survey_id"] == request["payload"]["survey_id"]
            assert result["command_id"] == request["command_id"]
            assert not list(host.rglob("__pycache__"))
    assert [snapshot(host) for host, *_ in hosts] == before

    # A different client's helper cannot produce an accepted receipt.
    _, wrong_helper, _, _, _ = hosts[1]
    _, _, first_boot, first_request, _ = hosts[0]
    monkeypatch.setattr(system_broker, "_rotation_inventory_helper", lambda: wrong_helper)
    monkeypatch.setattr(system_broker, "_current_boot_id", lambda: first_boot)
    with pytest.raises(RuntimeError, match="rotation_inventory_helper_failed"):
        system_broker.handle(first_request)
    assert [snapshot(host) for host, *_ in hosts] == before


def test_system_broker_helpers_share_exact_startup_environment(monkeypatch, tmp_path):
    """The recovery/helper path must also prevent bytecode before script startup."""
    monkeypatch.setenv("PYTHONPATH", "/untrusted")
    monkeypatch.setenv("PYTHONPYCACHEPREFIX", "/untrusted")
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", "/private")
    monkeypatch.delenv("PYTHONDONTWRITEBYTECODE", raising=False)
    module = tmp_path / "fixture_no_bytecode.py"
    module.write_text("VALUE = 17\n", encoding="utf-8")
    helper = tmp_path / "fixture-helper"
    helper.write_text("#!" + sys.executable + "\n"
                      "import os, sys\n"
                      "from fixture_no_bytecode import VALUE\n"
                      "assert sys.dont_write_bytecode\n"
                      "assert all(key not in os.environ for key in "
                      "('PYTHONPATH', 'PYTHONPYCACHEPREFIX', 'CREDENTIALS_DIRECTORY'))\n"
                      "assert sys.stdin.read() == 'fixture'\n"
                      "print(VALUE)\n", encoding="utf-8")
    helper.chmod(0o755)
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    result = system_broker._run([str(helper)], timeout=15, input_bytes=b"fixture")
    assert result == {"exit_code": 0, "output": "17\n"}
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before
    assert not list(tmp_path.rglob("__pycache__"))


def test_system_broker_release_paths_are_read_only_without_freezing_os_updates():
    broker = (ROOT / "client/systemd/clientflow-system-broker.service").read_text(encoding="utf-8")
    directives = [line for line in broker.splitlines() if not line.startswith("#")]
    assert "ReadOnlyPaths=/opt/clientflow/releases -/usr/lib/clientflow/system-runtime" in directives
    assert "ProtectSystem=no" in directives
    assert "ProtectKernelModules=no" in directives
    assert "SystemCallFilter=~@module" in directives
    # The update controller must retain its independent transaction write path.
    controller = (ROOT / "client/systemd/clientflow-update-controller.service").read_text(encoding="utf-8")
    assert not any(line.startswith(("ReadOnlyPaths=", "BindReadOnlyPaths="))
                   and "/opt/clientflow/releases" in line for line in controller.splitlines())
