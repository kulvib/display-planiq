"""Review-only startup contract and bounded peer protocol regression tests."""
from copy import deepcopy
import fcntl
import os
import subprocess
import sys

import pytest

from scripts import clientflow_rotation_startup as startup
from service1.clientflow_rotation_journal import create_intent, intent_document


def test_actual_review_has_closed_successor_and_separate_backup_gate(tmp_path):
    data, plan, archive, installations = startup.reviewed_historical_transition()
    assert data["activation_enabled"] is True
    import json
    deployed = json.loads(startup.RESTORE_1255_REVIEW.read_bytes())["old_registry"]
    assert deployed["active"]["enabled"] is False
    assert startup.fingerprint(deployed) == startup.ORDINARY_1255_REGISTRATION
    assert deployed["releases"][:-1] == data["new_registry"]["releases"]
    assert deployed["transitions"][:-1] == data["new_registry"]["transitions"]
    assert startup.require_activation_backup(data) == data["activation_backup_review"]
    with pytest.raises(RuntimeError, match="Fresh activation backup review missing"):
        startup.require_activation_backup({**data, "activation_backup_review": None})
    data = {**data, "activation_enabled": False}
    assert len(archive) == 5 and installations == {3: startup.reviewed_historical_transition()[0]["expected_control"]["stable_release_id"]}
    assert plan["before"] == data["old_registry"]["retained_release_ids"]
    assert plan["after"] == data["new_registry"]["retained_release_ids"]
    assert not plan["rotation_authorized"]
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert startup.startup_mode(tmp_path, fd, data, plan, startup.OLD) == "ordinary"
        with pytest.raises(RuntimeError, match="explicit source activation"):
            startup.startup_mode(tmp_path, fd, data, plan, startup.NEW)
        with pytest.raises(RuntimeError, match="Unreviewed"):
            startup.startup_mode(tmp_path, fd, data, plan, "0"*64)
        # Model a future reviewed source change in memory only.
        enabled = deepcopy(data)
        enabled["activation_enabled"] = True
        assert startup.startup_mode(tmp_path, fd, enabled, plan, startup.NEW) == "rotation"
        create_intent(fd, intent_document(plan, plan["rotation_snapshots"]))
        assert startup.startup_mode(tmp_path, fd, enabled, plan, startup.OLD) == "rotation"
        assert startup.startup_mode(tmp_path, fd, enabled, plan, startup.NEW) == "rotation"
        (tmp_path / ".clientflow-rotation-pending.json").write_text("{}")
        with pytest.raises(ValueError, match="differs"):
            startup.startup_mode(tmp_path, fd, enabled, plan, startup.NEW)
    finally:
        os.close(fd)


def test_peer_protocol_rechecks_observer_and_releases_worker():
    # The helper is deliberately an isolated subprocess, no production DB.
    child = """
import sys
from contextlib import contextmanager
from scripts.clientflow_rotation_startup import read_message, serve_authority
@contextmanager
def scope():
    count = 0
    def observe():
        nonlocal count
        count += 1
        return {"registry_fingerprint":"fixture","control":{"count":count}}
    yield observe
assert read_message(sys.stdin.buffer) == {"fixture":True}
serve_authority(scope(), sys.stdin.buffer, sys.stdout.buffer)
"""
    with startup.peer_scope([sys.executable, "-u", "-c", child], {"fixture": True}) as observe:
        assert observe()["control"]["count"] == 1
        assert observe()["control"]["count"] == 2


def test_peer_protocol_worker_failure_and_bounded_truncated_frame():
    with pytest.raises(RuntimeError, match="not ready"):
        with startup.peer_scope([sys.executable, "-c", "raise SystemExit(7)"], {}):
            pytest.fail("Dead worker accepted")
    process = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdout.write('{')"],
                               stdout=subprocess.PIPE, bufsize=0)
    try:
        with pytest.raises(RuntimeError, match="Truncated"):
            startup.read_message(process.stdout, timeout=5)
    finally:
        process.stdout.close()
        process.wait(timeout=5)


def test_peer_protocol_write_times_out_when_receiver_does_not_read():
    read_fd, write_fd = os.pipe()
    try:
        with os.fdopen(write_fd, "wb", buffering=0) as writer:
            with pytest.raises(RuntimeError, match="request timeout"):
                startup.write_message(writer, {"large": "x" * (256 * 1024)}, timeout=0.1)
    finally:
        os.close(read_fd)


