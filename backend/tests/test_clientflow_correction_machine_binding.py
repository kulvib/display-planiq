"""Separate exact first-install scopes; old machine receipts remain immutable."""
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

import pytest

from scripts import clientflow_closed_correction_startup as correction
from service1 import clientflow_machine_install as machine, clientflow_managed_rollout as managed
from service1.clientflow_managed_release_registry import transition_record
from service1.clientflow_rotation_planning import fingerprint


def policies():
    old, review, plan = correction.reviewed_scope()
    source, target = transition_record(old, source=machine.SOURCE_ID, target=machine.TARGET_ID,
                                       revision=machine.REVISION)
    legacy = managed.ReleasePolicy(source["snapshot"], target["snapshot"], target["release"],
                                   machine.REVISION, False)
    draft = review["registry_draft"]
    source, target = transition_record(draft, source=machine.TARGET_ID,
        target=review["incoming"]["target_release_id"], revision=7)
    next_ = managed.ReleasePolicy(source["snapshot"], target["snapshot"], target["release"], 7, False)
    return legacy, next_, review, plan


def binding(policy):
    scope = machine._scope(policy, 3)
    return {"authority": machine.AUTHORITY, "registry_sha256": scope["registry"],
            "rotation_plan_sha256": scope["plan"], "client_id": 3, "organization_id": 1,
            "credential_id": str(uuid4()), "survey_id": str(uuid4()),
            "source_commit": policy.target["source_commit"], "ci_run_id": 1, "ci_run_attempt": 1}


def test_both_first_install_receipts_validate_without_current_activation(monkeypatch):
    legacy, next_, review, plan = policies()
    deployment = SimpleNamespace(client_id=3, requested_by_user_id=None)
    monkeypatch.setattr(correction, "CORRECTION_EXECUTION_ENABLED", False)
    monkeypatch.setattr(machine, "CORRECTION_INSTALL_EXECUTION_ENABLED", False)
    for policy in (legacy, next_):
        exact = binding(policy)
        assert machine.validate_binding(exact, deployment, policy) == exact
        for key in ("registry_sha256", "rotation_plan_sha256"):
            other = deepcopy(exact)
            other[key] = "0"*64
            with pytest.raises(ValueError):
                machine.validate_binding(other, deployment, policy)
    assert machine._scope(legacy, 3)["plan"] == machine.PLAN
    scope = machine._scope(next_, 3)
    assert scope["plan"] == fingerprint(plan)
    assert scope["registry"] == correction.NEW and scope["stable"] == machine.SOURCE_ID
    assert scope["source"] == machine.TARGET_ID and scope["revision"] == 7
    assert machine.execution_enabled(next_) is False
    assert review["direct_forward_certified"] is False
    with pytest.raises(ValueError):
        machine.validate_binding(binding(legacy), deployment, next_)
    with pytest.raises(ValueError):
        machine.validate_binding(binding(next_), deployment, next_, reinstall_binding={})


def test_primary_stable_source_is_not_the_engineering_source(monkeypatch):
    _, next_, review, _ = policies()
    draft = review["registry_draft"]
    source, target = transition_record(draft, source=machine.SOURCE_ID,
        target=next_.target["target_release_id"], revision=7)
    primary = managed.ReleasePolicy(source["snapshot"], target["snapshot"], target["release"], 7, False)
    monkeypatch.setattr(managed, "load_registry", lambda: deepcopy(draft))
    monkeypatch.setattr(managed, "current_policy", lambda: primary)
    assert machine.current_install_policy() == next_
    with pytest.raises(ValueError):
        machine._scope(primary, 3)
    with pytest.raises(ValueError):
        machine._scope(next_, 4)
    monkeypatch.setattr(correction, "CORRECTION_EXECUTION_ENABLED", False)
    monkeypatch.setenv(correction.PROOF_ENV, correction.NEW)
    monkeypatch.setenv("DATABASE_URL", machine.DB_URL)
    with pytest.raises(ValueError):
        machine.require_current_scope(next_)


def test_corrective_server_rollback_and_reinstall_history_without_live_gate(monkeypatch):
    from clientflow_release_format.rollback_permit import reason_hash
    from service1 import clientflow_machine_rollback as rollback
    from service1 import clientflow_managed_rollback_authority as authority
    from service1 import clientflow_rollback_archive_reference as archive
    legacy, policy, review, _ = policies()
    old, _, _ = correction.reviewed_scope()
    draft = review["registry_draft"]
    prior = archive.load_reference(old)
    new = archive.load_reference(draft)
    assert new["verified"][:-1] == prior["verified"]
    assert new["verified"][-1]["asset_id"] == 836339001
    monkeypatch.setattr(managed, "load_registry", lambda: deepcopy(draft))
    refs = {row["snapshot"]["target_release_id"]: row for row in new["verified"]}
    for p in (legacy, policy):
        scope = machine._scope(p, 3)
        did, sid, opid, cred = (str(uuid4()) for _ in range(4))
        ref = refs[scope["source"]]
        doc = {"schema_version": 2, "operation_id": opid, "client_id": 3,
               "actor_user_id": None, "organization_id": 1, "deployment_id": did,
               "credential_id": cred, "source": p.target, "target": p.source,
               "control_revision": scope["revision"], "registry_sha256": scope["registry"],
               "security_policy_sha256": "a"*64, "inventory_sha256": "b"*64,
               "survey_id": sid, "installation_source": "server",
               "highest_release_sequence": p.target["target_release_sequence"],
               "reason": rollback.REASON, "reason_sha256": reason_hash(rollback.REASON),
               "authorization_at": 100, "authorization_expires_at": 100+authority.APPROVAL_TTL,
               "target_manifest_sha256": ref["manifest_sha256"],
               "target_source_tree_sha256": ref["source_tree_sha256"],
               rollback.FIELD: {"authority": rollback.AUTHORITY, "rotation_plan_sha256": scope["plan"],
                                "first_installation_id": did, "survey_id": sid}}
        assert rollback.validate_document(doc) == doc[rollback.FIELD]
        assert rollback.historical_policy(doc) == p
        for changes in ({"control_revision": 8}, {"registry_sha256": "0"*64},
                        {"highest_release_sequence": 1254}, {"installation_source": "local"}):
            with pytest.raises(ValueError):
                rollback.validate_document({**doc, **changes})
        exact = binding(p)
        exact["authority"] = machine.REINSTALL_AUTHORITY
        ref = refs[scope["target"]]
        reentry = {"original_deployment_id": did, "rollback_operation_id": opid,
                   "rollback_closure_sha256": "a"*64,
                   "highest_release_sequence": p.target["target_release_sequence"],
                   "manifest_sha256": ref["manifest_sha256"],
                   "source_tree_sha256": ref["source_tree_sha256"],
                   "update_credential_id": exact["credential_id"]}
        deployment = SimpleNamespace(id=str(uuid4()), client_id=3, requested_by_user_id=None)
        assert machine.validate_binding(exact, deployment, p, reinstall_binding=reentry) == exact
        if scope["correction"]:
            with pytest.raises(ValueError, match="archive identity"):
                machine.validate_binding(exact, deployment, p,
                    reinstall_binding={**reentry, "manifest_sha256": "0"*64})
