"""Read-only canonical host telemetry agent. It cannot claim commands or control services."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import socket
import subprocess
import time
from typing import Any

from .atomic import atomic_write_json
from .config import DomainCredential
from .constants import Domain, SHARED_DOMAIN_STATUS_REPORT_INTERVAL_SECONDS
from .logging_utils import configure_logging
from .net import DomainTransport, backoff_seconds
from .power_lifecycle import PowerLifecycleError, collect_completed_local_power_event
from .status import boot_id as status_boot_id, report_status
from .update_maintenance import public_snapshot as update_maintenance_snapshot
from .release_public_status import public_snapshot as clientflow_release_snapshot
from .local_control_room_agent import CAPABILITY as LOCAL_CONTROL_CAPABILITY, capability as local_control_capability, Scheduler as LocalControlScheduler

ACTIVE_SYSTEMD_ROOT = Path("/opt/clientflow/active/client-runtime/systemd")
SYS_CLASS_NET = Path("/sys/class/net")
PUBLIC_IDENTITY_PATH = Path(os.getenv("CLIENTFLOW_STATUS_PUBLIC_IDENTITY_PATH", "/var/lib/clientflow/status/client-public.json"))
STATUS_SYNC_PATH = Path(os.getenv("CLIENTFLOW_STATUS_SYNC_PATH", "/var/lib/clientflow/status/last-success.json"))
DURABLE_STATUS_CHECKPOINT_SECONDS = 60.0


_STATUS_FINGERPRINT_VOLATILE_FIELDS = frozenset({
    # These values naturally change every collection and are persisted by the
    # bounded durable checkpoint instead of manufacturing a DB write every 15s.
    "uptime_seconds",
    "load_average",
    "memory_available_bytes",
    "disk_free_bytes",
    "diagnostics_updated_at",
    "client_time_utc",
})


def _status_change_fingerprint(payload: dict[str, Any], *, boot: str) -> str:
    """Hash operational state while excluding naturally volatile telemetry.

    Service/network/NTP/power/version changes still force an immediate durable
    status write. Clock, uptime, free-space and load telemetry are refreshed by
    the at-most-60-second durable checkpoint while the 15-second DB-free
    presence ping preserves online freshness.
    """
    stable_payload = {
        key: value
        for key, value in payload.items()
        if key not in _STATUS_FINGERPRINT_VOLATILE_FIELDS
    }
    material = {"boot_id": boot, "payload": stable_payload}
    return hashlib.sha256(
        json.dumps(
            material,
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
            default=str,
        ).encode("utf-8")
    ).hexdigest()


def _meminfo() -> dict[str, int]:
    values: dict[str, int] = {}
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            key, raw = line.split(":", 1)
            number = raw.strip().split()[0]
            values[key] = int(number) * 1024
    except (OSError, ValueError):
        return {}
    return values


def _uptime() -> float | None:
    try:
        return float(Path("/proc/uptime").read_text(encoding="utf-8").split()[0])
    except (OSError, ValueError, IndexError):
        return None


def _safe_run(command: list[str], *, timeout: int = 5) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=timeout,
            check=False,
            env={"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8"},
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def _ip_json(*args: str) -> list[dict[str, Any]]:
    result = _safe_run(["/usr/sbin/ip", "-j", *args])
    if result is None or result.returncode != 0:
        return []
    try:
        value = json.loads(result.stdout or "[]")
    except json.JSONDecodeError:
        return []
    return value if isinstance(value, list) else []


def _default_interface() -> str | None:
    for args in (("route", "show", "default"), ("-6", "route", "show", "default")):
        for row in _ip_json(*args):
            dev = str(row.get("dev") or "").strip()
            if dev:
                return dev
    return None


def _interface_type(name: str | None) -> str | None:
    if not name:
        return None
    if name.startswith(("wl", "wlan")):
        return "wifi"
    if name.startswith(("en", "eth")):
        return "lan"
    return "other"


def _interface_mac(name: str | None) -> str | None:
    if not name:
        return None
    try:
        value = (SYS_CLASS_NET / name / "address").read_text(encoding="ascii").strip().lower()
    except OSError:
        return None
    return value or None


def _interface_ip(name: str | None) -> str | None:
    if not name:
        return None
    rows = _ip_json("address", "show", "dev", name)
    for family in ("inet", "inet6"):
        for row in rows:
            for address in row.get("addr_info") or []:
                if address.get("family") != family or address.get("scope") != "global":
                    continue
                value = str(address.get("local") or "").strip()
                if value:
                    return value
    return None


def _first_interface(kind: str) -> str | None:
    try:
        names = sorted(path.name for path in SYS_CLASS_NET.iterdir())
    except OSError:
        return None
    return next((name for name in names if _interface_type(name) == kind), None)


def _network_status() -> dict[str, Any]:
    active = _default_interface()
    active_ip = _interface_ip(active)
    wifi = _first_interface("wifi")
    lan = _first_interface("lan")
    connected = bool(active and active_ip)
    return {
        "network_status": "ok" if connected else "no_network",
        "network_has_connection": connected,
        "active_network_type": _interface_type(active),
        "active_network_interface": active,
        "active_network_ip": active_ip,
        "active_network_mac": _interface_mac(active),
        "wifi_ip_address": _interface_ip(wifi),
        "wifi_mac_address": _interface_mac(wifi),
        "lan_ip_address": _interface_ip(lan),
        "lan_mac_address": _interface_mac(lan),
    }


def _time_status() -> dict[str, Any]:
    result = _safe_run(
        [
            "/usr/bin/timedatectl",
            "show",
            "--property=Timezone",
            "--property=NTP",
            "--property=NTPSynchronized",
            "--value",
        ]
    )
    lines = (result.stdout or "").splitlines() if result is not None and result.returncode == 0 else []

    def tri(value: str | None) -> bool | None:
        normalized = str(value or "").strip().lower()
        if normalized in {"yes", "true", "1"}:
            return True
        if normalized in {"no", "false", "0"}:
            return False
        return None

    return {
        "diagnostics_updated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "system_timezone": lines[0].strip() if len(lines) > 0 and lines[0].strip() else None,
        "ntp_enabled": tri(lines[1] if len(lines) > 1 else None),
        "ntp_synchronized": tri(lines[2] if len(lines) > 2 else None),
        "client_time_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    }


def _parse_service_properties(output: str, units: set[str]) -> dict[str, str]:
    """Accept only explicit, named observations; never infer states by position."""
    states: dict[str, str] = {}
    seen: set[str] = set()
    ambiguous: set[str] = set()
    for block in output.strip().split("\n\n"):
        fields: dict[str, str] = {}
        duplicate_key = False
        for line in block.splitlines():
            key, separator, value = line.partition("=")
            if not separator:
                continue
            if key in fields:
                duplicate_key = True
                if key == "Id" and value in units:
                    ambiguous.add(value)
            else:
                fields[key] = value
        unit = fields.get("Id", "")
        if unit not in units:
            continue
        if unit in seen or duplicate_key:
            ambiguous.add(unit)
        seen.add(unit)
        if duplicate_key:
            continue
        load = fields.get("LoadState")
        state = fields.get("ActiveState")
        if load == "not-found":
            state = "not-found"
        elif load in {"error", "bad-setting", "masked"}:
            state = "error"
        elif load != "loaded" or state not in {
            "active", "inactive", "failed", "activating", "deactivating",
            "reloading", "maintenance", "refreshing",
        }:
            continue
        states[unit] = state
    return {unit: state for unit, state in states.items() if unit not in ambiguous}


def _service_status() -> dict[str, str]:
    try:
        units = sorted(
            path.name
            for path in ACTIVE_SYSTEMD_ROOT.iterdir()
            if path.is_file()
            and path.suffix in {".service", ".socket", ".target", ".timer"}
            and "@." not in path.name
            and not any(char in path.name for char in "*?[")
        )
    except OSError:
        return {}
    if not units:
        return {}
    # Templates are definitions, not running instances. Query concrete names
    # once, and correlate the response by Id rather than line count/order.
    # systemctl may return nonzero for individual units while supplying valid
    # properties for others. A missing record stays unknown, not failed.
    result = _safe_run(
        ["/usr/bin/systemctl", "show", "--all", "--property=Id",
         "--property=LoadState", "--property=ActiveState", "--", *units],
        timeout=15,
    )
    if result is None:
        return {}
    return _parse_service_properties(result.stdout or "", set(units))


def _ubuntu_version() -> str | None:
    try:
        values = {}
        for line in Path("/etc/os-release").read_text(encoding="utf-8").splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                values[key] = value.strip().strip('"')
    except OSError:
        return None
    return values.get("PRETTY_NAME") or values.get("VERSION_ID")


_CHROME_DEB_VERSION = re.compile(r"[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}-[1-9][0-9]{0,5}")


def _chrome_package_status(release_root: Path = Path("/opt/clientflow/active")) -> dict[str, Any]:
    """Read package inventory against the active release's local lock, not upstream."""
    target = installed = None
    try:
        root = release_root.resolve(strict=True)
        path = root / "runtime-inputs/platform/runtime-platform-inputs.lock.json"
        with path.open("rb") as handle:
            raw = handle.read(65537)
        if len(raw) > 65536:
            raise ValueError("Oversized platform lock")
        lock = json.loads(raw)
        rows = lock.get("platform_artifacts")
        if (lock.get("schema_version") == 1 and isinstance(rows, list) and len(rows) == 1
                and isinstance(rows[0], dict) and rows[0].get("package") == "google-chrome-stable"
                and rows[0].get("architecture") == "amd64"):
            version = rows[0].get("version")
            if (isinstance(version, str) and _CHROME_DEB_VERSION.fullmatch(version)
                    and rows[0].get("file") == f"google-chrome-stable_{version}_amd64.deb"
                    and isinstance(rows[0].get("sha256"), str)
                    and re.fullmatch(r"[a-f0-9]{64}", rows[0]["sha256"])):
                target = version
    except (OSError, ValueError, TypeError, AttributeError):
        root = None
    result = _safe_run(["/usr/bin/dpkg-query", "-W", "-f=${Status}\t${Version}\t${Architecture}",
                        "google-chrome-stable"], timeout=5)
    if result is not None and result.returncode == 0:
        fields = (result.stdout or "").strip().split("\t")
        if (len(fields) == 3 and fields[0] == "install ok installed" and fields[2] == "amd64"
                and _CHROME_DEB_VERSION.fullmatch(fields[1])):
            installed = fields[1]
    try:
        if root is None or release_root.resolve(strict=True) != root:
            target = None
    except OSError:
        target = None
    return {"schema_version": 1, "installed_version": installed, "active_lock_version": target}


