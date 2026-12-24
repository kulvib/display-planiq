"""Pure shared qualification report contract; no runtime or script imports.

Exact gate names, fleet bounds and validation are shared by the independent
observer and API log consumer. No database or authority is available here.
"""

MAX_REVIEW_CLIENTS = 200

LIVE_REQUIRED = (
    "live_domains_same_boot",
    "live_kiosk_runtime_and_fullscreen",
    "live_kiosk_lockdown",
    "live_critical_services",
    "live_network_and_time",
    "live_display_configuration",
    "live_update_inventory",
)

FUNCTIONAL_REQUIRED = (
    "exact_release_source_ci",
    "current_boot_and_kiosk_content",
    "remote_desktop_connect_and_login",
    "remote_desktop_pointer_click_drag_scroll_keyboard",
    "remote_desktop_zoom_fullscreen_resolution",
    "livestream_actual_frames_and_proportions",
    "livestream_tab_visibility_and_concurrent_remote_desktop",
    "terminal_round_trip",
    "file_transfer_round_trip",
    "shout_out_round_trip",
    "system_network_diagnostics_configuration_updates",
    "browser_release_administration",
    "selected_server_rollback",
    "selected_local_rollback",
    "forward_reinstall_after_selected_rollback",
    "calendar_scheduled_sleep_wake_reboot",
)
MACHINE_REQUIRED = (
    "closed_order_policy",
    "exact_source_control_binding",
    "release_security_policy",
    "quiescent_release_authority",
    "installation_and_recovery_interlocks",
    "retained_store_exact",
    "reviewed_archive_provenance",
    "client_inventory_complete",
    "target_client_installation",
    "authenticated_recovery",
    *LIVE_REQUIRED,
)

RECOVERY_SCOPE_FIELDS = ("verified", "absent", "unavailable", "not_observed")
KIOSK_FAILURE_REASONS = frozenset({
    "runtime_missing", "runtime_schema_invalid", "runtime_not_running",
    "browser_not_requested", "browser_pid_missing", "fullscreen_timestamp_invalid",
    "fullscreen_timestamp_stale", "fullscreen_unknown", "fullscreen_windowed", "fullscreen_state_invalid",
})


PLANNED_DISPLAY_SLEEP = "planned_display_sleep"
KIOSK_DIAGNOSTIC_STATES = {**dict.fromkeys(KIOSK_FAILURE_REASONS, "FAIL"),
                           PLANNED_DISPLAY_SLEEP: "NOT_OBSERVED"}


def kiosk_diagnostic_counts(value, *, count, kiosk_failures, kiosk_pending=0):
    if (not isinstance(value, dict) or not set(value) <= set(KIOSK_DIAGNOSTIC_STATES)
            or any(type(n) is not int or not 0 < n <= count for n in value.values())
            or sum(value.get(reason, 0) for reason in KIOSK_FAILURE_REASONS) > kiosk_failures
            or value.get(PLANNED_DISPLAY_SLEEP, 0) > kiosk_pending):
        raise ValueError("Invalid kiosk diagnostic counts")
    return value


CALENDAR_GATE = "calendar_scheduled_sleep_wake_reboot"
CALENDAR_DIAGNOSTIC_STATES = {
    **dict.fromkeys((
        "calendar_live_prerequisites_pending", "calendar_kiosk_surface_pending",
        "calendar_status_missing", "calendar_cycle_missing", "calendar_credential_missing",
        "calendar_boot_grace", "calendar_manual_override",
        "calendar_prior_installation_or_credential", "calendar_reboot_not_yet_observed",
        "calendar_scheduled_off", "calendar_plan_delivery_pending", "calendar_prior_schedule_revision",
    ), "NOT_OBSERVED"),
    "calendar_evidence_invalid": "FAIL",
}


def calendar_diagnostic_counts(value, *, count, row):
    """Bounded reasons, not independent evidence or authority."""
    if (not isinstance(value, dict) or not set(value) <= set(CALENDAR_DIAGNOSTIC_STATES)
            or any(type(n) is not int or not 0 < n <= count for n in value.values())):
        raise ValueError("Invalid calendar diagnostic counts")
    for state, key in (("NOT_OBSERVED", "not_observed"), ("FAIL", "fail")):
        if sum(n for reason, n in value.items()
               if CALENDAR_DIAGNOSTIC_STATES[reason] == state) > row[key]:
            raise ValueError("Calendar diagnostic state/count differs")
    return value


