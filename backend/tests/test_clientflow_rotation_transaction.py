"""Persistent restart, mount/store exclusion and authority binding with synthetic bytes."""
from copy import deepcopy
from contextlib import contextmanager
import fcntl
import os
import signal

import pytest

from service1.clientflow_rotation_filesystem import RotationStop
from service1.clientflow_rotation_journal import JOURNAL_NAME, receipt_name
from service1.clientflow_rotation_transaction import PersistentRotation, RECEIPT_SCHEMA
from test_clientflow_rotation_filesystem import fixture, closed_control


def setup(tmp_path, *, include_proposed=False):
    plan, snapshots, payloads, proposed = fixture(include_proposed=True)
    mount = tmp_path / "mount"
    mount.mkdir(mode=0o700)
    store = mount / "store"
    store.mkdir(mode=0o700)
    for rid in plan["before"]:
        (store / (rid + ".tar")).write_bytes(payloads[rid])
    private = store / ".managed-publication"
    private.mkdir(mode=0o700)
    (private / "historical.ready").write_bytes(b"untouched")
    source = tmp_path / "incoming.tar"
    source.write_bytes(payloads[plan["incoming"]])
    state = {"registry_fingerprint": plan["proposed_registry_fingerprint"],
             "control": closed_control(plan, snapshots)}
    return (plan, mount, source, state, proposed) if include_proposed else (plan, mount, source, state)


def open_engine(mount, plan, state):
    @contextmanager
    def scope():
        yield lambda: deepcopy(state)
    return PersistentRotation(mount, plan, authority_scope=scope)


def active(mount):
    return {p.stem for p in (mount / "store").glob("*.tar")}


@pytest.mark.parametrize("cut", ["intent_durable", "outgoing_parked", "active_slot_empty",
    "published_pending_registry", "completion_receipt_durable", "pending_intent_cleared"])
@pytest.mark.skipif(not hasattr(os, "fork"), reason="POSIX process kill")
def test_persistent_sigkill_then_new_process_context_resumes(tmp_path, cut):
    plan, mount, source, state = setup(tmp_path)
    with open_engine(mount, plan, state) as engine:
        assert engine.stage_from(source) == "staged"
        assert engine.stage_from(source) == "already_staged"
        with pytest.raises(RotationStop, match="No authorized"):
            engine.recover()
    pid = os.fork()
    if pid == 0:
        try:
            with open_engine(mount, plan, state) as engine:
                def checkpoint(label):
                    if label == cut:
                        os.kill(os.getpid(), signal.SIGKILL)
                engine.recover(begin=True, checkpoint=checkpoint)
        finally:
            os._exit(91)
    _, status = os.waitpid(pid, 0)
    assert os.WIFSIGNALED(status) and os.WTERMSIG(status) == signal.SIGKILL
    with open_engine(mount, plan, state) as engine:
        result = engine.recover()
        assert result["schema"] == RECEIPT_SCHEMA
        assert result["pending_intent_cleared"]
        assert result["disposition"] == "forward"
        assert not result["startup_clearance_authorized"]
        assert engine.recover() == result
        assert engine._observe("parked") and engine._observe("staged")
    assert active(mount) == set(plan["after"])
    assert (mount / receipt_name(plan)).is_file()
    assert not (mount / JOURNAL_NAME).exists()
    assert (mount / "store/.managed-publication/historical.ready").read_bytes() == b"untouched"


@pytest.mark.parametrize("cut", ["intent_durable", "outgoing_parked",
                                 "active_slot_empty", "published_pending_registry"])
def test_old_registry_restores_only_with_existing_intent(tmp_path, cut):
    plan, mount, source, state = setup(tmp_path)
    with open_engine(mount, plan, state) as engine:
        engine.stage_from(source)
        def interrupt(label):
            if label == cut:
                raise InterruptedError(label)
        with pytest.raises(InterruptedError):
            engine.recover(begin=True, checkpoint=interrupt)
    state["registry_fingerprint"] = plan["current_registry_fingerprint"]
    with open_engine(mount, plan, state) as engine:
        assert engine.recover()["disposition"] == "restore"
        assert engine.recover()["pending_intent_cleared"]
    assert active(mount) == set(plan["before"])


def test_mount_store_locks_and_closed_control(tmp_path):
    plan, mount, source, state = setup(tmp_path)
    for path in (mount, mount / "store"):
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with pytest.raises(BlockingIOError):
                with open_engine(mount, plan, state):
                    pytest.fail("Competing lock acquired")
        finally:
            os.close(fd)
    with open_engine(mount, plan, state) as engine:
        engine.stage_from(source)
        state["control"]["fleet_open"] = True
        with pytest.raises(RotationStop, match="Closed authority changed"):
            engine.recover(begin=True)
    assert active(mount) == set(plan["before"])
    assert not (mount / JOURNAL_NAME).exists()


