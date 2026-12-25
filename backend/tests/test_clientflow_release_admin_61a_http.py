"""Isolated default-closed release-administration HTTP + transaction tests.

No production database, Render flags, binary releases or client agents are used.
"""
from __future__ import annotations

import asyncio
import json
from copy import deepcopy
from datetime import datetime
from typing import Any

import pytest

pytest.importorskip("sqlmodel")
from fastapi import FastAPI, Response
from starlette.datastructures import Headers
from sqlalchemy import event
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel, Session, create_engine, select

from service1.clientflow_release_admin_models import (
    ClientFlowReleaseControl, ClientFlowRolloutTarget, ClientFlowRolloutWave,
    ClientFlowPhysicalAcceptance,
)
from service1.db import get_session
from service1.clientflow_releases import load_catalog as load_canonical_catalog
from service1 import clientflow_release_pilot_stage_1246 as pilot_stage_1246
from service1.client_domain_models import ClientDomainCredential, ClientDomainStatus, ClientCommand
from service1.clientflow_update_models import ClientFlowDeployment, ClientFlowDeploymentEvent, ClientFlowUpdateCredential
from service1.auth import get_current_superadmin_user
from service1.models import User, Client, Organization, AuditLog, EnrollmentToken
from service1.enrollment_models import ClientEnrollmentReceipt, ClientSystemEncryptionKey
from service1.clientflow_update_models import ClientFlowUpdateProvisioningToken
from service1.clientflow_rollback_models import ClientFlowRollbackPermit, ClientFlowRollbackEvent
from service1.routers import clientflow_release_administration as route
from service1.routers import clientflow_standard_deployments as standard_route
from service1.clientflow_standard_release import BASELINE_ID, BASELINE_VERSION

SHA = "28c4836536279d04381ad299937c59fce5315df1e817984b0377abdd7c86d6a5"
RELEASE_ID = "clientflow-1.3.44-seq-1245"


# Match the repository's dependency-free ASGI HTTP integration test pattern.
class _ASGIResponse:
    def __init__(self, status_code: int, body: bytes, raw_headers: list[tuple[bytes, bytes]]):
        self.status_code = status_code
        self._body = body
        self.headers = Headers(raw=list(raw_headers))

    @property
    def text(self) -> str:
        return self._body.decode("utf-8", errors="replace")

    def json(self) -> Any:
        return json.loads(self._body.decode("utf-8"))


class _ASGITestClient:
    """Minimal in-process ASGI client using only the runtime's existing stack."""

    def __init__(self, app: FastAPI):
        self.app = app

    def request(
        self,
        method: str,
        path: str,
        *,
        headers: dict[str, str] | None = None,
        json_body: Any | None = None,
    ) -> _ASGIResponse:
        body = b"" if json_body is None else json.dumps(json_body).encode("utf-8")
        header_items = [(b"host", b"testserver")]
        if json_body is not None:
            header_items.extend(
                [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode("ascii")),
                ]
            )
        if headers:
            header_items.extend(
                (name.lower().encode("latin-1"), value.encode("latin-1"))
                for name, value in headers.items()
            )

        async def invoke() -> _ASGIResponse:
            messages: list[dict[str, Any]] = []
            request_sent = False

            async def receive() -> dict[str, Any]:
                nonlocal request_sent
                if not request_sent:
                    request_sent = True
                    return {"type": "http.request", "body": body, "more_body": False}
                return {"type": "http.disconnect"}

            async def send(message: dict[str, Any]) -> None:
                messages.append(message)

            request_path, _, query = path.partition("?")
            scope = {
                "type": "http",
                "asgi": {"version": "3.0", "spec_version": "2.3"},
                "http_version": "1.1",
                "method": method.upper(),
                "scheme": "http",
                "path": request_path,
                "raw_path": request_path.encode("ascii"),
                "query_string": query.encode("ascii"),
                "root_path": "",
                "headers": header_items,
                "client": ("127.0.0.1", 50000),
                "server": ("testserver", 80),
            }
            await self.app(scope, receive, send)
            starts = [message for message in messages if message["type"] == "http.response.start"]
            assert len(starts) == 1, messages
            response_body = b"".join(
                message.get("body", b"")
                for message in messages
                if message["type"] == "http.response.body"
            )
            return _ASGIResponse(int(starts[0]["status"]), response_body, starts[0]["headers"])

        return asyncio.run(invoke())

    def get(self, path: str, *, headers: dict[str, str] | None = None) -> _ASGIResponse:
        return self.request("GET", path, headers=headers)

    def post(
        self,
        path: str,
        *,
        headers: dict[str, str] | None = None,
        json: Any | None = None,
    ) -> _ASGIResponse:
        return self.request("POST", path, headers=headers, json_body=json)

    def put(
        self,
        path: str,
        *,
        headers: dict[str, str] | None = None,
        json: Any | None = None,
    ) -> _ASGIResponse:
        return self.request("PUT", path, headers=headers, json_body=json)



def test_asgi_client_preserves_actual_response_headers():
    from fastapi import HTTPException

    app = FastAPI()

    @app.get("/header-contract")
    def endpoint(response: Response, deny: bool = False):
        if deny:
            raise HTTPException(403, "Denied")
        response.headers["X-Test-Admission"] = "verified"
        response.headers.append("X-Test-Repeated", "first")
        response.headers.append("X-Test-Repeated", "second")
        return {"ok": True}

    client = _ASGITestClient(app)
    accepted = client.get("/header-contract")
    assert accepted.status_code == 200 and accepted.json() == {"ok": True}
    assert accepted.headers["X-Test-Admission"] == "verified"
    assert accepted.headers["x-test-admission"] == "verified"
    assert accepted.headers.getlist("X-Test-Repeated") == ["first", "second"]
    denied = client.get("/header-contract?deny=true")
    assert denied.status_code == 403
    assert "X-Test-Admission" not in denied.headers
    assert denied.headers.getlist("X-Test-Repeated") == []


@pytest.fixture()
def environment(monkeypatch, request):
    from service1.clientflow_update_models import ClientFlowUpdateReplay
    from service1.remote_desktop_v2_models import RemoteDesktopClient, RemoteDesktopCredential
    postgres = getattr(request, "param", "sqlite") == "postgresql"
    if postgres:
        # Same exact disposable-local-PostgreSQL restriction as the fleet gate.
        from tests.test_clientflow_fleet_capacity_ci import _local_ci_database_url
        from sqlalchemy import text
        from uuid import uuid4
        url = _local_ci_database_url()
        schema = "repair_ci_" + uuid4().hex[:18]
        admin_engine = create_engine(url)
        with admin_engine.begin() as conn:
            conn.execute(text(f'CREATE SCHEMA "{schema}"'))
        base_engine = create_engine(url, connect_args={"options": f"-csearch_path={schema}"})
        engine = base_engine.execution_options(schema_translate_map={None:schema})
        def cleanup():
            base_engine.dispose()
            with admin_engine.begin() as conn:
                conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            admin_engine.dispose()
        request.addfinalizer(cleanup)
    else:
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    tables = [
        User.__table__, Client.__table__, Organization.__table__, AuditLog.__table__,
        ClientFlowReleaseControl.__table__, ClientFlowRolloutWave.__table__, ClientFlowRolloutTarget.__table__,
        ClientFlowPhysicalAcceptance.__table__,
        # 63D-8's bounded read-only deployment history uses this existing
        # production table. This isolated SQLite fixture must model it too.
        ClientFlowDeployment.__table__, ClientFlowUpdateCredential.__table__, ClientFlowDeploymentEvent.__table__,
        ClientDomainCredential.__table__, ClientDomainStatus.__table__, ClientCommand.__table__,
        EnrollmentToken.__table__, ClientEnrollmentReceipt.__table__, ClientSystemEncryptionKey.__table__,
        ClientFlowUpdateProvisioningToken.__table__, ClientFlowRollbackPermit.__table__, ClientFlowRollbackEvent.__table__,
        ClientFlowUpdateReplay.__table__, RemoteDesktopClient.__table__, RemoteDesktopCredential.__table__,
    ]
    if postgres:
        required = {table.key:table for table in tables}
        pending = list(tables)
        while pending:
            for foreign_key in pending.pop().foreign_keys:
                table = foreign_key.column.table
                if table.key not in required:
                    required[table.key] = table
                    pending.append(table)
        tables = list(required.values())
    SQLModel.metadata.create_all(engine, tables=tables)
    with Session(engine) as session:
        admin = User(id=1, username="admin-test", email="admin@example.com", hashed_password="stored", role="superadmin", is_active=True)
        client = Client(id=3, name="Viborg1", status="approved", ubuntu_version="26.04")
        control = ClientFlowReleaseControl(id=1, stable_release_id=RELEASE_ID, stable_bundle_sha256=SHA,
                                           fresh_install_open=False, fleet_open=False, cutover_enabled=False,
                                           revision=1, updated_at=datetime(2026, 11, 15, 12, 0))
        session.add(admin)
        session.add(client)
        session.add(control)
        session.flush()
        _record_status_version(session, client_id=3, version="1.3.43")
        session.commit()
        session.refresh(admin)

        monkeypatch.setattr(route, "verify_password", lambda password, hashed: password == "correct-password")
        monkeypatch.setattr(route, "_approved_lock", lambda: {"approved_bundle_sha256": SHA})
        # 63D-4 verifies the complete, immutable 1245 stable entry against
        # the staged 1246 pilot.  The previous abbreviated mock lacked the
        # sequence and pinned catalog metadata, so it incorrectly raised 503
        # for healthy read-only administration requests.  Exercise the real,
        # validated catalog; keep the approval and DB control mocked/closed.
        from service1 import clientflow_releases as releases
        from pathlib import Path
        monkeypatch.setattr(releases, "CATALOG_PATH", Path(__file__).resolve().parents[1] / "service1/clientflow_release_catalog_1248_pilot.stage.json")
        releases.load_catalog.cache_clear()
        stable_catalog = load_canonical_catalog()
        assert stable_catalog["catalog_sequence"] == 1248
        assert stable_catalog["releases"][0]["release_id"] == RELEASE_ID
        monkeypatch.setattr(route, "load_catalog", lambda: deepcopy(stable_catalog))

        app = FastAPI()
        app.include_router(route.router, prefix="/api")
        app.include_router(standard_route.router, prefix="/api")
        app.dependency_overrides[get_current_superadmin_user] = lambda: admin
        app.dependency_overrides[get_session] = lambda: session
        try:
            yield _ASGITestClient(app), session
        finally:
            releases.load_catalog.cache_clear()


def _payload(**overrides):
    data = {
        "kind": "pilot", "client_ids": [3], "source_version": "1.3.43",
        "reason": "Physical pilot Viborg1", "expires_in_hours": 24,
        "expected_revision": 1, "password": "correct-password",
    }
    data.update(overrides)
    return data


def test_default_closed_status_and_draft_does_not_create_deployment(environment):
    http, session = environment
    before = http.get("/api/clientflow/release-administration")
    assert before.status_code == 200, before.text
    policy = before.json()
    assert policy["recent_deployments"] == []
    assert policy["active_deployments"] == []
    assert policy["active_deployments_complete"] is True
    assert policy["phase"] == "additive_draft_only"
    assert policy["authorization_active"] is False
    assert policy["fleet_open"] is False
    assert policy["fresh_install_open"] is False
    assert policy["physical_pilot_accepted"] is False
    assert policy["stable_release_id"] == RELEASE_ID
    readiness = policy["release_readiness"]
    assert readiness["schema_version"] == 1
    assert readiness["release_id"] == RELEASE_ID
    assert readiness["policy_revision"] == 1
    assert readiness["deployment_authorized"] is False
    assert readiness["automatic_rollout_authorized"] is False
    assert readiness["ready_for_fleet"] is False
    assert readiness["ready_for_fresh_install"] is False
    assert readiness["checks"][0] == {"id": "stable_catalog_binding", "ready": True, "reason": None}
    assert all(row["ready"] is False for row in readiness["checks"][1:])
    # 61B UX: the same guarded response provides a non-secret, read-only
    # inventory and only the already approved stable catalog release.
    assert policy["client_inventory_complete"] is True
    assert policy["available_releases"] == [{
        "release_id": RELEASE_ID, "version": "1.3.44", "status": "stable",
        "bundle_sha256": SHA, "deployment_authorized": False,
    }]
    assert policy["available_clients"] == [{
        "id": 3, "name": "Viborg1", "locality": None,
        "organization_id": None, "organization_name": None,
        # The shared fixture now seeds a valid, credential-bound Status-agent
        # report. The inventory must expose its canonical version rather than
        # falling back to the legacy Client.client_version or returning null.
        "reported_version": "1.3.43", "version_reported_at": "2026-11-17T09:40:00",
    }]
    created = http.post("/api/clientflow/release-administration/drafts", json=_payload())
    assert created.status_code == 201, created.text
    row = created.json()
    assert row["state"] == "draft" and row["client_ids"] == [3]
    assert len(session.exec(select(ClientFlowRolloutTarget)).all()) == 1
    assert session.exec(select(ClientFlowRolloutTarget)).one().state == "draft"
    assert len(session.exec(select(AuditLog).where(AuditLog.action == "clientflow_rollout_draft_created")).all()) == 1
    assert http.get("/api/clientflow/release-administration").json()["waves"][0]["state"] == "draft"
    assert http.post("/api/clientflow/release-administration/drafts/invalid/approve").status_code == 404
    assert session.get(ClientFlowReleaseControl, 1).cutover_enabled is False


def test_63d4_staged_pilot_status_is_inert_with_real_stable_catalog(environment):
    """The read-only operator view must work without arming pilot or rollout."""
    http, session = environment
    result = http.get("/api/clientflow/release-administration")
    assert result.status_code == 200, result.text
    candidate = result.json()["staged_pilot_candidate"]
    assert candidate["release_id"] == "clientflow-1.3.47-seq-1248"
    assert candidate["active_release_id"] == RELEASE_ID
    assert candidate["approved_bundle_sha256"] == (
        "9ca8852ba29153f2ec40b58d18007c738a03f9569f14762486fc1953c59eb6ff"
    )
    assert candidate["active_catalog_promoted"] is True
    for field in (
        "deployment_authorized", "fleet_authorized", "fresh_install_authorized",
        "physical_pilot_accepted",
        "render_store_publication_verified", "database_cutover_authorized",
    ):
        assert candidate[field] is False
    assert session.get(ClientFlowReleaseControl, 1).cutover_enabled is False


def test_63d4_admin_read_denies_modified_stable_stage_even_with_good_db_control(
    environment, monkeypatch, tmp_path,
):
    """Never hide a changed stable record behind a successful admin GET."""
    http, _ = environment
    assert http.get("/api/clientflow/release-administration").status_code == 200
    corrupt = pilot_stage_1246.load_staged_catalog()
    corrupt["releases"][0]["notes"][0] += " tampered"
    path = tmp_path / "tampered-stage.json"
    path.write_text(json.dumps(corrupt), encoding="utf-8")
    monkeypatch.setattr(pilot_stage_1246, "STAGED_CATALOG_PATH", path)
    response = http.get("/api/clientflow/release-administration")
    assert response.status_code == 503
    # The exact stable-record integrity check in _bound_control runs before
    # staged 1246 candidate reporting. It must fail closed on any tampering.
    assert response.json() == {
        "detail": "Releasekatalogets kryptografiske autoritet er utilgængelig",
    }


def test_61b_create_draft_flushes_parent_before_fk_targets(environment):
    """PostgreSQL FK safety: insert the wave before its target rows.

    SQLite's default foreign_keys=OFF masks the actual production failure,
    so observe SQL execution order in the HTTP integration test. This
    regression fails if the explicit wave flush is removed.
    """
    http, session = environment
    inserted = []

    def capture_insert(connection, cursor, statement, parameters, context, executemany):
        sql = statement.lstrip().upper()
        if sql.startswith("INSERT INTO CLIENTFLOW_ROLLOUT_WAVE "):
            inserted.append("wave")
        elif sql.startswith("INSERT INTO CLIENTFLOW_ROLLOUT_TARGET "):
            inserted.append("target")

    bind = session.get_bind()
    event.listen(bind, "before_cursor_execute", capture_insert)
    try:
        response = http.post("/api/clientflow/release-administration/drafts", json=_payload())
    finally:
        event.remove(bind, "before_cursor_execute", capture_insert)

    assert response.status_code == 201, response.text
    assert inserted == ["wave", "target"], inserted
    wave = session.get(ClientFlowRolloutWave, response.json()["id"])
    target = session.exec(select(ClientFlowRolloutTarget)).one()
    assert target.wave_id == wave.id and target.state == "draft"
    assert wave.state == "draft"
    assert not session.exec(select(ClientFlowPhysicalAcceptance)).all()
    assert session.get(ClientFlowReleaseControl, 1).cutover_enabled is False
    assert session.get(ClientFlowReleaseControl, 1).fleet_open is False
    assert session.get(ClientFlowReleaseControl, 1).fresh_install_open is False


def test_pilot_mismatch_and_wrong_password_do_not_create_draft(environment):
    http, session = environment
    assert http.post("/api/clientflow/release-administration/drafts", json=_payload(client_ids=[4])).status_code == 409
    assert http.post("/api/clientflow/release-administration/drafts", json=_payload(password="wrong-password")).status_code == 403
    assert http.post("/api/clientflow/release-administration/drafts", json=_payload(expected_revision=3)).status_code == 409
    assert http.post("/api/clientflow/release-administration/drafts", json=_payload(client_ids=[3, 3])).status_code == 422
    assert len(session.exec(select(ClientFlowRolloutWave)).all()) == 0
    assert session.get(ClientFlowReleaseControl, 1).fleet_open is False


def test_cancel_draft_is_audited_and_cannot_be_reused(environment):
    http, session = environment
    response = http.post("/api/clientflow/release-administration/drafts", json=_payload())
    assert response.status_code == 201, response.text
    wave_id = response.json()["id"]
    url = f"/api/clientflow/release-administration/drafts/{wave_id}/cancel"
    assert http.post(url, json={"password": "correct-password", "expected_revision": 1}).status_code == 200
    assert session.get(ClientFlowRolloutWave, wave_id).state == "cancelled"
    assert session.exec(select(ClientFlowRolloutTarget)).one().state == "revoked"
    assert http.post(url, json={"password": "correct-password", "expected_revision": 1}).status_code == 409
    assert len(session.exec(select(AuditLog).where(AuditLog.action == "clientflow_rollout_draft_cancelled")).all()) == 1


def test_control_drift_fails_closed(environment):
    http, session = environment
    control = session.get(ClientFlowReleaseControl, 1)
    control.fresh_install_open = True
    session.add(control)
    session.commit()
    res = http.get("/api/clientflow/release-administration")
    assert res.status_code == 503
    assert http.post("/api/clientflow/release-administration/drafts", json=_payload()).status_code == 503
    assert not session.exec(select(ClientFlowRolloutWave)).all()


# 61B-1: Planning review and pause are deliberately inert. Existing 61A
# database gates and deployment handlers remain unchanged.
def _plan_action(http, wave_id, action, revision, password="correct-password"):
    return http.post(f"/api/clientflow/release-administration/drafts/{wave_id}/{action}", json={
        "expected_revision": revision, "password": password,
    })


