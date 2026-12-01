"""Real filesystem recovery of reviewed retirement in disposable test stores."""
from contextlib import contextmanager
from copy import deepcopy
import hashlib
import os

import pytest

from scripts import clientflow_rotation_startup as startup
from service1.clientflow_rotation_filesystem import RotationStop
from service1.clientflow_rotation_planning import plan_rotation, review_generalized_rotation, fingerprint
from service1.clientflow_rotation_transaction import PersistentRotation
from service1.clientflow_rotation_retirement import retire_completed, retirement_completed


def fixture(tmp_path, *, ordinary=False, prepared=False):
    assert not prepared or ordinary
    data, _, _, installed = startup.reviewed_historical_transition()
    old, new = deepcopy(data["old_registry"]), deepcopy(data["new_registry"])
    if ordinary:
        # Construct the equivalent ordinary successor without a qualification
        # edge in either registry; these are synthetic test documents only.
        qualifier = new["archived_qualification_ids"][0]
        for registry in (old, new):
            registry["releases"] = [row for row in registry["releases"]
                                    if row["snapshot"]["target_release_id"] != qualifier]
            registry["transitions"] = [edge for edge in registry["transitions"]
                if qualifier not in (edge["source_release_id"], edge["target_release_id"])]
            registry.pop("archived_qualification_ids", None)
    payloads, archive = {}, {}
    for registry in (old, new):
        for row in registry["releases"]:
            snap = row["snapshot"]
            rid = snap["target_release_id"]
            raw = ("fixture release bytes: " + rid).encode() * 8
            snap.update(bundle_size=len(raw), bundle_sha256=hashlib.sha256(raw).hexdigest())
            payloads[rid], archive[rid] = raw, snap
    stable = new["active"]["source_release_id"]
    incoming = new["active"]["target_release_id"]
    qualifier = None if ordinary else new["archived_qualification_ids"][0]
    planner = review_generalized_rotation if ordinary else plan_rotation
    extra = {"inventory_complete": True, "installed_high_water": {
        cid: archive[rid]["target_release_sequence"] for cid, rid in installed.items()}} if ordinary else {}
    plan = planner(old, new, stable_release_id=stable, control_revision=4,
        installed=installed, verified_render={rid: archive[rid] for rid in old["retained_release_ids"]},
        verified_archive=archive, verified_staged={incoming: archive[incoming]},
        required_artifacts=[stable], security_policy={"minimum_safe_release_sequence":1239,
            "revoked_release_ids":[]}, database_blockers=[], unclassified_archive_tags=[], **extra)
    if prepared:
        # Synthetic exercise of the prepared alias path, not production
        # certification. Bind these fields before creating the rotation intent.
        plan["inventory_protocol"] = "legacy_update_v1"
        plan["qualified_retry_targets"] = {"3": archive[incoming]}
    control = {**data["expected_control"], "stable_bundle_sha256": archive[stable]["bundle_sha256"]}
    @contextmanager
    def scope():
        yield lambda: {"registry_fingerprint":fingerprint(new), "control":control}
    mount = tmp_path / "mount"
    mount.mkdir(mode=0o700)
    store = mount / "store"
    store.mkdir(mode=0o700)
    for rid in plan["before"]:
        (store / (rid+".tar")).write_bytes(payloads[rid])
    private = store / ".managed-publication"
    if qualifier is not None:
        private.mkdir(mode=0o700)
        (private / (qualifier+".ready")).write_bytes(payloads[qualifier])
    source = tmp_path / "incoming.tar"
    source.write_bytes(payloads[incoming])
    def open_engine():
        return PersistentRotation(mount, plan, authority_scope=scope)
    with open_engine() as engine:
        if prepared:
            private.mkdir(mode=0o700)
            (private / (incoming + ".ready")).write_bytes(source.read_bytes())
            engine.stage_from_prepared(source)
        else:
            engine.stage_from(source)
        engine.recover(begin=True)
    evidence = dict(registry_fingerprint=fingerprint(new), active_release_ids=sorted(plan["after"]),
        stable_release_id=stable, control_revision=4, backend_verified=True,
        backup_restore_verified=True, historical_recovery_verified=True, operator_retirement_approved=True)
    return open_engine, mount, plan, old, new, archive, evidence, qualifier


@pytest.mark.parametrize("cut", ["retirement_intent_durable", "staged_alias_retired",
    "parked_release_retired", "qualification_retired", "retirement_receipt_durable"])
