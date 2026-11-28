"""Canonical, deployment-bundled ClientFlow release catalog helpers.

The runtime reads the same single-release policy bundled with the backend so
Control Room and clients share one canonical release contract.
"""
from __future__ import annotations

import hashlib
import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from .clientflow_release_security_policy import require_centrally_eligible_release

from .clientflow_release_artifacts import (
    ClientFlowReleaseArtifactError,
    inspect_published_fresh_install_artifact,
    inspect_published_release_artifact,
)

CATALOG_PATH = Path(__file__).with_name("clientflow_release_catalog.json")
SELECTABLE_STATUSES = {"stable", "supported"}

# 1.3.10/1211 predates the runtime-quiesce + durable activation/reboot-safe
# transaction contract. Immutable releases cannot be retrofitted, so any
# later canonical release must refuse pre-1.3.11 in-place update sources.
# Fresh installation is unaffected by this compatibility boundary.
SAFE_IN_PLACE_UPDATE_BASELINE_VERSION = "1.3.11"
SAFE_IN_PLACE_UPDATE_BASELINE_SEQUENCE = 1212
KNOWN_STATUSES = SELECTABLE_STATUSES | {"deprecated", "blocked"}


class ClientFlowCatalogError(RuntimeError):
    pass


def _version_tuple(value: str) -> tuple[int, ...]:
    raw = str(value or "").strip().lstrip("vV")
    try:
        parts = tuple(int(part) for part in raw.split("."))
    except (TypeError, ValueError) as exc:
        raise ClientFlowCatalogError(f"Ugyldig ClientFlow-version: {value!r}") from exc
    if not parts or any(part < 0 for part in parts):
        raise ClientFlowCatalogError(f"Ugyldig ClientFlow-version: {value!r}")
    return parts


def compare_versions(left: str, right: str) -> int:
    a = list(_version_tuple(left))
    b = list(_version_tuple(right))
    width = max(len(a), len(b))
    a.extend([0] * (width - len(a)))
    b.extend([0] * (width - len(b)))
    return (a > b) - (a < b)


def _ubuntu_version_tuple(value: str | None) -> tuple[int, int] | None:
    match = re.search(r"(?<!\d)(\d{2})\.(\d{2})(?!\d)", str(value or ""))
    if not match:
        return None
    return int(match.group(1)), int(match.group(2))


def _release_supports_ubuntu(release: dict[str, Any], ubuntu_version: str | None) -> bool:
    actual = _ubuntu_version_tuple(ubuntu_version)
    if actual is None:
        return True

    policy = release.get("ubuntu_compatibility") or {}
    if policy:
        if policy.get("policy") != "ubuntu-desktop-lts-minimum":
            raise ClientFlowCatalogError("Ukendt Ubuntu-kompatibilitetspolitik")
        minimum = _ubuntu_version_tuple(str(policy.get("minimum_lts_version") or ""))
        if minimum is None or minimum[1] != 4:
            raise ClientFlowCatalogError("Ubuntu-kompatibilitetspolitikken mangler gyldig minimum_lts_version")
        year, month = actual
        min_year, _ = minimum
        return month == 4 and year >= min_year and (year - min_year) % 2 == 0

    exact = [
        _ubuntu_version_tuple(str(value))
        for value in (release.get("ubuntu_versions") or [])
        if str(value).strip()
    ]
    return not exact or actual in exact


