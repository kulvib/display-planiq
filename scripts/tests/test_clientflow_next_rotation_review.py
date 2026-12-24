"""Real source-pinned 1256 evidence; no synthetic activation or human attestation."""
from copy import deepcopy

import pytest

from scripts import clientflow_next_rotation_review as observer
from scripts import clientflow_rotation_startup as startup
from scripts import verify_clientflow_managed_archive as archive


def test_actual_draft_and_next_archive_reference_are_closed_and_complete(monkeypatch, tmp_path):
    draft, reference = archive.load_next_rotation_draft()
    _, plan, _, installed = startup.reviewed_generalized_transition(draft)
    assert installed == {3: "clientflow-1.4.5-seq-1255"}
    assert plan["blockers"] == []
    assert plan["control_revision"] == 6
    assert plan["incoming"] == archive.NEXT_CANDIDATE_ID
    assert plan["outgoing"] == archive.STABLE
    assert len(plan["before"]) == len(plan["after"]) == 3
    assert draft["activation_enabled"] is False and "activation_backup_review" not in draft
    assert plan["rotation_safety_mode"] == "artifact_transaction_v1"
    assert "independent_restore_verified" not in plan["execution_gates_outstanding"]
    pinned, pinned_plan, _, _ = startup.reviewed_next_transition()
    assert pinned == {**draft, "activation_enabled": True}
    assert pinned_plan == plan
    assert startup.fingerprint(startup.load_registry()) == plan["proposed_registry_fingerprint"]
    assert not any(plan[k] for k in ("rotation_authorized", "deletion_authorized", "deployment_authorized"))
    assert len(reference["verified"]) == len(draft["new_registry"]["releases"])
    monkeypatch.setattr(startup, "NEXT_REVIEW", tmp_path / "absent.json")
    monkeypatch.setattr(startup, "NEXT_REVIEW_SHA256", None)
    with pytest.raises(RuntimeError, match="exact pinned successor"):
        startup.reviewed_generalized_transition({**draft, "activation_enabled": True})


def test_fresh_independent_archive_comparison_rejects_mismatched_manifest():
    draft, reference = archive.load_next_rotation_draft()
    ids = {row["snapshot"]["target_release_id"] for row in draft["archive_evidence"]["verified"]}
    result = {"repository": archive.REPOSITORY, "independent_github_bytes_observed": True,
        "rotation_authorized": False, "proposed_registry": draft["new_registry"],
        "verified": [deepcopy(row) for row in reference["verified"] if row["snapshot"]["target_release_id"] in ids]}
    assert archive.verify_next_rotation_draft_archive(result) == {"draft_verified": True,
        "archive_reference_verified": True, "activation_authorized": False}
    result["verified"][-1]["manifest_sha256"] = "0"*64
    with pytest.raises(archive.ArchiveDenied, match="Fresh next rotation archive bytes differ"):
        archive.verify_next_rotation_draft_archive(result)


def observed_inputs(draft):
    stable = draft["expected_control"]["stable_release_id"]
    installed = {int(cid): rid for cid, rid in draft["expected_installations"].items()}
    database = {"database_snapshot_complete": True, "blockers": [],
        "stable_release_id": stable, "control_revision": 6, "required_artifacts": [stable],
        "retained_contract": draft["old_registry"]["retained_release_ids"],
        "clients": {cid: {"release_id": rid, "online": True, "evidence": "durable_installation"}
                    for cid, rid in installed.items()}}
    promotion = {"mode": "bound", "database_dependencies_verified": True,
        "verified_artifact_store": True, "control": draft["expected_control"],
        "physical_acceptance_id": draft["production_preflight"]["acceptance_id"],
        "machine_recovery": draft["production_preflight"]["machine_recovery"]}
    return {"database": database, "promotion": promotion,
        "survey": {"installed": installed, "installed_high_water": {3: 1255}},
        "security": draft["security_policy"], "available_bytes": 1084977152,
        "deployed_source": "a"*40}


