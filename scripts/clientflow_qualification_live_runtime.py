"""Authenticated live runtime observations for the general-release test client.

Read-only, no API order, no new client protocol and no use of historical
pilot tools. This is supporting machine evidence, not a proof of decoded
screen content, user interaction or a rendered browser administration page.
Only allowlisted summaries leave the verifier.
"""
from __future__ import annotations

from datetime import datetime, timezone
import math
from uuid import UUID

from sqlmodel import select

from service1 import clientflow_managed_rollout as managed
from service1.client_domain_models import DisplayDesiredConfiguration
from service1.client_presence import load_client_presence, PRESENCE_TIMEOUT_SECONDS
from service1.display_control import (
    DISPLAY_DESIRED_SCHEMA, DISPLAY_CONFIGURATION_SCHEMA,
    DISPLAY_CONFIGURATION_V1_SCHEMA, display_agent_supports_configuration_v2,
)
from service1.models import Client
from service1.livestream_v2_models import (
    LivestreamV2AgentStatus, LivestreamV2Credential, LivestreamV2Generation,
    LIVESTREAM_STATUS_BINDING, livestream_status_binding,
)
from service1.remote_desktop_v2_models import (
    RemoteDesktopAgentStatus, RemoteDesktopClient, RemoteDesktopCredential,
)
from service1.terminal_v2_models import TerminalAgentStatus, TerminalClient, TerminalCredential

from service1.clientflow_qualification_summary import LIVE_REQUIRED as CHECKS, PLANNED_DISPLAY_SLEEP
# These are continuously running canonical units, not transient commands or
# timers whose inactive state could be normal. Missing observations fail closed.
CRITICAL_UNITS = (
    "clientflow-status-agent.service",
    "clientflow-display-agent.service",
    "clientflow-display-runtime.service",
    "clientflow-browser-guard.service",
    "clientflow-livestream-agent.service",
    "clientflow-livestream-broker.service",
    "clientflow-remote-desktop-agent.service",
    "clientflow-terminal-agent.service",
    "clientflow-system-agent.service",
)
# Conservative bounds for qualification, rather than a new polling interval.
MAX_CLOCK_SKEW_SECONDS = 60
MAX_FULLSCREEN_AGE_SECONDS = 120
MAX_APT_CHECK_AGE_SECONDS = 1020
MAX_APT_INDEX_AGE_SECONDS = 48 * 3600
MAX_FIRMWARE_AGE_SECONDS = 6 * 3600 + 120
DENIED = (ValueError, RuntimeError, OSError, TypeError, AttributeError, KeyError)


def utc(value):
    managed.require(isinstance(value, datetime), "Timestamp missing")
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def timestamp(value):
    managed.require(isinstance(value, str) and 0 < len(value) <= 64,
                    "Timestamp missing")
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    managed.require(result.tzinfo is not None, "Timestamp timezone missing")
    return utc(result)


def fresh(value, now, max_age, *, skew=0, not_before=None):
    value, now = utc(value), utc(now)
    return (-skew <= (now - value).total_seconds() <= max_age
            and (not_before is None or value >= utc(not_before)))


def _mapping(value):
    managed.require(isinstance(value, dict), "Status payload missing")
    return value


def _positive(value):
    return type(value) is int and value > 0


def _count(value):
    return type(value) is int and value >= 0


def _canonical_boot(value):
    try:
        return isinstance(value, str) and str(UUID(value)) == value
    except (ValueError, TypeError, AttributeError):
        return False


def _domains(presence, policy, now, completed_at):
    domains = (presence.status, presence.display, presence.system)
    boot = domains[0].boot_id
    managed.require(_canonical_boot(boot), "Boot identity missing")
    for domain, expected in zip(domains, ("status", "display", "system"), strict=True):
        managed.require(domain.domain == expected and domain.is_online is True
                        and domain.observed_state == "online"
                        and domain.agent_version == policy.target["target_version"]
                        and domain.boot_id == boot
                        and fresh(domain.status_reported_at, now, PRESENCE_TIMEOUT_SECONDS,
                                  not_before=completed_at),
                        "Domain identity, version or durable timestamp differs")
        _mapping(domain.status_payload)
    return {"boot_id": boot, "domains": [domain.domain for domain in domains]}


