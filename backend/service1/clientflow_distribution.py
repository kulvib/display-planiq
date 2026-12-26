"""Direct compatibility and independent closed/ordinary observations.

No endpoint, database, cache or execution authority. Inputs are supplied by
the locked runtime observer or the disposable lab, never by a browser.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import re

from .clientflow_managed_release_registry import load_registry, require, validate_registry
from .clientflow_qualification_summary import (
    FUNCTIONAL_REQUIRED,
    MACHINE_REQUIRED,
    MAX_REVIEW_CLIENTS,
    aggregate_counts,
)
from .clientflow_release_security_policy import read_release_security_policy
from .clientflow_rotation_planning import fingerprint

DIGEST = re.compile(r"[a-f0-9]{64}")
GATES = MACHINE_REQUIRED + FUNCTIONAL_REQUIRED
NO_GRANT = dict(
    ordinary_distribution_authorized=False,
    deployment_authorized=False,
    rollback_authorized=False,
    fresh_install_authorized=False,
)


@dataclass(frozen=True)
class Matrix:
    target: dict
    sources: dict
    retained: frozenset
    revision: int
    registry_sha256: str
    security_sha256: str

    def edge(self, source_id):
        require(source_id in self.sources, "Unknown direct source")
        return {
            "source": self.sources[source_id],
            "target": self.target,
            "registry_sha256": self.registry_sha256,
            "security_sha256": self.security_sha256,
            "policy_revision": self.revision,
        }

    @property
    def target_id(self):
        return self.target["target_release_id"]


def matrix():
    return compile_matrix(load_registry(), read_release_security_policy())


def compile_matrix(registry, security):
    validate_registry(registry)
    active = registry["active"]
    target_id = active["target_release_id"]
    archived = set(registry.get("archived_qualification_ids", []))
    snapshots = {}
    for row in registry["releases"]:
        snapshot = row["snapshot"]
        rid = snapshot["target_release_id"]
        if rid in archived:
            continue
        # A revocation changes the review, it cannot silently reduce its denominator.
        require(
            row["release"]["status"] == "supported"
            and rid not in security["revoked_release_ids"]
            and snapshot["target_release_sequence"] >= security["minimum_safe_release_sequence"],
            "Review support changes before rebuilding the matrix",
        )
        snapshots[rid] = snapshot
    require(
        target_id in snapshots and target_id in registry["retained_release_ids"],
        "Missing registered target",
    )
    target = snapshots.pop(target_id)
    edges = [e for e in registry["transitions"] if e["revision"] == active["revision"]]
    require(
        snapshots
        and len(edges) == len(snapshots)
        and all(e["target_release_id"] == target_id for e in edges)
        and {e["source_release_id"] for e in edges} == set(snapshots)
        and len({s["bundle_sha256"] for s in [*snapshots.values(), target]}) == len(snapshots) + 1,
        "Incomplete direct upgrade matrix",
    )
    return Matrix(
        target,
        snapshots,
        frozenset(registry["retained_release_ids"]),
        active["revision"],
        fingerprint(registry),
        fingerprint(security),
    )


def direct_coverage(plan, observations):
    """Deduplicate by source, not by client. Only server-verified original orders enter here."""
    updates, recovered, journals, attempts = set(), set(), set(), set()
    for cid, proof in observations.items():
        rid = proof["source"]
        journal = proof["journal_sha256"]
        require(
            type(cid) is int
            and cid > 0
            and rid in plan.sources
            and DIGEST.fullmatch(journal)
            and journal not in journals,
            "Invalid or reused direct journal",
        )
        journals.add(journal)
        updates.add(rid)
        retry = proof["recovery_sha256"]
        failed = proof["failed_deployment_id"]
        if retry is not None:
            require(
                DIGEST.fullmatch(retry)
                and retry not in journals
                and isinstance(failed, str)
                and failed
                and failed not in attempts,
                "Invalid or reused recovery",
            )
            journals.add(retry)
            attempts.add(failed)
            recovered.add(rid)
        else:
            require(failed is None, "Incomplete recovery")
    blockers = []
    if updates != set(plan.sources):
        blockers.append("missing_authenticated_direct_updates")
    if recovered != set(plan.sources):
        blockers.append("incomplete_live_recovery_coverage")
    return {
        "paths": [
            {
                "source": rid,
                "retained": rid in plan.retained,
                "edge_sha256": fingerprint(plan.edge(rid)),
                "authenticated_update": rid in updates,
                "authenticated_recovery": rid in recovered,
            }
            for rid in plan.sources
        ],
        "required_sources": len(plan.sources),
        "authenticated_update_count": len(updates),
        "live_recovery_count": len(recovered),
        "blockers": blockers,
    }


def verify_observation(plan, report, *, runtime, now):
    """Reject stale, partial, substituted or unbound reports even if a total says PASS."""
    stamp = datetime.fromisoformat(report["observed_at"])
    require(
        stamp.tzinfo is not None
        and now.tzinfo is not None
        and timedelta(0) <= now - stamp <= timedelta(seconds=120)
        and re.fullmatch("[0-9a-f]{40}", runtime)
        and report["runtime_commit"] == runtime
        and report["release_id"] == plan.target_id
        and report["source_commit"] == plan.target["source_commit"]
        and len(GATES) == len(set(GATES)) == 33,
        "Stale or unrelated qualification",
    )
    counts = aggregate_counts(report)
    require(report["qualification_counts"] == counts, "Qualification totals differ")
    return counts


def verify_mode(plan, *, control, catalog, projection, ordinary, approved_revision=None,
                fresh_review=None):
    """Separate status predicates. The caller must independently verify operator authority.

    This checks the published *state*, never infers an ordinary grant from a
    closed PASS and never changes the semantics of closed_order_policy.
    """
    require(
        type(ordinary) is bool
        and projection["managed_catalog"] is True
        and projection["phase"] == "standard_baseline"
        and projection["authorization_active"] is False
        and type(projection["rollback_available"]) is bool
        and (ordinary or projection["rollback_available"] is False),
        "Unexpected release mode",
    )
    target = plan.target
    revision = control["revision"]
    fresh = fresh_review is not None
    if fresh:
        # Only compare to an independently supplied review. Never manufacture
        # one from the observed flags or reuse an update-only approval.
        require(
            ordinary
            and fingerprint(fresh_review) == fingerprint(dict(
                operation="fresh_install", revision=revision, target=target,
                registry_sha256=plan.registry_sha256, security_sha256=plan.security_sha256,
                catalog_sha256=fingerprint(catalog)))
            and type(catalog["retention_policy"]["max_installable_versions"]) is int
            and catalog["retention_policy"]["max_installable_versions"] == 1,
            "Missing exact fresh installation review",
        )
    if ordinary:
        require(
            type(approved_revision) is int and approved_revision > plan.revision + 1,
            "Missing separately reviewed ordinary revision",
        )
    require(
        type(revision) is int
        and revision == (approved_revision if ordinary else plan.revision + 1)
        and projection["revision"] == revision
        and catalog["catalog_sequence"] == target["target_release_sequence"]
        and catalog["latest_stable"] == target["target_version"]
        and control["stable_release_id"] == projection["stable_release_id"] == plan.target_id
        and control["stable_bundle_sha256"] == target["bundle_sha256"]
        and projection["stable_version"] == target["target_version"]
        and projection["client_inventory_complete"] is True
        and projection["active_deployments_complete"] is True
        and projection["closed_standard_transition_pending"] is False
        and catalog["managed_closed_standard"] is (not ordinary)
        and catalog["default_install_version"] == (target["target_version"] if fresh else None)
        and all(v["fresh_install_open"] is fresh for v in (projection, control))
        and all(v[k] is ordinary for v in (projection, control) for k in ("fleet_open", "cutover_enabled")),
        "Control and projection disagree",
    )
    (stable,) = catalog["releases"]
    (shown,) = projection["available_releases"]
    require(
        stable["release_id"] == shown["release_id"] == plan.target_id
        and stable["status"] == shown["status"] == "stable"
        and stable["version"] == shown["version"] == target["target_version"]
        and stable["release_sequence"] == target["target_release_sequence"]
        and stable["install_modes"] == (["fresh_install", "in_place_update"] if fresh else ["in_place_update"])
        and stable["installable"] is fresh
        and stable["update_allowed"] is ordinary
        and shown["deployment_authorized"] is ordinary
        and projection["successor_pilot_review_available"] is False
        and projection["standard_order_review_available"] is ordinary,
        "Unexpected operation surface",
    )
    return "ordinary_with_fresh_install" if fresh else ("ordinary" if ordinary else "closed")


def review_local(plan, inventory, rollback, *, complete):
    from .clientflow_distribution_fleet import retention, rollback_route
    from .clientflow_rollback_pair_policy import REVIEWED_LOCAL_PAIRS

    local = {r["target_release_id"]: r["bundle_sha256"] for r in inventory["records"]}
    require(
        len(local) == len(inventory["records"])
        and inventory["active_release_id"] == plan.target_id
        and inventory["highest_release_sequence"] == plan.target["target_release_sequence"],
        "Unexpected local release survey",
    )
    protected = {
        sid
        for sid, snap in plan.sources.items()
        if (plan.target["bundle_sha256"], snap["bundle_sha256"]) in REVIEWED_LOCAL_PAIRS
    }
    # project() has verified the retained artifact bytes and authenticated the
    # manifest inventory. Even a pending local pair must survive this preview.
    server = {sid: plan.sources[sid]["bundle_sha256"] for sid in plan.retained if sid in plan.sources}
    by_sequence = {row["target_release_sequence"]: sid for sid, row in plan.sources.items()}
    for item in rollback["candidates"]:
        sid = by_sequence[item["sequence"]]
        kind = rollback_route(plan, sid, verified_server=server, verified_local=local)
        require(item["source"] == kind, "Rollback origin changed")
        if kind == "local":
            protected.add(sid)
    return retention(
        plan,
        active=inventory["active_release_id"],
        previous=inventory["previous_release_id"],
        inventory=local,
        protected=protected,
        complete=complete and rollback["state"] == "observed",
    )


def after_promotion(session, policy, registry, *, exercise, audit, rollback, projection, now):
    """Opt-in, same snapshot as the observer. No additional periodic queries."""
    from . import clientflow_managed_rollout as managed
    from .clientflow_closed_selection import require_observed_control, selection
    from .clientflow_machine_acceptance import verified_compatibility
    from .clientflow_distribution_fleet import preview_fleet, server_rotation
    from scripts.clientflow_formal_review import observed_edge

    primary = managed.current_policy()
    require(primary.target == policy.target and selection() is not None, "Expected promoted target")
    control = require_observed_control(session, primary)
    plan = compile_matrix(registry, read_release_security_policy())
    catalog = managed.load_catalog()
    verify_mode(plan, control=control.model_dump(), catalog=catalog, projection=projection, ordinary=False)
    reviewed = verified_compatibility(registry, primary)
    require(
        set(reviewed["source_ids"]) == set(plan.sources)
        and reviewed["security_sha256"] == plan.security_sha256,
        "Preparation evidence changed",
    )
    fleet = audit["database"]
    clients = fleet["clients"]
    require(
        0 < len(clients) <= MAX_REVIEW_CLIENTS
        and len(exercise) == 1
        and set(exercise) <= set(clients)
        and fleet["database_snapshot_complete"] is True
        and fleet["stable_release_id"] == plan.target_id
        and fleet["control_revision"] == control.revision
        and set(fleet["retained_contract"]) == plan.retained
        and set(fleet["required_artifacts"]) <= plan.retained,
        "Incomplete inventory",
    )
    server = server_rotation(plan, fleet["required_artifacts"])
    observations = {}
    reasons = set(fleet["blockers"])
    if server["oldest_required"]:
        reasons.add("next_rotation_would_remove_required_package")
    for cid, item in clients.items():
        if (
            item["evidence"] != "durable_installation"
            or type(item["online"]) is not bool
            or item["release_id"] not in {*plan.sources, plan.target_id}
        ):
            reasons.add("unverified_fleet_member")
            continue
        if cid in exercise and (item["online"] is not True or item["release_id"] != plan.target_id):
            reasons.add("exercise_client_not_live_on_target")
        if item["release_id"] == plan.target_id:
            proof = observed_edge(session, cid, primary, now)
            if proof is not None:
                observations[cid] = proof
    coverage = direct_coverage(plan, observations)
    from .clientflow_distribution_seals import review_matrix

    preparation = review_matrix(plan)
    for row in coverage["paths"]:
        row["preparation_blocker"] = preparation[row["source"]]
    reasons.update(reason for reason in preparation.values() if reason)
    inventory = audit.get("inventory")
    local = None
    if inventory is not None:
        local = review_local(plan, inventory, rollback, complete=not reasons)
        reasons.update(local["blockers"])
        if local["review_candidates"]:
            reasons.add("local_retention_review_required")
    else:
        reasons.add("inventory_unavailable")
    if reviewed["direct_forward_certified"] is not True:
        reasons.add("ordinary_direct_certification_missing")
    available = projection["available_clients"]
    organizations = {r["id"]: r["organization_id"] for r in available}
    require(
        len(organizations) == len(available) and organizations.keys() <= clients.keys(),
        "Ambiguous fleet snapshot",
    )
    preview = preview_fleet(
        plan,
        {
            cid: dict(item, organization_id=organizations.get(cid), busy=bool(fleet["blockers"]))
            for cid, item in clients.items()
        },
        selected={
            cid: dict(organization_id=org, release_id=clients[cid]["release_id"], requested_at=now)
            for cid, org in organizations.items()
        },
        now=now,
        active=set(),
        verified_sources=set(),
    )  # A live observation is not a distribution certificate.
    return {
        **coverage,
        "target": plan.target_id,
        "preparation_count": reviewed["preparation_count"],
        "post_reboot_receipt_blocked": sorted(sid for sid, reason in preparation.items() if reason),
        "retained_server": sorted(plan.retained),
        "server_rotation": server,
        "catalog_sha256": fingerprint(catalog),
        "compatibility_review_sha256": reviewed["review_sha256"],
        "local_retention": local,
        "fleet_preview": preview["counts"],
        "revision": control.revision,
        "registry_sha256": plan.registry_sha256,
        "security_sha256": plan.security_sha256,
        "fleet_count": len(clients),
        "offline_count": sum(c["online"] is False for c in clients.values()),
        "blockers": sorted(reasons.union(coverage["blockers"])),
        **NO_GRANT,
    }


def distribution_report(report, coverage, runtime):
    plan = matrix()
    require(
        coverage["target"] == plan.target_id
        and coverage["registry_sha256"] == plan.registry_sha256
        and coverage["security_sha256"] == plan.security_sha256
        and coverage["revision"] == plan.revision + 1,
        "Review changed during observation",
    )
    counts = verify_observation(plan, report, runtime=runtime, now=datetime.now(timezone.utc))
    paths = coverage["paths"]
    require(
        len(paths) == len(plan.sources) == coverage["required_sources"]
        and {row["source"] for row in paths} == set(plan.sources)
        and all(
            row["edge_sha256"] == fingerprint(plan.edge(row["source"]))
            and row["retained"] is (row["source"] in plan.retained)
            and type(row["authenticated_update"]) is bool
            and type(row["authenticated_recovery"]) is bool
            and (not row["authenticated_recovery"] or row["authenticated_update"])
            for row in paths
        ),
        "Incomplete or inconsistent compatibility paths",
    )
    blockers = set(coverage["blockers"])
    outstanding = {}
    for key, total, reason in (
        ("authenticated_update", "authenticated_update_count", "missing_authenticated_direct_updates"),
        ("authenticated_recovery", "live_recovery_count", "incomplete_live_recovery_coverage"),
    ):
        missing = sorted(r["source"] for r in paths if not r[key])
        require(
            type(coverage[total]) is int and coverage[total] == len(paths) - len(missing),
            "Inconsistent coverage total",
        )
        outstanding[key] = missing
        if missing:
            blockers.add(reason)
    if counts["gate_counts"]["pass"] != 33:
        blockers.add("qualification_incomplete")
    rollback = report.get("rollback_observation") or {}
    candidates = rollback.get("candidates", [])
    if (
        rollback.get("state") != "observed"
        or not candidates
        or not {"server", "local"} <= {c["source"] for c in candidates}
        or any(c["blockers"] for c in candidates)
    ):
        blockers.add("selected_rollback_review_required")
    from .clientflow_rollback_pair_policy import REVIEWED_SERVER_PAIRS, REVIEWED_LOCAL_PAIRS

    # A successful closed machine cycle is not a reviewed ordinary pair.
    for source, approved in (("server", REVIEWED_SERVER_PAIRS), ("local", REVIEWED_LOCAL_PAIRS)):
        if not any((plan.target["bundle_sha256"], row["bundle_sha256"]) in approved
                   for sid, row in plan.sources.items() if (sid in plan.retained) == (source == "server")):
            blockers.add(f"ordinary_{source}_rollback_pair_missing")
    blockers.update({"ordinary_fresh_install_review_required", "fresh_qualification_not_observed"})
    # Full matrix coverage is necessary, never sufficient for ordinary operation.
    return {
        **coverage,
        "runtime": runtime,
        "outstanding_sources": outstanding,
        "observation_mode": "closed_standard",
        "production_authorized": False,
        "observed_at": report["observed_at"],
        "gate_counts": counts["gate_counts"],
        "qualification_blockers": report["blockers"],
        "rollback_candidates": candidates,
        "blockers": sorted(blockers),
        "separate_operator_authorization_required": True,
        **NO_GRANT,
    }