def test_automatic_live_observation_is_non_authorizing_and_refuses_changed_dependencies():
    draft, _ = archive.load_next_rotation_draft()
    values = observed_inputs(draft)
    report = observer.compile_observation(draft, **values)
    assert report["authenticated_inventory_verified"] is True
    assert report["required_staging_bytes"] == 291395584
    assert not any(report[k] for k in ("activation_authorized", "deployment_authorized",
        "fresh_archive_revalidated", "database_mutated", "artifact_store_mutated"))
    assert report["rotation_safety_mode"] == "artifact_transaction_v1"
    for field, update in (("database", {"blockers": ["busy"]}),
                          ("promotion", {"physical_acceptance_id": "wrong"}),
                          ("survey", {"installed_high_water": {3: 1256}}),
                          ("security", {"revision": 2})):
        modified = deepcopy(values)
        modified[field].update(update)
        with pytest.raises(RuntimeError):
            observer.compile_observation(draft, **modified)
    with pytest.raises(RuntimeError, match="Insufficient staging"):
        observer.compile_observation(draft, **{**values, "available_bytes": 0})


def test_new_rotation_and_retirement_use_artifact_contract_not_backup(monkeypatch, tmp_path):
    import hashlib
    import json
    from service1.clientflow_rotation_retirement import expected_post_rotation
    draft, _ = archive.load_next_rotation_draft()
    data = {**draft, "activation_enabled": True}
    path = tmp_path / "next.json"
    path.write_text(json.dumps(data))
    monkeypatch.setattr(startup, "NEXT_REVIEW", path)
    monkeypatch.setattr(startup, "NEXT_REVIEW_SHA256", hashlib.sha256(path.read_bytes()).hexdigest())
    _, plan, _, _ = startup.reviewed_next_transition()
    assert startup.require_rotation_safety(data, plan) == {"rotation_safety_mode":"artifact_transaction_v1"}
    post = expected_post_rotation(plan)
    assert post["completed_rotation_receipt_required"] and post["fresh_archive_bytes_required"]
    assert "backup_restore_verified" not in post and "operator_retirement_approved" not in post
    review = {"schema_version":2, "execution_enabled":True,
        "rotation_plan_sha256":startup.fingerprint(plan), "deployed_source":"a"*40,
        "survey_id":"11111111-1111-4111-8111-111111111111", "post_rotation":post}
    assert startup.validate_retirement_review(review, data, plan) == review
    with pytest.raises(RuntimeError, match="Retirement review binding differs"):
        startup.validate_retirement_review({**review, "backup_review":{}}, data, plan)
    with pytest.raises(RuntimeError, match="Separate post-rotation review"):
        startup.validate_retirement_review({**review, "post_rotation":{**post,"fresh_archive_bytes_required":False}}, data, plan)
    with pytest.raises(RuntimeError, match="Invalid generalized startup review"):
        startup.reviewed_generalized_transition({**data, "activation_backup_review":None})
    with pytest.raises(RuntimeError, match="Unknown release artifact safety"):
        startup.reviewed_generalized_transition({**data, "rotation_safety_mode":"unknown"})
    old, old_plan, _, _ = startup.reviewed_transition()
    assert "rotation_safety_mode" not in old_plan
    assert startup.require_rotation_safety(old, old_plan) == old["activation_backup_review"]


def test_actual_pinned_old_image_is_ordinary_or_restore_only(monkeypatch, tmp_path):
    data, plan, _, _ = startup.runtime_reviewed_transition()
    old = plan["current_registry_fingerprint"]
    new = plan["proposed_registry_fingerprint"]
    assert startup.fingerprint(startup.load_registry()) == new
    assert data["rotation_safety_mode"] == "artifact_transaction_v1"
    monkeypatch.setattr(startup, "verify_inherited_mount", lambda *a, **k: None)
    monkeypatch.setattr(startup, "verify_retirement_journals", lambda *a: None)
    previous, prior, _, _ = startup.reviewed_transition()
    calls = []
    state = {"pending":False, "completed":False}
    monkeypatch.setattr(startup, "completion_present",
        lambda fd, p: True if p == prior else state["completed"])
    monkeypatch.setattr(startup, "present", lambda fd: state["pending"])
    monkeypatch.setattr(startup, "verify_completion_receipt", lambda *a: calls.append("receipt"))
    monkeypatch.setattr(startup, "verify_completed_store", lambda *a, **k: calls.append("store"))
    monkeypatch.setattr(startup, "read_exact", lambda *a: calls.append("intent"))
    assert startup.startup_mode(tmp_path, 9, data, plan, old, artifact_owner=0) == "ordinary"
    assert calls == ["receipt","store"]
    with pytest.raises(RuntimeError, match="restore-only"):
        startup.require_next_worker_scope(data, plan, old, restoring=False)
    state["pending"] = True
    assert startup.startup_mode(tmp_path, 9, data, plan, old, artifact_owner=0) == "rotation"
    assert calls[-1] == "intent"
    startup.require_next_worker_scope(data, plan, old, restoring=True)
    with pytest.raises(RuntimeError, match="Pending or completed"):
        startup.startup_mode(tmp_path, 9, {**data,"activation_enabled":False}, plan, old, artifact_owner=0)
    # A different valid-looking proof cannot use the existing pin.
    changed = deepcopy(data)
    changed["production_preflight"]["deployed_source"] = "0"*40
    with pytest.raises(RuntimeError, match="differs from exact pinned successor"):
        startup.reviewed_generalized_transition(changed)
    # A source change that selects the new registry must still run the real
    # rotation executor; old image cannot grant forward authority.
    state["pending"] = False
    assert startup.startup_mode(tmp_path, 9, data, plan, new, artifact_owner=0) == "rotation"