def test_ordinary_startup_accepts_secure_host_owned_mount_but_rotation_does_not(tmp_path, monkeypatch):
    from service1.clientflow_rotation_filesystem import RotationStop
    data, plan, _, _ = startup.reviewed_historical_transition()
    data = {**data, "activation_enabled": False}
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        owner = os.fstat(fd).st_uid
        # Simulate root in a container seeing a safely permissioned bind
        # mount created by a different UID on the host. No chown required.
        monkeypatch.setattr(os, "geteuid", lambda: owner + 1)
        assert startup.startup_mode(tmp_path, fd, data, plan, startup.OLD) == "ordinary"
        with pytest.raises(RotationStop, match="Unsafe rotation directory"):
            startup.startup_mode(tmp_path, fd, {**data, "activation_enabled": True}, plan, startup.NEW)
        tmp_path.chmod(0o777)
        with pytest.raises(RotationStop, match="Unsafe rotation directory"):
            startup.startup_mode(tmp_path, fd, data, plan, startup.OLD)
    finally:
        os.close(fd)


def test_writable_unknown_mount_is_not_normalized(tmp_path):
    data, _, _, _ = startup.reviewed_historical_transition()
    tmp_path.chmod(0o777)
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(RuntimeError, match="Unexpected writable mount"):
            startup.prepare_render_mount(tmp_path, fd, data)
        assert os.fstat(fd).st_mode & 0o777 == 0o777
    finally:
        os.close(fd)


def test_secure_mount_is_unchanged(tmp_path):
    data, _, _, _ = startup.reviewed_historical_transition()
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        original = os.fstat(fd)
        assert startup.prepare_render_mount(tmp_path, fd, data) is False
        assert os.fstat(fd).st_mode == original.st_mode
    finally:
        os.close(fd)


def test_production_history_uses_canonical_rollback_events_not_success_field(monkeypatch):
    from types import SimpleNamespace
    from service1 import clientflow_qualification_evidence as recovery
    from service1 import clientflow_local_repair as repair
    from service1.clientflow_release_admin_models import ClientFlowPhysicalAcceptance
    from service1.clientflow_update_models import ClientFlowDeployment
    data, _, _, _ = startup.reviewed_historical_transition()
    evidence = data["production_preflight"]
    proof = evidence["machine_recovery"]
    acceptance = SimpleNamespace(client_id=3, decision="accepted",
        release_id=proof["restored_release_id"], bundle_sha256=proof["restored_bundle_sha256"])
    failure = SimpleNamespace(client_id=3, state="recovery_failed")
    calls = []
    def get(model, identifier):
        if model is ClientFlowPhysicalAcceptance and identifier == evidence["acceptance_id"]:
            return acceptance
        if model is ClientFlowDeployment and identifier == evidence["original_failure_id"]:
            return failure
        raise AssertionError("Unexpected history query")
    session = SimpleNamespace(get=get)
    def verify(session_arg, accepted, policy):
        assert session_arg is session and accepted is acceptance
        assert policy.revision == 3 and policy.target["target_release_id"] == proof["restored_release_id"]
        calls.append("authenticated_events")
        return deepcopy(proof)
    monkeypatch.setattr(recovery, "require_acceptance_recovery", verify)
    monkeypatch.setattr(repair, "require_completed", lambda s, f: calls.append("original_failure_repair"))
    assert startup.verify_reviewed_recovery(session, data) == proof
    assert calls == ["authenticated_events", "original_failure_repair"]
    monkeypatch.setattr(recovery, "require_acceptance_recovery",
        lambda *args: {**proof, "deployment_id": "different"})
    with pytest.raises(RuntimeError, match="Authenticated recovery proof changed"):
        startup.verify_reviewed_recovery(session, data)


