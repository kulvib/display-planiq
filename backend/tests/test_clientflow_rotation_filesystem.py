"""Exercise real hard links, fsync, interruption and recovery in owned temp stores."""
from copy import deepcopy
import fcntl
import hashlib
import os

import pytest

from service1.clientflow_rotation_filesystem import IsolatedRotation, RotationStop
from service1.clientflow_rotation_journal import JOURNAL_NAME, JournalDenied, receipt_name
from service1.clientflow_rotation_planning import plan_rotation
from scripts.tests.qualification_registry_fixture import pre_rotation_registry


def fixture(*, include_proposed=False):
    current = pre_rotation_registry()
    current["active"]["enabled"] = False
    proposed = deepcopy(current)
    stable = current["active"]["target_release_id"]
    incoming = "clientflow-1.4.3-seq-1253"
    # Use the actual preregistered edge and immutable historical rows. Only
    # payload digests/sizes below become disposable synthetic test bytes.
    from service1.clientflow_qualification_planning import registered_qualification
    source, candidate, revision = registered_qualification(current)
    assert source["snapshot"]["target_release_id"] == stable
    assert candidate["snapshot"]["target_release_id"] == incoming
    assert revision == 4
    proposed["active"] = dict(source_release_id=stable, target_release_id=incoming, revision=4, enabled=False)
    proposed["retained_release_ids"] = current["retained_release_ids"][1:] + [incoming]
    payloads = {}
    snapshots = {}
    for entry in proposed["releases"]:
        snap = entry["snapshot"]
        rid = snap["target_release_id"]
        raw = ("synthetic test payload:" + rid).encode() * 64
        snap.update(bundle_size=len(raw), bundle_sha256=hashlib.sha256(raw).hexdigest())
        payloads[rid] = raw
        snapshots[rid] = snap
        for old in current["releases"]:
            if old["snapshot"]["target_release_id"] == rid:
                old["snapshot"].update(bundle_size=len(raw), bundle_sha256=snap["bundle_sha256"])
    plan = plan_rotation(current, proposed, stable_release_id=stable, control_revision=4,
        installed={i: stable for i in range(1,121)},
        verified_render={rid: snapshots[rid] for rid in current["retained_release_ids"]},
        verified_archive=snapshots, verified_staged={incoming: snapshots[incoming]},
        required_artifacts=[stable], security_policy={
            "minimum_safe_release_sequence": 1239, "revoked_release_ids":[]},
        database_blockers=[], unclassified_archive_tags=[])
    return (plan, snapshots, payloads, proposed) if include_proposed else (plan, snapshots, payloads)


class Interrupted(BaseException):
    pass


@pytest.mark.parametrize("cut", ["outgoing_parked", "active_slot_empty", "published_pending_registry"])
@pytest.mark.parametrize("resume", [True, False])
def test_interrupt_each_durable_step_then_resume_or_restore(cut, resume):
    plan, snapshots, payloads = fixture()
    def interrupt(state):
        if state == cut:
            raise Interrupted(state)
    with IsolatedRotation(plan, snapshots, payloads) as store:
        with pytest.raises(Interrupted):
            store.advance(checkpoint=interrupt)
        assert store.observe()["state"] == cut
        if resume:
            assert store.advance()["state"] == "published_pending_registry"
            assert set(store._observe("active")) == set(plan["after"])
            assert store.advance()["state"] == "published_pending_registry"
        else:
            assert store.restore_before()["state"] == "old_inventory_restored"
            assert set(store._observe("active")) == set(plan["before"])
        assert store._observe("parked")[plan["outgoing"]] == snapshots[plan["outgoing"]]
        assert store._observe("staged")[plan["incoming"]] == snapshots[plan["incoming"]]
        assert len(store._observe("active")) == 3


def test_restore_interruption_is_resumable():
    plan, snapshots, payloads = fixture()
    for cut in ("active_slot_empty", "outgoing_parked"):
        with IsolatedRotation(plan, snapshots, payloads) as store:
            store.advance()
            def interrupt(state):
                if state == cut:
                    raise Interrupted(state)
            with pytest.raises(Interrupted):
                store.restore_before(checkpoint=interrupt)
            assert store.restore_before()["state"] == "old_inventory_restored"
            assert set(store._observe("active")) == set(plan["before"])


