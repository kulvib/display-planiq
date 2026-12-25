import asyncio
import logging
import os
from pathlib import Path
from time import perf_counter
from datetime import datetime, timedelta, timezone
from contextlib import asynccontextmanager
from urllib.parse import urlparse
from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from dotenv import load_dotenv
from sqlmodel import Session, text
from sqlalchemy import delete, or_
from sqlalchemy.exc import TimeoutError as SQLAlchemyTimeoutError
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response
from starlette.staticfiles import StaticFiles

load_dotenv()

logger = logging.getLogger(__name__)

from .routers import clients
from .routers import calendar
from .routers import organizations
from .routers import users
from .routers import livestream_media
from .routers.livestream_v2 import router as livestream_v2_router
from .routers.client_auth_compat import router as client_auth_compat_router
from .routers.shared_domain import router as shared_domain_router
from .routers.terminal_auth import router as terminal_auth_router
from .routers import enrollment
from .routers import clientflow_releases
from .routers import clientflow_release_administration
from .routers import clientflow_successor_evidence
from .routers import clientflow_standard_deployments
from .routers import clientflow_rollbacks
from .routers import clientflow_deployments
from .routers import clientflow_update
from .routers import websocket_tickets
from .routers import maintenance
from .routers import display_backup
from .routers import operational_incidents
from .routers.remote_desktop_auth import router as remote_desktop_auth_router
from .routers.remote_desktop_v2 import router as remote_desktop_v2_router
from .routers.native_rdp_tunnel import router as native_rdp_tunnel_router
from .routers.terminal import agent_router as terminal_agent_router, router as terminal_router
from .routers.livestream_media import HLS_DIR
from .livestream_media_capability import verify_livestream_media_capability

from .auth import (
    router as auth_router,
    get_current_superadmin_user,
    principal_is_client,
    verify_ws_token,
)
from .db_hotpath_telemetry import hotpath_database_telemetry
from .db import (
    engine,
    begin_database_request_metrics,
    reset_database_request_metrics,
    database_runtime_topology,
    database_pool_pressure,
)
from .models import Client, RefreshToken, User
from .incident_service import scan_incidents_once, prune_resolved_incidents
from .branding import PRODUCT_NAME
from .schema_readiness import check_schema_readiness
from .release_identity import ReleaseIdentityUnavailable, build_release_identity
from .rate_limit import RateLimitExceeded, rate_limit_exception_handler
from .public_https_scheme import PinnedPublicHttpsScheme
from .season_service import (
    maintain_current_and_next_seasons,
    seconds_until_next_daily_maintenance,
)
from .observability import (
    REQUEST_ID_HEADER,
    add_request_id_header,
    bind_request_id,
    get_request_id,
    json_error_response,
    log_safe_exception,
    log_unexpected_exception,
    reset_request_id,
)

IS_PRODUCTION = os.getenv("ENVIRONMENT", "production").strip().lower() == "production"
UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def _env_int(name: str, default: int, minimum: int) -> int:
    raw = os.getenv(name, str(default)).strip()
    try:
        value = int(raw)
    except ValueError as exc:
        raise RuntimeError(f"{name} skal være et heltal") from exc
    if value < minimum:
        raise RuntimeError(f"{name} skal være mindst {minimum}")
    return value


REFRESH_TOKEN_RETENTION_DAYS = _env_int("REFRESH_TOKEN_RETENTION_DAYS", 7, 1)
REFRESH_TOKEN_CLEANUP_INTERVAL_SECONDS = _env_int(
    "REFRESH_TOKEN_CLEANUP_INTERVAL_SECONDS",
    3600,
    300,
)


def _normalize_cors_origin(raw: str | None) -> str | None:
    """Normaliser og valider en CORS-origin.

    CORS-origins må ikke indeholde path, query, fragment eller trailing slash.
    Det forebygger browser-level NetworkError, hvis Render env f.eks. sættes til
    https://display.planiq.dk/ i stedet for https://display.planiq.dk.
    """
    raw = (raw or "").strip().rstrip("/")
    if not raw:
        return None

    parsed = urlparse(raw)
    has_path_or_extra = bool(parsed.path not in ("", "/") or parsed.params or parsed.query or parsed.fragment)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc or has_path_or_extra:
        logger.warning("invalid_cors_origin_ignored")
        return None

    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"


def _parse_allowed_origins() -> list[str]:
    origins: list[str] = []
    candidates: list[str] = []

    raw = os.getenv("CORS_ALLOW_ORIGINS", "").strip()
    if raw:
        candidates.extend([o.strip() for o in raw.split(",") if o.strip()])

    candidates.extend([
        os.getenv("FRONTEND_URL", ""),
        os.getenv("PASSWORD_RESET_FRONTEND_URL", ""),
        "https://display.planiq.dk",
        "https://www.display.planiq.dk",
    ])

    if not IS_PRODUCTION:
        candidates.extend([
            "http://localhost:5173",
            "http://localhost:4173",
            "http://127.0.0.1:5173",
            "http://127.0.0.1:4173",
        ])

    for candidate in candidates:
        normalized = _normalize_cors_origin(candidate)
        if normalized and normalized not in origins:
            origins.append(normalized)

    return origins


ALLOWED_ORIGINS = _parse_allowed_origins()
if not ALLOWED_ORIGINS:
    raise RuntimeError(
        "Ingen CORS origins konfigureret — sæt FRONTEND_URL eller CORS_ALLOW_ORIGINS i miljøvariabler."
    )

logger.info("cors_origins_configured count=%s", len(ALLOWED_ORIGINS))


def _origin_from_referer(referer: str | None) -> str | None:
    if not referer:
        return None
    try:
        parsed = urlparse(referer)
        if not parsed.scheme or not parsed.netloc:
            return None
        return f"{parsed.scheme}://{parsed.netloc}"
    except Exception:
        return None


def _request_origin_is_allowed(request: Request) -> bool:
    origin = request.headers.get("origin") or _origin_from_referer(request.headers.get("referer"))
    if origin:
        return origin in ALLOWED_ORIGINS
    return not IS_PRODUCTION


def _request_uses_cookie_auth(request: Request) -> bool:
    if not (request.cookies.get("access_token") or request.cookies.get("refresh_token")):
        return False
    authorization = request.headers.get("authorization") or ""
    return not authorization.lower().startswith("bearer ")