def test_fresh_backup_review_requires_exact_deployed_source_and_inventory():
    data, _, _, _ = startup.reviewed_historical_transition()
    proof = dict(source_commit=data["production_preflight"]["deployed_source"],
        zip_sha256="a"*64, stage_manifest_sha256="b"*64,
        isolated_database_restore_verified=True, qualification_artifact_verified=True,
        stage_bytes_verified=True, offsite_operator_confirmed=True,
        stable_release_id=data["expected_control"]["stable_release_id"],
        control_revision=data["expected_control"]["revision"],
        retained_release_ids=data["old_registry"]["retained_release_ids"])
    assert startup.require_activation_backup({**data, "activation_backup_review": proof}) == proof
    for changes in ({"source_commit": "0"*40}, {"zip_sha256": "bad"},
                    {"isolated_database_restore_verified": False}, {"qualification_artifact_verified": False},
                    {"offsite_operator_confirmed": False}, {"control_revision": 5},
                    {"retained_release_ids": data["new_registry"]["retained_release_ids"]}):
        with pytest.raises(RuntimeError, match="Fresh backup review does not match"):
            startup.require_activation_backup({**data, "activation_backup_review": {**proof, **changes}})


def test_enabled_successor_requires_exact_completed_closed_rotation(tmp_path, monkeypatch):
    data, plan, _, _ = startup.reviewed_historical_transition()
    enabled = startup.enabled_successor_fingerprint(data)
    assert enabled not in (startup.OLD, startup.NEW)
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(RuntimeError, match="requires completed rotation"):
            startup.startup_mode(tmp_path, fd, data, plan, enabled, artifact_owner=os.geteuid())
        create_intent(fd, intent_document(plan, plan["rotation_snapshots"]))
        monkeypatch.setattr(startup, "completion_present", lambda *args: True)
        with pytest.raises(RuntimeError, match="requires completed rotation"):
            startup.startup_mode(tmp_path, fd, data, plan, enabled, artifact_owner=os.geteuid())
        (tmp_path / ".clientflow-rotation-pending.json").unlink()
        # Real verification must reject both a missing and a tampered receipt.
        with pytest.raises(FileNotFoundError):
            startup.startup_mode(tmp_path, fd, data, plan, enabled, artifact_owner=os.geteuid())
        receipt = tmp_path / startup.receipt_name(plan)
        receipt.write_text("{}")
        receipt.chmod(0o600)
        with pytest.raises(RuntimeError, match="Completion receipt differs"):
            startup.startup_mode(tmp_path, fd, data, plan, enabled, artifact_owner=os.geteuid())
        calls = []
        def verify(fd_arg, plan_arg, control_arg, binding_arg, *, artifact_owner):
            assert fd_arg == fd and plan_arg == plan and control_arg == data["expected_control"]
            assert binding_arg == startup.NEW and artifact_owner == os.geteuid()
            calls.append(binding_arg)
        monkeypatch.setattr(startup, "verify_completed_store", verify)
        assert startup.startup_mode(tmp_path, fd, data, plan, enabled,
                                    artifact_owner=os.geteuid()) == "ordinary"
        assert calls == [startup.NEW]
        with pytest.raises(RuntimeError, match="requires completed rotation"):
            startup.startup_mode(tmp_path, fd, {**data, "activation_enabled": False},
                                 plan, enabled, artifact_owner=os.geteuid())
        with pytest.raises(RuntimeError, match="Unreviewed"):
            startup.startup_mode(tmp_path, fd, data, plan, "f"*64,
                                 artifact_owner=os.geteuid())
    finally:
        os.close(fd)


def _general_review_fixture():
    from service1.clientflow_release_security_policy import read_release_security_policy
    legacy, _, _, installed = startup.reviewed_historical_transition()
    source = legacy["production_preflight"]
    data = {key: deepcopy(legacy[key]) for key in ("activation_enabled","old_registry","new_registry",
        "expected_control","expected_installations","archive_evidence","activation_backup_review")}
    data["schema_version"] = 2
    data["expected_high_water"] = {str(cid): startup.release_record(data["old_registry"], rid)["snapshot"]["target_release_sequence"]
                                  for cid, rid in installed.items()}
    data["security_policy"] = read_release_security_policy()
    data["production_preflight"] = {key: deepcopy(source[key]) for key in ("deployed_source","acceptance_id",
        "machine_recovery","exact_active_store_verified","quiescent_authority_verified","client_inventory_verified")}
    backup = data["activation_backup_review"]
    backup["retained_artifacts_verified"] = backup.pop("qualification_artifact_verified")
    return data


