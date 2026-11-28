from dataclasses import replace
from scripts.review_clientflow_promotion_readiness import summarize
from service1.clientflow_managed_rollout import current_policy


def test_readiness_does_not_confuse_installed_target_with_recovery_or_acceptance():
    policy = current_policy()
    database = dict(stable_release_id=policy.source["target_release_id"],
        control_revision=policy.revision, blockers=[],
        clients={3: {"release_id": policy.target["target_release_id"]}})
    args = dict(target_verified=True, store_verified=True,
                active_superadmins=1, verified_rollbacks=0, acceptance_count=0)
    report = summarize(policy, database, **args)
    assert {"distinct_tester_and_reviewer_unavailable", "signed_target_rollback_not_observed",
            "unique_physical_acceptance_not_observed"} <= set(report["blockers"])
    assert report["physical_target_provenance_verified"]
    assert not report["promotion_authorized"]
    assert not report["physical_recovery_human_attestation_verified"]
    assert "current_order_policy_open" in summarize(replace(policy, enabled=True), database, **args)["blockers"]


def test_even_observed_rollback_and_acceptance_do_not_grant_authority():
    policy = replace(current_policy(), enabled=False)
    database = dict(stable_release_id=policy.source["target_release_id"],
        control_revision=policy.revision, blockers=[],
        clients={3: {"release_id": policy.target["target_release_id"]}})
    report = summarize(policy, database, target_verified=True, store_verified=True,
        active_superadmins=2, verified_rollbacks=1, acceptance_count=1)
    assert not report["blockers"]
    assert not any(report[k] for k in ("promotion_authorized", "rotation_authorized",
        "deletion_authorized", "physical_recovery_human_attestation_verified"))