def cleanup_expired_refresh_tokens_once() -> int:
    """Slet gamle refresh-token-rækker efter den konfigurerede retentionperiode."""
    cutoff = (
        datetime.now(timezone.utc).replace(tzinfo=None)
        - timedelta(days=REFRESH_TOKEN_RETENTION_DAYS)
    )
    with Session(engine) as session:
        try:
            # One atomic DELETE .. RETURNING replaces SELECT-all + per-row
            # ORM deletes. The same retention predicates apply, and the
            # returned IDs are counted without logging or exposing tokens.
            # RefreshToken has no ORM delete cascades or dependent FK rows.
            deleted_ids = session.exec(
                delete(RefreshToken)
                .where(
                    or_(
                        RefreshToken.expires_at < cutoff,
                        RefreshToken.session_expires_at < cutoff,
                        (
                            RefreshToken.revoked_at.is_not(None)
                            & (RefreshToken.revoked_at < cutoff)
                        ),
                    )
                )
                .returning(RefreshToken.id)
                .execution_options(synchronize_session=False)
            ).all()
            if deleted_ids:
                session.commit()
                logger.info("Refresh-token cleanup: slettede %s gamle rækker", len(deleted_ids))
            return len(deleted_ids)
        except Exception as exc:
            session.rollback()
            log_safe_exception(logger, exc, event="refresh_token_cleanup_failed")
            return 0


def maintain_seasons_once() -> dict | None:
    """Ensure current/next seasons and remove passed season data."""
    with Session(engine) as session:
        try:
            summary = maintain_current_and_next_seasons(session)
            session.commit()
            logger.info(
                "Season maintenance completed: current=%s next=%s org_seasons=%s calendars=%s filled_days=%s deleted_calendar_seasons=%s deleted_organization_seasons=%s",
                summary["current_season"],
                summary["next_season"],
                summary["created_organization_seasons"],
                summary["created_client_calendars"],
                summary["filled_calendar_days"],
                summary["deleted_calendar_seasons"],
                summary["deleted_organization_seasons"],
            )
            return summary
        except Exception as exc:
            session.rollback()
            log_safe_exception(logger, exc, event="season_maintenance_failed")
            return None


async def season_maintenance_loop() -> None:
    """Run season rollover maintenance daily at 00:05 Europe/Copenhagen."""
    while True:
        try:
            await asyncio.sleep(seconds_until_next_daily_maintenance())
            await asyncio.to_thread(maintain_seasons_once)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log_safe_exception(logger, exc, event="season_maintenance_loop_failed")


def reconcile_operational_incidents_once(*, prune: bool = False) -> None:
    """Background reconciliation; DB writes are additive and transaction-scoped."""
    with Session(engine) as session:
        try:
            summary = scan_incidents_once(session)
            if prune and not summary["locked"]:
                prune_resolved_incidents(session)
            session.commit()
            if summary["opened"] or summary["recovered"]:
                logger.info(
                    "operational_incident_transitions opened=%s recovered=%s",
                    summary["opened"], summary["recovered"],
                )
        except Exception as exc:
            session.rollback()
            log_safe_exception(logger, exc, event="operational_incident_scan_failed")


async def operational_incident_loop() -> None:
    """One batch per minute, never another poll to any ClientFlow agent."""
    scans = 0
    while True:
        try:
            await asyncio.sleep(60)
            scans += 1
            await asyncio.to_thread(reconcile_operational_incidents_once, prune=(scans == 1 or scans % 1440 == 0))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log_safe_exception(logger, exc, event="operational_incident_loop_failed")


def maintain_release_inventory_once() -> None:
    """Bounded server maintenance; the browser is not a survey producer."""
    from .clientflow_rotation_inventory import maintain_automatic_surveys
    with Session(engine) as session:
        try:
            result = maintain_automatic_surveys(session)
            if result is None:
                session.rollback()
            else:
                session.commit()
        except (ValueError, RuntimeError, OSError):
            # Expected fail-closed eligibility/busy/offline states. Retry on
            # the next maintenance tick without opening any release authority.
            session.rollback()
        except Exception as exc:
            session.rollback()
            log_safe_exception(logger, exc, event="release_inventory_maintenance_failed")


def observe_next_rotation_once() -> bool:
    """One bounded read-only preflight per running server after evidence is fresh."""
    import json
    import re
    import subprocess
    import sys
    # Uvicorn configures this logger at INFO even when the application root
    # logger retains Python's default WARNING level.
    release_logger = logging.getLogger("uvicorn.error")
    script = Path("/opt/display/scripts/clientflow_next_rotation_review.py")
    deployed = os.environ.get("RENDER_GIT_COMMIT", "")
    if not script.is_file() or not re.fullmatch(r"[a-f0-9]{40}", deployed):
        return False
    try:
        result = subprocess.run([sys.executable, "-B", str(script), "--observe-runtime"],
            capture_output=True, text=True, timeout=180, check=False)
        if result.returncode != 0 or len(result.stdout) > 16000:
            # Do not log subprocess output (may contain paths, DB details or
            # credentials). Accept only the observer's bounded exception type.
            marker = result.stderr.strip()
            failure = marker.split(":")[-1] if re.fullmatch(
                r"NEXT_ROTATION_OBSERVATION=(?:STOP|WAIT):[A-Za-z_][A-Za-z0-9_]{0,80}", marker) else "unverified"
            release_logger.info("next_rotation_observation_pending runtime=%s reason=%s", deployed, failure)
            return False
        report = json.loads(result.stdout)
        if isinstance(report, dict) and report.get("mode") == "historical_next_rotation_superseded":
            from .clientflow_managed_release_registry import load_registry
            from scripts.clientflow_next_rotation_review import runtime_supersession
            expected = runtime_supersession(load_registry(), deployed)
            if (expected is None or report != expected or report.get("activation_authorized") is not False
                    or report.get("deployment_authorized") is not False):
                return False
            release_logger.info("next_rotation_observation_superseded runtime=%s previous=%s current=%s",
                deployed, report["superseded_release_id"], report["current_release_id"])
            return True
        if (not isinstance(report, dict)
                or report.get("mode") not in ("automatic_read_only_next_rotation_observation",
                                               "automatic_read_only_post_rotation_observation")
                or report.get("runtime_commit") != deployed
                or report.get("activation_authorized") is not False
                or report.get("authenticated_inventory_verified") is not True):
            return False
        if not isinstance(report.get("plan_sha256"), str) or not re.fullmatch(r"[a-f0-9]{64}", report["plan_sha256"]):
            return False
        if report["mode"] == "automatic_read_only_post_rotation_observation":
            if report.get("active_store_verified") is not True or report.get("successor_qualified") is not False:
                return False
            release_logger.info("next_rotation_postcheck_ready plan=%s runtime=%s successor_qualified=false",
                        report["plan_sha256"], deployed)
        else:
            release_logger.info("next_rotation_observation_ready plan=%s runtime=%s activation_authorized=false",
                        report["plan_sha256"], deployed)
        return True
    except (ValueError, KeyError, RuntimeError, TypeError, OSError, subprocess.SubprocessError):
        release_logger.info("next_rotation_observation_pending runtime=%s reason=observer_unavailable", deployed)
        return False