def test_61b_plan_review_pause_resume_cancel_never_authorizes_deployments(environment):
    http, session = environment
    created = http.post("/api/clientflow/release-administration/drafts", json=_payload())
    assert created.status_code == 201, created.text
    wave_id = created.json()["id"]
    reviewed = _plan_action(http, wave_id, "review", 1)
    assert reviewed.status_code == 200, reviewed.text
    assert reviewed.json() == {
        "id": wave_id, "state": "draft", "revision": 2,
        "reviewed_for_planning": True, "deployment_authorized": False,
    }
    wave = session.get(ClientFlowRolloutWave, wave_id)
    assert wave.approved_at is not None and wave.approved_by_user_id == 1
    assert wave.state == "draft"
    targets = session.exec(select(ClientFlowRolloutTarget)).all()
    assert len(targets) == 1 and targets[0].state == "draft"
    assert targets[0].consumed_deployment_id is None
    assert _plan_action(http, wave_id, "review", 2).status_code == 409
    paused = _plan_action(http, wave_id, "pause", 2)
    assert paused.status_code == 200, paused.text
    assert paused.json()["state"] == "paused" and paused.json()["revision"] == 3
    assert _plan_action(http, wave_id, "pause", 3).status_code == 409
    assert _plan_action(http, wave_id, "resume", 2).status_code == 409  # stale revision
    resumed = _plan_action(http, wave_id, "resume", 3)
    assert resumed.status_code == 200, resumed.text
    assert resumed.json()["state"] == "draft" and resumed.json()["revision"] == 4
    assert _plan_action(http, wave_id, "resume", 4).status_code == 409
    cancelled = _plan_action(http, wave_id, "cancel", 4)
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["state"] == "cancelled" and cancelled.json()["revision"] == 5
    assert _plan_action(http, wave_id, "review", 5).status_code == 409
    assert session.get(ClientFlowReleaseControl, 1).cutover_enabled is False
    assert session.get(ClientFlowReleaseControl, 1).fleet_open is False
    assert session.get(ClientFlowReleaseControl, 1).fresh_install_open is False
    assert session.exec(select(ClientFlowRolloutTarget)).one().state == "revoked"
    assert len(session.exec(select(AuditLog).where(AuditLog.action == "clientflow_rollout_plan_reviewed")).all()) == 1
    assert len(session.exec(select(AuditLog).where(AuditLog.action == "clientflow_rollout_plan_paused")).all()) == 1
    assert len(session.exec(select(AuditLog).where(AuditLog.action == "clientflow_rollout_plan_resumed")).all()) == 1
    assert len(session.exec(select(AuditLog).where(AuditLog.action == "clientflow_rollout_draft_cancelled")).all()) == 1
    policy = http.get("/api/clientflow/release-administration").json()
    assert policy["planning_review_available"] is True
    assert policy["authorization_active"] is False
    assert policy["physical_pilot_accepted"] is False
    assert policy["waves"][0]["deployment_authorized"] is False


def test_61b_review_wrong_password_or_revision_never_changes_plan(environment):
    http, session = environment
    wave_id = http.post("/api/clientflow/release-administration/drafts", json=_payload()).json()["id"]
    assert _plan_action(http, wave_id, "review", 1, password="wrong-password").status_code == 403
    assert _plan_action(http, wave_id, "review", 2).status_code == 409
    assert _plan_action(http, wave_id, "pause", 1).status_code == 409
    wave = session.get(ClientFlowRolloutWave, wave_id)
    assert wave.revision == 1 and wave.approved_at is None and wave.state == "draft"
    assert not session.exec(select(AuditLog).where(AuditLog.action == "clientflow_rollout_plan_reviewed")).all()


def test_61b_expired_or_corrupted_targets_fail_closed(environment, monkeypatch):
    http, session = environment
    wave_id = http.post("/api/clientflow/release-administration/drafts", json=_payload()).json()["id"]
    target = session.exec(select(ClientFlowRolloutTarget)).one()
    # An unexpectedly authorized target is GLOBAL security drift, not an
    # ordinary per-plan conflict: _bound_control must fail closed with 503.
    for unexpected_state in ("approved", "consumed"):
        target.state = unexpected_state
        session.add(target)
        session.commit()
        refused = _plan_action(http, wave_id, "review", 1)
        assert refused.status_code == 503, refused.text
        assert http.get("/api/clientflow/release-administration").status_code == 503
        wave = session.get(ClientFlowRolloutWave, wave_id)
        assert wave.revision == 1 and wave.approved_at is None
        assert not session.exec(select(AuditLog).where(
            AuditLog.action == "clientflow_rollout_plan_reviewed"
        )).all()
    # After the drift is corrected, the read-only administration view works;
    # expired plans must still be rejected as ordinary 409 conflicts.
    target.state = "draft"
    session.add(target)
    session.commit()
    assert http.get("/api/clientflow/release-administration").status_code == 200
    from datetime import timedelta
    wave = session.get(ClientFlowRolloutWave, wave_id)
    # Advance the application clock beyond the real expiry without writing an
    # invalid interval to SQLite/PostgreSQL (expires_at must exceed created_at).
    after_expiry = wave.expires_at + timedelta(seconds=1)
    monkeypatch.setattr(route, "_utcnow", lambda: after_expiry)
    refused = _plan_action(http, wave_id, "review", 1)
    assert refused.status_code == 409, refused.text
    wave = session.get(ClientFlowRolloutWave, wave_id)
    assert wave.state == "draft" and wave.revision == 1 and wave.approved_at is None
    assert not session.exec(select(AuditLog).where(
        AuditLog.action == "clientflow_rollout_plan_reviewed"
    )).all()


def test_61b_any_active_client_can_be_a_proposed_pilot_without_hardcoded_id(environment):
    http, session = environment
    session.add(Client(id=4, name="Ny testklient", status="approved", ubuntu_version="26.04"))
    session.flush()
    _record_status_version(session, client_id=4, version="1.3.42")
    session.commit()
    proposed = http.post("/api/clientflow/release-administration/drafts", json=_payload(
        client_ids=[4], source_version="1.3.42",
    ))
    assert proposed.status_code == 201, proposed.text
    assert proposed.json()["client_ids"] == [4]
    assert proposed.json()["source_version"] == "1.3.42"
    assert session.exec(select(ClientFlowRolloutTarget)).one().state == "draft"
    assert http.post("/api/clientflow/release-administration/drafts", json=_payload(client_ids=[3, 4])).status_code == 409
    assert http.post("/api/clientflow/release-administration/drafts", json=_payload(source_version="invalid")).status_code == 422


def test_61b_paused_plan_can_be_cancelled_without_resuming(environment):
    http, session = environment
    wave_id = http.post("/api/clientflow/release-administration/drafts", json=_payload()).json()["id"]
    assert _plan_action(http, wave_id, "review", 1).status_code == 200
    assert _plan_action(http, wave_id, "pause", 2).status_code == 200
    assert _plan_action(http, wave_id, "cancel", 3).status_code == 200
    assert session.exec(select(ClientFlowRolloutTarget)).one().state == "revoked"
    assert _plan_action(http, wave_id, "resume", 4).status_code == 409


def test_61b_gates_remain_fail_closed_during_planning(environment):
    http, session = environment
    wave_id = http.post("/api/clientflow/release-administration/drafts", json=_payload()).json()["id"]
    policy = session.get(ClientFlowReleaseControl, 1)
    policy.cutover_enabled = True
    session.add(policy)
    session.commit()
    assert _plan_action(http, wave_id, "review", 1).status_code == 503
    assert _plan_action(http, wave_id, "cancel", 1).status_code == 503
    assert http.get("/api/clientflow/release-administration").status_code == 503
    assert session.get(ClientFlowRolloutWave, wave_id).state == "draft"


def test_61b_non_superadmin_rejected(environment):
    http, session = environment
    ordinary = User(id=6, username="regular", email="regular@example.com", hashed_password="stored", role="user", is_active=True)
    http.app.dependency_overrides[get_current_superadmin_user] = lambda: ordinary
    assert http.get("/api/clientflow/release-administration").status_code == 403
    assert http.post("/api/clientflow/release-administration/drafts", json=_payload()).status_code == 403


def test_61b_unexpected_physical_acceptance_fails_closed(environment):
    http, session = environment
    from service1.clientflow_release_admin_models import ClientFlowPhysicalAcceptance
    row = ClientFlowPhysicalAcceptance(
        id="00000000-0000-4000-8000-000000000001", release_id=RELEASE_ID,
        bundle_sha256=SHA, client_id=3, actor_user_id=1,
        decision="accepted", evidence={"test_only": True},
        created_at=datetime(2026, 11, 15, 13, 0),
    )
    session.add(row)
    session.commit()
    assert http.get("/api/clientflow/release-administration").status_code == 503
    assert http.post("/api/clientflow/release-administration/drafts", json=_payload()).status_code == 503


def test_61b_impersonation_and_real_actor_mismatch_rejected(environment):
    from fastapi import HTTPException
    from starlette.requests import Request
    _http, session = environment
    user = session.get(User, 1)
    request = Request({"type": "http", "headers": []})
    request.state.impersonation_active = True
    with pytest.raises(HTTPException) as denied:
        route._require_actor(request, user)
    assert denied.value.status_code == 409
    request.state.impersonation_active = False
    request.state.real_actor = User(id=42, username="not-admin", email="other@example.com",
                                    hashed_password="stored", role="superadmin", is_active=True)
    with pytest.raises(HTTPException) as denied:
        route._require_actor(request, user)
    assert denied.value.status_code == 409


def _record_status_version(session, *, client_id: int, version: str, revoked: bool = False) -> None:
    """Exercise canonical Status authority, not legacy Client.client_version."""
    cred_id = f"test-status-credential-{client_id}"
    session.add(ClientDomainCredential(
        id=cred_id, client_id=client_id, domain="status",
        secret_hash="fixture-not-a-credential", token_version=0,
        created_at=datetime(2026, 11, 17, 9, 30),
        revoked_at=datetime(2026, 11, 17, 9, 45) if revoked else None,
    ))
    # Ensure the credential exists before its status row under enforced FKs.
    session.flush()
    session.add(ClientDomainStatus(
        id=f"test-status-row-{client_id}", client_id=client_id,
        domain="status", schema_version=1, observed_state="online",
        status_payload={}, agent_version=version, credential_id=cred_id,
        reported_at=datetime(2026, 11, 17, 9, 40),
    ))


def test_read_only_client_inventory_is_superadmin_scoped_and_does_not_leak_credentials(environment):
    http, session = environment
    session.add(Organization(id=7, name="PlanIQ Testorganisation"))
    session.add(Client(id=8, name="Testkiosk", locality="Vest", status="approved", organization_id=7,
                       client_version="1.3.40"))
    session.add(Client(id=9, name="Afventer", status="pending", client_version="1.3.43"))
    session.add(Client(id=10, name="Slettet", status="approved", client_version="1.3.43",
                       deleted_at=datetime(2026, 11, 16, 12, 0)))
    session.add(Client(id=11, name="Forkert version", status="approved", client_version="not-a-version"))
    session.add(Client(id=12, name="Tilbagekaldt status", status="approved", client_version="1.3.40"))
    session.flush()
    _record_status_version(session, client_id=8, version="1.3.43")
    _record_status_version(session, client_id=12, version="1.3.42", revoked=True)
    session.commit()
    response = http.get("/api/clientflow/release-administration")
    assert response.status_code == 200, response.text
    body = response.json()
    clients = {row["id"]: row for row in body["available_clients"]}
    assert sorted(clients) == [3, 8, 11, 12]
    assert clients[8]["organization_name"] == "PlanIQ Testorganisation"
    assert clients[8]["reported_version"] == "1.3.43"
    assert session.get(Client, 8).client_version == "1.3.40"  # read-only projection
    assert route._canonical_status_version(" v1.3.43 ", "valid-credential") == "1.3.43"
    assert route._canonical_status_version("1.3.43", None) is None
    assert route._canonical_status_version("untrusted", "valid-credential") is None
    assert clients[8]["version_reported_at"].startswith("2026-11-17T09:40:00")
    # Stale/revoked Status evidence must not fall back to legacy Client columns.
    assert clients[3]["reported_version"] == "1.3.43"
    assert clients[12]["reported_version"] is None
    assert clients[12]["version_reported_at"] is None
    assert clients[11]["reported_version"] is None
    assert "machine_id" not in response.text
    assert "hashed_password" not in response.text
    assert "client_secret" not in response.text
    assert body["authorization_active"] is False
    assert body["available_releases"][0]["deployment_authorized"] is False
    assert session.exec(select(ClientFlowRolloutTarget)).all() == []


def test_62a_preview_is_read_only_and_matches_draft_policy(environment):
    http, session = environment
    before = session.exec(select(ClientFlowRolloutWave)).all()
    body = {"client_ids": [3], "source_version": "1.3.43",
            "target_release_id": RELEASE_ID, "expected_revision": 1}
    preview = http.post("/api/clientflow/release-administration/preview", json=body)
    assert preview.status_code == 200, preview.text
    assert preview.json() == {
        "planning_eligible": True, "deployment_authorized": False,
        "release_approved_for_deployment": False, "client_ids": [3],
        "source_version": "1.3.43", "target_release_id": RELEASE_ID,
        "policy_revision": 1, "kind": "pilot",
    }
    assert session.exec(select(ClientFlowRolloutWave)).all() == before
    assert session.exec(select(ClientFlowRolloutTarget)).all() == []
    assert session.get(ClientFlowReleaseControl, 1).revision == 1
    for changes in (
        {"source_version": "1.3.42"},
        {"source_version": "1.3.45"},
        {"client_ids": [3, 3]},
        {"client_ids": [3, 999]},
        {"target_release_id": "clientflow-1.3.45-seq-1246"},
        {"expected_revision": 2},
    ):
        response = http.post("/api/clientflow/release-administration/preview", json={**body, **changes})
        assert response.status_code in (409, 422), (changes, response.text)
    # A direct POST must not bypass preview validation by forging a version.
    assert http.post("/api/clientflow/release-administration/drafts", json=_payload(
        source_version="1.3.42",
    )).status_code == 409
    assert session.exec(select(ClientFlowRolloutWave)).all() == []


def test_62a_revoked_or_missing_status_is_never_valid_for_plan(environment):
    http, session = environment
    credential = session.get(ClientDomainCredential, "test-status-credential-3")
    credential.revoked_at = datetime(2026, 11, 17, 12, 0)
    session.add(credential)
    session.commit()
    request = {"client_ids": [3], "source_version": "1.3.43",
               "target_release_id": RELEASE_ID, "expected_revision": 1}
    assert http.post("/api/clientflow/release-administration/preview", json=request).status_code == 409
    assert http.post("/api/clientflow/release-administration/drafts", json=_payload()).status_code == 409
    assert session.exec(select(ClientFlowRolloutWave)).all() == []


def test_62a_two_client_preview_groups_by_valid_reported_version(environment):
    http, session = environment
    session.add(Client(id=4, name="Anden", status="approved", ubuntu_version="26.04"))
    session.flush()
    _record_status_version(session, client_id=4, version="v1.3.43")
    session.commit()
    request = {"client_ids": [4, 3], "source_version": "1.3.43",
               "target_release_id": RELEASE_ID, "expected_revision": 1}
    result = http.post("/api/clientflow/release-administration/preview", json=request)
    assert result.status_code == 200, result.text
    assert result.json()["kind"] == "controlled"
    assert result.json()["client_ids"] == [3, 4]
    # A mixed-version group must fail at the server, not just in the picker.
    status = session.exec(select(ClientDomainStatus).where(ClientDomainStatus.client_id == 4)).one()
    status.agent_version = "1.3.42"
    session.add(status)
    session.commit()
    assert http.post("/api/clientflow/release-administration/preview", json=request).status_code == 409


def test_active_deployment_is_visible_even_outside_recent_history(environment):
    from datetime import timedelta
    from uuid import uuid4

    http, session = environment
    start = datetime(2026, 11, 15, 12, 0)
    active_id = str(uuid4())
    for i in range(22):
        active = i == 0
        moment = start + timedelta(minutes=i)
        session.add(ClientFlowDeployment(
            id=active_id if active else str(uuid4()),
            client_id=3,
            target_release_id="clientflow-1.3.47-seq-1248",
            target_version="1.3.47",
            target_release_sequence=1248,
            bundle_sha256="a" * 64,
            bundle_size=1,
            release_approval_reference="isolated-test",
            requested_at=moment,
            state_updated_at=moment,
            state="downloading" if active else "cancelled",
            completed_at=None if active else moment,
        ))
    session.commit()
    response = http.get("/api/clientflow/release-administration")
    assert response.status_code == 200, response.text
    data = response.json()
    assert len(data["recent_deployments"]) == 20
    assert active_id not in {row["id"] for row in data["recent_deployments"]}
    assert data["active_deployments_complete"] is True
    assert [row["id"] for row in data["active_deployments"]] == [active_id]
    assert data["active_deployments"][0]["state"] == "downloading"
    assert data["authorization_active"] is False


def _synthetic_standard_catalog():
    release = deepcopy(load_canonical_catalog()["releases"][-1])
    release.update(release_id=BASELINE_ID, revision=BASELINE_ID, version=BASELINE_VERSION,
                   client_version=BASELINE_VERSION, release_sequence=1250,
                   status="stable", installable=True, update_allowed=True,
                   install_modes=["fresh_install", "in_place_update"],
                   min_current_version="1.3.47", max_current_version="1.3.47")
    return {"manifest_schema":4, "channel":"canonical-release-catalog", "catalog_sequence":1250,
            "latest_stable":BASELINE_VERSION, "default_install_version":BASELINE_VERSION,
            "retention_policy":{"max_selectable_versions":1,"max_installable_versions":1,
                                "keep_blocked_metadata":False}, "releases":[release]}


def _standard_payload(ids=(3,), **changes):
    body = {"target_release_id":BASELINE_ID, "expected_bundle_sha256":"a"*64,
            "expected_revision":2, "targets":[{"client_id":id_, "expected_source_version":"1.3.47"} for id_ in ids],
            "confirmed":True, "password":"correct-password"}
    body.update(changes)
    return body


def test_standard_route_denied_before_any_artifact_io_while_cutover_closed(environment, monkeypatch):
    http, session = environment
    monkeypatch.setattr(standard_route, "deployment_release_snapshot",
                        lambda *a, **k: pytest.fail("closed gate read artifact"))
    path = "/api/clientflow/standard-deployments"
    assert http.get(path + "/availability").json()["available"] is False
    assert http.post(path, json=_standard_payload()).status_code == 409
    synthetic = _synthetic_standard_catalog()
    monkeypatch.setattr(standard_route, "load_catalog", lambda: synthetic)
    monkeypatch.setattr(route, "load_catalog", lambda: synthetic)
    overview = http.get("/api/clientflow/release-administration")
    assert overview.status_code == 200, overview.text
    data = overview.json()
    assert data["phase"] == "standard_baseline"
    assert data["standard_order_review_available"] is False
    assert data["authorization_active"] is False and data["fresh_install_open"] is False
    assert http.get(path + "/availability").json()["available"] is False
    assert http.post(path, json=_standard_payload()).status_code == 409
    assert session.exec(select(ClientFlowDeployment)).all() == []
    ordinary = User(id=6, username="regular", email="regular@example.com", hashed_password="stored", role="user", is_active=True)
    http.app.dependency_overrides[get_current_superadmin_user] = lambda: ordinary
    assert http.get(path + "/availability").status_code == 403
    assert http.post(path, json=_standard_payload()).status_code == 403