def collect_host_status() -> dict[str, Any]:
    disk = shutil.disk_usage("/")
    memory = _meminfo()
    load = os.getloadavg() if hasattr(os, "getloadavg") else (None, None, None)
    payload: dict[str, Any] = {
        "hostname": socket.gethostname(),
        "kernel": platform.release(),
        "architecture": platform.machine(),
        "ubuntu_version": _ubuntu_version(),
        "chrome_package": _chrome_package_status(),
        LOCAL_CONTROL_CAPABILITY: local_control_capability(),
        "uptime_seconds": _uptime(),
        "load_average": list(load),
        "memory_total_bytes": memory.get("MemTotal"),
        "memory_available_bytes": memory.get("MemAvailable"),
        "disk_total_bytes": disk.total,
        "disk_free_bytes": disk.free,
        "services": _service_status(),
    }
    payload.update(_network_status())
    payload.update(_time_status())
    os_maintenance = update_maintenance_snapshot()
    release_maintenance = clientflow_release_snapshot()
    # One existing heartbeat/read-time status projection: no additional DB
    # columns, polling, or separate ClientFlow agent calls. Never claim success
    # if two different update authorities appear active on the same host.
    if (os_maintenance and os_maintenance.get("active")
            and release_maintenance and release_maintenance.get("active")):
        payload["update_maintenance"] = {
            "schema_version": 1, "action": "system", "phase": "recovery_required",
            "active": True,
            "message": "Samtidige system- og ClientFlow-opdateringsstatusser kræver kontrol",
        }
    elif os_maintenance and os_maintenance.get("active"):
        payload["update_maintenance"] = os_maintenance
    else:
        payload["update_maintenance"] = release_maintenance or os_maintenance
    try:
        local_power_event = collect_completed_local_power_event()
    except PowerLifecycleError as exc:
        payload["local_power_event_status"] = f"error:{exc}"
    else:
        payload["local_power_event_status"] = "reported" if local_power_event is not None else "idle"
        if local_power_event is not None:
            payload["local_power_event"] = local_power_event
    return payload