def observe_machine_qualification_once() -> bool | None:
    """Bounded independent observation; do not turn an observer into authority."""
    import json
    import re
    import subprocess
    import sys
    from time import monotonic
    from . import clientflow_qualification_evidence_snapshot as snapshot
    started = monotonic()
    from .clientflow_machine_browser_identity import begin_observer_refresh
    if not begin_observer_refresh():
        # Coalesce rather than reissuing a consumed signature or doing a
        # second DB scan. The next normal maintenance pass tries again.
        snapshot.request_refresh()
        logging.getLogger("uvicorn.error").info("machine_observation_deferred reason=signed_browser")
        return
    release_logger = logging.getLogger("uvicorn.error")
    script = Path("/opt/display/scripts/clientflow_qualification_runtime_observer.py")
    deployed = os.environ.get("RENDER_GIT_COMMIT", "")
    if not script.is_file() or not re.fullmatch(r"[a-f0-9]{40}", deployed):
        return
    try:
        result = subprocess.run([sys.executable, "-B", str(script), "--observe-runtime"],
            capture_output=True, text=True, timeout=180, check=False)
        if result.returncode != 0 or len(result.stdout) > 16000:
            marker = result.stderr.strip()
            failure = marker.split(":")[-1] if re.fullmatch(
                r"MACHINE_QUALIFICATION_OBSERVATION=WAIT:[A-Za-z_][A-Za-z0-9_]{0,80}", marker) else "unverified"
            release_logger.info("machine_qualification_observation_pending runtime=%s reason=%s", deployed, failure)
            return
        report = json.loads(result.stdout)
        if (not isinstance(report, dict) or report.get("mode") != "automatic_machine_qualification_observation"
                or report.get("runtime_commit") != deployed or report.get("promotion_authorized") is not False
                or report.get("deployment_authorized") is not False):
            return
        blockers = report.get("blockers")
        rid = report.get("release_id")
        if (not isinstance(rid, str) or not re.fullmatch(r"clientflow-\d+\.\d+\.\d+-seq-\d+", rid)
                or not isinstance(blockers, list) or len(blockers) > 100
                or any(not isinstance(b, str) or not re.fullmatch(r"[a-z0-9_]{1,100}", b) for b in blockers)):
            return
        from .clientflow_qualification_summary import aggregate_counts, qualification_tracks
        counts = aggregate_counts(report)
        if report.get("qualification_counts") != counts:
            return
        try:
            snapshot.publish(report, commit=deployed)
        except (ValueError, TypeError, KeyError):
            release_logger.info("machine_operator_browser_readiness_unavailable runtime=%s release=%s", deployed, rid)
        else:
            readiness = report["operator_browser_readiness"]
            release_logger.info("machine_operator_browser_readiness runtime=%s release=%s manual_key=%s historical_orders=%s",
                                deployed, rid, readiness["manual_key"],
                                ",".join(f"{key}:{readiness['historical_orders'][key]}" for key in sorted(readiness["historical_orders"])))
        gates = counts["gate_counts"]
        release_logger.info("machine_qualification_observation runtime=%s release=%s blockers=%s promotion_authorized=false observed_clients=%s required_gates=%s gates_pass=%s gates_fail=%s gates_not_observed=%s",
                            deployed, rid, ",".join(blockers) or "none",
                            counts["observed_clients"], counts["required_gates"],
                            gates["pass"], gates["fail"], gates["not_observed"])
        tracks = qualification_tracks(report)
        ordinary = tracks["ordinary"]
        release_logger.info("machine_qualification_tracks runtime=%s release=%s ordinary_required_gates=%s ordinary_pass=%s ordinary_fail=%s ordinary_not_observed=%s calendar=%s full_observation_pass=%s duration_ms=%s promotion_authorized=false",
                            deployed, rid, ordinary["required_gates"], ordinary["gate_counts"]["pass"],
                            ordinary["gate_counts"]["fail"], ordinary["gate_counts"]["not_observed"],
                            tracks["calendar"]["state"], tracks["full_observation_pass"],
                            int((monotonic() - started) * 1000))
        diagnostic = report.get("kiosk_diagnostics")
        if diagnostic:
            release_logger.info("machine_qualification_kiosk_diagnostics runtime=%s release=%s reasons=%s",
                                deployed, rid, ",".join(f"{key}:{diagnostic[key]}" for key in sorted(diagnostic)))
        calendar_diagnostic = report.get("calendar_diagnostics")
        if calendar_diagnostic:
            release_logger.info("machine_qualification_calendar_diagnostics runtime=%s release=%s reasons=%s",
                                deployed, rid, ",".join(f"{key}:{calendar_diagnostic[key]}" for key in sorted(calendar_diagnostic)))
        rd_diagnostic = report.get("rd_diagnostics")
        if rd_diagnostic:
            release_logger.info("machine_qualification_rd_diagnostics runtime=%s release=%s reasons=%s",
                                deployed, rid, ",".join(f"{key}:{rd_diagnostic[key]}" for key in sorted(rd_diagnostic)))
        reads = report.get("isolated_browser_read_receipts")
        if reads is not None:
            release_logger.info("machine_qualification_isolated_browser_reads runtime=%s release=%s verified=%s not_observed=%s unavailable=%s",
                                deployed, rid, reads["verified"], reads["not_observed"], reads["unavailable"])
        candidate = report.get("unattended_browser_candidate")
        if candidate is not None:
            release_logger.info("machine_qualification_unattended_browser_candidate runtime=%s release=%s states=%s promotion_authorized=false",
                                deployed, rid, ",".join(f"{key}:{candidate[key]}" for key in sorted(candidate)))
        scope = report.get("qualification_scope")
        if scope is not None:
            release_logger.info("machine_qualification_scope runtime=%s release=%s scope=reviewed_release_exercise approved_fleet_count=%s observed_qualification_clients=%s",
                                deployed, rid, scope["approved_fleet_count"], counts["observed_clients"])
        rollback = report.get("rollback_observation")
        if rollback is not None:
            from .clientflow_machine_rollback_summary import log_observation
            try:
                log_observation(release_logger, deployed, rid, rollback)
            except (ValueError, TypeError, KeyError):
                return
        return tracks["full_observation_pass"] is True
    except (ValueError, KeyError, OSError, subprocess.SubprocessError):
        release_logger.info("machine_qualification_observation_pending runtime=%s", deployed)