def planned_display_sleep(display, now, completed_at):
    """Recognize only the completed, current authenticated Display sleep.

    The caller has already checked fresh durable same-boot domain identity.
    Both local files must agree: the power broker records OFF before the
    runtime mirrors completion. Old sleep from a prior installation, a
    crash, a countdown, or an incomplete power transition is not evidence.
    A long sleep is allowed; its enclosing authenticated status must be fresh.
    """
    runtime = display.get("runtime")
    power = display.get("display_power")
    if not isinstance(runtime, dict) or not isinstance(power, dict):
        return False
    if (type(runtime.get("schema_version")) is not int or runtime["schema_version"] != 1
            or type(power.get("schema_version")) is not int or power["schema_version"] != 1
            or runtime.get("state") != "stopped"
            or runtime.get("step") != "display_sleep_complete"
            or runtime.get("display_power") != "off" or power.get("state") != "off"
            or runtime.get("browser_requested") is not False
            or "browser_pid" not in runtime or runtime["browser_pid"] is not None
            or runtime.get("browser_fullscreen") != "unknown"
            or "browser_fullscreen_updated_at" not in runtime
            or runtime["browser_fullscreen_updated_at"] is not None
            or "browser_document" not in runtime or runtime["browser_document"] is not None):
        return False
    stamps = (power.get("updated_at"), runtime.get("updated_at"))
    if not all(type(v) in (int, float) and math.isfinite(v)
               and 0 < v < 253402300799 for v in stamps):
        return False
    power_at, runtime_at = (datetime.fromtimestamp(v, timezone.utc) for v in stamps)
    return (utc(completed_at) <= power_at <= runtime_at
            and runtime_at.timestamp() <= utc(now).timestamp() + MAX_CLOCK_SKEW_SECONDS)


def kiosk_failure_reason(display, now):
    """A fixed code, never a URL, exception message or raw runtime payload."""
    runtime = display.get("runtime")
    if not isinstance(runtime, dict):
        return "runtime_missing"
    if type(runtime.get("schema_version")) is not int or runtime["schema_version"] != 1:
        return "runtime_schema_invalid"
    if runtime.get("state") != "running":
        return "runtime_not_running"
    if runtime.get("browser_requested") is not True:
        return "browser_not_requested"
    if not _positive(runtime.get("browser_pid")):
        return "browser_pid_missing"
    fullscreen_at = runtime.get("browser_fullscreen_updated_at")
    if (type(fullscreen_at) not in (float, int) or not math.isfinite(fullscreen_at)
            or not 0 <= fullscreen_at < 253402300799):
        return "fullscreen_timestamp_invalid"
    measured = datetime.fromtimestamp(fullscreen_at, timezone.utc)
    if not fresh(measured, now, MAX_FULLSCREEN_AGE_SECONDS, skew=MAX_CLOCK_SKEW_SECONDS):
        return "fullscreen_timestamp_stale"
    state = runtime.get("browser_fullscreen")
    if state == "fullscreen":
        return None
    if state == "unknown":
        return "fullscreen_unknown"
    if state == "windowed":
        return "fullscreen_windowed"
    return "fullscreen_state_invalid"


def _kiosk(display, now):
    reason = kiosk_failure_reason(display, now)
    managed.require(reason is None, "Running fullscreen kiosk not observed")
    measured = datetime.fromtimestamp(display["runtime"]["browser_fullscreen_updated_at"], timezone.utc)
    return {"reported_running": True, "fullscreen_measurement_at": measured.isoformat(),
            "actual_screen_content_verified": False}


def physical_display_geometry(display, now, completed_at):
    """Independent authenticated Display measurement, not an RDP assertion."""
    value = display.get("physical_display_geometry")
    if (not isinstance(value, dict)
            or set(value) != {"schema_version", "width", "height", "observed_at"}
            or type(value["schema_version"]) is not int or value["schema_version"] != 1
            or not all(type(value[k]) is int and 16 <= value[k] <= 8192 for k in ("width", "height"))
            or value["width"] * value["height"] > 32*1024*1024):
        return None
    stamp = value["observed_at"]
    if (type(stamp) not in (int,float) or not math.isfinite(stamp)
            or not 0 < stamp < 253402300799
            or not fresh(datetime.fromtimestamp(stamp, timezone.utc), now, 120,
                         skew=MAX_CLOCK_SKEW_SECONDS, not_before=completed_at)):
        return None
    return {"width": value["width"], "height": value["height"]}


