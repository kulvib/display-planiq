from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
import uuid

import pytest
from sqlalchemy import event
from sqlmodel import SQLModel, Session, create_engine, select

from service1.client_domain_models import (
    ClientCommand,
    ClientDomainCredential,
    ClientDomainStatus,
    DisplayDesiredConfiguration,
)
from service1.models import Client, utcnow
from service1.routers import clients as clients_router


PROJECTION_FIELDS = (
    "kiosk_url",
    "browser_refresh_interval_sec",
    "chrome_status",
    "chrome_color",
    "chrome_last_updated",
    "chrome_running",
    "browser_requested",
    "chrome_step",
    "browser_countdown",
    "display_power",
    "service_calendar_status",
    "pending_chrome_action",
    "pending_chrome_action_source",
    "pending_reboot",
    "pending_shutdown",
    "state",
    "last_power_event",
    "last_power_event_at",
    "last_power_event_source",
    "last_reboot_started_at",
    "last_shutdown_started_at",
    "pending_os_update",
    "ubuntu_update_status",
    "ubuntu_update_step",
    "ubuntu_update_message",
    "ubuntu_update_error",
    "ubuntu_update_started_at",
    "ubuntu_update_updated_at",
    "ubuntu_update_finished_at",
    "ubuntu_update_progress",
    "ubuntu_update_package_count",
    "ubuntu_update_reboot_required",
    "local_management_action",
    "local_management_request_id",
    "local_management_desired_hostname",
    "local_management_status",
    "local_management_message",
    "local_management_requested_at",
    "local_management_started_at",
    "local_management_finished_at",
    "local_management_error",
)


def _command(
    *,
    client_id: int,
    domain: str,
    command_type: str,
    requested_at,
    status: str,
    payload: dict | None = None,
    result: dict | None = None,
    command_id: str | None = None,
) -> ClientCommand:
    completed_at = requested_at + timedelta(seconds=5) if status in {"succeeded", "failed", "expired", "cancelled"} else None
    claimed_at = requested_at + timedelta(seconds=1) if status in {"claimed", "succeeded", "failed"} else None
    return ClientCommand(
        id=command_id or str(uuid.uuid4()),
        client_id=client_id,
        domain=domain,
        command_type=command_type,
        payload=dict(payload or {}),
        idempotency_key=f"test:{uuid.uuid4()}",
        requested_at=requested_at,
        available_at=requested_at,
        expires_at=requested_at + timedelta(hours=1),
        status=status,
        claimed_at=claimed_at,
        completed_at=completed_at,
        result=result,
    )