def test_standard_multi_client_order_is_atomic_and_auditable(environment, monkeypatch):
    from datetime import timezone
    from uuid import uuid4

    http, session = environment
    synthetic = _synthetic_standard_catalog()
    artifact = {"target_release_id":BASELINE_ID, "bundle_sha256":"a"*64, "bundle_size":100,
                "release_approval_reference":"test-only-approved-reference",
                "release_candidate_sha256":"b"*64, "source_commit":"c"*40}
    monkeypatch.setattr(standard_route, "load_catalog", lambda: synthetic)
    monkeypatch.setattr(standard_route, "resolve_release", lambda version: synthetic["releases"][0])
    # Real bundle I/O is exercised in the existing publication tests; this
    # fixture simulates an already verified immutable artifact, never a live package.
    monkeypatch.setattr(standard_route, "deployment_release_snapshot", lambda release: artifact)
    control = session.get(ClientFlowReleaseControl, 1)
    control.stable_release_id = BASELINE_ID
    control.stable_bundle_sha256 = artifact["bundle_sha256"]
    control.revision = 2
    control.cutover_enabled = True
    control.fleet_open = True
    session.add(control)
    session.add(User(id=2, username="tester", email="tester@example.com", hashed_password="stored", role="superadmin", is_active=True))
    for client_id in (7, 8):
        session.add(Client(id=client_id, name=f"Test {client_id}", status="approved", ubuntu_version="26.04"))
    session.flush()
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    for client_id, version in ((7, "1.3.47"), (8, "1.3.46")):
        _record_status_version(session, client_id=client_id, version=version)
        row = session.get(ClientDomainStatus, f"test-status-row-{client_id}")
        if row is None:
            session.flush()
            row = session.get(ClientDomainStatus, f"test-status-row-{client_id}")
        row.reported_at = now
        session.add(row)
        session.add(ClientFlowUpdateCredential(id=str(uuid4()), client_id=client_id,
                    key_id=f"test-key-{client_id}", public_key_pem="fixture-only", created_at=now))
    session.add(ClientFlowDeployment(
        id=str(uuid4()), client_id=3, target_release_id=BASELINE_ID, target_version=BASELINE_VERSION,
        target_release_sequence=1250, bundle_sha256=artifact["bundle_sha256"],
        bundle_size=artifact["bundle_size"], release_approval_reference=artifact["release_approval_reference"],
        release_candidate_sha256=artifact["release_candidate_sha256"], source_commit=artifact["source_commit"],
        requested_at=now, state_updated_at=now, completed_at=now, state="succeeded",
    ))
    session.add(ClientFlowPhysicalAcceptance(
        id=str(uuid4()), release_id=BASELINE_ID, bundle_sha256=artifact["bundle_sha256"],
        client_id=3, actor_user_id=1, decision="accepted", created_at=now,
        evidence={"physical_pilot_verified":True, "recovery_verified":True,
                  "pilot_client_id":3, "release_id":BASELINE_ID, "bundle_sha256":artifact["bundle_sha256"],
                  "tested_by_user_id":2, "observed_version":BASELINE_VERSION,
                  "pilot_reference":"test-pilot-reference", "recovery_reference":"test-recovery-reference"},
    ))
    session.commit()
    path = "/api/clientflow/standard-deployments"
    assert http.get(path + "/availability").json()["available"] is True
    # Client 7 is eligible, client 8 has a different canonical source.
    # No partial authorization may survive the transaction.
    rejected = http.post(path, json=_standard_payload(ids=(7,8)))
    assert rejected.status_code == 409, rejected.text
    assert session.exec(select(ClientFlowDeployment).where(ClientFlowDeployment.completed_at.is_(None))).all() == []
    row = session.get(ClientDomainStatus, "test-status-row-8")
    row.agent_version = "1.3.47"
    row.reported_at = datetime.now(timezone.utc).replace(tzinfo=None)
    session.add(row)
    session.commit()
    # A filtered order must not silently include a client from another
    # organization, or a stale organization selection after the review.
    session.add(Organization(id=70, name="Test A"))
    session.add(Organization(id=80, name="Test B"))
    session.flush()
    session.get(Client, 7).organization_id = 70
    session.get(Client, 8).organization_id = 80
    session.commit()
    scoped = _standard_payload(ids=(8,7), organization_scope={"kind":"organization", "organization_id":70},
        targets=[{"client_id":8,"expected_source_version":"1.3.47","expected_organization_id":80},
                 {"client_id":7,"expected_source_version":"1.3.47","expected_organization_id":70}])
    rejected = http.post(path, json=scoped)
    assert rejected.status_code == 409, rejected.text
    assert session.exec(select(ClientFlowDeployment).where(ClientFlowDeployment.completed_at.is_(None))).all() == []
    scoped["organization_scope"] = {"kind":"all", "organization_id":None}
    scoped["targets"][0]["expected_organization_id"] = 70
    rejected = http.post(path, json=scoped)
    assert rejected.status_code == 409, rejected.text
    assert session.exec(select(ClientFlowDeployment).where(ClientFlowDeployment.completed_at.is_(None))).all() == []
    scoped["targets"][0]["expected_organization_id"] = 80
    result = http.post(path, json=scoped)
    assert result.status_code == 201, result.text
    assert [row["client_id"] for row in result.json()["deployments"]] == [7,8]
    rows = session.exec(select(ClientFlowDeployment).where(ClientFlowDeployment.completed_at.is_(None))).all()
    assert {row.client_id for row in rows} == {7,8}
    assert all(row.reason == "ClientFlow-opdatering 1.3.47 → 1.4.0" and not row.allow_downgrade for row in rows)
    logs = session.exec(select(AuditLog).where(AuditLog.action == "clientflow_standard_deployment_authorized")).all()
    assert len(logs) == 2
    assert http.post(path, json=_standard_payload(ids=(7,8))).status_code == 409
    assert len(session.exec(select(ClientFlowDeployment).where(ClientFlowDeployment.completed_at.is_(None))).all()) == 2


def test_1250_pilot_is_closed_without_post_build_approval(environment, monkeypatch):
    from service1 import clientflow_pilot_1250 as policy
    http, session = environment
    monkeypatch.setattr(policy, "EXPECTED_APPROVAL_SHA256", None)
    monkeypatch.setattr(standard_route, "deployment_release_snapshot",
                        lambda *a, **k: pytest.fail("unapproved pilot read artifact"))
    path = "/api/clientflow/standard-deployments/pilot"
    assert http.get(path + "/availability").json()["available"] is False
    body = {"client_id":3, "target_release_id":BASELINE_ID, "expected_source_version":"1.3.47",
            "expected_bundle_sha256":"a"*64, "expected_revision":1,
            "confirmed_prepared":True, "password":"correct-password"}
    assert http.post(path + "/authorize", json=body).status_code == 409
    assert session.exec(select(ClientFlowDeployment)).all() == []


def test_1250_pilot_exact_one_shot_does_not_open_cutover(environment, monkeypatch):
    from datetime import timezone
    from uuid import uuid4
    from service1 import clientflow_pilot_1250 as policy
    http, session = environment
    monkeypatch.setenv("CLIENTFLOW_FRESH_INSTALL_SUSPENDED", "1")
    for flag in policy.CONFLICTING_FLAGS:
        monkeypatch.delenv(flag, raising=False)
    approval = {"approved_bundle_sha256":"a"*64, "approved_bundle_size":100,
                "approval_reference":"fixture-only", "candidate_sha256":"b"*64, "source_commit":"c"*40}
    artifact = {"target_release_id":BASELINE_ID, "bundle_sha256":"a"*64, "bundle_size":100,
                "release_approval_reference":"fixture-only", "release_candidate_sha256":"b"*64, "source_commit":"c"*40}
    # Synthetic proof only: no real package or source approval is created.
    monkeypatch.setattr(standard_route, "approval_lock_1250", lambda: approval)
    monkeypatch.setattr(standard_route, "deployment_release_snapshot", lambda release: artifact)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    row = session.get(ClientDomainStatus, "test-status-row-3")
    row.agent_version = "1.3.47"
    row.reported_at = now
    session.add(row)
    session.add(ClientFlowUpdateCredential(id=str(uuid4()), client_id=3,
                key_id="test-1250-key", public_key_pem="fixture-only", created_at=now))
    session.commit()
    path = "/api/clientflow/standard-deployments/pilot"
    body = {"client_id":3,"target_release_id":BASELINE_ID,"expected_source_version":"1.3.47",
            "expected_bundle_sha256":"a"*64,"expected_revision":1,
            "confirmed_prepared":True,"password":"correct-password"}
    assert http.get(path + "/availability").json()["available"] is True
    for changes in ({"client_id":4},{"confirmed_prepared":False},{"expected_revision":2},
                    {"expected_bundle_sha256":"d"*64},{"expected_source_version":"1.3.46"}):
        assert http.post(path + "/authorize", json={**body, **changes}).status_code == 409
    assert session.exec(select(ClientFlowDeployment)).all() == []
    result = http.post(path + "/authorize", json=body)
    assert result.status_code == 201, result.text
    assert result.json()["client_id"] == 3 and result.json()["fleet_authorized"] is False
    assert http.post(path + "/authorize", json=body).status_code == 409
    assert http.get(path + "/availability").json()["available"] is False
    control = session.get(ClientFlowReleaseControl, 1)
    assert control.revision == 1 and control.stable_release_id == RELEASE_ID
    assert not control.fleet_open and not control.fresh_install_open and not control.cutover_enabled
    assert len(session.exec(select(ClientFlowDeployment)).all()) == 1
    assert session.exec(select(AuditLog).where(AuditLog.action == "clientflow_1250_pilot_authorized")).first() is not None


@pytest.mark.parametrize("recover,single_admin", [(False, False), (False, True), (True, False)])
def test_managed_forward_order_is_atomic_across_organizations(environment, monkeypatch, recover, single_admin):
    from dataclasses import replace
    from datetime import timedelta, timezone
    from uuid import uuid4

    from service1 import clientflow_managed_rollout as managed
    from service1.clientflow_closed_standard_1251 import closed_standard_catalog
    from service1.clientflow_pilot_1251 import CONFLICTING_FLAGS
    from service1.clientflow_deployments import authorize_activation, ClientFlowDeploymentConflict, report_updater_event

    http, session = environment
    # The reviewed runtime can be closed while this fixture still exercises
    # the complete open-order and subsequent closed-acceptance paths.
    from scripts.tests.qualification_registry_fixture import baseline_registry
    monkeypatch.setattr(managed, "load_registry", baseline_registry)
    enabled = replace(managed.current_policy(), enabled=True)
    policy = replace(enabled, enabled=False)
    registry = deepcopy(managed.load_registry())
    registry["active"]["enabled"] = True
    closed_registry = deepcopy(registry)
    closed_registry["active"]["enabled"] = False
    monkeypatch.setattr(managed, "current_policy", lambda: policy)
    monkeypatch.setattr(managed, "load_registry", lambda: closed_registry)
    path = "/api/clientflow/standard-deployments/managed"
    # Default-closed code must never read the artifact or create an order.
    monkeypatch.setattr(managed, "require_store", lambda *_: pytest.fail("disabled policy touched artifact"))
    assert http.get(path + "/availability").json()["available"] is False
    denied = http.get(path + "/clients/7/preview").json()
    assert denied["available"] is False and denied["reason_code"] == "policy_closed"
    monkeypatch.setattr(managed, "current_policy", lambda: enabled)
    monkeypatch.setattr(managed, "load_registry", lambda: registry)
    monkeypatch.setattr(managed, "load_catalog", closed_standard_catalog)
    # This fixture does not contain real TAR bytes; publication contracts
    # cover those independently. All DB/client/order gates remain real.
    monkeypatch.setattr(managed, "require_store", lambda p: dict(p.target))
    monkeypatch.setenv("CLIENTFLOW_FRESH_INSTALL_SUSPENDED", "1")
    monkeypatch.setenv("CLIENTFLOW_SIGNED_ROLLBACK_ENABLED", "false")
    for flag in CONFLICTING_FLAGS:
        monkeypatch.delenv(flag, raising=False)

    control = session.get(ClientFlowReleaseControl, 1)
    control.stable_release_id = policy.source["target_release_id"]
    control.stable_bundle_sha256 = policy.source["bundle_sha256"]
    control.revision = policy.revision
    session.add(control)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    credentials = {}
    for client_id, org_id in ((7,70), (8,80)):
        session.add(Organization(id=org_id, name=f"Test {org_id}"))
        session.flush()
        session.add(Client(id=client_id, name=f"Test {client_id}", status="approved",
                           ubuntu_version="26.04", organization_id=org_id))
        session.flush()
        _record_status_version(session, client_id=client_id, version=policy.source["target_version"])
        session.flush()
        status_row = session.get(ClientDomainStatus, f"test-status-row-{client_id}")
        status_row.reported_at = now
        session.add(status_row)
        credentials[client_id] = str(uuid4())
        session.add(ClientFlowUpdateCredential(id=credentials[client_id], client_id=client_id,
                    key_id=f"managed-key-{client_id}", public_key_pem="fixture-only", created_at=now))
        session.add(ClientFlowDeployment(
            id=str(uuid4()), client_id=client_id, **policy.source,
            requested_at=now-timedelta(hours=2), state_updated_at=now-timedelta(hours=1),
            completed_at=now-timedelta(hours=1), state="succeeded", allow_downgrade=False,
            observed_release_id=policy.source["target_release_id"],
            observed_release_sequence=policy.source["target_release_sequence"],
            observed_previous_release_id="clientflow-1.4.0-seq-1250",
        ))
    session.commit()
    assert http.get(path + "/availability").json()["available"] is True
    preview = http.get(path + "/clients/7/preview").json()
    assert preview["available"] is True and preview["organization_id"] == 70
    assert preview["target_release_id"] == policy.target["target_release_id"]
    assert preview["requires_reboot"] is True
    denied = http.get(path + "/clients/99999/preview").json()
    assert denied["available"] is False and denied["reason_code"] == "incompatible_source"
    payload = {"target_release_id":policy.target["target_release_id"],
               "expected_bundle_sha256":policy.target["bundle_sha256"],
               "expected_revision":policy.revision, "confirmed":True, "password":"correct-password",
               "organization_scope":{"kind":"organization","organization_id":70},
               "targets":[{"client_id":8,"expected_source_version":"1.4.1","expected_organization_id":80},
                          {"client_id":7,"expected_source_version":"1.4.1","expected_organization_id":70}]}
    assert http.post(path, json=payload).status_code == 409
    assert session.exec(select(ClientFlowDeployment).where(ClientFlowDeployment.completed_at.is_(None))).all() == []
    payload["organization_scope"] = {"kind":"all","organization_id":None}
    result = http.post(path, json=payload)
    assert result.status_code == 201, result.text
    rows = result.json()["deployments"]
    assert [row["client_id"] for row in rows] == [7,8]
    assert http.post(path, json=payload).status_code == 409
    denied = http.get(path + "/clients/7/preview").json()
    assert denied["available"] is False and denied["reason_code"] == "client_not_ready"
    monkeypatch.setattr(managed, "MAX_CONCURRENT_DEPLOYMENTS", 1)
    first = session.get(ClientFlowDeployment, rows[0]["deployment_id"])
    second = session.get(ClientFlowDeployment, rows[1]["deployment_id"])
    assert managed.admit_queued_deployment(session, first, credentials[first.client_id])
    session.commit()
    assert not managed.admit_queued_deployment(session, second, credentials[second.client_id])
    session.rollback()
    recovery_deployment_id = None
    for result_row in rows:
        deployment = session.get(ClientFlowDeployment, result_row["deployment_id"])
        if not managed.has_slot(session, deployment):
            with pytest.raises(managed.ManagedRolloutDenied):
                managed.require_access(session, deployment)
        assert managed.admit_queued_deployment(session, deployment, credentials[deployment.client_id])
        session.commit()
        assert managed.admit_queued_deployment(session, deployment, credentials[deployment.client_id])
        managed.require_access(session, deployment)
        # Organization movement after queue admission must also stop artifact
        # access and activation, not just the initial queue claim.
        client = session.get(Client, deployment.client_id)
        original_org = client.organization_id
        client.organization_id = 80 if original_org == 70 else 70
        session.add(client)
        session.flush()
        with pytest.raises(managed.ManagedRolloutDenied):
            managed.require_access(session, deployment)
        client.organization_id = original_org
        session.add(client)
        session.flush()
        managed.require_access(session, deployment)
        for event_type in ("download_started", "bundle_verified", "staged"):
            report_updater_event(session, deployment_id=deployment.id,
                credential_id=credentials[deployment.client_id], event_id=str(uuid4()), event_type=event_type)
        with pytest.raises(ClientFlowDeploymentConflict):
            authorize_activation(session, deployment_id=deployment.id,
                credential_id=credentials[8 if deployment.client_id == 7 else 7])
        authorize_activation(session, deployment_id=deployment.id,
            credential_id=credentials[deployment.client_id], event_id=str(uuid4()))
        report_updater_event(session, deployment_id=deployment.id,
            credential_id=credentials[deployment.client_id], event_id=str(uuid4()),
            event_type="health_check_started", payload={"release_id":policy.target["target_release_id"]})
        if not recover and deployment.client_id == 7:
            # Exercise the actual authenticated incoming rollback, then retry
            # the ordinary update. Acceptance must not invent this evidence.
            recovery_deployment_id = deployment.id
            recovery = {"failed_release_id": policy.target["target_release_id"],
                        "restored_release_id": policy.source["target_release_id"]}
            for event_type in ("rollback_started", "rolled_back"):
                report_updater_event(session, deployment_id=deployment.id,
                    credential_id=credentials[7], event_id=str(uuid4()), event_type=event_type,
                    payload=recovery)
            session.commit()
            retry_payload = {**payload, "targets": [row for row in payload["targets"] if row["client_id"] == 7]}
            retry = http.post(path, json=retry_payload)
            assert retry.status_code == 201, retry.text
            deployment = session.get(ClientFlowDeployment, retry.json()["deployments"][0]["deployment_id"])
            assert managed.admit_queued_deployment(session, deployment, credentials[7])
            session.commit()
            for event_type in ("download_started", "bundle_verified", "staged"):
                report_updater_event(session, deployment_id=deployment.id, credential_id=credentials[7],
                    event_id=str(uuid4()), event_type=event_type)
            authorize_activation(session, deployment_id=deployment.id,
                credential_id=credentials[7], event_id=str(uuid4()))
            report_updater_event(session, deployment_id=deployment.id,
                credential_id=credentials[7], event_id=str(uuid4()),
                event_type="health_check_started", payload={"release_id":policy.target["target_release_id"]})
        if recover and deployment.client_id == 8:
            recovery = {"failed_release_id": policy.target["target_release_id"],
                        "restored_release_id": policy.source["target_release_id"]}
            for event_type in ("rollback_started", "rolled_back"):
                report_updater_event(session, deployment_id=deployment.id,
                    credential_id=credentials[8], event_id=str(uuid4()), event_type=event_type,
                    payload=recovery)
            session.commit()
            assert deployment.state == "rolled_back"
            managed.require_source_evidence(session, session.get(Client, 8), policy)
            with pytest.raises(managed.ManagedRolloutDenied):
                managed.require_target_evidence(session, session.get(Client, 8), policy)
            continue
        report_updater_event(session, deployment_id=deployment.id,
            credential_id=credentials[deployment.client_id], event_id=str(uuid4()), event_type="succeeded",
            payload={"observed_release_id":policy.target["target_release_id"],
                     "observed_release_sequence":policy.target["target_release_sequence"],
                     "observed_previous_release_id":policy.source["target_release_id"]})
        session.commit()
        assert deployment.state == "succeeded"
        managed.require_target_evidence(session, session.get(Client, deployment.client_id), policy)
        with pytest.raises(managed.ManagedRolloutDenied):
            managed.require_source_evidence(session, session.get(Client, deployment.client_id), policy)
    assert len(session.exec(select(AuditLog).where(
        AuditLog.action == "clientflow_managed_deployment_authorized")).all()) == (2 if recover else 3)
    if recover:
        payload["targets"] = [payload["targets"][0]]
        retry = http.post(path, json=payload)
        assert retry.status_code == 201, retry.text
        assert retry.json()["deployments"][0]["client_id"] == 8
    else:
        accept_path = path + "/physical-acceptance"
        acceptance = {"client_id":7,"tested_by_user_id":2,"expected_revision":policy.revision,
            "target_release_id":policy.target["target_release_id"],
            "expected_bundle_sha256":policy.target["bundle_sha256"],"physical_verified":True,
            "recovery_verified":True,"pilot_reference":"ci-physical-test-001",
            "recovery_reference":"ci-recovery-test-001","recovery_deployment_id":recovery_deployment_id,
            "password":"correct-password"}
        if single_admin:
            acceptance.update(tested_by_user_id=1, approval_mode="self")
        else:
            session.add(User(id=2, username="test-independent", email="tester@example.invalid",
                             hashed_password="stored", role="superadmin", is_active=True))
        status_row = session.get(ClientDomainStatus, "test-status-row-7")
        status_row.agent_version = policy.target["target_version"]
        status_row.reported_at = datetime.now(timezone.utc).replace(tzinfo=None)
        session.add(status_row)
        session.commit()
        assert http.post(accept_path,json=acceptance).status_code == 409  # policy still enabled
        monkeypatch.setattr(managed, "current_policy", lambda: policy)
        monkeypatch.setattr(managed, "load_registry", lambda: closed_registry)
        preview_path = accept_path + "/clients/7/preview"
        preview = http.get(preview_path).json()
        assert preview["available"] is True
        assert [(row["id"], row["approval_mode"]) for row in preview["testers"]] == (
            [(1, "self")] if single_admin else [(1, "self"), (2, "independent")])
        assert preview["bundle_sha256"] == policy.target["bundle_sha256"]
        assert [row["deployment_id"] for row in preview["recovery_proofs"]] == [recovery_deployment_id]
        assert http.post(accept_path,json={**acceptance,"recovery_deployment_id":str(uuid4())}).status_code == 409
        assert http.get(accept_path + "/clients/8/preview").json()["available"] is False
        assert http.post(accept_path,json={**acceptance,"tested_by_user_id":1,"approval_mode":"independent"}).status_code == 409
        assert http.post(accept_path,json={**acceptance,"tested_by_user_id":2,"approval_mode":"self"}).status_code == 409
        assert http.post(accept_path,json={**acceptance,"recovery_verified":False}).status_code == 409
        accepted = http.post(accept_path,json=acceptance)
        assert accepted.status_code == 201, accepted.text
        assert accepted.json()["promotion_applied"] is False
        assert accepted.json()["approval_mode"] == ("self" if single_admin else "independent")
        assert accepted.json()["independent_review"] is (not single_admin)
        from service1.clientflow_release_admin_models import ClientFlowPhysicalAcceptance
        record = session.get(ClientFlowPhysicalAcceptance, accepted.json()["acceptance_id"])
        assert record.actor_user_id == 1
        assert record.evidence["machine_recovery"]["deployment_id"] == recovery_deployment_id
        assert record.evidence["tested_by_user_id"] == (1 if single_admin else 2)
        assert record.evidence["independent_review"] is (not single_admin)
        log = session.exec(select(AuditLog).where(
            AuditLog.action == "clientflow_managed_physical_acceptance")).one()
        assert log.details["approval_mode"] == accepted.json()["approval_mode"]
        assert log.details["independent_review"] is (not single_admin)
        assert http.post(accept_path,json=acceptance).status_code == 409
        assert session.get(ClientFlowReleaseControl, 1).revision == policy.revision
        assert http.get(preview_path).json()["acceptance_id"] == accepted.json()["acceptance_id"]
        now = datetime.now(timezone.utc)
        proposal = managed.review_promotion(session, now=now)
        assert proposal["mode"] == "source" and proposal["database_dependencies_verified"] is True
        args = dict(now=now, expected_acceptance_id=accepted.json()["acceptance_id"],
                    expected_revision=policy.revision + 1)
        with pytest.raises(managed.ManagedRolloutDenied):
            managed.apply_closed_promotion(session, **args)
        session.rollback()
        monkeypatch.setattr(managed, "load_catalog", lambda: proposal["catalog"])
        assert managed.review_promotion(session, now=now)["mode"] == "pending"
        # A live provisioning grant must block promotion even with valid acceptance.
        grant = EnrollmentToken(code_hash="synthetic", expires_at=now.replace(tzinfo=None)+timedelta(hours=1))
        session.add(grant)
        session.flush()
        with pytest.raises(managed.ManagedRolloutDenied, match="Aktiv enrollment"):
            managed.apply_closed_promotion(session, **args)
        session.rollback()
        result = managed.apply_closed_promotion(session, **args)
        assert result["control_changed"] is True
        session.commit()
        control = session.get(ClientFlowReleaseControl, 1)
        assert control.stable_release_id == policy.target["target_release_id"]
        assert control.revision == policy.revision + 1
        assert not any((control.cutover_enabled, control.fleet_open, control.fresh_install_open))
        assert managed.apply_closed_promotion(session, **args)["control_changed"] is False
        assert len(session.exec(select(AuditLog).where(
            AuditLog.action == "clientflow_managed_closed_standard_promoted")).all()) == 1