def test_generalized_review_is_explicit_and_never_uses_historical_sequence_constants(tmp_path, monkeypatch):
    import json, hashlib
    data = _general_review_fixture()
    expected = startup.reviewed_generalized_transition(data)
    assert expected[1]["mode"] == "review_only_generalized_rotation"
    assert expected[1]["inventory_complete"] is True and not expected[1]["rotation_authorized"]
    assert expected[1]["high_water_inventory_sha256"] == startup.fingerprint(startup._survey_map(data["expected_high_water"]))
    path = tmp_path / "review.json"
    path.write_text(json.dumps(data))
    monkeypatch.setattr(startup,"GENERAL_REVIEW",path)
    monkeypatch.setattr(startup,"GENERAL_REVIEW_SHA256",None)
    with pytest.raises(RuntimeError, match="Unpinned"):
        startup.reviewed_transition()
    monkeypatch.setattr(startup,"GENERAL_REVIEW_SHA256",hashlib.sha256(path.read_bytes()).hexdigest())
    monkeypatch.setattr(startup,"OLD","0"*64)
    monkeypatch.setattr(startup,"NEW","0"*64)
    assert startup.reviewed_transition() == expected
    path.write_text("{}")
    with pytest.raises(RuntimeError,match="review changed"):
        startup.reviewed_transition()


@pytest.mark.parametrize("change", ["missing_client","invalid_floor","bad_control","archive","backup","unverified_physical"])
def test_generalized_review_refuses_incomplete_evidence(change):
    data = _general_review_fixture()
    if change == "missing_client":
        data["expected_high_water"] = {"4":1252}
    elif change == "invalid_floor":
        data["expected_high_water"]["3"] = True
    elif change == "bad_control":
        data["expected_control"]["revision"] += 1
    elif change == "archive":
        data["archive_evidence"]["verified"].pop()
    elif change == "backup":
        data["activation_backup_review"]["isolated_database_restore_verified"] = False
    else:
        data["production_preflight"]["client_inventory_verified"] = False
    with pytest.raises((ValueError,RuntimeError)):
        startup.reviewed_generalized_transition(data)


def test_generalized_restore_only_rechecks_original_closed_authority_without_new_survey():
    from scripts.clientflow_rotation_lock_review import validate_restore_dependencies
    data,plan,_,installed=startup.reviewed_generalized_transition(_general_review_fixture())
    db={"database_snapshot_complete":True,"blockers":[],
        "stable_release_id":plan["stable_release_id"],"control_revision":plan["control_revision"],
        "required_artifacts":[plan["stable_release_id"]]}
    security=data["security_policy"]
    result=validate_restore_dependencies(data["old_registry"],data["new_registry"],plan,db,security)
    assert result=={"restore_only":True,"forward_authorized":False,"deletion_authorized":False}
    for changed in ({**db,"blockers":["active_system_command"]},
                    {**db,"control_revision":plan["control_revision"]+1},
                    {**db,"required_artifacts":[plan["incoming"]]},
                    {**db,"database_snapshot_complete":False}):
        with pytest.raises(RuntimeError,match="Original closed"):
            validate_restore_dependencies(data["old_registry"],data["new_registry"],plan,changed,security)
    with pytest.raises(RuntimeError,match="no longer safe"):
        validate_restore_dependencies(data["old_registry"],data["new_registry"],plan,db,
                                      {**security,"revoked_release_ids":[plan["stable_release_id"]]})

def _retirement_review_fixture():
    data, plan, _, _ = startup.reviewed_generalized_transition(_general_review_fixture())
    backup = {**data["activation_backup_review"],
              "source_commit": "a"*40, "retained_release_ids": data["new_registry"]["retained_release_ids"]}
    review = {"schema_version": 1, "execution_enabled": True, "rotation_plan_sha256": startup.fingerprint(plan),
              "deployed_source": "a"*40, "survey_id": "00000000-0000-4000-8000-000000000003",
              "post_rotation": startup.expected_post_rotation(plan), "backup_review": backup}
    return data, plan, review


@pytest.mark.parametrize("change", ["plan", "approval", "backup", "old_store", "survey", "disabled", "execution_type"])
def test_retirement_requires_separate_postrotation_evidence(change):
    data, plan, review = _retirement_review_fixture()
    if change == "plan":
        review["rotation_plan_sha256"] = "0"*64
    elif change == "approval":
        review["post_rotation"]["operator_retirement_approved"] = False
    elif change == "backup":
        review["backup_review"]["isolated_database_restore_verified"] = False
    elif change == "old_store":
        review["backup_review"]["retained_release_ids"] = data["old_registry"]["retained_release_ids"]
    elif change == "survey":
        review["survey_id"] = "not-a-survey"
    elif change == "execution_type":
        review["execution_enabled"] = 1
    else:
        data["activation_enabled"] = False
    with pytest.raises(RuntimeError):
        startup.validate_retirement_review(review, data, plan)