def _seed(engine, count: int) -> None:
    now = utcnow()
    with Session(engine) as session:
        for index in range(count):
            client = Client(name=f"perf-{index:03d}", status="approved", sort_order=index)
            session.add(client)
            session.flush()
            client_id = int(client.id)

            for domain in ("status", "display", "system"):
                credential_id = str(uuid.uuid4())
                session.add(
                    ClientDomainCredential(
                        id=credential_id,
                        client_id=client_id,
                        domain=domain,
                        secret_hash="hash",
                        created_at=now,
                    )
                )
                payload: dict = {}
                boot_id = None
                if domain == "status":
                    boot_id = f"boot-{index}"
                    payload = {
                        "system_timezone": "Europe/Copenhagen",
                        "ntp_enabled": True,
                        "ntp_synchronized": True,
                    }
                elif domain == "display":
                    payload = {
                        "runtime": {
                            "state": "running",
                            "browser_requested": True,
                            "updated_at": now.timestamp(),
                        },
                        "display_power": {"state": "on", "updated_at": now.timestamp()},
                        "calendar": {"state": "running", "updated_at": now.timestamp()},
                    }
                elif domain == "system":
                    stamp = now.isoformat()
                    payload = {
                        "ubuntu_update_inventory": {
                            "schema_version": 1, "state": "known",
                            "checked_at": stamp, "index_checked_at": stamp,
                            "update_count": 69, "error": None,
                        },
                        "firmware": {
                            "supported": True, "checked_at": stamp,
                            "update_count": 0, "update_available": False, "error": None,
                        },
                    }
                session.add(
                    ClientDomainStatus(
                        id=str(uuid.uuid4()),
                        client_id=client_id,
                        domain=domain,
                        schema_version=1,
                        observed_state="online",
                        status_payload=payload,
                        agent_version="1.3.21",
                        boot_id=boot_id,
                        credential_id=credential_id,
                        reported_at=now,
                    )
                )

            session.add(
                DisplayDesiredConfiguration(
                    client_id=client_id,
                    revision=3,
                    kiosk_url=f"https://example.invalid/{index}",
                    browser_refresh_interval_sec=900,
                    updated_at=now,
                )
            )
            session.add(
                _command(
                    client_id=client_id,
                    domain="display",
                    command_type="start_browser",
                    requested_at=now - timedelta(seconds=10),
                    status="queued",
                )
            )

            # Older rows prove that the batch loader selects the same latest
            # command as the original per-client ORDER BY ... DESC path.
            session.add(
                _command(
                    client_id=client_id,
                    domain="system",
                    command_type="shutdown",
                    requested_at=now - timedelta(minutes=10),
                    status="succeeded",
                    payload={"requested_boot_id": f"boot-old-{index}", "source": "system_command"},
                )
            )
            session.add(
                _command(
                    client_id=client_id,
                    domain="system",
                    command_type="reboot",
                    requested_at=now - timedelta(minutes=3),
                    status="claimed",
                    payload={"requested_boot_id": f"boot-{index}", "source": "system_command"},
                )
            )
            session.add(
                _command(
                    client_id=client_id,
                    domain="system",
                    command_type="update_os",
                    requested_at=now - timedelta(minutes=8),
                    status="failed",
                )
            )
            session.add(
                _command(
                    client_id=client_id,
                    domain="system",
                    command_type="update_os",
                    requested_at=now - timedelta(minutes=2),
                    status="succeeded",
                    result={"output": "CLIENTFLOW_REBOOT_REQUIRED=1"},
                )
            )
            session.add(
                _command(
                    client_id=client_id,
                    domain="system",
                    command_type="change_password",
                    requested_at=now - timedelta(minutes=9),
                    status="succeeded",
                )
            )
            session.add(
                _command(
                    client_id=client_id,
                    domain="system",
                    command_type="change_hostname",
                    requested_at=now - timedelta(minutes=1),
                    status="queued",
                    payload={"hostname": f"host-{index}", "client_name": f"perf-{index:03d}"},
                )
            )
        session.commit()


def _snapshot(client: Client) -> dict:
    return {field: getattr(client, field, None) for field in PROJECTION_FIELDS}


@pytest.mark.parametrize("client_count", [1, 10, 50, 100])
def test_clients_list_projection_query_count_is_constant(client_count: int) -> None:
    engine = create_engine("sqlite:///:memory:")
    SQLModel.metadata.create_all(engine)
    _seed(engine, client_count)

    select_count = 0

    def count_selects(_conn, _cursor, statement, _parameters, _context, _executemany):
        nonlocal select_count
        if statement.lstrip().upper().startswith("SELECT"):
            select_count += 1

    event.listen(engine, "before_cursor_execute", count_selects)
    try:
        with Session(engine) as session:
            result = clients_router.get_clients(
                session=session,
                user=SimpleNamespace(is_superadmin=True),
            )
            assert len(result) == client_count
    finally:
        event.remove(engine, "before_cursor_execute", count_selects)

    # 1 client-list query + 1 joined presence/credential query +
    # 2 Display batch queries + 1 latest-System-command window query.
    # This must not grow with N.
    assert select_count == 5


def test_batched_client_list_projection_matches_single_client_projection() -> None:
    engine = create_engine("sqlite:///:memory:")
    SQLModel.metadata.create_all(engine)
    _seed(engine, 4)

    with Session(engine) as session:
        batched = session.exec(select(Client).order_by(Client.id)).all()
        clients_router._prepare_clients_read(session, batched)
        batched_snapshot = {int(client.id): _snapshot(client) for client in batched}

    with Session(engine) as session:
        singles = session.exec(select(Client).order_by(Client.id)).all()
        single_snapshot = {}
        for client in singles:
            clients_router._prepare_full_client_read(session, client)
            single_snapshot[int(client.id)] = _snapshot(client)

    assert batched_snapshot == single_snapshot