@lru_cache(maxsize=1)
def load_catalog() -> dict[str, Any]:
    try:
        raw = CATALOG_PATH.read_bytes()
        data = json.loads(raw.decode("utf-8"))
    except Exception as exc:  # pragma: no cover - deployment contract catches this
        raise ClientFlowCatalogError("ClientFlow-versionskataloget kunne ikke læses") from exc

    if data.get("manifest_schema") != 4 or data.get("channel") != "canonical-release-catalog":
        raise ClientFlowCatalogError("ClientFlow-versionskataloget har forkert schema/kanal")
    if not isinstance(data.get("catalog_sequence"), int) or data["catalog_sequence"] <= 0:
        raise ClientFlowCatalogError("ClientFlow-versionskataloget mangler catalog_sequence")
    releases = data.get("releases")
    if not isinstance(releases, list) or not releases:
        raise ClientFlowCatalogError("ClientFlow-versionskataloget er tomt")

    versions: set[str] = set()
    for release in releases:
        version = str(release.get("version") or "").strip()
        status = str(release.get("status") or "").strip().lower()
        _version_tuple(version)
        if version in versions:
            raise ClientFlowCatalogError(f"Dubleret ClientFlow-version i kataloget: {version}")
        versions.add(version)
        if status not in KNOWN_STATUSES:
            raise ClientFlowCatalogError(f"Ukendt release-status for {version}: {status}")
        release_id = str(release.get("release_id") or release.get("revision") or "").strip()
        if not re.fullmatch(r"clientflow-\d+\.\d+\.\d+-seq-[1-9]\d*", release_id):
            raise ClientFlowCatalogError(f"Ugyldigt release_id for {version}")
        try:
            sequence = int(release.get("release_sequence"))
        except (TypeError, ValueError) as exc:
            raise ClientFlowCatalogError(f"Ugyldig release_sequence for {version}") from exc
        if release_id != f"clientflow-{version}-seq-{sequence}":
            raise ClientFlowCatalogError(f"release_id/version/release_sequence matcher ikke for {version}")
        if release.get("artifact_type") != "runtime_release":
            raise ClientFlowCatalogError(f"Ugyldig artifact_type for {version}")
        install_modes = release.get("install_modes")
        allowed_install_modes = {"fresh_install", "in_place_update"}
        if (
            not isinstance(install_modes, list)
            or not install_modes
            or any(mode not in allowed_install_modes for mode in install_modes)
        ):
            raise ClientFlowCatalogError(f"Release {version} har ugyldige install_modes")
        if release.get("update_allowed") is True and "in_place_update" not in install_modes:
            raise ClientFlowCatalogError(
                f"Release {version} må ikke have update_allowed uden in_place_update"
            )
        if "in_place_update" in install_modes and sequence >= SAFE_IN_PLACE_UPDATE_BASELINE_SEQUENCE:
            minimum_current = str(release.get("min_current_version") or "").strip().lstrip("vV")
            if (
                not minimum_current
                or compare_versions(minimum_current, SAFE_IN_PLACE_UPDATE_BASELINE_VERSION) < 0
            ):
                raise ClientFlowCatalogError(
                    f"Release {version} må ikke opdatere fra før den sikre ClientFlow "
                    f"{SAFE_IN_PLACE_UPDATE_BASELINE_VERSION}-baseline"
                )
        policy = release.get("ubuntu_compatibility") or {}
        if policy:
            if policy.get("policy") != "ubuntu-desktop-lts-minimum":
                raise ClientFlowCatalogError(f"Ukendt Ubuntu-kompatibilitetspolitik for {version}")
            minimum = _ubuntu_version_tuple(str(policy.get("minimum_lts_version") or ""))
            if minimum is None or minimum[1] != 4:
                raise ClientFlowCatalogError(f"Ugyldig minimum_lts_version for {version}")
            if policy.get("requires_platform_preflight") is not True:
                raise ClientFlowCatalogError(f"Ubuntu LTS-politikken kræver platformspreflight for {version}")

    # 1244+ selector policy is explicit and strictly bounded by this runtime
    # validator; immutable client/VERSION alone cannot authorize a release.
    # The current reset is a fresh-only exception, not a generic update permit.
    if data["catalog_sequence"] == 1251:
        from .clientflow_closed_standard_1251 import validate_closed_standard_catalog
        try:
            validate_closed_standard_catalog(data, source_sha256=hashlib.sha256(raw).hexdigest())
        except ValueError as exc:
            raise ClientFlowCatalogError(str(exc)) from exc
    elif data["catalog_sequence"] >= 1252:
        from .clientflow_managed_release_registry import load_registry, validate_closed_managed_catalog
        try:
            validate_closed_managed_catalog(load_registry(), data)
        except (ValueError, RuntimeError, OSError) as exc:
            raise ClientFlowCatalogError(str(exc)) from exc
        # Explicit closed catalog: no default fresh install. All update authority
        # resides in the separate release-pinned managed order endpoint.
        return data
    elif data["catalog_sequence"] >= 1250:
        # A new baseline is a catalog shape, NOT physical acceptance or a
        # deployment grant. Future successors require a separately reviewed
        # retention/rollback contract rather than falling through legacy gates.
        from .clientflow_standard_release import StandardReleaseDenied, validate_baseline_catalog
        try:
            validate_baseline_catalog(data)
        except StandardReleaseDenied as exc:
            raise ClientFlowCatalogError(str(exc)) from exc

    if 1244 <= data["catalog_sequence"] < 1250:
        policy = data.get("retention_policy")
        if not isinstance(policy, dict) or (
            policy.get("max_selectable_versions") != 3
            or policy.get("max_installable_versions") != 1
            or policy.get("keep_blocked_metadata") is not False
        ):
            raise ClientFlowCatalogError("1244+ katalog kræver en sikker tre-release-politik")
        if not 1 <= len(releases) <= 3:
            raise ClientFlowCatalogError("1244+ katalog må højst indeholde tre gældende releases")
        sequences = [item["release_sequence"] for item in releases]
        if (
            any(type(seq) is not int or seq < 1244 for seq in sequences)
            or sequences != sorted(set(sequences))
            or sequences[-1] != data["catalog_sequence"]
        ):
            raise ClientFlowCatalogError("1244+ katalog indeholder historiske eller forkert sorterede releases")
        if any(
            str(item.get("status") or "").lower() not in SELECTABLE_STATUSES
            or (item.get("installable") is not True and item.get("update_allowed") is not True)
            for item in releases
        ):
            raise ClientFlowCatalogError("1244+ katalog indeholder en ikke-valgbar release")
        if sum(item.get("installable") is True for item in releases) != 1:
            raise ClientFlowCatalogError("1244+ katalog må kun have én fresh-install standard")
        if any(
            item.get("rollback_allowed") is not False
            or item.get("requires_explicit_downgrade") is not False
            for item in releases
        ):
            raise ClientFlowCatalogError("1244+ katalog må ikke autorisere manuel rollback eller downgrade")
        newest = releases[-1]
        if data["catalog_sequence"] == 1244 and not (
            len(releases) == 1
            and newest.get("version") == "1.3.43"
            and newest.get("release_sequence") == 1244
            and newest.get("release_id") == "clientflow-1.3.43-seq-1244"
            and newest.get("install_modes") == ["fresh_install"]
            and newest.get("update_allowed") is False
        ):
            raise ClientFlowCatalogError("1244 reset skal alene indeholde fresh-only 1.3.43 uden update")
        # A separately authorized 1245 *update-only* pilot is the sole
        # exception to newest-only fresh-install selection. Keep 1244 as the
        # exact fresh-install default; require both entries and block any
        # broader rollout, rollback, source downgrade or new default.
        if data["catalog_sequence"] == 1245 and newest.get("status") == "supported":
            baseline = releases[0] if len(releases) == 2 else {}
            if not (
                len(releases) == 2
                and data.get("latest_stable") == "1.3.43"
                and data.get("default_install_version") == "1.3.43"
                and baseline.get("version") == "1.3.43"
                and baseline.get("release_id") == "clientflow-1.3.43-seq-1244"
                and baseline.get("status") == "stable"
                and baseline.get("installable") is True
                and baseline.get("update_allowed") is False
                and baseline.get("install_modes") == ["fresh_install"]
                and newest.get("version") == "1.3.44"
                and newest.get("release_id") == "clientflow-1.3.44-seq-1245"
                and newest.get("status") == "supported"
                and newest.get("installable") is False
                and newest.get("update_allowed") is True
                and newest.get("install_modes") == ["in_place_update"]
                and newest.get("min_current_version") == "1.3.43"
                and newest.get("max_current_version") == "1.3.43"
                and newest.get("requires_reboot") is True
            ):
                raise ClientFlowCatalogError("1245-katalog må kun tilføje en eksakt update-only pilot til 1244")
        # Stable promotion of the exact same 1245 release is a *different*,
        # separately reviewed catalog transition. Only one stable, fresh-install
        # target may remain active, and it must serve both installation paths.
        # The previous 1244 TAR stays in immutable store for recovery, not as an
        # alternative selectable catalog release.
        elif data["catalog_sequence"] == 1245 and newest.get("status") == "stable":
            if not (
                len(releases) == 1
                and newest.get("version") == "1.3.44"
                and newest.get("release_id") == "clientflow-1.3.44-seq-1245"
                and newest.get("install_modes") == ["fresh_install", "in_place_update"]
                and newest.get("installable") is True
                and newest.get("update_allowed") is True
                and newest.get("min_current_version") == "1.3.43"
                and newest.get("max_current_version") == "1.3.43"
                and newest.get("requires_reboot") is True
            ):
                raise ClientFlowCatalogError(
                    "1245 stabil kræver én fælles release til nyinstallation og kontrolleret opdatering"
                )
        # A 1246 pilot is UPDATE-ONLY while the already approved 1245 remains
        # the sole stable/fresh-install target. Never silently promote 1246 to
        # default installation or permit broad rollout via a catalog file.
        elif data["catalog_sequence"] == 1246 and newest.get("status") == "supported":
            baseline = releases[0] if len(releases) == 2 else {}
            if not (
                len(releases) == 2
                and data.get("latest_stable") == "1.3.44"
                and data.get("default_install_version") == "1.3.44"
                and baseline.get("version") == "1.3.44"
                and baseline.get("release_id") == "clientflow-1.3.44-seq-1245"
                and baseline.get("release_sequence") == 1245
                and baseline.get("status") == "stable"
                and baseline.get("installable") is True
                and baseline.get("update_allowed") is True
                and baseline.get("install_modes") == ["fresh_install", "in_place_update"]
                and baseline.get("rollback_allowed") is False
                and newest.get("version") == "1.3.45"
                and newest.get("release_id") == "clientflow-1.3.45-seq-1246"
                and newest.get("release_sequence") == 1246
                and newest.get("status") == "supported"
                and newest.get("installable") is False
                and newest.get("update_allowed") is True
                and newest.get("install_modes") == ["in_place_update"]
                and newest.get("min_current_version") == "1.3.43"
                and newest.get("max_current_version") == "1.3.44"
                and newest.get("requires_reboot") is True
            ):
                raise ClientFlowCatalogError(
                    "1246-katalog må alene tilføje en eksakt update-only pilot til stabil 1245"
                )
        # 1247 is a strictly update-only *single-client* stage. Never turn it
        # into latest_stable, a fresh-install target or a fleet release.
        elif data["catalog_sequence"] == 1247 and newest.get("status") == "supported":
            first = releases[0] if len(releases) == 3 else {}
            previous = releases[1] if len(releases) == 3 else {}
            if not (
                len(releases) == 3
                and data.get("latest_stable") == "1.3.44"
                and data.get("default_install_version") == "1.3.44"
                and first.get("release_id") == "clientflow-1.3.44-seq-1245"
                and first.get("status") == "stable"
                and first.get("installable") is True
                and first.get("install_modes") == ["fresh_install", "in_place_update"]
                and previous.get("release_id") == "clientflow-1.3.45-seq-1246"
                and previous.get("status") == "supported"
                and previous.get("installable") is False
                and previous.get("install_modes") == ["in_place_update"]
                and newest.get("release_id") == "clientflow-1.3.46-seq-1247"
                and newest.get("release_sequence") == 1247
                and newest.get("installable") is False
                and newest.get("update_allowed") is True
                and newest.get("install_modes") == ["in_place_update"]
                and newest.get("min_current_version") == "1.3.45"
                and newest.get("max_current_version") == "1.3.45"
                and newest.get("requires_reboot") is True
            ):
                raise ClientFlowCatalogError("1247 skal være eksakt 1246→1247 Viborg1 update-only")
        # 1248 may be a third selectable entry only by replacing the historical
        # 1246 selector with its still-active 1247 source. The signed 1246 TAR
        # remains in Render's immutable store, never deleted by catalog changes.
        elif data["catalog_sequence"] == 1248 and newest.get("status") == "supported":
            if not (
                len(releases) == 3
                and data.get("latest_stable") == "1.3.44"
                and data.get("default_install_version") == "1.3.44"
                and [item.get("release_id") for item in releases] == [
                    "clientflow-1.3.44-seq-1245",
                    "clientflow-1.3.46-seq-1247",
                    "clientflow-1.3.47-seq-1248",
                ]
                and releases[0].get("status") == "stable"
                and releases[0].get("installable") is True
                and releases[0].get("install_modes") == ["fresh_install", "in_place_update"]
                and releases[1].get("status") == "supported"
                and releases[1].get("installable") is False
                and releases[1].get("install_modes") == ["in_place_update"]
                and newest.get("release_sequence") == 1248
                and newest.get("installable") is False
                and newest.get("update_allowed") is True
                and newest.get("install_modes") == ["in_place_update"]
                and newest.get("min_current_version") == "1.3.46"
                and newest.get("max_current_version") == "1.3.46"
                and newest.get("requires_reboot") is True
            ):
                raise ClientFlowCatalogError("1248 must be exact 1247->1248 Viborg1 update-only")
        elif (
            data.get("latest_stable") != newest.get("version")
            or data.get("default_install_version") != newest.get("version")
            or newest.get("status") != "stable"
            or newest.get("installable") is not True
            or "fresh_install" not in newest.get("install_modes", [])
        ):
            raise ClientFlowCatalogError("1244+ katalog skal bruge seneste release som stable/fresh-install")

    # A generic two-record shape alone is not sufficient proof of an approved
    # pilot. The entire live 1246 source must match the immutable, GitHub-
    # reviewed stage and independently pinned artifact approval lock.
    if data["catalog_sequence"] == 1246:
        from .clientflow_release_pilot_stage_1246 import (
            PilotStageDenied, validated_catalog_mode,
        )
        from .clientflow_pilot_1246 import ClientFlowPilot1246Denied
        try:
            if validated_catalog_mode(active_catalog=data) != "update_only_1246_pilot_catalog":
                raise ClientFlowCatalogError("Kun det eksakte 1246-pilotkatalog accepteres")
        except (PilotStageDenied, ClientFlowPilot1246Denied) as exc:
            raise ClientFlowCatalogError("1246-katalogets godkendte autoritet kan ikke verificeres") from exc

    if data["catalog_sequence"] == 1247:
        from .clientflow_release_pilot_stage_1247 import (
            PilotStage1247Denied, validated_catalog_mode_1247,
        )
        from .clientflow_pilot_1247 import ClientFlowPilot1247Denied
        try:
            validated_catalog_mode_1247(active_catalog=data)
        except (PilotStage1247Denied, ClientFlowPilot1247Denied) as exc:
            raise ClientFlowCatalogError("1247-kataloget mangler præcist godkendt kildeautoritet") from exc

    if data["catalog_sequence"] == 1248:
        from .clientflow_release_pilot_stage_1248 import (
            PilotStage1248Denied, validated_catalog_mode_1248,
        )
        from .clientflow_pilot_1248 import ClientFlowPilot1248Denied
        try:
            validated_catalog_mode_1248(active_catalog=data)
        except (PilotStage1248Denied, ClientFlowPilot1248Denied) as exc:
            raise ClientFlowCatalogError("1248 catalog lacks exact approved source authority") from exc

    if data["catalog_sequence"] >= 1244 and sum(
        item.get("status") == "stable" for item in releases
    ) != 1:
        raise ClientFlowCatalogError("1244+ katalog kræver præcis én stabil release")
    if data["catalog_sequence"] >= 1244 and data.get("latest_stable") != data.get("default_install_version"):
        raise ClientFlowCatalogError("Nyeste stabile release og nyinstallationsstandard skal være identiske")

    latest = str(data.get("latest_stable") or "").strip()
    latest_release = next((item for item in releases if item.get("version") == latest), None)
    if not latest_release or latest_release.get("status") != "stable":
        raise ClientFlowCatalogError("latest_stable peger ikke på en stabil release")

    default_install = str(data.get("default_install_version") or "").strip()
    if not default_install:
        raise ClientFlowCatalogError("ClientFlow-versionskataloget mangler default_install_version")
    default_release = next((item for item in releases if item.get("version") == default_install), None)
    if default_release is None:
        raise ClientFlowCatalogError("default_install_version findes ikke i releasekataloget")
    default_status = str(default_release.get("status") or "").strip().lower()
    default_modes = default_release.get("install_modes") or []
    if (
        default_status not in SELECTABLE_STATUSES
        or default_release.get("installable") is not True
        or "fresh_install" not in default_modes
    ):
        raise ClientFlowCatalogError("default_install_version peger ikke på en installérbar fresh-install release")
    return data


