from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import json

import pytest

from scripts import clientflow_automated_qualification as qualification


@pytest.fixture
def observed(monkeypatch):
    policy = replace(qualification.managed.current_policy(), enabled=False)
    snapshot = dict(policy.target)
    registry = {"retained_release_ids": [policy.source["target_release_id"], snapshot["target_release_id"]]}
    database = {"database_snapshot_complete": True, "blockers": [],
                "clients": {3: {"release_id": snapshot["target_release_id"],
                                "online": True, "evidence": "durable_installation"}}}
    monkeypatch.setattr(qualification.managed, "current_policy", lambda: policy)
    monkeypatch.setattr(qualification.managed, "load_registry", lambda: registry)
    monkeypatch.setattr(qualification, "collect_database", lambda *a, **k: database)
    for name in ("require_control_binding", "require_transition_security",
                 "require_quiescent_release_authority", "require_managed_interlocks",
                 "require_physical_target"):
        monkeypatch.setattr(qualification.managed, name, lambda *a, **k: None)
    monkeypatch.setattr(qualification, "load_reference", lambda _: {
        "workflow_run_id": 8, "verified": [{"snapshot": snapshot, "approval_run_id": 7,
            "manifest_sha256": "a" * 64, "source_tree_sha256": "b" * 64}]})
    monkeypatch.setattr(qualification, "observe_recovery_inventory", lambda *a: {
        "candidate_count": 1, "rejected_by_stage": {},
        "proofs": [{"kind": "incoming_failed_update", "deployment_id": "test-only"}]})
    monkeypatch.setattr(qualification, "observe_cycles", lambda *a: [])
    monkeypatch.setattr(qualification.release_admin, "reader", lambda session: None)
    monkeypatch.setattr(qualification, "observe_live_runtime", lambda *a: [
        {"check": name, "state": "PASS", "source": "synthetic_test_only"}
        for name in qualification.LIVE_REQUIRED])
    from service1 import clientflow_native_rdp_qualification as native
    monkeypatch.setattr(native,"observe_functional",lambda *a,**k:None)
    from service1 import clientflow_machine_browser_read_receipt as machine_browser
    monkeypatch.setattr(machine_browser,"observe",lambda *a,**k:None)
    from service1 import clientflow_local_control_room_transport as local_control
    monkeypatch.setattr(local_control,"observe",lambda *a,**k:None)
    return policy, database


def run(**kwargs):
    return qualification.observe_machine_qualification(None, 3,
        expected_runtime_commit="c" * 40, store_verified=kwargs.get("store", True),
        now=datetime(2026, 12, 3, tzinfo=timezone.utc))


def test_machine_observation_keeps_functional_and_human_evidence_distinct(observed):
    report = run()
    assert report["technical_checks_passed"] is True
    assert report["blockers"] == list(qualification.FUNCTIONAL_REQUIRED)
    assert report["all_required_checks_passed"] is False
    assert all(report[key] is False for key in ("human_attestation_created",
        "promotion_authorized", "deployment_authorized", "rotation_authorized", "deletion_authorized"))
    assert report["release"]["source_commit"] != report["runtime_commit"]
    assert run() == report
    copied = dict(report)
    digest = copied.pop("observation_sha256")
    assert hashlib.sha256(json.dumps(copied, sort_keys=True, separators=(",", ":"),
        ensure_ascii=True, allow_nan=False).encode("ascii")).hexdigest() == digest


def test_open_policy_store_and_incomplete_inventory_are_fail_closed(monkeypatch, observed):
    policy, database = observed
    monkeypatch.setattr(qualification.managed, "current_policy", lambda: replace(policy, enabled=True))
    database["clients"][3]["online"] = False
    report = run(store=False)
    assert report["technical_checks_passed"] is False
    assert {"closed_order_policy", "retained_store_exact", "client_inventory_complete"} <= set(report["blockers"])


def test_wrong_release_archive_and_missing_recovery_do_not_pass(monkeypatch, observed):
    monkeypatch.setattr(qualification, "load_reference", lambda _: {"verified": []})
    monkeypatch.setattr(qualification, "observe_recovery_inventory", lambda *a: {
        "candidate_count": 0, "rejected_by_stage": {}, "proofs": []})
    report = run()
    assert {"reviewed_archive_provenance", "authenticated_recovery"} <= set(report["blockers"])


def test_recovery_is_not_selected_rollback_or_reinstall(observed):
    report = run()
    assert next(row for row in report["checks"] if row["check"] == "authenticated_recovery")["state"] == "PASS"
    assert {"selected_server_rollback", "selected_local_rollback",
            "forward_reinstall_after_selected_rollback"} <= set(report["blockers"])


def test_untrusted_runtime_identity_rejected(observed):
    with pytest.raises(ValueError):
        qualification.observe_machine_qualification(None, 3,
            expected_runtime_commit="main", store_verified=True)


def test_source_ci_is_bound_to_immutable_source_and_cycles_remain_distinct(monkeypatch, observed):
    policy, _ = observed
    from scripts import clientflow_qualification_source_ci as ci
    source = {"repository": ci.REPOSITORY, "source_commit": policy.target["source_commit"],
        "run_id": 20, "run_attempt": 1, "jobs": [{"id": i + 1, "name": name,
            "conclusion": "success" if name in ci.CORE else "skipped"}
            for i, name in enumerate(sorted(ci.CORE | ci.SCOPED))]}
    monkeypatch.setattr(qualification, "observe_cycles", lambda *a: [
        {"installation_source": "server", "rollback_operation_id": "test-cycle"}])
    report = qualification.observe_machine_qualification(None, 3,
        expected_runtime_commit="c" * 40, store_verified=True,
        now=datetime(2026, 12, 3, tzinfo=timezone.utc), source_ci=source)
    states = {row["check"]: row["state"] for row in report["checks"]}
    assert states["exact_release_source_ci"] == states["selected_server_rollback"] == "PASS"
    assert states["forward_reinstall_after_selected_rollback"] == "PASS"
    assert states["selected_local_rollback"] == "NOT_OBSERVED"
    assert not report["all_required_checks_passed"] and not report["promotion_authorized"]
    source["source_commit"] = "d" * 40
    report = qualification.observe_machine_qualification(None, 3,
        expected_runtime_commit="c" * 40, store_verified=True, source_ci=source)
    assert "exact_release_source_ci" in report["blockers"]