@pytest.mark.parametrize("seed_count", [1, 10, 50, 100])
def test_chrome_status_projection_query_count_is_constant(seed_count: int) -> None:
    engine = create_engine("sqlite:///:memory:")
    SQLModel.metadata.create_all(engine)
    _seed(engine, seed_count)

    select_count = 0

    def count_selects(_conn, _cursor, statement, _parameters, _context, _executemany):
        nonlocal select_count
        if statement.lstrip().upper().startswith("SELECT"):
            select_count += 1

    event.listen(engine, "before_cursor_execute", count_selects)
    try:
        with Session(engine) as session:
            payload = clients_router.get_chrome_status(
                1,
                session=session,
                user=SimpleNamespace(is_superadmin=True),
            )
            assert payload["client_id"] == 1
            assert payload["ubuntu_update_inventory"]["state"] == "known"
            assert payload["ubuntu_update_inventory"]["update_count"] == 69
            assert payload["ubuntu_updates_available"] == 69
            assert payload["firmware"]["update_count"] == 0
            assert payload["firmware"]["stale"] is False
            assert payload["presence"]["status"]["domain"] == "status"
            assert payload["browser_requested"] is True
            assert payload["pending_reboot"] is True
            assert payload["pending_os_update"] is False
            # The seed intentionally leaves the newest local-management
            # command queued. The hot read must surface that canonical System
            # projection rather than the persisted legacy-ready defaults.
            assert payload["local_management_action"] == "hostname"
            assert payload["local_management_desired_hostname"] == "host-0"
            assert payload["local_management_status"] == "pending"
            assert payload["local_management_message"] == "Afventer System-agent: Lokalt hostname ændres"
            assert payload["name"] == "perf-000"
            assert "kiosk_url" in payload
            assert "browser_refresh_interval_sec" in payload
            assert "service_clientflow_status" in payload
            assert "last_boot_id" in payload
            assert "livestream_last_error" in payload
    finally:
        event.remove(engine, "before_cursor_execute", count_selects)

    # 1 joined Client/presence/credential query + 2 Display batch queries +
    # 1 latest-System-command window query. The detail hot poll must not grow
    # with the number of clients present in the database.
    assert select_count == 4


@pytest.mark.parametrize("seed_count", [1, 10, 50, 100])
def test_single_client_detail_query_count_is_constant(seed_count: int) -> None:
    engine = create_engine("sqlite:///:memory:")
    SQLModel.metadata.create_all(engine)
    _seed(engine, seed_count)

    select_count = 0

    def count_selects(_conn, _cursor, statement, _parameters, _context, _executemany):
        nonlocal select_count
        if statement.lstrip().upper().startswith("SELECT"):
            select_count += 1

    event.listen(engine, "before_cursor_execute", count_selects)
    try:
        with Session(engine) as session:
            result = clients_router.get_client(
                1,
                session=session,
                user=SimpleNamespace(is_superadmin=True),
            )
            assert result.id == 1
            assert result.presence["status"]["domain"] == "status"
            assert result.browser_requested is True
            assert result.local_management_status == "pending"
    finally:
        event.remove(engine, "before_cursor_execute", count_selects)

    # Initial/manual full detail reads share the same joined base evidence and
    # bounded Display/System projection as the hot path.
    assert select_count == 4


# Protect the 24/7 fleet architecture at the 1,000-client planning scenario.
# The query budget stays at five SELECTs; this does not claim that the current
# Render/Neon instance can serve 1,000 concurrently connected clients.
@pytest.mark.parametrize("client_count", [1, 10, 50, 100, 1000])
def test_control_room_summary_query_count_is_constant_and_payload_is_narrow(client_count: int) -> None:
    engine = create_engine("sqlite:///:memory:")
    SQLModel.metadata.create_all(engine)
    _seed(engine, client_count)

    select_count = 0

    def count_selects(_conn, _cursor, statement, _parameters, _context, _executemany):
        nonlocal select_count
        if statement.lstrip().upper().startswith("SELECT"):
            select_count += 1

    event.listen(engine, "before_cursor_execute", count_selects)
    try:
        with Session(engine) as session:
            result = clients_router.get_control_room_clients(
                session=session,
                user=SimpleNamespace(is_superadmin=True, role="superadmin"),
            )
            assert len(result) == client_count
            if result:
                payload = clients_router.ClientControlRoomListRead.model_validate(result[0]).model_dump()
                assert payload["id"] == 1
                assert "presence" in payload
                assert "pending_chrome_action" in payload
                assert "kiosk_url" not in payload
                assert "ubuntu_update_status" not in payload
    finally:
        event.remove(engine, "before_cursor_execute", count_selects)

    # Same canonical five-query list projection; only response width changes.
    assert select_count == 5