RD_GATE = "remote_desktop_connect_and_login"
RD_DIAGNOSTIC_STATES = {
    **dict.fromkeys(("rd_live_identity_pending", "rd_current_binding_pending",
        "rd_no_current_attempt", "rd_attempt_active", "rd_attempts_exhausted",
        "rd_attempt_cooldown", "rd_retry_eligible"), "NOT_OBSERVED"),
    "rd_journal_invalid": "FAIL",
}


def rd_diagnostic_counts(value, *, count, row):
    """Retry-state observations only; never upgrade or excuse a gate."""
    if (not isinstance(value, dict) or not set(value) <= set(RD_DIAGNOSTIC_STATES)
            or any(type(n) is not int or not 0 < n <= count for n in value.values())):
        raise ValueError("Invalid RD diagnostic counts")
    for state, key in (("NOT_OBSERVED", "not_observed"), ("FAIL", "fail")):
        if sum(n for reason, n in value.items()
               if RD_DIAGNOSTIC_STATES[reason] == state) > row[key]:
            raise ValueError("RD diagnostic state/count differs")
    return value


def recovery_gate_state(count, row, scope):
    """Release-level proof; individual missing exercises are not cloned PASSes.

    An independently verified real recovery is required for the exact release.
    An unavailable verifier or incomplete observation still blocks the release.
    All other client gates and the individual recovery counts stay unchanged.
    """
    if (not isinstance(scope, dict) or set(scope) != set(RECOVERY_SCOPE_FIELDS)
            or any(type(v) is not int or not 0 <= v <= count for v in scope.values())
            or sum(scope.values()) != count
            or scope["verified"] != row["pass"]
            or scope["absent"] + scope["unavailable"] != row["fail"]
            or scope["not_observed"] != row["not_observed"]):
        raise ValueError("Invalid release recovery coverage")
    if not count:
        return "not_observed"
    if scope["unavailable"]:
        return "fail"
    if scope["not_observed"]:
        return "fail" if not scope["verified"] and scope["absent"] else "not_observed"
    return "pass" if scope["verified"] else "fail"


UNATTENDED_CANDIDATE_STATES = (
    "review_ready", "machine_pair_verified", "ordinary_path_observed", "prerequisites_pending",
    "machine_release_pending", "coordinated_receipt_pending",
    "control_room_receipt_pending", "shared_window_pending", "failed",
)
COORDINATED_GATE = "livestream_tab_visibility_and_concurrent_remote_desktop"
CONTROL_ROOM_GATE = "system_network_diagnostics_configuration_updates"
RELEASE_BROWSER_GATE = "browser_release_administration"
MACHINE_PAIR_SOURCES = {
    COORDINATED_GATE: "verified_native_rd_and_coordinated_browser_v2",
    CONTROL_ROOM_GATE: "verified_control_room_browser_v2_in_resumed_viewer",
}
# Recovery remains a separate release-wide exercise. Every other machine
# prerequisite must be current for the individual observed client.
PAIR_INSTALLATION_CHECKS = tuple(name for name in MACHINE_REQUIRED
                                 if name != "authenticated_recovery" and name not in LIVE_REQUIRED)
UNATTENDED_PREREQUISITES = (*LIVE_REQUIRED, RD_GATE,
    "remote_desktop_pointer_click_drag_scroll_keyboard",
    "remote_desktop_zoom_fullscreen_resolution", "livestream_actual_frames_and_proportions")