def test_live_runtime_failure_blocks_technical_and_overall_qualification(monkeypatch, observed):
    monkeypatch.setattr(qualification, "observe_live_runtime", lambda *a: [
        {"check": name, "state": "FAIL" if i == 0 else "NOT_OBSERVED",
         "source": "authenticated_live_runtime"}
        for i, name in enumerate(qualification.LIVE_REQUIRED)])
    report = run()
    assert set(qualification.LIVE_REQUIRED) <= set(report["blockers"])
    assert report["technical_checks_passed"] is False
    assert report["all_required_checks_passed"] is False
    assert report["promotion_authorized"] is False


def test_publication_support_does_not_pass_functional_qualification(monkeypatch, observed):
    live = [{"check": name, "state": "PASS", "source": "synthetic_test_only"}
            for name in qualification.LIVE_REQUIRED]
    live[0]["evidence"] = {"isolated_domains": [{"domain": "livestream", "state": "PASS",
        "media_publication": {"state": "OBSERVED", "actual_browser_frames_verified": False,
                              "native_proportions_verified": False}}]}
    monkeypatch.setattr(qualification, "observe_live_runtime", lambda *a: live)
    report = run()
    evidence = next(row for row in report["checks"] if row["check"] == "livestream_actual_frames_and_proportions")
    assert evidence["state"] == "NOT_OBSERVED"
    assert evidence["supporting_evidence"]["state"] == "OBSERVED"
    assert not report["all_required_checks_passed"] and not report["promotion_authorized"]


@pytest.mark.parametrize("count", [1, 25, 50, 100, 200])
def test_fleet_observation_collects_full_inventory_once(monkeypatch, count):
    """Contract proof only; not a physical or concurrent fleet load test."""
    now = datetime(2026, 12, 6, tzinfo=timezone.utc)
    clients = list(range(1, count + 1))
    registry = object()
    database = object()
    session = object()
    calls = []
    observed_clients = []
    monkeypatch.setattr(qualification.managed, "load_registry", lambda: registry)

    def collect(actual_session, actual_registry, *, now):
        calls.append((actual_session, actual_registry, now))
        return database

    def observe(actual_session, cid, **kwargs):
        assert actual_session is session
        assert kwargs["registry"] is registry
        assert kwargs["database"] is database
        assert kwargs["now"] == now
        assert kwargs["store_verified"] is True
        assert kwargs["expected_runtime_commit"] == "c" * 40
        observed_clients.append(cid)
        return {"client_id": cid, "promotion_authorized": False}

    monkeypatch.setattr(qualification, "collect_database", collect)
    monkeypatch.setattr(qualification, "_observe_client", observe)
    reports, shared, reader = qualification.observe_fleet_qualification(session, clients[::-1],
        expected_runtime_commit="c" * 40, store_verified=True, now=now, include_snapshot=True)
    assert shared is database and callable(reader)
    assert calls == [(session, registry, now)]
    assert observed_clients == clients
    assert [row["client_id"] for row in reports] == clients
    assert all(row["promotion_authorized"] is False for row in reports)
    # A subsequent observation must recollect even at the same time.
    qualification.observe_fleet_qualification(session, clients,
        expected_runtime_commit="c" * 40, store_verified=True, now=now)
    assert len(calls) == 2


@pytest.mark.parametrize("clients", [[1, 1], [True], [0], [-1], [1.0], list(range(1, 202))])
def test_fleet_observation_denies_invalid_scope_before_inventory(monkeypatch, clients):
    monkeypatch.setattr(qualification, "collect_database",
                        lambda *a, **k: pytest.fail("invalid scope collected inventory"))
    with pytest.raises(ValueError):
        qualification.observe_fleet_qualification(None, clients,
            expected_runtime_commit="c" * 40, store_verified=True)


def test_empty_fleet_never_manufactures_qualification(monkeypatch):
    monkeypatch.setattr(qualification, "collect_database",
                        lambda *a, **k: pytest.fail("empty scope collected inventory"))
    assert qualification.observe_fleet_qualification(None, [],
        expected_runtime_commit="c" * 40, store_verified=True) == []


def test_fleet_inventory_blockers_do_not_become_pass(monkeypatch, observed):
    _, database = observed
    database["blockers"] = ["outstanding_release_or_system_authority"]
    report = qualification.observe_fleet_qualification(None, [3],
        expected_runtime_commit="c" * 40, store_verified=True)[0]
    assert "client_inventory_complete" in report["blockers"]
    assert report["all_required_checks_passed"] is False
    assert report["promotion_authorized"] is False


def test_recovery_diagnostics_do_not_grant_authority(monkeypatch, observed):
    monkeypatch.setattr(qualification, "observe_recovery_inventory", lambda *a: {
        "candidate_count": 2, "rejected_by_stage": {"release_edge_binding": 2}, "proofs": []})
    report = run()
    check = next(row for row in report["checks"] if row["check"] == "authenticated_recovery")
    assert check["state"] == "FAIL"
    assert check["recovery_inventory"] == {
        "candidate_count": 2, "rejected_by_stage": {"release_edge_binding": 2}}
    assert "proofs" not in check
    assert not report["promotion_authorized"]