def test_authority_change_after_durable_step_stops_and_resume_rechecks(tmp_path):
    plan, mount, source, state = setup(tmp_path)
    with open_engine(mount, plan, state) as engine:
        engine.stage_from(source)
        def change(label):
            if label == "outgoing_parked":
                state["control"]["revision"] += 1
        with pytest.raises(RotationStop, match="Closed authority changed"):
            engine.recover(begin=True, checkpoint=change)
    assert active(mount) == set(plan["before"])
    assert (mount / JOURNAL_NAME).is_file()
    state["control"]["revision"] -= 1
    with open_engine(mount, plan, state) as engine:
        assert engine.recover()["pending_intent_cleared"]


def test_replaced_directory_and_unknown_files_stop(tmp_path):
    plan, mount, source, state = setup(tmp_path)
    with open_engine(mount, plan, state) as engine:
        engine.stage_from(source)
        (mount / "store/unknown.tar").write_bytes(b"unknown")
        with pytest.raises(RotationStop, match="Unexpected rotation filename"):
            engine.recover(begin=True)
        (mount / "store/unknown.tar").unlink()
        (mount / "store").rename(mount / "old-store")
        (mount / "store").mkdir(mode=0o700)
        with pytest.raises(RotationStop, match="directory replaced"):
            engine.recover(begin=True)
    assert not (mount / JOURNAL_NAME).exists()


def test_old_binding_no_begin_and_bad_source(tmp_path):
    plan, mount, source, state = setup(tmp_path)
    state["registry_fingerprint"] = plan["current_registry_fingerprint"]
    with open_engine(mount, plan, state) as engine:
        original = source.read_bytes()
        source.write_bytes(b"bad")
        with pytest.raises(RotationStop, match="Source digest mismatch"):
            engine.stage_from(source)
        source.write_bytes(original)
        assert engine.stage_from(source) == "staged"
        with pytest.raises(RotationStop, match="No authorized"):
            engine.recover(begin=True)
    assert active(mount) == set(plan["before"])


def test_unrelated_pending_journal_denies_workspace_creation(tmp_path):
    plan, mount, source, state = setup(tmp_path)
    marker = mount / JOURNAL_NAME
    marker.symlink_to(mount / "missing")
    with pytest.raises(OSError):
        with open_engine(mount, plan, state):
            pytest.fail("Unknown journal")
    assert marker.is_symlink()
    assert active(mount) == set(plan["before"])


def test_authority_scope_is_nested_inside_both_filesystem_locks(tmp_path):
    plan, mount, source, state = setup(tmp_path)
    events = []
    @contextmanager
    def scope():
        def verify_locks():
            for path in (mount, mount / "store"):
                fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    with pytest.raises(BlockingIOError):
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                finally:
                    os.close(fd)
        verify_locks()
        events.append("enter")
        try:
            yield lambda: deepcopy(state)
        finally:
            verify_locks()
            events.append("exit")
    with PersistentRotation(mount, plan, authority_scope=scope) as engine:
        engine.stage_from(source)
        engine.recover(begin=True)
    assert events == ["enter", "exit"]
    for path in (mount, mount / "store"):
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(fd)


def test_inherited_mount_lock_survives_engine_context(tmp_path):
    plan, mount, source, state = setup(tmp_path)
    fd = os.open(mount, os.O_RDONLY | os.O_DIRECTORY)
    @contextmanager
    def scope():
        yield lambda: deepcopy(state)
    try:
        with pytest.raises(ValueError, match="does not hold mount lock"):
            with PersistentRotation(mount, plan, authority_scope=scope, inherited_mount_fd=fd):
                pytest.fail("Unlocked inherited descriptor accepted")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with PersistentRotation(mount, plan, authority_scope=scope, inherited_mount_fd=fd) as engine:
            engine.stage_from(source)
            engine.recover(begin=True)
        contender = os.open(mount, os.O_RDONLY | os.O_DIRECTORY)
        try:
            with pytest.raises(BlockingIOError):
                fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with pytest.raises(BlockingIOError):
                with PersistentRotation(mount, plan, authority_scope=scope, inherited_mount_fd=contender):
                    pytest.fail("Unrelated lock descriptor accepted")
        finally:
            os.close(contender)
    finally:
        os.close(fd)