def _browser_surface(surface):
    """Validate only content-free metrics from the bounded local decoder."""
    expected = {"sample_width", "sample_height", "viewport_width", "viewport_height", "nonuniform"}
    managed.require(isinstance(surface, dict) and set(surface) == expected
        and all(type(surface[key]) is int for key in expected - {"nonuniform"})
        and type(surface["nonuniform"]) is bool, "Invalid decoded browser surface")
    w, h, vw, vh = (surface[key] for key in ("sample_width", "sample_height", "viewport_width", "viewport_height"))
    managed.require(16 <= w <= 512 and 16 <= h <= 512 and 32 <= vw <= 16384 and 32 <= vh <= 16384
        and abs(w * vh - h * vw) <= 2 * max(vw, vh)
        and min(128, max(vw, vh)) - 1 <= max(w, h) <= min(512, 4 * min(128, max(vw, vh)) + 1),
        "Decoded surface geometry differs")
    if not surface["nonuniform"]:
        return None
    return {"browser_compositor_pixels_verified": True,
            "sample_width": w, "sample_height": h, "viewport_width": vw, "viewport_height": vh,
            "physical_monitor_verified": False, "content_semantics_verified": False}


def _kiosk_document(display, desired, now, completed_at):
    """Exact configured document and optional actual browser-compositor pixels."""
    runtime = _mapping(display.get("runtime"))
    document = runtime.get("browser_document")
    if document is None:
        return None
    document = _mapping(document)
    if document.get("state") in {"unknown", "different_document"}:
        return None
    expected = {"state", "schema_version", "browser_pid", "configuration_revision", "observed_at",
        "configured_document_match", "ready", "visible", "has_body", "viewport_positive", "contentful_paint"}
    schema = document.get("schema_version")
    managed.require(type(schema) is int and schema in (1, 2)
                    and set(document) == (expected | {"surface"} if schema == 2 else expected)
                    and document["state"] == "observed"
                    and _positive(document["browser_pid"]) and document["browser_pid"] == runtime.get("browser_pid")
                    and type(document["configuration_revision"]) is int
                    and desired is not None and document["configuration_revision"] == desired.revision
                    and document["configuration_revision"] == runtime.get("configuration_revision"),
                    "Document observation context differs")
    stamp = document["observed_at"]
    managed.require(type(stamp) in (float, int) and math.isfinite(stamp) and abs(stamp) < 253402300799,
                    "Document observation timestamp differs")
    measured = datetime.fromtimestamp(stamp, timezone.utc)
    managed.require(fresh(measured, now, MAX_FULLSCREEN_AGE_SECONDS,
                          skew=MAX_CLOCK_SKEW_SECONDS, not_before=completed_at),
                    "Document observation expired")
    flags = ("configured_document_match", "ready", "visible", "has_body", "viewport_positive", "contentful_paint")
    managed.require(all(type(document[key]) is bool for key in flags), "Document metrics differ")
    if not all(document[key] for key in flags):
        return None
    evidence = {"configured_document_and_paint_observed": True,
                "configuration_revision": desired.revision, "observed_at": measured.isoformat(),
                "actual_screen_content_verified": False}
    if schema == 2:
        # The producer timestamps the paired fullscreen/window-fenced sample
        # and document together. A stale/independently refreshed status may
        # not lend its fullscreen state to old pixels.
        managed.require(document["observed_at"] == runtime.get("browser_fullscreen_updated_at"),
                        "Surface and fullscreen observation epochs differ")
        surface = _browser_surface(document["surface"])
        if surface is not None:
            evidence["surface"] = surface
    return evidence


def _lockdown(display):
    lockdown = _mapping(display.get("kiosk_lockdown"))
    managed.require(lockdown.get("schema_version") == 1
                    and lockdown.get("desired") is True
                    and lockdown.get("status") == "applied"
                    and _mapping(lockdown.get("enforcement")).get("ok") is True,
                    "Kiosk lockdown not verified")
    return {"reported_applied": True}


def _services(status):
    units = _mapping(status.get("services"))
    managed.require(all(units.get(unit) == "active" for unit in CRITICAL_UNITS),
                    "Critical service observation absent or inactive")
    return {"active_required_units": list(CRITICAL_UNITS)}


