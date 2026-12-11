from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


def test_shared_activity_model_is_narrow_and_domain_neutral():
    model = read("service1/client_activity_models.py")
    service = read("service1/client_activity.py")
    assert '__tablename__ = "client_activity_lease"' in model
    assert "terminal" in model
    assert "remote_desktop" in model
    assert "livestream_v2" not in service
    assert "request_start" not in service
    assert "request_stop" not in service
    assert 'ACTIVITY_DOMAINS = frozenset({"terminal", "remote_desktop"})' in service
    assert 'CLIENT_ACTIVITY_LEASE_SECONDS", "60"' in service
    assert 'CLIENT_ACTIVITY_RENEW_SECONDS", "15"' in service
    assert 'CLIENT_ACTIVITY_RETENTION_SECONDS", "3600"' in service
    assert "def prune_old_activity_leases(" in service
    assert "def active_livestream_activity_client_ids(" in service


def test_terminal_and_remote_desktop_publish_only_their_own_browser_presence():
    terminal = read("service1/routers/terminal.py")
    remote = read("service1/routers/remote_desktop_v2.py")
    assert "maintain_activity_lease" in terminal
    assert 'domain="terminal"' in terminal
    assert "end_activity_lease" in terminal
    assert "maintain_activity_lease" in remote
    assert 'domain="remote_desktop"' in remote
    assert "end_activity_lease" in remote
    assert "request_start" not in terminal
    assert "request_start" not in remote


def test_only_livestream_viewer_can_start_or_hold_hls():
    source = read("service1/livestream_v2.py")
    start = source.index("def reconcile_viewer_lifecycle(")
    end = source.index("def reconcile_all_viewer_lifecycles(", start)
    block = source[start:end]
    assert "if active_viewers > 0:" in block
    assert 'source="viewer_reconcile"' in block
    assert "if generation is None:" in block
    assert "request_start(" in block
    assert "active_livestream_activity" not in block
    assert "client_activity_reconcile" not in block
    assert "last_livestream_activity_ended_at" not in block


def test_support_only_clients_are_not_sweeper_candidates_for_start():
    source = read("service1/livestream_v2.py")
    start = source.index("def reconcile_all_viewer_lifecycles(")
    end = source.index("def _sweeper_loop(", start)
    block = source[start:end]
    assert "steady_presence_client_ids = _active_viewer_client_ids(session, now=now, desktop_due=desktop_due)" in block
    assert "candidate_ids = active_generation_client_ids | steady_presence_client_ids | desktop_due" in block
    helper = source[source.index("def _active_viewer_client_ids("):start]
    assert "desktop_due.add(cid)" in helper
    assert "LivestreamV2Viewer.ended_at.is_(None)" in helper
    assert "deadline = deadlines.get(_viewer_key(row))" in helper
    assert "and client_id not in desktop_due" in block
    assert "active_livestream_activity_client_ids" not in block


def test_sweeper_fast_path_only_skips_active_generation_with_live_presence():
    source = read("service1/livestream_v2.py")
    helper_start = source.index("def _active_viewer_client_ids(")
    lifecycle_start = source.index("def reconcile_all_viewer_lifecycles(", helper_start)
    helper = source[helper_start:lifecycle_start]
    end = source.index("def _sweeper_loop(", lifecycle_start)
    block = source[lifecycle_start:end]

    assert "select(LivestreamV2Viewer).where(LivestreamV2Viewer.ended_at.is_(None))" in helper
    assert "if row.last_seen_at < cutoff:" in helper
    assert 'row.end_reason = "lease_expired"' in helper
    assert "stopping_generation_client_ids" in block
    assert 'if state == "stopping"' in block
    assert "if client_id in stopping_generation_client_ids:" in block
    assert "client_id in active_generation_client_ids" in block
    assert "client_id in steady_presence_client_ids" in block
    assert "reconcile_viewer_lifecycle(session, client_id)" in block


def test_recovery_and_stale_media_require_an_actual_livestream_viewer():
    source = read("service1/livestream_v2.py")
    assert 'source="viewer_returned_during_recovery"' in source
    assert "active_livestream_activity_count" not in source
    assert '"client_activity_returned_during_recovery"' not in source
    stale_start = source.index("def maybe_recover_stale_media(")
    stale_end = source.index("def reconcile_viewer_lifecycle(", stale_start)
    stale = source[stale_start:stale_end]
    assert "if active_viewer_count(session, client_id) == 0:" in stale


def test_viewer_departure_retains_30_second_stop_grace():
    source = read("service1/livestream_v2.py")
    start = source.index("def reconcile_viewer_lifecycle(")
    end = source.index("def reconcile_all_viewer_lifecycles(", start)
    block = source[start:end]
    assert "last_viewer_ended" in block
    assert (
        "absent_since = last_viewer_ended.ended_at if last_viewer_ended is not None "
        "else generation.created_at"
    ) in block
    assert "last_viewer_ended.end_reason in DESKTOP_IMMEDIATE_STOP_REASONS" in block
    assert "if not deadline_stop and now - absent_since < timedelta(seconds=VIEWER_STOP_GRACE_SECONDS):" in block
    assert 'request_stop(session, client_id, source="viewer_grace_expired")' in block
    assert "last_activity_ended" not in block


def test_support_presence_is_still_domain_audited_without_waking_stream():
    service = read("service1/client_activity.py")
    assert "maintain_activity_lease" in service
    assert "touch_activity_lease" in service
    assert "end_activity_lease" in service
    assert "notify_lifecycle_change" not in service


def test_control_room_livestream_ui_contract_kept_intact():
    """Support transport separation must not gate or rewrite the approved viewer UI."""
    page = read("../frontend/src/pages/clientdetailspage/ClientDetailsPage.jsx")
    livestream = read(
        "../frontend/src/pages/clientdetailspage/ClientDetailsLivestreamSection.jsx"
    )
    assert '<ClientDetailsLivestreamSection' in page
    assert '<Suspense fallback={<SectionLoadingFallback label="Indlæser livestream…" />}>' in page
    assert 'showLivestream' not in page
    assert 'livestreamClientId' not in page
    assert 'const VIEWER_HEARTBEAT_MS = 25_000;' in livestream
    assert '/viewer-heartbeat' in livestream
    assert 'const mobileViewerActive = !isTouchHandset || mobileSession.isActive;' in livestream
    assert 'sendLeaveOnce("client_details_livestream_unmount")' in livestream


def test_step_47a_migration_and_schema_contract_are_reviewed():
    migration = read("migrations/versions/20260818_47a_client_activity_lease.py")
    contract = read("scripts/display_schema_contract.py")
    runner = read("scripts/run_migrations.py")
    assert 'revision = "20260818_47a_client_activity"' in migration
    assert 'down_revision = "20260817_46a_remote_desktop_v2"' in migration
    assert '"client_activity_lease"' in migration
    assert 'EXPECTED_HEAD_REVISION = "20260818_47a_client_activity"' in contract
    assert 'REVIEWED_CLIENT_ACTIVITY_REVISION = "20260818_47a_client_activity"' in runner
    assert "_without_client_activity_schema" in runner