def test_retirement_review_must_be_source_pinned(tmp_path, monkeypatch):
    import hashlib
    import json
    data, plan, review = _retirement_review_fixture()
    path = tmp_path / "retirement.json"
    monkeypatch.setattr(startup, "RETIREMENT_REVIEW", path)
    monkeypatch.setattr(startup, "RETIREMENT_REVIEW_SHA256", None)
    assert startup.reviewed_retirement(data, plan) is None
    path.write_text(json.dumps(review))
    with pytest.raises(RuntimeError, match="Unpinned"):
        startup.reviewed_retirement(data, plan)
    monkeypatch.setattr(startup, "RETIREMENT_REVIEW_SHA256", hashlib.sha256(path.read_bytes()).hexdigest())
    assert startup.reviewed_retirement(data, plan) == review
    path.write_text("{}")
    with pytest.raises(RuntimeError, match="review changed"):
        startup.reviewed_retirement(data, plan)


def test_retirement_startup_never_reenters_forward_rotation_or_opens_incomplete_successor(tmp_path, monkeypatch):
    data, plan, review = _retirement_review_fixture()
    monkeypatch.setattr(startup, "verify_inherited_mount", lambda *a, **k: None)
    monkeypatch.setattr(startup, "verify_retirement_journals", lambda *a, **k: None)
    monkeypatch.setattr(startup, "present", lambda fd: False)
    monkeypatch.setattr(startup, "completion_present", lambda fd, plan: True)
    calls = []
    monkeypatch.setattr(startup, "verify_completed_store", lambda *a, **k: calls.append("active"))
    monkeypatch.setattr(startup, "verify_retirement_completion", lambda *a, **k: False)
    old = plan["current_registry_fingerprint"]
    new = plan["proposed_registry_fingerprint"]
    enabled = startup.enabled_successor_fingerprint(data)
    with pytest.raises(RuntimeError, match="completed forward"):
        startup.startup_mode(tmp_path, 9, data, plan, old, artifact_owner=0, retirement=review)
    assert startup.startup_mode(tmp_path, 9, data, plan, new, artifact_owner=0, retirement=review) == "rotation"
    with pytest.raises(RuntimeError, match="completed retirement"):
        startup.startup_mode(tmp_path, 9, data, plan, enabled, artifact_owner=0, retirement=review)
    monkeypatch.setattr(startup, "verify_retirement_completion", lambda *a, **k: True)
    assert startup.startup_mode(tmp_path, 9, data, plan, new, artifact_owner=0, retirement=review) == "ordinary"
    assert startup.startup_mode(tmp_path, 9, data, plan, enabled, artifact_owner=0, retirement=review) == "ordinary"
    assert calls == ["active"]*4


def test_source_pinned_pause_permits_only_closed_non_deleting_startup(tmp_path, monkeypatch):
    data, plan, review = _retirement_review_fixture()
    review["execution_enabled"] = False
    monkeypatch.setattr(startup, "verify_inherited_mount", lambda *a, **k: None)
    monkeypatch.setattr(startup, "present", lambda fd: False)
    monkeypatch.setattr(startup, "completion_present", lambda fd, plan: True)
    calls = []
    monkeypatch.setattr(startup, "verify_completed_store", lambda *a, **k: calls.append("active"))
    monkeypatch.setattr(startup, "verify_retirement_completion", lambda *a, **k: False)
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        old, new = plan["current_registry_fingerprint"], plan["proposed_registry_fingerprint"]
        enabled = startup.enabled_successor_fingerprint(data)
        assert startup.startup_mode(tmp_path, fd, data, plan, new, artifact_owner=0, retirement=review) == "ordinary"
        with pytest.raises(RuntimeError, match="completed forward"):
            startup.startup_mode(tmp_path, fd, data, plan, old, artifact_owner=0, retirement=review)
        with pytest.raises(RuntimeError, match="completed retirement"):
            startup.startup_mode(tmp_path, fd, data, plan, enabled, artifact_owner=0, retirement=review)
        assert calls == ["active", "active"]
        assert not list(tmp_path.iterdir())
    finally:
        os.close(fd)