def _network(status, now):
    measured = timestamp(status.get("diagnostics_updated_at"))
    client_time = timestamp(status.get("client_time_utc"))
    managed.require(status.get("network_status") == "ok"
                    and status.get("network_has_connection") is True
                    and status.get("ntp_enabled") is True
                    and status.get("ntp_synchronized") is True
                    and isinstance(status.get("system_timezone"), str)
                    and bool(status["system_timezone"].strip())
                    and fresh(measured, now, PRESENCE_TIMEOUT_SECONDS, skew=MAX_CLOCK_SKEW_SECONDS)
                    and fresh(client_time, now, PRESENCE_TIMEOUT_SECONDS, skew=MAX_CLOCK_SKEW_SECONDS),
                    "Network or time evidence incomplete")
    return {"reported_network_connected": True, "reported_ntp_synchronized": True,
            "diagnostics_observed_at": measured.isoformat()}


def _configuration(display, desired, agent_version):
    runtime = _mapping(display.get("runtime"))
    # Durable desired-state schema and agent wire schema are distinct contracts.
    wire_schema = (DISPLAY_CONFIGURATION_SCHEMA
                   if display_agent_supports_configuration_v2(agent_version)
                   else DISPLAY_CONFIGURATION_V1_SCHEMA)
    managed.require(desired is not None and _positive(desired.revision)
                    and type(desired.schema_version) is int
                    and desired.schema_version == DISPLAY_DESIRED_SCHEMA
                    and isinstance(desired.kiosk_url, str) and bool(desired.kiosk_url.strip())
                    and type(runtime.get("configuration_revision")) is int
                    and runtime["configuration_revision"] == desired.revision
                    and type(runtime.get("configuration_schema_version")) is int
                    and runtime["configuration_schema_version"] == wire_schema
                    and type(runtime.get("browser_refresh_interval_sec")) is int
                    and runtime["browser_refresh_interval_sec"] == desired.browser_refresh_interval_sec,
                    "Desired and reported Display configuration differ")
    return {"configuration_revision": desired.revision,
            "desired_schema_version": desired.schema_version,
            "runtime_configuration_schema_version": wire_schema,
            "browser_refresh_interval_sec": desired.browser_refresh_interval_sec,
            "rendered_content_verified": False}


def _inventory(system, now):
    ubuntu = _mapping(system.get("ubuntu_update_inventory"))
    firmware = _mapping(system.get("firmware"))
    managed.require(system.get("broker_socket") is True
                    and ubuntu.get("schema_version") == 1
                    and ubuntu.get("provider") == "apt-cache"
                    and ubuntu.get("state") == "known" and ubuntu.get("error") is None
                    and _count(ubuntu.get("update_count"))
                    and fresh(timestamp(ubuntu.get("checked_at")), now,
                              MAX_APT_CHECK_AGE_SECONDS, skew=MAX_CLOCK_SKEW_SECONDS)
                    and fresh(timestamp(ubuntu.get("index_checked_at")), now,
                              MAX_APT_INDEX_AGE_SECONDS, skew=MAX_CLOCK_SKEW_SECONDS)
                    and firmware.get("provider") == "fwupd"
                    and firmware.get("supported") is True
                    and firmware.get("error") is None
                    and _count(firmware.get("update_count"))
                    and type(firmware.get("update_available")) is bool
                    and firmware["update_available"] == (firmware["update_count"] > 0)
                    and fresh(timestamp(firmware.get("checked_at")), now,
                              MAX_FIRMWARE_AGE_SECONDS, skew=MAX_CLOCK_SKEW_SECONDS),
                    "Update inventory absent, stale or unknown")
    return {"ubuntu_update_count": ubuntu["update_count"],
            "firmware_update_count": firmware["update_count"],
            "ubuntu_checked_at": timestamp(ubuntu["checked_at"]).isoformat(),
            "firmware_checked_at": timestamp(firmware["checked_at"]).isoformat()}


def _check(name, verify):
    try:
        evidence = verify()
    except DENIED:
        return {"check": name, "state": "FAIL", "source": "authenticated_live_runtime"}
    return {"check": name, "state": "PASS", "source": "authenticated_live_runtime",
            "evidence": evidence}