def attempt_machine_install_once() -> None:
    """Observe durable outcomes; only the root-startup proof permits creation."""
    import json
    import re
    import subprocess
    import sys
    from . import clientflow_machine_install as machine
    if os.environ.get("DATABASE_URL") != machine.DB_URL:
        return
    release_logger = logging.getLogger("uvicorn.error")
    script = Path("/opt/display/scripts/clientflow_machine_install_runtime.py")
    deployed = os.environ.get("RENDER_GIT_COMMIT", "")
    if not script.is_file() or not re.fullmatch(r"[a-f0-9]{40}", deployed):
        return
    try:
        target_id = machine.current_install_policy().target["target_release_id"]
        result = subprocess.run([sys.executable, "-B", str(script), "--attempt-runtime"],
            capture_output=True, text=True, timeout=180, check=False)
        if result.returncode == 0 and len(result.stdout) <= 1024:
            report = json.loads(result.stdout)
            if report == {"state": "previous_attempt"}:
                release_logger.info("machine_installation_previous_attempt runtime=%s release=%s",
                    deployed, target_id)
                return
            if (isinstance(report, dict) and set(report) == {"state", "deployment_id", "deployment_state"}
                    and report["state"] == "already_attempted"
                    and isinstance(report["deployment_id"], str)
                    and re.fullmatch(r"[a-f0-9-]{36}", report["deployment_id"])
                    and isinstance(report["deployment_state"], str)
                    and report["deployment_state"] in machine.OBSERVED_STATES):
                release_logger.info("machine_installation_state runtime=%s release=%s deployment=%s state=%s",
                    deployed, target_id, report["deployment_id"], report["deployment_state"])
                return
            if report == {"state": "history_compatible_baseline"}:
                release_logger.info("machine_installation_history_compatible_baseline runtime=%s release=%s",
                    deployed, target_id)
                return
            if (isinstance(report, dict) and set(report) == {"state", "deployment_id"}
                    and report["state"] == "ordered"
                    and isinstance(report["deployment_id"], str)
                    and re.fullmatch(r"[a-f0-9-]{36}", report["deployment_id"])):
                release_logger.info("machine_installation_ordered runtime=%s release=%s deployment=%s",
                    deployed, target_id, report["deployment_id"])
                return
        marker = result.stderr.strip()
        reason = marker.removeprefix("MACHINE_INSTALLATION=WAIT:") if re.fullmatch(
            r"MACHINE_INSTALLATION=WAIT:(runtime|history|source_ci|store|authority_lock|admission|commit|durable_receipt):[A-Za-z_][A-Za-z0-9_]{0,80}",
            marker) else "unverified"
        release_logger.info("machine_installation_pending runtime=%s reason=%s", deployed, reason)
    except (ValueError, KeyError, OSError, subprocess.SubprocessError):
        release_logger.info("machine_installation_pending runtime=%s reason=coordinator_unavailable", deployed)


def attempt_machine_rollback_cycle_once() -> None:
    """Bounded internal coordinator; history observation independent of new orders."""
    import json
    import re
    import subprocess
    import sys
    from . import clientflow_machine_install as machine
    if os.environ.get("DATABASE_URL") != machine.DB_URL:
        return
    release_logger = logging.getLogger("uvicorn.error")
    script = Path("/opt/display/scripts/clientflow_machine_rollback_cycle.py")
    deployed = os.environ.get("RENDER_GIT_COMMIT", "")
    if not script.is_file() or not re.fullmatch(r"[a-f0-9]{40}", deployed):
        return
    try:
        target_id = machine.current_install_policy().target["target_release_id"]
        result = subprocess.run([sys.executable, "-B", str(script), "--attempt-runtime"],
            capture_output=True, text=True, timeout=180, check=False)
        if result.returncode == 0 and len(result.stdout) <= 256:
            report = json.loads(result.stdout)
            if (isinstance(report,dict) and set(report) == {"state"}
                    and report["state"] in ("waiting_installation","history_compatible_baseline",
                    "rollback_ready","rollback_pending","rollback_cancelled","rollback_failed",
                    "rollback_wait_client","rollback_wait_expired_client","rollback_wait_cancel_ack",
                    "rollback_prepared","rollback_approved","rollback_fenced","rollback_result_recorded",
                    "rollback_cleanup_granted","rollback_expired_permit",
                    "reinstall_ready","reinstall_pending","reinstall_failed","cycle_complete","unverified")):
                release_logger.info("machine_rollback_cycle runtime=%s release=%s state=%s",
                    deployed, target_id, report["state"])
                return
        marker = result.stderr.strip()
        reason = marker.removeprefix("MACHINE_ROLLBACK_CYCLE=WAIT:") if re.fullmatch(
            r"MACHINE_ROLLBACK_CYCLE=WAIT:(runtime|history|source_ci|store|authority_lock|rollback_admission|reinstall_admission|commit|durable_receipt):[A-Za-z_][A-Za-z0-9_]{0,80}(?::sqlstate=[0-9A-Z]{5})?",
            marker) else "unverified"
        release_logger.info("machine_rollback_cycle_pending runtime=%s reason=%s", deployed, reason)
    except (ValueError, KeyError, OSError, subprocess.SubprocessError):
        release_logger.info("machine_rollback_cycle_pending runtime=%s reason=coordinator_unavailable", deployed)