def unattended_browser_candidate(rows):
    """Explain the remaining unattended browser evidence, not a PASS.

    Consume only the in-process independently evaluated client rows. Never
    accept an external candidate flag or reuse another client's receipts.
    """
    checks = {row["check"]: row for row in rows}
    if len(checks) != len(rows) or set(checks) != set(MACHINE_REQUIRED + FUNCTIONAL_REQUIRED):
        raise ValueError("Incomplete or duplicate browser qualification checks")
    coordinated, control, release = (checks[name] for name in
                                     (COORDINATED_GATE, CONTROL_ROOM_GATE, RELEASE_BROWSER_GATE))
    relevant = (*UNATTENDED_PREREQUISITES, COORDINATED_GATE, CONTROL_ROOM_GATE, RELEASE_BROWSER_GATE)
    if any(checks[name].get("source") in MACHINE_PAIR_SOURCES.values() for name in MACHINE_PAIR_SOURCES):
        if not (all(checks[name]["state"] == "PASS" and checks[name].get("source") == source
                    for name, source in MACHINE_PAIR_SOURCES.items())
                and all(checks[name]["state"] == "PASS"
                        for name in (*UNATTENDED_PREREQUISITES, RELEASE_BROWSER_GATE, *PAIR_INSTALLATION_CHECKS))
                and release.get("source") == "authenticated_machine_release_surface_and_closed_order_journal"
                and browser_evidence_gap(coordinated.get("evidence"), control.get("evidence")) is None
                and control["evidence"]["local_browser"].get("rendered_before_viewer_expiry") is True):
            raise ValueError("Invalid paired machine browser observation")
        return "machine_pair_verified"
    if any(checks[name]["state"] == "FAIL" for name in relevant):
        return "failed"
    if coordinated["state"] == control["state"] == "PASS":
        return "ordinary_path_observed"
    if any(checks[name]["state"] != "PASS" for name in UNATTENDED_PREREQUISITES):
        return "prerequisites_pending"
    # The independent OIDC Releases receipt must have passed the exact
    # machine-only presentation and closed-history comparison, not a
    # human order receipt or projection by itself.
    if (release["state"] != "PASS"
            or release.get("source") != "authenticated_machine_release_surface_and_closed_order_journal"):
        return "machine_release_pending"
    if coordinated["state"] != "NOT_OBSERVED" or control["state"] != "NOT_OBSERVED":
        # A mixed manual/machine result is not an unattended candidate.
        return "prerequisites_pending"
    if coordinated.get("source") != "authenticated_coordinated_machine_browser_and_rd_journal":
        return "coordinated_receipt_pending"
    evidence = (control.get("supporting_evidence")
                if control.get("source") == "authenticated_control_room_projection_only" else None)
    return browser_evidence_gap(coordinated.get("supporting_evidence"), evidence) or "review_ready"


def browser_evidence_gap(support, evidence):
    """Check receipt shape only. Identity, authenticated origin and time are checked by the observer."""
    if (not isinstance(support, dict)
            or type(support.get("coordinated_browser_receipt_version")) is not int
            or support["coordinated_browser_receipt_version"] != 2
            or not all(support.get(k) is True for k in (
                "browser_receipt_matches_server", "bounded_short_tab_switch_reverified"))
            or not all(support.get(k) is False for k in (
                "physical_qualification", "promotion_authorized", "deployment_authorized"))):
        return "coordinated_receipt_pending"
    local = evidence.get("local_browser") if isinstance(evidence, dict) else None
    projection = evidence.get("projection") if isinstance(evidence, dict) else None
    if (not isinstance(projection, dict)
            or not all(projection.get(k) is True for k in (
                "system_projection_verified", "network_projection_verified", "diagnostics_projection_verified",
                "configuration_projection_verified", "update_inventory_projection_verified"))
            or not isinstance(local, dict)
            or type(local.get("local_control_receipt_version")) is not int
            or local["local_control_receipt_version"] != 2
            or not all(local.get(k) is True for k in (
                "local_control_read_pair_reverified", "local_control_worker_result_reverified",
                "exact_projection_digests_verified", "media_history_reverified",
                "rendered_domain_pair_receipt_reverified", "same_document_receipt_reverified"))
            or not all(local.get(k) is False for k in (
                "browser_qualification", "physical_qualification", "promotion_authorized", "deployment_authorized"))):
        return "control_room_receipt_pending"
    if not all(local.get(k) is True for k in (
            "coordinated_epoch_reverified", "coordinated_rd_livestream_control_pair_reverified",
            "coordinated_bounded_tab_switch_reverified")):
        return "shared_window_pending"
    return None


def unattended_candidate_counts(value, *, count, checks):
    """Bounded diagnostic, never an alternative qualification/admission."""
    if (not isinstance(value, dict) or set(value) != set(UNATTENDED_CANDIDATE_STATES)
            or any(type(n) is not int or not 0 <= n <= count for n in value.values())
            or sum(value.values()) != count
            or any(value["machine_pair_verified"] > checks[name]["pass"]
                   for name in PAIR_INSTALLATION_CHECKS)
            or any(value["review_ready"] + value["machine_pair_verified"] > checks[name]["pass"]
                   for name in (*UNATTENDED_PREREQUISITES, RELEASE_BROWSER_GATE))
            or any(value["review_ready"] > checks[name]["not_observed"]
                   or value["ordinary_path_observed"] + value["machine_pair_verified"] > checks[name]["pass"]
                   for name in (COORDINATED_GATE, CONTROL_ROOM_GATE))):
        raise ValueError("Invalid unattended browser candidate coverage")
    return value


