import logging

from fastapi import APIRouter, Depends, HTTPException, Body, Request, Response, Header, Query
from pydantic import BaseModel, Field as PydanticField
from sqlmodel import select
from sqlalchemy.orm.attributes import set_committed_value
from typing import List, Optional, Dict, Any
from datetime import datetime, timezone
from ..db import get_session
from ..calendar_daily_reboot import daily_reboot_projection
from ..audit import add_audit_log
from ..client_health_policy import build_client_health_issues_for_principal
from ..models import (
    Client, ClientRead, ClientControlRoomListRead, ClientHealthIssueRead,
    ClientPresenceRead, ClientCreate, ClientUpdate, CalendarMarking, ChromeAction, Organization,
)
from ..auth import get_current_user, get_current_admin_user, get_current_superadmin_user, get_current_user_or_client, require_client_self_or_user, principal_is_client, get_password_hash, validate_password_strength
from ..models import utcnow
from ..observability import log_safe_exception
from ..realtime_wakeup import queue_wakeup_after_commit
from ..ui_realtime import (
    notify_ui_fleet_order_changed,
    issue_ui_realtime_capability,
    verify_ui_realtime_capability,
    capability_wait_timeout,
    wait_for_ui_change_async,
)
from ..lifecycle import ClientPurgeBlocked, prepare_client_for_permanent_delete
from ..clientflow_1244_identity_decommission import TOMBSTONE_REASON
from ..clientflow_deployments import active_deployment
from ..client_presence import ClientPresence, load_client_presence, load_client_presences_with_status_rows, load_client_with_presence_rows
from ..display_control import (
    active_display_control_command,
    display_agent_supports_commands,
    display_agent_supports_configuration_v2,
    display_command_legacy_action,
    display_read_projection,
    display_read_projections,
    get_display_desired_configuration,
    latest_display_status,
    lock_display_client,
    queue_display_command,
    set_display_desired_browser_refresh_interval,
    set_display_desired_kiosk_url,
)
from ..system_control import (
    active_system_command,
    build_encrypted_password_payload,
    firmware_update_projection,
    firmware_update_projection_from_command,
    local_management_projection,
    local_management_projection_from_command,
    load_latest_system_projection_commands,
    lock_system_client,
    os_update_projection,
    os_update_projection_from_command,
    power_projection,
    power_projection_from_command,
    queue_system_command,
    system_status_has_broker,
)
from ..terminal_v2_models import TerminalClient, TerminalCredential
from ..remote_desktop_v2_models import RemoteDesktopClient, RemoteDesktopCredential
from ..client_domain_models import ClientDomainStatus
from ..livestream_v2_models import LivestreamV2Generation, LivestreamV2AgentStatus
from ..season_service import (
    SeasonValidationError,
    apply_standard_times_to_existing_markings,
    build_season_calendar,
    current_and_next_seasons,
    current_season,
    effective_organization_times,
    ensure_client_calendar,
    validate_supported_season,
)
import secrets
import re
import uuid

logger = logging.getLogger(__name__)

router = APIRouter()

VALID_CLIENT_STATES = {"normal", "sleeping", "wakeup", "shutdown", "error", "updating", "rebooting"}

LEGACY_CLIENTFLOW_UPDATE_FIELDS = {
    "client_update_status",
    "client_update_message",
    "client_update_requested_at",
    "client_update_started_at",
    "client_update_finished_at",
    "client_update_error",
    "client_update_target_version",
    "client_update_target_release_sequence",
    "client_update_deployment_sequence",
    "client_update_applied_deployment_sequence",
    "client_update_allow_downgrade",
    "client_update_reason",
}
VALID_PENDING_CHROME_ACTION_SOURCES = {"actionbutton", "calendar", "viewer_heartbeat_timeout", "viewer_inactivity_timeout", "viewer_left_control_room", "control_room_back", "livestream_watchdog", "system", "api", "client", "self_update"}

BLOCKING_ACTIONS = {"start", "stop", "sleep", "wakeup", "restart", "shutdown", "reset_browser", "restart_browser"}

# Backend-side guardrails for UI actions. Frontend also disables buttons,
# but backend must be authoritative so direct API calls cannot start the
# kiosk browser while the client is in display sleep.
KIOSK_BROWSER_ACTIONS = {"start", "stop", "reset_browser", "restart_browser"}
DISPLAY_ONLY_ACTIONS = {"wakeup"}
DISPLAY_SLEEP_ACTIONS = {"sleep"}
ACTIONS_ALLOWED_WHILE_SLEEPING = {"wakeup", "none"}

DISPLAY_RESOLUTION_PRESETS = {
    "auto": (None, None),
    "hd_720p": (1280, 720),
    "hd_ready": (1366, 768),
    "hd_plus": (1600, 900),
    "full_hd": (1920, 1080),
    "qhd_1440p": (2560, 1440),
    "uhd_4k": (3840, 2160),
    "wxga": (1280, 800),
    "wuxga": (1920, 1200),
    "wqxga": (2560, 1600),
    "ultrawide_fhd": (2560, 1080),
    "ultrawide_qhd": (3440, 1440),
    "super_ultrawide": (5120, 1440),
    "signage_wide": (3840, 1080),
    "hd_portrait": (720, 1280),
    "hd_ready_portrait": (768, 1366),
    "full_hd_portrait": (1080, 1920),
    "qhd_portrait": (1440, 2560),
    "uhd_4k_portrait": (2160, 3840),
    "custom": (None, None),
}

DISPLAY_RESOLUTION_DESIRED_FIELDS = {
    "display_resolution_preset",
    "display_resolution_mode",
    "display_resolution_width",
    "display_resolution_height",
    "display_resolution_refresh_rate",
    "display_resolution_rotation",
}

DISPLAY_RESOLUTION_ACTION_FIELDS = {
    "display_resolution_action",
}

DESKTOP_LOCKDOWN_DESIRED_FIELDS = {
    "desktop_lockdown_enabled",
}

DESKTOP_LOCKDOWN_CLIENT_REPORT_FIELDS = {
    "desktop_lockdown_status",
    "desktop_lockdown_message",
    "desktop_lockdown_last_applied_at",
}

VALID_DESKTOP_LOCKDOWN_STATUSES = {
    "unknown",
    "pending",
    "applying",
    "applied",
    "rolling_back",
    "disabled",
    "error",
}

VALID_DISPLAY_RESOLUTION_ACTIONS = {"detect", "apply"}

DISPLAY_RESOLUTION_CLIENT_REPORT_FIELDS = {
    "display_resolution_current_output",
    "display_resolution_current_width",
    "display_resolution_current_height",
    "display_resolution_current_refresh_rate",
    "display_resolution_status",
    "display_resolution_error",
    "display_resolution_last_applied_at",
    "display_detected_outputs",
    "display_detected_updated_at",
}

VALID_DISPLAY_RESOLUTION_MODES = {"auto", "fixed"}
VALID_DISPLAY_ROTATIONS = {"normal", "left", "right", "inverted"}
VALID_DISPLAY_STATUSES = {"unknown", "pending", "detected", "applying", "applied", "error"}

SYSTEM_OWNED_STATES = {"rebooting", "shutdown", "updating"}

LEGACY_SYSTEM_COMMAND_FIELDS = {
    "pending_reboot",
    "pending_shutdown",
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
}


class LocalCfadminPasswordRequest(BaseModel):
    password: str = PydanticField(..., min_length=1, max_length=256)


class LocalHostnameRequest(BaseModel):
    name: str = PydanticField(..., min_length=1, max_length=253)


class LocalManagementStatusRequest(BaseModel):
    request_id: str
    status: str
    message: Optional[str] = None
    error: Optional[str] = None


class LocalManagementRead(BaseModel):
    action: Optional[str] = None
    request_id: Optional[str] = None
    desired_hostname: Optional[str] = None
    desired_client_name: Optional[str] = None
    status: str
    message: str
    requested_at: Optional[datetime] = None
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    error: Optional[str] = None


class LocalManagementHostnameRead(LocalManagementRead):
    name: str


class OsUpdateRead(BaseModel):
    ok: bool
    command_id: str
    already_requested: Optional[bool] = None
    pending_os_update: bool
    ubuntu_update_status: str
    ubuntu_update_step: Optional[str] = None
    ubuntu_update_message: Optional[str] = None
    ubuntu_update_error: Optional[str] = None
    ubuntu_update_started_at: Optional[datetime] = None
    ubuntu_update_updated_at: Optional[datetime] = None
    ubuntu_update_finished_at: Optional[datetime] = None
    ubuntu_update_progress: Optional[int] = None
    ubuntu_update_package_count: Optional[int] = None
    ubuntu_update_reboot_required: Optional[bool] = None


class ClientOrganizationChangeRequest(BaseModel):
    organization_id: Optional[int] = None
    season: Optional[str] = None
    apply_organization_standard_times: bool = True
    preserve_manual_times: bool = True


class ClientOrganizationChangeResponse(ClientRead):
    calendar_updated: bool = False
    calendar_changed_days: int = 0
    manual_days_preserved: int = 0
    season: str


class ClientApprovalRequest(BaseModel):
    organization_id: Optional[int] = None
    kiosk_url: Optional[str] = None



EXPECTED_CLIENT_TIMEZONE = "Europe/Copenhagen"
CLOCK_DRIFT_WARNING_SECONDS = 30.0
CLOCK_DRIFT_CRITICAL_SECONDS = 60.0
DIAGNOSTIC_FIELDS = {
    "diagnostics_updated_at",
    "system_timezone",
    "ntp_enabled",
    "ntp_synchronized",
    "client_time_utc",
    "active_network_type",
    "active_network_interface",
    "active_network_ip",
    "active_network_mac",
    "service_clientflow_status",
    "service_calendar_status",
    "service_browser_guard_status",
    "service_remote_terminal_status",
    "service_admin_terminal_status",
    "service_remote_desktop_status",
    "service_kiosk_x11_guard_status",  # legacy/optional; kept for backward compatibility
    "service_livestream_status",
    "service_selfupdate_status",
    "service_ubuntu_update_status",
    "service_local_reboot_reporter_status",
    "service_local_shutdown_reporter_status",
    "livestream_process_status",
}

POWER_LIFECYCLE_FIELDS = {
    "last_boot_id",
    "last_boot_at",
    "last_power_event",
    "last_power_event_at",
    "last_power_event_source",
    "last_reboot_started_at",
    "last_shutdown_started_at",
}


def _now_naive_utc() -> datetime:
    return utcnow()


def _normalise_reported_utc(value: object) -> Optional[datetime]:
    if value is None:
        return None
    parsed: datetime
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None:
        return parsed
    return parsed.astimezone(timezone.utc).replace(tzinfo=None)


def _apply_time_integrity_report(client: Client, fields: set[str]) -> None:
    """Compute the authoritative clock result at receipt time.

    The client reports its UTC clock, configured timezone and NTP state. The
    backend computes drift against its own UTC clock so a compromised or stale
    client cannot declare itself healthy by sending a fabricated drift/status.
    """
    if not ({
        "system_timezone", "ntp_enabled", "ntp_synchronized", "client_time_utc"
    } & fields):
        return

    reported = _normalise_reported_utc(getattr(client, "client_time_utc", None))
    client.client_time_utc = reported
    timezone_value = str(getattr(client, "system_timezone", None) or "").strip() or None
    client.system_timezone = timezone_value

    drift: Optional[float] = None
    if reported is not None:
        drift = round(abs((utcnow() - reported).total_seconds()), 3)
    client.clock_drift_seconds = drift

    reasons: list[str] = []
    status = "ok"
    if timezone_value != EXPECTED_CLIENT_TIMEZONE:
        status = "critical"
        reasons.append(
            f"Tidszone er {timezone_value or 'ukendt'}; forventet {EXPECTED_CLIENT_TIMEZONE}"
        )
    if client.ntp_enabled is not True:
        if client.ntp_enabled is False:
            status = "critical"
        elif status == "ok":
            status = "warning"
        reasons.append("NTP er deaktiveret" if client.ntp_enabled is False else "NTP-status er ukendt")
    if client.ntp_synchronized is not True:
        if client.ntp_synchronized is False:
            status = "critical"
        elif status == "ok":
            status = "warning"
        reasons.append(
            "Systemuret er ikke NTP-synkroniseret"
            if client.ntp_synchronized is False
            else "NTP-synkronisering er ukendt"
        )
    if drift is None:
        if status == "ok":
            status = "warning"
        reasons.append("Klientens UTC-tid mangler")
    elif drift > CLOCK_DRIFT_CRITICAL_SECONDS:
        status = "critical"
        reasons.append(f"Ur-afvigelse er {drift:.1f} sekunder")
    elif drift > CLOCK_DRIFT_WARNING_SECONDS:
        if status == "ok":
            status = "warning"
        reasons.append(f"Ur-afvigelse er {drift:.1f} sekunder")

    client.time_sync_status = status
    client.time_sync_message = " · ".join(reasons) if reasons else "Tidszone, NTP og systemur er korrekte"


# Felter som en klient med client-token selv må opdatere på /clients/{id}/update.
# Admin/frontend kan fortsat opdatere alle de eksisterende ClientUpdate-felter.
CLIENT_SELF_UPDATE_FIELDS = {
    "machine_id",
    "ubuntu_version",
    "uptime",
    "wifi_ip_address",
    "wifi_mac_address",
    "lan_ip_address",
    "lan_mac_address",
    "pending_chrome_action",
    "pending_chrome_action_source",
    "state",
    "livestream_status",
    "livestream_last_segment",
    "livestream_last_error",
    "diagnostics_updated_at",
    "system_timezone",
    "ntp_enabled",
    "ntp_synchronized",
    "client_time_utc",
    "active_network_type",
    "active_network_interface",
    "active_network_ip",
    "active_network_mac",
    "service_clientflow_status",
    "service_calendar_status",
    "service_browser_guard_status",
    "service_remote_terminal_status",
    "service_admin_terminal_status",
    "service_remote_desktop_status",
    "service_kiosk_x11_guard_status",  # legacy/optional; kept for backward compatibility
    "service_livestream_status",
    "service_selfupdate_status",
    "service_ubuntu_update_status",
    "service_local_reboot_reporter_status",
    "service_local_shutdown_reporter_status",
    "livestream_process_status",
    "display_resolution_current_output",
    "display_resolution_current_width",
    "display_resolution_current_height",
    "display_resolution_current_refresh_rate",
    "display_resolution_status",
    "display_resolution_error",
    "display_resolution_last_applied_at",
    "display_detected_outputs",
    "display_detected_updated_at",
    "ubuntu_updates_available",
    "client_version",
    "client_version_patch",
    "client_version_updated_at",
    "desktop_lockdown_status",
    "desktop_lockdown_message",
    "desktop_lockdown_last_applied_at",
}


def normalize_client_state(value: str) -> str:
    normalized = str(value).lower()
    if normalized == "sleep":
        return "sleeping"
    return normalized


def _as_naive_utc(dt):
    """
    DB-datetimefelter kan være naive UTC eller timezone-aware.
    Sammenlign altid som naive UTC.
    """
    if dt is None:
        return None
    if getattr(dt, "tzinfo", None) is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _chrome_action_value(value):
    """Returnerer Enum.value når feltet er ChromeAction, ellers string/None."""
    if value is None:
        return None
    return getattr(value, "value", value)


def _normalize_chrome_action_name(action):
    if action is None:
        return None
    value = getattr(action, "value", action)
    return str(value).strip().lower()


def _principal_log_context(user) -> tuple[str, Optional[int], str]:
    try:
        if principal_is_client(user):
            return "client", getattr(user, "id", None), "client"
    except Exception:
        pass
    return "user", getattr(user, "id", None), getattr(user, "role", None) or "unknown"


def _current_update_detail(client: Client) -> str:
    """Giver en mere præcis besked, når klienten allerede er låst af en update."""
    pending_action = _chrome_action_value(getattr(client, "pending_chrome_action", None))
    if pending_action and str(pending_action).lower() != "none":
        return f"Klienten er allerede ved at opdatere ({pending_action})"

    if getattr(client, "pending_os_update", False):
        return "Klienten er allerede ved at opdatere (os_update)"

    return "Klienten er allerede ved at opdatere"


def _lock_client_lifecycle_change(session, client: Client) -> None:
    """Hold canonical client lock through the lifecycle writer's commit."""
    from ..clientflow_retention_reservation import require_no_pending
    try:
        lock_system_client(session, client.id)
        session.refresh(client)
        require_no_pending(session, client_id=client.id)
    except ValueError as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc


def _require_no_active_clientflow_deployment(session, client_id: int) -> None:
    deployment = active_deployment(session, client_id=client_id)
    if deployment is not None:
        raise HTTPException(
            status_code=409,
            detail=(
                "Klienten har en aktiv canonical ClientFlow-deployment "
                f"({deployment.state}). Vent til deploymenten er afsluttet."
            ),
        )


def _client_state_value(client: Client) -> str:
    return normalize_client_state(str(getattr(client, "state", "normal") or "normal").strip().lower())