def resolve_release(requested_version: str | None) -> dict[str, Any]:
    catalog = load_catalog()
    requested = str(requested_version or "").strip()
    if requested.lower() in {"", "latest", "stable"}:
        raise ClientFlowCatalogError(
            "ClientFlow deployment kræver en konkret katalogversion; implicit latest/stable er ikke tilladt"
        )
    version = requested.lstrip("vV")
    release = next((item for item in catalog["releases"] if item.get("version") == version), None)
    if release is None:
        raise ClientFlowCatalogError(f"ClientFlow-version {version} findes ikke")
    require_centrally_eligible_release(
        release_id=str(release.get("release_id") or release.get("revision") or ""),
        release_sequence=release.get("release_sequence"),
    )
    status = str(release.get("status") or "").lower()
    if status not in SELECTABLE_STATUSES or release.get("update_allowed") is not True:
        reason = release.get("block_reason") or release.get("deprecation_reason") or "Versionen kan ikke installeres"
        raise ClientFlowCatalogError(str(reason))
    return dict(release)


def resolve_fresh_install_release() -> dict[str, Any]:
    """Resolve only the catalog's explicit canonical fresh-install target."""
    catalog = load_catalog()
    if catalog.get("managed_closed_standard") is True:
        raise ClientFlowCatalogError("Managed standard har ingen åben nyinstallation")
    version = str(catalog["default_install_version"]).strip()
    release = next((item for item in catalog["releases"] if item.get("version") == version), None)
    if release is None:
        raise ClientFlowCatalogError("Default fresh-install version findes ikke i releasekataloget")
    require_centrally_eligible_release(
        release_id=str(release.get("release_id") or release.get("revision") or ""),
        release_sequence=release.get("release_sequence"),
    )
    status = str(release.get("status") or "").lower()
    install_modes = release.get("install_modes") or []
    if (
        status not in SELECTABLE_STATUSES
        or release.get("installable") is not True
        or "fresh_install" not in install_modes
    ):
        reason = release.get("block_reason") or release.get("deprecation_reason") or "Versionen kan ikke fresh-installeres"
        raise ClientFlowCatalogError(str(reason))
    return dict(release)


