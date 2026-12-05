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
    assert machine.CORRECTION_INSTALL_EXECUTION_ENABLED is False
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
    monkeypatch.setenv(correction.PROOF_ENV, correction.NEW)
    monkeypatch.setenv("DATABASE_URL", machine.DB_URL)
    with pytest.raises(ValueError):
        machine.require_current_scope(next_)
