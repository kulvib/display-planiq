"""Shared logical backup binding; no production write authority."""
import re
from .clientflow_managed_release_registry import release_record

IMAGE = "postgres:18.4@sha256:a02db8cac496f15b094798a38254f14d6e00741f709360e5e00bb6668ea31636"


class BackupStop(RuntimeError):
    pass


def require(condition, reason):
    if not condition:
        raise BackupStop(reason)


def profile(registry, catalog, control, *, include_private_qualification=False):
    rid = control["stable_release_id"]
    snap = release_record(registry, rid)["snapshot"]
    active = registry["active"]
    require(type(control["revision"]) is int and
            ((rid == active["source_release_id"] and control["revision"] == active["revision"])
             or (rid == active["target_release_id"] and not active["enabled"]
                 and control["revision"] == active["revision"] + 1)), "CONTROL_REGISTRY")
    require(control["stable_bundle_sha256"] == snap["bundle_sha256"]
            and all(control[k] is False for k in ("fresh_install_open", "fleet_open", "cutover_enabled")),
            "CONTROL_FLAGS_OR_HASH")
    require(len(catalog["releases"]) == 1 and catalog["releases"][0]["release_id"] == rid
            and catalog["catalog_sequence"] == snap["target_release_sequence"], "CATALOG")
    require(type(control["migration"]) is str and
            re.fullmatch(r"[a-zA-Z0-9_]{1,128}", control["migration"])
            and type(control["active_deployments"]) is int and control["active_deployments"] == 0,
            "DATABASE_NOT_QUIESCENT")
    from .clientflow_qualification_planning import qualification_pending, registered_qualification
    private = None
    if qualification_pending(registry):
        require(include_private_qualification is True, "QUALIFICATION_PENDING_ROTATION")
        # Only the already promoted, closed standard may use this complete
        # pre-rotation backup. Do not waive the legacy three-TAR contract.
        require(rid == active["target_release_id"] and active["enabled"] is False
                and control["revision"] == active["revision"] + 1,
                "QUALIFICATION_PROMOTION_REQUIRED")
        from .clientflow_managed_release_registry import require_closed_managed_binding
        require_closed_managed_binding(registry, catalog, control)
        _, candidate, revision = registered_qualification(registry)
        candidate_snapshot = candidate["snapshot"]
        private = {"filename": candidate_snapshot["target_release_id"] + ".ready",
                   "sha256": candidate_snapshot["bundle_sha256"],
                   "size": candidate_snapshot["bundle_size"],
                   "release_id": candidate_snapshot["target_release_id"],
                   "policy_revision": revision}
    ids = registry["retained_release_ids"]
    require(len(ids) == 3 and rid in ids, "RETAINED_CONTRACT")
    rows = {i + ".tar": (release_record(registry, i)["snapshot"]["bundle_sha256"],
                          release_record(registry, i)["snapshot"]["bundle_size"]) for i in ids}
    result = {"profile_id": "managed-zip", "stable_release_id": rid,
              "revision": control["revision"], "migration": control["migration"],
              "postgres_image": IMAGE}
    if private is not None:
        result["qualification_artifact"] = private
    return result, rows

CONTROL_SQL = """SELECT json_build_object(
'stable_release_id', stable_release_id, 'stable_bundle_sha256', stable_bundle_sha256,
'revision', revision, 'fresh_install_open', fresh_install_open, 'fleet_open', fleet_open,
'cutover_enabled', cutover_enabled,
'migration', (SELECT version_num FROM public.alembic_version),
'active_deployments', (SELECT count(*) FROM public.clientflow_deployment WHERE completed_at IS NULL))
FROM public.clientflow_release_control WHERE id=1
AND (SELECT count(*) FROM public.clientflow_release_control)=1;"""