def validate_release_compatibility(
    release: dict[str, Any],
    *,
    current_version: str | None,
    ubuntu_version: str | None,
) -> None:
    """Reject a known-incompatible update/rollback target.

    Fresh factory installation is selected by ``resolve_fresh_install_release``
    and validated again by the embedded installer's platform preflight. This
    helper protects remote update orders when the backend has enough client
    telemetry to make an authoritative decision. Unknown telemetry is left to
    the ClientFlow worker, which performs the same check locally.
    """
    current = str(current_version or "").strip().lstrip("vV")
    minimum = str(release.get("min_current_version") or "").strip().lstrip("vV")
    maximum = str(release.get("max_current_version") or "").strip().lstrip("vV")
    if current and minimum and compare_versions(current, minimum) < 0:
        raise ClientFlowCatalogError(
            f"ClientFlow {release['version']} kræver mindst ClientFlow {minimum}; klienten kører {current}"
        )
    if current and maximum and compare_versions(current, maximum) > 0:
        raise ClientFlowCatalogError(
            f"ClientFlow {release['version']} kan højst installeres fra ClientFlow {maximum}; klienten kører {current}"
        )

    actual_ubuntu = str(ubuntu_version or "").strip()
    if actual_ubuntu and not _release_supports_ubuntu(release, actual_ubuntu):
        policy = release.get("ubuntu_compatibility") or {}
        if policy:
            supported = f"Ubuntu Desktop LTS fra {policy.get('minimum_lts_version')}"
        else:
            exact = [str(value).strip() for value in release.get("ubuntu_versions") or [] if str(value).strip()]
            supported = f"Ubuntu {', '.join(exact)}"
        raise ClientFlowCatalogError(
            f"ClientFlow {release['version']} understøtter {supported}; klienten rapporterer {actual_ubuntu}"
        )