async def release_inventory_maintenance_loop(workload: asyncio.Lock) -> None:
    scans = 0
    observed = False
    while True:
        try:
            await asyncio.sleep(60)
            await asyncio.to_thread(maintain_release_inventory_once)
            scans += 1
            from .routers.terminal import terminal_qualification_tick
            from .routers.remote_desktop_v2 import file_qualification_tick
            await asyncio.gather(terminal_qualification_tick(), file_qualification_tick())
            # Wait outside all SQL transactions. One FIFO slot per service
            # lifespan covers the CPU-heavy subprocess and the full physical
            # RD attempt including closure. Leave inventory, file/terminal
            # ticks and the independent Status channel outside the slot.
            async with workload:
                if not observed and (scans == 2 or scans % 5 == 0):
                    observed = await asyncio.to_thread(observe_next_rotation_once)
                # The historical post-rotation inventory may no longer match after
                # installation or recovery. The independent read-only qualifier must
                # still observe the new actual state after an API restart.
                periodic = scans == 2 or scans % 5 == 0
                if periodic:
                    await asyncio.to_thread(attempt_machine_install_once)
                    await asyncio.to_thread(attempt_machine_rollback_cycle_once)
                # Advance the independent read-only measurement on the next normal
                # maintenance pass after committed evidence. The same serial loop
                # bounds load; periodic observation remains the loss/restart fallback.
                from .clientflow_qualification_evidence_snapshot import take_refresh_request
                requested = take_refresh_request()
                if periodic or requested:
                    complete = await asyncio.to_thread(observe_machine_qualification_once)
                    if complete is True:
                        # The observer supplies no evidence or identity to the writer.
                        # Stay in the existing FIFO slot, never open another polling loop.
                        from .clientflow_machine_acceptance import attempt_once
                        await asyncio.to_thread(attempt_once)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log_safe_exception(logger, exc, event="release_inventory_loop_failed")


def browser_qualification_tick_once() -> bool:
    import re
    from . import clientflow_machine_install as machine
    from . import clientflow_livestream_browser_qualification as qualification
    deployed=os.environ.get("RENDER_GIT_COMMIT","")
    if (not IS_PRODUCTION or os.environ.get("DATABASE_URL")!=machine.DB_URL
            or not re.fullmatch(r"[a-f0-9]{40}",deployed)):
        return False
    with Session(engine) as session:
        awaiting_marker = qualification.tick(session,runtime_commit=deployed,now=datetime.now(timezone.utc))
        session.commit()
        return awaiting_marker is True


async def browser_qualification_loop(marker_wakeup: asyncio.Event) -> None:
    while True:
        try:
            await asyncio.sleep(10)
            if await asyncio.to_thread(browser_qualification_tick_once):
                marker_wakeup.set()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            from .clientflow_livestream_browser_qualification import pending_phase
            logging.getLogger("uvicorn.error").info(
                "machine_browser_qualification_pending reason=%s phase=%s",
                type(exc).__name__, pending_phase(exc))


async def visual_qualification_loop(marker_wakeup: asyncio.Event) -> None:
    """Keep the one-shot marker independent of inventory/CI observer latency.

    A committed, unbound HLS job wakes the existing locked coordinator.
    Idle visual Shout retains its 60 s cadence. No extra viewer/reservation
    or parallel graphical authority is introduced.
    """
    from .routers.remote_desktop_v2 import visual_qualification_tick
    while True:
        try:
            try:
                await asyncio.wait_for(marker_wakeup.wait(), timeout=60)
            except asyncio.TimeoutError:
                pass
            marker_wakeup.clear()
            await visual_qualification_tick()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logging.getLogger("uvicorn.error").info(
                "machine_visual_qualification_tick_pending reason=%s",
                type(exc).__name__)


async def functional_rdp_qualification_loop(workload: asyncio.Lock) -> None:
    while True:
        try:
            await asyncio.sleep(30)
            from .routers.remote_desktop_v2 import functional_qualification_tick
            # No job, lease, deadline or attempt is allocated while waiting.
            async with workload:
                await functional_qualification_tick()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logging.getLogger("uvicorn.error").info(
                "machine_native_rdp_functional_pending reason=%s",type(exc).__name__)


async def refresh_token_cleanup_loop() -> None:
    """Kør refresh-token-oprydning periodisk uden at blokere event loopet."""
    while True:
        try:
            await asyncio.sleep(REFRESH_TOKEN_CLEANUP_INTERVAL_SECONDS)
            await asyncio.to_thread(cleanup_expired_refresh_tokens_once)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log_safe_exception(logger, exc, event="refresh_token_cleanup_loop_failed")


def verify_single_node_release_imports() -> None:
    """Verify release imports in the actual serving interpreter, not a CLI."""
    from . import clientflow_machine_install as machine
    if os.environ.get("DATABASE_URL") != machine.DB_URL:
        return
    from scripts import clientflow_closed_correction_startup as correction
    from scripts import clientflow_rotation_startup as rotation
    from scripts import review_clientflow_1257_correction as review
    root = Path("/opt/display/scripts")
    for module, name in ((correction, "clientflow_closed_correction_startup.py"),
                         (rotation, "clientflow_rotation_startup.py"),
                         (review, "review_clientflow_1257_correction.py")):
        if Path(module.__file__).resolve() != root / name:
            raise RuntimeError("Unexpected single-node release module")
    policy = machine.current_install_policy()
    if policy.target["target_release_id"] == "clientflow-1.4.7-seq-1257":
        scope = machine._scope(policy, machine.CLIENT_ID)
        if scope["registry"] != correction.NEW or not scope["correction"]:
            raise RuntimeError("Unexpected corrective release scope")
    logging.getLogger("uvicorn.error").info("DISPLAY_API_RELEASE_IMPORTS=PASS")


@asynccontextmanager
async def lifespan(app: FastAPI):
    verify_single_node_release_imports()
    db_topology = database_runtime_topology()
    logger.info(
        "database_runtime_topology provider=%s server_side_pooling=%s pool_class=%s pool_size=%s max_overflow=%s",
        db_topology.get("provider"),
        db_topology.get("server_side_pooling"),
        db_topology.get("pool_class"),
        db_topology.get("pool_size"),
        db_topology.get("max_overflow"),
    )
    if db_topology.get("provider") == "neon" and not db_topology.get("server_side_pooling"):
        # Warn only: deployment must not be bricked by an unverified secret.
        # /health/db-pool gives superadmin the same safe proof, after which the
        # Render secret can be changed deliberately to Neon's pooled endpoint.
        logger.warning("database_neon_direct_endpoint_detected server_side_pooling=false")

    await asyncio.to_thread(cleanup_expired_refresh_tokens_once)
    await asyncio.to_thread(maintain_seasons_once)
    cleanup_task = asyncio.create_task(refresh_token_cleanup_loop())
    season_task = asyncio.create_task(season_maintenance_loop())
    incident_task = asyncio.create_task(operational_incident_loop())
    workload = asyncio.Lock()
    release_inventory_task = asyncio.create_task(release_inventory_maintenance_loop(workload))
    marker_wakeup = asyncio.Event()
    browser_qualification_task = asyncio.create_task(browser_qualification_loop(marker_wakeup))
    visual_qualification_task = asyncio.create_task(visual_qualification_loop(marker_wakeup))
    functional_rdp_task = asyncio.create_task(functional_rdp_qualification_loop(workload))
    try:
        yield
    finally:
        cleanup_task.cancel()
        season_task.cancel()
        incident_task.cancel()
        release_inventory_task.cancel()
        browser_qualification_task.cancel()
        visual_qualification_task.cancel()
        functional_rdp_task.cancel()
        for task in (cleanup_task, season_task, incident_task, release_inventory_task,
                     browser_qualification_task,visual_qualification_task,functional_rdp_task):
            try:
                await task
            except asyncio.CancelledError:
                pass