def evaluate_live_runtime(presence, policy, desired, now, completed_at):
    identity = _check(CHECKS[0], lambda: _domains(presence, policy, now, completed_at))
    if identity["state"] != "PASS":
        return [identity] + [
            {"check": name, "state": "NOT_OBSERVED", "source": "authenticated_live_runtime"}
            for name in CHECKS[1:]]
    status = presence.status.status_payload
    display = presence.display.status_payload
    system = presence.system.status_payload
    verifiers = (
        lambda: _kiosk(display, now),
        lambda: _lockdown(display),
        lambda: _services(status),
        lambda: _network(status, now),
        lambda: _configuration(display, desired, presence.display.agent_version),
        lambda: _inventory(system, now),
    )
    checks = [identity] + [_check(name, verify) for name, verify in zip(CHECKS[1:], verifiers, strict=True)]
    if checks[1]["state"] == "FAIL":
        if planned_display_sleep(display, now, completed_at):
            checks[1] = {"check": CHECKS[1], "state": "NOT_OBSERVED",
                         "source": "authenticated_live_runtime",
                         "diagnostic": PLANNED_DISPLAY_SLEEP}
        else:
            reason = kiosk_failure_reason(display, now)
            if reason is not None:
                checks[1]["diagnostic"] = reason
    # Only use a document observed with the currently running fullscreen
    # browser and exact applied configuration. Legacy clients remain valid.
    if checks[1]["state"] == "PASS" and checks[5]["state"] == "PASS":
        geometry = physical_display_geometry(display, now, completed_at)
        if geometry is not None:
            checks[1]["evidence"]["physical_display_geometry"] = geometry
        try:
            document = _kiosk_document(display, desired, now, completed_at)
            if document is not None:
                checks[1]["evidence"]["browser_document"] = document
        except DENIED:
            checks[1]["evidence"]["browser_document_state"] = "INVALID"
    return checks


def _isolated_identity(domain, row, credentials, *, client_id, boot, version, now, completed_at, approved):
    """Report only server-stamped identity, never functional PASS evidence."""
    managed.require(approved is True and row is not None and len(credentials) == 1,
                    "Isolated domain identity missing")
    credential = credentials[0]
    managed.require(credential.client_id == client_id and credential.revoked_at is None
                    and row.client_id == client_id and row.observed_state == "online"
                    and _canonical_boot(boot) and row.boot_id == boot and row.agent_version == version,
                    "Isolated domain identity differs")
    stamp = row.updated_at if domain == "livestream" else row.reported_at
    managed.require(fresh(stamp, now, PRESENCE_TIMEOUT_SECONDS, not_before=completed_at)
                    and utc(stamp) >= utc(credential.created_at),
                    "Isolated domain status stale or precedes credential")
    if domain == "livestream":
        managed.require(credential.domain == "livestream"
                        and type(credential.token_version) is int and credential.token_version >= 1
                        and _mapping(row.status_payload).get(LIVESTREAM_STATUS_BINDING)
                        == livestream_status_binding(credential),
                        "Livestream report lacks exact current server credential binding")
        binding = "exact_active_credential_version"
    else:
        managed.require(row.schema_version == 1 and row.credential_id == credential.id,
                        "Isolated domain credential differs")
        binding = "exact_active_credential"
    _mapping(row.status_payload)
    return {"domain": domain, "state": "PASS", "status_reported_at": utc(stamp).isoformat(),
            "binding": binding, "functional_test_verified": False}


def _livestream_publication(row, generations, *, client_id, now, completed_at):
    """Observe real server-accepted manifest progress, not decoded video."""
    managed.require(len(generations) == 1, "Current generation absent or ambiguous")
    generation = generations[0]
    identity = generation.id
    managed.require(_canonical_boot(identity) and generation.client_id == client_id
                    and generation.state == "running" and generation.error_code is None
                    and fresh(generation.created_at, now, float("inf"), not_before=completed_at)
                    and utc(generation.created_at) <= utc(generation.started_at) <= utc(now)
                    and fresh(generation.last_manifest_at, now, 45, not_before=generation.created_at)
                    and fresh(generation.last_upload_at, now, 45, not_before=generation.last_manifest_at)
                    and _count(generation.last_sequence), "Generation media evidence incomplete")
    payload = _mapping(row.status_payload)
    producer, uploader = _mapping(payload.get("producer")), _mapping(payload.get("uploader"))
    first, last = uploader.get("manifest_first_sequence"), uploader.get("manifest_last_sequence")
    managed.require(producer.get("state") == "running" and producer.get("generation_id") == identity
                    and uploader.get("state") == "uploading"
                    and uploader.get("manifest_generation_id") == identity
                    and _count(first) and _count(last) and first < last <= generation.last_sequence,
                    "Producer and uploader do not corroborate published media")
    return {"state": "OBSERVED", "generation_id": identity,
            "manifest_reported_at": utc(generation.last_manifest_at).isoformat(),
            "observed_sequence_range": [first, last],
            "actual_browser_frames_verified": False, "native_proportions_verified": False}