def test_retirement_scope_preserves_history_and_fences_unfinished_or_unpinned_journals(tmp_path):
    _, plan, review = _retirement_review_fixture()
    token = startup.fingerprint(plan)
    prior = "0"*64
    assert prior != token

    def marker(kind, value):
        path = tmp_path / (".clientflow-rotation-retirement-" + kind + "-" + value + ".json")
        path.write_text("{}")
        path.chmod(0o600)
        return path

    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        previous_intent = marker("intent", prior)
        with pytest.raises(RuntimeError, match="Unresolved prior retirement"):
            startup.verify_retirement_journals(fd, plan, review)
        previous_done = marker("completed", prior)
        startup.verify_retirement_journals(fd, plan, None)
        current_intent = marker("intent", token)
        with pytest.raises(RuntimeError, match="requires pinned review"):
            startup.verify_retirement_journals(fd, plan, None)
        startup.verify_retirement_journals(fd, plan, review)
        assert current_intent.read_text() == previous_intent.read_text() == previous_done.read_text() == "{}"
        current_intent.unlink()
        current_done = marker("completed", token)
        with pytest.raises(RuntimeError, match="completion without intent"):
            startup.verify_retirement_journals(fd, plan, review)
        current_done.unlink()
        bad = tmp_path / ".clientflow-rotation-retirement-unknown"
        bad.symlink_to(previous_intent)
        with pytest.raises(RuntimeError, match="Unknown retirement journal"):
            startup.verify_retirement_journals(fd, plan, review)
        assert bad.is_symlink()
    finally:
        os.close(fd)

def test_generalized_successor_without_retirement_review_stays_closed(tmp_path, monkeypatch):
    data, plan, _ = _retirement_review_fixture()
    monkeypatch.setattr(startup, "verify_inherited_mount", lambda *a, **k: None)
    monkeypatch.setattr(startup, "present", lambda fd: False)
    monkeypatch.setattr(startup, "completion_present", lambda fd, plan: True)
    calls = []
    monkeypatch.setattr(startup, "verify_completed_store", lambda *a, **k: calls.append("active"))
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        assert startup.startup_mode(tmp_path, fd, data, plan, plan["proposed_registry_fingerprint"],
                                    artifact_owner=0) == "ordinary"
        with pytest.raises(RuntimeError, match="pinned completed retirement"):
            startup.startup_mode(tmp_path, fd, data, plan, startup.enabled_successor_fingerprint(data),
                                 artifact_owner=0)
        assert calls == ["active"]
    finally:
        os.close(fd)


def test_ordinary_registration_cannot_reopen_historical_rotation(tmp_path, monkeypatch):
    import json
    registered = json.loads(startup.RESTORE_1255_REVIEW.read_bytes())["old_registry"]
    monkeypatch.setattr(startup, "load_registry", lambda: deepcopy(registered))
    data, plan, _, _ = startup.reviewed_historical_transition()
    binding = startup.ORDINARY_1255_REGISTRATION
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(RuntimeError, match="requires completed historical rotation"):
            startup.startup_mode(tmp_path, fd, data, plan, binding, artifact_owner=os.geteuid())
        monkeypatch.setattr(startup, "completion_present", lambda *a: True)
        create_intent(fd, intent_document(plan, plan["rotation_snapshots"]))
        with pytest.raises(RuntimeError, match="requires completed historical rotation"):
            startup.startup_mode(tmp_path, fd, data, plan, binding, artifact_owner=os.geteuid())
        (tmp_path / ".clientflow-rotation-pending.json").unlink()
        calls = []
        def verify(fd_arg, plan_arg, control_arg, binding_arg, *, artifact_owner):
            assert fd_arg == fd and plan_arg == plan and control_arg == data["expected_control"]
            assert binding_arg == startup.NEW
            calls.append(binding_arg)
        monkeypatch.setattr(startup, "verify_completed_store", verify)
        assert startup.startup_mode(tmp_path, fd, data, plan, binding, artifact_owner=os.geteuid()) == "ordinary"
        assert calls == [startup.NEW]
        wrong = startup.load_registry()
        wrong["active"]["enabled"] = True
        monkeypatch.setattr(startup, "load_registry", lambda: wrong)
        with pytest.raises(RuntimeError, match="differs from append-only review"):
            startup.startup_mode(tmp_path, fd, data, plan, binding, artifact_owner=os.geteuid())
    finally:
        os.close(fd)