def test_runtime_observer_emits_only_stage_not_sensitive_failure(monkeypatch, capsys):
    import sys
    monkeypatch.setattr(sys, "argv", ["observer", "--observe-runtime"])
    def fail():
        try:
            raise RuntimeError("private diagnostic detail")
        except RuntimeError as exc:
            raise observer.RotationObservationPending("authenticated_inventory") from exc
    monkeypatch.setattr(observer, "observe_runtime", fail)
    assert observer.main() == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "NEXT_ROTATION_OBSERVATION=WAIT:authenticated_inventory\n"


def test_automatic_postrotation_checks_actual_store_and_fresh_inventory_without_qualification():
    draft, _ = archive.load_next_rotation_draft()
    values = observed_inputs(draft)
    database = deepcopy(values["database"])
    database["retained_contract"] = draft["new_registry"]["retained_release_ids"]
    _, plan, _, _ = startup.reviewed_generalized_transition(draft)
    args = {"database": database, "control": draft["expected_control"],
            "recovery": draft["production_preflight"]["machine_recovery"],
            "survey": values["survey"], "security": values["security"],
            "verified_store": {rid: plan["rotation_snapshots"][rid] for rid in plan["after"]},
            "deployed_source": "a"*40}
    result = observer.compile_post_rotation_observation(draft, **args)
    assert result["mode"] == "automatic_read_only_post_rotation_observation"
    assert result["registry_sha256"] == plan["proposed_registry_fingerprint"]
    assert result["active_store_verified"] and result["authenticated_inventory_verified"]
    assert not result["successor_qualified"] and not result["deployment_authorized"]
    for field, update in (
        ("database", {"retained_contract": plan["before"]}),
        ("control", {"revision": 7}),
        ("survey", {"installed_high_water": {3: 1256}}),
        ("recovery", {"deployment_id": "wrong"}),
        ("verified_store", {plan["outgoing"]: plan["rotation_snapshots"][plan["outgoing"]]}),
    ):
        changed = deepcopy(args)
        changed[field].update(update)
        with pytest.raises(RuntimeError):
            observer.compile_post_rotation_observation(draft, **changed)