def sync_public_identity(
    response: dict[str, Any],
    *,
    client_id: int,
    path: Path = PUBLIC_IDENTITY_PATH,
) -> bool:
    identity = response.get("client_identity") if isinstance(response, dict) else None
    if not isinstance(identity, dict):
        return False
    try:
        schema_version = int(identity.get("schema_version"))
        observed_client_id = int(identity.get("client_id"))
    except (TypeError, ValueError) as exc:
        raise RuntimeError("Backend client_identity har ugyldig schema/client_id") from exc
    if schema_version != 1 or observed_client_id != int(client_id):
        raise RuntimeError("Backend client_identity matcher ikke status credential")
    name = str(identity.get("name") or "").strip()
    locality_raw = identity.get("locality")
    locality = str(locality_raw).strip() if locality_raw is not None else None
    locality = locality or None
    if not name or len(name) > 200 or (locality is not None and len(locality) > 200):
        raise RuntimeError("Backend client_identity har ugyldig navn/lokation")
    atomic_write_json(
        path,
        {
            "schema_version": 1,
            "client_id": observed_client_id,
            "name": name,
            "locality": locality,
        },
        mode=0o644,
    )
    return True


def record_backend_sync_success(
    *,
    client_id: int,
    path: Path = STATUS_SYNC_PATH,
    now: float | None = None,
) -> None:
    """Publish a non-secret local timestamp after a successful status round trip."""
    atomic_write_json(
        path,
        {
            "schema_version": 1,
            "client_id": int(client_id),
            "updated_at": time.time() if now is None else float(now),
        },
        mode=0o644,
    )