@pytest.mark.parametrize("environment,local_repair",
                         [("sqlite",False),("sqlite",True),("postgresql",True)],
                         indirect=["environment"])
def test_forward_qualification_order_arm_rollback_and_acceptance(environment, monkeypatch, local_repair):
    """Real DB/order/events/acceptance; only binary artifact inspection is mocked."""
    from datetime import timedelta, timezone
    from io import BytesIO
    from uuid import uuid4
    from service1 import clientflow_managed_rollout as managed
    from service1 import clientflow_qualification_authority as qualification
    from service1 import clientflow_qualification_artifact as artifacts
    from service1.clientflow_closed_standard_1251 import closed_standard_catalog
    from service1.clientflow_deployments import append_event, authorize_activation, report_updater_event
    from service1.clientflow_qualification_evidence import classify_recovery

    http, session = environment
    from scripts.tests.qualification_registry_fixture import baseline_registry
    registry = baseline_registry()
    monkeypatch.setattr(managed, "load_registry", baseline_registry)
    primary = managed.current_policy()
    registry["active"]["enabled"] = False
    candidate = deepcopy(registry["releases"][-1])
    incoming = "clientflow-1.4.3-seq-1253"
    candidate["snapshot"].update(target_release_id=incoming, target_version="1.4.3",
                                 target_release_sequence=1253, bundle_sha256="b"*64)
    candidate["release"].update(release_id=incoming, revision=incoming, version="1.4.3",
                                release_sequence=1253, min_current_version="1.4.2", max_current_version="1.4.2")
    candidate["approval"]["github_release_tag"] = incoming + "-fixture"
    registry["releases"].append(candidate)
    registry["transitions"].append({"source_release_id":primary.target["target_release_id"],
        "target_release_id":incoming,"revision":primary.revision+1})
    monkeypatch.setattr(managed,"load_registry",lambda:deepcopy(registry))
    monkeypatch.setattr(managed,"load_catalog",closed_standard_catalog)
    monkeypatch.setattr(managed,"require_store",lambda p:dict(p.target))
    monkeypatch.setattr(artifacts,"open_qualification_artifact",lambda snapshot:(None,BytesIO(b"fixture")))
    monkeypatch.setenv("CLIENTFLOW_FRESH_INSTALL_SUSPENDED","1")
    monkeypatch.setenv("CLIENTFLOW_SIGNED_ROLLBACK_ENABLED","false")
    from service1.clientflow_pilot_1251 import CONFLICTING_FLAGS
    for flag in CONFLICTING_FLAGS:
        monkeypatch.delenv(flag,raising=False)
    monkeypatch.delenv(qualification.ENABLE_FLAG,raising=False)

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    control = session.get(ClientFlowReleaseControl,1)
    control.stable_release_id = primary.source["target_release_id"]
    control.stable_bundle_sha256 = primary.source["bundle_sha256"]
    control.revision = primary.revision
    session.add(control)
    status_row = session.get(ClientDomainStatus,"test-status-row-3")
    status_row.agent_version = primary.target["target_version"]
    status_row.reported_at = now
    session.add(status_row)
    from tests.test_clientflow_update_auth_crypto import _key_material, _dpop
    private, public_pem, key_id, jwk, thumbprint = _key_material()
    credential = str(uuid4())
    session.add(ClientFlowUpdateCredential(id=credential,client_id=3,key_id=key_id,
                    public_key_pem=public_pem,created_at=now))
    original = ClientFlowDeployment(id=str(uuid4()),client_id=3,**primary.target,
        requested_by_user_id=1,requested_at=now-timedelta(hours=2),state_updated_at=now-timedelta(hours=1),
        completed_at=now-timedelta(hours=1),state="succeeded",allow_downgrade=False,
        observed_release_id=primary.target["target_release_id"],
        observed_release_sequence=primary.target["target_release_sequence"],
        observed_previous_release_id=primary.source["target_release_id"])
    session.add(original)
    session.flush()
    append_event(session,deployment_id=original.id,event_type="managed_forward_authorized",
                 payload=managed.authorization_payload(primary))
    append_event(session,deployment_id=original.id,event_type="succeeded",credential_id=credential,
                 payload={"observed_release_id":original.observed_release_id,
                    "observed_release_sequence":original.observed_release_sequence,
                    "observed_previous_release_id":original.observed_previous_release_id})
    session.commit()

    path = "/api/clientflow/standard-deployments/qualification"
    preview_path = path+"/clients/3/preview"
    body = {"client_id":3,"expected_source_version":primary.target["target_version"],
            "expected_organization_id":None,"expected_revision":primary.revision,
            "target_release_id":incoming,"expected_bundle_sha256":"b"*64,
            "confirmed":True,"local_console_ready":True,"password":"correct-password"}
    assert http.get(preview_path).json()["available"] is False
    assert http.post(path,json=body).status_code == 409
    monkeypatch.setenv(qualification.ENABLE_FLAG,"1")
    preview = http.get(preview_path).json()
    assert preview["available"] is True, preview
    assert preview["ordinary_rollout_authorized"] is False
    assert http.post(path,json={**body,"local_console_ready":False}).status_code == 409
    assert http.post(path,json={**body,"expected_bundle_sha256":"c"*64}).status_code == 409
    result = http.post(path,json=body)
    assert result.status_code == 201,result.text
    data = result.json()
    assert data["awaiting_client_arm"] is True and data["ordinary_rollout_authorized"] is False
    row = session.get(ClientFlowDeployment,data["deployment_id"])
    assert not qualification.visible_to_updater(session,row,credential)
    assert not managed.admit_queued_deployment(session,row,credential)
    with pytest.raises(managed.ManagedRolloutDenied):
        managed.require_access(session,row)
    session.rollback()
    assert http.post(path,json=body).status_code == 409
    row = session.get(ClientFlowDeployment,data["deployment_id"])
    document = qualification.preview_arm(session,row,credential)
    with pytest.raises(managed.ManagedRolloutDenied):
        qualification.preview_arm(session,row,str(uuid4()))
    session.rollback()
    with pytest.raises(managed.ManagedRolloutDenied):
        qualification.arm(session,row,credential,"c"*64)
    session.rollback()
    row = qualification.arm(session,row,credential,qualification.receipt_digest(document))
    session.commit()
    assert qualification.visible_to_updater(session,row,credential)
    assert managed.admit_queued_deployment(session,row,credential)
    managed.require_access(session,row)
    for event_type in ("download_started","bundle_verified","staged"):
        report_updater_event(session,deployment_id=row.id,credential_id=credential,
                            event_id=str(uuid4()),event_type=event_type)
    authorize_activation(session,deployment_id=row.id,credential_id=credential,event_id=str(uuid4()))
    # Closing the window must not prevent authentic reporting of real rollback.
    monkeypatch.delenv(qualification.ENABLE_FLAG)
    report_updater_event(session,deployment_id=row.id,credential_id=credential,event_id=str(uuid4()),
                         event_type="health_check_started",payload={"release_id":incoming})
    if local_repair:
        from service1.remote_desktop_v2_models import RemoteDesktopClient, RemoteDesktopCredential
        from service1.routers import clientflow_update as update_route
        from service1.clientflow_update_auth import issue_update_access_token, normalize_scopes
        from service1 import clientflow_local_repair as repair, native_rdp_admission as admission
        from service1.clientflow_deployments import unacknowledged_recovery_failure
        # Same closed catalog in both the order and native RDP modules.
        # The fixture otherwise intentionally uses a historic 1248 catalog.
        monkeypatch.setattr(admission, "load_catalog", closed_standard_catalog)
        # Real SQLite / isolated PostgreSQL events, actual DPoP consumption,
        # actual admin endpoint, and production native RDP admission.
        session.add(RemoteDesktopClient(id=3, status="approved", created_at=now))
        session.add(RemoteDesktopCredential(id=str(uuid4()), client_id=3,
                    secret_hash="fixture", created_at=now))
        report_updater_event(session,deployment_id=row.id,credential_id=credential,
            event_id=str(uuid4()),event_type="recovery_failed",payload={
                "failure_code":"local_activation_recovery_failed",
                "failure_message":"physical fixture"})
        session.commit()
        ident = row.id
        inventory = repair.pending_repair_inventory(session)
        assert inventory == {"pending_recoveries": [{"id":ident,"client_id":3,"client_name":"Viborg1",
            "target_version":row.target_version,"state":"recovery_failed","repair_stage":"awaiting_client"}],
            "pending_recoveries_complete":True}
        assert admission.release_eligibility(session,client_id=3) == "installation_in_progress_or_failed"
        http.app.include_router(update_route.router,prefix="/api")
        token, _ = issue_update_access_token(credential=session.get(ClientFlowUpdateCredential,credential),
            client=session.get(Client,3),scopes=normalize_scopes("deployment:read deployment:report"),dpop_thumbprint=thumbprint)
        endpoint = "/api/clientflow-update/deployments/"+ident+"/local-repair"
        admin_path = "/api/clientflow/standard-deployments/local-repair/"+ident
        def headers(method,path):
            return {"Authorization":"DPoP "+token,
                    "DPoP":_dpop(private,jwk,method=method,htu="http://testserver"+path,access_token=token)}
        assert http.get(endpoint).status_code == 401
        terminal_path = "/api/clientflow-update/deployments/"+ident+"/pre-activation-terminal"
        assert http.get(terminal_path,headers=headers("GET",terminal_path)).status_code == 409
        rollback_path = "/api/clientflow-update/deployments/"+ident+"/rollback-terminal"
        assert http.get(rollback_path,headers=headers("GET",rollback_path)).status_code == 409
        closure_path = "/api/clientflow-update/deployments/"+ident+"/qualification-staging-close"
        assert http.get(closure_path,headers=headers("GET",closure_path)).status_code == 409
        preview = http.get(endpoint,headers=headers("GET",endpoint))
        assert preview.status_code == 200, preview.text
        assert preview.json()["stage"] == "awaiting_client"
        historical = managed.historical_order_policy(session,row)
        proof = repair.proof_document(row,historical,"c"*64,1253)
        proof_sha = repair.digest(proof)
        body_report = {"journal_sha256":"c"*64,"highest_release_sequence":1253,"proof_sha256":proof_sha}
        ack_body = {"proof_sha256":proof_sha,"confirmed":True,"reason":"Physical restoration verified",
                    "password":"correct-password"}
        assert http.post(admin_path+"/acknowledge",json=ack_body).status_code == 409
        assert http.post(endpoint+"-finalize",headers=headers("POST",endpoint+"-finalize"),
                         json={"proof_sha256":proof_sha}).status_code == 409
        assert http.post(endpoint,headers=headers("POST",endpoint),
                         json={**body_report,"proof_sha256":"a"*64}).status_code == 409
        signed = headers("POST",endpoint)
        report = http.post(endpoint,headers=signed,json=body_report)
        assert report.status_code == 200, report.text
        assert report.json()["stage"] == "awaiting_admin"
        session.expire_all()
        assert repair.pending_repair_inventory(session)["pending_recoveries"][0]["repair_stage"] == "awaiting_admin"
        assert http.post(endpoint,headers=signed,json=body_report).status_code == 401
        assert http.post(endpoint,headers=headers("POST",endpoint),json=body_report).status_code == 200
        assert http.post(admin_path+"/acknowledge",json={**ack_body,"confirmed":False}).status_code == 409
        assert http.post(admin_path+"/acknowledge",json={**ack_body,"password":"wrong"}).status_code == 403
        ack = http.post(admin_path+"/acknowledge",json=ack_body)
        assert ack.status_code == 200, ack.text
        assert ack.json()["stage"] == "awaiting_local_finalize"
        session.expire_all()
        assert repair.pending_repair_inventory(session)["pending_recoveries"][0]["repair_stage"] == "awaiting_local_finalize"
        assert unacknowledged_recovery_failure(session,client_id=3).id == ident
        assert admission.release_eligibility(session,client_id=3) == "installation_in_progress_or_failed"
        final_path=endpoint+"-finalize"
        for _ in range(2):
            final = http.post(final_path,headers=headers("POST",final_path),json={"proof_sha256":proof_sha})
            assert final.status_code == 200, final.text
            assert final.json()["stage"] == "finalized"
        session.expire_all()
        assert session.get(ClientFlowDeployment,ident).state == "recovery_failed"
        assert unacknowledged_recovery_failure(session,client_id=3) is None
        assert repair.pending_repair_inventory(session) == {"pending_recoveries": [], "pending_recoveries_complete":True}
        managed.require_installed_evidence(session,session.get(Client,3),primary.target)
        assert admission.release_eligibility(session,client_id=3) == "eligible"
        assert all(len(managed._events(session,ident,kind)) == 1 for kind in (repair.REPORT,repair.ACK,repair.FINAL))
        with pytest.raises(managed.ManagedRolloutDenied):
            classify_recovery(session,session.get(ClientFlowDeployment,ident),primary)
        accept_path="/api/clientflow/standard-deployments/managed/physical-acceptance"
        assert http.get(accept_path+"/clients/3/preview").json()["available"] is False
        assert session.get(ClientFlowReleaseControl,1).revision == primary.revision
        return
    recovery = {"failed_release_id":incoming,"restored_release_id":primary.target["target_release_id"]}
    for event_type in ("rollback_started","rolled_back"):
        report_updater_event(session,deployment_id=row.id,credential_id=credential,
                             event_id=str(uuid4()),event_type=event_type,payload=recovery)
    session.commit()
    assert classify_recovery(session,row,primary)["kind"] == "outgoing_qualification_restore"
    from service1.routers import clientflow_update as update_route
    from service1.clientflow_update_auth import issue_update_access_token, normalize_scopes
    http.app.include_router(update_route.router,prefix="/api")
    token, _ = issue_update_access_token(credential=session.get(ClientFlowUpdateCredential,credential),
        client=session.get(Client,3),scopes=normalize_scopes("deployment:read"),dpop_thumbprint=thumbprint)
    rollback_path = "/api/clientflow-update/deployments/"+row.id+"/rollback-terminal"
    assert http.get(rollback_path).status_code == 401
    signed = {"Authorization":"DPoP "+token,
        "DPoP":_dpop(private,jwk,method="GET",htu="http://testserver"+rollback_path,access_token=token)}
    terminal = http.get(rollback_path,headers=signed)
    assert terminal.status_code == 200, terminal.text
    assert terminal.json()["deployment"]["id"] == row.id
    assert terminal.json()["deployment"]["state"] == "rolled_back"
    assert terminal.json()["restored_release_id"] == recovery["restored_release_id"]
    assert http.get(rollback_path,headers=signed).status_code == 401
    closure_path = "/api/clientflow-update/deployments/"+row.id+"/qualification-staging-close"
    assert http.get(closure_path).status_code == 401
    closure = http.get(closure_path,headers={"Authorization":"DPoP "+token,
        "DPoP":_dpop(private,jwk,method="GET",htu="http://testserver"+closure_path,access_token=token)})
    assert closure.status_code == 200, closure.text
    closure_proof = closure.json()
    assert closure_proof["receipt"] == document
    assert closure_proof["recovery"] == classify_recovery(session,row,primary)
    assert closure_proof["source"] == primary.target
    assert closure_proof["target"]["target_release_id"] == incoming
    assert closure_proof["deployment_authorized"] is False
    managed.require_physical_target(session,3,primary)
    accept_path="/api/clientflow/standard-deployments/managed/physical-acceptance"
    assert http.get(accept_path+"/clients/3/preview").json()["available"] is True
    accepted=http.post(accept_path,json={"client_id":3,"tested_by_user_id":1,"approval_mode":"self",
        "expected_revision":primary.revision,"target_release_id":primary.target["target_release_id"],
        "expected_bundle_sha256":primary.target["bundle_sha256"],"physical_verified":True,
        "recovery_verified":True,"pilot_reference":"ci-physical-test-001","recovery_reference":"ci-recovery-test-001",
        "recovery_deployment_id":row.id,"password":"correct-password"})
    assert accepted.status_code == 201, accepted.text
    proposal=managed.review_promotion(session,now=datetime.now(timezone.utc))
    assert proposal["machine_recovery"]["deployment_id"] == row.id
    assert session.get(ClientFlowReleaseControl,1).revision == primary.revision