def test_retirement_resumes_exact_partial_state(tmp_path, cut):
    open_engine, mount, plan, old, new, archive, evidence, qualifier = fixture(tmp_path)
    def interrupted(label):
        if label == cut:
            raise InterruptedError(label)
    with open_engine() as engine:
        with pytest.raises(InterruptedError):
            retire_completed(engine, old, new, verified_archive=archive, post_rotation=evidence,
                             checkpoint=interrupted)
    with open_engine() as engine:
        result = retire_completed(engine, old, new, verified_archive=archive, post_rotation=evidence)
        assert result == retire_completed(engine, old, new, verified_archive=archive, post_rotation=evidence)
        assert result["local_retired_release_ids"] == sorted([plan["outgoing"], qualifier])
        assert not result["github_archive_mutated"] and not result["database_mutated"]
        assert not engine._observe("parked") and not engine._observe("staged")
    assert {p.stem for p in (mount / "store").glob("*.tar")} == set(plan["after"])
    assert not list((mount / "store/.managed-publication").iterdir())


def test_retirement_requires_postrotation_approval_all_archives_and_exact_private_bytes(tmp_path):
    open_engine, mount, plan, old, new, archive, evidence, qualifier = fixture(tmp_path)
    private = mount / "store/.managed-publication" / (qualifier+".ready")
    with open_engine() as engine:
        with pytest.raises(RotationStop, match="Separate post-rotation"):
            retire_completed(engine, old, new, verified_archive=archive,
                             post_rotation={**evidence, "operator_retirement_approved":False})
        incomplete = {rid:snap for rid,snap in archive.items() if rid != qualifier}
        with pytest.raises(RotationStop, match="Fresh archive"):
            retire_completed(engine, old, new, verified_archive=incomplete, post_rotation=evidence)
        before = private.read_bytes()
        private.write_bytes(b"corrupt")
        with pytest.raises(RotationStop, match="digest mismatch"):
            retire_completed(engine, old, new, verified_archive=archive, post_rotation=evidence)
        private.write_bytes(before)
        assert engine._observe("parked") and engine._observe("staged")
        assert private.exists()
    assert {p.stem for p in (mount / "store").glob("*.tar")} == set(plan["after"])
    assert not list(mount.glob(".clientflow-rotation-retirement-*.json"))


def test_new_registry_runtime_and_backup_contract_remain_closed(monkeypatch):
    from service1 import clientflow_managed_rollout as managed
    from service1.clientflow_managed_release_registry import require_closed_managed_binding, transition_record
    import json
    from scripts.tests.qualification_registry_fixture import closed_1252_catalog_bytes
    from service1.clientflow_backup_contract import profile
    from service1.clientflow_qualification_planning import qualification_pending
    data, plan, _, _ = startup.reviewed_historical_transition()
    old, new = data["old_registry"], data["new_registry"]
    control = data["expected_control"]
    catalog = json.loads(closed_1252_catalog_bytes())
    monkeypatch.setattr(managed, "load_registry", lambda: deepcopy(new))
    policy = managed.current_policy()
    assert policy.enabled is False and policy.revision == 4
    assert policy.source["target_release_id"] == control["stable_release_id"]
    assert policy.target["target_release_id"] == plan["incoming"]
    assert managed.source_versions(policy) == ["1.4.2"]
    assert require_closed_managed_binding(new, catalog, control) == policy.source
    assert not qualification_pending(new)
    assert transition_record(new, source=policy.source["target_release_id"],
        target=new["archived_qualification_ids"][0], revision=4) == transition_record(old,
        source=policy.source["target_release_id"], target=new["archived_qualification_ids"][0], revision=4)
    result, rows = profile(new, catalog, {**control, "migration":"test_revision", "active_deployments":0},
                           include_private_qualification=True)
    assert "qualification_artifact" not in result
    assert set(rows) == {rid+".tar" for rid in plan["after"]}


@pytest.mark.parametrize("cut", [None, "retirement_intent_durable", "staged_alias_retired",
    "parked_release_retired", "retirement_receipt_durable"])
def test_ordinary_generalized_retirement_does_not_require_qualification(tmp_path, cut):
    open_engine, mount, plan, old, new, archive, evidence, qualifier = fixture(tmp_path, ordinary=True)
    assert qualifier is None
    # Existing unrelated private data is not part of ordinary retirement.
    private = mount / "store/.managed-publication"
    private.mkdir(mode=0o700)
    unrelated = private / "unrelated.ready"
    unrelated.write_bytes(b"untouched")
    def interrupted(label):
        if label == cut:
            raise InterruptedError(label)
    with open_engine() as engine:
        if cut is not None:
            with pytest.raises(InterruptedError):
                retire_completed(engine, old, new, verified_archive=archive,
                                 post_rotation=evidence, checkpoint=interrupted)
        result = retire_completed(engine, old, new, verified_archive=archive, post_rotation=evidence)
        assert result == retire_completed(engine, old, new, verified_archive=archive, post_rotation=evidence)
        assert result["local_retired_release_ids"] == [plan["outgoing"]]
        assert not engine._observe("parked") and not engine._observe("staged")
    assert unrelated.read_bytes() == b"untouched"
    assert {p.stem for p in (mount / "store").glob("*.tar")} == set(plan["after"])