def test_overlay_lifecycle_support_never_promotes_physical_shout_gate(monkeypatch, observed):
    from service1 import clientflow_visual_shout_qualification as visual
    monkeypatch.setattr(visual,"observe",lambda *a,**k:None)
    from service1 import clientflow_shout_qualification as shout
    from service1 import clientflow_native_rdp_qualification as native
    from service1 import clientflow_file_qualification as files
    from service1 import clientflow_terminal_qualification as terminal
    live = [{"check":name,"state":"PASS","source":"synthetic"} for name in qualification.LIVE_REQUIRED]
    live[0]["evidence"] = {"boot_id":"test-boot"}
    monkeypatch.setattr(qualification, "observe_live_runtime", lambda *a:live)
    monkeypatch.setattr(files,"observe",lambda *a,**k:None)
    monkeypatch.setattr(terminal,"observe",lambda *a,**k:None)
    proof = {"operator_overlay_lifecycle_observed":True,"physical_pixels_verified":False}
    monkeypatch.setattr(shout,"observe",lambda *a,**k:proof)
    native_proof={"encrypted_bidirectional_transport_observed":True,"rdp_login_verified":False}
    monkeypatch.setattr(native,"observe",lambda *a,**k:native_proof)
    report=run()
    rd=next(r for r in report["checks"] if r["check"]=="remote_desktop_connect_and_login")
    assert rd["state"]=="NOT_OBSERVED" and rd["supporting_evidence"]==native_proof
    check=next(r for r in report["checks"] if r["check"]=="shout_out_round_trip")
    assert check["state"]=="NOT_OBSERVED" and check["supporting_evidence"]==proof
    assert report["promotion_authorized"] is False


def test_actual_kiosk_software_surface_requires_all_independent_live_gates(monkeypatch, observed):
    live = [{"check":name,"state":"PASS","source":"synthetic_test_only"}
            for name in qualification.LIVE_REQUIRED]
    document = {"configured_document_and_paint_observed":True,"actual_screen_content_verified":False}
    live[1]["evidence"] = {"browser_document":document}
    monkeypatch.setattr(qualification, "observe_live_runtime", lambda *a:live)
    def kiosk():
        return next(r for r in run()["checks"] if r["check"] == "current_boot_and_kiosk_content")
    assert kiosk()["state"] == "NOT_OBSERVED"
    document["surface"] = {"browser_compositor_pixels_verified":True,"physical_monitor_verified":False,
                           "content_semantics_verified":False}
    assert kiosk()["state"] == "PASS"
    assert not run()["promotion_authorized"]
    for i in (0,1,2,5):
        live[i]["state"] = "FAIL"
        assert kiosk()["state"] == "NOT_OBSERVED"
        live[i]["state"] = "PASS"


def test_livestream_decoded_proof_is_independent_of_publication_and_concurrency(monkeypatch,observed):
    from service1 import clientflow_livestream_browser_qualification as browser
    from service1 import clientflow_file_qualification as files
    from service1 import clientflow_terminal_qualification as terminal
    from service1 import clientflow_visual_shout_qualification as visual
    from service1 import clientflow_shout_qualification as shout
    from service1 import clientflow_native_rdp_qualification as rd
    live=[{"check":name,"state":"PASS","source":"synthetic"} for name in qualification.LIVE_REQUIRED]
    live[0]["evidence"]={"boot_id":"test-only"}
    monkeypatch.setattr(qualification,"observe_live_runtime",lambda *a:live)
    for module in (files,terminal,visual,shout,rd):
        monkeypatch.setattr(module,"observe",lambda *a,**k:None)
    monkeypatch.setattr(browser,"observe",lambda *a,**k:None)
    def states():
        return {row["check"]:row["state"] for row in run()["checks"]}
    assert states()["livestream_actual_frames_and_proportions"]=="NOT_OBSERVED"
    monkeypatch.setattr(browser,"observe",lambda *a,**k:{"actual_browser_frames_verified":True,
        "native_proportions_verified":True})
    assert states()["livestream_actual_frames_and_proportions"]=="NOT_OBSERVED"
    monkeypatch.setattr(browser,"observe",lambda *a,**k:{"actual_browser_frames_verified":True,
        "native_proportions_verified":True,"nonuniform_browser_frames_verified":True,
        "expected_content_verified":False})
    assert states()["livestream_actual_frames_and_proportions"]=="NOT_OBSERVED"
    monkeypatch.setattr(browser,"observe",lambda *a,**k:{"actual_browser_frames_verified":True,
        "native_proportions_verified":True,"nonuniform_browser_frames_verified":True,
        "expected_content_verified":True})
    assert states()["livestream_actual_frames_and_proportions"]=="PASS"
    assert states()["livestream_tab_visibility_and_concurrent_remote_desktop"]=="NOT_OBSERVED"
    assert not run()["promotion_authorized"]


@pytest.mark.parametrize("client_id", [3, 42, 100, 1000])
@pytest.mark.parametrize("case", ["valid", "wrong_client", "wrong_latest",
    "wrong_edge", "wrong_revision", "wrong_previous", "human_order",
    "missing_history", "unverified_history", "denied_history",
    "pending_return", "failed_return", "missing_completion",
    "duplicate_order", "unverified_terminal_state"])