app = FastAPI(
    title=f"{PRODUCT_NAME} API",
    version="1.0.0",
    lifespan=lifespan,
    docs_url=None if os.getenv("ENVIRONMENT") == "production" else "/docs",
    redoc_url=None if os.getenv("ENVIRONMENT") == "production" else "/redoc",
    openapi_url=None if os.getenv("ENVIRONMENT") == "production" else "/openapi.json",
)
app.add_exception_handler(RateLimitExceeded, rate_limit_exception_handler)

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=[
        "Authorization",
        "Content-Type",
        "Accept",
        "Cache-Control",
        "Pragma",
        "Expires",
        "If-Modified-Since",
        "Range",
        "X-CSRF-Token",
        "X-ClientFlow-Ticket",
        "X-ClientFlow-Sequence",
        REQUEST_ID_HEADER,
    ],
    # Direct browser→API transport gør disse data cross-origin. Eksponér kun
    # dataminimeret request-id og Server-Timing; aldrig SQL/host/credentials.
    expose_headers=[REQUEST_ID_HEADER, "Server-Timing", "X-ClientFlow-Sequence", "X-ClientFlow-HLS-Generation"],
)



def _cors_origin_for_request(request):
    """Returnér en tilladt Origin til manuelle fejl-responses."""
    origin = request.headers.get("origin")
    if origin and origin in ALLOWED_ORIGINS:
        return origin
    return ALLOWED_ORIGINS[0] if ALLOWED_ORIGINS else "*"