def _validate_chrome_command_state(client: Client, action: str, current_pca: str):
    """
    Central backend guard for kiosk/display actions.

    Frontend disables buttons for the same cases, but this guard is the
    authoritative protection for direct API calls and stale browser UIs.

    Return a dict for idempotent OK/no-op cases. Raise HTTPException for
    invalid transitions. Return None when action may continue normally.
    """
    action = _normalize_chrome_action_name(action) or ""
    current_pca = _normalize_chrome_action_name(current_pca) or "none"
    state = _client_state_value(client)
    approved = _client_is_approved(client)

    if not action:
        raise HTTPException(status_code=400, detail="Missing action")

    # Wake is display-only. If a stale UI calls wake while the client is already
    # awake, treat it as idempotent success instead of starting Chrome or
    # clearing cookies/browser data.
    if action == "wakeup" and not state.startswith("sleep"):
        if current_pca == "wakeup":
            return {
                "status": "ok",
                "already_requested": True,
                "pending_chrome_action": current_pca,
                "message": "Væk fra dvale er allerede sendt",
            }
        return {
            "status": "ok",
            "already_awake": True,
            "pending_chrome_action": current_pca,
            "message": "Klienten er allerede vågen",
        }

    if state.startswith("sleep"):
        if action == "sleep":
            return {
                "status": "ok",
                "already_sleeping": True,
                "pending_chrome_action": current_pca,
                "message": "Klienten er allerede i dvale",
            }
        if action not in ACTIONS_ALLOWED_WHILE_SLEEPING:
            raise HTTPException(
                status_code=409,
                detail=(
                    "Klienten er i dvale. Brug 'Væk fra dvale' først. "
                    "Wake er display-only og starter ikke kiosk browseren."
                ),
            )

    if action in KIOSK_BROWSER_ACTIONS and not approved:
        raise HTTPException(
            status_code=409,
            detail="Kiosk browser kan kun styres på en godkendt klient",
        )


    return None



def _field_value(client, client_update, fields, name, default=None):
    if name in fields:
        return getattr(client_update, name)
    return getattr(client, name, default)


def _normalize_client_name(value) -> str:
    name = str(value or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="Klientnavn må ikke være tomt")
    if len(name) > 255:
        raise HTTPException(status_code=400, detail="Klientnavn er for langt")
    return name


def _normalize_linux_hostname(value) -> str:
    hostname = str(value or "").strip()
    if not hostname:
        raise HTTPException(status_code=400, detail="Lokalt hostname må ikke være tomt")
    if len(hostname) > 253:
        raise HTTPException(status_code=400, detail="Lokalt hostname er for langt")
    if hostname.endswith("."):
        hostname = hostname[:-1]
    labels = hostname.split(".")
    if not labels or any(not label for label in labels):
        raise HTTPException(status_code=400, detail="Lokalt hostname har ugyldigt format")
    for label in labels:
        if len(label) > 63:
            raise HTTPException(status_code=400, detail="Et hostname-led må højst være 63 tegn")
        if label.startswith("-") or label.endswith("-"):
            raise HTTPException(status_code=400, detail="Hostname-led må ikke starte eller slutte med bindestreg")
        if not re.fullmatch(r"[A-Za-z0-9-]+", label):
            raise HTTPException(status_code=400, detail="Hostname må kun indeholde bogstaver, tal, bindestreg og punktum")
    return hostname.lower()


def _normalize_local_client_display_name(value) -> str:
    name = str(value or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="Klientnavn må ikke være tomt")
    if len(name) > 120:
        raise HTTPException(status_code=400, detail="Klientnavn er for langt")
    if any(ch in name for ch in ("\n", "\r", "\x00")):
        raise HTTPException(status_code=400, detail="Klientnavn må ikke indeholde linjeskift")
    return name


def _derive_linux_hostname_from_client_name(value) -> str:
    name = _normalize_local_client_display_name(value)
    slug = re.sub(r"[^A-Za-z0-9]+", "-", name).strip("-").lower()
    slug = re.sub(r"-+", "-", slug)
    if not slug:
        raise HTTPException(status_code=400, detail="Klientnavn kan ikke omsættes til hostname")
    return _normalize_linux_hostname(slug[:63].strip("-"))


def _validate_local_password(password: str) -> str:
    value = str(password or "")
    if any(ch in value for ch in ("\n", "\r", "\x00")):
        raise HTTPException(status_code=400, detail="Kodeord må ikke indeholde linjeskift eller nul-tegn")
    validate_password_strength(value)
    return value


def _validate_display_resolution_update(client: Client, client_update: ClientUpdate, fields: set[str]) -> None:
    desired_changed = bool(DISPLAY_RESOLUTION_DESIRED_FIELDS & set(fields))
    report_changed = bool(DISPLAY_RESOLUTION_CLIENT_REPORT_FIELDS & set(fields))

    if desired_changed:
        mode = str(_field_value(client, client_update, fields, "display_resolution_mode", "auto") or "auto").strip().lower()
        preset = str(_field_value(client, client_update, fields, "display_resolution_preset", "auto") or "auto").strip().lower()
        rotation = str(_field_value(client, client_update, fields, "display_resolution_rotation", "normal") or "normal").strip().lower()
        width = _field_value(client, client_update, fields, "display_resolution_width", None)
        height = _field_value(client, client_update, fields, "display_resolution_height", None)
        refresh = _field_value(client, client_update, fields, "display_resolution_refresh_rate", None)

        if mode not in VALID_DISPLAY_RESOLUTION_MODES:
            raise HTTPException(status_code=400, detail=f"Ugyldig display_resolution_mode '{mode}'")
        if preset not in DISPLAY_RESOLUTION_PRESETS:
            raise HTTPException(status_code=400, detail=f"Ugyldig display_resolution_preset '{preset}'")
        if rotation not in VALID_DISPLAY_ROTATIONS:
            raise HTTPException(status_code=400, detail=f"Ugyldig display_resolution_rotation '{rotation}'")

        if mode == "auto" or preset == "auto":
            return

        if width is None or height is None:
            raise HTTPException(status_code=400, detail="Bredde og højde er påkrævet ved fast skærmopløsning")
        try:
            w = int(width)
            h = int(height)
        except Exception:
            raise HTTPException(status_code=400, detail="Bredde/højde skal være heltal")
        if w < 320 or h < 240 or w > 8192 or h > 8192:
            raise HTTPException(status_code=400, detail="Skærmopløsning skal være mellem 320×240 og 8192×8192")

        if refresh not in (None, ""):
            try:
                r = float(refresh)
            except Exception:
                raise HTTPException(status_code=400, detail="Refresh rate skal være et tal")
            if r < 1 or r > 240:
                raise HTTPException(status_code=400, detail="Refresh rate skal være mellem 1 og 240 Hz")

    if "display_resolution_action" in fields:
        action_value = getattr(client_update, "display_resolution_action", None)
        if action_value not in (None, ""):
            action = str(action_value).strip().lower()
            if action not in VALID_DISPLAY_RESOLUTION_ACTIONS:
                raise HTTPException(status_code=400, detail=f"Ugyldig display_resolution_action '{action}'")

    if report_changed:
        status_value = getattr(client_update, "display_resolution_status", None)
        if "display_resolution_status" in fields and status_value is not None:
            status = str(status_value).strip().lower()
            if status not in VALID_DISPLAY_STATUSES:
                raise HTTPException(status_code=400, detail=f"Ugyldig display_resolution_status '{status}'")


def _apply_display_resolution_fields(client: Client, client_update: ClientUpdate, fields: set[str]) -> None:
    if "display_resolution_preset" in fields:
        client.display_resolution_preset = (client_update.display_resolution_preset or "auto")
    if "display_resolution_mode" in fields:
        client.display_resolution_mode = (client_update.display_resolution_mode or "auto")
    if "display_resolution_width" in fields:
        client.display_resolution_width = client_update.display_resolution_width
    if "display_resolution_height" in fields:
        client.display_resolution_height = client_update.display_resolution_height
    if "display_resolution_refresh_rate" in fields:
        client.display_resolution_refresh_rate = client_update.display_resolution_refresh_rate
    if "display_resolution_rotation" in fields:
        client.display_resolution_rotation = client_update.display_resolution_rotation or "normal"

    if "display_resolution_action" in fields:
        action_value = client_update.display_resolution_action
        client.display_resolution_action = str(action_value).strip().lower() if action_value not in (None, "") else None

    desired_changed = bool(DISPLAY_RESOLUTION_DESIRED_FIELDS & set(fields))
    action_requested = "display_resolution_action" in fields and getattr(client, "display_resolution_action", None) in VALID_DISPLAY_RESOLUTION_ACTIONS

    if desired_changed:
        if "display_resolution_action" not in fields:
            client.display_resolution_action = "apply"
        client.display_resolution_updated_at = utcnow()
        client.display_resolution_status = "pending"
        client.display_resolution_error = None
    elif action_requested:
        client.display_resolution_updated_at = utcnow()
        client.display_resolution_status = "pending"
        client.display_resolution_error = None

    if "display_resolution_current_output" in fields:
        client.display_resolution_current_output = client_update.display_resolution_current_output
    if "display_resolution_current_width" in fields:
        client.display_resolution_current_width = client_update.display_resolution_current_width
    if "display_resolution_current_height" in fields:
        client.display_resolution_current_height = client_update.display_resolution_current_height
    if "display_resolution_current_refresh_rate" in fields:
        client.display_resolution_current_refresh_rate = client_update.display_resolution_current_refresh_rate
    if "display_resolution_status" in fields:
        client.display_resolution_status = client_update.display_resolution_status
    if "display_resolution_error" in fields:
        client.display_resolution_error = client_update.display_resolution_error
    if "display_resolution_last_applied_at" in fields:
        client.display_resolution_last_applied_at = client_update.display_resolution_last_applied_at
    if "display_detected_outputs" in fields:
        client.display_detected_outputs = client_update.display_detected_outputs
    if "display_detected_updated_at" in fields:
        client.display_detected_updated_at = client_update.display_detected_updated_at

def _client_is_deleted(client: Client) -> bool:
    return getattr(client, "deleted_at", None) is not None or str(getattr(client, "status", "") or "").lower() == "deleted"


VIEWER_ROLE = "viewer"
OPERATOR_USER_ROLES = {"bruger"}
USER_CHROME_COMMANDS = {"start", "stop", "reset_browser", "restart_browser", "sleep", "wakeup"}
ADMIN_CHROME_COMMANDS = USER_CHROME_COMMANDS | {"reboot"}
ADMIN_UPDATE_FIELDS = {
    "locality", "kiosk_url", "browser_refresh_interval_sec",
    "display_resolution_mode", "display_resolution_width", "display_resolution_height",
    "display_resolution_refresh_rate", "display_resolution_output", "display_resolution_action",
}
USER_UPDATE_FIELDS = {"locality", "kiosk_url", "browser_refresh_interval_sec"}


def _same_organization(user, client: Client) -> bool:
    user_org = getattr(user, "organization_id", None)
    client_org = getattr(client, "organization_id", None)
    return user_org is not None and client_org is not None and user_org == client_org


def _client_is_approved(client: Client) -> bool:
    return str(getattr(client, "status", "") or "").lower() == "approved"


def _require_admin_client_access(user, client: Client) -> None:
    if getattr(user, "is_superadmin", False):
        return
    if getattr(user, "is_admin", False) and _same_organization(user, client):
        return
    raise HTTPException(status_code=403, detail="Du har ikke adgang til denne klient")


def _require_client_read_access(principal, client: Client, *, include_deleted: bool = False) -> None:
    if principal_is_client(principal):
        require_client_self_or_user(principal, client.id)
        return

    if _client_is_deleted(client) and not include_deleted:
        raise HTTPException(status_code=404, detail="Client not found")

    if getattr(principal, "is_superadmin", False):
        return

    # Se adgang er global demo-/læseadgang: må se, men aldrig ændre.
    if getattr(principal, "role", None) == VIEWER_ROLE:
        return

    if getattr(principal, "is_admin", False):
        if _same_organization(principal, client):
            return
        raise HTTPException(status_code=403, detail="Du har ikke adgang til denne klient")

    if getattr(principal, "role", None) == "bruger":
        if _client_is_approved(client) and _same_organization(principal, client):
            return

    raise HTTPException(status_code=403, detail="Du har ikke adgang til denne klient")


def _require_client_status_write_access(principal, client: Client) -> None:
    if principal_is_client(principal):
        require_client_self_or_user(principal, client.id)
        return
    _require_admin_client_access(principal, client)


def _require_system_action_access(user, client: Client, action: str) -> None:
    if principal_is_client(user):
        raise HTTPException(status_code=403, detail="Klient-token må ikke sende System-kommandoer")
    normalized = str(action or "").strip().lower()
    if getattr(user, "is_superadmin", False):
        return
    if getattr(user, "is_admin", False) and _same_organization(user, client) and normalized == "reboot":
        return
    if getattr(user, "role", None) == VIEWER_ROLE:
        raise HTTPException(status_code=403, detail="Se adgang har kun læseadgang")
    raise HTTPException(status_code=403, detail=f"System-handlingen '{normalized}' kræver superadmin")


def _require_client_operator_access(user, client: Client, action: str) -> None:
    if principal_is_client(user):
        raise HTTPException(status_code=403, detail="Klient-token må ikke sende browserkommandoer")

    action = _normalize_chrome_action_name(action) or ""

    if getattr(user, "is_superadmin", False):
        return

    if getattr(user, "is_admin", False):
        if not _same_organization(user, client):
            raise HTTPException(status_code=403, detail="Du har ikke adgang til denne klient")
        if action in ADMIN_CHROME_COMMANDS:
            return
        raise HTTPException(status_code=403, detail=f"Handlingen '{action}' kræver superadmin")

    if getattr(user, "role", None) in OPERATOR_USER_ROLES:
        if _client_is_approved(client) and _same_organization(user, client) and action in USER_CHROME_COMMANDS:
            return
        raise HTTPException(status_code=403, detail="Du har ikke adgang til denne handling")

    raise HTTPException(status_code=403, detail="Se adgang har kun læseadgang")


def _allowed_user_update_fields(user) -> set[str]:
    if getattr(user, "is_superadmin", False):
        return set(ClientUpdate.model_fields.keys())
    if getattr(user, "is_admin", False):
        return set(ADMIN_UPDATE_FIELDS)
    if getattr(user, "role", None) == "bruger":
        return set(USER_UPDATE_FIELDS)
    return set()


SYSTEM_TERMINAL_STEPS = {
    "system_reboot_countdown",
    "system_rebooting",
    "system_shutting_down",
}

CHROME_RUNNING_STEPS = {
    "start_chrome",
    "chrome_opened_manual",
}

CHROME_STOPPED_STEPS = {
    "chrome_closed_programmatically",
    "chrome_closed_manual",
    "shutdown_chrome",
    "system_sleep",
    "system_sleep_complete",
    "display_sleep",
    "display_sleep_complete",
    "display_wake",
    "display_wake_complete",
    "system_wake",
    "system_wake_complete",
    "system_rebooting",
    "system_shutting_down",
}


def _infer_chrome_running_from_status(status: Optional[str], step: Optional[str]) -> Optional[bool]:
    """Best-effort runtime flag for the control room.

    The backend cannot inspect the actual Chrome process, but it can expose the
    latest client-reported status consistently so the frontend does not have to
    parse Danish status text in several components. Return None when the latest
    step/status is transitional or unknown.
    """
    step_norm = str(step or "").strip().lower()
    if step_norm in CHROME_RUNNING_STEPS:
        return True
    if step_norm in CHROME_STOPPED_STEPS:
        return False

    status_norm = str(status or "").strip().lower()
    if any(token in status_norm for token in ("kiosk browser kører", "browser kører", "browser startet")):
        return True
    if any(token in status_norm for token in ("browser lukket", "browser stoppet", "lukket ved systemstart")):
        return False
    return None


NETWORK_OK_TYPES = {"lan", "ethernet", "wired", "wifi", "wi-fi", "wlan"}
NETWORK_EMPTY_VALUES = {"", "none", "no_network", "ingen", "ukendt", "unknown", "offline", "disconnected", "not_connected"}


def _has_network_value(value: Optional[str]) -> bool:
    raw = str(value or "").strip()
    return bool(raw) and raw.lower() not in NETWORK_EMPTY_VALUES


def _derive_network_status(client: Client) -> Dict[str, Any]:
    """Derive network diagnostics without turning diagnostics into liveness.

    Shared Status-domain presence is the sole authority for backend reachability.
    These fields describe the last network snapshot reported by the client and
    are intentionally informational: stale or missing diagnostics must never
    override canonical liveness or gate control-plane actions.
    """
    active_type = str(getattr(client, "active_network_type", "") or "").strip()
    active_ip = str(getattr(client, "active_network_ip", "") or "").strip()
    active_interface = str(getattr(client, "active_network_interface", "") or "").strip()
    active_mac = str(getattr(client, "active_network_mac", "") or "").strip()
    wifi_ip = str(getattr(client, "wifi_ip_address", "") or "").strip()
    lan_ip = str(getattr(client, "lan_ip_address", "") or "").strip()
    diagnostics_at = getattr(client, "diagnostics_updated_at", None)

    has_active_network = any(_has_network_value(v) for v in (active_type, active_ip, active_interface, active_mac))
    has_adapter_ip = any(_has_network_value(v) for v in (wifi_ip, lan_ip))

    if has_active_network or has_adapter_ip:
        label = active_type or ("WiFi" if _has_network_value(wifi_ip) else "LAN" if _has_network_value(lan_ip) else "netværk")
        ip = active_ip or wifi_ip or lan_ip
        suffix = f" · {ip}" if _has_network_value(ip) else ""
        return {
            "network_status": "ok",
            "network_status_message": f"Seneste netværksdiagnostik: {label}{suffix}",
            "network_status_color": "green",
            "network_has_connection": True,
        }

    if diagnostics_at is not None:
        return {
            "network_status": "no_network",
            "network_status_message": "Seneste diagnostik registrerede ingen aktiv netværksforbindelse",
            "network_status_color": "red",
            "network_has_connection": False,
        }

    return {
        "network_status": "unknown",
        "network_status_message": "Netværksdiagnostik er endnu ikke rapporteret",
        "network_status_color": "orange",
        "network_has_connection": None,
    }