def test_local_return_recovery_uses_only_verified_original_edge(monkeypatch, client_id, case):
    from types import SimpleNamespace
    from service1 import clientflow_machine_install as machine
    from service1 import clientflow_machine_local_cycle as local
    original = qualification.managed.current_policy()
    original = replace(original, enabled=False)
    local_policy = replace(original, source={**original.source,
        "target_release_id": "test-local-predecessor"})
    rows = [SimpleNamespace(id=str(i), client_id=client_id,
        requested_by_user_id=None, state="succeeded", completed_at=i+1)
        for i in range(3)]
    latest = rows[-1]
    observed = {"state": "already_attempted", "deployment_id": latest.id,
                "deployment_state": "succeeded"}
    historic = {rows[0].id: original, rows[-1].id: local_policy}
    candidates = [local_policy]
    monkeypatch.setattr(machine, "fleet_scope", lambda *a: {})
    monkeypatch.setattr(local, "is_reviewed", lambda p: p == local_policy)
    monkeypatch.setattr(local, "reviewed_policies", lambda p, *, previous_release_id:
        candidates if p == original and previous_release_id == original.source["target_release_id"] else [])
    monkeypatch.setattr(qualification.managed, "latest_order", lambda *a: latest)
    monkeypatch.setattr(machine, "installation_rows", lambda *a, **k: rows)
    monkeypatch.setattr(qualification.managed, "historical_order_policy",
        lambda session, row: historic[row.id])
    monkeypatch.setattr(machine, "observe_existing_attempt", lambda *a, **k: observed)
    if case == "wrong_client":
        rows[0].client_id = client_id + 1
    elif case == "wrong_latest":
        observed["deployment_id"] = "unrelated"
    elif case == "wrong_edge":
        historic[latest.id] = original
    elif case == "wrong_revision":
        historic[rows[0].id] = replace(original, revision=original.revision + 1)
    elif case == "wrong_previous":
        candidates.clear()
    elif case == "human_order":
        rows[0].requested_by_user_id = 1
    elif case == "missing_history":
        rows.pop(0)
    elif case == "unverified_history":
        observed["state"] = "previous_attempt"
    elif case == "pending_return":
        latest.state = "activating"
    elif case == "failed_return":
        latest.state = "failed"
    elif case == "missing_completion":
        latest.completed_at = None
    elif case == "duplicate_order":
        rows[1] = rows[0]
    elif case == "unverified_terminal_state":
        observed["deployment_state"] = "activating"
    elif case == "denied_history":
        def deny(*a, **k):
            raise qualification.managed.ManagedRolloutDenied("missing signed history")
        monkeypatch.setattr(machine, "observe_existing_attempt", deny)
    calls = []
    def inventory(session, cid, p):
        calls.append((cid, p))
        return {"candidate_count": 1, "proofs": [{"kind": "incoming_failed_update"}],
                "rejected_by_stage": {}}
    monkeypatch.setattr(qualification, "observe_recovery_inventory", inventory)
    check = qualification._recovery_check(None, client_id, local_policy)
    if case == "valid":
        assert check["state"] == "PASS"
        assert calls == [(client_id, original)]
    else:
        assert check["state"] == "FAIL"
        assert not calls and "proofs" not in check


def test_recovery_edge_without_local_return_is_unchanged(monkeypatch):
    from service1 import clientflow_machine_install as machine
    from service1 import clientflow_machine_local_cycle as local
    policy = qualification.managed.current_policy()
    monkeypatch.setattr(machine, "fleet_scope", lambda *a: {})
    monkeypatch.setattr(local, "is_reviewed", lambda *a: False)
    monkeypatch.setattr(qualification.managed, "latest_order",
        lambda *a: pytest.fail("unrelated edge must not inspect local history"))
    assert qualification._recovery_policy(None, 3, policy) == policy


def test_three_native_functional_gates_share_one_verified_journal_not_human_transport(monkeypatch,observed):
    from service1 import clientflow_native_rdp_qualification as native
    from service1 import clientflow_file_qualification as files
    from service1 import clientflow_terminal_qualification as terminal
    from service1 import clientflow_visual_shout_qualification as visual
    from service1 import clientflow_shout_qualification as shout
    from service1 import clientflow_livestream_browser_qualification as ls
    for module in (native,files,terminal,visual,shout,ls):
        monkeypatch.setattr(module,"observe",lambda *a,**k:None)
    live=[{"check":name,"state":"PASS","source":"synthetic"} for name in qualification.LIVE_REQUIRED]
    live[0]["evidence"]={"boot_id":"test-only"}
    monkeypatch.setattr(qualification,"observe_live_runtime",lambda *a:live)
    calls=[]
    proof={"rdp_login_verified":True,"input_verified":True,"browser_pixels_verified":True,
           "physical_cleanup_verified":True}
    def observe(*a,**k):
        calls.append(1)
        return proof
    monkeypatch.setattr(native,"observe_functional",observe)
    report=run()
    assert len(calls)==1
    rows={r["check"]:r for r in report["checks"]}
    assert all(rows[name]["state"]=="PASS" and rows[name]["evidence"]==proof
               for name in native.FUNCTIONAL_GATES)
    assert rows["livestream_tab_visibility_and_concurrent_remote_desktop"]["state"]=="NOT_OBSERVED"
    assert not report["promotion_authorized"]
    def denied(*a,**k):
        raise ValueError("invalid journal")
    monkeypatch.setattr(native,"observe_functional",denied)
    rows={r["check"]:r for r in run()["checks"]}
    assert all(rows[name]["state"]=="FAIL" for name in native.FUNCTIONAL_GATES)



@pytest.mark.parametrize("state,expected", [("PASS","PASS"),("FAIL","FAIL"),
    ("NOT_OBSERVED","NOT_OBSERVED"),("invalid","NOT_OBSERVED")])
def test_calendar_is_independent_required_gate_from_authenticated_live_observer(monkeypatch, observed, state, expected):
    live = [{"check": name, "state": "PASS", "source": "synthetic_test_only"}
            for name in qualification.LIVE_REQUIRED]
    live[0]["evidence"] = {"calendar_qualification": {"state": state,
        "evidence": {"scheduled_sleep_verified": True, "calendar_reboot_verified": True,
                     "kiosk_restored_verified": True}}}
    monkeypatch.setattr(qualification, "observe_live_runtime", lambda *a: live)
    report = run()
    rows = {row["check"]: row for row in report["checks"]}
    assert len(rows) == 33
    assert rows["calendar_scheduled_sleep_wake_reboot"]["state"] == expected
    assert report["promotion_authorized"] is False
    assert report["all_required_checks_passed"] is False