def test_automatic_retirement_is_exact_machine_scope_without_survey_id(monkeypatch, tmp_path):
    data, plan, _, _ = startup.runtime_reviewed_transition()
    review = startup.automatic_retirement_review(data, plan)
    assert review["schema_version"] == 3
    assert review["execution_enabled"] is True
    assert "survey_id" not in review and "backup_review" not in review
    assert startup.validate_retirement_review(review, data, plan) == review
    for changes in ({"survey_id": "untrusted"}, {"execution_enabled": False},
                    {"rotation_plan_sha256": "0"*64}, {"deployed_source": "0"*40}):
        with pytest.raises(RuntimeError, match="Automatic retirement scope"):
            startup.validate_retirement_review({**review, **changes}, data, plan)
    assert startup.automatic_retirement_review(data, {**plan, "control_revision": 7}) is None
    monkeypatch.setattr(startup, "present", lambda fd: False)
    monkeypatch.setattr(startup, "completion_present", lambda fd, p: True)
    assert startup.startup_retirement_review(9, data, plan) == review
    monkeypatch.setattr(startup, "verify_inherited_mount", lambda *a, **k: None)
    monkeypatch.setattr(startup, "verify_retirement_journals", lambda *a: None)
    monkeypatch.setattr(startup, "verify_next_predecessor", lambda *a: None)
    monkeypatch.setattr(startup, "verify_completed_store", lambda *a, **k: None)
    monkeypatch.setattr(startup, "verify_retirement_completion", lambda *a, **k: False)
    new = plan["proposed_registry_fingerprint"]
    assert startup.startup_mode(tmp_path, 9, data, plan, new, artifact_owner=0, retirement=review) == "ordinary"
    # The same immutable retirement records are recognized by the preceding
    # non-deleting image if a later deployment is interrupted.
    monkeypatch.setattr(startup, "AUTO_RETIREMENT_EXECUTION_ENABLED", False)
    paused_review = startup.automatic_retirement_review(data, plan)
    assert paused_review["execution_enabled"] is False
    assert paused_review["post_rotation"] == review["post_rotation"]
    assert startup.startup_mode(tmp_path, 9, data, plan, new, artifact_owner=0,
                                retirement=paused_review) == "ordinary"
    monkeypatch.setattr(startup, "AUTO_RETIREMENT_EXECUTION_ENABLED", True)
    enabled_review = startup.automatic_retirement_review(data, plan)
    assert enabled_review == review
    assert startup.startup_mode(tmp_path, 9, data, plan, new, artifact_owner=0,
                                retirement=enabled_review) == "ordinary"
    with pytest.raises(RuntimeError, match="completed retirement"):
        startup.startup_mode(tmp_path, 9, data, plan, startup.enabled_successor_fingerprint(data),
                             artifact_owner=0, retirement=enabled_review)
    monkeypatch.setattr(startup, "completion_present", lambda fd, p: False)
    assert startup.startup_retirement_review(9, data, plan) is None


@pytest.mark.parametrize("failure", [None, "archive", "authority", "removal"])
def test_enabled_startup_retirement_rechecks_authority_and_fails_closed(monkeypatch, capsys, failure):
    """Exercise the actual startup dispatch. Filesystem interruption tests live
    in test_clientflow_rotation_retirement; no real release/client is mutated."""
    from contextlib import contextmanager
    from types import SimpleNamespace
    from pathlib import Path

    data, plan, archive_map, _ = startup.runtime_reviewed_transition()
    review = startup.automatic_retirement_review(data, plan)
    assert review["execution_enabled"] is True
    events = []
    completed = False
    monkeypatch.setattr(startup, "ROOT", Path("/opt/display"))
    monkeypatch.setattr(startup.os, "geteuid", lambda: 0)
    monkeypatch.setenv("DATABASE_URL", startup.DB_URL)
    monkeypatch.setenv("CLIENTFLOW_QUALIFICATION_ENABLED", "0")
    monkeypatch.setattr(startup, "require_startup_parent", lambda fd: events.append(("parent", fd)))
    monkeypatch.setattr(startup, "runtime_reviewed_transition", lambda: (data, plan, archive_map, {}))
    monkeypatch.setattr(startup, "startup_retirement_review", lambda fd, d, p: review)
    monkeypatch.setattr(startup, "MOUNT", SimpleNamespace(stat=lambda: SimpleNamespace(st_dev=-1)))
    monkeypatch.setattr(startup.pwd, "getpwnam", lambda name: SimpleNamespace(pw_uid=1000))
    monkeypatch.setattr(startup, "startup_mode", lambda *a, **k: "ordinary")
    monkeypatch.setattr(startup, "verify_retirement_completion", lambda *a, **k: completed)
    monkeypatch.setattr(startup, "verify_completed_store", lambda *a, **k: events.append("verified_store"))

    def verify_archive(d, stage):
        events.append("archive")
        if failure == "archive":
            raise OSError("test archive failure")
        return archive_map

    class Rotation:
        def _assert_authority(self, binding):
            assert binding == plan["proposed_registry_fingerprint"]
            events.append("authority")
            if failure == "authority":
                raise RuntimeError("test authority denial")

    @contextmanager
    def rotation(mount, actual_plan, *, authority_scope, artifact_owner, inherited_mount_fd):
        assert actual_plan == plan and inherited_mount_fd == 9 and artifact_owner == 1000
        assert callable(authority_scope)
        yield Rotation()

    def retire(engine, old, new, *, verified_archive, post_rotation):
        nonlocal completed
        events.append("retire")
        assert verified_archive == archive_map and post_rotation == review["post_rotation"]
        if failure == "removal":
            raise OSError("test interrupted retirement")
        completed = True
        return {"github_archive_mutated": False, "database_mutated": False,
                "deployment_authorized": False}

    monkeypatch.setattr(startup, "verify_fresh_archives", verify_archive)
    monkeypatch.setattr(startup, "PersistentRotation", rotation)
    monkeypatch.setattr(startup, "retire_completed", retire)

    if failure == "removal":
        with pytest.raises(OSError, match="interrupted retirement"):
            startup.retire_if_ready(9)
        assert events == [("parent", 9), "archive", "authority", "retire"]
        assert not completed and "COMPLETE" not in capsys.readouterr().out
    else:
        startup.retire_if_ready(9)
        output = capsys.readouterr()
        if failure:
            assert not completed and "retire" not in events
            assert "DEFERRED_FRESH_EVIDENCE phase=" + (
                "archive" if failure == "archive" else "locked_authority") in output.err
            assert "COMPLETE" not in output.out
        else:
            assert completed and events == [("parent", 9), "archive", "authority", "retire", "verified_store"]
            assert "DISPLAY_NEXT_RETIREMENT=COMPLETE" in output.out
            events.clear()
            startup.retire_if_ready(9)
            assert events == [("parent", 9)]  # durable receipt: no network or new mutation