@pytest.mark.parametrize("environment", ["sqlite", "postgresql"], indirect=True)
def test_incoming_same_artifact_qualification_then_normal_retry_and_acceptance(environment, monkeypatch):
    """Actual DB/API authority; simulated updater observations, never physical proof."""
    from datetime import timedelta, timezone
    from io import BytesIO
    from uuid import uuid4
    from service1 import clientflow_managed_rollout as managed
    from service1 import clientflow_qualification_authority as qualification
    from service1 import clientflow_qualification_artifact as artifacts
    from service1.clientflow_managed_release_registry import (
        load_registry, closed_managed_catalog, transition_record,
    )
    from service1.clientflow_deployments import append_event, authorize_activation, report_updater_event
    from service1.clientflow_qualification_evidence import classify_recovery
    from service1 import clientflow_managed_release_registry as registry_module
    from scripts.tests.qualification_registry_fixture import pre_1255_registration_registry

    # This scenario exercises the historical incoming edge, before a new
    # outgoing candidate existed. Patch the underlying loader only for this
    # test so all imported registry consumers see the same frozen source.
    monkeypatch.setattr(registry_module, "_load", pre_1255_registration_registry)
    http, session = environment
    registry = load_registry()
    registry["active"]["enabled"] = False
    monkeypatch.setattr(managed, "load_registry", lambda: deepcopy(registry))
    policy = managed.current_policy()
    catalog = closed_managed_catalog(registry, policy.source["target_release_id"])
    monkeypatch.setattr(managed, "load_catalog", lambda: deepcopy(catalog))
    monkeypatch.setattr(route, "load_catalog", lambda: deepcopy(catalog))
    monkeypatch.setattr(managed, "require_store", lambda p: dict(p.target))
    monkeypatch.setattr(artifacts, "load_registry", lambda: deepcopy(registry))
    calls = []
    def open_retained(row):
        assert row["snapshot"] == policy.target
        calls.append(row["snapshot"])
        return None, BytesIO(b"synthetic-not-release-bytes")
    monkeypatch.setattr(artifacts, "_open_retained_qualification", open_retained)
    monkeypatch.setenv("CLIENTFLOW_FRESH_INSTALL_SUSPENDED", "1")
    monkeypatch.setenv("CLIENTFLOW_SIGNED_ROLLBACK_ENABLED", "false")
    from service1.clientflow_pilot_1251 import CONFLICTING_FLAGS
    for flag in CONFLICTING_FLAGS:
        monkeypatch.delenv(flag, raising=False)
    monkeypatch.setenv(qualification.MODE_FLAG, "incoming")
    monkeypatch.setenv(qualification.CLIENT_FLAG, "3")
    monkeypatch.delenv(qualification.ENABLE_FLAG, raising=False)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    control = session.get(ClientFlowReleaseControl, 1)
    control.stable_release_id = policy.source["target_release_id"]
    control.stable_bundle_sha256 = policy.source["bundle_sha256"]
    control.revision = policy.revision
    session.add(control)
    status_row = session.get(ClientDomainStatus, "test-status-row-3")
    status_row.agent_version = policy.source["target_version"]
    status_row.reported_at = now
    session.add(status_row)
    from tests.test_clientflow_update_auth_crypto import _key_material, _dpop
    private, public_pem, key_id, jwk, thumbprint = _key_material()
    credential = str(uuid4())
    session.add(ClientFlowUpdateCredential(id=credential, client_id=3,
        key_id=key_id, public_key_pem=public_pem, created_at=now))
    # Durable historical source installation, linked to the exact earlier edge.
    edges = [edge for edge in registry["transitions"]
        if edge["target_release_id"] == policy.source["target_release_id"]]
    assert len(edges) == 1
    edge = edges[0]
    source, target = transition_record(registry, source=edge["source_release_id"],
        target=edge["target_release_id"], revision=edge["revision"])
    previous = managed.ReleasePolicy(source["snapshot"], target["snapshot"],
        target["release"], edge["revision"], False)
    original = ClientFlowDeployment(id=str(uuid4()), client_id=3, **previous.target,
        requested_by_user_id=1, allow_downgrade=False, requested_at=now-timedelta(hours=2),
        state_updated_at=now-timedelta(hours=1), completed_at=now-timedelta(hours=1), state="succeeded",
        observed_release_id=previous.target["target_release_id"],
        observed_release_sequence=previous.target["target_release_sequence"],
        observed_previous_release_id=previous.source["target_release_id"])
    session.add(original)
    session.flush()
    append_event(session, deployment_id=original.id, event_type="managed_forward_authorized",
                 payload=managed.authorization_payload(previous))
    append_event(session, deployment_id=original.id, event_type="succeeded", credential_id=credential,
        payload={"observed_release_id":original.observed_release_id,
            "observed_release_sequence":original.observed_release_sequence,
            "observed_previous_release_id":original.observed_previous_release_id})
    session.commit()

    path = "/api/clientflow/standard-deployments/qualification"
    preview_path = path + "/clients/3/preview"
    body = {"client_id":3, "expected_source_version":policy.source["target_version"],
            "expected_organization_id":None, "expected_revision":policy.revision,
            "target_release_id":policy.target["target_release_id"],
            "expected_bundle_sha256":policy.target["bundle_sha256"],
            "confirmed":True, "local_console_ready":True, "password":"correct-password"}
    assert http.get(preview_path).json()["available"] is False
    assert http.post(path, json=body).status_code == 409
    assert not calls
    monkeypatch.setenv(qualification.ENABLE_FLAG, "1")
    assert http.get(path + "/clients/4/preview").json()["available"] is False
    assert http.post(path, json={**body, "client_id":4}).status_code == 409
    preview = http.get(preview_path).json()
    assert preview["available"] is True, preview
    assert preview["source"] == policy.source and preview["target"] == policy.target
    assert preview["ordinary_rollout_authorized"] is False
    result = http.post(path, json=body)
    assert result.status_code == 201, result.text
    ident = result.json()["deployment_id"]
    row = session.get(ClientFlowDeployment, ident)
    assert not qualification.visible_to_updater(session, row, credential)
    document = qualification.preview_arm(session, row, credential)
    qualification.arm(session, row, credential, qualification.receipt_digest(document))
    session.commit()
    assert managed.admit_queued_deployment(session, row, credential)
    managed.require_access(session, row)
    def report(deployment, kind, payload=None):
        report_updater_event(session, deployment_id=deployment.id, credential_id=credential,
            event_id=str(uuid4()), event_type=kind, payload=payload or {})
    for kind in ("download_started", "bundle_verified", "staged"):
        report(row, kind)
    authorize_activation(session, deployment_id=row.id, credential_id=credential, event_id=str(uuid4()))
    monkeypatch.delenv(qualification.ENABLE_FLAG)
    report(row, "health_check_started", {"release_id":policy.target["target_release_id"]})
    recovery = {"failed_release_id":policy.target["target_release_id"],
                "restored_release_id":policy.source["target_release_id"]}
    for kind in ("rollback_started", "rolled_back"):
        report(row, kind, recovery)
    session.commit()
    proof = classify_recovery(session, row, policy)
    assert proof["kind"] == "incoming_failed_update"
    assert proof["failed_bundle_sha256"] == policy.target["bundle_sha256"]
    managed.require_source_evidence(session, session.get(Client, 3), policy)

    # Same immutable release identity in the ordinary retry; no new artifact.
    registry["active"]["enabled"] = True
    ordinary = "/api/clientflow/standard-deployments/managed"
    order = {"target_release_id":policy.target["target_release_id"],
        "expected_bundle_sha256":policy.target["bundle_sha256"], "expected_revision":policy.revision,
        "confirmed":True, "password":"correct-password",
        "organization_scope":{"kind":"all", "organization_id":None},
        "targets":[{"client_id":3,"expected_source_version":policy.source["target_version"],
                    "expected_organization_id":None}]}
    retry = http.post(ordinary, json=order)
    assert retry.status_code == 201, retry.text
    final = session.get(ClientFlowDeployment, retry.json()["deployments"][0]["deployment_id"])
    assert final.id != ident and final.bundle_sha256 == row.bundle_sha256
    assert managed.admit_queued_deployment(session, final, credential)
    session.commit()
    for kind in ("download_started", "bundle_verified", "staged"):
        report(final, kind)
    authorize_activation(session, deployment_id=final.id, credential_id=credential, event_id=str(uuid4()))
    report(final, "health_check_started", {"release_id":policy.target["target_release_id"]})
    report(final, "succeeded", {"observed_release_id":policy.target["target_release_id"],
        "observed_release_sequence":policy.target["target_release_sequence"],
        "observed_previous_release_id":policy.source["target_release_id"]})
    status_row = session.get(ClientDomainStatus, "test-status-row-3")
    status_row.agent_version = policy.target["target_version"]
    status_row.reported_at = datetime.now(timezone.utc).replace(tzinfo=None)
    session.add(status_row)
    session.commit()
    registry["active"]["enabled"] = False
    acceptance_path = ordinary + "/physical-acceptance"
    preview = http.get(acceptance_path + "/clients/3/preview").json()
    assert preview["available"] is True, preview
    assert preview["recovery_proofs"] == [proof]
    acceptance = {"client_id":3,"tested_by_user_id":1,"approval_mode":"self",
        "expected_revision":policy.revision, "target_release_id":policy.target["target_release_id"],
        "expected_bundle_sha256":policy.target["bundle_sha256"], "physical_verified":True,
        "recovery_verified":True, "pilot_reference":"ci-incoming-physical-fixture",
        "recovery_reference":"ci-incoming-recovery-fixture", "recovery_deployment_id":ident,
        "password":"correct-password"}
    accepted = http.post(acceptance_path, json=acceptance)
    assert accepted.status_code == 201, accepted.text
    assert accepted.json()["promotion_applied"] is False
    saved = session.get(ClientFlowPhysicalAcceptance, accepted.json()["acceptance_id"])
    assert saved.evidence["machine_recovery"] == proof
    assert session.get(ClientFlowReleaseControl, 1).revision == policy.revision
    assert session.get(ClientFlowDeployment, ident).state == "rolled_back"
    assert session.get(ClientFlowDeployment, final.id).state == "succeeded"

    # The same real updater identity may review local retention only after
    # closed standard promotion. No deletion permit is ever returned.
    from service1.routers import clientflow_update as update_route
    from service1.clientflow_update_auth import issue_update_access_token, normalize_scopes
    http.app.include_router(update_route.router, prefix="/api")
    token, _ = issue_update_access_token(credential=session.get(ClientFlowUpdateCredential, credential),
        client=session.get(Client, 3), scopes=normalize_scopes("deployment:read"), dpop_thumbprint=thumbprint)
    retention_path = "/api/clientflow-update/local-retention/review"
    def retention_headers():
        return {"Authorization": "DPoP " + token,
                "DPoP": _dpop(private, jwk, method="POST",
                    htu="http://testserver" + retention_path, access_token=token)}
    records = [{**entry["snapshot"], "manifest_sha256": "a"*64} for entry in registry["releases"]]
    report = {"active_release_id": policy.target["target_release_id"],
              "previous_release_id": policy.source["target_release_id"],
              "highest_release_sequence": policy.target["target_release_sequence"], "records": records}
    assert http.post(retention_path, json=report).status_code == 401
    assert http.post(retention_path, headers=retention_headers(), json=report).status_code == 409
    stamp = datetime.now(timezone.utc)
    proposal = managed.review_promotion(session, now=stamp)
    monkeypatch.setattr(managed, "load_catalog", lambda: proposal["catalog"])
    managed.apply_closed_promotion(session, now=stamp,
        expected_acceptance_id=saved.id, expected_revision=policy.revision+1)
    session.commit()
    signed = retention_headers()
    reviewed = http.post(retention_path, headers=signed, json=report)
    assert reviewed.status_code == 200, reviewed.text
    result = reviewed.json()
    assert result["client_id"] == 3 and result["credential_id"] == credential
    assert result["deployment_id"] == final.id
    assert set(result["protected_release_ids"]) == {
        policy.source["target_release_id"], policy.target["target_release_id"]}
    assert {row["release_id"] for row in result["review_candidates"]} == {
        row["target_release_id"] for row in records} - set(result["protected_release_ids"])
    assert result["central_dependencies_reviewed"] is True
    assert result["durable_reservation_required"] is True
    assert result["deletion_authorized"] is False
    assert result["automatic_cleanup_enabled"] is False
    assert http.post(retention_path, headers=signed, json=report).status_code == 401
    bad = deepcopy(report)
    bad["previous_release_id"] = report["active_release_id"]
    assert http.post(retention_path, headers=retention_headers(), json=bad).status_code == 409
    bad = deepcopy(report)
    bad["records"][0]["bundle_sha256"] = "f"*64
    assert http.post(retention_path, headers=retention_headers(), json=bad).status_code == 409
    bad = deepcopy(report)
    bad["records"].append(bad["records"][0])
    assert http.post(retention_path, headers=retention_headers(), json=bad).status_code == 409
    bad = deepcopy(report)
    unknown = {**records[0], "target_release_id": "clientflow-1.0.0-seq-1",
               "target_version": "1.0.0", "target_release_sequence": 1}
    bad["records"].append(unknown)
    held = http.post(retention_path, headers=retention_headers(), json=bad)
    assert held.status_code == 200, held.text
    assert held.json()["held_releases"] == [{"release_id": unknown["target_release_id"],
        "reason": "unregistered_historical_release"}]
    assert held.json()["deletion_authorized"] is False
    assert session.get(ClientFlowReleaseControl, 1).revision == policy.revision+1

    # Read-only rollback review on the actual managed installation history.
    # Artifact IO is separately verified by the bounded trust-reader tests.
    from service1 import clientflow_rollback_readiness as rollback_readiness
    from service1 import clientflow_rollback_signing as rollback_signing
    http.app.include_router(route.managed_router, prefix="/api")
    def historical_trust(record):
        assert record["snapshot"] == policy.target
        return {"schema_version": 1, "enabled": False, "keys": []}
    monkeypatch.setattr(rollback_readiness, "approved_source_trust", historical_trust)
    monkeypatch.setattr(rollback_signing, "configured_public_identity", lambda: {
        "key_id": "a"*32, "public_key_b64": "synthetic-public-identity"})
    preview = http.get("/api/clientflow/release-administration/rollback/clients/3/preview")
    assert preview.status_code == 200, preview.text
    rollback = preview.json()
    assert rollback["source"] == policy.target and rollback["target"] == policy.source
    checks = {row["id"]: row["verified"] for row in rollback["checks"]}
    assert checks["approved_client"] and checks["operation_quiescence"] and checks["registered_predecessor"]
    assert checks["immutable_source_trust"] and not checks["source_accepts_signed_rollback"]
    assert not checks["pinned_signer_and_policy"]
    assert rollback["rollback_authorized"] is False
    assert rollback["execution_claim_verified"] is False
    assert rollback["local_predecessor_verified"] is False
    assert rollback["signing_enabled"] is False
    assert session.exec(select(ClientFlowRollbackPermit)).all() == []
    session.rollback()

    # Explicit default-closed preparation. Use synthetic signed trust only
    # for the future-release protocol test; never change historical bytes.
    from service1 import clientflow_managed_rollback_preparation as rbprep
    from service1.clientflow_retention_reservation import require_no_pending as shared_interlock
    from service1.clientflow_retention_reservation import RetentionReservationDenied as InterlockDenied
    prep_path="/api/clientflow/release-administration/rollback/clients/3/preparations"
    prep_body={"source_id":policy.target["target_release_id"],"target_id":policy.source["target_release_id"],
               "confirmed":True,"password":"correct-password"}
    monkeypatch.setenv(rbprep.FLAG,"false")
    assert http.post(prep_path,json=prep_body).status_code==409
    monkeypatch.setenv(rbprep.FLAG,"true")
    assert http.post(prep_path,json=prep_body).status_code==409  # historical trust disabled
    identity={"key_id":"a"*32,"public_key_b64":"synthetic-public-identity"}
    monkeypatch.setattr(rollback_readiness,"approved_source_trust",lambda record:{
        "schema_version":1,"enabled":True,"keys":[{**identity,"min_policy_revision":1,"minimum_safe_release_sequence":1239}]})
    created=http.post(prep_path,json=prep_body)
    assert created.status_code==200,created.text
    operation=created.json()
    operation_id=operation["request"]["operation_id"]
    assert operation["state"]=="requested" and operation["rollback_authorized"] is False
    assert http.post(prep_path,json=prep_body).json()==operation
    assert http.get(prep_path).json()["operation"]==operation
    assert http.get(prep_path).json()["recovery"]["credential_state"]=="original_active"
    from service1.clientflow_retention_remote_recovery import ROLLBACK_RECOVERY_ENABLED
    monkeypatch.setenv(ROLLBACK_RECOVERY_ENABLED,"false")
    remote_path=prep_path+"/"+operation_id
    remote_body={"request_sha256":operation["request_sha256"]}
    commands_before={row.id for row in session.exec(select(ClientCommand)).all()}
    tokens_before={row.id for row in session.exec(select(ClientFlowUpdateProvisioningToken)).all()}
    assert http.post(remote_path+"/remote-prepare",json=remote_body).status_code==409
    assert http.post(remote_path+"/remote-authorize",json={**remote_body,"confirmed":True,"password":"correct-password"}).status_code==409
    assert {row.id for row in session.exec(select(ClientCommand)).all()}==commands_before
    assert {row.id for row in session.exec(select(ClientFlowUpdateProvisioningToken)).all()}==tokens_before
    assert "remote_recovery" not in http.get(prep_path).json()
    nested_revocation=session.begin_nested()
    try:
        revoked=session.get(ClientFlowUpdateCredential,credential)
        revoked.revoked_at=datetime.now(timezone.utc).replace(tzinfo=None)
        session.add(revoked)
        session.flush()
        blocked=rbprep.operator_status(session,client_id=3)
        assert blocked["recovery"]=={"operation_id":operation_id,"credential_state":"original_revoked",
            "requires_recovery":True,"automatic_recovery_available":False,"local_claim_verified":False}
        with pytest.raises(rbprep.PreparationDenied,match="identity differs"):
            rbprep.cancel(session,client_id=3,operation_id=operation_id,
                actor_user_id=operation["request"]["actor_user_id"],request_sha256=operation["request_sha256"])
        # Exercise the shared provisioning engine without exposing an issuance
        # endpoint before the root broker supports rollback recovery.
        from service1.clientflow_update_auth import create_provisioning_token, consume_provisioning_token
        from service1.clientflow_update_auth import ClientFlowUpdateAuthError
        from service1 import clientflow_retention_reservation as recovery
        _,replacement_pem,replacement_kid,_,_=_key_material()
        arguments={"client":session.get(Client,3),"created_by_user_id":operation["request"]["actor_user_id"],
                   "reservation_sha256":operation["request_sha256"],"expected_key_id":replacement_kid}
        with pytest.raises(ClientFlowUpdateAuthError):
            create_provisioning_token(session,**arguments,retention_operation_id=operation_id)
        token_row,code=create_provisioning_token(session,**arguments,rollback_operation_id=operation_id)
        assert recovery.recovery_token_marker(session,token_row).payload["operation_kind"]=="rollback"
        _,wrong_pem,_,_,_=_key_material()
        with pytest.raises(ClientFlowUpdateAuthError):
            consume_provisioning_token(session,code=code,public_key_pem=wrong_pem)
        successor,_,_=consume_provisioning_token(session,code=code,public_key_pem=replacement_pem)
        assert successor.rotated_from_credential_id==credential
        assert recovery.recovery_key_receipt(session,operation_id=operation_id,public_key_pem=replacement_pem,
            operation_kind="rollback").id==successor.id
        with pytest.raises(InterlockDenied):
            recovery.recovery_key_receipt(session,operation_id=operation_id,public_key_pem=replacement_pem)
        assert rbprep.client_status(session,client_id=3,credential_id=successor.id,
            operation_id=operation_id)["operation"]==operation
        with pytest.raises(rbprep.PreparationDenied):
            rbprep.client_status(session,client_id=3,credential_id=credential,operation_id=operation_id)
        cancelled=rbprep.cancel(session,client_id=3,operation_id=operation_id,
            actor_user_id=arguments["created_by_user_id"],request_sha256=operation["request_sha256"])
        assert cancelled["state"]=="cancelled"
        with pytest.raises(InterlockDenied):
            shared_interlock(session,client_id=3)
        receipt=rbprep.CancellationReceipt(operation_id=operation_id,
            request_sha256=operation["request_sha256"],cancellation_sha256=rbprep.digest(cancelled["cancellation"]),
            state_sha256="a"*64,coordination_id=operation["request"]["coordination_id"],local_claim_released=True)
        ack=rbprep.acknowledge_cancellation(session,client_id=3,credential_id=successor.id,report=receipt)
        assert ack["ack"]["local_claim_released"] is True
        shared_interlock(session,client_id=3)
    finally:
        nested_revocation.rollback()
    session.rollback()
    with pytest.raises(InterlockDenied,match="rollbackforberedelse"):
        shared_interlock(session,client_id=3)
    session.rollback()
    prep_token,_=issue_update_access_token(credential=session.get(ClientFlowUpdateCredential,credential),
        client=session.get(Client,3),scopes=normalize_scopes("deployment:read deployment:report"),dpop_thumbprint=thumbprint)
    session.rollback()
    prep_status="/api/clientflow-update/managed-rollback/preparation/status"
    prep_observe="/api/clientflow-update/managed-rollback/preparation/observe"
    def prep_headers(path):
        return {"Authorization":"DPoP "+prep_token,"DPoP":_dpop(private,jwk,method="POST",
                htu="http://testserver"+path,access_token=prep_token)}
    assert http.post(prep_status,json={}).status_code==401
    assert http.post(prep_status,json={},headers=prep_headers(prep_status)).json()["operation"]==operation
    proof={"operation_id":operation_id,"request_sha256":operation["request_sha256"],
           "coordination_id":operation["request"]["coordination_id"],"inventory":report,"state_sha256":"a"*64}
    assert proof["coordination_id"]==rbprep.coordination_id(operation_id)
    assert http.post(prep_observe,json={**proof,"coordination_id":str(uuid4())},headers=prep_headers(prep_observe)).status_code==409
    changed=deepcopy(proof)
    changed["inventory"]["previous_release_id"]=policy.target["target_release_id"]
    assert http.post(prep_observe,json=changed,headers=prep_headers(prep_observe)).status_code==409
    observed=http.post(prep_observe,json=proof,headers=prep_headers(prep_observe))
    assert observed.status_code==200,observed.text
    prepared=observed.json()
    assert prepared["state"]=="prepared" and prepared["rollback_authorized"] is False
    assert http.post(prep_observe,json=proof,headers=prep_headers(prep_observe)).json()==prepared
    assert http.post(prep_observe,json={**proof,"state_sha256":"f"*64},headers=prep_headers(prep_observe)).status_code==409
    assert session.exec(select(ClientFlowRollbackPermit)).all()==[]
    session.rollback()
    # Exercise the new signing core in an uncommitted transaction, using an
    # actual Ed25519 key. No HTTP delivery is mounted and the real preparation
    # remains unchanged for the subsequent cancellation tests.
    from service1 import clientflow_managed_rollback_authority as rbexec
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, PrivateFormat, NoEncryption
    import base64
    key=Ed25519PrivateKey.generate()
    monkeypatch.setenv(rollback_signing.MANAGED_SIGNING_FLAG,"false")
    monkeypatch.setenv("CLIENTFLOW_ROLLBACK_SIGNING_KEY_PEM_B64",base64.b64encode(
        key.private_bytes(Encoding.PEM,PrivateFormat.PKCS8,NoEncryption())).decode("ascii"))
    # Undo the synthetic public identity function only for this test.
    from clientflow_release_format.rollback_permit import b64_encode, verify_envelope_structure, canonical_bytes
    import hashlib
    from cryptography.hazmat.primitives.serialization import PublicFormat
    real_identity={"key_id":hashlib.sha256(key.public_key().public_bytes(Encoding.DER,PublicFormat.SubjectPublicKeyInfo)).hexdigest()[:32],
                   "public_key_b64":b64_encode(key.public_key().public_bytes(Encoding.Raw,PublicFormat.Raw))}
    monkeypatch.setattr(rollback_signing,"configured_public_identity",lambda:real_identity)
    def verified_signing_trust(record, *, expected_manifest_sha256=None):
        assert record["snapshot"] == policy.target
        assert expected_manifest_sha256 in (None, "a"*64)
        return {"schema_version":1,"enabled":True,"keys":[{**real_identity,
            "min_policy_revision":1,"minimum_safe_release_sequence":1239}]}
    monkeypatch.setattr(rollback_readiness,"approved_source_trust",verified_signing_trust)
    monkeypatch.setattr(rbexec,"_verified_artifact",lambda record, manifest_sha256: None)
    prepared_row=session.get(ClientFlowDeploymentEvent,operation_id)
    signing_args={"client_id":3,"operation_id":operation_id,"request_sha256":operation["request_sha256"],
                  "proof_sha256":prepared["proof_sha256"]}
    actor_id=prepared_row.payload["request"]["actor_user_id"]
    with pytest.raises(rbprep.PreparationDenied):
        rbexec.approve(session,**signing_args,actor_user_id=actor_id,reason="Test rollback")
    session.rollback()
    monkeypatch.setenv(rollback_signing.MANAGED_SIGNING_FLAG,"true")
    with pytest.raises(rbprep.PreparationDenied):
        rbexec.approve(session,**{**signing_args,"proof_sha256":"f"*64},actor_user_id=actor_id,reason="Test rollback")
    session.rollback()
    approval=rbexec.approve(session,**signing_args,actor_user_id=actor_id,reason="Test rollback")
    assert approval["rollback_authorized"] is False
    assert rbexec.approve(session,**signing_args,actor_user_id=actor_id,reason="Test rollback")==approval
    with pytest.raises(rbprep.PreparationDenied):
        rbexec.fence_and_sign(session,**signing_args,credential_id=str(uuid4()),approval_sha256=approval["approval_sha256"])
    with pytest.raises(rbprep.PreparationDenied):
        rbexec.fence_and_sign(session,**signing_args,credential_id=credential,approval_sha256="f"*64)
    signed_args={**signing_args,"credential_id":credential,"approval_sha256":approval["approval_sha256"]}
    issued=rbexec.fence_and_sign(session,**signed_args)
    assert issued["rollback_authorized"] is False and issued["delivery_enabled"] is False
    assert "signed_envelope" not in issued
    permit=session.get(ClientFlowRollbackPermit,operation_id)
    envelope=permit.signed_envelope
    parsed,signature=verify_envelope_structure(envelope.encode("ascii"))
    key.public_key().verify(signature,canonical_bytes(parsed))
    assert parsed["permit_id"]==operation_id and parsed["update_credential_id"]==credential
    assert parsed["from_release_id"]==policy.target["target_release_id"]
    assert parsed["to_release_id"]==policy.source["target_release_id"]
    assert rbexec.fence_and_sign(session,**signed_args)==issued
    assert session.get(ClientFlowRollbackPermit,operation_id).signed_envelope==envelope
    events=session.exec(select(ClientFlowRollbackEvent).where(ClientFlowRollbackEvent.permit_id==operation_id)).all()
    assert len(events)==1 and events[0].details["approval_sha256"]==approval["approval_sha256"]
    with pytest.raises(rbprep.PreparationDenied,match="signed permit"):
        rbprep.cancel(session,client_id=3,operation_id=operation_id,actor_user_id=actor_id,
                      request_sha256=operation["request_sha256"])
    # Delivery is hard-closed until the whole protocol is released, even if
    # environment flags are set. Synthetic evidence tests below run only in
    # this uncommitted integration transaction.
    from service1 import clientflow_managed_rollback_delivery as rbdelivery
    from types import SimpleNamespace
    import uuid as rollback_uuid
    before=prepared_row.payload["request"]
    pairs=[{"release_id":r["target_release_id"],"manifest_sha256":r["manifest_sha256"],
            "source_tree_sha256":"a"*64,"prepared_runtime_sha256":"b"*64}
           for r in report["records"] if r["target_release_id"] in
           (policy.source["target_release_id"],policy.target["target_release_id"])]
    refs=[{"snapshot":snap,"manifest_sha256":next(r["manifest_sha256"] for r in pairs
           if r["release_id"]==snap["target_release_id"]),"source_tree_sha256":"a"*64,
           "downloaded_bytes_verified":True} for snap in (policy.source,policy.target)]
    monkeypatch.setattr(rbdelivery,"load_reference",lambda registry:{"verified":refs})
    grant_request=rbdelivery.GrantRequest.model_validate({**{k:v for k,v in signed_args.items()
        if k not in {"client_id","credential_id"}},"verified_pair":pairs,"stable_dispatcher_verified":True})
    monkeypatch.setenv(rbdelivery.DELIVERY_FLAG,"true")
    assert rbdelivery.delivery_enabled() is False
    with pytest.raises(rbprep.PreparationDenied,match="delivery disabled"):
        rbdelivery.grant(session,client_id=3,credential_id=credential,report=grant_request)
    monkeypatch.setattr(rbdelivery,"DELIVERY_PROTOCOL_RELEASED",True)
    with pytest.raises(rbprep.PreparationDenied,match="archive"):
        rbdelivery.grant(session,client_id=3,credential_id=credential,
            report=grant_request.model_copy(update={"verified_pair":[grant_request.verified_pair[0].model_copy(
                update={"source_tree_sha256":"f"*64}),grant_request.verified_pair[1]]}))
    grant=rbdelivery.grant(session,client_id=3,credential_id=credential,report=grant_request)
    assert grant["rollback_authorized"] is True and grant["signed_envelope"]==envelope
    assert rbdelivery.grant(session,client_id=3,credential_id=credential,report=grant_request)==grant
    # The expiry branch is isolated by a savepoint. Never implicitly clear a
    # signed reservation from a clock observation without root state evidence.
    from service1 import clientflow_managed_rollback_expiry as rbexpiry
    expiry=rbexpiry.ExpiryRequest(operation_id=operation_id,request_sha256=operation["request_sha256"],
        proof_sha256=prepared["proof_sha256"],state_sha256=proof["state_sha256"],
        coordination_id=proof["coordination_id"],envelope_sha256=grant["envelope_sha256"])
    with pytest.raises(rbprep.PreparationDenied,match="not expired"):
        rbexpiry.reconcile_expired(session,client_id=3,credential_id=credential,report=expiry)
    nested=session.begin_nested()
    try:
        with monkeypatch.context() as expired:
            expired.setattr(rbexec,"_now",lambda:int(permit.expires_at.replace(tzinfo=timezone.utc).timestamp())+1)
            expired.setattr(rbexpiry,"load_client_presence",lambda *args:SimpleNamespace(status=SimpleNamespace(
                is_online=True,agent_version=before["source"]["target_version"])))
            assert rbprep.operator_status(session,client_id=3)["operation"]["execution"]["state"]=="expired_unstarted_review"
            with pytest.raises(rbprep.PreparationDenied,match="proof differs"):
                rbexpiry.reconcile_expired(session,client_id=3,credential_id=credential,
                    report=expiry.model_copy(update={"state_sha256":"f"*64}))
            with pytest.raises(InterlockDenied):
                shared_interlock(session,client_id=3)
            cancellation=rbexpiry.reconcile_expired(session,client_id=3,credential_id=credential,report=expiry)
            assert cancellation["state"]=="cancelled" and cancellation["cancellation"]["reason"]=="expired_unstarted"
            assert rbexpiry.reconcile_expired(session,client_id=3,credential_id=credential,report=expiry)==cancellation
            with pytest.raises(InterlockDenied):
                shared_interlock(session,client_id=3)
            receipt=rbprep.CancellationReceipt(operation_id=operation_id,request_sha256=operation["request_sha256"],
                cancellation_sha256=rbprep.digest(cancellation["cancellation"]),state_sha256=proof["state_sha256"],
                coordination_id=proof["coordination_id"],local_claim_released=True)
            ack=rbprep.acknowledge_cancellation(session,client_id=3,credential_id=credential,report=receipt)
            assert rbprep.acknowledge_cancellation(session,client_id=3,credential_id=credential,report=receipt)==ack
            shared_interlock(session,client_id=3)
            assert session.get(ClientFlowRollbackPermit,operation_id).state=="revoked"
    finally:
        nested.rollback()
    result_request=rbdelivery.ResultRequest.model_validate({
        **{k:v for k,v in signed_args.items() if k not in {"client_id","credential_id"}},
        "envelope_sha256":grant["envelope_sha256"],"receipt":{"permit_id":operation_id,
        "event_id":str(rollback_uuid.uuid5(rollback_uuid.NAMESPACE_URL,"planiq-clientflow-rollback-succeeded:"+operation_id)),
        "outcome":"succeeded","occurred_at":permit.issued_at.replace(tzinfo=timezone.utc).isoformat(),
        "to_release_id":before["target"]["target_release_id"]},
        "active_release_id":before["target"]["target_release_id"],"previous_release_id":before["source"]["target_release_id"],
        "highest_release_sequence":before["source"]["target_release_sequence"],"state_sha256":"d"*64})
    monkeypatch.setattr(rbdelivery,"load_client_presence",lambda *args:SimpleNamespace(status=SimpleNamespace(
        is_online=True,agent_version=before["source"]["target_version"])))
    with pytest.raises(rbprep.PreparationDenied,match="Canonical Status"):
        rbdelivery.reconcile(session,client_id=3,credential_id=credential,report=result_request)
    monkeypatch.setattr(rbdelivery,"load_client_presence",lambda *args:SimpleNamespace(status=SimpleNamespace(
        is_online=True,agent_version=before["target"]["target_version"])))
    monkeypatch.setattr(rbdelivery,"DELIVERY_PROTOCOL_RELEASED",False)
    ack=rbdelivery.reconcile(session,client_id=3,credential_id=credential,report=result_request)
    assert ack["state"]=="result_recorded" and ack["closure_authorized"] is False
    assert rbdelivery.reconcile(session,client_id=3,credential_id=credential,report=result_request)==ack
    with pytest.raises(rbprep.PreparationDenied,match="retry differs"):
        rbdelivery.reconcile(session,client_id=3,credential_id=credential,
            report=result_request.model_copy(update={"state_sha256":"f"*64}))
    # The result alone cannot clear the reservation.
    with pytest.raises(InterlockDenied):
        shared_interlock(session,client_id=3)
    from service1 import clientflow_managed_rollback_closure as rbclose
    monkeypatch.setattr(rbclose,"load_client_presence",lambda *args:SimpleNamespace(status=SimpleNamespace(
        is_online=True,agent_version=before["target"]["target_version"])))
    cleanup=rbclose.ClosureRequest(operation_id=operation_id,request_sha256=operation["request_sha256"],
        result_sha256=ack["result_sha256"],cleanup_state_sha256="e"*64)
    with pytest.raises(rbprep.PreparationDenied):
        rbclose.authorize_cleanup(session,client_id=3,credential_id=credential,
            report=cleanup.model_copy(update={"result_sha256":"f"*64}))
    cleanup_grant=rbclose.authorize_cleanup(session,client_id=3,credential_id=credential,report=cleanup)
    assert rbclose.authorize_cleanup(session,client_id=3,credential_id=credential,report=cleanup)==cleanup_grant
    with pytest.raises(InterlockDenied):
        shared_interlock(session,client_id=3)
    closed_report=rbclose.ClosureReceipt(**cleanup.model_dump(),grant_sha256=cleanup_grant["grant_sha256"],
                                       local_claim_released=True)
    with pytest.raises(rbprep.PreparationDenied):
        rbclose.finish(session,client_id=3,credential_id=credential,
            report=closed_report.model_copy(update={"local_claim_released":False}))
    closure=rbclose.finish(session,client_id=3,credential_id=credential,report=closed_report)
    assert closure["closure"]["installation"]["snapshot"]==policy.source
    assert closure["closure"]["installation"]["highest_release_sequence"]==policy.target["target_release_sequence"]
    assert rbclose.finish(session,client_id=3,credential_id=credential,report=closed_report)==closure
    shared_interlock(session,client_id=3)
    original=session.get(ClientFlowDeployment,before["deployment_id"])
    assert original.state=="succeeded"
    assert rbclose.installation_after(session,original)==closure["closure"]["installation"]
    from dataclasses import replace
    rb_client=session.get(Client,3)
    assert rbprep.operator_status(session,client_id=3)["last_completed"]["closure_sha256"]==closure["closure_sha256"]
    assert rbprep.operator_status(session,client_id=3,operation_id=operation_id)["operation"]["execution"]["state"]=="closed"
    # Runtime proof accepts the exact rolled-back predecessor, but not the
    # historical target; a new forward order must exceed the durable high-water.
    managed.require_source_evidence(session,rb_client,policy,check_forward_highwater=False)
    with pytest.raises(ValueError,match="high-water"):
        managed.require_source_evidence(session,rb_client,policy)
    with pytest.raises(ValueError,match="afsluttet rollback"):
        managed.require_source_evidence(session,rb_client,replace(policy,source=policy.target),
                                       check_forward_highwater=False)
    newer=replace(policy,target={**policy.target,"target_release_sequence":policy.target["target_release_sequence"]+1})
    managed.require_source_evidence(session,rb_client,newer)
    session.rollback()
    assert session.get(ClientFlowRollbackPermit,operation_id) is None
    monkeypatch.setenv(rollback_signing.MANAGED_SIGNING_FLAG,"false")
    monkeypatch.setattr(rollback_signing,"configured_public_identity",lambda:identity)
    session.rollback()
    cancel_path=prep_path+"/"+operation_id+"/cancel"
    cancel_body={"request_sha256":operation["request_sha256"],"confirmed":True,"password":"correct-password"}
    monkeypatch.setenv(rbprep.FLAG,"false")
    assert http.post(cancel_path,json={**cancel_body,"request_sha256":"f"*64}).status_code==409
    cancelled_prep=http.post(cancel_path,json=cancel_body)
    assert cancelled_prep.status_code==200,cancelled_prep.text
    assert cancelled_prep.json()["state"]=="cancelled" and cancelled_prep.json()["rollback_authorized"] is False
    assert http.post(cancel_path,json=cancel_body).json()==cancelled_prep.json()
    assert http.post(prep_status,json={"operation_id":operation_id},headers=prep_headers(prep_status)).json()["operation"]==cancelled_prep.json()
    assert http.post(prep_observe,json=proof,headers=prep_headers(prep_observe)).json()==cancelled_prep.json()
    assert http.get(prep_path).json()["operation"]==cancelled_prep.json()
    with pytest.raises(InterlockDenied):
        shared_interlock(session,client_id=3)
    session.rollback()
    receipt_path="/api/clientflow-update/managed-rollback/preparation/cancellation-receipt"
    receipt={"operation_id":operation_id,"request_sha256":operation["request_sha256"],
        "cancellation_sha256":rbprep.digest(cancelled_prep.json()["cancellation"]),
        "state_sha256":proof["state_sha256"],"coordination_id":proof["coordination_id"],"local_claim_released":True}
    assert http.post(receipt_path,json=receipt).status_code==401
    assert http.post(receipt_path,json={**receipt,"local_claim_released":False},headers=prep_headers(receipt_path)).status_code==409
    assert http.post(receipt_path,json={**receipt,"state_sha256":"f"*64},headers=prep_headers(receipt_path)).status_code==409
    acknowledged=http.post(receipt_path,json=receipt,headers=prep_headers(receipt_path))
    assert acknowledged.status_code==200,acknowledged.text
    assert http.post(receipt_path,json=receipt,headers=prep_headers(receipt_path)).json()==acknowledged.json()
    assert http.get(prep_path).json()["operation"] is None
    session.rollback()
    shared_interlock(session,client_id=3)
    session.rollback()
    monkeypatch.setattr(rollback_readiness,"approved_source_trust",historical_trust)

    # Actual checked-in archive reference, delivered only through DPoP.
    from service1.clientflow_retention_archive_reference import load_reference
    reference = load_reference(managed.load_registry())
    actual_manifests = {row["snapshot"]["target_release_id"]: row["manifest_sha256"]
                        for row in reference["verified"]}
    preflight_report = deepcopy(report)
    for record in preflight_report["records"]:
        record["manifest_sha256"] = actual_manifests[record["target_release_id"]]
    preflight_path = "/api/clientflow-update/local-retention/preflight"
    def preflight_headers():
        return {"Authorization": "DPoP " + token,
                "DPoP": _dpop(private, jwk, method="POST",
                    htu="http://testserver" + preflight_path, access_token=token)}
    assert http.post(preflight_path, json=preflight_report).status_code == 401
    assert http.post(preflight_path, headers=retention_headers(), json=preflight_report).status_code == 401
    signed_preflight = preflight_headers()
    preflight = http.post(preflight_path, headers=signed_preflight, json=preflight_report)
    assert preflight.status_code == 200, preflight.text
    data = preflight.json()
    assert data["reservation_created"] is False and data["deletion_authorized"] is False
    assert data["archive_reference"]["live_archive_availability_verified"] is False
    assert len(data["archive_reference"]["verified"]) == 3
    from service1.clientflow_retention_archive_reference import load_runtime_reference
    runtime = load_runtime_reference(managed.load_registry())
    by_release = {row["release_id"]: row for row in runtime["verified"]}
    delivered = data["archive_reference"]["runtime_reference"]
    assert delivered["historical_client_runtime_verified"] is False
    assert delivered["deletion_authorized"] is False
    assert len(delivered["verified"]) == 3
    assert all(row == by_release[row["release_id"]] for row in delivered["verified"])
    assert http.post(preflight_path, headers=signed_preflight, json=preflight_report).status_code == 401
    assert http.post(preflight_path, headers=preflight_headers(), json=report).status_code == 409
    from service1.clientflow_retention_reservation import pending_reservation as preflight_pending
    assert preflight_pending(session) is None

    # Mounted protocol with real committed DB state in SQLite and disposable
    # PostgreSQL. Network bytes are exercised separately in archive CI.
    from service1.clientflow_local_retention_review import LocalRetentionReviewRequest
    from service1.clientflow_retention_reservation import (
        reserve, reconcile, pending_reservation, require_no_pending,
        RetentionReservationDenied, RESERVED, CLOSED, FENCED, ABANDONED,
        fence_execution, abandon_unissued,
    )
    from service1.clientflow_deployments import create_authorized_deployment, ClientFlowDeploymentConflict
    from service1.system_control import queue_system_command
    from fastapi import HTTPException
    operation_id = str(uuid4())
    inventory = LocalRetentionReviewRequest.model_validate(preflight_report)
    args = dict(client_id=3, credential_id=credential, operation_id=operation_id,
                inventory=inventory, expected_inventory_sha256=data["review"]["inventory_sha256"])
    from service1 import clientflow_retention_protocol
    protocol_base = "/api/clientflow-update/local-retention/reservations"
    # Keep the read-only token for explicit privilege separation tests.
    read_token = token
    report_token, _ = issue_update_access_token(
        credential=session.get(ClientFlowUpdateCredential, credential),
        client=session.get(Client, 3),
        scopes=normalize_scopes("deployment:read deployment:report"),
        dpop_thumbprint=thumbprint)
    session.rollback()

    def protocol_headers(path, access_token=report_token):
        return {"Authorization": "DPoP " + access_token,
                "DPoP": _dpop(private, jwk, method="POST",
                    htu="http://testserver" + path, access_token=access_token)}
    reserve_body = {"operation_id": operation_id, "inventory": preflight_report,
                    "expected_inventory_sha256": args["expected_inventory_sha256"]}
    monkeypatch.delenv(clientflow_retention_protocol.ENABLE_FLAG, raising=False)
    assert http.post(protocol_base, json=reserve_body).status_code == 401
    assert http.post(protocol_base, headers=protocol_headers(protocol_base), json=reserve_body).status_code == 409
    assert pending_reservation(session) is None
    monkeypatch.setenv(clientflow_retention_protocol.ENABLE_FLAG, "true")
    assert http.post(protocol_base, headers=protocol_headers(protocol_base, read_token),
                     json=reserve_body).status_code == 401
    assert pending_reservation(session) is None
    signed = protocol_headers(protocol_base)
    reply = http.post(protocol_base, headers=signed, json=reserve_body)
    assert reply.status_code == 200, reply.text
    reserved = reply.json()
    assert reserved["state"] == "reserved" and reserved["deletion_authorized"] is False
    assert http.post(protocol_base, headers=signed, json=reserve_body).status_code == 401
    monkeypatch.delenv(clientflow_retention_protocol.ENABLE_FLAG)
    retry = http.post(protocol_base, headers=protocol_headers(protocol_base), json=reserve_body)
    assert retry.status_code == 200 and retry.json() == reserved
    monkeypatch.setenv(clientflow_retention_protocol.ENABLE_FLAG, "true")
    status_path = protocol_base + "/" + operation_id + "/status"
    status_body = {"reservation_sha256": reserved["reservation_sha256"]}
    reply = http.post(status_path, headers=protocol_headers(status_path, read_token), json=status_body)
    assert reply.status_code == 200 and reply.json()["state"] == "reserved"
    assert reply.json()["fence"] is None and reply.json()["deletion_authorized"] is False
    session.rollback()
    with Session(session.get_bind()) as fresh:
        assert pending_reservation(fresh, client_id=3) == operation_id
        assert pending_reservation(fresh, client_id=4) is None
        assert pending_reservation(fresh) == operation_id
        assert reserve(fresh, **args) == reserved
        fresh.commit()
    with pytest.raises(RetentionReservationDenied):
        reserve(session, **{**args, "operation_id":str(uuid4())})
    session.rollback()
    with pytest.raises(RetentionReservationDenied):
        managed.require_quiescent_release_authority(session, now=stamp)
    session.rollback()
    with pytest.raises(HTTPException) as blocked:
        queue_system_command(session, client_id=3, command_type="reboot", payload={},
            requested_by_user_id=1, ttl_seconds=60, idempotency_prefix="retention-fixture")
    assert blocked.value.status_code == 409
    session.rollback()
    with pytest.raises(ClientFlowDeploymentConflict, match="retention"):
        create_authorized_deployment(session, client_id=3, requested_by_user_id=1,
            **policy.target, allow_downgrade=False, reason=None)
    session.rollback()
    from service1.clientflow_update_auth import (
        ClientFlowUpdateAuthError, create_provisioning_token, rotate_update_credential,
    )
    from service1.lifecycle import ClientPurgeBlocked, prepare_client_for_permanent_delete
    with pytest.raises(ClientFlowUpdateAuthError, match="retention"):
        create_provisioning_token(session, client=session.get(Client, 3), created_by_user_id=1)
    session.rollback()
    with pytest.raises(ClientFlowUpdateAuthError, match="retention"):
        rotate_update_credential(session, current=session.get(ClientFlowUpdateCredential, credential),
                                 new_public_key_pem="not-reached")
    session.rollback()
    with pytest.raises(ClientPurgeBlocked, match="retention"):
        prepare_client_for_permanent_delete(session, client_id=3)
    session.rollback()
    assert session.get(Client, 3).status == "approved"
    assert session.get(ClientFlowUpdateCredential, credential).revoked_at is None
    assert pending_reservation(session, client_id=3) == operation_id
    # Real mounted lifecycle endpoints must reject scope/status changes
    # before any mutation, including the compatibility update path.
    from service1.routers import clients as client_route
    http.app.include_router(client_route.router, prefix="/api")
    http.app.dependency_overrides[client_route.get_current_user_or_client] = lambda: session.get(User, 1)
    for method, path, body in (
        ("PUT", "/api/clients/3/update", {"organization_id": None}),
        ("POST", "/api/clients/3/change-organization", {"organization_id": None}),
        ("POST", "/api/clients/3/approve", {}),
        ("DELETE", "/api/clients/3/remove", None),
        ("POST", "/api/clients/3/restore", None),
    ):
        denied = http.request(method, path, json_body=body)
        assert denied.status_code == 409 and "retention" in denied.text, denied.text
        session.rollback()
    assert session.get(Client, 3).status == "approved"
    assert session.get(Client, 3).deleted_at is None
    document = reserved["reservation"]
    assert document["organization_id"] == session.get(Client, 3).organization_id
    final_inventory = LocalRetentionReviewRequest.model_validate(document["expected_after"])
    assert len(document["retire_release_ids"]) == 1
    rid = document["retire_release_ids"][0]
    assert rid == min((row["release_id"] for row in result["review_candidates"]),
                      key=lambda value: int(value.rsplit("-seq-", 1)[1]))
    from service1.clientflow_local_retention_review import digest as retention_digest
    selected = {document["before"]["active_release_id"], document["before"]["previous_release_id"], rid}
    observations = {row["target_release_id"]: row for row in document["before"]["records"]}
    current_registry = managed.load_registry()
    archive_rows = [row for row in reference["verified"] if row["snapshot"]["target_release_id"] in selected]
    local_rows = []
    candidate = observations[rid]
    record = {key: candidate[key] for key in ("bundle_sha256", "bundle_size", "release_approval_reference",
        "release_candidate_sha256", "source_commit", "manifest_sha256")}
    record.update(version=candidate["target_version"], release_sequence=candidate["target_release_sequence"])
    # The candidate is historical and has no original preparation seal.
    for release_id in sorted(selected):
        expected = by_release[release_id]
        local_rows.append({key: expected[key] for key in ("release_id", "manifest_sha256", "source_tree_sha256",
            "bundle_sha256", "record_path", "relocated_runtime_sha256", "normalized_script_rows")})
        local_rows[-1].update(observed_runtime_sha256="c"*64, observed_record_sha256="d"*64,
            original_preparation_seal_verified=release_id != rid, historical_pre_relocation_hashes_verified=False,
            journal_record_sha256=retention_digest(record) if release_id == rid else "e"*64)
    archive_report = {"mode": "read_only_github_archive_verification", "repository": "kulvib/display-planiq",
        "registry_fingerprint": retention_digest(current_registry), "independent_github_bytes_observed": True,
        "deletion_authorized": False, "verified": archive_rows}
    local_report = {"schema_version": 2, "operation_id": operation_id,
        "reservation_sha256": reserved["reservation_sha256"], "inventory_sha256": document["before_sha256"],
        "archive_reference_sha256": document["archive_reference_sha256"],
        "runtime_reference_sha256": document["runtime_reference_sha256"],
        "comparison_schema": delivered["comparison_schema"], "source_payload_matches_archive": True,
        "relocated_runtime_matches_independent_reference": True,
        "historical_pre_relocation_hashes_verified": False, "deletion_authorized": False, "verified": local_rows}
    local_receipt = {"schema_version": 1, "status": "retired", "plan": {
        "schema_version": 1, "operation_id": operation_id, "release_id": rid, "record": record,
        **{key: document["before"][key] for key in ("active_release_id", "previous_release_id", "highest_release_sequence")}}}
    closure_args = dict(client_id=3, credential_id=credential, operation_id=operation_id,
        reservation_sha256=reserved["reservation_sha256"],
        inventory=final_inventory, local_receipt=local_receipt)
    with pytest.raises(RetentionReservationDenied):
        reconcile(session, **{**closure_args, "inventory":inventory})
    session.rollback()
    with pytest.raises(RetentionReservationDenied):
        reconcile(session, **{**closure_args, "reservation_sha256":"f"*64})
    session.rollback()
    assert pending_reservation(session, client_id=3) == operation_id
    # A bypassing writer or unexpected status change must not let an old
    # authenticated reservation close against a different client scope.
    organization = Organization(name="retention-scope-test")
    session.add(organization)
    session.flush()
    scope_client = session.get(Client, 3)
    scope_client.organization_id = organization.id
    session.add(scope_client)
    session.commit()
    with pytest.raises(RetentionReservationDenied, match="scope"):
        reserve(session, **args)
    session.rollback()
    with pytest.raises(RetentionReservationDenied, match="scope"):
        reconcile(session, **closure_args)
    session.rollback()
    scope_client = session.get(Client, 3)
    scope_client.organization_id = document["organization_id"]
    session.add(scope_client)
    session.commit()
    assert pending_reservation(session, client_id=3) == operation_id
    with pytest.raises(RetentionReservationDenied, match="fence missing"):
        reconcile(session, **closure_args)
    session.rollback()
    fence_args = {key: closure_args[key] for key in
                  ("client_id", "credential_id", "operation_id", "reservation_sha256")}
    fence_args.update(archive_report=archive_report, local_report=local_report)
    for field in ("archive_report", "local_report"):
        invalid = deepcopy(fence_args)
        invalid[field]["verified"].pop()
        with pytest.raises(RetentionReservationDenied):
            fence_execution(session, **invalid)
        session.rollback()
    invalid = deepcopy(fence_args)
    invalid["local_report"]["verified"][0]["source_tree_sha256"] = "f"*64
    with pytest.raises(RetentionReservationDenied, match="Local integrity proof differs"):
        fence_execution(session, **invalid)
    session.rollback()
    for key in ("relocated_runtime_sha256", "record_path", "journal_record_sha256"):
        invalid = deepcopy(fence_args)
        invalid["local_report"]["verified"][0][key] = "not-valid"
        with pytest.raises(RetentionReservationDenied):
            fence_execution(session, **invalid)
        session.rollback()
    invalid = deepcopy(fence_args)
    invalid["archive_report"]["verified"][0]["asset_id"] += 1
    with pytest.raises(RetentionReservationDenied, match="reviewed reference"):
        fence_execution(session, **invalid)
    session.rollback()
    from service1 import clientflow_retention_live_archive as live_archive
    import time
    live_calls = []
    def observe(registry, ids):
        assert not session.in_transaction()
        live_calls.append(ids)
        return live_archive.LiveArchiveObservation(json.dumps({**archive_report,
            "reference_sha256": document["archive_reference_sha256"]}), time.monotonic())
    monkeypatch.setattr(live_archive, "verify_live_archive", observe)
    execute_path = protocol_base + "/" + operation_id + "/execute"
    execute_body = {**status_body, "local_report": local_report}
    assert http.post(execute_path, headers=protocol_headers(execute_path, read_token),
                     json=execute_body).status_code == 401
    assert http.post(execute_path, headers=protocol_headers(execute_path),
                     json={**execute_body, "archive_report": archive_report}).status_code == 422
    invalid_body = deepcopy(execute_body)
    invalid_body["local_report"]["verified"][0]["relocated_runtime_sha256"] = "f"*64
    assert http.post(execute_path, headers=protocol_headers(execute_path), json=invalid_body).status_code == 409
    assert not live_calls
    reply = http.post(execute_path, headers=protocol_headers(execute_path), json=execute_body)
    assert reply.status_code == 200, reply.text
    grant = reply.json()
    assert grant["deletion_authorized"] is True and grant["live_archive_availability_verified"] is True
    fence = grant["fence"]
    assert fence["integrity"]["schema_version"] == 2
    assert fence["deletion_authorized"] is False
    assert fence["integrity_sha256"] == retention_digest(fence["integrity"])
    assert live_calls == [sorted(selected)]
    reply = http.post(status_path, headers=protocol_headers(status_path), json=status_body)
    assert reply.status_code == 200 and reply.json()["state"] == "execution_fenced"
    assert reply.json()["fence"] == fence and reply.json()["deletion_authorized"] is False
    session.rollback()
    abandon_args = {key: fence_args[key] for key in ("client_id", "operation_id", "reservation_sha256")}
    with Session(session.get_bind()) as fresh:
        assert fence_execution(fresh, **fence_args) == fence
        assert reserve(fresh, **args)["state"] == "execution_fenced"
        with pytest.raises(RetentionReservationDenied, match="recovery required"):
            abandon_unissued(fresh, **abandon_args, actor_user_id=1)
        fresh.rollback()
    wrong_receipt = deepcopy(local_receipt)
    wrong_receipt["plan"]["record"]["prepared_runtime_sha256"] = "f"*64
    with pytest.raises(RetentionReservationDenied, match="receipt record differs"):
        reconcile(session, **{**closure_args, "local_receipt": wrong_receipt})
    session.rollback()
    monkeypatch.delenv(clientflow_retention_protocol.ENABLE_FLAG)
    reconcile_path = protocol_base + "/" + operation_id + "/reconcile"
    terminal_body = {**status_body, "inventory": document["expected_after"], "local_receipt": local_receipt}
    assert http.post(reconcile_path, headers=protocol_headers(reconcile_path, read_token),
                     json=terminal_body).status_code == 401
    reply = http.post(reconcile_path, headers=protocol_headers(reconcile_path), json=terminal_body)
    assert reply.status_code == 200, reply.text
    receipt = reply.json()["closure"]
    assert receipt["local_receipt_sha256"] == retention_digest(local_receipt)
    assert reply.json()["deletion_authorized"] is False
    session.rollback()
    with Session(session.get_bind()) as fresh:
        require_no_pending(fresh, client_id=3)
        assert reconcile(fresh, **closure_args) == receipt
        assert reserve(fresh, **args)["state"] == "reconciled"
        assert len(fresh.exec(select(ClientFlowDeploymentEvent).where(
            ClientFlowDeploymentEvent.deployment_id == final.id,
            ClientFlowDeploymentEvent.event_type.in_([RESERVED, FENCED, CLOSED]))).all()) == 3
        fresh.commit()
    with pytest.raises(RetentionReservationDenied):
        reconcile(session, **{**closure_args, "local_receipt": wrong_receipt})
    session.rollback()
    assert session.get(ClientFlowDeployment, final.id).state == "succeeded"

    # Separate operation, never fenced. Cancellation remains possible after
    # emergency revocation, with immutable audit identity.
    unused_id = str(uuid4())
    unused = reserve(session, **{**args, "operation_id": unused_id})
    session.commit()
    unused_abandon = dict(client_id=3, operation_id=unused_id,
                          reservation_sha256=unused["reservation_sha256"])
    admin_status = "/api/clientflow/release-administration/retention/clients/3"
    admin_abandon = admin_status + "/" + unused_id + "/abandon"
    admin_body = {"reservation_sha256": unused["reservation_sha256"],
                  "password": "correct-password", "confirmed": True}
    reply = http.get(admin_status)
    assert reply.status_code == 200 and reply.json()["operation"]["operation_id"] == unused_id
    assert reply.json()["operation"]["can_abandon"] is True
    assert http.get(admin_status + "?operation_id=" + operation_id).json()["operation"]["can_abandon"] is False
    assert http.post(admin_status + "/" + operation_id + "/abandon",
        json={**admin_body, "reservation_sha256": reserved["reservation_sha256"]}).status_code == 409
    assert http.post(admin_abandon, json={**admin_body, "confirmed": False}).status_code == 409
    assert http.post(admin_abandon, json={**admin_body, "reservation_sha256": "f"*64}).status_code == 409
    assert http.post(admin_abandon, json={**admin_body, "password": "incorrect"}).status_code == 403
    with pytest.raises(RetentionReservationDenied, match="superadministrator"):
        abandon_unissued(session, **unused_abandon, actor_user_id=999999)
    session.rollback()
    revoked = session.get(ClientFlowUpdateCredential, credential)
    revoked.revoked_at = datetime.now(timezone.utc).replace(tzinfo=None)
    session.add(revoked)
    session.commit()
    assert pending_reservation(session, client_id=3) == unused_id
    reply = http.get(admin_status)
    assert reply.status_code == 200 and reply.json()["operation"]["credential_revoked"] is True
    reply = http.post(admin_abandon, json=admin_body)
    assert reply.status_code == 200, reply.text
    cancelled = reply.json()["closure"]
    assert reply.json()["deletion_authorized"] is False
    assert http.post(admin_abandon, json=admin_body).json() == reply.json()
    assert http.get(admin_status).json()["operation"] is None
    assert http.get(admin_status + "?operation_id=" + unused_id).json()["operation"]["state"] == "abandoned"
    session.rollback()
    with Session(session.get_bind()) as fresh:
        require_no_pending(fresh, client_id=3)
        assert abandon_unissued(fresh, **unused_abandon, actor_user_id=1) == cancelled
        assert fresh.get(ClientFlowUpdateCredential, credential).revoked_at is not None
        assert len(fresh.exec(select(ClientFlowDeploymentEvent).where(
            ClientFlowDeploymentEvent.deployment_id == final.id,
            ClientFlowDeploymentEvent.event_type == ABANDONED)).all()) == 1
        fresh.commit()
    with pytest.raises(RetentionReservationDenied, match="credential changed"):
        fence_execution(session, **unused_abandon, credential_id=credential,
                        archive_report=archive_report, local_report=local_report)
    session.rollback()
    recovery_path = admin_status + "/" + unused_id + "/recover-credential"
    replacement, pem, replacement_key_id, replacement_jwk, replacement_thumbprint = _key_material()
    recovery_body = {**admin_body, "expected_key_id": replacement_key_id}
    assert http.post(recovery_path, json={**recovery_body, "confirmed": False}).status_code == 409
    assert http.post(recovery_path, json={**recovery_body, "reservation_sha256": "f"*64}).status_code == 409
    reply = http.post(recovery_path, json=recovery_body)
    assert reply.status_code == 200, reply.text
    assert reply.json()["expected_key_id"] == replacement_key_id
    # The normal administrative path prepares the key remotely and delivers
    # only an RSA-OAEP envelope to the independent root broker.
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding, rsa
    import base64, hashlib
    manual_code = reply.json()["code"]
    system_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    system_pem = system_key.public_key().public_bytes(serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo).decode("ascii")
    session.add(ClientSystemEncryptionKey(id="retention-system-key", client_id=3,
        public_key_pem=system_pem, created_at=datetime.now(timezone.utc).replace(tzinfo=None)))
    system_credential = session.exec(select(ClientDomainCredential).where(
        ClientDomainCredential.client_id == 3, ClientDomainCredential.domain == "system")).one_or_none()
    if system_credential is None:
        system_credential = ClientDomainCredential(id=str(uuid4()),client_id=3,domain="system",
            secret_hash="synthetic",created_at=datetime.now(timezone.utc).replace(tzinfo=None))
        session.add(system_credential)
        session.flush()
    system_status = session.exec(select(ClientDomainStatus).where(
        ClientDomainStatus.client_id == 3, ClientDomainStatus.domain == "system")).one_or_none()
    if system_status is None:
        system_status = ClientDomainStatus(id=str(uuid4()),client_id=3,domain="system",
            credential_id=system_credential.id,reported_at=datetime.now(timezone.utc).replace(tzinfo=None))
    system_status.credential_id=system_credential.id
    system_status.observed_state="online"
    system_status.status_payload={"broker_socket":True,"retention_recovery_protocol":1}
    system_status.reported_at=datetime.now(timezone.utc).replace(tzinfo=None)
    session.add(system_status)
    session.commit()
    remote_prepare = admin_status + "/" + unused_id + "/remote-prepare"
    remote_authorize = admin_status + "/" + unused_id + "/remote-authorize"
    assert http.post(remote_authorize,json=admin_body).status_code == 409
    prepared = http.post(remote_prepare,json={"reservation_sha256":unused["reservation_sha256"]})
    assert prepared.status_code == 200, prepared.text
    prepare_row = session.get(ClientCommand,prepared.json()["command_id"])
    assert prepare_row.command_type == "retention_recovery_prepare" and prepare_row.status == "queued"
    prepare_row.status="succeeded"
    prepare_row.completed_at=datetime.now(timezone.utc).replace(tzinfo=None)
    prepare_row.result={"status":"recovery_key_prepared","client_id":3,"operation_id":unused_id,
                        "key_id":replacement_key_id,"credential_installed":False}
    session.add(prepare_row)
    session.commit()
    ready=http.get(admin_status+"?operation_id="+unused_id).json()["operation"]["remote_recovery"]
    assert ready["can_authorize"] is True
    assert http.post(remote_authorize,json={**admin_body,"confirmed":False}).status_code==409
    authorized=http.post(remote_authorize,json=admin_body)
    assert authorized.status_code==200,authorized.text
    assert "code" not in authorized.json() and "expected_key_id" not in authorized.json()
    install_row=session.get(ClientCommand,authorized.json()["command_id"])
    assert install_row.command_type=="retention_recovery_install" and install_row.status=="queued"
    assert install_row.payload_encryption_key_id=="retention-system-key"
    encrypted=install_row.payload["encrypted_payload"]
    plaintext=system_key.decrypt(base64.b64decode(encrypted["ciphertext_b64"]),
        padding.OAEP(mgf=padding.MGF1(hashes.SHA256()),algorithm=hashes.SHA256(),label=b"clientflow-retention-recovery-v1"))
    binding={"client_id":3,"command_id":install_row.id,"operation_id":unused_id,
             "reservation_sha256":unused["reservation_sha256"],"key_id":replacement_key_id}
    assert plaintext[:32]==hashlib.sha256(json.dumps(binding,sort_keys=True,separators=(",",":")).encode("ascii")).digest()
    remote_code=plaintext[32:].decode("ascii")
    assert remote_code != manual_code and remote_code not in json.dumps(install_row.payload)
    assert http.post(remote_authorize,json=admin_body).status_code==409
    provision_path = "/api/clientflow-update/provision"
    def proof_for(key, jwk):
        return _dpop(key, jwk, method="POST", htu="http://testserver" + provision_path)
    assert http.post(provision_path,json={"code":manual_code,"public_key_pem":pem,
        "recovery_proof":proof_for(replacement,replacement_jwk)}).status_code==401
    provision_body = {"code": remote_code, "public_key_pem": pem}
    wrong_key, wrong_pem, _, wrong_jwk, _ = _key_material()
    assert http.post(provision_path, json={**provision_body, "public_key_pem": wrong_pem,
        "recovery_proof": proof_for(wrong_key, wrong_jwk)}).status_code == 401
    assert http.post(provision_path, json=provision_body).status_code == 401
    provision_body["recovery_proof"] = proof_for(replacement, replacement_jwk)
    provision = http.post(provision_path, json=provision_body)
    assert provision.status_code == 200, provision.text
    new_id = provision.json()["id"]
    assert provision.json()["rotated_from_credential_id"] == credential
    assert http.post(provision_path, json=provision_body).status_code == 401
    retry = http.post(provision_path, json={**provision_body, "recovery_proof": proof_for(replacement, replacement_jwk)})
    assert retry.status_code == 200 and retry.json() == provision.json()
    assert http.post(recovery_path, json=recovery_body).status_code == 409
    receipt_path="/api/clientflow-update/local-retention/recovery-credential-receipt"
    receipt_body={"operation_id":unused_id,"public_key_pem":pem}
    assert http.post(receipt_path,json=receipt_body).status_code==401
    signed_receipt={"DPoP":_dpop(replacement,replacement_jwk,method="POST",htu="http://testserver"+receipt_path)}
    read_receipt=http.post(receipt_path,headers=signed_receipt,json=receipt_body)
    assert read_receipt.status_code==200 and read_receipt.json()["id"]==new_id
    assert http.post(receipt_path,headers=signed_receipt,json=receipt_body).status_code==401
    assert http.post(receipt_path,headers={"DPoP":_dpop(replacement,replacement_jwk,method="POST",
        htu="http://testserver"+receipt_path)},json={**receipt_body,"operation_id":operation_id}).status_code==401
    # Simulate the command expiring after central provisioning committed.
    install_row=session.get(ClientCommand,authorized.json()["command_id"])
    install_row.status="expired"
    install_row.completed_at=datetime.now(timezone.utc).replace(tzinfo=None)
    session.add(install_row)
    session.commit()
    assert http.get(admin_status+"?operation_id="+unused_id).json()["operation"]["remote_recovery"]["can_resume"] is True
    resumed=http.post(remote_authorize,json=admin_body)
    assert resumed.status_code==200,resumed.text
    resume_row=session.get(ClientCommand,resumed.json()["command_id"])
    assert resume_row.payload["receipt_only"] is True and "encrypted_payload" not in resume_row.payload
    new_token, _ = issue_update_access_token(credential=session.get(ClientFlowUpdateCredential, new_id),
        client=session.get(Client, 3), scopes=normalize_scopes("deployment:read deployment:report"),
        dpop_thumbprint=replacement_thumbprint)
    session.rollback()
    def recovery_headers(path):
        return {"Authorization": "DPoP " + new_token, "DPoP": _dpop(replacement, replacement_jwk,
                method="POST", htu="http://testserver" + path, access_token=new_token)}
    recovered_path = protocol_base + "/" + unused_id + "/status"
    reply = http.post(recovered_path, headers=recovery_headers(recovered_path),
                     json={"reservation_sha256": unused["reservation_sha256"]})
    assert reply.status_code == 200 and reply.json()["state"] == "abandoned", reply.text
    assert reply.json()["reservation"]["credential_id"] == credential
    assert http.post(status_path, headers=recovery_headers(status_path), json=status_body).status_code == 409
    reply = http.post(protocol_base, headers=recovery_headers(protocol_base), json={**reserve_body,
        "operation_id": unused_id, "recover_only": True})
    assert reply.status_code == 200 and reply.json()["state"] == "abandoned"
    assert http.post(protocol_base, headers=recovery_headers(protocol_base), json={**reserve_body,
        "operation_id": str(uuid4()), "recover_only": True}).status_code == 409
    assert session.get(ClientFlowUpdateCredential, credential).revoked_at is not None
    session.rollback()