def test_calendar_pending_reason_propagates_without_fabricated_pass(monkeypatch, observed):
    live = [{"check": name, "state": "PASS", "source": "synthetic_test_only"}
            for name in qualification.LIVE_REQUIRED]
    live[0]["evidence"] = {"calendar_qualification": {
        "state": "NOT_OBSERVED", "diagnostic": "calendar_prior_installation_or_credential"}}
    monkeypatch.setattr(qualification, "observe_live_runtime", lambda *a: live)
    row = next(r for r in run()["checks"] if r["check"] == "calendar_scheduled_sleep_wake_reboot")
    assert row["state"] == "NOT_OBSERVED"
    assert row["diagnostic"] == "calendar_prior_installation_or_credential"
    assert "evidence" not in row
    live[0]["evidence"]["calendar_qualification"]["diagnostic"] = "private"
    row = next(r for r in run()["checks"] if r["check"] == "calendar_scheduled_sleep_wake_reboot")
    assert "diagnostic" not in row


def test_release_admin_support_never_promotes_browser_gate(monkeypatch, observed):
    from types import SimpleNamespace
    from service1 import clientflow_qualification_installation as installation
    from service1 import clientflow_file_qualification as files
    from service1 import clientflow_terminal_qualification as terminal
    from service1 import clientflow_visual_shout_qualification as visual
    from service1 import clientflow_shout_qualification as shout
    from service1 import clientflow_native_rdp_qualification as rd
    from service1 import clientflow_livestream_browser_qualification as ls
    policy,_ = observed
    live = [{"check":name,"state":"PASS","source":"synthetic"} for name in qualification.LIVE_REQUIRED]
    live[0]["evidence"] = {"boot_id":"test-only"}
    monkeypatch.setattr(qualification,"observe_live_runtime",lambda *a:live)
    for module in (files,terminal,visual,shout,rd,ls):
        monkeypatch.setattr(module,"observe",lambda *a,**k:None)
    monkeypatch.setattr(qualification.managed,"latest_order",lambda *a:None)
    from scripts import clientflow_qualification_control_room
    monkeypatch.setattr(clientflow_qualification_control_room,"observe",lambda *a,**k:None)
    monkeypatch.setattr(installation,"resolve",lambda *a,**k:
        (SimpleNamespace(completed_at=datetime(2026,12,2,tzinfo=timezone.utc)),policy))
    monkeypatch.setattr(qualification.release_admin,"reader",lambda s:lambda: {})
    proof={"closed_release_projection_verified":True,"browser_ui_verified":False}
    monkeypatch.setattr(qualification.release_admin,"compare_projection",lambda *a,**k:proof)
    report=run()
    row=next(r for r in report["checks"] if r["check"]=="browser_release_administration")
    assert row["state"]=="NOT_OBSERVED" and row["supporting_evidence"]==proof
    assert not report["promotion_authorized"]


@pytest.mark.parametrize("scenario",["absent","coordinated","coordinated_v2","invalid_session","invalid_receipt"])
def test_server_media_overlap_never_awards_browser_concurrency(monkeypatch, observed, scenario):
    from service1 import clientflow_native_rdp_qualification as native
    from service1 import clientflow_coordinated_viewer as coordinated
    from service1 import clientflow_qualification_media_overlap as overlap
    from service1 import clientflow_file_qualification as files
    from service1 import clientflow_terminal_qualification as terminal
    from service1 import clientflow_visual_shout_qualification as visual
    from service1 import clientflow_shout_qualification as shout
    from service1 import clientflow_livestream_browser_qualification as ls
    for module in (native,files,terminal,visual,shout,ls):
        monkeypatch.setattr(module,"observe",lambda *a,**k:None)
    live=[{"check":name,"state":"PASS","source":"synthetic"} for name in qualification.LIVE_REQUIRED]
    live[0]["evidence"]={"boot_id":"test-only"}
    monkeypatch.setattr(qualification,"observe_live_runtime",lambda *a:live)
    sid="00000000-0000-4000-8000-000000000003"
    monkeypatch.setattr(native,"observe_functional",lambda *a,**k:
        {"session_id":"test" if scenario=="invalid_session" else sid})
    proof={"server_media_publication_during_verified_rdp":True,
           "tab_visibility_verified":False,"browser_playback_verified":False}
    coordinated_proof={"browser_receipt_matches_server":True,"physical_qualification":False,
                       "promotion_authorized":False,"deployment_authorized":False}
    reads=[]
    def events(session,session_id,kind):
        assert session_id==sid and kind==native.COORDINATED_BROWSER_PROOF
        reads.append(session_id)
        return []
    monkeypatch.setattr(coordinated,"events",events)
    monkeypatch.setattr(overlap,"observe",lambda *a,**k:proof)
    if scenario=="coordinated_v2":
        coordinated_proof.update(coordinated_browser_receipt_version=2,bounded_short_tab_switch_reverified=True)
    if scenario in {"coordinated","coordinated_v2"}:
        monkeypatch.setattr(coordinated,"observe_browser_receipt",lambda *a,**k:coordinated_proof)
    if scenario=="invalid_receipt":
        def invalid(*a,**k):
            raise ValueError("Invalid coordinated journal")
        monkeypatch.setattr(coordinated,"observe_browser_receipt",invalid)
    report=run()
    row=next(r for r in report["checks"] if r["check"]=="livestream_tab_visibility_and_concurrent_remote_desktop")
    if scenario in {"invalid_session","invalid_receipt"}:
        assert row["state"]=="FAIL" and "supporting_evidence" not in row
    else:
        assert row["state"]=="NOT_OBSERVED"
        assert row["supporting_evidence"]==(coordinated_proof if scenario in {"coordinated","coordinated_v2"} else proof)
    assert reads==([sid] if scenario=="absent" else [])
    assert not report["promotion_authorized"]