def test_exact_corrective_runtime_marks_only_historical_observer_superseded():
    from scripts import clientflow_closed_correction_startup as correction
    old, review, _ = correction.reviewed_scope()
    registry = review["registry_draft"]
    assert observer.superseded_observation(old, runtime_commit="a"*40, proof=correction.NEW) is None
    report = observer.superseded_observation(registry, runtime_commit="a"*40, proof=correction.NEW)
    assert report == {"mode": "historical_next_rotation_superseded", "runtime_commit": "a"*40,
        "registry_sha256": correction.NEW, "superseded_release_id": "clientflow-1.4.6-seq-1256",
        "current_release_id": "clientflow-1.4.7-seq-1257",
        "activation_authorized": False, "deployment_authorized": False}
    for proof in (None, correction.OLD):
        with pytest.raises(RuntimeError):
            observer.superseded_observation(registry, runtime_commit="a"*40, proof=proof)
    with pytest.raises(RuntimeError):
        observer.superseded_observation(registry, runtime_commit="main", proof=correction.NEW)


def test_fleet_supersession_requires_exact_completed_chain_and_runtime(monkeypatch):
    from service1.clientflow_fleet_review_chain import reviewed_chain
    from service1.clientflow_fleet_machine_scope import PROOF_ENV
    from scripts import clientflow_closed_correction_startup as correction
    from service1.clientflow_rotation_planning import fingerprint

    chain = reviewed_chain()
    registry = chain[-1]["review"]["registry_draft"]
    pin = fingerprint(registry)
    commit = "b" * 40
    monkeypatch.delenv(correction.PROOF_ENV, raising=False)
    monkeypatch.delenv(PROOF_ENV, raising=False)
    with pytest.raises(RuntimeError):
        observer.runtime_supersession(registry, commit)
    # A previous receipt is not a completion proof for this registry.
    monkeypatch.setenv(PROOF_ENV, fingerprint(chain[-1]["predecessor"]))
    with pytest.raises(RuntimeError):
        observer.runtime_supersession(registry, commit)
    monkeypatch.setenv(PROOF_ENV, pin)
    result = observer.runtime_supersession(registry, commit)
    assert result == {"mode": "historical_next_rotation_superseded", "runtime_commit": commit,
        "registry_sha256": pin, "superseded_release_id": "clientflow-1.4.6-seq-1256",
        "current_release_id": registry["active"]["target_release_id"],
        "activation_authorized": False, "deployment_authorized": False}
    with pytest.raises(RuntimeError):
        observer.runtime_supersession(registry, "main")
    monkeypatch.setenv(correction.PROOF_ENV, correction.NEW)
    with pytest.raises(RuntimeError):
        observer.runtime_supersession(registry, commit)
    monkeypatch.delenv(correction.PROOF_ENV)
    altered = deepcopy(registry)
    altered["active"]["enabled"] = True
    monkeypatch.setenv(PROOF_ENV, fingerprint(altered))
    with pytest.raises((ValueError, RuntimeError)):
        observer.runtime_supersession(altered, commit)
    monkeypatch.delenv(PROOF_ENV)
    draft, _ = archive.load_next_rotation_draft()
    for current in (draft["old_registry"], draft["new_registry"]):
        assert observer.runtime_supersession(current, commit) is None