def test_corrupt_stage_and_unknown_file_stop_before_active_change():
    plan, snapshots, payloads = fixture()
    with IsolatedRotation(plan, snapshots, payloads) as store:
        (store.root / "staged" / (plan["incoming"] + ".tar")).write_bytes(b"corrupt")
        with pytest.raises(RotationStop, match="digest mismatch"):
            store.advance()
        assert set(store._observe("active")) == set(plan["before"])
    with IsolatedRotation(plan, snapshots, payloads) as store:
        (store.root / "parked" / "unknown.tar").write_bytes(b"unknown")
        with pytest.raises(RotationStop, match="Unexpected rotation filename"):
            store.advance()
        assert set(store._observe("active")) == set(plan["before"])


def test_existing_identical_bytes_different_inode_do_not_allow_unlink():
    plan, snapshots, payloads = fixture()
    with IsolatedRotation(plan, snapshots, payloads) as store:
        outgoing = plan["outgoing"]
        (store.root / "parked" / (outgoing + ".tar")).write_bytes(payloads[outgoing])
        assert store.observe()["state"] == "outgoing_parked"
        # A noninitial state with no durable intent is not recoverable by guess.
        with pytest.raises(RotationStop, match="Missing journal"):
            store.advance()
        assert set(store._observe("active")) == set(plan["before"])