def _set_runtime_read_attr(obj, key: str, value) -> None:
    """Attach response-only values without creating a persistence write-path.

    SQLAlchemy-mapped attributes must never be assigned with ordinary
    ``setattr`` here: doing so marks the ORM instance dirty and a later query
    may autoflush a read projection back into legacy Client columns.  Treat
    mapped values as already-committed in-memory response state instead.
    Non-mapped response-only fields stay in ``__dict__``.
    """
    mapper = getattr(type(obj), "__mapper__", None)
    if mapper is not None and key in mapper.attrs:
        set_committed_value(obj, key, value)
        return
    try:
        obj.__dict__[key] = value
    except Exception:
        object.__setattr__(obj, key, value)


def _apply_network_status_for_read(client: Client) -> None:
    for key, value in _derive_network_status(client).items():
        _set_runtime_read_attr(client, key, value)


_CHROME_PACKAGE_VERSION = re.compile(r"[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}-[1-9][0-9]{0,5}")


def _chrome_package_projection(presence: ClientPresence) -> dict | None:
    """Sanitize the existing authenticated durable Status sample at read time."""
    status = presence.status
    payload = status.status_payload or {}
    row = payload.get("chrome_package")
    if (not isinstance(row, dict) or set(row) != {"schema_version", "installed_version", "active_lock_version"}
            or type(row["schema_version"]) is not int or row["schema_version"] != 1):
        return None
    versions = [row["installed_version"], row["active_lock_version"]]
    if any(v is not None and (not isinstance(v, str) or not _CHROME_PACKAGE_VERSION.fullmatch(v)) for v in versions):
        return None
    stamp = _normalise_reported_utc(status.status_reported_at)
    fresh = status.is_online and stamp is not None and -5 <= (utcnow() - stamp).total_seconds() <= 120
    installed, target = versions
    state = "stale" if not fresh else "unknown" if installed is None or target is None else (
        "matches_active_lock" if installed == target else "differs_from_active_lock")
    return {"schema_version": 1, "installed_version": installed, "active_lock_version": target,
            "state": state, "reported_at": stamp}


def _apply_status_runtime_snapshot(client: Client, presence: ClientPresence) -> None:
    """Project canonical Status telemetry at read time without duplicate authority."""
    payload = presence.status.status_payload or {}
    _set_runtime_read_attr(client, "chrome_package", _chrome_package_projection(presence))
    maintenance = payload.get("update_maintenance")
    if isinstance(maintenance, dict) and maintenance.get("schema_version") == 1:
        # The Status agent owns this sanitized snapshot. Never persist it in
        # Client rows or compute an independent runtime status database write.
        _set_runtime_read_attr(client, "update_maintenance", maintenance)
    else:
        _set_runtime_read_attr(client, "update_maintenance", None)
    if presence.status.agent_version:
        _set_runtime_read_attr(client, "client_version", presence.status.agent_version)
        _set_runtime_read_attr(client, "client_version_updated_at", presence.status.reported_at)

    uptime_seconds = payload.get("uptime_seconds")
    if uptime_seconds is not None:
        try:
            _set_runtime_read_attr(client, "uptime", str(max(0, int(float(uptime_seconds)))))
        except (TypeError, ValueError):
            pass

    if payload.get("ubuntu_version"):
        _set_runtime_read_attr(client, "ubuntu_version", str(payload["ubuntu_version"])[:200])

    diagnostics_at = _normalise_reported_utc(payload.get("diagnostics_updated_at"))
    client_time = _normalise_reported_utc(payload.get("client_time_utc"))
    if diagnostics_at is not None:
        _set_runtime_read_attr(client, "diagnostics_updated_at", diagnostics_at)
    if client_time is not None:
        _set_runtime_read_attr(client, "client_time_utc", client_time)

    timezone_value = str(payload.get("system_timezone") or "").strip() or None
    ntp_enabled = payload.get("ntp_enabled") if isinstance(payload.get("ntp_enabled"), bool) else None
    ntp_synchronized = payload.get("ntp_synchronized") if isinstance(payload.get("ntp_synchronized"), bool) else None
    status_reported_at = _normalise_reported_utc(getattr(presence.status, "status_reported_at", None))
    reported_at = _normalise_reported_utc(presence.status.reported_at)
    drift_reference = status_reported_at or reported_at or utcnow()
    drift = round(abs((drift_reference - client_time).total_seconds()), 3) if client_time is not None else None
    time_reasons: list[str] = []
    time_status = "ok"
    if timezone_value != EXPECTED_CLIENT_TIMEZONE:
        time_status = "critical"
        time_reasons.append(f"Tidszone er {timezone_value or 'ukendt'}; forventet {EXPECTED_CLIENT_TIMEZONE}")
    if ntp_enabled is not True:
        time_status = "critical" if ntp_enabled is False else ("warning" if time_status == "ok" else time_status)
        time_reasons.append("NTP er deaktiveret" if ntp_enabled is False else "NTP-status er ukendt")
    if ntp_synchronized is not True:
        time_status = "critical" if ntp_synchronized is False else ("warning" if time_status == "ok" else time_status)
        time_reasons.append("Systemuret er ikke NTP-synkroniseret" if ntp_synchronized is False else "NTP-synkronisering er ukendt")
    if drift is None:
        if time_status == "ok":
            time_status = "warning"
        time_reasons.append("Klientens UTC-tid mangler")
    elif drift > CLOCK_DRIFT_CRITICAL_SECONDS:
        time_status = "critical"
        time_reasons.append(f"Ur-afvigelse er {drift:.1f} sekunder")
    elif drift > CLOCK_DRIFT_WARNING_SECONDS:
        if time_status == "ok":
            time_status = "warning"
        time_reasons.append(f"Ur-afvigelse er {drift:.1f} sekunder")
    _set_runtime_read_attr(client, "clock_drift_seconds", drift)
    _set_runtime_read_attr(client, "time_sync_status", time_status)
    _set_runtime_read_attr(
        client,
        "time_sync_message",
        " · ".join(time_reasons) if time_reasons else "Tidszone, NTP og systemur er korrekte",
    )

    for field in (
        "system_timezone", "active_network_type", "active_network_interface",
        "active_network_ip", "active_network_mac", "wifi_ip_address",
        "wifi_mac_address", "lan_ip_address", "lan_mac_address",
    ):
        if field in payload:
            value = payload.get(field)
            _set_runtime_read_attr(client, field, str(value)[:255] if value is not None else None)
    for field in ("ntp_enabled", "ntp_synchronized"):
        if field in payload and (payload.get(field) is None or isinstance(payload.get(field), bool)):
            _set_runtime_read_attr(client, field, payload.get(field))

    services = payload.get("services") if isinstance(payload.get("services"), dict) else {}
    service_projection = {
        "service_clientflow_status": "clientflow-status-agent.service",
        "service_calendar_status": "clientflow-calendar.service",
        "service_browser_guard_status": "clientflow-browser-guard.service",
        "service_remote_terminal_status": "clientflow-terminal-agent.service",
        "service_admin_terminal_status": "clientflow-root-terminal-broker.socket",
        "service_remote_desktop_status": "clientflow-remote-desktop-agent.service",
        "service_livestream_status": "clientflow-livestream-producer.service",
        "service_selfupdate_status": "clientflow-updater.timer",
        "service_ubuntu_update_status": "clientflow-system-broker.socket",
    }
    for field, unit in service_projection.items():
        value = str(services[unit])[:40] if unit in services else None
        _set_runtime_read_attr(client, field, value)


def _update_check_fresh(value: object, max_age_seconds: int) -> bool:
    stamp = _normalise_reported_utc(value)
    return stamp is not None and -60 <= (utcnow() - stamp).total_seconds() <= max_age_seconds


def _apply_presence_for_read(client: Client, presence: ClientPresence) -> None:
    _set_runtime_read_attr(client, "presence", presence.public_dict())
    _apply_status_runtime_snapshot(client, presence)
    system_payload = presence.system.status_payload if isinstance(presence.system.status_payload, dict) else {}
    firmware = system_payload.get("firmware") if isinstance(system_payload.get("firmware"), dict) else None
    if firmware is not None:
        firmware = dict(firmware)
        firmware["stale"] = not _update_check_fresh(firmware.get("checked_at"), 22500)
    _set_runtime_read_attr(client, "firmware", firmware)
    ubuntu = system_payload.get("ubuntu_update_inventory")
    ubuntu = dict(ubuntu) if isinstance(ubuntu, dict) and ubuntu.get("schema_version") == 1 else None
    if ubuntu is not None:
        if not _update_check_fresh(ubuntu.get("checked_at"), 1800) or not _update_check_fresh(ubuntu.get("index_checked_at"), 172800):
            ubuntu["state"] = "stale"
        count = ubuntu.get("update_count")
        known = ubuntu.get("state") == "known" and not ubuntu.get("error") and type(count) is int and count >= 0
        ubuntu["update_count"] = count if known else None
    _set_runtime_read_attr(client, "ubuntu_update_inventory", ubuntu)
    _set_runtime_read_attr(client, "ubuntu_updates_available", ubuntu.get("update_count") if ubuntu is not None else None)


def _prepare_client_read(client: Client, presence: ClientPresence) -> Client:
    _apply_presence_for_read(client, presence)
    _apply_network_status_for_read(client)
    return client


def _apply_client_health_projection(client: Client, *, principal) -> None:
    _set_runtime_read_attr(
        client,
        "health_issues",
        [
            ClientHealthIssueRead(**issue)
            for issue in build_client_health_issues_for_principal(client, principal)
        ],
    )


_LEGACY_DISPLAY_PENDING_ACTIONS = {"start", "stop", "restart", "sleep", "wakeup", "reset_browser"}
_LEGACY_SYSTEM_PENDING_ACTIONS = {"shutdown", "os_update"}


def _apply_display_projection_for_read(
    session,
    client: Client,
    *,
    projection: Optional[Dict[str, Any]] = None,
) -> None:
    """Project canonical Display state onto legacy response field names only.

    Browser status/color/running/step and kiosk URL always come from canonical
    Display state. System status is projected separately and never multiplexed
    through Chrome/Display response fields.
    """
    if client.id is None:
        return
    projection = projection if projection is not None else display_read_projection(session, int(client.id))
    legacy_pending = _normalize_chrome_action_name(getattr(client, "pending_chrome_action", None)) or "none"

    _set_runtime_read_attr(client, "kiosk_url", projection["kiosk_url"])
    _set_runtime_read_attr(client, "browser_refresh_interval_sec", projection.get("browser_refresh_interval_sec", 900))
    _set_runtime_read_attr(client, "chrome_status", projection["chrome_status"])
    _set_runtime_read_attr(client, "browser_fullscreen", projection.get("browser_fullscreen", "unknown"))
    _set_runtime_read_attr(client, "chrome_color", projection["chrome_color"])
    _set_runtime_read_attr(client, "chrome_last_updated", projection["chrome_last_updated"])
    _set_runtime_read_attr(client, "chrome_running", projection["chrome_running"])
    _set_runtime_read_attr(client, "browser_requested", projection["browser_requested"])
    _set_runtime_read_attr(client, "chrome_step", projection["chrome_step"])
    _set_runtime_read_attr(client, "browser_countdown", projection.get("browser_countdown"))
    _set_runtime_read_attr(client, "display_power", projection.get("display_power"))
    _set_runtime_read_attr(client, "service_calendar_status", projection["service_calendar_status"])

    display_pending = str(projection["pending_chrome_action"] or "none")
    if display_pending != "none":
        _set_runtime_read_attr(client, "pending_chrome_action", display_pending)
        _set_runtime_read_attr(client, "pending_chrome_action_source", projection["pending_chrome_action_source"])
    elif legacy_pending in _LEGACY_DISPLAY_PENDING_ACTIONS:
        _set_runtime_read_attr(client, "pending_chrome_action", "none")
        _set_runtime_read_attr(client, "pending_chrome_action_source", None)


def _apply_system_projection_for_read(
    session,
    client: Client,
    presence: ClientPresence,
    *,
    projection_commands: Optional[Dict[str, Any]] = None,
) -> None:
    """Project canonical System commands onto legacy response field names only."""
    if client.id is None:
        return
    client_id = int(client.id)
    if projection_commands is None:
        power = power_projection(
            session,
            client_id,
            current_boot_id=presence.status.boot_id,
            status_online=presence.status.is_online,
        )
    else:
        power = power_projection_from_command(
            projection_commands.get("power"),
            current_boot_id=presence.status.boot_id,
            status_online=presence.status.is_online,
        )
    # A later local power transition is canonical observed evidence from the
    # Status domain, not a System command. Preserve that lifecycle metadata when
    # the latest historical System command is older; pending/state still come
    # exclusively from the System command projection.
    local_power_at = getattr(client, "last_power_event_at", None)
    command_power_at = power.get("last_power_event_at")
    preserve_local_power = bool(
        getattr(client, "last_power_event_source", None) == "local"
        and local_power_at is not None
        and (command_power_at is None or local_power_at > command_power_at)
    )
    local_metadata_fields = {
        "last_power_event",
        "last_power_event_at",
        "last_power_event_source",
        "last_reboot_started_at",
        "last_shutdown_started_at",
    }
    for key, value in power.items():
        # None is authoritative for legacy lifecycle metadata, but state=None
        # means "no current canonical power command" and must not erase the
        # ordinary non-System client state compatibility field.
        if key == "state" and value is None:
            continue
        if preserve_local_power and key in local_metadata_fields:
            continue
        _set_runtime_read_attr(client, key, value)
    os_update = (
        os_update_projection(session, client_id)
        if projection_commands is None
        else os_update_projection_from_command(projection_commands.get("os_update"))
    )
    for key, value in os_update.items():
        _set_runtime_read_attr(client, key, value)
    firmware_update = (
        firmware_update_projection(session, client_id)
        if projection_commands is None
        else firmware_update_projection_from_command(projection_commands.get("firmware_update"))
    )
    for key, value in firmware_update.items():
        _set_runtime_read_attr(client, key, value)
    local = (
        local_management_projection(session, client_id)
        if projection_commands is None
        else local_management_projection_from_command(projection_commands.get("local_management"))
    )
    local_field_map = {
        "action": "local_management_action",
        "request_id": "local_management_request_id",
        "desired_hostname": "local_management_desired_hostname",
        "status": "local_management_status",
        "message": "local_management_message",
        "requested_at": "local_management_requested_at",
        "started_at": "local_management_started_at",
        "finished_at": "local_management_finished_at",
        "error": "local_management_error",
    }
    for source_key, target_key in local_field_map.items():
        _set_runtime_read_attr(client, target_key, local.get(source_key))


def _approval_readiness_from_status_row(status_row) -> tuple[Optional[datetime], Optional[str]]:
    if status_row is None or str(getattr(status_row, "observed_state", "") or "") != "approval_ready":
        return None, None
    payload = getattr(status_row, "status_payload", None)
    if not isinstance(payload, dict) or payload.get("schema_version") != 1:
        return None, None
    required = (
        "kiosk_session_ready",
        "preactivation_gui_ready",
        "package_manager_healthy",
    )
    if any(payload.get(key) is not True for key in required):
        return None, None
    if payload.get("post_reboot_reboot_required") is not False:
        return None, None
    boot_id = str(payload.get("boot_id") or "").strip()
    preclaim_boot_id = str(payload.get("preclaim_boot_id") or "").strip()
    if not boot_id or not preclaim_boot_id or boot_id == preclaim_boot_id:
        return None, None
    return getattr(status_row, "reported_at", None), boot_id


def _apply_approval_readiness_projection(client: Client, status_row) -> None:
    ready_at, boot_id = _approval_readiness_from_status_row(status_row)
    _set_runtime_read_attr(client, "approval_ready_at", ready_at)
    _set_runtime_read_attr(client, "approval_ready_boot_id", boot_id)


def _prepare_single_client_read_from_loaded_presence(
    session,
    client: Client,
    presence: ClientPresence,
    status_rows: dict[tuple[int, str], Any],
) -> Client:
    """Attach the canonical single-client read projection with bounded queries.

    The caller has already loaded Client + shared-domain presence evidence.
    Display then needs its desired-state and active-command batches, while
    System needs one latest-command batch. No per-domain re-read is necessary.
    """
    if client.id is None:
        return client
    client_id = int(client.id)
    _apply_approval_readiness_projection(client, status_rows.get((client_id, "status")))
    display_projection = display_read_projections(
        session,
        [client_id],
        status_rows={client_id: status_rows.get((client_id, "display"))},
    )[client_id]
    system_commands = load_latest_system_projection_commands(session, [client_id]).get(client_id)

    _apply_display_projection_for_read(session, client, projection=display_projection)
    _prepare_client_read(client, presence)
    _apply_system_projection_for_read(
        session,
        client,
        presence,
        projection_commands=system_commands,
    )
    _set_runtime_read_attr(
        client, "calendar_daily_reboot",
        daily_reboot_projection(
            display_projection.get("calendar"),
            boot_id=presence.status.boot_id,
            boot_observed_at=getattr(client, "last_boot_at", None),
            online=presence.status.is_online,
        ),
    )
    return client