def _observe_isolated_domains(session, client_id, policy, now, completed_at, boot):
    result = []
    for domain, status_model, credential_model, client_model in (
        ("livestream", LivestreamV2AgentStatus, LivestreamV2Credential, None),
        ("remote_desktop", RemoteDesktopAgentStatus, RemoteDesktopCredential, RemoteDesktopClient),
        ("terminal", TerminalAgentStatus, TerminalCredential, TerminalClient),
    ):
        try:
            approved = True
            if client_model is not None:
                client = session.get(client_model, client_id)
                approved = client is not None and client.status == "approved"
            row = session.exec(select(status_model).where(status_model.client_id == client_id)).one_or_none()
            credentials = session.exec(select(credential_model).where(
                credential_model.client_id == client_id, credential_model.revoked_at.is_(None)
            ).limit(2)).all()
            evidence = _isolated_identity(domain, row, credentials, client_id=client_id,
                boot=boot, version=policy.target["target_version"], now=now,
                completed_at=completed_at, approved=approved)
            if domain == "livestream":
                generations = session.exec(select(LivestreamV2Generation).where(
                    LivestreamV2Generation.client_id == client_id,
                    LivestreamV2Generation.state.in_(("starting", "running", "stopping")),
                ).limit(2)).all()
                try:
                    evidence["media_publication"] = _livestream_publication(row, generations,
                        client_id=client_id, now=now, completed_at=completed_at)
                except DENIED:
                    evidence["media_publication"] = {"state": "NOT_OBSERVED",
                        "actual_browser_frames_verified": False, "native_proportions_verified": False}
            result.append(evidence)
        except DENIED:
            result.append({"domain": domain, "state": "FAIL", "functional_test_verified": False})
    return result


def observe_live_runtime(session, client_id, policy, now):
    """Use existing credential-bound presence and desired configuration only."""
    try:
        client = session.get(Client, client_id)
        managed.require(client is not None and client.deleted_at is None and client.status == "approved",
                        "Approved test client missing")
        # No successful-looking old payload can substitute for the current
        # exact target installation. Demand fresh durable snapshots after the
        # latest completed deployment, not just ephemeral presence renewals.
        managed.require_physical_target(session, client_id, policy)
        latest = managed.latest_order(session, client_id)
        managed.require(latest is not None and latest.completed_at is not None,
                        "Completed deployment missing")
        # The API process has ephemeral heartbeats unavailable to the independent
        # qualification subprocess. Both must evaluate the same credential-bound
        # durable samples at the same observation instant.
        presence = load_client_presence(session, client, now=now, durable_only=True)
        desired = session.get(DisplayDesiredConfiguration, client_id)
        checks = evaluate_live_runtime(presence, policy, desired, now, latest.completed_at)
        # Keep the canonical 32-check inventory. Expand the existing same-boot
        # gate rather than conflating isolated agents with functional tests.
        if checks[0]["state"] == "PASS":
            isolated = _observe_isolated_domains(session, client_id, policy, now,
                latest.completed_at, checks[0]["evidence"]["boot_id"])
            evidence = checks[0]["evidence"]
            evidence["isolated_domains"] = isolated
            evidence["domains"].extend(row["domain"] for row in isolated if row["state"] == "PASS")
            if any(row["state"] != "PASS" for row in isolated):
                checks[0]["state"] = "FAIL"
        return checks
    except DENIED:
        return [{"check": name, "state": "NOT_OBSERVED", "source": "authenticated_live_runtime"}
                for name in CHECKS]