def test_ordinary_registration_preflight_requires_cluster_and_receipt_before_mutation(tmp_path):
    data, plan, _, _ = startup.reviewed_historical_transition()
    binding = startup.ORDINARY_1255_REGISTRATION
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        original_mode = tmp_path.stat().st_mode
        with pytest.raises(RuntimeError, match="existing PostgreSQL cluster"):
            startup.require_preflight_cluster(tmp_path, fd, data, plan, binding)
        assert not list(tmp_path.iterdir())
        assert tmp_path.stat().st_mode == original_mode
        cluster = tmp_path / "postgres/data"
        cluster.mkdir(parents=True)
        version = cluster / "PG_VERSION"
        version.write_text("18\n")
        with pytest.raises(RuntimeError, match="completed historical rotation"):
            startup.require_preflight_cluster(tmp_path, fd, data, plan, binding)
        assert version.read_text() == "18\n"
        assert tmp_path.stat().st_mode == original_mode
    finally:
        os.close(fd)


def _next_review_fixture():
    """Synthetic test-only evidence; never a source-pinned operator review."""
    from scripts.verify_clientflow_managed_archive import propose_next_registry
    previous, _, _, _ = startup.reviewed_transition()
    data = deepcopy(previous)
    data["old_registry"] = deepcopy(previous["new_registry"])
    data["new_registry"] = propose_next_registry(registry=data["old_registry"])
    target = data["new_registry"]["active"]["target_release_id"]
    stable = data["new_registry"]["active"]["source_release_id"]
    row = startup.release_record(data["new_registry"], target)
    data["archive_evidence"]["verified"].append({
        "snapshot": row["snapshot"], "downloaded_bytes_verified": True,
        "approval_run_id": row["approval"]["approval_run_id"], "asset_id": 1,
        "github_release_id": 1, "tag": row["approval"]["github_release_tag"]})
    data["expected_control"].update(stable_release_id=stable, revision=6,
        stable_bundle_sha256=startup.release_record(data["old_registry"], stable)["snapshot"]["bundle_sha256"])
    data["expected_installations"] = {"3": stable}
    data["expected_high_water"] = {"3": 1255}
    data["production_preflight"].pop("inventory_protocol", None)
    data["production_preflight"]["machine_recovery"] = {"client_id": 3, "kind": "incoming_failed_update"}
    data["activation_backup_review"].update(stable_release_id=stable, control_revision=6,
        retained_release_ids=data["old_registry"]["retained_release_ids"])
    return data


def _pin_next_test_review(tmp_path, monkeypatch, data):
    import json, hashlib
    path = tmp_path / "next.json"
    path.write_text(json.dumps(data))
    monkeypatch.setattr(startup, "NEXT_REVIEW", path)
    monkeypatch.setattr(startup, "NEXT_REVIEW_SHA256", hashlib.sha256(path.read_bytes()).hexdigest())
    return path


def test_next_review_requires_independent_pin_and_exact_predecessor(tmp_path, monkeypatch):
    data = _next_review_fixture()
    path = tmp_path / "next.json"
    path.write_text("{}")
    monkeypatch.setattr(startup, "NEXT_REVIEW", path)
    monkeypatch.setattr(startup, "NEXT_REVIEW_SHA256", None)
    with pytest.raises(RuntimeError, match="Unpinned next"):
        startup.reviewed_next_transition()
    path = _pin_next_test_review(tmp_path, monkeypatch, data)
    expected = startup.reviewed_generalized_transition(data)
    assert startup.reviewed_next_transition() == expected
    monkeypatch.setattr(startup, "load_registry", lambda: data["old_registry"])
    assert startup.runtime_reviewed_transition() == expected
    monkeypatch.setattr(startup, "load_registry", lambda: data["new_registry"])
    assert startup.runtime_reviewed_transition() == expected
    monkeypatch.setattr(startup, "load_registry", lambda: startup.reviewed_transition()[0]["old_registry"])
    with pytest.raises(RuntimeError, match="Unreviewed next runtime registry"):
        startup.runtime_reviewed_transition()
    with pytest.raises(RuntimeError, match="exact completed generalized predecessor"):
        startup.next_predecessor_review({**data, "old_registry": data["new_registry"]}, expected[1])
    path.write_text("{}")
    with pytest.raises(RuntimeError, match="Next rotation review changed"):
        startup.reviewed_next_transition()


