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
from service1.livestream_v2_models import LivestreamV2AgentStatus, LivestreamV2Credential
from service1.remote_desktop_v2_models import (
    RemoteDesktopAgentStatus, RemoteDesktopClient, RemoteDesktopCredential,
)
from service1.terminal_v2_models import TerminalAgentStatus, TerminalClient, TerminalCredential

CHECKS = (
    "live_domains_same_boot",
    "live_kiosk_runtime_and_fullscreen",
    "live_kiosk_lockdown",
    "live_critical_services",
    "live_network_and_time",
    "live_display_configuration",
    "live_update_inventory",
)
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


def _kiosk(display, now):
    runtime = _mapping(display.get("runtime"))
    fullscreen_at = runtime.get("browser_fullscreen_updated_at")
    managed.require(type(fullscreen_at) in (float, int) and math.isfinite(fullscreen_at)
                    and abs(fullscreen_at) < 253402300799, "Fullscreen timestamp missing")
    measured = datetime.fromtimestamp(fullscreen_at, timezone.utc)
    managed.require(runtime.get("schema_version") == 1
                    and runtime.get("state") == "running"
                    and runtime.get("browser_requested") is True
                    and _positive(runtime.get("browser_pid"))
                    and runtime.get("browser_fullscreen") == "fullscreen"
                    and fresh(measured, now, MAX_FULLSCREEN_AGE_SECONDS,
                              skew=MAX_CLOCK_SKEW_SECONDS),
                    "Running fullscreen kiosk not observed")
    return {"reported_running": True, "fullscreen_measurement_at": measured.isoformat(),
            "actual_screen_content_verified": False}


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
    return [identity] + [_check(name, verify) for name, verify in zip(CHECKS[1:], verifiers, strict=True)]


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
        # The existing Livestream status endpoint authenticates the credential,
        # but its durable row does not store credential_id. Do not overstate
        # exact credential binding in this legacy status model.
        managed.require(credential.domain == "livestream", "Wrong Livestream credential domain")
        binding = "authenticated_route_no_persisted_credential_id"
    else:
        managed.require(row.schema_version == 1 and row.credential_id == credential.id,
                        "Isolated domain credential differs")
        binding = "exact_active_credential"
    _mapping(row.status_payload)
    return {"domain": domain, "state": "PASS", "status_reported_at": utc(stamp).isoformat(),
            "binding": binding, "functional_test_verified": False}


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
            result.append(_isolated_identity(domain, row, credentials, client_id=client_id,
                boot=boot, version=policy.target["target_version"], now=now,
                completed_at=completed_at, approved=approved))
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
        presence = load_client_presence(session, client, now=now)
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