def _prepare_full_client_read(
    session,
    client: Client,
    presence: Optional[ClientPresence] = None,
) -> Client:
    """Attach all canonical read-time projections to one Client response.

    Full-client reads use the same bounded batch projection as list/hot reads.
    This removes the former one-by-one Display/System query fan-out while
    preserving the exact response authority.
    """
    if client.id is None:
        return client
    if presence is None:
        presences, status_rows = load_client_presences_with_status_rows(session, [client])
        presence = presences[int(client.id)]
    else:
        # A supplied presence does not include the underlying Display status
        # row needed by the canonical Display projection. Load the shared rows
        # once rather than falling back to the old per-domain query path.
        _presences, status_rows = load_client_presences_with_status_rows(session, [client])
    return _prepare_single_client_read_from_loaded_presence(session, client, presence, status_rows)


def _prepare_clients_read(session, clients: List[Client]) -> List[Client]:
    client_ids = [int(client.id) for client in clients if client.id is not None]
    if not client_ids:
        return clients

    presences, status_rows = load_client_presences_with_status_rows(session, clients)
    display_projections = display_read_projections(
        session,
        client_ids,
        status_rows={
            client_id: status_rows.get((client_id, "display"))
            for client_id in client_ids
        },
    )
    system_commands = load_latest_system_projection_commands(session, client_ids)

    for client in clients:
        if client.id is None:
            continue
        client_id = int(client.id)
        presence = presences[client_id]
        _apply_approval_readiness_projection(client, status_rows.get((client_id, "status")))
        _apply_display_projection_for_read(
            session,
            client,
            projection=display_projections[client_id],
        )
        _prepare_client_read(client, presence)
        _apply_system_projection_for_read(
            session,
            client,
            presence,
            projection_commands=system_commands.get(client_id),
        )
        _set_runtime_read_attr(
            client, "calendar_daily_reboot",
            daily_reboot_projection(
                display_projections[client_id].get("calendar"),
                boot_id=presence.status.boot_id,
                boot_observed_at=getattr(client, "last_boot_at", None),
                online=presence.status.is_online,
            ),
        )
    return clients


def _require_client_online(
    session,
    client: Client,
    *,
    presence: Optional[ClientPresence] = None,
) -> ClientPresence:
    """Require fresh canonical Status-domain liveness for live-only actions."""
    evidence = presence or load_client_presence(session, client)
    if not evidence.is_online:
        raise HTTPException(
            status_code=409,
            detail=(
                "Klienten er ikke online via canonical Status-domain "
                f"({evidence.status.reason}). Handlingen er ikke sendt."
            ),
        )
    return evidence


def _require_system_ready(session, client: Client, *, presence: Optional[ClientPresence] = None) -> ClientPresence:
    """Require both global liveness and the canonical System command consumer."""
    evidence = _require_client_online(session, client, presence=presence)
    if not evidence.system.is_online:
        raise HTTPException(
            status_code=409,
            detail=f"System-agenten er ikke online ({evidence.system.reason}). Handlingen er ikke sendt.",
        )
    if not system_status_has_broker(evidence.system):
        raise HTTPException(
            status_code=409,
            detail="System-agenten er online, men den privilegerede System-broker er ikke klar.",
        )
    return evidence


@router.get("/clients/me", response_model=List[ClientRead])
def get_clients_for_my_organization(session=Depends(get_session), user=Depends(get_current_user)):
    if not user.organization_id:
        return []
    clients = session.exec(
        select(Client).where(Client.status == "approved", Client.organization_id == user.organization_id, Client.deleted_at == None)
    ).all()
    _prepare_clients_read(session, clients)
    for client in clients:
        _apply_client_health_projection(client, principal=user)
    clients.sort(key=lambda c: (c.sort_order is None, c.sort_order if c.sort_order is not None else 9999, c.id))
    return clients


@router.get("/clients/", response_model=List[ClientRead])
def get_clients(session=Depends(get_session), user=Depends(get_current_user)):
    query = select(Client).where(Client.deleted_at == None)

    if getattr(user, "is_superadmin", False):
        pass
    elif getattr(user, "role", None) == VIEWER_ROLE:
        # Se adgang kan navigere rundt og se alle klienter som demo/læseadgang.
        pass
    elif getattr(user, "is_admin", False):
        query = query.where(Client.organization_id == user.organization_id)
    else:
        query = query.where(
            Client.status == "approved",
            Client.organization_id == user.organization_id,
        )

    clients = session.exec(query).all()
    _prepare_clients_read(session, clients)
    for client in clients:
        _apply_client_health_projection(client, principal=user)
    clients.sort(key=lambda c: (c.sort_order is None, c.sort_order if c.sort_order is not None else 9999, c.id))
    return clients


@router.get("/clients/control-room-summary", response_model=List[ClientControlRoomListRead])
def get_control_room_clients(session=Depends(get_session), user=Depends(get_current_user)):
    """Return only the fields the Control Room list renders.

    Authorization and canonical runtime projections deliberately reuse the
    existing list functions, so this transport optimization cannot invent a
    second liveness/display/system truth. The narrower response model strips
    the large detail-only payload before it leaves the backend.
    """
    if getattr(user, "role", None) == "bruger":
        return get_clients_for_my_organization(session=session, user=user)
    return get_clients(session=session, user=user)


class ClientControlRoomOrderUpdate(BaseModel):
    # Preconditions prevent silent overwrites when another administrator has
    # changed the fleet ordering since the list was loaded.
    expected_ids: list[int] = PydanticField(min_length=1, max_length=10000)
    ordered_ids: list[int] = PydanticField(min_length=1, max_length=10000)


def _persist_control_room_order(session, *, expected_ids: list[int], ordered_ids: list[int]) -> set[int]:
    """Validate and update the complete approved fleet under one DB transaction.

    PostgreSQL row locks serialize concurrent reorder operations. The caller
    commits once after the audit row has been added; on any error nothing is
    committed. Never touch pending, removed or other-organization clients.
    """
    if (
        len(expected_ids) != len(ordered_ids)
        or len(set(expected_ids)) != len(expected_ids)
        or len(set(ordered_ids)) != len(ordered_ids)
        or any(type(value) is not int or value <= 0 for value in expected_ids + ordered_ids)
        or set(expected_ids) != set(ordered_ids)
    ):
        raise HTTPException(status_code=422, detail="Ugyldig eller ufuldstændig klientsortering")

    clients = session.exec(
        select(Client)
        .where(Client.deleted_at.is_(None), Client.status == "approved")
        .order_by(Client.id)
        .with_for_update()
    ).all()
    current_ids = [
        client.id for client in sorted(
            clients,
            key=lambda c: (c.sort_order is None, c.sort_order if c.sort_order is not None else 9999, c.id),
        )
    ]
    if current_ids != expected_ids:
        raise HTTPException(status_code=409, detail="Klientrækkefølgen er ændret. Genindlæs og prøv igen")

    by_id = {client.id: client for client in clients}
    for position, client_id in enumerate(ordered_ids, start=1):
        by_id[client_id].sort_order = position
        session.add(by_id[client_id])
    return {client.organization_id for client in clients if client.organization_id is not None}


@router.post("/clients/control-room-order")
def update_control_room_order(
    body: ClientControlRoomOrderUpdate,
    request: Request,
    session=Depends(get_session),
    user=Depends(get_current_superadmin_user),
):
    """One write, one audit record and one realtime invalidation for a full reorder."""
    if principal_is_client(user) or not getattr(user, "is_superadmin", False):
        raise HTTPException(status_code=403, detail="Kun superadministrator må ændre klientsortering")
    affected_organizations = _persist_control_room_order(
        session, expected_ids=body.expected_ids, ordered_ids=body.ordered_ids,
    )
    add_audit_log(
        session,
        action="control_room_clients_reordered",
        request=request,
        actor=user,
        entity_type="client",
        details={"client_count": len(body.ordered_ids), "ordered_ids": body.ordered_ids},
    )
    session.commit()
    notify_ui_fleet_order_changed(affected_organizations)
    return {"ok": True, "ordered_ids": body.ordered_ids}


@router.post("/clients/control-room-realtime/capability")
def create_control_room_realtime_capability(
    client_id: int | None = Query(default=None, ge=1),
    session=Depends(get_session),
    user=Depends(get_current_user),
):
    if client_id is not None:
        client = session.get(Client, client_id)
        if client is None:
            raise HTTPException(status_code=404, detail="Client not found")
        # Reuse the same authorization as the canonical client details route.
        _require_client_read_access(user, client)
    return issue_ui_realtime_capability(user, client_id=client_id)


@router.post("/clients/release-administration-realtime/capability")
def create_release_admin_realtime_capability(user=Depends(get_current_superadmin_user)):
    return issue_ui_realtime_capability(user, release_admin=True)


@router.get("/clients/control-room-realtime/wait")
async def wait_control_room_realtime(
    after: int = Query(default=0, ge=0),
    timeout_seconds: int = Query(default=25, ge=1, le=30),
    authorization: str | None = Header(default=None),
):
    value = str(authorization or "")
    token = value[7:].strip() if value.lower().startswith("bearer ") else None
    claims = verify_ui_realtime_capability(token)
    generation = await wait_for_ui_change_async(
        claims=claims, after=after, timeout=capability_wait_timeout(claims, timeout_seconds)
    )
    # A capability expiring while suspended cannot release a wake response.
    capability_wait_timeout(claims, 0)
    return {"generation": generation, "changed": generation > after}


@router.get("/clients/deleted", response_model=List[ClientRead])
def get_deleted_clients(session=Depends(get_session), user=Depends(get_current_user)):
    if not getattr(user, "is_superadmin", False) and getattr(user, "role", None) != VIEWER_ROLE:
        raise HTTPException(status_code=403, detail="Papirkurv kræver superadministrator eller Se adgang")
    query = select(Client).where(Client.deleted_at != None)
    clients = session.exec(query).all()
    _prepare_clients_read(session, clients)
    clients.sort(key=lambda c: (c.deleted_at is None, c.deleted_at or datetime.min), reverse=True)
    return clients


@router.get("/clients/deleted/", response_model=List[ClientRead])
def get_deleted_clients_slash(session=Depends(get_session), user=Depends(get_current_user)):
    return get_deleted_clients(session=session, user=user)


@router.get("/clients/{id}/", response_model=ClientRead)
def get_client(id: int, include_deleted: bool = False, session=Depends(get_session), user=Depends(get_current_user_or_client)):
    client, presence, status_rows = load_client_with_presence_rows(session, id)
    if not client or presence is None:
        raise HTTPException(status_code=404, detail="Client not found")
    _require_client_read_access(user, client, include_deleted=include_deleted)
    return _prepare_single_client_read_from_loaded_presence(session, client, presence, status_rows)


@router.get("/clients/{id}/local-management", response_model=LocalManagementRead)
def get_client_local_management(
    id: int,
    session=Depends(get_session),
    user=Depends(get_current_user_or_client),
):
    client = session.get(Client, id)
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")
    _require_client_read_access(user, client)
    if principal_is_client(user):
        require_client_self_or_user(user, id)
    return local_management_projection(session, id)


@router.post("/clients/{id}/local-management/cfadmin-password", response_model=LocalManagementRead)
def request_cfadmin_password_change(
    id: int,
    data: LocalCfadminPasswordRequest,
    session=Depends(get_session),
    user=Depends(get_current_admin_user),
):
    client = session.get(Client, id)
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")
    if not getattr(user, "is_superadmin", False):
        raise HTTPException(status_code=403, detail="Kun superadmin kan ændre cfadmin-adgangskode")
    _require_admin_client_access(user, client)
    _require_no_active_clientflow_deployment(session, id)
    _require_system_ready(session, client)
    password = _validate_local_password(data.password)

    lock_system_client(session, id)
    _require_no_active_clientflow_deployment(session, id)
    active = active_system_command(session, id, for_update=True)
    if active is not None:
        raise HTTPException(status_code=409, detail=f"System-handling '{active.command_type}' er allerede i gang")

    command_id = str(uuid.uuid4())
    payload, key_id = build_encrypted_password_payload(
        session,
        client_id=id,
        command_id=command_id,
        new_password=password,
        target_user="cfadmin",
    )
    command = queue_system_command(
        session,
        client_id=id,
        command_type="change_password",
        payload=payload,
        payload_encryption_key_id=key_id,
        requested_by_user_id=getattr(user, "id", None),
        ttl_seconds=600,
        idempotency_prefix="control-room-cfadmin-password",
        command_id=command_id,
    )
    logger.info("system_command_queued client_id=%s command_id=%s action=change_password", id, command.id)
    session.commit()
    return local_management_projection(session, id)


@router.post("/clients/{id}/local-management/hostname", response_model=LocalManagementHostnameRead)
def request_local_hostname_change(
    id: int,
    data: LocalHostnameRequest,
    session=Depends(get_session),
    user=Depends(get_current_superadmin_user),
):
    client = session.get(Client, id)
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")
    _require_no_active_clientflow_deployment(session, id)
    presence = _require_system_ready(session, client)
    display_name = _normalize_local_client_display_name(data.name)
    hostname = _derive_linux_hostname_from_client_name(display_name)

    lock_system_client(session, id)
    _require_no_active_clientflow_deployment(session, id)
    active = active_system_command(session, id, for_update=True)
    if active is not None:
        raise HTTPException(status_code=409, detail=f"System-handling '{active.command_type}' er allerede i gang")

    command = queue_system_command(
        session,
        client_id=id,
        command_type="change_hostname",
        payload={
            "hostname": hostname,
            "client_name": display_name,
            "requested_boot_id": presence.status.boot_id,
            "source": "control_room",
        },
        requested_by_user_id=getattr(user, "id", None),
        ttl_seconds=600,
        idempotency_prefix="control-room-hostname",
    )
    logger.info("system_command_queued client_id=%s command_id=%s action=change_hostname", id, command.id)
    session.commit()
    return local_management_projection(session, id) | {"name": client.name}


@router.put("/clients/{id}/local-management/status")
def update_client_local_management_status(
    id: int,
    data: LocalManagementStatusRequest,
    session=Depends(get_session),
    user=Depends(get_current_user_or_client),
):
    raise HTTPException(
        status_code=410,
        detail="Legacy local-management status er fjernet; canonical System-command completion er authority.",
    )


@router.get("/clients/{id}/presence", response_model=ClientPresenceRead)
def get_client_presence(
    id: int,
    response: Response,
    session=Depends(get_session),
    user=Depends(get_current_user_or_client),
):
    client, presence, _status_rows = load_client_with_presence_rows(session, id)
    if not client or presence is None:
        raise HTTPException(status_code=404, detail="Client not found")
    _require_client_read_access(user, client)
    response.headers["Cache-Control"] = "no-store, max-age=0"
    return presence.public_dict()


@router.get("/clients/{id}/livestream-diagnostics")
def get_livestream_diagnostics(
    id: int, response: Response, session=Depends(get_session), user=Depends(get_current_user),
):
    """On-demand read for Diagnostics only; no viewer lease or lifecycle mutation."""
    client = session.get(Client, id)
    if client is None:
        raise HTTPException(404, "Client not found")
    _require_client_read_access(user, client)
    if not (getattr(user, "is_superadmin", False) or getattr(user, "role", None) == VIEWER_ROLE):
        raise HTTPException(403, "Du har ikke adgang til diagnostik")
    response.headers["Cache-Control"] = "no-store, max-age=0"
    return _project_livestream_diagnostics(session, client)


def _project_livestream_diagnostics(session, client):
    """Same read-only diagnostic projection; caller owns exact authorization."""
    id = client.id
    generation = session.exec(
        select(LivestreamV2Generation).where(LivestreamV2Generation.client_id == id)
        .order_by(LivestreamV2Generation.created_at.desc(), LivestreamV2Generation.id.desc()).limit(1)
    ).first()
    agent = session.exec(
        select(LivestreamV2AgentStatus).where(LivestreamV2AgentStatus.client_id == id)
    ).first()
    now = utcnow()
    agent_fresh = bool(agent is not None and agent.observed_state == "online"
                       and _update_check_fresh(agent.updated_at, 120))
    payload = agent.status_payload if agent_fresh and isinstance(agent.status_payload, dict) else {}
    producer = payload.get("producer")
    producer = producer if isinstance(producer, dict) else {}
    current = generation is not None and generation.state in {"starting", "running", "stopping"}
    matches = bool(current and producer.get("generation_id") == generation.id)
    producer_state = producer.get("state") if matches else None
    if producer_state not in {"starting", "running", "retrying", "failed", "stopped"}:
        producer_state = None
    if producer_state == "running" and (type(producer.get("pid")) is not int or producer["pid"] <= 0):
        producer_state = None
    # A generation upload is not necessarily a video segment (it may be a manifest).
    # Report the two timestamps separately; no raw agent payload or command output.
    return {
        "client_id": id,
        "observed_at": now.isoformat() + "Z",
        "generation_state": generation.state if generation else None,
        "generation_current": current,
        "desired_state": getattr(client, "livestream_desired_state", None),
        "producer_state": producer_state,
        "agent_reported_at": agent.updated_at if agent else None,
        "agent_fresh": agent_fresh,
        "last_upload_at": generation.last_upload_at if generation else None,
        "last_manifest_at": generation.last_manifest_at if generation else None,
        "last_sequence": generation.last_sequence if generation else None,
        "error_code": generation.error_code if generation else None,
        "media_recent": bool(current and generation.state == "running"
                             and _update_check_fresh(generation.last_upload_at, 45)
                             and _update_check_fresh(generation.last_manifest_at, 45)),
    }


