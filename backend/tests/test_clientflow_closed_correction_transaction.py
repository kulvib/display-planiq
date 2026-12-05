"""Actual file operations and crash recovery with disposable synthetic bytes."""
from copy import deepcopy
from contextlib import contextmanager
import hashlib
import os
import signal

import pytest

from test_clientflow_closed_correction_planning import inputs
from service1.clientflow_closed_correction_planning import compile_closed_correction
from service1.clientflow_closed_correction_transaction import ClosedCorrectionRotation, filesystem_plan
from service1.clientflow_rotation_journal import JOURNAL_NAME, receipt_name


def fixture(tmp_path):
    current, kw = inputs()
    payloads = {}
    for row in current["releases"] + [kw["candidate"]]:
        snap = row["snapshot"]
        rid = snap["target_release_id"]
        raw = ("synthetic correction fixture " + rid).encode() * 64
        payloads[rid] = raw
        snap.update(bundle_size=len(raw), bundle_sha256=hashlib.sha256(raw).hexdigest())
    snaps = {row["snapshot"]["target_release_id"]: row["snapshot"]
             for row in current["releases"] + [kw["candidate"]]}
    for row in kw["archive_rows"]:
        row["snapshot"] = deepcopy(snaps[row["snapshot"]["target_release_id"]])
    kw["verified_render"] = {rid: deepcopy(snaps[rid]) for rid in current["retained_release_ids"]}
    kw["control"]["stable_bundle_sha256"] = snaps[kw["control"]["stable_release_id"]]["bundle_sha256"]
    review = compile_closed_correction(current, **kw)
    mount = tmp_path / "mount"
    mount.mkdir(mode=0o700)
    store = mount / "store"
    store.mkdir(mode=0o700)
    for rid in review["before"]:
        (store / (rid + ".tar")).write_bytes(payloads[rid])
    source = tmp_path / "incoming.tar"
    source.write_bytes(payloads[review["incoming"]["target_release_id"]])
    state = {"registry_fingerprint": review["draft_registry_fingerprint"],
             "control": deepcopy(review["current_control"])}
    return current, review, mount, source, state


def open_rotation(current, review, mount, state):
    @contextmanager
    def scope():
        yield lambda: deepcopy(state)
    return ClosedCorrectionRotation(mount, current, review, authority_scope=scope)


def active(mount):
    return {path.stem for path in (mount / "store").glob("*.tar")}


@pytest.mark.parametrize("cut", ["intent_durable", "outgoing_parked", "active_slot_empty",
    "published_pending_registry", "completion_receipt_durable", "pending_intent_cleared"])
@pytest.mark.skipif(not hasattr(os, "fork"), reason="POSIX kill")
def test_corrective_files_resume_after_process_death(tmp_path, cut):
    current, review, mount, source, state = fixture(tmp_path)
    pid = os.fork()
    if pid == 0:
        try:
            with open_rotation(current, review, mount, state) as rotation:
                def checkpoint(label):
                    if label == cut:
                        os.kill(os.getpid(), signal.SIGKILL)
                rotation.complete_files(source, checkpoint=checkpoint)
        finally:
            os._exit(91)
    _, status = os.waitpid(pid, 0)
    assert os.WIFSIGNALED(status) and os.WTERMSIG(status) == signal.SIGKILL
    with open_rotation(current, review, mount, state) as rotation:
        receipt = rotation.complete_files(source)
        assert receipt["stable_control"] == review["current_control"]
        assert receipt["disposition"] == "forward"
        assert receipt["production_authorized"] is False
        assert set(rotation._observe("parked")) == {review["outgoing"]}
        assert set(rotation._observe("staged")) == {review["incoming"]["target_release_id"]}
        assert rotation.complete_files(source) == receipt
    assert active(mount) == set(review["after"])
    assert not (mount / JOURNAL_NAME).exists()
    assert state["control"] == review["current_control"]


@pytest.mark.parametrize("cut", ["intent_durable", "outgoing_parked",
                                 "active_slot_empty", "published_pending_registry"])
def test_original_binding_restores_without_promoting_old_target(tmp_path, cut):
    current, review, mount, source, state = fixture(tmp_path)
    with open_rotation(current, review, mount, state) as rotation:
        def checkpoint(label):
            if label == cut:
                raise InterruptedError(label)
        with pytest.raises(InterruptedError):
            rotation.complete_files(source, checkpoint=checkpoint)
    state["registry_fingerprint"] = review["old_registry_fingerprint"]
    with open_rotation(current, review, mount, state) as rotation:
        assert rotation.restore_original()["disposition"] == "restore"
    assert active(mount) == set(review["before"])
    assert state["control"] == review["current_control"]


def test_rebound_receipt_is_read_only_and_tampering_denied(tmp_path):
    current, review, mount, source, state = fixture(tmp_path)
    with open_rotation(current, review, mount, state) as rotation:
        receipt = rotation.complete_files(source)
    state["control"] = deepcopy(review["proposed_control"])
    with open_rotation(current, review, mount, state) as rotation:
        assert rotation.complete_files(source) == receipt
        for action in (lambda: rotation.stage_from(source), rotation.recover):
            with pytest.raises(ValueError, match="already rebound"):
                action()
        (mount / "store" / (review["incoming"]["target_release_id"] + ".tar")).write_bytes(b"tamper")
        with pytest.raises(ValueError, match="digest mismatch"):
            rotation.complete_files(source)


def test_control_rebind_without_receipt_and_old_registry_new_control_denied(tmp_path):
    current, review, mount, source, state = fixture(tmp_path)
    state["control"] = deepcopy(review["proposed_control"])
    with open_rotation(current, review, mount, state) as rotation:
        with pytest.raises(ValueError, match="Durable forward completion"):
            rotation.complete_files(source)
    state["registry_fingerprint"] = review["old_registry_fingerprint"]
    with pytest.raises(ValueError, match="Unrecognized"):
        with open_rotation(current, review, mount, state):
            pytest.fail("Old registry plus new revision admitted")
    assert active(mount) == set(review["before"])


def test_changed_draft_and_open_control_rejected(tmp_path):
    current, review, mount, source, state = fixture(tmp_path)
    altered = deepcopy(review)
    altered["registry_draft"]["active"]["enabled"] = True
    with pytest.raises(ValueError):
        filesystem_plan(current, altered)
    state["control"]["fleet_open"] = True
    with pytest.raises(ValueError):
        with open_rotation(current, review, mount, state):
            pytest.fail("Open control admitted")
