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


def fleet_report(count):
    names = observer.MACHINE_REQUIRED + observer.FUNCTIONAL_REQUIRED
    return {"observed_client_count": count,
            "checks": {name: {"pass": count, "fail": 0, "not_observed": 0} for name in names},
            "blockers": [], "all_required_checks_passed": bool(count),
            "promotion_authorized": False, "deployment_authorized": False}


@pytest.mark.parametrize("count", [1, 25, 100, 200])
def test_aggregate_distinguishes_fleet_gates_from_client_check_totals(count):
    report = fleet_report(count)
    names = list(report["checks"])
    report["checks"][names[0]] = {"pass": count - 1, "fail": 1, "not_observed": 0}
    report["checks"][names[1]] = {"pass": count - 1, "fail": 0, "not_observed": 1}
    report["blockers"] = sorted(names[:2])
    report["all_required_checks_passed"] = False
    result = observer.aggregate_counts(report)
    assert result == {"observed_clients": count, "required_gates": len(names),
        "gate_counts": {"pass": len(names)-2, "fail": 1, "not_observed": 1},
        "client_check_counts": {"pass": count*len(names)-2, "fail": 1, "not_observed": 1}}


def test_empty_fleet_has_no_passed_gates():
    result = observer.aggregate_counts(fleet_report(0))
    assert result["gate_counts"] == {"pass": 0, "fail": 0,
                                    "not_observed": result["required_gates"]}
    assert result["client_check_counts"] == {"pass": 0, "fail": 0, "not_observed": 0}


def test_mixed_or_malformed_counts_never_report_success():
    base = fleet_report(100)
    first = next(iter(base["checks"]))
    mixed = deepcopy(base)
    mixed["checks"][first] = {"pass": 98, "fail": 1, "not_observed": 1}
    mixed["blockers"] = [first]
    mixed["all_required_checks_passed"] = False
    result = observer.aggregate_counts(mixed)
    assert result["gate_counts"]["fail"] == 1
    assert result["gate_counts"]["not_observed"] == 0
    for changes in ({"observed_client_count": True}, {"observed_client_count": 201},
                    {"all_required_checks_passed": False}, {"blockers": [first]},
                    {"promotion_authorized": True}, {"deployment_authorized": True}):
        with pytest.raises(ValueError):
            observer.aggregate_counts({**base, **changes})
    for row in ({"pass": 99, "fail": 0, "not_observed": 0},
                {"pass": 100, "fail": False, "not_observed": 0},
                {"pass": 101, "fail": -1, "not_observed": 0}):
        changed = deepcopy(base)
        changed["checks"][first] = row
        with pytest.raises(ValueError):
            observer.aggregate_counts(changed)


def test_release_recovery_scope_preserves_individual_observations_for_100_clients():
    report = fleet_report(100)
    report["checks"]["authenticated_recovery"] = {"pass": 1, "fail": 99, "not_observed": 0}
    report["release_recovery"] = {"verified": 1, "absent": 99, "unavailable": 0, "not_observed": 0}
    result = observer.aggregate_counts(report)
    assert result["gate_counts"] == {"pass": 33, "fail": 0, "not_observed": 0}
    assert result["client_check_counts"] == {"pass": 3201, "fail": 99, "not_observed": 0}
    assert report["promotion_authorized"] is False
    # Without the explicit release scope, the legacy stricter gate remains.
    legacy = {key: value for key, value in report.items() if key != "release_recovery"}
    with pytest.raises(ValueError):
        observer.aggregate_counts(legacy)
    # A missing verifier is different from a completed observation with no exercise.
    report["release_recovery"].update(absent=98, unavailable=1)
    report["blockers"] = ["authenticated_recovery"]
    report["all_required_checks_passed"] = False
    assert observer.aggregate_counts(report)["gate_counts"]["fail"] == 1
    report["release_recovery"].update(verified=2, absent=97)
    with pytest.raises(ValueError):
        observer.aggregate_counts(report)


def test_release_recovery_no_proof_or_empty_fleet_never_passes():
    report = fleet_report(1)
    report["checks"]["authenticated_recovery"] = {"pass": 0, "fail": 1, "not_observed": 0}
    report["release_recovery"] = {"verified": 0, "absent": 1, "unavailable": 0, "not_observed": 0}
    report["blockers"] = ["authenticated_recovery"]
    report["all_required_checks_passed"] = False
    assert observer.aggregate_counts(report)["gate_counts"]["fail"] == 1
    empty = fleet_report(0)
    empty["release_recovery"] = dict.fromkeys(observer.RECOVERY_SCOPE_FIELDS, 0)
    assert observer.aggregate_counts(empty)["gate_counts"]["pass"] == 0