@router.get("/clients/{id}/chrome-status")
def get_chrome_status(id: int, session=Depends(get_session), user=Depends(get_current_user_or_client)):
    client, presence, status_rows = load_client_with_presence_rows(session, id)
    if not client or presence is None:
        raise HTTPException(status_code=404, detail="Client not found")
    _require_client_read_access(user, client)
    return _project_control_room_hot_read(session, client, presence, status_rows)


def _project_control_room_hot_read(session, client, presence, status_rows):
    """Existing read projection only; callers own authorization and row scope.

    Also consumed by the internal read-only release qualification observer.
    This is not a route, principal factory, or credential admission path.
    """
    client_id = int(client.id)
    display_projection = display_read_projections(
        session,
        [client_id],
        status_rows={client_id: status_rows.get((client_id, "display"))},
    )[client_id]
    system_commands = load_latest_system_projection_commands(session, [client_id]).get(client_id)

    # Same canonical Status/System inventory as the full detail read.
    # All rows are already loaded by the joined presence query above.
    _apply_presence_for_read(client, presence)
    _apply_display_projection_for_read(
        session,
        client,
        projection=display_projection,
    )
    _apply_system_projection_for_read(
        session,
        client,
        presence,
        projection_commands=system_commands,
    )

    step_obj = None
    chrome_step_value = client.chrome_step
    chrome_status_value = client.chrome_status or "unknown"
    chrome_color_value = client.chrome_color
    state_value = client.state

    if chrome_step_value:
        step_obj = {
            "step": chrome_step_value,
            "timestamp": (
                _as_naive_utc(client.chrome_last_updated).isoformat() + "Z"
                if client.chrome_last_updated else None
            ),
        }

    pending_action = _chrome_action_value(client.pending_chrome_action) or "none"

    return {
        "client_id": client.id,
        # Stable detail/configuration fields ride on the existing hot read. The
        # Client row is already loaded for authorization, so exposing these
        # values adds no database query and lets the UI retire parallel full-
        # Client polling on Configuration/Diagnostics tabs.
        "name": client.name,
        "locality": client.locality,
        "status": client.status,
        "organization_id": client.organization_id,
        "machine_id": client.machine_id,
        "kiosk_url": client.kiosk_url,
        "browser_refresh_interval_sec": client.browser_refresh_interval_sec,
        # Canonical shared-domain presence is already evaluated for this hot
        # projection. Transport the exact same authority in the fast poll so
        # the browser does not need a second presence request every 5 seconds.
        "presence": presence.public_dict(),
        "chrome_status": chrome_status_value,
        "browser_fullscreen": display_projection.get("browser_fullscreen", "unknown"),
        "browser_countdown": display_projection.get("browser_countdown"),
        "chrome_last_updated": client.chrome_last_updated,
        "chrome_color": chrome_color_value,
        "chrome_step": chrome_step_value,
        "chrome_running": getattr(client, "chrome_running", None),
        "browser_requested": getattr(client, "browser_requested", None),
        "display_power": getattr(client, "display_power", None),
        **_derive_network_status(client),
        "step": step_obj,
        "uptime": client.uptime,

        # Gør frontend i stand til at slippe låse/banner uden at vente på fuldt
        # /clients/{id}/ refresh.
        "state": state_value,
        "pending_chrome_action": pending_action,
        "pending_chrome_action_source": None if pending_action in (None, "none") else getattr(client, "pending_chrome_action_source", None),
        "pending_reboot": client.pending_reboot,
        "pending_shutdown": client.pending_shutdown,
        "pending_os_update": getattr(client, "pending_os_update", False),
        "update_maintenance": getattr(client, "update_maintenance", None),
        "ubuntu_update_command_id": getattr(client, "ubuntu_update_command_id", None),
        "client_version": client.client_version,
        "client_version_patch": getattr(client, "client_version_patch", None),
        "client_version_updated_at": getattr(client, "client_version_updated_at", None),
        "ubuntu_update_status": getattr(client, "ubuntu_update_status", None),
        "ubuntu_update_step": getattr(client, "ubuntu_update_step", None),
        "ubuntu_update_message": getattr(client, "ubuntu_update_message", None),
        "ubuntu_update_error": getattr(client, "ubuntu_update_error", None),
        "ubuntu_update_started_at": getattr(client, "ubuntu_update_started_at", None),
        "ubuntu_update_updated_at": getattr(client, "ubuntu_update_updated_at", None),
        "ubuntu_update_finished_at": getattr(client, "ubuntu_update_finished_at", None),
        "ubuntu_update_progress": getattr(client, "ubuntu_update_progress", None),
        "ubuntu_update_package_count": getattr(client, "ubuntu_update_package_count", None),
        "ubuntu_update_reboot_required": getattr(client, "ubuntu_update_reboot_required", None),
        # The existing System status/command projection already owns these.
        "firmware": getattr(client, "firmware", None),
        "pending_firmware_update": getattr(client, "pending_firmware_update", False),
        "firmware_update_status": getattr(client, "firmware_update_status", None),
        "firmware_update_message": getattr(client, "firmware_update_message", None),
        "firmware_update_error": getattr(client, "firmware_update_error", None),
        "firmware_update_started_at": getattr(client, "firmware_update_started_at", None),
        "firmware_update_updated_at": getattr(client, "firmware_update_updated_at", None),
        "firmware_update_finished_at": getattr(client, "firmware_update_finished_at", None),
        "firmware_update_reboot_required": getattr(client, "firmware_update_reboot_required", None),
        # Local-management is already projected from the same latest System
        # command batch above. Expose it on the hot read without another DB
        # query so the UI does not need a second 2-second polling endpoint.
        "local_management_action": getattr(client, "local_management_action", None),
        "local_management_request_id": getattr(client, "local_management_request_id", None),
        "local_management_desired_hostname": getattr(client, "local_management_desired_hostname", None),
        "local_management_status": getattr(client, "local_management_status", None),
        "local_management_message": getattr(client, "local_management_message", None),
        "local_management_requested_at": getattr(client, "local_management_requested_at", None),
        "local_management_started_at": getattr(client, "local_management_started_at", None),
        "local_management_finished_at": getattr(client, "local_management_finished_at", None),
        "local_management_error": getattr(client, "local_management_error", None),
        "ubuntu_version": getattr(client, "ubuntu_version", None),
        "chrome_package": getattr(client, "chrome_package", None),
        "service_clientflow_status": getattr(client, "service_clientflow_status", None),
        "service_calendar_status": getattr(client, "service_calendar_status", None),
        "service_browser_guard_status": getattr(client, "service_browser_guard_status", None),
        "service_remote_terminal_status": getattr(client, "service_remote_terminal_status", None),
        "service_admin_terminal_status": getattr(client, "service_admin_terminal_status", None),
        "service_remote_desktop_status": getattr(client, "service_remote_desktop_status", None),
        "service_livestream_status": getattr(client, "service_livestream_status", None),
        "service_selfupdate_status": getattr(client, "service_selfupdate_status", None),
        "service_ubuntu_update_status": getattr(client, "service_ubuntu_update_status", None),
        "ubuntu_updates_available": getattr(client, "ubuntu_updates_available", None),
        "ubuntu_update_inventory": getattr(client, "ubuntu_update_inventory", None),
        "last_boot_at": getattr(client, "last_boot_at", None),
        "last_boot_id": getattr(client, "last_boot_id", None),
        "last_power_event": getattr(client, "last_power_event", None),
        "last_power_event_at": getattr(client, "last_power_event_at", None),
        "last_power_event_source": getattr(client, "last_power_event_source", None),
        "last_reboot_started_at": getattr(client, "last_reboot_started_at", None),
        "last_shutdown_started_at": getattr(client, "last_shutdown_started_at", None),
        "diagnostics_updated_at": client.diagnostics_updated_at,
        "system_timezone": client.system_timezone,
        "ntp_enabled": client.ntp_enabled,
        "ntp_synchronized": client.ntp_synchronized,
        "client_time_utc": client.client_time_utc,
        "clock_drift_seconds": client.clock_drift_seconds,
        "time_sync_status": client.time_sync_status,
        "time_sync_message": client.time_sync_message,
        "active_network_type": client.active_network_type,
        "active_network_interface": client.active_network_interface,
        "active_network_ip": client.active_network_ip,
        "active_network_mac": client.active_network_mac,
        "wifi_ip_address": client.wifi_ip_address,
        "wifi_mac_address": client.wifi_mac_address,
        "lan_ip_address": client.lan_ip_address,
        "lan_mac_address": client.lan_mac_address,
        "display_resolution_preset": client.display_resolution_preset or "auto",
        "display_resolution_mode": client.display_resolution_mode or "auto",
        "display_resolution_width": client.display_resolution_width,
        "display_resolution_height": client.display_resolution_height,
        "display_resolution_refresh_rate": client.display_resolution_refresh_rate,
        "display_resolution_rotation": client.display_resolution_rotation or "normal",
        "display_resolution_action": client.display_resolution_action,
        "display_resolution_updated_at": client.display_resolution_updated_at,
        "display_resolution_current_output": client.display_resolution_current_output,
        "display_resolution_current_width": client.display_resolution_current_width,
        "display_resolution_current_height": client.display_resolution_current_height,
        "display_resolution_current_refresh_rate": client.display_resolution_current_refresh_rate,
        "display_resolution_status": client.display_resolution_status or "unknown",
        "display_resolution_error": client.display_resolution_error,
        "display_resolution_last_applied_at": client.display_resolution_last_applied_at,
        "display_detected_outputs": client.display_detected_outputs or [],
        "display_detected_updated_at": client.display_detected_updated_at,
        # v7.1.34: ClientDetailsPage poller /chrome-status hvert sekund.
        # Send livestream runtime med her, så Start kiosk ikke bliver låst af
        # stale client.livestream_status fra initial /clients/{id}/-snapshot.
        "livestream_status": getattr(client, "livestream_status", None),
        "livestream_process_status": getattr(client, "livestream_process_status", None),
        "livestream_desired_state": getattr(client, "livestream_desired_state", None),
        "livestream_stop_reason": getattr(client, "livestream_stop_reason", None),
        "livestream_last_segment": getattr(client, "livestream_last_segment", None),
        "livestream_last_error": getattr(client, "livestream_last_error", None),
        "desktop_lockdown_enabled": getattr(client, "desktop_lockdown_enabled", False),
        "desktop_lockdown_status": getattr(client, "desktop_lockdown_status", None) or "unknown",
        "desktop_lockdown_message": getattr(client, "desktop_lockdown_message", None),
        "desktop_lockdown_updated_at": getattr(client, "desktop_lockdown_updated_at", None),
        "desktop_lockdown_last_applied_at": getattr(client, "desktop_lockdown_last_applied_at", None),
    }

@router.put("/clients/{id}/chrome-status")
def update_chrome_status(
    id: int,
    data: dict = Body(...),
    session=Depends(get_session),
    user=Depends(get_current_user_or_client),
):
    client = session.get(Client, id)
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")
    _require_client_status_write_access(user, client)

    legacy_status_fields = {"chrome_status", "chrome_color", "chrome_step", "chrome_last_updated", "chrome_step_timestamp"} & set(data)
    if legacy_status_fields:
        raise HTTPException(
            status_code=410,
            detail=(
                "Legacy browser/System-status-write er fjernet. Display og System observed/completion state "
                "rapporteres via deres canonical domain-kontrakter."
            ),
        )

    # Version metadata remains a compatibility report path; it is not command or
    # liveness authority. Canonical liveness remains Status-domain only.
    if data.get("client_version") is not None:
        client.client_version = str(data.get("client_version") or "").strip() or client.client_version
    if data.get("ubuntu_version") is not None:
        client.ubuntu_version = str(data.get("ubuntu_version") or "").strip() or client.ubuntu_version

    session.add(client)
    session.commit()
    session.refresh(client)
    return {"ok": True}


@router.put("/clients/{id}/state")
def update_client_state(id: int, data: dict = Body(...), session=Depends(get_session), user=Depends(get_current_user_or_client)):
    client = session.get(Client, id)
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")
    _require_client_status_write_access(user, client)
    state = data.get("state")
    if not state:
        raise HTTPException(status_code=400, detail="Missing state")
    state = normalize_client_state(state)
    if state not in VALID_CLIENT_STATES:
        raise HTTPException(status_code=400, detail=f"Ugyldig state '{state}'. Tilladte: {sorted(VALID_CLIENT_STATES)}")
    if state in SYSTEM_OWNED_STATES:
        raise HTTPException(
            status_code=410,
            detail="Legacy System state-write er fjernet; canonical System command/status er authority.",
        )
    client.state = state
    session.add(client)
    session.commit()
    session.refresh(client)
    return {"ok": True, "state": client.state}


@router.get("/clients/{id}/state")
def get_client_state(id: int, session=Depends(get_session), user=Depends(get_current_user_or_client)):
    client = session.get(Client, id)
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")
    _require_client_read_access(user, client)
    presence = load_client_presence(session, client)
    _apply_status_runtime_snapshot(client, presence)
    _apply_system_projection_for_read(session, client, presence)
    return {"state": client.state}


def _normalize_livestream_source(source) -> Optional[str]:
    if source is None:
        return None
    if not isinstance(source, str):
        raise HTTPException(status_code=400, detail="Ugyldig source-værdi")
    normalized = source.strip().lower()
    if normalized not in VALID_PENDING_CHROME_ACTION_SOURCES:
        raise HTTPException(
            status_code=400,
            detail=f"Ugyldig source '{source}'. Tilladte: {sorted(VALID_PENDING_CHROME_ACTION_SOURCES)}",
        )
    return normalized


@router.post("/clients/{id}/system-command")
def set_system_command(
    id: int,
    data: dict = Body(...),
    session=Depends(get_session),
    user=Depends(get_current_user_or_client),
):
    client = session.get(Client, id)
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")
    action = str(data.get("action") or "").strip().lower()
    if action not in {"reboot", "shutdown"}:
        raise HTTPException(status_code=400, detail="Ugyldig System-handling")
    _require_system_action_access(user, client, action)
    _require_no_active_clientflow_deployment(session, id)
    presence = _require_system_ready(session, client)
    if action in {"reboot", "shutdown"} and not presence.status.boot_id:
        raise HTTPException(
            status_code=409,
            detail="Strømhandlingen kræver et aktuelt canonical Status boot-id, så completion kan verificeres.",
        )

    lock_system_client(session, id)
    _require_no_active_clientflow_deployment(session, id)
    active = active_system_command(session, id, for_update=True)
    if active is not None:
        if active.command_type == action:
            return {"ok": True, "already_requested": True, "command_id": active.id, "action": action}
        raise HTTPException(status_code=409, detail=f"System-handling '{active.command_type}' er allerede i gang")

    command = queue_system_command(
        session,
        client_id=id,
        command_type=action,
        payload={
            "requested_boot_id": presence.status.boot_id,
            "source": "control_room",
        },
        requested_by_user_id=getattr(user, "id", None),
        ttl_seconds=300,
        idempotency_prefix=f"control-room-{action}",
    )
    logger.info("system_command_queued client_id=%s command_id=%s action=%s", id, command.id, action)
    session.commit()
    return {"ok": True, "command_id": command.id, "action": action}