def aggregate_counts(report):
    """Validate full fleet coverage before reporting gate or client counts.

    Client gates require every observed client to pass. Exact release recovery
    uses its separately validated scope when present; legacy reports retain
    the stricter per-client aggregation. An empty fleet never passes.
    These are diagnostic counts, not a promotion or deployment grant.
    """
    expected = MACHINE_REQUIRED + FUNCTIONAL_REQUIRED
    count = report["observed_client_count"]
    checks = report["checks"]
    if (type(count) is not int or not 0 <= count <= MAX_REVIEW_CLIENTS
            or not isinstance(checks, dict) or set(checks) != set(expected)
            or report["promotion_authorized"] is not False
            or report["deployment_authorized"] is not False):
        raise ValueError("Invalid fleet qualification coverage")
    if "qualification_scope" in report:
        scope = report["qualification_scope"]
        if (not isinstance(scope, dict) or set(scope) != {"mode", "approved_fleet_count"}
                or scope["mode"] != "reviewed_release_exercise"
                or type(scope["approved_fleet_count"]) is not int
                or not count <= scope["approved_fleet_count"] <= MAX_REVIEW_CLIENTS
                or count > 1):
            raise ValueError("Invalid reviewed release qualification scope")
    totals = dict.fromkeys(("pass", "fail", "not_observed"), 0)
    gates = dict.fromkeys(totals, 0)
    blockers = []
    for name in expected:
        row = checks[name]
        if (not isinstance(row, dict) or set(row) != set(totals)
                or any(type(v) is not int or not 0 <= v <= count for v in row.values())
                or sum(row.values()) != count):
            raise ValueError("Invalid qualification check counts")
        for state in totals:
            totals[state] += row[state]
        state = ("fail" if row["fail"] else
                 "pass" if count and row["pass"] == count else "not_observed")
        if name == "authenticated_recovery" and "release_recovery" in report:
            state = recovery_gate_state(count, row, report["release_recovery"])
        gates[state] += 1
        if count and state != "pass":
            blockers.append(name)
    if "kiosk_diagnostics" in report:
        kiosk = checks["live_kiosk_runtime_and_fullscreen"]
        kiosk_diagnostic_counts(report["kiosk_diagnostics"], count=count,
                                kiosk_failures=kiosk["fail"], kiosk_pending=kiosk["not_observed"])
    if "calendar_diagnostics" in report:
        calendar_diagnostic_counts(report["calendar_diagnostics"], count=count,
                                   row=checks[CALENDAR_GATE])
    if "rd_diagnostics" in report:
        rd_diagnostic_counts(report["rd_diagnostics"], count=count, row=checks[RD_GATE])
    if "isolated_browser_read_receipts" in report:
        reads = report["isolated_browser_read_receipts"]
        if (not isinstance(reads, dict) or set(reads) != {"verified", "not_observed", "unavailable"}
                or any(type(n) is not int or not 0 <= n <= count for n in reads.values())
                or sum(reads.values()) != count):
            raise ValueError("Invalid isolated browser receipt coverage")
    if "unattended_browser_candidate" in report:
        states = unattended_candidate_counts(report["unattended_browser_candidate"], count=count, checks=checks)
        if states["machine_pair_verified"] > report.get("isolated_browser_read_receipts", {}).get("verified", 0):
            raise ValueError("Missing independent browser read coverage")
    if (report["blockers"] != sorted(blockers)
            or report["all_required_checks_passed"] is not
                (count > 0 and gates["pass"] == len(expected))):
        raise ValueError("Fleet blocker or completion counts differ")
    return {"observed_clients": count, "required_gates": len(expected),
            "gate_counts": gates, "client_check_counts": totals}


def qualification_tracks(report):
    """Split a validated full observation for diagnostics, never admission.

    No required gate is removed from the canonical report. In particular a
    pending or failed calendar remains visible and full completion is false.
    """
    full = aggregate_counts(report)
    count = full["observed_clients"]
    row = report["checks"][CALENDAR_GATE]
    calendar = ("fail" if row["fail"] else
                "pass" if count and row["pass"] == count else "not_observed")
    ordinary = dict(full["gate_counts"])
    ordinary[calendar] -= 1
    ordinary_required = full["required_gates"] - 1
    return {
        "ordinary": {
            "required_gates": ordinary_required,
            "gate_counts": ordinary,
            "blockers": [name for name in report["blockers"] if name != CALENDAR_GATE],
            "all_observed_pass": count > 0 and ordinary["pass"] == ordinary_required,
        },
        "calendar": {"state": calendar, "diagnostics": dict(report.get("calendar_diagnostics", {}))},
        "full_observation_pass": report["all_required_checks_passed"],
        "promotion_authorized": False,
        "deployment_authorized": False,
    }