@pytest.mark.parametrize("kind", ["incoming_failed_update", "outgoing_qualification_restore"])
def test_summary_recovery_requires_exact_release_client_and_verified_inventory(kind):
    report = sample()
    report["client_id"] = 3
    report["policy_revision"] = 9
    release = report["release"]
    release["bundle_sha256"] = "c" * 64
    row = next(r for r in report["checks"] if r["check"] == "authenticated_recovery")
    row["state"] = "PASS"
    report["blockers"].remove("authenticated_recovery")
    proof = {"kind": kind, "deployment_id": "exact-verified-order", "client_id": 3,
             "failed_release_id": "other", "failed_bundle_sha256": "d" * 64,
             "restored_release_id": "other", "restored_bundle_sha256": "e" * 64,
             "policy_revision": 9 if kind == "incoming_failed_update" else 10}
    side = "failed" if kind == "incoming_failed_update" else "restored"
    proof[side + "_release_id"] = release["target_release_id"]
    proof[side + "_bundle_sha256"] = release["bundle_sha256"]
    row["proofs"] = [proof]
    row["recovery_inventory"] = {"candidate_count": 1, "rejected_by_stage": {}}
    result = observer.summarize(report, runtime_commit="b"*40, release=release)
    assert result["recovery_observation"] == "verified"
    assert "exact-verified-order" not in str(result)
    for key, value in (("client_id", 99), (side + "_bundle_sha256", "a" * 64),
                       ("policy_revision", 88), (side + "_release_id", "wrong")):
        wrong = deepcopy(report)
        next(r for r in wrong["checks"] if r["check"] == "authenticated_recovery")["proofs"][0][key] = value
        with pytest.raises(ValueError):
            observer.summarize(wrong, runtime_commit="b"*40, release=release)
    row["recovery_inventory"]["candidate_count"] = 2
    with pytest.raises(ValueError):
        observer.summarize(report, runtime_commit="b"*40, release=release)


def test_summary_distinguishes_absent_recovery_from_unavailable_verifier():
    report = sample()
    row = next(r for r in report["checks"] if r["check"] == "authenticated_recovery")
    row["state"] = "FAIL"
    assert observer.summarize(report, runtime_commit="b"*40,
                              release=report["release"])["recovery_observation"] == "unavailable"
    row["recovery_inventory"] = {"candidate_count": 0, "rejected_by_stage": {}}
    assert observer.summarize(report, runtime_commit="b"*40,
                              release=report["release"])["recovery_observation"] == "absent"


def test_release_exercise_scope_distinguishes_one_qualification_from_fleet_distribution():
    report = fleet_report(1)
    report["qualification_scope"] = {"mode": "reviewed_release_exercise", "approved_fleet_count": 100}
    assert observer.aggregate_counts(report)["observed_clients"] == 1
    assert not report["promotion_authorized"]
    for scope in ({"mode": "all", "approved_fleet_count": 100},
                  {"mode": "reviewed_release_exercise", "approved_fleet_count": 0},
                  {"mode": "reviewed_release_exercise", "approved_fleet_count": True}):
        with pytest.raises(ValueError):
            observer.aggregate_counts({**report, "qualification_scope": scope})
    larger = fleet_report(100)
    larger["qualification_scope"] = report["qualification_scope"]
    with pytest.raises(ValueError):
        observer.aggregate_counts(larger)
    empty = fleet_report(0)
    empty["qualification_scope"] = report["qualification_scope"]
    assert observer.aggregate_counts(empty)["gate_counts"]["pass"] == 0