@router.post("/clients/{id}/chrome-command")
def set_chrome_command(
    id: int,
    data: dict = Body(...),
    session=Depends(get_session),
    user=Depends(get_current_user_or_client),
):
    client = session.get(Client, id)
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")

    action = _normalize_chrome_action_name(data.get("action"))
    source = data.get("source")
    if action == "clientflow_update":
        raise HTTPException(
            status_code=410,
            detail="Legacy clientflow_update er fjernet. Brug canonical ClientFlow deployment-endpointet.",
        )
    _require_client_operator_access(user, client, action)
    if action not in USER_CHROME_COMMANDS:
        raise HTTPException(
            status_code=400,
            detail="Browser/display-handlingen er ikke en canonical Display-kommando",
        )

    _require_no_active_clientflow_deployment(session, id)
    _require_client_online(session, client)
    lock_display_client(session, id)

    status = latest_display_status(session, id)
    if status is None or not display_agent_supports_commands(status.agent_version):
        raise HTTPException(
            status_code=409,
            detail="Display-agenten understøtter endnu ikke canonical Display-kommandoer (kræver ClientFlow 1.3.5+)",
        )

    desired = get_display_desired_configuration(session, id)
    if action in {"start", "reset_browser", "restart_browser"} and (desired is None or not desired.kiosk_url):
        raise HTTPException(status_code=409, detail="Kiosk URL mangler i canonical Display-konfiguration")

    normalized_source = None
    if source is not None:
        if not isinstance(source, str):
            raise HTTPException(status_code=400, detail="Ugyldig source-værdi")
        src_lower = source.strip().lower()
        if src_lower not in VALID_PENDING_CHROME_ACTION_SOURCES:
            raise HTTPException(
                status_code=400,
                detail=f"Ugyldig source '{source}'. Tilladte: {sorted(VALID_PENDING_CHROME_ACTION_SOURCES)}",
            )
        normalized_source = src_lower

    active = active_display_control_command(session, id)
    active_action = display_command_legacy_action(active)
    if active is not None:
        if active_action == action:
            return {
                "ok": True,
                "already_requested": True,
                "pending_chrome_action": active_action,
                "pending_chrome_action_source": "display_command",
            }
        raise HTTPException(
            status_code=409,
            detail=f"Display-handling '{active_action}' er allerede i gang",
        )

    if action == "restart_browser":
        # UI disabled state is advisory. Enforce the same safety boundary for
        # direct API calls and stale client-detail pages, after client lock.
        if (client.status != "approved" or client.deleted_at is not None
                or _client_state_value(client) in SYSTEM_OWNED_STATES
                or _client_state_value(client).startswith("sleep")
                or client.pending_os_update):
            raise HTTPException(status_code=409, detail="Klientens tilstand tillader ikke browsergenstart")
        if active_system_command(session, id) is not None:
            raise HTTPException(status_code=409, detail="En System-handling er allerede i gang")
        browser_runtime = (status.status_payload or {}).get("runtime") if isinstance(status.status_payload, dict) else None
        if (not isinstance(browser_runtime, dict)
                or browser_runtime.get("state") != "running"
                or type(browser_runtime.get("browser_pid")) is not int
                or browser_runtime["browser_pid"] <= 0):
            raise HTTPException(status_code=409, detail="Kiosk browser kører ikke – brug Start")
        # Do not act on an old Display report even if the separate Status
        # heartbeat happens to be fresh. The agent must confirm live browser.
        reported = getattr(status, "reported_at", None)
        if isinstance(reported, datetime):
            age = (datetime.now(timezone.utc) - (
                reported.replace(tzinfo=timezone.utc) if reported.tzinfo is None else reported
            )).total_seconds()
            if age < -15 or age > 90:
                raise HTTPException(status_code=409, detail="Display-status er for gammel til browsergenstart")

    command_type: str
    payload: dict[str, Any]
    if action == "start":
        command_type, payload = "start_browser", {}
    elif action == "stop":
        command_type, payload = "stop_browser", {}
    elif action == "reset_browser":
        command_type, payload = "reset_browser", {}
    elif action == "restart_browser":
        # The deployed 1246 agent already supports stop_browser/start_browser.
        # Only the authenticated completion of THIS stop may queue the second
        # step. No reset_browser call: cookies and profile must be preserved.
        command_type, payload = "stop_browser", {
            "restart_browser_after_stop": True,
            "desired_revision": desired.revision,
        }
    elif action == "sleep":
        command_type, payload = "set_display_power", {"state": "off"}
    else:
        command_type, payload = "set_display_power", {"state": "on"}

    command = queue_display_command(
        session,
        client_id=id,
        command_type=command_type,
        payload=payload,
        requested_by_user_id=getattr(user, "id", None),
        ttl_seconds=300,
        idempotency_prefix=f"control-room-{action}",
    )
    principal_type, principal_id, principal_role = _principal_log_context(user)
    logger.info(
        "display_command_queued client_id=%s command_id=%s action=%s source=%s principal_type=%s principal_id=%s role=%s",
        id,
        command.id,
        action,
        normalized_source,
        principal_type,
        principal_id,
        principal_role,
    )
    session.commit()
    return {
        "ok": True,
        "pending_chrome_action": action,
        "pending_chrome_action_source": normalized_source or "display_command",
        "command_id": command.id,
    }


@router.get("/clients/{id}/chrome-command")
def get_chrome_command(id: int, session=Depends(get_session), user=Depends(get_current_user_or_client)):
    client = session.get(Client, id)
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")
    _require_client_read_access(user, client)

    active = active_display_control_command(session, id)
    if active is not None:
        return {"action": display_command_legacy_action(active), "source": "display_command"}

    # Preserve non-Display legacy actions until their owning domains are audited.
    action = _normalize_chrome_action_name(getattr(client, "pending_chrome_action", None)) or "none"
    if action == "clientflow_update":
        client.pending_chrome_action = ChromeAction.NONE
        client.pending_chrome_action_source = None
        if str(getattr(client, "state", "") or "").strip().lower() == "updating" and not bool(getattr(client, "pending_os_update", False)):
            client.state = "normal"
        session.add(client)
        session.commit()
        action = "none"
    elif action in (_LEGACY_DISPLAY_PENDING_ACTIONS | _LEGACY_SYSTEM_PENDING_ACTIONS):
        # Display/System actions are no longer authoritative through Client.* fields.
        action = "none"
    source = None if action == "none" else getattr(client, "pending_chrome_action_source", None)
    return {"action": action, "source": source}


@router.post("/clients/{id}/os-update", response_model=OsUpdateRead, response_model_exclude_unset=True)
async def trigger_os_update(
    id: int,
    session=Depends(get_session),
    user=Depends(get_current_superadmin_user),
):
    client = session.get(Client, id)
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")
    _require_admin_client_access(user, client)
    _require_no_active_clientflow_deployment(session, id)
    presence = _require_system_ready(session, client)

    lock_system_client(session, id)
    _require_no_active_clientflow_deployment(session, id)
    active = active_system_command(session, id, for_update=True)
    if active is not None:
        if active.command_type == "update_os":
            return {"ok": True, "already_requested": True, "command_id": active.id} | os_update_projection(session, id)
        raise HTTPException(status_code=409, detail=f"System-handling '{active.command_type}' er allerede i gang")

    command = queue_system_command(
        session,
        client_id=id,
        command_type="update_os",
        payload={
            "source": "control_room",
            "requested_boot_id": presence.status.boot_id,
        },
        requested_by_user_id=getattr(user, "id", None),
        ttl_seconds=10_800,
        idempotency_prefix="control-room-os-update",
    )
    logger.info("system_command_queued client_id=%s command_id=%s action=update_os", id, command.id)
    session.commit()
    return {"ok": True, "command_id": command.id} | os_update_projection(session, id)


@router.post("/clients/{id}/firmware-update")
async def trigger_firmware_update(
    id: int,
    request: Request,
    session=Depends(get_session),
    user=Depends(get_current_superadmin_user),
):
    client = session.get(Client, id)
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")
    _require_admin_client_access(user, client)
    _require_no_active_clientflow_deployment(session, id)
    presence = _require_system_ready(session, client)
    system_payload = presence.system.status_payload if isinstance(presence.system.status_payload, dict) else {}
    firmware = system_payload.get("firmware") if isinstance(system_payload.get("firmware"), dict) else {}
    if firmware.get("supported") is not True:
        raise HTTPException(status_code=409, detail="Klienten rapporterer ikke understøttet fwupd firmwarehåndtering")
    if firmware.get("error") or not _update_check_fresh(firmware.get("checked_at"), 22500):
        raise HTTPException(status_code=409, detail="Firmwarestatus er forældet eller kunne ikke verificeres")
    count = firmware.get("update_count")
    if firmware.get("update_available") is not True or type(count) is not int or count <= 0 or count > 32:
        raise HTTPException(status_code=409, detail="Der er ingen firmware-opdateringer tilgængelige")
    if firmware.get("requires_shutdown") is True:
        raise HTTPException(
            status_code=409,
            detail="Mindst én firmware-opdatering kræver fuld nedlukning og fysisk opstart; planlæg lokal vedligeholdelse",
        )

    lock_system_client(session, id)
    _require_no_active_clientflow_deployment(session, id)
    active = active_system_command(session, id, for_update=True)
    if active is not None:
        if active.command_type == "update_firmware":
            return {"ok": True, "already_requested": True, "command_id": active.id} | firmware_update_projection(session, id)
        raise HTTPException(status_code=409, detail=f"System-handling '{active.command_type}' er allerede i gang")

    command = queue_system_command(
        session,
        client_id=id,
        command_type="update_firmware",
        payload={
            "source": "control_room_superadmin",
            "requested_boot_id": presence.status.boot_id,
            "approved_update_count": int(firmware.get("update_count") or 0),
            "firmware_checked_at": str(firmware.get("checked_at") or "")[:80],
        },
        requested_by_user_id=getattr(user, "id", None),
        ttl_seconds=10_800,
        idempotency_prefix="control-room-firmware-update",
    )
    logger.info("system_command_queued client_id=%s command_id=%s action=update_firmware", id, command.id)
    add_audit_log(
        session,
        action="firmware_update_approved",
        request=request,
        actor=user,
        entity_type="client",
        entity_id=client.id,
        entity_label=client.name,
        target_organization_id=client.organization_id,
        severity="critical",
        is_critical=True,
        details={
            "command_id": command.id,
            "update_count": int(firmware.get("update_count") or 0),
            "requires_reboot": firmware.get("requires_reboot") is True,
            "provider": str(firmware.get("provider") or "fwupd")[:40],
        },
    )
    session.commit()
    return {"ok": True, "command_id": command.id} | firmware_update_projection(session, id)


@router.post("/clients/{id}/os-update/reset")
async def reset_os_update(
    id: int,
    session=Depends(get_session),
    user=Depends(get_current_superadmin_user),
):
    raise HTTPException(
        status_code=410,
        detail="Legacy OS-update reset er fjernet; canonical System-command status kan ikke nulstilles kunstigt.",
    )


@router.get("/clients/{id}/ubuntu-updates")
def get_ubuntu_updates(id: int, session=Depends(get_session), user=Depends(get_current_user_or_client)):
    client = session.get(Client, id)
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")
    _require_client_read_access(user, client)
    _apply_presence_for_read(client, load_client_presence(session, client))
    projection = os_update_projection(session, id)
    return {
        "client_id": client.id,
        "ubuntu_updates_available": client.ubuntu_updates_available,
        "ubuntu_update_inventory": getattr(client, "ubuntu_update_inventory", None),
        "pending_os_update": projection["pending_os_update"],
        "ubuntu_version": client.ubuntu_version,
        "ubuntu_update_status": projection["ubuntu_update_status"],
        "ubuntu_update_step": projection["ubuntu_update_step"],
    }


@router.post("/clients/", response_model=ClientRead)
async def create_client(
    request: Request,
    client_in: ClientCreate,
    session=Depends(get_session),
    user=Depends(get_current_admin_user),
):
    create_fields = set(client_in.model_fields_set)
    _reject_legacy_display_write_fields(create_fields)
    create_pending_action = _normalize_chrome_action_name(getattr(client_in, "pending_chrome_action", None))
    create_state = getattr(client_in, "state", None)
    if (
        create_fields & (LEGACY_SYSTEM_COMMAND_FIELDS | POWER_LIFECYCLE_FIELDS)
        or create_pending_action in _LEGACY_SYSTEM_PENDING_ACTIONS
        or ("state" in create_fields and create_state is not None and normalize_client_state(create_state) in SYSTEM_OWNED_STATES)
    ):
        raise HTTPException(
            status_code=410,
            detail="Legacy System command/status-state må ikke oprettes. Brug canonical System-command efter enrollment.",
        )
    if create_pending_action in _LEGACY_DISPLAY_PENDING_ACTIONS:
        raise HTTPException(
            status_code=410,
            detail="Legacy pending Chrome/Display-action må ikke oprettes. Brug canonical Display-command efter enrollment.",
        )
    if create_fields & LEGACY_CLIENTFLOW_UPDATE_FIELDS or create_pending_action == "clientflow_update":
        raise HTTPException(
            status_code=410,
            detail="Legacy ClientFlow update-state må ikke oprettes. Brug canonical ClientFlow deployment-endpointet.",
        )
    resolved_organization_id = client_in.organization_id
    if not getattr(user, "is_superadmin", False):
        resolved_organization_id = getattr(user, "organization_id", None)
    if resolved_organization_id is not None and not session.get(Organization, resolved_organization_id):
        raise HTTPException(status_code=404, detail="Organisation ikke fundet")

    client = Client(
        name=client_in.name,
        locality=client_in.locality,
        wifi_ip_address=client_in.wifi_ip_address,
        wifi_mac_address=client_in.wifi_mac_address,
        lan_ip_address=client_in.lan_ip_address,
        lan_mac_address=client_in.lan_mac_address,
        status="pending",
        deleted_at=None,
        deleted_by_user_id=None,
        deleted_reason=None,
        deleted_previous_status=None,
        restored_at=None,
        restored_by_user_id=None,
        sort_order=client_in.sort_order,
        ubuntu_version=getattr(client_in, "ubuntu_version", None),
        uptime=getattr(client_in, "uptime", None),
        chrome_status=getattr(client_in, "chrome_status", "unknown"),
        chrome_last_updated=None,
        chrome_color=getattr(client_in, "chrome_color", None),
        chrome_step=getattr(client_in, "chrome_step", None),
        pending_reboot=False,
        pending_shutdown=False,
        pending_chrome_action=getattr(client_in, "pending_chrome_action", ChromeAction.NONE),
        pending_chrome_action_source=getattr(client_in, "pending_chrome_action_source", None),
        organization_id=resolved_organization_id,
        state=getattr(client_in, "state", "normal"),
        livestream_status="idle",
        livestream_last_segment=None,
        livestream_last_error=None,
        diagnostics_updated_at=getattr(client_in, "diagnostics_updated_at", None),
        system_timezone=getattr(client_in, "system_timezone", None),
        ntp_enabled=getattr(client_in, "ntp_enabled", None),
        ntp_synchronized=getattr(client_in, "ntp_synchronized", None),
        client_time_utc=getattr(client_in, "client_time_utc", None),
        clock_drift_seconds=None,
        time_sync_status="unknown",
        time_sync_message=None,
        active_network_type=getattr(client_in, "active_network_type", None),
        active_network_interface=getattr(client_in, "active_network_interface", None),
        active_network_ip=getattr(client_in, "active_network_ip", None),
        active_network_mac=getattr(client_in, "active_network_mac", None),
        service_clientflow_status=getattr(client_in, "service_clientflow_status", None),
        service_calendar_status=getattr(client_in, "service_calendar_status", None),
        service_browser_guard_status=getattr(client_in, "service_browser_guard_status", None),
        service_remote_terminal_status=getattr(client_in, "service_remote_terminal_status", None),
        service_admin_terminal_status=getattr(client_in, "service_admin_terminal_status", None),
        service_remote_desktop_status=getattr(client_in, "service_remote_desktop_status", None),
        service_kiosk_x11_guard_status=getattr(client_in, "service_kiosk_x11_guard_status", None),
        service_livestream_status=getattr(client_in, "service_livestream_status", None),
        service_selfupdate_status=getattr(client_in, "service_selfupdate_status", None),
        service_ubuntu_update_status=getattr(client_in, "service_ubuntu_update_status", None),
        service_local_reboot_reporter_status=getattr(client_in, "service_local_reboot_reporter_status", None),
        service_local_shutdown_reporter_status=getattr(client_in, "service_local_shutdown_reporter_status", None),
        livestream_process_status=getattr(client_in, "livestream_process_status", None),
        ubuntu_updates_available=getattr(client_in, "ubuntu_updates_available", 0),
        pending_os_update=getattr(client_in, "pending_os_update", False),
        desktop_lockdown_enabled=getattr(client_in, "desktop_lockdown_enabled", False),
        desktop_lockdown_status=getattr(client_in, "desktop_lockdown_status", "unknown"),
        desktop_lockdown_message=getattr(client_in, "desktop_lockdown_message", None),
        desktop_lockdown_updated_at=getattr(client_in, "desktop_lockdown_updated_at", None),
        desktop_lockdown_last_applied_at=getattr(client_in, "desktop_lockdown_last_applied_at", None),
        client_version=getattr(client_in, "client_version", None),
        display_resolution_preset=getattr(client_in, "display_resolution_preset", "auto"),
        display_resolution_mode=getattr(client_in, "display_resolution_mode", "auto"),
        display_resolution_width=getattr(client_in, "display_resolution_width", None),
        display_resolution_height=getattr(client_in, "display_resolution_height", None),
        display_resolution_refresh_rate=getattr(client_in, "display_resolution_refresh_rate", None),
        display_resolution_rotation=getattr(client_in, "display_resolution_rotation", "normal"),
        display_resolution_action=getattr(client_in, "display_resolution_action", None),
        display_resolution_updated_at=getattr(client_in, "display_resolution_updated_at", None),
        display_resolution_current_output=getattr(client_in, "display_resolution_current_output", None),
        display_resolution_current_width=getattr(client_in, "display_resolution_current_width", None),
        display_resolution_current_height=getattr(client_in, "display_resolution_current_height", None),
        display_resolution_current_refresh_rate=getattr(client_in, "display_resolution_current_refresh_rate", None),
        display_resolution_status=getattr(client_in, "display_resolution_status", "unknown"),
        display_resolution_error=getattr(client_in, "display_resolution_error", None),
        display_resolution_last_applied_at=getattr(client_in, "display_resolution_last_applied_at", None),
        display_detected_outputs=getattr(client_in, "display_detected_outputs", None),
        display_detected_updated_at=getattr(client_in, "display_detected_updated_at", None),
    )
    _apply_time_integrity_report(
        client,
        {field for field in ("system_timezone", "ntp_enabled", "ntp_synchronized", "client_time_utc")
         if getattr(client_in, field, None) is not None},
    )
    session.add(client)
    session.flush()
    if "kiosk_url" in create_fields and getattr(client_in, "kiosk_url", None) not in (None, ""):
        set_display_desired_kiosk_url(
            session,
            client_id=int(client.id),
            kiosk_url=client_in.kiosk_url,
            updated_by_user_id=getattr(user, "id", None),
        )
    add_audit_log(
        session,
        action="client_created",
        request=request,
        actor=user,
        entity_type="client",
        entity_id=client.id,
        entity_label=client.name,
        target_organization_id=client.organization_id,
        details={"status": client.status, "organization_id": client.organization_id},
    )
    session.commit()
    session.refresh(client)
    return _prepare_full_client_read(session, client)