@pytest.mark.parametrize("cut", [None, "retirement_intent_durable", "parked_release_retired",
                                 "retirement_receipt_durable"])
def test_retirement_completion_reader_never_infers_success_from_partial_state(tmp_path, cut):
    open_engine, mount, plan, old, new, archive, evidence, _ = fixture(tmp_path, ordinary=True)

    def verify(engine):
        _, control = engine._assert_authority(plan["proposed_registry_fingerprint"])
        return retirement_completed(engine.fds["mount"], plan, old, new,
            reviewed_archive=archive, post_rotation=evidence, control=control,
            artifact_owner=os.geteuid())

    def interrupted(label):
        if label == cut:
            raise InterruptedError(label)

    with open_engine() as engine:
        assert verify(engine) is False
        if cut is not None:
            with pytest.raises(InterruptedError):
                retire_completed(engine, old, new, verified_archive=archive,
                                 post_rotation=evidence, checkpoint=interrupted)
            assert verify(engine) is (cut == "retirement_receipt_durable")
        retire_completed(engine, old, new, verified_archive=archive, post_rotation=evidence)
        assert verify(engine) is True
        parked = mount / ".clientflow-rotation-work" / fingerprint(plan) / "parked"
        unexpected = parked / "unexpected.tar"
        unexpected.write_bytes(b"untouched")
        with pytest.raises(RotationStop, match="remaining copies"):
            verify(engine)
        assert unexpected.read_bytes() == b"untouched"
        unexpected.unlink()
        done = mount / (".clientflow-rotation-retirement-completed-" + fingerprint(plan) + ".json")
        done.write_text("{}")
        with pytest.raises(ValueError, match="differs"):
            verify(engine)




@pytest.mark.parametrize("cut", [None, "retirement_intent_durable", "staged_alias_retired",
                                 "parked_release_retired", "prepared_alias_retired",
                                 "retirement_receipt_durable"])
def test_prepared_retirement_preserves_active_inode_and_resumes(tmp_path, cut):
    open_engine, mount, plan, old, new, archive, evidence, _ = fixture(
        tmp_path, ordinary=True, prepared=True)
    incoming = plan["incoming"]
    active = mount / "store" / (incoming + ".tar")
    ready = mount / "store/.managed-publication" / (incoming + ".ready")
    original = active.stat()
    assert original.st_ino == ready.stat().st_ino and original.st_nlink == 3

    def interrupt(label):
        if label == cut:
            raise InterruptedError(label)

    with open_engine() as engine:
        if cut is not None:
            with pytest.raises(InterruptedError):
                retire_completed(engine, old, new, verified_archive=archive,
                                 post_rotation=evidence, checkpoint=interrupt)
        result = retire_completed(engine, old, new, verified_archive=archive,
                                  post_rotation=evidence)
        assert result["prepared_alias_removed"] is True
        assert result == retire_completed(engine, old, new, verified_archive=archive,
                                          post_rotation=evidence)
        _, control = engine._assert_authority(plan["proposed_registry_fingerprint"])
        assert retirement_completed(engine.fds["mount"], plan, old, new,
            reviewed_archive=archive, post_rotation=evidence, control=control,
            artifact_owner=os.geteuid()) is True
    assert active.stat().st_ino == original.st_ino
    assert active.stat().st_nlink == 1
    assert not ready.exists()
    assert len(list((mount / "store").glob("*.tar"))) == 3


def test_prepared_retirement_rejects_independent_same_byte_copy(tmp_path):
    open_engine, mount, plan, old, new, archive, evidence, _ = fixture(
        tmp_path, ordinary=True, prepared=True)
    incoming = plan["incoming"]
    active = mount / "store" / (incoming + ".tar")
    ready = mount / "store/.managed-publication" / (incoming + ".ready")
    original = active.read_bytes()
    ready.unlink()
    ready.write_bytes(original)
    with open_engine() as engine:
        with pytest.raises(RotationStop, match="alias is not active inode"):
            retire_completed(engine, old, new, verified_archive=archive, post_rotation=evidence)
        assert engine._observe("parked") and engine._observe("staged")
    assert active.read_bytes() == ready.read_bytes() == original
    assert not list(mount.glob(".clientflow-rotation-retirement-*.json"))