def public_catalog() -> dict[str, Any]:
    catalog = load_catalog()
    releases = []
    for item in catalog["releases"]:
        releases.append({
            "version": item.get("version"),
            "status": item.get("status"),
            "release_sequence": item.get("release_sequence"),
            "release_id": item.get("release_id") or item.get("revision"),
            "revision": item.get("revision"),
            "artifact_type": item.get("artifact_type"),
            "install_modes": item.get("install_modes") or [],
            "client_version_patch": item.get("client_version_patch"),
            "created_at": item.get("created_at"),
            "installable": item.get("installable") is True,
            "update_allowed": item.get("update_allowed") is True,
            "rollback_allowed": item.get("rollback_allowed") is True,
            "requires_explicit_downgrade": item.get("requires_explicit_downgrade") is True,
            "requires_reboot": item.get("requires_reboot") is True,
            "min_current_version": item.get("min_current_version"),
            "max_current_version": item.get("max_current_version"),
            "ubuntu_versions": item.get("ubuntu_versions") or [],
            "ubuntu_compatibility": item.get("ubuntu_compatibility") or {},
            "block_reason": item.get("block_reason"),
            "deprecation_reason": item.get("deprecation_reason"),
            "notes": item.get("notes") or [],
        })
    return {
        "catalog_sequence": catalog["catalog_sequence"],
        "latest_stable": catalog["latest_stable"],
        "default_install_version": catalog["default_install_version"],
        "retention_policy": catalog.get("retention_policy") or {},
        "releases": releases,
    }