def main() -> int:
    logger = configure_logging("clientflow.status")
    credential = DomainCredential.load(Domain.STATUS)
    transport = DomainTransport(credential)
    local_control = LocalControlScheduler(transport)
    attempt = 0
    last_full_at = 0.0
    last_digest: str | None = None
    while True:
        try:
            payload = collect_host_status()
            digest = _status_change_fingerprint(payload, boot=status_boot_id())
            now_mono = time.monotonic()
            full_checkpoint = (
                last_digest != digest
                or now_mono - last_full_at >= DURABLE_STATUS_CHECKPOINT_SECONDS
            )
            if full_checkpoint:
                response = report_status(transport, observed_state="online", payload=payload)
                sync_public_identity(response, client_id=credential.client_id)
                last_full_at = now_mono
                last_digest = digest
            else:
                response = transport.json_request(
                    "POST",
                    f"/api/status-agent/clients/{credential.client_id}/presence",
                    json_body={},
                    timeout=15,
                )
            record_backend_sync_success(client_id=credential.client_id)
            # Never block the normal 15s heartbeat on the local browser.
            if payload.get(LOCAL_CONTROL_CAPABILITY) == 1:
                ready = False
                if isinstance(response, dict):
                    if "control_room_qualification_ready" not in response:
                        ready = None  # Older backend only.
                    else:
                        ready = response["control_room_qualification_ready"] is True
                local_control.maybe_start(ready=ready, full_checkpoint=full_checkpoint)
            attempt = 0
            time.sleep(SHARED_DOMAIN_STATUS_REPORT_INTERVAL_SECONDS)
        except KeyboardInterrupt:
            return 0
        except Exception:
            logger.exception("status_report_failed")
            time.sleep(backoff_seconds(attempt))
            attempt += 1