def test_control_room_requires_exact_current_signed_browser_values_and_refresh(monkeypatch, observed):
    from types import SimpleNamespace
    from service1 import clientflow_qualification_installation as installation
    from service1 import clientflow_operator_browser_receipt as browser
    from service1 import clientflow_file_qualification as files
    from service1 import clientflow_terminal_qualification as terminal
    from service1 import clientflow_visual_shout_qualification as visual
    from service1 import clientflow_shout_qualification as shout
    from service1 import clientflow_native_rdp_qualification as rd
    from service1 import clientflow_livestream_browser_qualification as ls
    from scripts import clientflow_qualification_control_room as control
    policy,_=observed
    for module in (files,terminal,visual,shout,rd,ls):
        monkeypatch.setattr(module,"observe",lambda *a,**k:None)
    live=[{"check":name,"state":"PASS","source":"synthetic"} for name in qualification.LIVE_REQUIRED]
    live[0]["evidence"]={"boot_id":"boot"}
    monkeypatch.setattr(qualification,"observe_live_runtime",lambda *a:live)
    epoch=SimpleNamespace(id="epoch",completed_at=datetime(2026,12,2,tzinfo=timezone.utc))
    monkeypatch.setattr(qualification.managed,"latest_order",lambda *a:epoch)
    monkeypatch.setattr(installation,"resolve",lambda *a,**k:(epoch,policy))
    monkeypatch.setattr(qualification.release_admin,"reader",lambda s:lambda:{})
    monkeypatch.setattr(qualification.release_admin,"compare_projection",lambda *a,**k:
        {"closed_release_projection_verified":True})
    projection=dict.fromkeys(("system_projection_verified","network_projection_verified",
        "diagnostics_projection_verified","configuration_projection_verified","update_inventory_projection_verified"),True)
    monkeypatch.setattr(control,"observe",lambda *a,**k:projection)
    evidence={"deployment_id":"epoch","boot_id":"boot","runtime_commit":"c"*40,
        "trusted_browser_receipt_verified":True,"control_room_rendered_values_verified":True,
        "control_room_automatic_refresh_verified":True,
        "release_administration_rendered_values_verified":True,"browser_order_receipt_verified":False}
    def state(name):
        return next(r for r in run()["checks"] if r["check"]==name)["state"]
    gate="system_network_diagnostics_configuration_updates"
    for patch in ({"boot_id":"other"},{"deployment_id":"other"},{"runtime_commit":"d"*40},
                  {"control_room_rendered_values_verified":False},{"control_room_automatic_refresh_verified":False},
                  {"trusted_browser_receipt_verified":False}):
        monkeypatch.setattr(browser,"observe",lambda *a,**k:{**evidence,**patch})
        assert state(gate)=="NOT_OBSERVED"
    monkeypatch.setattr(browser,"observe",lambda *a,**k:evidence)
    assert state(gate)=="PASS"
    assert state("browser_release_administration")=="NOT_OBSERVED"
    # Even a complete browser receipt must not replace the independently
    # verified current selected rollback and reinstall cycles.
    monkeypatch.setattr(browser,"observe",lambda *a,**k:{**evidence,
        "release_administration_read_only_refresh_verified":True,"browser_order_receipt_verified":True})
    monkeypatch.setattr(qualification.release_admin,"compare_projection",lambda *a,**k:
        {"closed_release_projection_verified":True,"installed_version_projection_verified":True})
    assert state("browser_release_administration")=="NOT_OBSERVED"
    projection["update_inventory_projection_verified"]=False
    assert state(gate)=="NOT_OBSERVED"

    # A scoped local worker cannot stand in for the ordinary UI receipt.
    # Nevertheless a malformed durable journal must not silently disappear.
    from service1 import clientflow_local_control_room_transport as local_control
    monkeypatch.setattr(browser,"observe",lambda *a,**k:None)
    projection["update_inventory_projection_verified"]=True
    local_proof={"client_id":3,"deployment_id":"epoch","boot_id":"boot",
        "runtime_commit":"c"*40,"release_id":policy.target["target_release_id"],
        "source_commit":policy.target["source_commit"],"revision":policy.revision,
        **dict.fromkeys(("local_control_read_pair_reverified","local_control_worker_result_reverified",
                        "exact_projection_digests_verified","media_history_reverified"),True),
        **dict.fromkeys(("browser_qualification","physical_qualification",
                        "promotion_authorized","deployment_authorized"),False)}
    monkeypatch.setattr(local_control,"observe",lambda *a,**k:local_proof)
    row=next(r for r in run()["checks"] if r["check"]==gate)
    assert row["state"]=="NOT_OBSERVED" and row["supporting_evidence"]["local_browser"]==local_proof
    for patch in ({"boot_id":"foreign"},{"client_id":4},{"deployment_authorized":True},
                  {"exact_projection_digests_verified":False}):
        monkeypatch.setattr(local_control,"observe",lambda *a,**k:{**local_proof,**patch})
        assert state(gate)=="FAIL"
    def invalid(*a,**k):
        raise ValueError("Invalid local receipt")
    monkeypatch.setattr(local_control,"observe",invalid)
    assert state(gate)=="FAIL"