class ClientFlowArtifactUnavailable(ClientFlowCatalogError):
    """The release exists, but no verified immutable artifact is published."""


def deployment_release_snapshot(release: dict[str, Any]) -> dict[str, Any]:
    """Resolve exact approved artifact bytes and return an immutable deployment snapshot."""
    try:
        artifact = inspect_published_release_artifact(release)
    except ClientFlowReleaseArtifactError as exc:
        raise ClientFlowArtifactUnavailable(str(exc)) from exc
    return {
        "target_release_id": artifact.release_id,
        "bundle_sha256": artifact.bundle_sha256,
        "bundle_size": artifact.bundle_size,
        "release_approval_reference": artifact.approval_reference,
        "release_candidate_sha256": artifact.candidate_sha256,
        "source_commit": artifact.source_commit,
    }


def fresh_install_release_snapshot() -> dict[str, Any]:
    """Resolve the default fresh-install release to exact approved 51M bytes."""
    release = resolve_fresh_install_release()
    try:
        artifact = inspect_published_fresh_install_artifact(release)
    except ClientFlowReleaseArtifactError as exc:
        raise ClientFlowArtifactUnavailable(str(exc)) from exc
    return {
        "target_release_id": artifact.release_id,
        "target_version": artifact.version,
        "target_release_sequence": artifact.release_sequence,
        "bundle_sha256": artifact.bundle_sha256,
        "bundle_size": artifact.bundle_size,
        "release_approval_reference": artifact.approval_reference,
        "release_candidate_sha256": artifact.candidate_sha256,
        "source_commit": artifact.source_commit,
    }