def test_authenticated_rotation_inventory_full_fleet_and_revocation(environment, monkeypatch):
    from datetime import timezone
    from uuid import uuid4
    from service1 import clientflow_rotation_inventory as survey
    from service1.shared_domain import claim_shared_command, complete_shared_command
    http,session=environment
    now=survey.utcnow()
    boot,credential_id,batch=[str(uuid4()) for _ in range(3)]
    client=session.get(Client,3)
    client.last_boot_id=boot
    session.add(client)
    credential=ClientDomainCredential(id=credential_id,client_id=3,domain="system",
        secret_hash="fixture-not-a-credential",token_version=0,created_at=now)
    session.add(credential)
    session.flush()
    status=ClientDomainStatus(id=str(uuid4()),client_id=3,domain="system",
        credential_id=credential_id,observed_state="online",boot_id=boot,reported_at=now,
        status_payload={"broker_socket":True,"rotation_inventory_protocol":1})
    session.add(status)
    session.commit()
    registry=survey.load_registry()
    # Exercise denial with an explicitly open historical policy, not the live closed source.
    registry["active"]["enabled"] = True
    monkeypatch.setattr(survey, "load_registry", lambda: registry)
    pin=survey.fingerprint(registry)
    # Use the actual durable queue and claims, not a mock of the collector.
    body=dict(survey_id=batch,expected_registry_fingerprint=pin,actor_user_id=1)
    # Live ordinary ordering must deny a rotation survey. Exercise the
    # durable queue under the exact frozen closed review instead.
    assert registry["active"]["enabled"] is True
    with pytest.raises(ValueError, match="Closed reviewed registry required"):
        survey.queue_surveys(session,**body)
    from scripts.tests.qualification_registry_fixture import reviewed_1255_transition
    _, registry = reviewed_1255_transition()
    monkeypatch.setattr(survey, "load_registry", lambda: registry)
    pin=survey.fingerprint(registry)
    body=dict(survey_id=batch,expected_registry_fingerprint=pin,actor_user_id=1)
    queued=survey.queue_surveys(session,**body)
    session.commit()
    assert queued["client_count"]==1 and not queued["rotation_authorized"]
    assert survey.queue_surveys(session,**body)==queued
    row=session.get(ClientCommand,survey.command_id(batch,3))
    claimed=claim_shared_command(session,credential=credential,lease_seconds=300)["claimed"]
    assert claimed["command"]["id"]==row.id
    snapshot=next(r["snapshot"] for r in registry["releases"]
                  if r["snapshot"]["target_release_id"]==registry["active"]["source_release_id"])
    inv={"active_release_id":snapshot["target_release_id"],"previous_release_id":None,
         "highest_release_sequence":snapshot["target_release_sequence"],
         "records":[{**snapshot,"manifest_sha256":"a"*64}]}
    import hashlib
    report={"schema_version":1,"client_id":3,"observed_at":datetime.now(timezone.utc).isoformat(),
            "inventory":inv,"inventory_sha256":hashlib.sha256(json.dumps(inv,sort_keys=True,separators=(",",":")).encode()).hexdigest(),
            "deletion_authorized":False}
    result={"survey_id":batch,"command_id":row.id,"registry_fingerprint":pin,"boot_id":boot,"report":report}
    from fastapi import HTTPException
    with pytest.raises(HTTPException):
        complete_shared_command(session,credential=credential,command_id=row.id,
                                claim_token=claimed["claim_token"],result={**result,"boot_id":str(uuid4())})
    complete_shared_command(session,credential=credential,command_id=row.id,
                            claim_token=claimed["claim_token"],result=result)
    session.commit()
    assert survey.batch_status(session,batch)["all_reported"]
    from datetime import timedelta
    assert survey._public_batch(batch,{3:row},now=survey.utcnow()+timedelta(minutes=11))["clients"]==[{"client_id":3,"state":"expired"}]
    db={"database_snapshot_complete":True,"blockers":[],
        "clients":{3:{"release_id":snapshot["target_release_id"],"evidence":"durable_installation"}}}
    args=dict(survey_id=batch,source_registry_fingerprint=pin,now=datetime.now(timezone.utc))
    checked=survey.collect_authenticated_surveys(session,registry,db,**args)
    assert checked["installed_high_water"]=={3:snapshot["target_release_sequence"]}
    assert not checked["deletion_authorized"]
    credential.token_version+=1
    session.add(credential)
    session.flush()
    with pytest.raises(ValueError,match="no longer authenticated"):
        survey.collect_authenticated_surveys(session,registry,db,**args)