def test_completed_startup_fast_path_verifies_receipt_and_store_without_authority_worker(tmp_path):
    from scripts import clientflow_rotation_startup as startup
    plan, mount, source, state = setup(tmp_path)
    with open_engine(mount, plan, state) as engine:
        engine.stage_from(source)
        engine.recover(begin=True)
    data = {"schema_version": 1, "activation_enabled": True, "expected_control": state["control"]}
    fd = os.open(mount, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert startup.startup_mode(mount, fd, data, plan, state["registry_fingerprint"],
                                    artifact_owner=os.geteuid()) == "ordinary"
        with pytest.raises(RuntimeError, match="Completion receipt differs"):
            startup.startup_mode(mount, fd, data, plan, plan["current_registry_fingerprint"],
                                 artifact_owner=os.geteuid())
        incoming = mount / "store" / (plan["incoming"] + ".tar")
        incoming.write_bytes(b"corrupted")
        with pytest.raises(RotationStop, match="digest mismatch"):
            startup.startup_mode(mount, fd, data, plan, state["registry_fingerprint"],
                                 artifact_owner=os.geteuid())
    finally:
        os.close(fd)


def test_restored_completion_refuses_new_registry_startup(tmp_path):
    from scripts import clientflow_rotation_startup as startup
    plan, mount, source, state = setup(tmp_path)
    with open_engine(mount, plan, state) as engine:
        engine.stage_from(source)
        def interrupt(label):
            if label == "active_slot_empty":
                raise InterruptedError(label)
        with pytest.raises(InterruptedError):
            engine.recover(begin=True, checkpoint=interrupt)
    state["registry_fingerprint"] = plan["current_registry_fingerprint"]
    with open_engine(mount, plan, state) as engine:
        assert engine.recover()["disposition"] == "restore"
    data = {"schema_version": 1, "activation_enabled": True, "expected_control": state["control"]}
    fd = os.open(mount, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert startup.startup_mode(mount, fd, data, plan, state["registry_fingerprint"],
                                    artifact_owner=os.geteuid()) == "ordinary"
        with pytest.raises(RuntimeError, match="Completion receipt differs"):
            startup.startup_mode(mount, fd, data, plan, plan["proposed_registry_fingerprint"],
                                 artifact_owner=os.geteuid())
    finally:
        os.close(fd)


def test_enabled_successor_fast_path_uses_real_original_receipt_and_store(tmp_path):
    from scripts import clientflow_rotation_startup as startup
    plan, mount, source, state, proposed = setup(tmp_path, include_proposed=True)
    data = {"schema_version": 1, "activation_enabled": True, "expected_control": state["control"],
            "new_registry": proposed}
    assert startup.fingerprint(proposed) == plan["proposed_registry_fingerprint"]
    enabled = startup.enabled_successor_fingerprint(data)
    assert enabled not in (plan["current_registry_fingerprint"], plan["proposed_registry_fingerprint"])
    with open_engine(mount, plan, state) as engine:
        engine.stage_from(source)
        engine.recover(begin=True)
    receipt = mount / receipt_name(plan)
    original = receipt.read_bytes()
    fd = os.open(mount, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert startup.startup_mode(mount, fd, data, plan, enabled,
                                    artifact_owner=os.geteuid()) == "ordinary"
        assert receipt.read_bytes() == original
        incoming = mount / "store" / (plan["incoming"] + ".tar")
        incoming.write_bytes(b"corrupted")
        with pytest.raises(RotationStop, match="digest mismatch"):
            startup.startup_mode(mount, fd, data, plan, enabled,
                                 artifact_owner=os.geteuid())
    finally:
        os.close(fd)


def test_prepared_alias_avoids_full_copy_and_preserves_recovery(tmp_path):
    plan, mount, source, state = setup(tmp_path)
    plan["inventory_protocol"] = "legacy_update_v1"
    plan["qualified_retry_targets"] = {"3": plan["incoming_snapshot"]}
    private = mount / "store/.managed-publication"
    (private / "historical.ready").unlink()
    ready = private / (plan["incoming"] + ".ready")
    ready.write_bytes(source.read_bytes())
    original = ready.stat()
    with open_engine(mount, plan, state) as engine:
        assert engine.stage_from_prepared(source) == "prepared_alias_staged"
        assert engine.stage_from_prepared(source) == "already_staged"
        staged = os.stat(plan["incoming"] + ".tar", dir_fd=engine.fds["staged"])
        assert (staged.st_dev, staged.st_ino) == (original.st_dev, original.st_ino)
        assert active(mount) == set(plan["before"])
        result = engine.recover(begin=True)
        assert result["pending_intent_cleared"]
        assert result["disposition"] == "forward"
    published = mount / "store" / (plan["incoming"] + ".tar")
    assert published.stat().st_ino == ready.stat().st_ino == original.st_ino
    assert ready.read_bytes() == source.read_bytes()
    assert active(mount) == set(plan["after"])


@pytest.mark.parametrize("bad", ["archive", "ready", "extra", "unreviewed"])
def test_prepared_alias_rejects_bad_evidence_before_active_mutation(tmp_path, bad):
    plan, mount, source, state = setup(tmp_path)
    if bad != "unreviewed":
        plan["inventory_protocol"] = "legacy_update_v1"
        plan["qualified_retry_targets"] = {"3": plan["incoming_snapshot"]}
    private = mount / "store/.managed-publication"
    (private / "historical.ready").unlink()
    ready = private / (plan["incoming"] + ".ready")
    ready.write_bytes(source.read_bytes())
    if bad == "archive":
        source.write_bytes(b"bad")
    if bad == "ready":
        ready.write_bytes(b"bad")
    if bad == "extra":
        (private / "unexpected").write_bytes(b"bad")
    with open_engine(mount, plan, state) as engine:
        with pytest.raises(RotationStop):
            engine.stage_from_prepared(source)
        assert not os.listdir(engine.fds["staged"])
    assert active(mount) == set(plan["before"])
    assert not (mount / JOURNAL_NAME).exists()