LEGACY_DISPLAY_STATUS_WRITE_FIELDS = {"chrome_status", "chrome_color", "chrome_step", "chrome_last_updated", "service_calendar_status"}


def _reject_legacy_display_write_fields(fields: set[str]) -> None:
    forbidden = sorted(fields & LEGACY_DISPLAY_STATUS_WRITE_FIELDS)
    if forbidden:
        raise HTTPException(
            status_code=410,
            detail=(
                "Legacy Chrome/Display-statusfelter er read-only projektion fra canonical Display-domain. "
                "Rapportér Display observed state via ClientDomainStatus(domain='display')."
            ),
        )


def _authorize_client_update_fields(user, client: Client, client_update: ClientUpdate, fields: set[str]) -> None:
    """Validate exactly which patch fields the authenticated principal may send."""
    if fields & LEGACY_DISPLAY_STATUS_WRITE_FIELDS:
        _reject_legacy_display_write_fields(fields)
    legacy_system_fields = sorted(fields & LEGACY_SYSTEM_COMMAND_FIELDS)
    if legacy_system_fields:
        raise HTTPException(
            status_code=410,
            detail=(
                "Legacy System command/status-felter er read-only kompatibilitetsprojektion. "
                "Brug canonical System-command endpoints og ClientCommand(domain='system')."
            ),
        )
    pending_display_action = _normalize_chrome_action_name(getattr(client_update, "pending_chrome_action", None))
    if "pending_chrome_action" in fields and pending_display_action in _LEGACY_DISPLAY_PENDING_ACTIONS:
        raise HTTPException(
            status_code=410,
            detail="Legacy pending Chrome/Display-action er fjernet. Brug canonical /chrome-command Display-endpointet.",
        )
    if "pending_chrome_action" in fields and pending_display_action in _LEGACY_SYSTEM_PENDING_ACTIONS:
        raise HTTPException(
            status_code=410,
            detail="Legacy System action i pending_chrome_action er fjernet. Brug canonical System-endpointet.",
        )
    legacy_fields = sorted(fields & LEGACY_CLIENTFLOW_UPDATE_FIELDS)
    if legacy_fields:
        raise HTTPException(
            status_code=410,
            detail=(
                "Legacy ClientFlow update-felter er fjernet fra runtime-kontrakten. "
                "Brug canonical ClientFlow deployment-endpointet."
            ),
        )
    if "state" in fields:
        requested_state = getattr(client_update, "state", None)
        if requested_state is not None and normalize_client_state(requested_state) in SYSTEM_OWNED_STATES:
            raise HTTPException(
                status_code=410,
                detail="Legacy System state-write er fjernet; canonical System command/status er authority.",
            )
    if POWER_LIFECYCLE_FIELDS & fields:
        raise HTTPException(
            status_code=410,
            detail="Legacy power lifecycle writes er fjernet; canonical System command + Status observation er authority.",
        )

    if principal_is_client(user):
        allowed_fields = set(CLIENT_SELF_UPDATE_FIELDS)
        action_value = getattr(client_update, "display_resolution_action", None)
        if "display_resolution_action" in fields and action_value in (None, ""):
            allowed_fields.add("display_resolution_action")
        forbidden = sorted(fields - allowed_fields)
        if forbidden:
            raise HTTPException(status_code=403, detail=f"Klient-token må ikke opdatere disse felter: {forbidden}")
        return

    _require_client_read_access(user, client)
    allowed_fields = _allowed_user_update_fields(user)
    forbidden = sorted(fields - allowed_fields)
    if forbidden:
        if getattr(user, "role", None) == "viewer":
            raise HTTPException(status_code=403, detail="Se adgang har kun læseadgang")
        raise HTTPException(status_code=403, detail=f"Du må ikke opdatere disse felter: {forbidden}")
    if "organization_id" in fields and not getattr(user, "is_superadmin", False):
        raise HTTPException(status_code=403, detail="Brug change-organization endpointet til organisationsskift")


def _validate_client_update_privileges(user, client: Client, fields: set[str]) -> None:
    if (DISPLAY_RESOLUTION_DESIRED_FIELDS | DISPLAY_RESOLUTION_ACTION_FIELDS) & fields:
        if principal_is_client(user):
            raise HTTPException(status_code=403, detail="Klient-token må ikke ændre ønsket skærmopløsning")
        if not getattr(user, "is_superadmin", False):
            if not (getattr(user, "role", None) == "admin" and _same_organization(user, client)):
                raise HTTPException(status_code=403, detail="Skærmopløsning kan kun ændres af superadministrator eller administrator for egen organisation")

    if DESKTOP_LOCKDOWN_DESIRED_FIELDS & fields:
        if principal_is_client(user) or not getattr(user, "is_superadmin", False):
            raise HTTPException(status_code=403, detail="Kiosk lockdown kan kun ændres af superadministrator")


def _validate_client_update_command_availability(session, user, client: Client, client_update: ClientUpdate, fields: set[str]) -> None:
    if principal_is_client(user):
        return

    display_action_value = str(getattr(client_update, "display_resolution_action", "") or "").strip().lower()
    wants_display_action = "display_resolution_action" in fields and display_action_value in VALID_DISPLAY_RESOLUTION_ACTIONS
    wants_resolution_command = bool(DISPLAY_RESOLUTION_DESIRED_FIELDS & fields) or wants_display_action
    pending_action_value = _normalize_chrome_action_name(getattr(client_update, "pending_chrome_action", None))
    wants_pending_action = "pending_chrome_action" in fields and pending_action_value not in (None, "none")

    if pending_action_value == "clientflow_update":
        raise HTTPException(
            status_code=410,
            detail="Legacy clientflow_update er fjernet. Brug canonical ClientFlow deployment-endpointet.",
        )

    if not (wants_resolution_command or wants_pending_action):
        return

    _require_no_active_clientflow_deployment(session, client.id)
    _require_client_online(session, client)
    if wants_resolution_command:
        display_status = latest_display_status(session, client.id)
        if display_status is None or not display_agent_supports_configuration_v2(display_status.agent_version):
            raise HTTPException(
                status_code=409,
                detail="Display resolution kræver ClientFlow Display-agent 1.3.12 eller nyere",
            )
        active = active_display_control_command(session, client.id)
        if active is not None:
            raise HTTPException(
                status_code=409,
                detail=f"Display-handling '{active.command_type}' er allerede i gang",
            )


@router.put("/clients/{id}/update", response_model=ClientRead)
async def update_client(
    id: int,
    client_update: ClientUpdate,
    session=Depends(get_session),
    user=Depends(get_current_user_or_client),
):
    client = session.get(Client, id)
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")
    if client.deleted_reason == TOMBSTONE_REASON:
        raise HTTPException(status_code=409, detail="Nedlagt ClientFlow-identitet er skrivebeskyttet")
    fields = set(client_update.model_fields_set)
    if "sort_order" in fields:
        raise HTTPException(status_code=410, detail="Brug atomar Control Room-klientsortering")
    _authorize_client_update_fields(user, client, client_update, fields)
    _validate_client_update_privileges(user, client, fields)
    if "organization_id" in fields:
        _lock_client_lifecycle_change(session, client)
        if client.deleted_reason == TOMBSTONE_REASON:
            raise HTTPException(status_code=409, detail="Nedlagt ClientFlow-identitet er skrivebeskyttet")
        _authorize_client_update_fields(user, client, client_update, fields)
        _validate_client_update_privileges(user, client, fields)
    _validate_client_update_command_availability(session, user, client, client_update, fields)

    _validate_display_resolution_update(client, client_update, fields)
    if "name" in fields: client.name = _normalize_client_name(client_update.name)
    if "machine_id" in fields: client.machine_id = client_update.machine_id
    if "locality" in fields: client.locality = client_update.locality
    if "kiosk_url" in fields:
        set_display_desired_kiosk_url(
            session,
            client_id=id,
            kiosk_url=client_update.kiosk_url,
            updated_by_user_id=getattr(user, "id", None),
        )
    if "browser_refresh_interval_sec" in fields:
        set_display_desired_browser_refresh_interval(
            session,
            client_id=id,
            browser_refresh_interval_sec=client_update.browser_refresh_interval_sec,
            updated_by_user_id=getattr(user, "id", None),
        )
    if "ubuntu_version" in fields: client.ubuntu_version = client_update.ubuntu_version
    if "uptime" in fields: client.uptime = client_update.uptime
    if "wifi_ip_address" in fields: client.wifi_ip_address = client_update.wifi_ip_address
    if "wifi_mac_address" in fields: client.wifi_mac_address = client_update.wifi_mac_address
    if "lan_ip_address" in fields: client.lan_ip_address = client_update.lan_ip_address
    if "lan_mac_address" in fields: client.lan_mac_address = client_update.lan_mac_address
    if "chrome_status" in fields: client.chrome_status = client_update.chrome_status
    if "chrome_color" in fields: client.chrome_color = client_update.chrome_color
    # FIX: gem chrome_step i DB så /chrome-status GET kan returnere det korrekt
    if "chrome_step" in fields: client.chrome_step = client_update.chrome_step
    if "chrome_last_updated" in fields:
        client.chrome_last_updated = client_update.chrome_last_updated
    elif "chrome_status" in fields or "chrome_step" in fields:
        client.chrome_last_updated = utcnow()
    if "created_at" in fields: client.created_at = client_update.created_at
    old_pending_action = _chrome_action_value(getattr(client, "pending_chrome_action", None)) or "none"
    old_pending_source = getattr(client, "pending_chrome_action_source", None)

    if "pending_chrome_action" in fields:
        val = client_update.pending_chrome_action
        normalized_val = _normalize_chrome_action_name(val)
        client.pending_chrome_action = ChromeAction.NONE if normalized_val is None else ChromeAction(normalized_val)

        if client.pending_chrome_action == ChromeAction.NONE:
            # Når action ryddes, skal source også ryddes. Ellers kan næste action
            # uden source fejlagtigt ligne "actionbutton" i klientloggen.
            client.pending_chrome_action_source = None
        elif "pending_chrome_action_source" not in fields:
            # Ny action uden source må ikke arve gammel source.
            client.pending_chrome_action_source = None

    if "pending_chrome_action_source" in fields:
        src = client_update.pending_chrome_action_source
        if src is None:
            client.pending_chrome_action_source = None
        else:
            src_lower = str(src).strip().lower()
            if src_lower not in VALID_PENDING_CHROME_ACTION_SOURCES:
                raise HTTPException(status_code=400, detail=f"Ugyldig source '{src}'")
            client.pending_chrome_action_source = src_lower

    if "organization_id" in fields: client.organization_id = client_update.organization_id
    if "state" in fields:
        state = client_update.state
        if state is None:
            client.state = None
        else:
            state_lower = normalize_client_state(state)
            if state_lower not in VALID_CLIENT_STATES:
                raise HTTPException(status_code=400, detail=f"Ugyldig state '{state}'")
            client.state = state_lower

    if "livestream_status" in fields: client.livestream_status = client_update.livestream_status
    if "livestream_last_segment" in fields: client.livestream_last_segment = client_update.livestream_last_segment
    if "livestream_last_error" in fields: client.livestream_last_error = client_update.livestream_last_error
    for diagnostic_field in DIAGNOSTIC_FIELDS:
        if diagnostic_field in fields:
            setattr(client, diagnostic_field, getattr(client_update, diagnostic_field))
    _apply_time_integrity_report(client, set(fields))
    if (DISPLAY_RESOLUTION_DESIRED_FIELDS | DISPLAY_RESOLUTION_ACTION_FIELDS | DISPLAY_RESOLUTION_CLIENT_REPORT_FIELDS) & set(fields):
        _apply_display_resolution_fields(client, client_update, fields)
        if not principal_is_client(user):
            resolution_action = str(getattr(client, "display_resolution_action", "") or "").strip().lower()
            if resolution_action in VALID_DISPLAY_RESOLUTION_ACTIONS:
                command_type = "detect_resolution" if resolution_action == "detect" else "apply_resolution"
                payload: dict[str, Any] = {}
                if command_type == "apply_resolution":
                    payload = {
                        "mode": str(getattr(client, "display_resolution_mode", "auto") or "auto"),
                        "preset": str(getattr(client, "display_resolution_preset", "auto") or "auto"),
                        "width": getattr(client, "display_resolution_width", None),
                        "height": getattr(client, "display_resolution_height", None),
                        "refresh_rate": getattr(client, "display_resolution_refresh_rate", None),
                        "rotation": str(getattr(client, "display_resolution_rotation", "normal") or "normal"),
                    }
                queue_display_command(
                    session,
                    client_id=id,
                    command_type=command_type,
                    payload=payload,
                    requested_by_user_id=getattr(user, "id", None),
                    ttl_seconds=300,
                    idempotency_prefix=f"display-resolution-{resolution_action}",
                )
    if "ubuntu_updates_available" in fields:
        value = client_update.ubuntu_updates_available
        client.ubuntu_updates_available = max(0, int(value or 0))
    if "desktop_lockdown_enabled" in fields:
        desired_lockdown = bool(client_update.desktop_lockdown_enabled)
        client.desktop_lockdown_enabled = desired_lockdown
        client.desktop_lockdown_updated_at = utcnow()
        client.desktop_lockdown_status = "pending"
        client.desktop_lockdown_message = (
            "Afventer klient: kiosk lockdown anvendes på kiosk-brugeren"
            if desired_lockdown
            else "Afventer klient: kiosk lockdown rulles tilbage på kiosk-brugeren"
        )
    if "desktop_lockdown_status" in fields:
        status_value = (client_update.desktop_lockdown_status or "unknown").strip().lower()
        if status_value not in VALID_DESKTOP_LOCKDOWN_STATUSES:
            status_value = "unknown"
        client.desktop_lockdown_status = status_value
    if "desktop_lockdown_message" in fields:
        client.desktop_lockdown_message = client_update.desktop_lockdown_message
    if "desktop_lockdown_last_applied_at" in fields:
        client.desktop_lockdown_last_applied_at = client_update.desktop_lockdown_last_applied_at
    if "client_version" in fields: client.client_version = client_update.client_version
    if "client_version_patch" in fields: client.client_version_patch = client_update.client_version_patch
    if "client_version_updated_at" in fields: client.client_version_updated_at = client_update.client_version_updated_at
    if "display_detected_outputs" in fields: client.display_detected_outputs = client_update.display_detected_outputs
    if "display_detected_updated_at" in fields: client.display_detected_updated_at = client_update.display_detected_updated_at

    if principal_is_client(user):
        presence = load_client_presence(session, client)
        _apply_status_runtime_snapshot(client, presence)

    if "pending_chrome_action" in fields or "pending_chrome_action_source" in fields:
        principal_type, principal_id, principal_role = _principal_log_context(user)
        logger.info(
            "client_action_patch client_id=%s old_action=%s old_source=%s new_action=%s new_source=%s principal_type=%s principal_id=%s role=%s",
            id,
            old_pending_action,
            old_pending_source,
            _chrome_action_value(getattr(client, "pending_chrome_action", None)),
            getattr(client, "pending_chrome_action_source", None),
            principal_type,
            principal_id,
            principal_role,
        )
    session.add(client)
    session.commit()
    session.refresh(client)
    return _prepare_full_client_read(session, client)


@router.put("/clients/{id}/kiosk_url", response_model=ClientRead)
async def update_kiosk_url(
    id: int,
    data: dict = Body(...),
    session=Depends(get_session),
    user=Depends(get_current_user),
):
    client = session.get(Client, id)
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")

    if getattr(user, "is_superadmin", False):
        pass
    elif getattr(user, "role", None) in {"admin", "bruger"}:
        if not (_client_is_approved(client) and _same_organization(user, client)):
            raise HTTPException(status_code=403, detail="Du kan kun ændre kiosk URL for egen organisations godkendte klienter")
    else:
        raise HTTPException(status_code=403, detail="Kiosk URL kan ændres af superadministrator, administrator eller bruger for egen organisation")

    if "kiosk_url" not in data:
        raise HTTPException(status_code=400, detail="Missing kiosk_url")

    set_display_desired_kiosk_url(
        session,
        client_id=id,
        kiosk_url=data.get("kiosk_url"),
        updated_by_user_id=getattr(user, "id", None),
    )
    session.commit()
    session.refresh(client)
    return _prepare_full_client_read(session, client)


def _current_season_str() -> str:
    return current_season()


def _validate_calendar_season(season: str) -> str:
    try:
        return validate_supported_season(season)
    except SeasonValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _organization_times_for_season(
    session,
    organization_id: Optional[int],
    season: str,
) -> Dict[str, Dict[str, str]]:
    return effective_organization_times(session, organization_id, season)