@pytest.fixture
def machine_release_browser(monkeypatch, observed):
    from types import SimpleNamespace
    from service1 import clientflow_qualification_installation as installation
    from service1 import clientflow_operator_browser_receipt as human
    from service1 import clientflow_machine_browser_read_receipt as machine
    from service1 import clientflow_file_qualification as files
    from service1 import clientflow_terminal_qualification as terminal
    from service1 import clientflow_visual_shout_qualification as visual
    from service1 import clientflow_shout_qualification as shout
    from service1 import clientflow_native_rdp_qualification as rd
    from service1 import clientflow_livestream_browser_qualification as ls
    from scripts import clientflow_qualification_control_room as control
    policy,_=observed
    for module in (files,terminal,visual,shout,rd,ls,human):
        monkeypatch.setattr(module,"observe",lambda *a,**k:None)
    live=[{"check":name,"state":"PASS","source":"synthetic"} for name in qualification.LIVE_REQUIRED]
    live[0]["evidence"]={"boot_id":"boot"}
    monkeypatch.setattr(qualification,"observe_live_runtime",lambda *a:live)
    epoch=SimpleNamespace(id="epoch",completed_at=datetime(2026,12,2,tzinfo=timezone.utc))
    monkeypatch.setattr(qualification.managed,"latest_order",lambda *a:epoch)
    monkeypatch.setattr(installation,"resolve",lambda *a,**k:(epoch,policy))
    monkeypatch.setattr(qualification.release_admin,"reader",lambda s:lambda:{})
    monkeypatch.setattr(control,"observe",lambda *a,**k:None)
    projection={"closed_release_projection_verified":True,"installed_version_projection_verified":True,
        "current_client_id":3,"revision":policy.revision,"target_release_id":policy.target["target_release_id"]}
    monkeypatch.setattr(qualification.release_admin,"compare_projection",lambda *a,**k:projection)
    cycles=[{"installation_source":"server"},{"installation_source":"local"}]
    monkeypatch.setattr(qualification,"observe_cycles",lambda *a:cycles)
    receipt={"client_id":3,"deployment_id":"epoch","boot_id":"boot","runtime_commit":"c"*40,
        "release_id":policy.target["target_release_id"],"source_commit":policy.target["source_commit"],
        "revision":policy.revision,
        **dict.fromkeys(("isolated_browser_read_receipt_verified","rendered_read_pair",
          "fleet_search_round_trip","isolated_automatic_refresh_verified",
          "machine_order_history_rendered_verified","machine_release_surface_rendered_verified"),True),
        **dict.fromkeys(("browser_qualification","physical_qualification","promotion_authorized",
                         "deployment_authorized"),False)}
    monkeypatch.setattr(machine,"observe",lambda *a,**k:receipt)
    return machine, receipt, cycles, projection, live


def test_machine_release_browser_requires_exact_shared_surface_and_both_physical_cycles(
        monkeypatch, machine_release_browser):
    machine, receipt, cycles, projection, live = machine_release_browser
    def gate():
        result=run()
        assert result["promotion_authorized"] is False
        return next(r for r in result["checks"] if r["check"]=="browser_release_administration")
    for patch in ({"client_id":4},{"boot_id":"old"},{"deployment_id":"old"},{"runtime_commit":"d"*40},
                  {"release_id":"other"},{"source_commit":"d"*40},{"revision":-1},
                  {"machine_release_surface_rendered_verified":False},
                  {"machine_order_history_rendered_verified":False},{"isolated_automatic_refresh_verified":False},
                  {"promotion_authorized":True}):
        monkeypatch.setattr(machine,"observe",lambda *a,**k:{**receipt,**patch})
        assert gate()["state"]=="NOT_OBSERVED"
    monkeypatch.setattr(machine,"observe",lambda *a,**k:receipt)
    assert gate()["state"]=="PASS"
    assert gate()["evidence"]["human_order_receipt_used"] is False
    cycles.pop()
    assert gate()["state"]=="NOT_OBSERVED"
    cycles.append({"installation_source":"local"})
    projection["installed_version_projection_verified"]=False
    assert gate()["state"]=="NOT_OBSERVED"


def test_documented_gate_index_matches_canonical_order():
    import re
    from pathlib import Path
    from service1.clientflow_qualification_summary import MACHINE_REQUIRED, FUNCTIONAL_REQUIRED
    path = Path(__file__).resolve().parents[2] / "docs/PLANIQ_DISPLAY_69F_C_QUALIFICATION_GATES.md"
    names = re.findall(r"^\| `([a-z_]+)` \|", path.read_text(encoding="utf-8"), flags=re.M)
    assert tuple(names) == MACHINE_REQUIRED + FUNCTIONAL_REQUIRED
    assert len(names) == len(set(names)) == 33


@pytest.fixture
def paired_browser(monkeypatch, machine_release_browser, observed):
    """Synthetic verifier outputs. Exercise the real join, counts and report boundaries."""
    from types import SimpleNamespace
    from datetime import timedelta
    from scripts import clientflow_qualification_control_room as control
    from service1 import clientflow_coordinated_viewer as lane
    from service1 import clientflow_native_rdp_qualification as rd
    from service1 import clientflow_livestream_browser_qualification as ls
    from service1 import clientflow_local_control_room_transport as local
    from service1 import clientflow_file_qualification as files
    from service1 import clientflow_terminal_qualification as terminal
    from service1 import clientflow_visual_shout_qualification as visual
    policy, _ = observed
    _, receipt, _, _, live = machine_release_browser
    current = {key: receipt[key] for key in ("runtime_commit", "deployment_id", "boot_id")}
    functional = {**current, "session_id": "rd-session", "credential_id": "rd-credential",
        **dict.fromkeys(("encrypted_bidirectional_transport_observed", "rdp_login_verified",
            "input_verified", "browser_pixels_verified", "physical_cleanup_verified"), True)}
    frames = {**current, **dict.fromkeys(("actual_browser_frames_verified", "native_proportions_verified",
        "expected_content_verified", "nonuniform_browser_frames_verified",
        "configured_browser_surface_observed_after_marker"), True)}
    viewer = {"coordinated_browser_receipt_version": 2, "browser_receipt_matches_server": True,
        "bounded_short_tab_switch_reverified": True, "physical_qualification": False,
        "deployment_authorized": False, "promotion_authorized": False}
    projection = dict.fromkeys(("system_projection_verified","network_projection_verified",
        "diagnostics_projection_verified","configuration_projection_verified",
        "update_inventory_projection_verified"), True)
    room = {**current, "client_id": 3, "release_id": receipt["release_id"],
        "source_commit": receipt["source_commit"], "revision": policy.revision,
        "local_control_receipt_version": 2, **dict.fromkeys(local.RESULT_FALSE, False),
        **dict.fromkeys(("local_control_read_pair_reverified", "local_control_worker_result_reverified",
            "exact_projection_digests_verified", "media_history_reverified",
            "rendered_domain_pair_receipt_reverified", "same_document_receipt_reverified",
            "coordinated_epoch_reverified", "coordinated_rd_livestream_control_pair_reverified",
            "coordinated_bounded_tab_switch_reverified", "rendered_before_viewer_expiry"), True)}
    now = datetime(2026, 12, 3, tzinfo=timezone.utc)
    windows = {"rd-session": ("child-generation", now-timedelta(seconds=130), now-timedelta(seconds=30))}
    def read_viewer(*args, **kwargs):
        kwargs["windows"].update(windows)
        return viewer
    def read_room(*args, **kwargs):
        assert kwargs["functional"] is functional and kwargs["windows"] == windows
        return room
    monkeypatch.setattr(rd, "observe_functional", lambda *a, **k: functional)
    monkeypatch.setattr(ls, "observe", lambda *a, **k: frames)
    monkeypatch.setattr(lane, "observe_browser_receipt", read_viewer)
    monkeypatch.setattr(control, "observe", lambda *a, **k: projection)
    monkeypatch.setattr(local, "observe", read_room)
    # Keep unrelated checks independently supplied so the aggregate can prove
    # calendar isolation and unchanged authority even at full test coverage.
    for module in (files, terminal, visual):
        monkeypatch.setattr(module, "observe", lambda *a, **k: {"synthetic": True})
    monkeypatch.setattr(qualification, "matches_source_observation", lambda *a: True)
    monkeypatch.setattr(qualification, "observe_recovery_inventory", lambda *a: {
        "candidate_count": 1, "rejected_by_stage": {}, "proofs": [{
            "kind": "incoming_failed_update", "deployment_id": "test", "client_id": 3,
            "failed_release_id": receipt["release_id"], "failed_bundle_sha256": policy.target["bundle_sha256"],
            "restored_release_id": "previous", "restored_bundle_sha256": "b"*64,
            "policy_revision": policy.revision}]})
    live[1]["evidence"] = {"browser_document": {"surface": {"browser_compositor_pixels_verified": True}}}
    return SimpleNamespace(room=room, frames=frames, functional=functional, viewer=viewer,
                           windows=windows, live=live, receipt=receipt, projection=projection)


