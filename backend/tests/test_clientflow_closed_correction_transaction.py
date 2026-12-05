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


def fleet_fixture(tmp_path):
    """Same disposable bytes as the historical test, using shared fleet plan."""
    from service1.clientflow_fleet_successor_planning import compile_closed_successor, MATRIX_PASS
    from service1.clientflow_managed_release_registry import release_record
    current, historical, mount, source, state = fixture(tmp_path)
    candidate = historical["registry_draft"]["releases"][-1]
    sources = [historical["current_control"]["stable_release_id"],
               current["active"]["target_release_id"]]
    installed = {1000+i: sources[i % len(sources)] for i in range(100)}
    pairs = []
    for rid in sources:
        snap = release_record(current, rid)["snapshot"]
        pairs.append({"source_release_id": rid, "source_bundle_sha256": snap["bundle_sha256"],
            "source_commit": snap["source_commit"], "candidate_id": candidate["snapshot"]["target_release_id"],
            "candidate_sha256": candidate["snapshot"]["release_candidate_sha256"], "status": "PASS",
            "activation_verified": False, "direct_forward_certified": False,
            **dict.fromkeys(MATRIX_PASS, True)})
    control = historical["current_control"]
    database = {"database_snapshot_complete": True, "blockers": [],
        "stable_release_id": control["stable_release_id"], "control_revision": control["revision"],
        "retained_contract": current["retained_release_ids"],
        "required_artifacts": [control["stable_release_id"]],
        "clients": {cid: {"evidence": "durable_installation", "release_id": rid,
                          "online": cid % 4 != 0} for cid, rid in installed.items()}}
    survey = {"installed": installed, "installed_high_water": {
        cid: release_record(current, rid)["snapshot"]["target_release_sequence"]
        for cid, rid in installed.items()}, "trusted_collection_required": True,
        "rotation_authorized": False, "deletion_authorized": False}
    review = compile_closed_successor(current, catalog=historical["catalog_unchanged"],
        control=control, candidate=candidate, archive_rows=historical["archive_reference_draft"],
        database=database, verified_render={rid: release_record(current, rid)["snapshot"]
                                          for rid in current["retained_release_ids"]},
        survey=survey, security_policy={"minimum_safe_release_sequence": 1239,
                                       "revoked_release_ids": []},
        available_bytes=1024**3, preparation_pairs=pairs)
    assert review["fleet_count"] == 100
    state["registry_fingerprint"] = review["draft_registry_fingerprint"]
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
@pytest.mark.parametrize("factory", [fixture, fleet_fixture], ids=["historical", "fleet-100"])
def test_corrective_files_resume_after_process_death(tmp_path, cut, factory):
    current, review, mount, source, state = factory(tmp_path)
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
@pytest.mark.parametrize("factory", [fixture, fleet_fixture], ids=["historical", "fleet-100"])
def test_original_binding_restores_without_promoting_old_target(tmp_path, cut, factory):
    current, review, mount, source, state = factory(tmp_path)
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


@pytest.mark.parametrize("factory", [fixture, fleet_fixture], ids=["historical", "fleet-100"])
def test_rebound_receipt_is_read_only_and_tampering_denied(tmp_path, factory):
    current, review, mount, source, state = factory(tmp_path)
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


@pytest.mark.parametrize("factory", [fixture, fleet_fixture], ids=["historical", "fleet-100"])
def test_control_rebind_without_receipt_and_old_registry_new_control_denied(tmp_path, factory):
    current, review, mount, source, state = factory(tmp_path)
    state["control"] = deepcopy(review["proposed_control"])
    with open_rotation(current, review, mount, state) as rotation:
        with pytest.raises(ValueError, match="Durable forward completion"):
            rotation.complete_files(source)
    state["registry_fingerprint"] = review["old_registry_fingerprint"]
    with pytest.raises(ValueError, match="Unrecognized"):
        with open_rotation(current, review, mount, state):
            pytest.fail("Old registry plus new revision admitted")
    assert active(mount) == set(review["before"])


@pytest.mark.parametrize("factory", [fixture, fleet_fixture], ids=["historical", "fleet-100"])
def test_changed_draft_and_open_control_rejected(tmp_path, factory):
    current, review, mount, source, state = factory(tmp_path)
    altered = deepcopy(review)
    altered["registry_draft"]["active"]["enabled"] = True
    with pytest.raises(ValueError):
        filesystem_plan(current, altered)
    state["control"]["fleet_open"] = True
    with pytest.raises(ValueError):
        with open_rotation(current, review, mount, state):
            pytest.fail("Open control admitted")
