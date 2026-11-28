"""Post-rotation GitHub asset retention review, never a deletion executor."""
from __future__ import annotations

from .clientflow_managed_release_registry import validate_registry, require
from .clientflow_rotation_planning import fingerprint
from .clientflow_retention_planning import plan_retention


def review_archive_retention(registry, *, installed, verified_render, verified_archive,
                             required_artifacts, security_policy, inventory_complete,
                             pending_recovery_ids, unclassified_archive_tags,
                             database_blockers):
    validate_registry(registry)
    registered = {row["snapshot"]["target_release_id"]: row for row in registry["releases"]}
    require(isinstance(pending_recovery_ids, (list, tuple, set, frozenset))
            and all(isinstance(rid, str) and rid in registered for rid in pending_recovery_ids),
            "Unknown recovery hold")
    require(isinstance(unclassified_archive_tags, (list, tuple))
            and all(isinstance(tag, str) and tag for tag in unclassified_archive_tags),
            "Malformed unclassified archive inventory")
    require(isinstance(database_blockers, (list, tuple))
            and all(isinstance(reason, str) and reason for reason in database_blockers),
            "Malformed database blockers")
    plan = plan_retention(registry, installed=installed, verified_render=verified_render,
        verified_archive=verified_archive, required_artifacts=required_artifacts,
        security_policy=security_policy, inventory_complete=inventory_complete)
    blockers = list(plan["blockers"]) + list(database_blockers)
    retained = set(registry["retained_release_ids"])
    if set(verified_render) != retained or set(plan["proposed_render_ids"]) != retained:
        blockers.append("active_store_not_final")
    protected = set(plan["proposed_archive_ids"]) | set(pending_recovery_ids)
    from .clientflow_qualification_planning import qualification_pending
    if qualification_pending(registry):
        protected.update(retained)
        protected.update(edge["target_release_id"] for edge in registry["transitions"]
                         if edge["source_release_id"] == registry["active"]["target_release_id"]
                         and edge["revision"] == registry["active"]["revision"] + 1)
        blockers.append("qualification_pending_no_archive_deletion")
    if not protected <= set(verified_archive):
        blockers.append("protected_archive_bytes_missing")
    # A recovery hold is an archive-only pin, not a reason to require a fourth
    # active Render TAR. Unknown/legacy tags are never removal candidates.
    review_ids = sorted(set(verified_archive) - protected) if not blockers else []
    return {"mode": "post_rotation_archive_review", "registry_fingerprint": fingerprint(registry),
            "protected_archive_ids": sorted(protected), "pending_recovery_ids": sorted(set(pending_recovery_ids)),
            "unclassified_archive_tags_preserved": sorted(set(unclassified_archive_tags)),
            "review_only_assets": [{"release_id": rid,
                "tag": registered[rid]["approval"]["github_release_tag"],
                "snapshot": registered[rid]["snapshot"]} for rid in review_ids],
            "blockers": sorted(set(blockers)), "requires_fresh_asset_id_and_digest": True,
            "deletion_authorized": False, "tag_deletion_authorized": False,
            "deployment_authorized": False}
