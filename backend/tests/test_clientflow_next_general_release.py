"""Offline next general release planning: no mutation or authority."""
from copy import deepcopy

import pytest

from service1.clientflow_managed_release_registry import load_registry, closed_managed_catalog, RegistryDenied
from service1.clientflow_release_security_policy import read_release_security_policy
from service1.clientflow_rollback_archive_reference import load_prior_1255_reference
from scripts.tests.qualification_registry_fixture import reviewed_1255_transition
from service1.clientflow_rollback_reentry import review_next_general_release, require_proposed_general_successor
from service1.clientflow_local_retention_review import LocalRetentionReviewRequest, review_inventory
from service1 import clientflow_managed_rollout as managed


@pytest.fixture
def base():
    _, registry = reviewed_1255_transition()
    policy = read_release_security_policy()
    archive = load_prior_1255_reference(registry)["verified"]
    return registry, policy, archive


def plan(base, *, closed=False, requested=None, pairs=None):
    registry, security, archive = base
    registry = deepcopy(registry)
    active = registry["active"]
    if closed:
        active["enabled"] = False
    catalog = closed_managed_catalog(registry,active["target_release_id"] if closed else active["source_release_id"])
    return review_next_general_release(registry,catalog,security_policy=security,
        archive_rows=archive,requested_rollback_targets=requested,pairs=pairs)


def test_current_source_cannot_build_successor(base):
    registry, _, _ = base
    before = deepcopy(registry)
    result = plan(base)
    assert result["proposed_identity"] == {"release_id":"clientflow-1.4.6-seq-1256",
        "version":"1.4.6","release_sequence":1256}
    assert set(result["source_blockers"]) == {"current_target_not_closed_standard"}
    assert not result["source_base_closed"]
    assert registry == before
    # An explicitly open historical policy must still deny successor planning.
    opened = deepcopy(registry)
    opened["active"]["enabled"] = True
    assert set(plan((opened, base[1], base[2]))["source_blockers"]) == {
        "current_order_policy_open", "current_target_not_closed_standard"}
    for field in ("physical_acceptance_verified","build_authorized","release_approved",
                  "deployment_authorized","rollback_authorized","deletion_authorized"):
        assert result[field] is False
    assert result["retention_limit"] == 3
    assert result["retention_rotation_requires_live_dependency_review"]
    assert result["minimum_next_retained_release_ids"] == [
        "clientflow-1.4.5-seq-1255","clientflow-1.4.6-seq-1256"]


def test_plan_explicitly_covers_all_eligible_older_versions_not_archive_only(base):
    result = plan(base,closed=True)
    assert result["source_base_closed"] and not result["build_authorized"]
    expected = {"clientflow-1.4.0-seq-1250","clientflow-1.4.1-seq-1251",
        "clientflow-1.4.2-seq-1252","clientflow-1.4.4-seq-1254","clientflow-1.4.5-seq-1255"}
    assert set(result["required_direct_forward_source_ids"]) == expected
    assert {row["release_id"] for row in result["rollback_review_candidates"]} == expected
    assert result["excluded_targets"] == [{"release_id":"clientflow-1.4.3-seq-1253",
        "reason":"archived_or_revoked"}]
    assert all(row["direct_forward_certification_required"] and row["rollback_pair_review_required"]
               for row in result["rollback_review_candidates"])


def test_prior_reviewed_rollback_target_cannot_disappear_from_successor_plan(base):
    registry, _, _ = base
    records = {row["snapshot"]["target_release_sequence"]:row["snapshot"] for row in registry["releases"]}
    pairs = {(records[1255]["bundle_sha256"],records[1252]["bundle_sha256"])}
    result = plan(base,closed=True,requested=[],pairs=pairs)
    assert set(result["required_direct_forward_source_ids"]) == {
        records[1255]["target_release_id"],records[1252]["target_release_id"]}
    assert result["previously_reviewed_rollback_destinations"] == [records[1252]["target_release_id"]]


