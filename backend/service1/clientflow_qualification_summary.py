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

def aggregate_counts(report):
    """Validate full fleet coverage before reporting gate or client counts.

    A gate passes only when every observed client passed it. An empty fleet
    never passes. Failure takes precedence over missing evidence for a gate.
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
        gates[state] += 1
        if count and state != "pass":
            blockers.append(name)
    if (report["blockers"] != sorted(blockers)
            or report["all_required_checks_passed"] is not
                (count > 0 and gates["pass"] == len(expected))):
        raise ValueError("Fleet blocker or completion counts differ")
    return {"observed_clients": count, "required_gates": len(expected),
            "gate_counts": gates, "client_check_counts": totals}
