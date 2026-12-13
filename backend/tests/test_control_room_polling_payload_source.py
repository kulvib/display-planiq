from pathlib import Path


def _read(path: str) -> str:
    return Path(path).read_text(encoding="utf-8")


def test_control_room_summary_is_narrow_and_reuses_canonical_list_projection() -> None:
    models = _read("backend/service1/models.py")
    clients = _read("backend/service1/routers/clients.py")

    assert "class ClientControlRoomListRead(ClientBase):" in models
    assert 'router.get("/clients/control-room-summary", response_model=List[ClientControlRoomListRead])' in clients
    assert "return get_clients_for_my_organization(session=session, user=user)" in clients
    assert "return get_clients(session=session, user=user)" in clients

    # Detail-only fields must stay out of the list response model.
    block = models.split("class ClientControlRoomListRead(ClientBase):", 1)[1].split("class ClientRead(ClientBase):", 1)[0]
    assert "presence: ClientPresenceRead" in block
    assert "pending_chrome_action" in block
    assert "chrome_status: Optional[str]" in block
    assert "chrome_color: Optional[str]" in block
    assert "chrome_running: Optional[bool]" in block
    assert "pending_reboot" in block
    assert "pending_shutdown" in block
    assert "pending_os_update" in block
    assert "organization_id" in block
    assert "kiosk_url" not in block
    assert "ubuntu_update_status" not in block
    assert "display_detected_outputs" not in block



def test_chrome_package_projection_fresh_match_drift_and_invalid():
    from datetime import datetime, timedelta, timezone
    from service1.client_presence import ClientPresence, DomainPresence
    from service1.routers.clients import _chrome_package_projection
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    version = "152.0.7977.82-1"
    row = {"schema_version": 1, "installed_version": version, "active_lock_version": version}

    def projection(value, stamp=now, online=True):
        return _chrome_package_projection(ClientPresence(
            status=DomainPresence("status", online, "test", status_reported_at=stamp,
                                  status_payload={"chrome_package": value}),
            display=DomainPresence("display", False, "test"),
            system=DomainPresence("system", False, "test")))

    assert projection(row)["state"] == "matches_active_lock"
    assert projection({**row, "installed_version": "153.0.1.1-1"})["state"] == "differs_from_active_lock"
    assert projection({**row, "installed_version": None})["state"] == "unknown"
    assert projection(row, now-timedelta(seconds=121))["state"] == "stale"
    assert projection(row, now+timedelta(seconds=10))["state"] == "stale"
    assert projection(row, online=False)["state"] == "stale"
    assert projection({**row, "state": "matches_active_lock"}) is None
    assert projection({**row, "schema_version": True}) is None
    assert projection({**row, "installed_version": "malformed"}) is None
    assert projection(None) is None
    source = _read("backend/service1/routers/clients.py")
    assert '"chrome_package": getattr(client, "chrome_package", None)' in source
