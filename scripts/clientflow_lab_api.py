"""One disposable customer backend. Never imported by the production application."""

from pathlib import Path
import hmac
import json
import os
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "backend")]
from scripts import clientflow_lab_domains as domains
from service1.clientflow_distribution import matrix
from service1.clientflow_managed_release_registry import require

HOST = "api.display.planiq.dk"
DATA = Path("/var/lib/cf-lab-api")
ADMIN = "X-CF-Disposable-Operator"


def application(target, directory):
    """The test supplies a catalog entry, operator identity and storage, not claim responses."""
    require(
        ROOT == Path("/opt/cf-lab") and __name__ == "__main__" and directory == DATA and os.geteuid() != 0,
        "Disposable server process only",
    )
    from fastapi import FastAPI, HTTPException, Request
    from fastapi.responses import HTMLResponse, Response
    from sqlmodel import Session, SQLModel, create_engine
    from service1.routers import (
        enrollment,
        clients,
        shared_domain,
        client_auth_compat,
        terminal_auth,
        remote_desktop_auth,
        clientflow_update,
    )
    from service1 import (
        models,
        enrollment_models,
        client_domain_models,
        clientflow_update_models,
        terminal_v2_models,
        livestream_v2_models,
        remote_desktop_v2_models,
    )

    domains.check_edge(matrix(), dict(source=matrix().target, target=target))
    require(
        os.environ["DATABASE_URL"] == "sqlite://"
        and os.environ["ENVIRONMENT"] == "development"
        and directory.resolve() == directory
        and directory.stat().st_uid == os.geteuid()
        and not directory.stat().st_mode & 0o077,
        "Unsafe fixture",
    )
    # Prove the shipping gate still rejects installation before supplying the
    # ephemeral PR-only catalog. Never write the release or acceptance files.
    try:
        enrollment.require_fresh_install_not_suspended()
    except HTTPException as error:
        require(error.status_code == 503, "Unexpected shipping gate")
    else:
        raise RuntimeError("Reassess open catalog before running the closed lab")

    def only_candidate():
        require(
            target["release_approval_reference"] == "CI-TEST-ONLY/PR/" + domains.PR_ID
            and os.environ["DATABASE_URL"] == "sqlite://",
            "Wrong test authority",
        )

    enrollment.require_fresh_install_not_suspended = only_candidate
    enrollment.fresh_install_release_snapshot = lambda: dict(target)
    engine = create_engine(
        "sqlite:///" + str(directory / "client.db"),
        connect_args={"check_same_thread": False, "timeout": 15},
    )
    tables = [
        models.AuditLog,
        models.Client,
        models.CalendarMarking,
        models.Organization,
        models.OrganizationSeasonTimes,
        models.EnrollmentToken,
        enrollment_models.ClientEnrollmentReceipt,
        enrollment_models.ClientSystemEncryptionKey,
        clientflow_update_models.ClientFlowUpdateCredential,
        clientflow_update_models.ClientFlowUpdateReplay,
        clientflow_update_models.ClientFlowDeployment,
        clientflow_update_models.ClientFlowDeploymentEvent,
        client_domain_models.ClientDomainCredential,
        livestream_v2_models.LivestreamV2Credential,
        terminal_v2_models.TerminalClient,
        terminal_v2_models.TerminalCredential,
        remote_desktop_v2_models.RemoteDesktopClient,
        remote_desktop_v2_models.RemoteDesktopCredential,
        client_domain_models.ClientDomainStatus,
        client_domain_models.DisplayDesiredConfiguration,
        client_domain_models.ClientCommand,
    ]
    SQLModel.metadata.create_all(engine, tables=[m.__table__ for m in tables])
    # A real two-season calendar under a disposable organization's daily
    # opening hours. Do not have a weekend schedule switch off the VM kiosk.
    with Session(engine) as db:
        if db.get(models.Organization, 1) is None:
            hours = {
                day: dict(status="on", onTime="00:00", offTime="23:59")
                for day in models.default_day_times()
            }
            db.add(models.Organization(id=1, name="Disposable desktop", day_times=hours))
            db.commit()
    for route in (client_auth_compat, shared_domain, terminal_auth, remote_desktop_auth):
        route.engine = engine
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)

    def session():
        with Session(engine) as db:
            yield db

    secret = (directory / "operator").read_text()

    def operator(request: Request):
        if not hmac.compare_digest(request.headers.get(ADMIN, ""), secret):
            raise HTTPException(403)
        return SimpleNamespace(
            id=1,
            username="disposable",
            role="superadmin",
            organization_id=None,
            is_superadmin=True,
            is_admin=True,
        )

    for route in (
        enrollment,
        clients,
        client_auth_compat,
        shared_domain,
        terminal_auth,
        remote_desktop_auth,
        clientflow_update,
    ):
        app.include_router(route.router, prefix="/api")
    for route in (enrollment, clients, clientflow_update):
        app.dependency_overrides[route.get_session] = session
    for dependency in (
        clients.get_current_superadmin_user,
        clients.get_current_user_or_client,
        enrollment.get_current_superadmin_user,
    ):
        app.dependency_overrides[dependency] = operator

    @app.get("/health")
    def health():
        with Session(engine) as db:
            db.connection().exec_driver_sql("SELECT 1")
        return {"status": "ok"}

    @app.get("/screen", response_class=HTMLResponse)
    def screen():
        return "<!doctype html><title>Local display</title><h1>ClientFlow</h1>"

    @app.middleware("http")
    async def audit(request: Request, call_next):
        path = request.url.path
        allowed = {
            "/api/enrollment/" + x
            for x in ("fresh-install-bootstrap", "fresh-install-artifact", "claim", "complete")
        }
        allowed.update(
            {
                "/api/admin/enrollment-tokens",
                "/api/clients/1/approve",
                "/api/client-auth/approval-readiness",
                "/api/client-auth/token",
                "/api/remote-desktop-auth/token",
                "/api/terminal-auth/token",
                "/api/clientflow-update/token",
                "/health",
                "/screen",
                "/api/display-agent/clients/1/calendar",
            }
        )
        if path not in allowed and not path.startswith(
            (
                "/api/display-agent/clients/1/",
                "/api/status-agent/clients/1/",
                "/api/system-agent/clients/1/",
            )
        ):
            return Response(status_code=404)
        response = await call_next(request)
        if path in {"/screen", "/api/display-agent/clients/1/calendar"} and response.status_code == 200:
            boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
            with (directory / "display-events").open("a") as out:
                print(boot, path, file=out)
        if path in allowed and path != "/health":
            with (directory / "events").open("a") as out:
                print(path, response.status_code, file=out)
        return response

    return app


def main():
    require(
        ROOT == Path("/opt/cf-lab")
        and os.geteuid() != 0
        and {p.name for p in Path("/sys/class/net").iterdir()} <= {"lo", "cfwire", "cfpeer", "cfbridge"}
        and not any(p.exists() for p in Path("/sys/class/net").glob("*/device")),
        "Wrong customer guest",
    )
    sys.path.insert(0, str(ROOT / "deps"))
    keys = json.loads((DATA / "environment.json").read_bytes())
    os.environ.update(
        keys,
        DATABASE_URL="sqlite://",
        ENVIRONMENT="development",
        HLS_BASE_DIR=str(DATA / "hls"),
        CLIENTFLOW_RELEASE_ARTIFACT_DIR=str(ROOT),
    )
    import uvicorn

    app = application(json.loads((ROOT / "candidate.json").read_bytes()), DATA)
    uvicorn.run(
        app,
        host="127.0.0.1",
        port=443,
        ssl_keyfile=str(DATA / "tls.key"),
        ssl_certfile=str(DATA / "tls.crt"),
        access_log=False,
        log_level="error",
        ws="none",
        loop="asyncio",
        http="h11",
    )


if __name__ == "__main__":
    main()