def test_concurrent_rotation_is_denied():
    plan, snapshots, payloads = fixture()
    with IsolatedRotation(plan, snapshots, payloads) as store:
        fd = os.open(store.root / "active", os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with pytest.raises(BlockingIOError):
                store.advance()
        finally:
            os.close(fd)
        assert store.observe()["state"] == "ready"


def test_rehearsal_does_not_accept_a_live_store_path():
    plan, snapshots, payloads = fixture()
    with pytest.raises(TypeError):
        IsolatedRotation(plan, snapshots, payloads, root="/var/data/clientflow-release-artifacts")

@pytest.mark.skipif(not hasattr(os, "fork"), reason="POSIX real process kill test")
@pytest.mark.parametrize("cut", ["outgoing_parked", "active_slot_empty", "published_pending_registry"])
@pytest.mark.parametrize("resume", [True, False])
def test_sigkill_after_durable_step_then_reopen(cut, resume):
    import signal
    plan, snapshots, payloads = fixture()
    with IsolatedRotation(plan, snapshots, payloads) as store:
        pid = os.fork()
        if pid == 0:
            try:
                def kill_at(state):
                    if state == cut:
                        os.kill(os.getpid(), signal.SIGKILL)
                store.advance(checkpoint=kill_at)
            finally:
                os._exit(91)
        _, status = os.waitpid(pid, 0)
        assert os.WIFSIGNALED(status) and os.WTERMSIG(status) == signal.SIGKILL
        store.reopen_descriptors()
        assert store.journal_observation()["state"] == cut
        assert (store.root / JOURNAL_NAME).is_file()
        assert not store.journal_observation()["startup_clearance_authorized"]
        if resume:
            assert store.advance()["state"] == "published_pending_registry"
            assert set(store._observe("active")) == set(plan["after"])
        else:
            assert store.restore_before()["state"] == "old_inventory_restored"
            assert set(store._observe("active")) == set(plan["before"])
        assert store._observe("parked")[plan["outgoing"]] == snapshots[plan["outgoing"]]
        assert store._observe("staged")[plan["incoming"]] == snapshots[plan["incoming"]]

def test_journal_tamper_stops_resume_and_preserves_every_active_name():
    plan, snapshots, payloads = fixture()
    with IsolatedRotation(plan, snapshots, payloads) as store:
        def interrupt(state):
            if state == "outgoing_parked":
                raise Interrupted(state)
        with pytest.raises(Interrupted):
            store.advance(checkpoint=interrupt)
        assert store.journal_observation()["state"] == "outgoing_parked"
        marker = store.root / JOURNAL_NAME
        marker.write_bytes(b'{"tampered":true}')
        with pytest.raises(JournalDenied, match="differs"):
            store.advance()
        with pytest.raises(JournalDenied, match="differs"):
            store.restore_before()
        assert set(store._observe("active")) == set(plan["before"])


def test_verified_final_inventory_is_not_startup_clearance():
    plan, snapshots, payloads = fixture()
    with IsolatedRotation(plan, snapshots, payloads) as store:
        store.advance()
        result = store.journal_observation(plan["proposed_registry_fingerprint"])
        assert result["state"] == "registry_switched"
        assert result["intent_verified"] and result["journal_preserved"]
        assert not result["startup_clearance_authorized"]
        assert not result["deletion_authorized"]
        assert (store.root / JOURNAL_NAME).exists()

def closed_control(plan, snapshots):
    stable = plan["stable_release_id"]
    return dict(stable_release_id=stable, stable_bundle_sha256=snapshots[stable]["bundle_sha256"],
                revision=plan["control_revision"], cutover_enabled=False,
                fleet_open=False, fresh_install_open=False)


def test_same_bytes_different_inode_with_valid_intent_never_unlinks_active():
    plan, snapshots, payloads = fixture()
    with IsolatedRotation(plan, snapshots, payloads) as store:
        store._ensure_intent()
        outgoing = plan["outgoing"]
        (store.root / "parked" / (outgoing + ".tar")).write_bytes(payloads[outgoing])
        with pytest.raises(RotationStop, match="No identical durable recovery link"):
            store.advance()
        assert set(store._observe("active")) == set(plan["before"])


def test_finalization_refuses_old_registry_open_control_and_unknown_bytes():
    plan, snapshots, payloads = fixture()
    with IsolatedRotation(plan, snapshots, payloads) as store:
        store.advance()
        control = closed_control(plan, snapshots)
        old = plan["current_registry_fingerprint"]
        new = plan["proposed_registry_fingerprint"]
        with pytest.raises(JournalDenied, match="new registry"):
            store.finalize(binding=old, control=control, disposition="forward")
        with pytest.raises(JournalDenied, match="gates open"):
            store.finalize(binding=new, control={**control, "fleet_open": True}, disposition="forward")
        with pytest.raises(JournalDenied, match="gates open"):
            store.finalize(binding=new, control={**control, "revision": control["revision"]+1}, disposition="forward")
        assert (store.root / JOURNAL_NAME).is_file()
        assert not (store.root / receipt_name(plan)).exists()
        (store.root / "staged" / (plan["incoming"] + ".tar")).write_bytes(b"corrupt")
        with pytest.raises(RotationStop, match="digest mismatch"):
            store.finalize(binding=new, control=control, disposition="forward")
        assert (store.root / JOURNAL_NAME).is_file()


@pytest.mark.skipif(not hasattr(os, "fork"), reason="POSIX real process kill test")
@pytest.mark.parametrize("cut", ["completion_receipt_durable", "pending_intent_cleared"])
@pytest.mark.parametrize("disposition", ["forward", "restore"])
def test_completion_sigkill_then_reopen_is_idempotent(cut, disposition):
    import signal
    plan, snapshots, payloads = fixture()
    with IsolatedRotation(plan, snapshots, payloads) as store:
        store.advance()
        if disposition == "restore":
            store.restore_before()
        binding = plan["proposed_registry_fingerprint" if disposition == "forward"
                       else "current_registry_fingerprint"]
        control = closed_control(plan, snapshots)
        pid = os.fork()
        if pid == 0:
            try:
                def kill_at(state):
                    if state == cut:
                        os.kill(os.getpid(), signal.SIGKILL)
                store.finalize(binding=binding, control=control, disposition=disposition,
                               checkpoint=kill_at)
            finally:
                os._exit(91)
        _, status = os.waitpid(pid, 0)
        assert os.WIFSIGNALED(status) and os.WTERMSIG(status) == signal.SIGKILL
        store.reopen_descriptors()
        assert (store.root / receipt_name(plan)).is_file()
        assert (store.root / JOURNAL_NAME).exists() == (cut == "completion_receipt_durable")
        result = store.finalize(binding=binding, control=control, disposition=disposition)
        assert result["pending_intent_cleared"] and not result["production_authorized"]
        assert result == store.finalize(binding=binding, control=control, disposition=disposition)
        assert not (store.root / JOURNAL_NAME).exists()
        assert len(store._observe("active")) == 3
        assert store._observe("parked") and store._observe("staged")
        with pytest.raises(RotationStop, match="already finalized"):
            store.advance()
        with pytest.raises(RotationStop, match="already finalized"):
            store.restore_before()


def test_completed_receipt_never_overwritten(tmp_path):
    plan, snapshots, payloads = fixture()
    with IsolatedRotation(plan, snapshots, payloads) as store:
        store.advance()
        kwargs = dict(binding=plan["proposed_registry_fingerprint"],
                      control=closed_control(plan, snapshots), disposition="forward")
        def stop(state):
            if state == "completion_receipt_durable":
                raise Interrupted(state)
        with pytest.raises(Interrupted):
            store.finalize(**kwargs, checkpoint=stop)
        receipt = store.root / receipt_name(plan)
        receipt.write_bytes(b"tampered")
        with pytest.raises(JournalDenied, match="differs"):
            store.finalize(**kwargs)
        assert receipt.read_bytes() == b"tampered"
        assert (store.root / JOURNAL_NAME).exists()
