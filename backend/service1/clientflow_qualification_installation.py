"""Shared exact closed-installation identity for functional qualification.

A qualified outgoing recovery can restore the installed target without a new
successful deployment row. The terminal recovery is the new evidence epoch,
not a new installation authorization. Revalidate the original successful
machine order and the full authenticated restored-target history. No caller
can supply an installation, release, epoch or PASS.
"""
from __future__ import annotations

import os

from sqlmodel import select

from . import clientflow_managed_rollout as managed
from .clientflow_update_models import ClientFlowDeployment


def resolve(session, client_id, *, execution=False):
    from . import clientflow_machine_install as machine

    managed.require(type(client_id) is int and client_id > 0, "Invalid qualification client")
    epoch = managed.latest_order(session, client_id)
    managed.require(epoch is not None and epoch.client_id == client_id
                    and epoch.completed_at is not None
                    and epoch.state in {"succeeded", "rolled_back"},
                    "No completed qualification installation epoch")
    original = epoch
    if epoch.state == "rolled_back":
        # Select the actual newest successful row, never search backward for a
        # convenient matching release. The independent physical-target verifier
        # below must prove every intervening recovery/rollback disposition.
        original = session.exec(select(ClientFlowDeployment).where(
            ClientFlowDeployment.client_id == client_id,
            ClientFlowDeployment.state == "succeeded",
        ).order_by(ClientFlowDeployment.requested_at.desc(),
                   ClientFlowDeployment.id.desc()).limit(1)).first()
        managed.require(original is not None and original.client_id == client_id
                        and original.completed_at is not None
                        and original.completed_at <= epoch.requested_at,
                        "Restoration lacks preceding successful installation")
    managed.require(original.state == "succeeded"
                    and original.requested_by_user_id is None,
                    "No completed machine installation")
    historical = managed.historical_order_policy(session, original)
    policy = machine.policy_for_order(historical)
    managed.require(policy == historical and policy.enabled is False,
                    "Closed exact machine edge required")
    scope = machine._scope(policy, client_id)
    managed.require(machine.fingerprint(managed.load_registry()) == scope["registry"],
                    "Reviewed registry differs")
    if execution:
        machine.require_current_scope(policy)
    if scope.get("fleet") is True:
        from .clientflow_machine_recovery_exercise import FIRST_SCOPED_SEQUENCE, qualification_clients
        if policy.target["target_release_sequence"] >= FIRST_SCOPED_SEQUENCE:
            managed.require(qualification_clients(session,policy,{client_id}) == {client_id},
                            "Functional qualification requires the exact reviewed exercise")
    machine.bound_order(session, original)
    from .clientflow_closed_selection import require_observed_control
    require_observed_control(session, policy)
    managed.require_transition_security(policy)
    managed.require_managed_interlocks()
    managed.require(os.environ.get("CLIENTFLOW_QUALIFICATION_ENABLED", "0") == "0",
                    "Historical fault authority must remain closed")
    if epoch.state == "rolled_back":
        from .clientflow_qualification_evidence import require_restored_target_tail
        client = session.get(managed.Client, client_id)
        managed.require(client is not None and client.id == client_id,
                        "Restored client identity missing")
        managed.require_success_evidence(session, original, historical)
        require_restored_target_tail(session, client, epoch, policy)
    managed.require_physical_target(session, client_id, policy)
    return epoch, policy


class ExecutionObservation:
    """One exact transaction, never a reusable qualification receipt.

    Writers hold the reviewed client lock; a reader may use a read-only
    repeatable-read snapshot. Installation and same-boot observation are
    shared; credentials, capabilities, release exercise scope, journals and
    media eligibility remain independent.
    """
    def __init__(self, session, client_id, runtime_commit, now):
        self._session = session
        self._transaction = session.get_transaction()
        managed.require(self._transaction is not None and self._transaction.is_active,
                        "Locked execution transaction required")
        self._identity = (client_id, runtime_commit, now)
        self._resolved = None
        self._live = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._session = self._transaction = self._resolved = self._live = None

    def _check(self, session, client_id, runtime_commit, now, execution):
        managed.require(execution is True and session is self._session
                        and self._transaction is not None and self._transaction.is_active
                        and session.get_transaction() is self._transaction
                        and (client_id, runtime_commit, now) == self._identity
                        and os.environ.get("RENDER_GIT_COMMIT") == runtime_commit,
                        "Coordinated execution observation scope differs")

    def installation(self, session, client_id, *, runtime_commit, now, execution):
        self._check(session, client_id, runtime_commit, now, execution)
        if self._resolved is None:
            self._resolved = resolve(session, client_id, execution=True)
        return self._resolved

    def live(self, session, client_id, *, runtime_commit, now, execution):
        from scripts.clientflow_qualification_live_runtime import observe_live_runtime

        _, policy = self.installation(session, client_id, runtime_commit=runtime_commit,
                                      now=now, execution=execution)
        if self._live is None:
            self._live = observe_live_runtime(session, client_id, policy, now,
                                              execution_observation=True)
        return self._live