def test_selected_rollback_inventory_is_not_rotation_authority(environment, monkeypatch):
    from datetime import timezone
    from uuid import uuid4
    import hashlib
    import json
    from service1 import clientflow_rotation_inventory as survey
    from service1 import clientflow_rollback_inventory as inventory
    from service1.shared_domain import claim_shared_command, complete_shared_command
    http, session = environment
    now = survey.utcnow()
    boot, credential_id, batch = [str(uuid4()) for _ in range(3)]
    client = session.get(Client, 3)
    client.last_boot_id = boot
    client.ubuntu_version = "26.04"
    session.add(client)
    credential = ClientDomainCredential(id=credential_id, client_id=3, domain="system",
        secret_hash="fixture-not-a-credential", token_version=0, created_at=now)
    session.add(credential)
    session.flush()
    session.add(ClientDomainStatus(id=str(uuid4()), client_id=3, domain="system",
        credential_id=credential_id, observed_state="online", boot_id=boot, reported_at=now,
        status_payload={"broker_socket": True, "rotation_inventory_protocol": 1}))
    session.commit()
    registry = survey.load_registry()
    assert registry["active"]["enabled"] is False
    source = next(r["snapshot"] for r in registry["releases"]
                  if r["snapshot"]["target_release_id"] == registry["active"]["target_release_id"])
    predecessor = next(r["snapshot"] for r in registry["releases"]
                       if r["snapshot"]["target_release_id"] == registry["active"]["source_release_id"])
    # The HTTP fixture is not a physically installed 1255 host. Supply that
    # independently checked source while exercising the real System queue.
    monkeypatch.setattr(inventory, "_current_source", lambda s, c: source)
    monkeypatch.setattr(inventory, "_server_status", lambda row: "absent")
    args = dict(client_id=3, survey_id=batch, actor_user_id=1)
    queued = inventory.queue_inventory(session, **args)
    session.commit()
    assert queued["state"] == "queued" and not queued["rollback_authorized"]
    assert inventory.queue_inventory(session, **args) == queued
    session.commit()
    assert inventory.read_inventory(session, **args)["state"] == "queued"
    with pytest.raises(ValueError, match="Unknown rotation survey"):
        survey.batch_status(session, batch)
    row = session.get(ClientCommand, survey.command_id(batch, 3))
    claimed = claim_shared_command(session, credential=credential, lease_seconds=300)["claimed"]
    assert claimed["command"]["id"] == row.id
    local = {"active_release_id": source["target_release_id"],
        "previous_release_id": predecessor["target_release_id"],
        "highest_release_sequence": source["target_release_sequence"],
        "records": [{**r, "manifest_sha256": next(e["manifest_sha256"]
            for e in inventory.load_reference(registry)["verified"] if e["snapshot"] == r)}
            for r in (source, predecessor)]}
    report = {"schema_version": 1, "client_id": 3,
        "observed_at": datetime.now(timezone.utc).isoformat(), "inventory": local,
        "inventory_sha256": hashlib.sha256(json.dumps(local, sort_keys=True,
            separators=(",", ":")).encode()).hexdigest(), "deletion_authorized": False}
    result = {"survey_id": batch, "command_id": row.id,
              "registry_fingerprint": survey.fingerprint(registry), "boot_id": boot, "report": report}
    complete_shared_command(session, credential=credential, command_id=row.id,
                            claim_token=claimed["claim_token"], result=result)
    session.commit()
    checked = inventory.read_inventory(session, **args)
    assert checked["state"] == "succeeded" and not checked["rollback_authorized"]
    assert [r["release_id"] for r in checked["versions"]] == [predecessor["target_release_id"]]
    version = checked["versions"][0]
    assert predecessor["target_release_id"] in registry["retained_release_ids"]
    assert version["local_reported"] is True and version["server_status"] == "absent"
    assert version["preferred_source"] is None and version["order_available"] is False
    assert version["order_blockers"] == ["server_not_verified"]
    # Re-read the same authenticated inventory after server recovery.
    monkeypatch.setattr(inventory, "_server_status", lambda row: "verified" if row["snapshot"] == predecessor else "absent")
    refreshed = inventory.read_inventory(session, **args)
    assert refreshed["versions"][0]["preferred_source"] == "server"
    assert refreshed["rollback_authorized"] is False
    assert survey.latest_batch_status(session, source_registry_fingerprint=survey.fingerprint(registry)) is None
    with pytest.raises(ValueError, match="scope differs"):
        inventory.read_inventory(session, **{**args, "actor_user_id": 999})
    credential.token_version += 1
    session.add(credential)
    session.flush()
    with pytest.raises(ValueError, match="scope differs"):
        inventory.read_inventory(session, **args)