@pytest.mark.parametrize("calendar_state", ["NOT_OBSERVED", "FAIL", "PASS"])
def test_joint_observation_counts_both_gates_and_preserves_calendar(paired_browser, calendar_state):
    from service1 import clientflow_qualification_summary as summary
    from scripts import clientflow_qualification_runtime_observer as runtime
    paired_browser.live[0]["evidence"]["calendar_qualification"] = {
        "state": calendar_state, "evidence": {"synthetic": True}}
    report = run()
    assert len(report["checks"]) == 33
    assert report["blockers"] == ([] if calendar_state == "PASS" else [summary.CALENDAR_GATE])
    assert report["all_required_checks_passed"] is (calendar_state == "PASS")
    assert not any(report[k] for k in ("promotion_authorized", "deployment_authorized",
        "rotation_authorized", "deletion_authorized", "human_attestation_created"))
    projected = runtime.summarize(report, runtime_commit="c"*40, release=report["release"])
    assert projected["unattended_browser_candidate"] == "machine_pair_verified"
    assert projected["checks"][summary.CALENDAR_GATE] == calendar_state
    assert "rd-session" not in json.dumps(projected) and "child-generation" not in json.dumps(projected)
    for row in report["checks"]:
        if row["check"] in summary.MACHINE_PAIR_SOURCES:
            assert row["source"] == summary.MACHINE_PAIR_SOURCES[row["check"]]
            assert row["state"] == "PASS" and "supporting_evidence" not in row


@pytest.mark.parametrize("component,key,value", [
    ("functional","physical_cleanup_verified",False), ("functional","browser_pixels_verified",False),
    ("functional","session_id","other"), ("functional","credential_id",None),
    ("functional","runtime_commit","f"*40), ("frames","boot_id","other"),
    ("frames","deployment_id","other"), ("frames","expected_content_verified",False),
    ("frames","configured_browser_surface_observed_after_marker",False),
    ("viewer","coordinated_browser_receipt_version",1), ("viewer","bounded_short_tab_switch_reverified",1),
    ("viewer","physical_qualification",True), ("room","client_id",4),
    ("room","source_commit","a"*40), ("room","revision",-1), ("room","release_id","other"),
    ("room","boot_id","other"), ("room","runtime_commit","e"*40),
    ("room","local_control_receipt_version",1), ("room","same_document_receipt_reverified",False),
    ("room","rendered_before_viewer_expiry",False), ("room","coordinated_epoch_reverified",False),
    ("room","coordinated_rd_livestream_control_pair_reverified",False),
    ("room","deployment_authorized",True), ("projection","update_inventory_projection_verified",False),
    ("receipt","isolated_automatic_refresh_verified",False), ("receipt","promotion_authorized",True),
])
def test_machine_pair_never_gives_partial_credit(paired_browser, component, key, value):
    getattr(paired_browser, component)[key] = value
    assert set(qualification.MACHINE_PAIR_SOURCES) <= set(run()["blockers"])


def test_detached_support_and_invalid_operator_journal_cannot_fall_back(paired_browser, monkeypatch):
    from service1 import clientflow_operator_browser_receipt as human
    from service1 import clientflow_qualification_summary as summary
    original = paired_browser.windows.copy()
    paired_browser.windows.clear()
    report = run()
    assert summary.unattended_browser_candidate(report["checks"]) == "review_ready"
    assert set(summary.MACHINE_PAIR_SOURCES) <= set(report["blockers"])
    paired_browser.windows.update(original)
    assert set(summary.MACHINE_PAIR_SOURCES) <= set(run(store=False)["blockers"])
    def invalid(*a, **k):
        raise ValueError("Invalid signed receipt")
    monkeypatch.setattr(human, "observe", invalid)
    rows = {r["check"]:r for r in run()["checks"]}
    assert all(rows[name]["state"] == "FAIL" for name in summary.MACHINE_PAIR_SOURCES)