def test_kiosk_diagnostics_are_validated_without_raw_payloads():
    report = sample()
    row = next(r for r in report["checks"] if r["check"] == "live_kiosk_runtime_and_fullscreen")
    row["state"] = "FAIL"
    row["diagnostic"] = "fullscreen_unknown"
    result = observer.summarize(report, runtime_commit="b"*40, release=report["release"])
    assert result["kiosk_diagnostic"] == "fullscreen_unknown"
    row["diagnostic"] = "https://private.example/"
    with pytest.raises(ValueError):
        observer.summarize(report, runtime_commit="b"*40, release=report["release"])
    fleet = fleet_report(100)
    name = "live_kiosk_runtime_and_fullscreen"
    fleet["checks"][name] = {"pass":97,"fail":3,"not_observed":0}
    fleet["blockers"] = [name]
    fleet["all_required_checks_passed"] = False
    fleet["kiosk_diagnostics"] = {"fullscreen_unknown":2,"fullscreen_windowed":1}
    assert observer.aggregate_counts(fleet)["gate_counts"]["fail"] == 1
    for bad in ({"fullscreen_unknown":4},{"private":1},{"fullscreen_windowed":True}):
        with pytest.raises(ValueError):
            observer.aggregate_counts({**fleet,"kiosk_diagnostics":bad})



def test_planned_sleep_diagnostic_is_counted_only_as_pending():
    report=sample()
    row=next(r for r in report["checks"] if r["check"]=="live_kiosk_runtime_and_fullscreen")
    row["diagnostic"]="planned_display_sleep"
    assert observer.summarize(report,runtime_commit="b"*40,
        release=report["release"])["kiosk_diagnostic"]=="planned_display_sleep"
    row["state"]="FAIL"
    with pytest.raises(ValueError):
        observer.summarize(report,runtime_commit="b"*40,release=report["release"])
    fleet=fleet_report(100)
    name="live_kiosk_runtime_and_fullscreen"
    fleet["checks"][name]={"pass":97,"fail":1,"not_observed":2}
    fleet["blockers"]=[name]
    fleet["all_required_checks_passed"]=False
    fleet["kiosk_diagnostics"]={"planned_display_sleep":2,"fullscreen_unknown":1}
    counts=observer.aggregate_counts(fleet)
    assert counts["gate_counts"]["fail"]==1
    for bad in ({"planned_display_sleep":3},{"fullscreen_unknown":2}):
        with pytest.raises(ValueError):
            observer.aggregate_counts({**fleet,"kiosk_diagnostics":bad})
    fleet["checks"][name]={"pass":98,"fail":0,"not_observed":2}
    fleet["kiosk_diagnostics"]={"planned_display_sleep":2}
    counts=observer.aggregate_counts(fleet)
    assert counts["gate_counts"]["not_observed"]==1
    assert counts["gate_counts"]["fail"]==0



def test_calendar_is_the_33rd_mandatory_gate_not_an_optional_legacy_field():
    report = fleet_report(1)
    assert len(report["checks"]) == 33
    assert observer.aggregate_counts(report)["gate_counts"]["pass"] == 33
    report["checks"].pop("calendar_scheduled_sleep_wake_reboot")
    with pytest.raises(ValueError):
        observer.aggregate_counts(report)



@pytest.mark.parametrize("count", [1, 25, 100, 200])
def test_calendar_diagnostics_respect_fleet_count_and_required_gate(count):
    report = fleet_report(count)
    name = "calendar_scheduled_sleep_wake_reboot"
    report["checks"][name] = {"pass": 0, "fail": 0, "not_observed": count}
    report["blockers"] = [name]
    report["all_required_checks_passed"] = False
    report["calendar_diagnostics"] = {"calendar_prior_installation_or_credential": count}
    counts = observer.aggregate_counts(report)
    assert counts["gate_counts"] == {"pass": 32, "fail": 0, "not_observed": 1}
    for bad in ({"calendar_prior_installation_or_credential": count+1},
                {"calendar_evidence_invalid": 1}, {"private": 1},
                {"calendar_cycle_missing": True},
                {"calendar_cycle_missing": count, "calendar_boot_grace": 1}):
        with pytest.raises(ValueError):
            observer.aggregate_counts({**report, "calendar_diagnostics": bad})


def test_calendar_diagnostics_are_allowlisted_and_never_grant_pass():
    report = sample()
    row = next(r for r in report["checks"] if r["check"] == "calendar_scheduled_sleep_wake_reboot")
    row["diagnostic"] = "calendar_prior_installation_or_credential"
    result = observer.summarize(report, runtime_commit="b"*40, release=report["release"])
    assert result["calendar_diagnostic"] == row["diagnostic"]
    assert result["checks"][row["check"]] == "NOT_OBSERVED"
    assert not result["promotion_authorized"]
    for bad in ("private", "calendar_evidence_invalid", ["calendar_cycle_missing"]):
        row["diagnostic"] = bad
        with pytest.raises(ValueError):
            observer.summarize(report, runtime_commit="b"*40, release=report["release"])
