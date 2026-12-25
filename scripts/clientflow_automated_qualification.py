"""Machine-observed general-release qualification; not human attestation.

This is the read-only admission inventory for the automatic qualification
pipeline. It consumes only existing trusted server verifiers and authenticated
deployment history. It cannot authorize orders, promotion, deletion or a
fault injection. No caller-supplied PASS flags or evidence files.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json

from service1 import clientflow_managed_rollout as managed
from service1.clientflow_qualification_evidence import observe_recovery_inventory
from service1.clientflow_rollback_archive_reference import load_reference
from scripts.audit_clientflow_managed_retention import collect_database
from scripts.clientflow_qualification_reentry import observe_cycles
from scripts.clientflow_qualification_source_ci import matches_source_observation
from scripts.clientflow_qualification_live_runtime import observe_live_runtime
from scripts import clientflow_qualification_release_administration as release_admin
from service1.clientflow_qualification_summary import (
    FUNCTIONAL_REQUIRED, MACHINE_REQUIRED, CALENDAR_DIAGNOSTIC_STATES,
    CONTROL_ROOM_GATE, COORDINATED_GATE, MACHINE_PAIR_SOURCES, RELEASE_BROWSER_GATE,
    PAIR_INSTALLATION_CHECKS, UNATTENDED_PREREQUISITES, browser_evidence_gap,
)
from service1.clientflow_qualification_summary import LIVE_REQUIRED as LIVE_REQUIRED

SCHEMA_VERSION = 1
DENIED = (ValueError, RuntimeError, OSError)
# Explicit requirements, not optional warnings. Each missing producer must be
# connected to actual authenticated observations before it can ever pass.



def _entry(name, state, source, **details):
    return {"check": name, "state": state, "source": source, **details}


def _verify(name, source, function):
    try:
        details = function()
    except DENIED:
        # Never include exception text that may disclose credentials or paths.
        return _entry(name, "FAIL", source)
    return _entry(name, "PASS", source, **(details if isinstance(details, dict) else {}))


def _assert(condition):
    managed.require(condition is True, "Machine qualification dependency missing")


def _archive(registry, policy):
    archive = load_reference(registry)
    target = next((row for row in archive["verified"]
                   if row["snapshot"] == policy.target), None)
    managed.require(target is not None, "Exact archive reference missing")
    # This is a pinned historical observation, not a new GitHub download.
    return {"archive_workflow_run_id": archive["workflow_run_id"],
            "approval_run_id": target["approval_run_id"],
            "manifest_sha256": target["manifest_sha256"],
            "source_tree_sha256": target["source_tree_sha256"]}


def _recovery_policy(session, client_id, policy):
    """Retain the original incoming edge after a verified local return.

    The latest installation edge is still used for all live and release
    control checks. Only the historical recovery observer follows the
    independently verified machine cycle back to the original edge.
    """
    from service1 import clientflow_machine_install as machine
    from service1 import clientflow_machine_local_cycle as local
    if machine.fleet_scope(policy, client_id) is None or not local.is_reviewed(policy):
        return policy
    latest = managed.latest_order(session, client_id)
    rows = machine.installation_rows(session,
        target_id=policy.target["target_release_id"], client_id=client_id)
    managed.require(latest is not None and len(rows) == 3
        and latest.id == rows[-1].id
        and len({row.id for row in rows}) == 3
        and all(row.client_id == client_id and row.requested_by_user_id is None
                and row.state == "succeeded" and row.completed_at is not None
                for row in rows)
        and latest.state == "succeeded" and latest.completed_at is not None
        and managed.historical_order_policy(session, latest) == policy,
        "Exact local recovery observation history required")
    # This revalidates the original retry's authenticated parent, the exact
    # completed Server anchor, signed local closure and reinstall binding.
    # It does not create an order or infer a new recovery from a rollback.
    observed = machine.observe_existing_attempt(session,
        target_id=policy.target["target_release_id"], client_id=client_id)
    managed.require(observed is not None and observed.get("state") == "already_attempted"
        and observed.get("deployment_id") == latest.id
        and observed.get("deployment_state") == "succeeded",
        "Local recovery observation history is unverified")
    original = managed.historical_order_policy(session, rows[0])
    managed.require(original.target == policy.target
        and original.revision == policy.revision
        and original.enabled is False
        and policy in local.reviewed_policies(original,
            previous_release_id=original.source["target_release_id"]),
        "Original recovery edge differs from reviewed Server anchor")
    return original


def _recovery_check(session, client_id, policy):
    source = "credential_bound_recovery_journal"
    try:
        recovery_policy = _recovery_policy(session, client_id, policy)
        inventory = observe_recovery_inventory(session, client_id, recovery_policy)
    except DENIED:
        return _entry("authenticated_recovery", "FAIL", source)
    proofs = inventory["proofs"]
    # Rejection counts are diagnostic only. The existing authenticated
    # verifier remains the sole source of recovery PASS.
    diagnostics = {"candidate_count": inventory["candidate_count"],
                   "rejected_by_stage": inventory["rejected_by_stage"]}
    return _entry("authenticated_recovery", "PASS" if proofs else "FAIL", source,
                  recovery_inventory=diagnostics, **({"proofs": proofs} if proofs else {}))


def _inventory(database, client_id, policy):
    clients = database["clients"]
    selected = clients.get(client_id)
    _assert(database["database_snapshot_complete"] is True
            and not database["blockers"]
            and all(row["release_id"] is not None for row in clients.values())
            and selected is not None
            and selected["release_id"] == policy.target["target_release_id"]
            and selected["evidence"] == "durable_installation"
            and selected["online"] is True)
    return {"observed_client_count": len(clients)}


def observe_machine_qualification(session, client_id, *, expected_runtime_commit,
                                  store_verified, now=None, source_ci=None):
    """Call within the existing secure store lock and read-only transaction.

    The caller must pass the store-verifier result, not a request-body value.
    A report is an observation only, never a reusable promotion grant.
    """
    now = now or datetime.now(timezone.utc)
    managed.require(type(client_id) is int and client_id > 0, "Invalid test client")
    registry = managed.load_registry()
    database = collect_database(session, registry, now=now)
    return _observe_client(session, client_id, registry=registry, database=database,
        expected_runtime_commit=expected_runtime_commit, store_verified=store_verified,
        now=now, source_ci=source_ci, release_admin_reader=release_admin.reader(session))


def observe_fleet_qualification(session, client_ids, *, expected_runtime_commit,
                                store_verified, now=None, source_ci=None, include_snapshot=False):
    """One bounded inventory per consistent transaction, never a cached admission.

    The caller owns the read-only repeatable-read transaction and verified
    shared store lock. Every selected client still runs every individual gate.
    No request-provided inventory, cross-transaction cache, or PASS override.
    The runtime observer can consume the inventory and the lazy reader in
    this same transaction. Never serialize them into a qualification report.
    """
    from service1.clientflow_fleet_successor_planning import MAX_REVIEW_CLIENTS
    now = now or datetime.now(timezone.utc)
    managed.require(isinstance(client_ids, (list, tuple, set, frozenset))
                    and len(client_ids) <= MAX_REVIEW_CLIENTS
                    and all(type(cid) is int and cid > 0 for cid in client_ids)
                    and len(set(client_ids)) == len(client_ids),
                    "Invalid bounded qualification client scope")
    if not client_ids:
        return ([], None, None) if include_snapshot else []
    registry = managed.load_registry()
    database = collect_database(session, registry, now=now)
    read_release_admin = release_admin.reader(session)
    reports = [_observe_client(session, cid, registry=registry, database=database,
        expected_runtime_commit=expected_runtime_commit, store_verified=store_verified,
        now=now, source_ci=source_ci, release_admin_reader=read_release_admin) for cid in sorted(client_ids)]
    return (reports, database, read_release_admin) if include_snapshot else reports


def _evaluate_browser_pair(rows, *, client_id, policy, runtime, functional, windows):
    """Join independently verified journals from one client in this observation.

    Only _observe_client builds these rows and the transient child interval.
    An aggregate, a previous review or a submitted flag is never an input.
    Return both replacements together or retain the original independent states.
    """
    checks = {row["check"]: row for row in rows}
    coordinated, control, release = (checks[name] for name in
                                     (COORDINATED_GATE, CONTROL_ROOM_GATE, RELEASE_BROWSER_GATE))
    session_id = functional.get("session_id") if functional else None
    if (policy.enabled is not False or not session_id
            or set(windows) != {session_id} or not windows[session_id]
            or coordinated["state"] != "NOT_OBSERVED" or control["state"] != "NOT_OBSERVED"
            or coordinated["source"] != "authenticated_coordinated_machine_browser_and_rd_journal"
            or control["source"] != "authenticated_control_room_projection_only"
            or release["source"] != "authenticated_machine_release_surface_and_closed_order_journal"
            or any(checks[name]["state"] != "PASS" for name in
                   (*UNATTENDED_PREREQUISITES, RELEASE_BROWSER_GATE, *PAIR_INSTALLATION_CHECKS))):
        return rows
    viewer, room = coordinated.get("supporting_evidence"), control.get("supporting_evidence")
    if browser_evidence_gap(viewer, room) is not None:
        return rows
    local = room["local_browser"]
    release_proof = release["evidence"]
    machine = release_proof["machine_browser"]
    frames = checks["livestream_actual_frames_and_proportions"]["evidence"]
    boot = checks["live_domains_same_boot"]["evidence"]["boot_id"]
    # The independent marker exercise has its own generation. Only the
    # private reads must match the resumed generation, verified in observe().
    if (not boot or not functional.get("deployment_id") or not functional.get("credential_id")
            or any(proof.get("runtime_commit") != runtime or proof.get("boot_id") != boot
                   or proof.get("deployment_id") != functional["deployment_id"]
                   for proof in (functional, frames, machine, local))
            or any(proof.get("client_id") != client_id or proof.get("revision") != policy.revision
                   or proof.get("source_commit") != policy.target["source_commit"]
                   or proof.get("release_id") != policy.target["target_release_id"]
                   for proof in (machine, local))
            or not all(functional.get(key) is True for key in (
                "encrypted_bidirectional_transport_observed", "rdp_login_verified",
                "input_verified", "browser_pixels_verified", "physical_cleanup_verified"))
            or frames.get("configured_browser_surface_observed_after_marker") is not True
            or release_proof.get("shared_release_browser_surface_verified") is not True
            or release_proof.get("machine_order_history_verified") is not True
            or release_proof.get("human_order_receipt_used") is not False
            or local.get("rendered_before_viewer_expiry") is not True):
        return rows
    # Preserve the non-authorizing original receipts. Neither the projection
    # nor either browser result alone can satisfy a functional requirement.
    return [_entry(row["check"], "PASS", MACHINE_PAIR_SOURCES[row["check"]],
                   evidence=row["supporting_evidence"])
            if row["check"] in MACHINE_PAIR_SOURCES else row for row in rows]


def _observe_client(session, client_id, *, registry, database, expected_runtime_commit,
                    store_verified, now, source_ci, release_admin_reader=None):
    managed.require(type(client_id) is int and client_id > 0, "Invalid test client")
    from service1 import clientflow_machine_install as machine
    policy = machine.current_install_policy()
    if machine.fleet_scope(policy, client_id) is not None:
        # Use the actual installed order edge, never the global stable source
        # as a substitute for this client's chronological recovery evidence.
        try:
            latest = managed.latest_order(session, client_id)
            if latest is not None and latest.target_release_id == policy.target["target_release_id"]:
                historical = managed.historical_order_policy(session, latest)
                exact = machine.policy_for_order(historical)
                if exact in managed.active_policies() and exact.target == policy.target:
                    policy = exact
        except DENIED:
            pass  # independent checks below will deny missing historical proof
    # Do not silently substitute another release, a version string, or main
    # SHA for the immutable bundle source commit.
    managed.require(isinstance(expected_runtime_commit, str)
                    and len(expected_runtime_commit) == 40
                    and all(c in "0123456789abcdef" for c in expected_runtime_commit),
                    "Exact running server commit required")
    from service1.clientflow_closed_selection import require_observed_control
    checks = [
        _verify("closed_order_policy", "pinned_release_registry",
                lambda: _assert(policy.enabled is False)),
        _verify("exact_source_control_binding", "database_control_and_catalog",
                lambda: require_observed_control(session, policy)),
        _verify("release_security_policy", "central_release_security_policy",
                lambda: managed.require_transition_security(policy)),
        _verify("quiescent_release_authority", "database_authority_inventory",
                lambda: managed.require_quiescent_release_authority(session, now=now)),
        _verify("installation_and_recovery_interlocks", "runtime_interlocks",
                managed.require_managed_interlocks),
        _verify("retained_store_exact", "verified_locked_artifact_store",
                lambda: _assert(store_verified is True)),
        _verify("reviewed_archive_provenance", "pinned_independent_archive_reference",
                lambda: _archive(registry, policy)),
        _verify("client_inventory_complete", "durable_installation_inventory",
                lambda: _inventory(database, client_id, policy)),
        _verify("target_client_installation", "authenticated_installation_and_live_presence",
                lambda: managed.require_physical_target(session, client_id, policy)),
        _recovery_check(session, client_id, policy),
    ]
    live = observe_live_runtime(session, client_id, policy, now)
    checks.extend(live)
    # This supporting evidence can never satisfy the browser/frame requirement.
    isolated = live[0].get("evidence", {}).get("isolated_domains", [])
    publication = next((row.get("media_publication") for row in isolated
                        if row.get("domain") == "livestream" and row.get("state") == "PASS"), None)
    # No generic import/boolean setter: connect each trusted producer in
    # code. In particular neither CI nor a matching agent version is proof
    # of actual remote input, decoded pixels, or a terminal round-trip.
    if matches_source_observation(source_ci, policy.target["source_commit"]):
        checks.append(_entry("exact_release_source_ci", "PASS", "canonical_github_ci_attempt",
                             evidence=source_ci))
    else:
        checks.append(_entry("exact_release_source_ci", "NOT_OBSERVED", "canonical_github_ci_attempt"))
    try:
        reference = load_reference(registry)
        archive = next((row for row in reference["verified"] if row["snapshot"] == policy.target), None)
        managed.require(archive is not None, "Exact archive reference missing")
        cycles = observe_cycles(session, client_id, policy, archive)
        cycle_state = "NOT_OBSERVED"
    except DENIED:
        cycles = []
        cycle_state = "FAIL"
    # One independent journal read for the three exact functional gates.
    from service1 import clientflow_native_rdp_qualification as native_rdp
    rd_functional = None
    rd_failed = False
    rd_diagnostics = {"diagnostic": "rd_live_identity_pending"}
    if live[0].get("evidence", {}).get("boot_id"):
        try:
            rd_diagnostics = {}
            rd_functional = native_rdp.observe_functional(session,client_id,
                runtime_commit=expected_runtime_commit,now=now,diagnostics=rd_diagnostics)
        except native_rdp.DENIED:
            rd_failed = True
            rd_diagnostics = {"diagnostic": "rd_journal_invalid"}
    # The independently trusted runner receipt is reverified from the
    # server-owned journal. Its human login and machine key never authorize
    # deployment, and its read-only UI observations are not order receipts.
    from service1 import clientflow_operator_browser_receipt as operator_browser
    browser_receipt = None
    browser_receipt_failed = False
    if live[0].get("evidence", {}).get("boot_id"):
        try:
            browser_receipt = operator_browser.observe(session,client_id,
                runtime_commit=expected_runtime_commit,now=now)
        except operator_browser.DENIED:
            browser_receipt_failed = True
    # At most one verified v2 window from this client, session and observation.
    # No second RD history scan while evaluating the private browser pair.
    coordinated_windows = {}
    for name in FUNCTIONAL_REQUIRED[1:]:
        if name in {"selected_server_rollback", "selected_local_rollback", "forward_reinstall_after_selected_rollback"}:
            kind = {"selected_server_rollback": "server", "selected_local_rollback": "local"}.get(name)
            matches = [row for row in cycles if kind is None or row["installation_source"] == kind]
            checks.append(_entry(name, "PASS" if matches else cycle_state,
                "authenticated_closed_rollback_and_reinstall_journal", **({"proofs": matches} if matches else {})))
        elif name == "terminal_round_trip" and live[0].get("evidence", {}).get("boot_id"):
            from service1.clientflow_terminal_qualification import observe
            try:
                proof = observe(session, client_id, runtime_commit=expected_runtime_commit, now=now)
                checks.append(_entry(name, "PASS" if proof else "NOT_OBSERVED",
                    "authenticated_standard_pty_challenge", **({"evidence": proof} if proof else {})))
            except DENIED:
                checks.append(_entry(name, "FAIL", "authenticated_standard_pty_challenge"))
        elif name == "file_transfer_round_trip" and live[0].get("evidence", {}).get("boot_id"):
            from service1.clientflow_file_qualification import DENIED as FILE_DENIED, observe
            try:
                proof = observe(session, client_id, runtime_commit=expected_runtime_commit, now=now)
                checks.append(_entry(name, "PASS" if proof else "NOT_OBSERVED",
                    "authenticated_private_file_area_round_trip", **({"evidence": proof} if proof else {})))
            except FILE_DENIED:
                checks.append(_entry(name, "FAIL", "authenticated_private_file_area_round_trip"))
        elif name == "shout_out_round_trip" and live[0].get("evidence", {}).get("boot_id"):
            from service1.clientflow_visual_shout_qualification import DENIED as VISUAL_DENIED, observe as visual
            from service1.clientflow_shout_qualification import DENIED as SHOUT_DENIED, observe
            try:
                proof = visual(session,client_id,runtime_commit=expected_runtime_commit,now=now)
                if proof is not None:
                    checks.append(_entry(name,"PASS","authenticated_actual_compositor_shout_and_restored_browser_surface",
                        evidence=proof))
                else:
                    proof = observe(session, client_id, runtime_commit=expected_runtime_commit, now=now)
                    checks.append(_entry(name, "NOT_OBSERVED", "authenticated_operator_overlay_lifecycle_only",
                        **({"supporting_evidence": proof} if proof else {})))
            except (*VISUAL_DENIED,*SHOUT_DENIED):
                checks.append(_entry(name, "FAIL", "authenticated_visual_shout_qualification"))
        elif name in native_rdp.FUNCTIONAL_GATES and (rd_functional is not None or rd_failed):
            checks.append(_entry(name,"FAIL" if rd_failed else "PASS",
                "authenticated_native_rdp_browser_root_and_relay_journal",
                **({"evidence":rd_functional} if rd_functional is not None else {})))
        elif name == "remote_desktop_connect_and_login" and live[0].get("evidence", {}).get("boot_id"):
            from service1.clientflow_native_rdp_qualification import DENIED as RD_DENIED, observe
            try:
                proof = observe(session, client_id, runtime_commit=expected_runtime_commit, now=now)
                checks.append(_entry(name, "NOT_OBSERVED", "authenticated_native_rdp_transport_only",
                    **({"supporting_evidence": proof} if proof else {})))
            except RD_DENIED:
                checks.append(_entry(name, "FAIL", "authenticated_native_rdp_transport_only"))
        elif name == "current_boot_and_kiosk_content":
            evidence = live[1].get("evidence", {})
            document = evidence.get("browser_document")
            surface = document.get("surface") if isinstance(document, dict) else None
            # Actual software-rendered configured kiosk content; never claim
            # physical panel light or semantic correctness of an arbitrary URL.
            # Same-boot credential, current fullscreen, lockdown and applied
            # configuration must independently agree with the decoded surface.
            if (isinstance(surface, dict) and surface.get("browser_compositor_pixels_verified") is True
                    and all(live[i]["state"] == "PASS" for i in (0, 1, 2, 5))):
                checks.append(_entry(name, "PASS", "authenticated_exact_kiosk_browser_compositor_surface",
                    evidence=document))
            else:
                checks.append(_entry(name, "NOT_OBSERVED",
                    "authenticated_current_kiosk_document_and_paint_only" if document else "no_authenticated_functional_producer",
                    **({"supporting_evidence": document} if document else {})))
        elif name == "livestream_actual_frames_and_proportions" and live[0].get("evidence",{}).get("boot_id"):
            from service1.clientflow_livestream_browser_qualification import DENIED as LS_DENIED, observe
            try:
                proof=observe(session,client_id,runtime_commit=expected_runtime_commit,now=now)
                # Advancing nonuniform decoded frames prove playback, not the
                # expected compositor surface. Do not award the release gate
                # until an independently bound visual challenge is observed.
                if (proof and all(proof.get(key) is True for key in
                        ("actual_browser_frames_verified","native_proportions_verified",
                         "nonuniform_browser_frames_verified","expected_content_verified"))):
                    checks.append(_entry(name,"PASS","authenticated_expected_published_media_browser_content",evidence=proof))
                elif proof:
                    checks.append(_entry(name,"NOT_OBSERVED","authenticated_decoded_content_without_expected_marker",
                        supporting_evidence=proof))
                else:
                    checks.append(_entry(name,"NOT_OBSERVED","server_media_publication_only",
                        **({"supporting_evidence":publication} if publication is not None else {})))
            except LS_DENIED:
                checks.append(_entry(name,"FAIL","authenticated_actual_published_media_browser_frames"))
        elif name == "livestream_actual_frames_and_proportions" and publication is not None:
            checks.append(_entry(name,"NOT_OBSERVED","server_media_publication_only",supporting_evidence=publication))
        elif name == "livestream_tab_visibility_and_concurrent_remote_desktop" and rd_functional is not None:
            if browser_receipt_failed:
                checks.append(_entry(name,"FAIL","trusted_live_operator_browser_journal"))
                continue
            if (browser_receipt is not None
                    and browser_receipt["deployment_id"]==rd_functional["deployment_id"]
                    and browser_receipt["boot_id"]==rd_functional["boot_id"]
                    and browser_receipt["runtime_commit"]==rd_functional["runtime_commit"]
                    and all(browser_receipt[k] is True for k in ("trusted_browser_receipt_verified",
                        "actual_browser_playback_and_tab_visibility_verified","concurrent_ordinary_native_rd_verified"))):
                checks.append(_entry(name,"PASS","trusted_live_operator_browser_and_functional_rd_journal",
                                     evidence=browser_receipt))
                continue
            from service1 import clientflow_coordinated_viewer as coordinated
            from service1 import clientflow_qualification_media_overlap as overlap
            try:
                local=coordinated.observe_browser_receipt(session,client_id,rd_functional,windows=coordinated_windows,
                    runtime_commit=expected_runtime_commit,now=now)
                if local is not None:
                    # An isolated machine exercise is not the independent
                    # ordinary operator UI receipt required by this gate.
                    checks.append(_entry(name,"NOT_OBSERVED",
                        "authenticated_coordinated_machine_browser_and_rd_journal",
                        supporting_evidence=local))
                    continue
                proof = overlap.observe(session, client_id, rd_functional,
                    runtime_commit=expected_runtime_commit, now=now)
                checks.append(_entry(name, "NOT_OBSERVED",
                    "authenticated_concurrent_media_publication_only",
                    **({"supporting_evidence": proof} if proof else {})))
            except overlap.DENIED:
                checks.append(_entry(name, "FAIL", "authenticated_concurrent_media_publication_only"))
        elif name == "calendar_scheduled_sleep_wake_reboot":
            calendar = live[0].get("evidence", {}).get("calendar_qualification", {})
            state = calendar.get("state", "NOT_OBSERVED")
            proof = calendar.get("evidence")
            # The live observer is the only Calendar producer; no operator
            # attestation, arbitrary payload flag or CI substitution.
            if live[0]["state"] != "PASS" or state not in {"PASS", "FAIL", "NOT_OBSERVED"}:
                state = "NOT_OBSERVED"
            if state == "PASS" and not isinstance(proof, dict):
                state = "NOT_OBSERVED"
            diagnostic = calendar.get("diagnostic")
            details = {"evidence": proof} if state == "PASS" else {}
            if isinstance(diagnostic, str) and CALENDAR_DIAGNOSTIC_STATES.get(diagnostic) == state:
                details["diagnostic"] = diagnostic
            checks.append(_entry(name, state, "authenticated_calendar_sleep_reboot_and_restored_kiosk",
                **details))
        elif name == "browser_release_administration" and release_admin_reader is not None and (
                live[0].get("evidence", {}).get("boot_id") and all(
                    row["state"] == "PASS" for row in checks[:9])):
            try:
                from service1.clientflow_qualification_installation import resolve
                epoch, exact_policy = resolve(session, client_id)
                managed.require(exact_policy == policy, "Release administration epoch differs")
                proof = release_admin.compare_projection(release_admin_reader(), policy,
                    client_id=client_id, completed_at=epoch.completed_at, now=now)
                same_browser = (proof and browser_receipt and
                    browser_receipt.get("trusted_browser_receipt_verified") is True
                    and browser_receipt.get("release_administration_rendered_values_verified") is True
                    and browser_receipt.get("release_administration_read_only_refresh_verified") is True
                    and browser_receipt.get("deployment_id")==epoch.id
                    and browser_receipt.get("boot_id")==live[0]["evidence"]["boot_id"]
                    and browser_receipt.get("runtime_commit")==expected_runtime_commit)
                if browser_receipt_failed:
                    checks.append(_entry(name,"FAIL","trusted_live_operator_browser_journal"))
                elif (same_browser and browser_receipt.get("browser_order_receipt_verified") is True
                      and proof.get("closed_release_projection_verified") is True
                      and proof.get("installed_version_projection_verified") is True
                      and {row["installation_source"] for row in cycles}=={"server","local"}):
                    checks.append(_entry(name,"PASS","trusted_browser_historical_receipt_recovery_and_authenticated_current_cycles",
                        evidence={"projection":proof,"browser":browser_receipt}))
                else:
                    # Independent reviewed machine exercise: do not infer
                    # ordinary human login or human order-receipt recovery.
                    machine_proof = None
                    if proof and {row["installation_source"] for row in cycles} == {"server","local"}:
                        from service1 import clientflow_machine_browser_read_receipt as machine_browser
                        machine_receipt = machine_browser.observe(session, client_id,
                            runtime_commit=expected_runtime_commit, now=now)
                        machine_proof = release_admin.machine_browser_proof(machine_receipt, proof, cycles,
                            client_id=client_id, epoch=epoch, policy=policy,
                            boot=live[0]["evidence"]["boot_id"], runtime_commit=expected_runtime_commit)
                    if machine_proof is not None:
                        checks.append(_entry(name, "PASS",
                            "authenticated_machine_release_surface_and_closed_order_journal",
                            evidence=machine_proof))
                    else:
                        support={"projection":proof,"browser":browser_receipt} if same_browser else proof
                        checks.append(_entry(name, "NOT_OBSERVED",
                            "authenticated_installation_release_administration_projection_only",
                            **({"supporting_evidence": support} if support else {})))
            except release_admin.DENIED:
                checks.append(_entry(name, "FAIL", "authenticated_installation_release_administration_projection_only"))
        elif name == "system_network_diagnostics_configuration_updates" and all(row["state"]=="PASS" for row in live):
            from scripts.clientflow_qualification_control_room import observe as observe_control_room
            from scripts.clientflow_qualification_live_runtime import DENIED as CONTROL_ROOM_DENIED
            try:
                latest=managed.latest_order(session,client_id)
                managed.require(latest is not None and latest.completed_at is not None,
                                "Control Room installation missing")
                proof=observe_control_room(session,client_id,policy,now=now,
                    completed_at=latest.completed_at,boot=live[0]["evidence"]["boot_id"])
                if browser_receipt_failed:
                    checks.append(_entry(name,"FAIL","trusted_live_operator_browser_journal"))
                elif (proof and browser_receipt
                      and browser_receipt.get("deployment_id")==latest.id
                      and browser_receipt.get("boot_id")==live[0]["evidence"]["boot_id"]
                      and browser_receipt.get("runtime_commit")==expected_runtime_commit
                      and all(browser_receipt.get(k) is True for k in (
                          "trusted_browser_receipt_verified","control_room_rendered_values_verified",
                          "control_room_automatic_refresh_verified"))
                      and all(proof.get(k) is True for k in (
                          "system_projection_verified","network_projection_verified",
                          "diagnostics_projection_verified","configuration_projection_verified",
                          "update_inventory_projection_verified"))):
                    checks.append(_entry(name,"PASS","trusted_live_control_room_rendering_and_current_runtime",
                        evidence={"projection":proof,"browser":browser_receipt}))
                else:
                    # Revalidate after retirement. Keep the independent
                    # projection pending until the paired evaluation below.
                    from service1 import clientflow_local_control_room_transport as local_control
                    local_browser = None
                    if proof:
                        try:
                            local_browser = local_control.observe(session, client_id,
                                runtime_commit=expected_runtime_commit, now=now,
                                functional=rd_functional, windows=coordinated_windows)
                        except (ValueError, RuntimeError, OSError, TypeError, KeyError, AttributeError):
                            checks.append(_entry(name,"FAIL","authenticated_local_control_room_journal"))
                            continue
                        if local_browser is not None:
                            if (not isinstance(local_browser,dict)
                                    or local_browser.get("client_id")!=client_id
                                    or local_browser.get("deployment_id")!=latest.id
                                    or local_browser.get("boot_id")!=live[0]["evidence"]["boot_id"]
                                    or local_browser.get("runtime_commit")!=expected_runtime_commit
                                    or local_browser.get("release_id")!=policy.target["target_release_id"]
                                    or local_browser.get("source_commit")!=policy.target["source_commit"]
                                    or local_browser.get("revision")!=policy.revision
                                    or not all(local_browser.get(k) is True for k in (
                                        "local_control_read_pair_reverified","local_control_worker_result_reverified",
                                        "exact_projection_digests_verified","media_history_reverified"))
                                    or not all(local_browser.get(k) is False for k in (
                                        "browser_qualification","physical_qualification",
                                        "promotion_authorized","deployment_authorized"))):
                                checks.append(_entry(name,"FAIL","authenticated_local_control_room_journal"))
                                continue
                    support = {"projection":proof,"local_browser":local_browser} if local_browser else proof
                    checks.append(_entry(name,"NOT_OBSERVED","authenticated_control_room_projection_only",
                        **({"supporting_evidence":support} if support else {})))
            except CONTROL_ROOM_DENIED:
                checks.append(_entry(name,"FAIL","authenticated_control_room_projection_only"))
        else:
            checks.append(_entry(name, "NOT_OBSERVED", "no_authenticated_functional_producer"))
    # A diagnostic never changes the independently evaluated gate state.
    from service1.clientflow_qualification_summary import RD_GATE, RD_DIAGNOSTIC_STATES
    rd_row = next(row for row in checks if row["check"] == RD_GATE)
    rd_reason = rd_diagnostics.get("diagnostic")
    if rd_reason in RD_DIAGNOSTIC_STATES and RD_DIAGNOSTIC_STATES[rd_reason] == rd_row["state"]:
        rd_row["diagnostic"] = rd_reason
    managed.require(tuple(row["check"] for row in checks) == MACHINE_REQUIRED + FUNCTIONAL_REQUIRED,
                    "Machine qualification coverage differs")
    if browser_receipt is None and not browser_receipt_failed and coordinated_windows:
        checks = _evaluate_browser_pair(checks, client_id=client_id, policy=policy,
            runtime=expected_runtime_commit, functional=rd_functional, windows=coordinated_windows)
    blockers = [row["check"] for row in checks if row["state"] != "PASS"]
    report = {
        "schema_version": SCHEMA_VERSION,
        "mode": "read_only_general_release_machine_qualification",
        "client_id": client_id,
        "observed_at": now.isoformat(),
        "runtime_commit": expected_runtime_commit,
        "release": dict(policy.target),
        "policy_revision": policy.revision,
        "checks": checks,
        "blockers": blockers,
        "technical_checks_passed": not any(
            row["state"] != "PASS" for row in checks if row["check"] in MACHINE_REQUIRED),
        "all_required_checks_passed": not blockers,
        "human_attestation_created": False,
        "promotion_authorized": False,
        "deployment_authorized": False,
        "rotation_authorized": False,
        "deletion_authorized": False,
    }
    # Reproducible digest of this observation for diagnostics, not a signature.
    report["observation_sha256"] = hashlib.sha256(json.dumps(
        report, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
        allow_nan=False).encode("ascii")).hexdigest()
    return report