def test_next_rotation_preserves_predecessor_receipt_and_requires_exact_recovery(tmp_path, monkeypatch):
    data = _next_review_fixture()
    _pin_next_test_review(tmp_path, monkeypatch, data)
    _, plan, _, _ = startup.reviewed_next_transition()
    previous, prior, _, _ = startup.reviewed_transition()
    old, new = plan["current_registry_fingerprint"], plan["proposed_registry_fingerprint"]
    assert old == prior["proposed_registry_fingerprint"]
    monkeypatch.setattr(startup, "verify_inherited_mount", lambda *a, **k: None)
    monkeypatch.setattr(startup, "verify_retirement_journals", lambda *a: None)
    state = {"prior": False, "pending": False, "completed": False}
    monkeypatch.setattr(startup, "completion_present",
        lambda fd, p: state["prior"] if p == prior else state["completed"])
    monkeypatch.setattr(startup, "present", lambda fd: state["pending"])
    calls = []
    monkeypatch.setattr(startup, "verify_completion_receipt",
        lambda fd, p, control, binding: calls.append(("receipt", p, control, binding)))
    monkeypatch.setattr(startup, "verify_completed_store",
        lambda fd, p, control, binding, **kw: calls.append(("store", p, control, binding)))
    monkeypatch.setattr(startup, "read_exact", lambda fd, expected: calls.append(("intent", expected)))
    with pytest.raises(RuntimeError, match="completed predecessor"):
        startup.startup_mode(tmp_path, 9, data, plan, old, artifact_owner=0)
    state["prior"] = True
    assert startup.startup_mode(tmp_path, 9, data, plan, old, artifact_owner=0) == "ordinary"
    assert calls[-1] == ("store", prior, previous["expected_control"], old)
    assert startup.startup_mode(tmp_path, 9, data, plan, new, artifact_owner=0) == "rotation"
    assert calls[-1] == ("store", prior, previous["expected_control"], old)
    disabled = {**data, "activation_enabled": False}
    with pytest.raises(RuntimeError, match="explicit source activation"):
        startup.startup_mode(tmp_path, 9, disabled, plan, new, artifact_owner=0)
    state["pending"] = True
    assert startup.startup_mode(tmp_path, 9, data, plan, old, artifact_owner=0) == "rotation"
    assert calls[-1][0] == "intent"
    assert startup.startup_mode(tmp_path, 9, data, plan, new, artifact_owner=0) == "rotation"
    state["pending"] = False
    state["completed"] = True
    assert startup.startup_mode(tmp_path, 9, data, plan, new, artifact_owner=0) == "ordinary"
    assert calls[-1] == ("store", plan, data["expected_control"], new)
    with pytest.raises(RuntimeError, match="pinned completed retirement"):
        startup.startup_mode(tmp_path, 9, data, plan, startup.enabled_successor_fingerprint(data), artifact_owner=0)
    with pytest.raises(RuntimeError, match="restore-only"):
        startup.require_next_worker_scope(data, plan, old, restoring=False)
    startup.require_next_worker_scope(data, plan, old, restoring=True)
    startup.require_next_worker_scope(data, plan, new, restoring=False)


def test_next_preflight_denies_missing_cluster_or_receipt(tmp_path, monkeypatch):
    data = _next_review_fixture()
    _pin_next_test_review(tmp_path, monkeypatch, data)
    _, plan, _, _ = startup.reviewed_next_transition()
    old = plan["current_registry_fingerprint"]
    monkeypatch.setattr(startup, "verify_mount_lock", lambda *a: None)
    with pytest.raises(RuntimeError, match="existing PostgreSQL cluster"):
        startup.require_preflight_cluster(tmp_path, 9, data, plan, old)
    pg = tmp_path / "postgres/data/PG_VERSION"
    pg.parent.mkdir(parents=True)
    pg.write_text("17")
    monkeypatch.setattr(startup, "completion_present", lambda *a: False)
    with pytest.raises(RuntimeError, match="completed predecessor"):
        startup.require_preflight_cluster(tmp_path, 9, data, plan, old)
