from copy import deepcopy

import pytest

from scripts import clientflow_qualification_runtime_observer as observer
from service1.clientflow_machine_rollback_summary import log_summary


def sample():
    release = {"target_release_id": "clientflow-1.4.6-seq-1256", "source_commit": "a"*40}
    required = observer.MACHINE_REQUIRED + observer.FUNCTIONAL_REQUIRED
    rows = [{"check": name, "state": "NOT_OBSERVED", "evidence": "not exported"} for name in required]
    return {"runtime_commit": "b"*40, "release": release, "checks": rows,
        "blockers": list(required), "all_required_checks_passed": False,
        "human_attestation_created": False, "promotion_authorized": False,
        "deployment_authorized": False, "rotation_authorized": False, "deletion_authorized": False}


def test_summary_preserves_missing_functional_proofs_without_exporting_raw_evidence():
    report = sample()
    result = observer.summarize(report, runtime_commit="b"*40, release=report["release"])
    assert result["checks"] == {row["check"]: "NOT_OBSERVED" for row in report["checks"]}
    assert result["blockers"] == report["blockers"]
    assert "not exported" not in str(result)
    assert not result["all_required_checks_passed"]
    assert not result["promotion_authorized"] and not result["deployment_authorized"]


def test_summary_denies_missing_checks_changed_identity_and_authorizing_reports():
    report = sample()
    for changes in ({"checks": report["checks"][:-1]}, {"promotion_authorized": True},
                    {"runtime_commit": "c"*40}, {"blockers": []}, {"all_required_checks_passed": True}):
        with pytest.raises(ValueError):
            observer.summarize({**report, **changes}, runtime_commit="b"*40, release=report["release"])
    modified = deepcopy(report)
    modified["checks"][0]["state"] = "ASSUMED"
    with pytest.raises(ValueError):
        observer.summarize(modified, runtime_commit="b"*40, release=report["release"])


def test_machine_rollback_candidates_distinguish_server_local_and_forward_edge(monkeypatch):
    from scripts import clientflow_machine_rollback_observation as rollback
    from service1 import clientflow_managed_rollout as managed
    from service1.clientflow_rollback_archive_reference import load_reference
    registry = managed.load_registry()
    policy = managed.current_policy()
    archive = load_reference(registry)
    refs = {row["snapshot"]["target_release_sequence"]:row for row in archive["verified"]}
    def local(seq):
        row = refs[seq]
        return {**row["snapshot"], "manifest_sha256":row["manifest_sha256"]}
    store = {rid:managed.release_record(registry,rid)["snapshot"] for rid in registry["retained_release_ids"]}
    inventory = {"active_release_id":policy.target["target_release_id"],
                 "highest_release_sequence":1256,"records":[local(1252),local(1253),local(1255),local(1256)]}
    monkeypatch.setattr(rollback.pairs, "REVIEWED_SERVER_PAIRS", frozenset())
    monkeypatch.setattr(rollback.pairs, "REVIEWED_LOCAL_PAIRS", frozenset())
    kwargs = dict(inventory=inventory,archive=archive,verified_store=store,
        ubuntu_version="26.04",security={"revision":1,"minimum_safe_release_sequence":1239},
        trust=None,signer=None,released_sources=set(),reinstall_released=False)
    result = rollback.project(registry,policy,**kwargs)
    rows = {r["sequence"]:r for r in result["candidates"]}
    assert sorted(rows) == [1252,1254,1255]
    assert rows[1255]["source"] == "server" and rows[1255]["local_reported"] is True
    assert "forward_edge_missing" not in rows[1255]["blockers"]
    assert rows[1252]["source"] == "local" and "forward_edge_missing" in rows[1252]["blockers"]
    assert "local_payload_requires_verification" in rows[1252]["blockers"]
    assert "forward_edge_missing" in rows[1254]["blockers"]
    assert all("source_protocol_closed" in row["blockers"] and
               "exact_pair_not_reviewed" in row["blockers"] for row in rows.values())
    assert result["rollback_authorized"] is False and result["reinstall_authorized"] is False
    assert "1252:local:" in log_summary(result)
    with pytest.raises(ValueError):
        log_summary({**result,"rollback_authorized":True})
    with pytest.raises(ValueError):
        rollback.project(registry,policy,**{**kwargs,"verified_store":{}})
    inventory["records"][-1]["manifest_sha256"] = "0"*64
    with pytest.raises(ValueError):
        rollback.project(registry,policy,**kwargs)


def test_machine_rollback_waits_for_real_machine_installation(monkeypatch):
    from scripts import clientflow_machine_rollback_observation as rollback
    from service1 import clientflow_managed_rollout as managed
    from datetime import datetime, timezone
    monkeypatch.setattr(rollback.machine,"observe_existing_attempt",lambda *a:None)
    monkeypatch.setattr(rollback,"collect_database",lambda *a,**k:pytest.fail("uninstalled source"))
    report = rollback.observe(None,3,managed.current_policy(),managed.load_registry(),
        verified_store={},now=datetime.now(timezone.utc))
    assert report["state"] == "waiting_installation"
    assert log_summary(report) == "none"


def test_corrective_rollback_observation_waits_for_exact_target(monkeypatch):
    from scripts import clientflow_machine_rollback_observation as rollback
    from scripts import clientflow_closed_correction_startup as correction
    from service1 import clientflow_managed_rollout as managed
    from service1.clientflow_managed_release_registry import transition_record
    from datetime import datetime, timezone
    _, review, _ = correction.reviewed_scope()
    draft = review["registry_draft"]
    source, target = transition_record(draft, source=review["engineering_source"]["target_release_id"],
        target=review["incoming"]["target_release_id"], revision=7)
    policy = managed.ReleasePolicy(source["snapshot"], target["snapshot"], target["release"], 7, False)
    calls = []
    def observe(session, *, target_id):
        calls.append(target_id)
        return None
    monkeypatch.setattr(rollback.machine, "observe_existing_attempt", observe)
    monkeypatch.setattr(rollback, "collect_database", lambda *a, **k: pytest.fail("uninstalled source"))
    report = rollback.observe(None, 3, policy, draft, verified_store={}, now=datetime.now(timezone.utc))
    assert calls == [review["incoming"]["target_release_id"]]
    assert report["state"] == "waiting_installation"