@pytest.mark.parametrize("target",["clientflow-1.4.3-seq-1253","unknown"])
def test_requested_unapproved_target_is_denied(base,target):
    with pytest.raises(RegistryDenied,match="not eligible"):
        plan(base,closed=True,requested=[target])


def test_archive_mismatch_denies_plan(base):
    registry, policy, archive = base
    broken = deepcopy(archive)
    broken[0]["snapshot"]["bundle_sha256"] = "f"*64
    with pytest.raises(ValueError):
        review_next_general_release(registry,closed_managed_catalog(registry,registry["active"]["source_release_id"]),
            security_policy=policy,archive_rows=broken)


def proposal(base):
    previous, security, archive = base
    previous = deepcopy(previous)
    previous["active"]["enabled"] = False
    base_id = previous["active"]["target_release_id"]
    catalog = closed_managed_catalog(previous,base_id)
    proposed = deepcopy(previous)
    row = deepcopy(next(row for row in proposed["releases"] if row["snapshot"]["target_release_id"] == base_id))
    rid = "clientflow-1.4.6-seq-1256"
    row["snapshot"].update(target_release_id=rid,target_version="1.4.6",target_release_sequence=1256,
        bundle_sha256="b"*64,release_candidate_sha256="c"*64,source_commit="d"*40,
        release_approval_reference="synthetic CI successor only")
    row["release"].update(release_id=rid,revision=rid,version="1.4.6",release_sequence=1256,
        min_current_version="1.4.0",max_current_version="1.4.5")
    row["approval"].update(approval_run_id=999999,github_release_tag="synthetic-ci-only",
        installer_sha256="e"*64)
    proposed["releases"].append(row)
    proposed["active"] = {"source_release_id":base_id,"target_release_id":rid,"revision":6,"enabled":False}
    proposed["retained_release_ids"] = ["clientflow-1.4.4-seq-1254",base_id,rid]
    required = plan((previous,security,archive),closed=True)["required_direct_forward_source_ids"]
    proposed["transitions"].extend({"source_release_id":source,"target_release_id":rid,"revision":6}
        for source in required)
    return previous,proposed,catalog,security,archive


@pytest.mark.parametrize("case",["valid","missing_edge","old_approval_changed","extra_edge","wrong_revision","open_base"])
def test_successor_registration_exact_edges_and_historical_immutability(base,case):
    previous,proposed,catalog,security,archive = proposal(base)
    if case == "missing_edge":
        proposed["transitions"] = [edge for edge in proposed["transitions"]
            if not (edge["revision"] == 6 and edge["source_release_id"] == "clientflow-1.4.0-seq-1250")]
    elif case == "old_approval_changed":
        proposed["releases"][0]["approval"]["installer_sha256"] = "a"*64
    elif case == "extra_edge":
        proposed["transitions"].append({"source_release_id":"clientflow-1.4.0-seq-1250",
            "target_release_id":"clientflow-1.4.4-seq-1254","revision":6})
    elif case == "wrong_revision":
        proposed["active"]["revision"] = 7
    elif case == "open_base":
        previous["active"]["enabled"] = True
    args = dict(security_policy=security,archive_rows=archive)
    if case == "valid":
        result = require_proposed_general_successor(previous,proposed,catalog,**args)
        assert result["proposed_registry_structure_verified"]
        assert not result["build_authorized"] and not result["deletion_authorized"]
    else:
        with pytest.raises(ValueError):
            require_proposed_general_successor(previous,proposed,catalog,**args)


def test_retention_cannot_remove_higher_release_after_rollback():
    registry = load_registry()
    policy = managed.current_policy()
    old, new = policy.source, policy.target
    report = LocalRetentionReviewRequest(active_release_id=old["target_release_id"],
        previous_release_id=new["target_release_id"],highest_release_sequence=new["target_release_sequence"],
        records=[{**row["snapshot"],"manifest_sha256":"a"*64} for row in registry["releases"]])
    # Even a plausible inventory of every registered package cannot turn a
    # selected rollback into a normal promoted standard retention review.
    with pytest.raises(ValueError,match="high-water"):
        review_inventory(registry,report,source=new,target=old)