def test_hot_inventory_clears_stale_and_missing_authoritative_measurements():
    engine = create_engine("sqlite:///:memory:")
    SQLModel.metadata.create_all(engine)
    _seed(engine, 1)
    with Session(engine) as session:
        system = session.exec(select(ClientDomainStatus).where(
            ClientDomainStatus.client_id == 1,
            ClientDomainStatus.domain == "system",
        )).one()
        payload = dict(system.status_payload)
        ubuntu = dict(payload["ubuntu_update_inventory"])
        ubuntu["checked_at"] = (utcnow() - timedelta(hours=2)).isoformat()
        payload["ubuntu_update_inventory"] = ubuntu
        firmware = dict(payload["firmware"])
        firmware["checked_at"] = (utcnow() - timedelta(hours=8)).isoformat()
        payload["firmware"] = firmware
        system.status_payload = payload
        session.add(system)
        session.commit()
        user = SimpleNamespace(is_superadmin=True)
        hot = clients_router.get_chrome_status(1, session=session, user=user)
        assert hot["ubuntu_update_inventory"]["state"] == "stale"
        assert hot["ubuntu_updates_available"] is None
        assert hot["firmware"]["stale"] is True
        system.status_payload = {}
        session.add(system)
        session.commit()
        hot = clients_router.get_chrome_status(1, session=session, user=user)
        assert hot["ubuntu_update_inventory"] is None
        assert hot["ubuntu_updates_available"] is None
        assert hot["firmware"] is None


def test_livestream_diagnostics_is_read_only_scoped_and_generation_bound():
    from fastapi import HTTPException, Response
    from service1.livestream_v2_models import LivestreamV2Generation, LivestreamV2AgentStatus

    engine = create_engine("sqlite:///:memory:")
    SQLModel.metadata.create_all(engine)
    _seed(engine, 2)
    now = utcnow()
    generation_id = str(uuid.uuid4())
    with Session(engine) as session:
        generation = LivestreamV2Generation(
            id=generation_id, client_id=1, state="running", requested_action="start",
            created_at=now, last_upload_at=now, last_manifest_at=now, last_sequence=25,
        )
        agent = LivestreamV2AgentStatus(
            client_id=1, observed_state="online", agent_version="1.4.0", updated_at=now,
            status_payload={"producer": {"generation_id": generation_id, "state": "running", "pid": 42, "secret": "not-public"}},
        )
        session.add(generation)
        session.add(agent)
        session.commit()
        user = SimpleNamespace(is_superadmin=True)
        response = Response()
        result = clients_router.get_livestream_diagnostics(1, response, session=session, user=user)
        assert result["producer_state"] == "running"
        assert result["media_recent"] is True
        assert result["last_sequence"] == 25
        assert "not-public" not in str(result)
        assert response.headers["Cache-Control"] == "no-store, max-age=0"
        assert clients_router.get_livestream_diagnostics(2, Response(), session=session, user=user)["producer_state"] is None
        with pytest.raises(HTTPException) as exc:
            clients_router.get_livestream_diagnostics(1, Response(), session=session, user=SimpleNamespace(role="bruger"))
        assert exc.value.status_code == 403
        agent.status_payload = {"producer": {"generation_id": "wrong", "state": "running", "pid": 42}}
        session.add(agent)
        session.commit()
        assert clients_router.get_livestream_diagnostics(1, Response(), session=session, user=user)["producer_state"] is None
        generation.last_manifest_at = now - timedelta(minutes=5)
        session.add(generation)
        session.commit()
        assert clients_router.get_livestream_diagnostics(1, Response(), session=session, user=user)["media_recent"] is False
        generation.state = "stopped"
        session.add(generation)
        session.commit()
        result = clients_router.get_livestream_diagnostics(1, Response(), session=session, user=user)
        assert result["generation_current"] is False
        assert result["media_recent"] is False
        assert result["producer_state"] is None


def test_control_room_qualification_uses_exact_existing_authorized_hot_projection():
    from service1.client_presence import load_client_with_presence_rows
    engine=create_engine("sqlite:///:memory:")
    SQLModel.metadata.create_all(engine)
    _seed(engine,2)
    with Session(engine) as session:
        client,presence,rows=load_client_with_presence_rows(session,1)
        internal=clients_router._project_control_room_hot_read(session,client,presence,rows)
        authorized=clients_router.get_chrome_status(1,session=session,
            user=SimpleNamespace(is_superadmin=True))
        assert internal==authorized
        assert internal["client_id"]==1 and not session.dirty and not session.new
        assert internal["name"]!="perf-001"