def _apply_security_headers(request, response):
    """Tilføj Worklog/Flow-inspirerede basis security headers på API-svar.

    Render-headerne beskytter den statiske frontend. Denne middleware sikrer,
    at backend/API-svar også får et konsistent sikkerhedslag.
    """
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["X-XSS-Protection"] = "0"
    response.headers["Permissions-Policy"] = (
        "geolocation=(), camera=(), microphone=(), payment=(), usb=(), "
        "bluetooth=(), accelerometer=(), gyroscope=(), magnetometer=()"
    )
    if IS_PRODUCTION:
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    # API'et skal ikke kunne indlæse aktive ressourcer. Frontend-CSP sættes i render.yaml.
    if not request.url.path.startswith("/hls/"):
        response.headers["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
    return response


def _apply_cors_headers(request, response):
    """
    CORSMiddleware får ikke altid lov at sætte headers på exceptions, der bliver
    til 500/503. Derfor sætter vi dem manuelt på vores fejl-responses, så
    browseren viser den rigtige backend-fejl i stedet for en misvisende CORS-fejl.
    """
    origin = _cors_origin_for_request(request)
    response.headers["Access-Control-Allow-Origin"] = origin
    response.headers["Access-Control-Allow-Credentials"] = "true"
    response.headers["Vary"] = "Origin"
    return _apply_security_headers(request, response)


@app.middleware("http")
async def csrf_origin_middleware(request: Request, call_next):
    # Når browseren autentificerer via HttpOnly-cookie, skal muterende requests
    # komme fra en kendt frontend-origin. Bearer-token klienter påvirkes ikke.
    if request.method.upper() in UNSAFE_METHODS and _request_uses_cookie_auth(request):
        if not _request_origin_is_allowed(request):
            return _apply_cors_headers(
                request,
                JSONResponse(
                    status_code=403,
                    content={"detail": "Ugyldig eller manglende Origin for cookie-autentificeret request"},
                ),
            )
    return await call_next(request)


class HLSCORSMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        if request.url.path.startswith("/hls/"):
            origin = request.headers.get("origin", "")
            allowed_origin = origin if origin in ALLOWED_ORIGINS else (ALLOWED_ORIGINS[0] if ALLOWED_ORIGINS else "*")

            if request.method == "OPTIONS":
                return Response(
                    status_code=204,
                    headers={
                        "Access-Control-Allow-Origin":  allowed_origin,
                        "Access-Control-Allow-Methods": "GET, OPTIONS, HEAD",
                        "Access-Control-Allow-Headers": "Authorization, Content-Type, Range",
                        "Access-Control-Allow-Credentials": "true",
                        "Access-Control-Max-Age":       "86400",
                    }
                )

            response = await call_next(request)
            response.headers["Access-Control-Allow-Origin"]      = allowed_origin
            response.headers["Access-Control-Allow-Credentials"] = "true"
            response.headers["Access-Control-Allow-Methods"]     = "GET, OPTIONS, HEAD"
            response.headers["Access-Control-Allow-Headers"]     = "Authorization, Content-Type, Range"
            response.headers["Access-Control-Expose-Headers"] = "X-ClientFlow-HLS-Generation"

            if request.url.path.endswith((".m3u8", ".ts", ".mp4")):
                response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
                response.headers["Pragma"]        = "no-cache"
                response.headers["Expires"]       = "0"
            else:
                response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"

            return response

        return await call_next(request)


app.add_middleware(HLSCORSMiddleware)


@app.middleware("http")
async def request_observability_middleware(request: Request, call_next):
    """Knyt alle HTTP-svar og uventede fejl til et sikkert request-id.

    Middleware-laget ligger yderst omkring Display-specifik HLS/CORS-håndtering,
    så også HLS-preflight og globale fejl får samme korrelations-id. ClientFlow
    client-API'er får desuden en dataminimeret Server-Timing ``app`` duration,
    så faktisk backend-latency kan måles i browserens DevTools uden at eksponere
    querytekst, databasehost eller andre infrastrukturdetaljer.
    """
    started_at = perf_counter()
    request_id, token = bind_request_id(request)
    db_metrics, db_metrics_token = begin_database_request_metrics()
    try:
        try:
            response = await call_next(request)
        except SQLAlchemyTimeoutError as exc:
            logger.warning("database_pool_pressure counters=%s", database_pool_pressure())
            log_unexpected_exception(
                logger,
                request,
                exc,
                status_code=503,
                event="database_pool_timeout",
                level=logging.WARNING,
            )
            response = json_error_response(
                request,
                status_code=503,
                error="database_unavailable",
                detail="Databasen er midlertidigt utilgængelig. Prøv igen senere.",
            )
        except Exception as exc:
            log_unexpected_exception(
                logger,
                request,
                exc,
                status_code=500,
                event="unexpected_request_error",
            )
            response = json_error_response(
                request,
                status_code=500,
                error="internal_server_error",
                detail="En intern serverfejl opstod. Prøv igen senere.",
            )

        response = _apply_cors_headers(request, response)
        if request.url.path.startswith("/api/clients"):
            duration_ms = max(0.0, (perf_counter() - started_at) * 1000.0)
            # Dataminimeret request-observability: ingen querytekst, parametre,
            # databasehost eller credentials. ``db`` er samlet cursor-tid;
            # beskrivelsen gør SQL-roundtrips/checkouts synlige i DevTools.
            server_timing = (
                f"app;dur={duration_ms:.2f}, "
                f"db;dur={db_metrics.duration_ms:.2f};"
                f'desc="{db_metrics.statement_count} statements, '
                f'{db_metrics.checkout_count} checkouts"'
            )
            response.headers.setdefault("Server-Timing", server_timing)
        # Existing SQLAlchemy events supply statement/checkout totals for the
        # hot agent routes as well. Emit bounded, ID-free aggregates every 15m,
        # avoiding per-request log writes or extra Neon queries.
        hotpath_database_telemetry.record(request.url.path, response.status_code, db_metrics)
        return add_request_id_header(response, request_id)
    finally:
        reset_database_request_metrics(db_metrics_token)
        reset_request_id(token)


def _hls_stop_marker_exists_for_static(path: str) -> bool:
    try:
        client_id_text = (path or "").split("/", 1)[0]
        if not client_id_text:
            return False
        marker_path = os.path.join(HLS_DIR, client_id_text, ".stream_stopped.json")
        return os.path.exists(marker_path)
    except Exception:
        return False


class AuthenticatedHLSStaticFiles(StaticFiles):
    def _extract_bearer_token(self, request: Request) -> str | None:
        authorization = request.headers.get("authorization") or ""
        if authorization.lower().startswith("bearer "):
            return authorization[7:]
        media_capability = request.cookies.get("clientflow_hls_media_capability")
        if media_capability:
            return media_capability
        return request.cookies.get("access_token")

    async def _check_hls_access(self, request: Request, path: str) -> None:
        # HLS-filer ligger under /hls/{client_id}/... . Uden numerisk client_id
        # afviser vi i stedet for at expose vilkårlige filer i HLS_DIR.
        client_id_text = (path or "").split("/", 1)[0]
        try:
            client_id = int(client_id_text)
        except Exception:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="HLS stream ikke fundet")

        token = self._extract_bearer_token(request)
        if not token:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Ikke logget ind")

        # A short-lived media capability is sufficient for read-only HLS bytes
        # and avoids a Postgres authorization query for every manifest/segment.
        try:
            verify_livestream_media_capability(token, client_id=client_id)
            return
        except HTTPException:
            pass
        if _request_uses_cookie_auth(request) and not _request_origin_is_allowed(request):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Ugyldig Origin for HLS stream")

        await asyncio.to_thread(self._check_hls_database_access, token, client_id)

    @staticmethod
    def _check_hls_database_access(token: str, client_id: int) -> None:
        with Session(engine) as session:
            principal = verify_ws_token(token, session)
            if not principal:
                raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Ugyldigt token")

            client = session.get(Client, client_id)
            if not client:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="HLS stream ikke fundet")

            if principal_is_client(principal):
                if principal.id == client_id and client.status == "approved":
                    return
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Ingen adgang til HLS stream")

            if getattr(principal, "is_superadmin", False):
                return

            same_org = getattr(principal, "organization_id", None) == getattr(client, "organization_id", None)
            if getattr(principal, "is_admin", False) and same_org:
                return

            if (
                getattr(principal, "role", None) in ("bruger", "viewer")
                and client.status == "approved"
                and same_org
            ):
                return

        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Ingen adgang til HLS stream")

    async def get_response(self, path, scope):
        request = Request(scope)
        await self._check_hls_access(request, path)
        parts = path.split("/")
        if len(parts) != 2 or not livestream_media.is_public_hls_filename(parts[1]):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="HLS stream ikke fundet")

        # Når Ubuntu-klienten har kvitteret et eksplicit livestream_stop, skriver
        # backend en stop-marker. Den skjuler gamle manifest/segmenter, indtil en
        # ny uploader-generation udfører det autoritative HLS-reset.
        if path.endswith((".m3u8", ".ts", ".mp4", ".m4s")) and _hls_stop_marker_exists_for_static(path):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="HLS stream er stoppet")

        # index.m3u8 is rewritten in-place by the generation-aware uploader.
        # Starlette FileResponse stats the file before streaming it; if the
        # playlist grows between stat() and send(), Content-Length becomes stale
        # and Uvicorn raises "Response content longer than Content-Length".
        # Snapshot the small playlist into memory first so headers and body are
        # always derived from the exact same immutable bytes.
        if path.endswith('.m3u8'):
            full_path, stat_result = await asyncio.to_thread(self.lookup_path, path)
            if stat_result is None:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="HLS stream ikke fundet")
            try:
                payload = await asyncio.to_thread(Path(full_path).read_bytes)
            except (FileNotFoundError, IsADirectoryError, PermissionError):
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="HLS stream ikke fundet")
            response = Response(content=payload, media_type="application/vnd.apple.mpegurl")
            generation = livestream_media.manifest_generation(payload)
            if generation:
                response.headers["X-ClientFlow-HLS-Generation"] = generation
        else:
            response = await super().get_response(path, scope)

        if path.endswith('.m3u8'):
            response.headers["Content-Type"] = "application/vnd.apple.mpegurl"
        elif path.endswith('.ts'):
            response.headers["Content-Type"] = "video/mp2t"
        elif path.endswith(('.mp4', '.m4s')):
            response.headers["Content-Type"] = "video/mp4"
        if path.endswith(('.m3u8', '.ts', '.mp4', '.m4s')):
            response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
            response.headers["Pragma"] = "no-cache"
            response.headers["Expires"] = "0"
        return response