def _apply_organization_standard_times_to_existing_markings(
    markings: Dict[str, Any],
    *,
    old_times: Dict[str, Dict[str, str]],
    new_times: Dict[str, Dict[str, str]],
    preserve_manual_times: bool = True,
) -> tuple[Dict[str, Any], int, int]:
    try:
        return apply_standard_times_to_existing_markings(
            markings,
            old_times=old_times,
            new_times=new_times,
            preserve_manual_times=preserve_manual_times,
        )
    except SeasonValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _default_calendar_for_organization_year(
    season: str,
    times: Dict[str, Dict[str, str]],
) -> Dict[str, Any]:
    try:
        return build_season_calendar(season, times)
    except SeasonValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/clients/{id}/change-organization", response_model=ClientOrganizationChangeResponse)
async def change_client_organization(
    request: Request,
    id: int,
    data: ClientOrganizationChangeRequest,
    session=Depends(get_session),
    user=Depends(get_current_superadmin_user),
):
    """
    Skift klientens organisation.

    Valgfrit:
    - apply_organization_standard_times=True opdaterer KUN standardtider på eksisterende tændte kalenderdage.
    - Dagens on/off-status bevares.
    - Slukkede dage bevares.
    - Manuelle tider bevares som standard, hvis de ikke matcher den gamle organisations standardtider.
    """
    client = session.get(Client, id)
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")

    if "organization_id" not in data.model_fields_set:
        raise HTTPException(status_code=400, detail="organization_id mangler")

    _lock_client_lifecycle_change(session, client)
    old_organization_id = client.organization_id
    new_organization_id = data.organization_id

    if new_organization_id is not None and not session.get(Organization, new_organization_id):
        raise HTTPException(status_code=404, detail="Organisation ikke fundet")

    if not getattr(user, "is_superadmin", False):
        # Almindelige admins må kun flytte klienter inden for egen organisation.
        if old_organization_id != user.organization_id or new_organization_id != user.organization_id:
            raise HTTPException(status_code=403, detail="Du må kun ændre klienter i din egen organisation")

    season = _validate_calendar_season(data.season or _current_season_str())
    apply_organization_standard_times = data.apply_organization_standard_times
    preserve_manual_times = data.preserve_manual_times

    result = {
        "calendar_updated": False,
        "calendar_changed_days": 0,
        "manual_days_preserved": 0,
        "season": season,
    }

    if apply_organization_standard_times and new_organization_id is None:
        raise HTTPException(status_code=400, detail="Kan ikke anvende organisationstider uden en organisation")

    client.organization_id = new_organization_id
    session.add(client)

    if apply_organization_standard_times:
        old_times = _organization_times_for_season(session, old_organization_id, season)
        new_times = _organization_times_for_season(session, new_organization_id, season)

        existing = session.exec(
            select(CalendarMarking).where(
                CalendarMarking.season == season,
                CalendarMarking.client_id == client.id,
            )
        ).first()

        if existing:
            updated_markings, changed_count, preserved_manual_count = _apply_organization_standard_times_to_existing_markings(
                existing.markings or {},
                old_times=old_times,
                new_times=new_times,
                preserve_manual_times=preserve_manual_times,
            )
            existing.markings = updated_markings
            session.add(existing)
            result["calendar_changed_days"] = changed_count
            result["manual_days_preserved"] = preserved_manual_count
        else:
            updated_markings = _default_calendar_for_organization_year(season, new_times)
            existing = CalendarMarking(
                season=season,
                client_id=client.id,
                markings=updated_markings,
            )
            session.add(existing)
            result["calendar_changed_days"] = 0
            result["manual_days_preserved"] = 0

        result["calendar_updated"] = True

    add_audit_log(
        session,
        action="client_organization_changed",
        request=request,
        actor=user,
        entity_type="client",
        entity_id=client.id,
        entity_label=client.name,
        target_organization_id=new_organization_id,
        details={
            "organization_id_before": old_organization_id,
            "organization_id_after": new_organization_id,
            **result,
        },
    )
    queue_wakeup_after_commit(session, domain="display", client_id=int(client.id))
    session.commit()
    session.refresh(client)
    _prepare_full_client_read(session, client)

    return {
        **client.model_dump(),
        "presence": client.__dict__.get("presence"),
        "network_status": client.__dict__.get("network_status"),
        "network_status_message": client.__dict__.get("network_status_message"),
        "network_status_color": client.__dict__.get("network_status_color"),
        "network_has_connection": client.__dict__.get("network_has_connection"),
        "organization_id": client.organization_id,
        **result,
    }


@router.post("/clients/{id}/approve", response_model=ClientRead)
async def approve_client(
    request: Request,
    id: int,
    data: Optional[ClientApprovalRequest] = Body(default=None),
    session=Depends(get_session),
    user=Depends(get_current_superadmin_user),
):
    client = session.get(Client, id)
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")
    _lock_client_lifecycle_change(session, client)
    if _client_is_deleted(client):
        raise HTTPException(status_code=400, detail="Klienten ligger i papirkurven og skal gendannes før godkendelse")
    # Fresh V2 enrollments are not approval-eligible until the installed host
    # has rebooted into the canonical kiosk session and authenticated its
    # post-reboot readiness proof. Legacy/non-enrollment rows keep their
    # existing administrative lifecycle for backwards compatibility.
    if str(client.status or "").lower() != "approved" and client.enrollment_token_id is not None:
        readiness_row = session.exec(
            select(ClientDomainStatus).where(
                ClientDomainStatus.client_id == id,
                ClientDomainStatus.domain == "status",
            )
        ).one_or_none()
        ready_at, _ready_boot_id = _approval_readiness_from_status_row(readiness_row)
        if ready_at is None:
            raise HTTPException(
                status_code=409,
                detail="Klienten afventer post-reboot readiness og kan ikke godkendes endnu",
            )

    status_before = client.status
    organization_before = client.organization_id
    if data is not None and "organization_id" in data.model_fields_set:
        if data.organization_id is not None and not session.get(Organization, data.organization_id):
            raise HTTPException(status_code=404, detail="Organisation ikke fundet")
        client.organization_id = data.organization_id

    terminal_identity = session.get(TerminalClient, id)
    remote_desktop_identity = session.get(RemoteDesktopClient, id)
    terminal_credential = session.exec(
        select(TerminalCredential).where(
            TerminalCredential.client_id == id,
            TerminalCredential.revoked_at == None,
        )
    ).first()
    remote_desktop_credential = session.exec(
        select(RemoteDesktopCredential).where(
            RemoteDesktopCredential.client_id == id,
            RemoteDesktopCredential.revoked_at == None,
        )
    ).first()
    if (
        terminal_identity is None
        or remote_desktop_identity is None
        or terminal_credential is None
        or remote_desktop_credential is None
    ):
        raise HTTPException(
            status_code=409,
            detail="Klientens isolerede Terminal/Remote Desktop provisioning er ufuldstændig",
        )

    display_desired_before = get_display_desired_configuration(session, id)
    kiosk_url_before = (
        display_desired_before.kiosk_url if display_desired_before is not None else None
    )
    display_desired_after = display_desired_before
    if data is not None and "kiosk_url" in data.model_fields_set:
        display_desired_after = set_display_desired_kiosk_url(
            session,
            client_id=id,
            kiosk_url=data.kiosk_url,
            updated_by_user_id=getattr(user, "id", None),
        )

    client.status = "approved"
    terminal_identity.status = "approved"
    terminal_identity.display_name = client.name
    remote_desktop_identity.status = "approved"
    remote_desktop_identity.display_name = client.name
    session.add(terminal_identity)
    session.add(remote_desktop_identity)
    max_sort_order = session.exec(
        select(Client.sort_order)
        .where(Client.status == "approved", Client.sort_order != None)
        .order_by(Client.sort_order.desc())
    ).first()
    client.sort_order = (max_sort_order or 0) + 1
    session.add(client)

    calendar_results = []
    for season_str in current_and_next_seasons():
        organization_times = _organization_times_for_season(
            session,
            client.organization_id,
            season_str,
        )
        _calendar, created, filled_days = ensure_client_calendar(
            session,
            client,
            season_str,
            organization_times,
        )
        calendar_results.append({
            "season": season_str,
            "created": created,
            "filled_days": filled_days,
        })

    add_audit_log(
        session,
        action="client_approved",
        request=request,
        actor=user,
        entity_type="client",
        entity_id=client.id,
        entity_label=client.name,
        target_organization_id=client.organization_id,
        details={
            "status_before": status_before,
            "status_after": client.status,
            "organization_id_before": organization_before,
            "organization_id_after": client.organization_id,
            "kiosk_url_before": kiosk_url_before,
            "kiosk_url_after": (
                display_desired_after.kiosk_url if display_desired_after is not None else None
            ),
            "calendar_seasons": calendar_results,
        },
    )
    session.commit()
    session.refresh(client)
    return _prepare_full_client_read(session, client)


def _generate_client_secret() -> str:
    """
    Genererer en klienthemmelighed til installerede Ubuntu-klienter.

    Vises kun én gang ved rotate/generering og gemmes kun hashed i databasen.
    """
    return "cf_client_" + secrets.token_urlsafe(32)


def _client_secret_status(client: Client) -> dict:
    return {
        "client_id": client.id,
        "has_client_secret": bool(client.client_secret_hash) and client.client_secret_revoked_at is None,
        "client_secret_created_at": client.client_secret_created_at,
        "client_secret_revoked_at": client.client_secret_revoked_at,
        "enrollment_token_id": client.enrollment_token_id,
        "machine_id": client.machine_id,
        "status": client.status,
        "name": client.name,
    }


@router.get("/clients/{id}/client-secret/status")
def get_client_secret_status(
    id: int,
    session=Depends(get_session),
    user=Depends(get_current_superadmin_user),
):
    """
    Superadmin: se om en eksisterende klient har aktiv client-secret.

    Returnerer aldrig selve secret'en.
    """
    client = session.get(Client, id)
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")
    return _client_secret_status(client)


@router.post("/clients/{id}/client-secret/rotate")
def rotate_client_secret(
    request: Request,
    id: int,
    session=Depends(get_session),
    user=Depends(get_current_superadmin_user),
):
    """
    Superadmin: generér/rotér client-secret for en eksisterende klient.

    Bruges til at migrere eksisterende klienter væk fra admin-login.
    Secret'en returneres kun i dette response og kan ikke læses igen bagefter.
    """
    client = session.get(Client, id)
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")
    if _client_is_deleted(client):
        raise HTTPException(status_code=409, detail="Nedlagt/slettet klient kan ikke få en ny client-secret")

    client_secret = _generate_client_secret()
    client.client_secret_hash = get_password_hash(client_secret)
    client.client_secret_created_at = utcnow()
    client.client_secret_revoked_at = None
    client.client_token_version = int(getattr(client, "client_token_version", 0) or 0) + 1

    session.add(client)
    add_audit_log(
        session,
        action="client_secret_rotated",
        request=request,
        actor=user,
        entity_type="client",
        entity_id=client.id,
        entity_label=client.name,
        target_organization_id=client.organization_id,
        severity="critical",
        is_critical=True,
        details={"client_token_version": client.client_token_version},
    )
    session.commit()
    session.refresh(client)

    return {
        **_client_secret_status(client),
        "client_secret": client_secret,
    }


@router.post("/clients/{id}/client-secret/revoke")
def revoke_client_secret(
    request: Request,
    id: int,
    session=Depends(get_session),
    user=Depends(get_current_superadmin_user),
):
    """
    Superadmin: tilbagekald client-secret for en eksisterende klient.

    Efter revoke kan klienten ikke længere få /auth/client-token med sin secret.
    """
    client = session.get(Client, id)
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")

    client.client_secret_revoked_at = utcnow()
    client.client_token_version = int(getattr(client, "client_token_version", 0) or 0) + 1
    session.add(client)
    add_audit_log(
        session,
        action="client_secret_revoked",
        request=request,
        actor=user,
        entity_type="client",
        entity_id=client.id,
        entity_label=client.name,
        target_organization_id=client.organization_id,
        severity="critical",
        is_critical=True,
        details={"client_token_version": client.client_token_version},
    )
    session.commit()
    session.refresh(client)

    return _client_secret_status(client)



@router.delete("/clients/{id}/remove")
async def remove_client(
    request: Request,
    id: int,
    data: dict = Body(default=None),
    session=Depends(get_session),
    user=Depends(get_current_superadmin_user),
):
    """Flyt klienten til papirkurv.

    Dette er bevidst en soft delete: klientrækken, client-secret,
    enrollment-link og kalenderdata bevares, så klienten kan gendannes
    uden reinstall eller Neon restore.
    """
    client = session.get(Client, id)
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")
    _lock_client_lifecycle_change(session, client)
    if _client_is_deleted(client):
        return {"ok": True, "removed_client_id": id, "already_deleted": True}

    now = utcnow()
    reason = None
    if isinstance(data, dict):
        raw_reason = data.get("reason") or data.get("deleted_reason")
        reason = str(raw_reason).strip()[:500] if raw_reason else None

    client.deleted_at = now
    client.deleted_by_user_id = getattr(user, "id", None)
    client.deleted_reason = reason
    client.deleted_previous_status = client.status or "approved"
    client.restored_at = None
    client.restored_by_user_id = None
    client.status = "deleted"
    client.pending_chrome_action = ChromeAction.NONE
    client.pending_chrome_action_source = None

    session.add(client)
    add_audit_log(
        session,
        action="client_soft_deleted",
        request=request,
        actor=user,
        entity_type="client",
        entity_id=client.id,
        entity_label=client.name,
        target_organization_id=client.organization_id,
        severity="warning",
        details={"reason": reason, "previous_status": client.deleted_previous_status},
    )
    session.commit()
    session.refresh(client)

    return {
        "ok": True,
        "removed_client_id": id,
        "soft_deleted": True,
        "deleted_at": client.deleted_at,
    }


@router.post("/clients/{id}/restore", response_model=ClientRead)
async def restore_client(
    request: Request,
    id: int,
    session=Depends(get_session),
    user=Depends(get_current_superadmin_user),
):
    """Gendan en klient fra papirkurven."""
    client = session.get(Client, id)
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")
    _lock_client_lifecycle_change(session, client)
    if client.deleted_reason == TOMBSTONE_REASON:
        raise HTTPException(status_code=409, detail="Nedlagt ClientFlow-identitet kan ikke gendannes; installer som ny klient")
    if not _client_is_deleted(client):
        return _prepare_full_client_read(session, client)

    restored_status = client.deleted_previous_status or "approved"
    if restored_status == "deleted":
        restored_status = "approved"

    client.status = restored_status
    client.deleted_at = None
    client.deleted_by_user_id = None
    client.deleted_reason = None
    client.deleted_previous_status = None
    client.restored_at = utcnow()
    client.restored_by_user_id = getattr(user, "id", None)

    session.add(client)
    add_audit_log(
        session,
        action="client_restored",
        request=request,
        actor=user,
        entity_type="client",
        entity_id=client.id,
        entity_label=client.name,
        target_organization_id=client.organization_id,
        details={"restored_status": restored_status},
    )
    session.commit()
    session.refresh(client)
    return _prepare_full_client_read(session, client)


@router.delete("/clients/{id}/purge")
async def purge_client(
    request: Request,
    id: int,
    session=Depends(get_session),
    user=Depends(get_current_superadmin_user),
):
    """Slet en klient permanent. Kun for superadmin og kun fra papirkurv.

    Dette er den gamle hard-delete logik: kalenderdata slettes,
    enrollment-token frakobles, og klientrækken fjernes fysisk.
    """
    client = session.get(Client, id)
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")
    if client.deleted_reason == TOMBSTONE_REASON:
        raise HTTPException(status_code=409, detail="Nedlagt ClientFlow-identitet og historiske data må ikke slettes")
    if not _client_is_deleted(client):
        raise HTTPException(status_code=400, detail="Klienten skal ligge i papirkurven før permanent sletning")

    try:
        stats = prepare_client_for_permanent_delete(
            session,
            client_id=int(client.id),
            reason="client_permanently_deleted",
        )

        add_audit_log(
            session,
            action="client_permanently_deleted",
            request=request,
            actor=user,
            entity_type="client",
            entity_id=client.id,
            entity_label=client.name,
            target_organization_id=client.organization_id,
            severity="critical",
            is_critical=True,
            details={
                "unlinked_enrollment_tokens": stats.unlinked_enrollment_tokens,
                "terminal_decommissioned": stats.terminal_decommissioned,
                "remote_desktop_decommissioned": stats.remote_desktop_decommissioned,
            },
        )
        session.delete(client)
        session.commit()
        return {
            "ok": True,
            "purged_client_id": id,
            "unlinked_enrollment_tokens": stats.unlinked_enrollment_tokens,
            "terminal_decommissioned": stats.terminal_decommissioned,
            "remote_desktop_decommissioned": stats.remote_desktop_decommissioned,
        }
    except ClientPurgeBlocked as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:
        session.rollback()
        log_safe_exception(
            logger,
            exc,
            event="client_permanent_delete_failed",
            level=logging.ERROR,
            client_id=id,
        )
        raise HTTPException(
            status_code=500,
            detail="Kunne ikke slette klient permanent",
        ) from None