app.mount("/hls", AuthenticatedHLSStaticFiles(directory=HLS_DIR), name="hls")
logger.info("hls_static_mount_configured")

app.include_router(clients.router,    prefix="/api")
app.include_router(organizations.router, prefix="/api")
# Browser-login bruger /auth/* direkte. /api/auth/* bevares som Worklog-kompatibelt alias,
# så gamle bundles eller Render rewrites ikke sender auth-kald til frontendens SPA fallback.
app.include_router(auth_router,       prefix="/auth")
app.include_router(auth_router,       prefix="/api/auth")
app.include_router(calendar.router,   prefix="/api")
app.include_router(users.router,      prefix="/api")
app.include_router(enrollment.router, prefix="/api")
app.include_router(clientflow_releases.router, prefix="/api")
app.include_router(clientflow_release_administration.managed_router, prefix="/api")
app.include_router(clientflow_successor_evidence.router, prefix="/api")
app.include_router(clientflow_standard_deployments.managed_router, prefix="/api")
app.include_router(clientflow_deployments.managed_router, prefix="/api")
app.include_router(clientflow_rollbacks.managed_router, prefix="/api")
app.include_router(clientflow_update.router, prefix="/api")
app.include_router(websocket_tickets.router, prefix="/api")
app.include_router(maintenance.router, prefix="/api")
app.include_router(display_backup.router, prefix="/api")
app.include_router(operational_incidents.router, prefix="/api")
app.include_router(livestream_media.router, prefix="/api")
app.include_router(client_auth_compat_router, prefix="/api")
app.include_router(shared_domain_router, prefix="/api")
app.include_router(livestream_v2_router, prefix="/api")

# Default closed: only one explicitly configured test client can use these
# media routes. No change to HLS, Remote Desktop, terminal or agent wakeups.
from .livestream_wss_admission import PILOT_CLIENT_ID
from .routers.livestream_wss import create_livestream_wss_router
if PILOT_CLIENT_ID is not None:
    app.include_router(
        create_livestream_wss_router(allowed_origins=ALLOWED_ORIGINS, allowed_client_id=PILOT_CLIENT_ID),
        prefix="/api",
    )
app.include_router(terminal_auth_router,    prefix="/api")
app.include_router(remote_desktop_auth_router, prefix="/api")
app.include_router(remote_desktop_v2_router, prefix="/api")
app.include_router(native_rdp_tunnel_router, prefix="/api")
if os.environ.get("CLIENTFLOW_NATIVE_BINARY_HTTPS_ENABLED") == "true":
    from .routers.native_rdp_https_http import router as native_rdp_https_router

    app.include_router(native_rdp_https_router, prefix="/api")
app.include_router(terminal_router,        prefix="/api")
app.include_router(terminal_agent_router,  prefix="/api")


@app.head("/health", include_in_schema=False)
def head_health():
    # Installed ClientFlow clients use HEAD as an HTTPS connectivity probe.
    # HEAD must not emit a JSON body or touch the database.
    return Response(status_code=200)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/version")
def version(request: Request):
    """Returnér deploymentets ufølsomme releaseidentitet uden databasekald."""
    try:
        payload = build_release_identity(PRODUCT_NAME)
    except ReleaseIdentityUnavailable:
        logger.warning(
            "release_identity_unavailable request_id=%s",
            get_request_id(request),
        )
        response = json_error_response(
            request,
            status_code=503,
            error="release_identity_unavailable",
            detail="Releaseidentiteten er ikke tilgængelig",
            extra={"status": "unavailable"},
        )
        response.headers["Cache-Control"] = "no-store, max-age=0"
        return response

    response = JSONResponse(content=payload)
    response.headers["Cache-Control"] = "no-store, max-age=0"
    return response



@app.get("/health/db")
def health_db(request: Request):
    """Kontrollér både databaseforbindelse og Alembic schema-readiness."""
    try:
        with Session(engine) as session:
            session.exec(text("SELECT 1"))
            schema_status = check_schema_readiness(session.connection())
    except Exception as exc:
        logger.warning(
            "database_health_check_failed request_id=%s error_type=%s",
            get_request_id(request),
            type(exc).__name__,
        )
        return json_error_response(
            request,
            status_code=503,
            error="database_unavailable",
            detail="Databasen svarer ikke",
            extra={"status": "unavailable"},
        )

    if not schema_status.ready:
        logger.warning(
            "database_schema_not_ready request_id=%s reason=%s "
            "repository_head_count=%s database_head_count=%s",
            get_request_id(request),
            schema_status.reason,
            schema_status.repository_head_count,
            schema_status.database_head_count,
        )
        return json_error_response(
            request,
            status_code=503,
            error="database_schema_not_ready",
            detail="Databaseskemaet er ikke klar",
            extra={"status": "unavailable"},
        )

    return {"status": "ok"}


@app.get("/health/db-pool")
def health_db_pool(
    request: Request,
    _admin: User = Depends(get_current_superadmin_user),
):
    """Debug-endpoint til Render. Kræver superadmin og lækker ikke exceptions."""
    try:
        return {
            "status": "ok",
            "pool": engine.pool.status(),
            # Sikker klassifikation uden hostname, URL, brugernavn eller credentials.
            "topology": database_runtime_topology(),
        }
    except Exception as exc:
        logger.warning(
            "database_pool_health_check_failed request_id=%s error_type=%s",
            get_request_id(request),
            type(exc).__name__,
        )
        return json_error_response(
            request,
            status_code=503,
            error="database_unavailable",
            detail="Databasen svarer ikke",
            extra={"status": "unavailable"},
        )


@app.get("/")
def read_root():
    return {"message": f"{PRODUCT_NAME} API kører"}


@app.get("/ping")
def ping():
    return {"message": "pong"}


# Render terminates public TLS before the single-node Uvicorn HTTP port.
# Pin only the configured public Host; do not trust spoofable forwarded headers.
# Added last so it corrects the ASGI scheme before all other middleware/routes.
_public_https_host = os.getenv("DISPLAY_PUBLIC_HTTPS_HOST", "").strip()
if _public_https_host:
    app.add_middleware(PinnedPublicHttpsScheme, public_hostname=_public_https_host)
