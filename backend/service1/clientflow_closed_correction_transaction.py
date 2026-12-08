"""Closed correction file transaction and exact control revision CAS.

The runtime registry and the DB control have different durable lifetimes.
The immutable filesystem receipt deliberately records the OLD closed
revision; the successor revision is committed only after the receipt is
reverified under the mount/store and caller-owned database authority locks.
No startup registration, HTTP endpoint, automatic installation or promotion
is enabled by this module. The caller must implement the live lock scope
and independently verify archive bytes and authenticated inventory.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime

from sqlalchemy import select, update

from .clientflow_closed_correction_planning import AUTHORITY_FLAGS, MODE, classify_binding as classify_historical_binding
from .clientflow_fleet_successor_planning import MODE as FLEET_MODE, classify_fleet_binding
from .clientflow_managed_release_registry import (
    validate_successor_registry, release_record, require_closed_managed_binding,
)
from .clientflow_retention_archive_reference import verified_rows
from .clientflow_rotation_filesystem import require
from .clientflow_rotation_journal import (
    _read_record, completion_present, present, receipt_name, terminal_receipt,
)
from .clientflow_rotation_planning import fingerprint
from .clientflow_rotation_transaction import PersistentRotation, RECEIPT_SCHEMA
from .clientflow_release_admin_models import ClientFlowReleaseControl

FILESYSTEM_MODE = "review_only_closed_correction_filesystem_v1"
FLEET_FILESYSTEM_MODE = "review_only_closed_fleet_successor_filesystem_v1"


def classify_binding(review, binding, control):
    if review.get("mode") == FLEET_MODE:
        return classify_fleet_binding(review, binding, control)
    return classify_historical_binding(review, binding, control)


def fleet_filesystem_plan(current, review):
    """Compile the shared transaction contract without changing old receipts."""
    require(review.get("mode") == FLEET_MODE
            and all(review.get(k) is False for k in AUTHORITY_FLAGS)
            and review.get("direct_forward_certified") is False
            and review.get("actual_client_rollback_verified") is False
            and review.get("ordinary_certified_sources") == []
            and review.get("projected_retention_only") is True,
            "Expected closed non-authorizing fleet review")
    draft = review["registry_draft"]
    validate_successor_registry(current, draft)
    require(fingerprint(current) == review["old_registry_fingerprint"]
            and fingerprint(draft) == review["draft_registry_fingerprint"],
            "Fleet registry fingerprint differs")
    before, after = set(current["retained_release_ids"]), set(draft["retained_release_ids"])
    outgoing, incoming = review["outgoing"], review["incoming"]["target_release_id"]
    require(len(before) == len(after) == 3 and before - after == {outgoing}
            and after - before == {incoming}
            and review["before"] == current["retained_release_ids"]
            and review["after"] == draft["retained_release_ids"],
            "Fleet retained inventory differs")
    prior, next_ = review["current_control"], review["proposed_control"]
    stable = prior["stable_release_id"]
    predecessor = current["active"]["target_release_id"]
    require(current["active"]["enabled"] is False
            and {stable, predecessor} <= before & after
            and next_ == {**prior, "revision": prior["revision"] + 1}
            and draft["active"] == {"source_release_id": stable, "target_release_id": incoming,
                                    "revision": next_["revision"], "enabled": False}
            and review["incoming"] == release_record(draft, incoming)["snapshot"],
            "Fleet control or protected package differs")
    require_closed_managed_binding(current, review["catalog_unchanged"], prior)
    require_closed_managed_binding(draft, review["catalog_unchanged"], next_)
    # No extra registration, edge rewrite or unstated compatibility edge.
    require(draft["releases"][:-1] == current["releases"]
            and draft["releases"][-1]["snapshot"] == review["incoming"]
            and draft["transitions"] == current["transitions"] + review["provisional_closed_edges"]
            and all(edge["target_release_id"] == incoming
                    and edge["revision"] == next_["revision"]
                    for edge in review["provisional_closed_edges"]),
            "Fleet successor history or edge scope differs")
    retention = review["projected_retention"]
    require(retention["blockers"] == [] and retention["proposed_render_ids"] == review["after"]
            and retention["target_release_id"] == incoming
            and all(retention[key] is False for key in (
                "publication_authorized", "deployment_authorized", "deletion_authorized", "promotion_authorized")),
            "Fleet retention projection differs")
    archive = verified_rows(draft, review["archive_reference_draft"])
    require(before | after <= set(archive)
            and review["archive_preserve_ids"] == sorted(archive),
            "Fleet archive coverage differs")
    snapshots = {rid: release_record(draft, rid)["snapshot"] for rid in sorted(before | after)}
    return {"mode": FLEET_FILESYSTEM_MODE, "correction_review_sha256": fingerprint(review),
            "current_registry_fingerprint": fingerprint(current),
            "proposed_registry_fingerprint": fingerprint(draft),
            "stable_release_id": stable, "control_revision": prior["revision"],
            "before": sorted(before), "after": sorted(after), "outgoing": outgoing,
            "incoming": incoming, "rotation_snapshots": snapshots,
            "outgoing_snapshot": snapshots[outgoing], "incoming_snapshot": snapshots[incoming],
            "blockers": [], "rotation_authorized": False, "deletion_authorized": False,
            "deployment_authorized": False}


def filesystem_plan(current, review):
    """Derive a closed filesystem plan; preserve exact historical format."""
    if review.get("mode") == FLEET_MODE:
        return fleet_filesystem_plan(current, review)
    require(review.get("mode") == MODE and all(review.get(k) is False for k in AUTHORITY_FLAGS)
            and review.get("direct_forward_certified") is False
            and review.get("ordinary_certified_sources") == [],
            "Expected closed non-authorizing correction")
    draft = review["registry_draft"]
    validate_successor_registry(current, draft)
    require(fingerprint(current) == review["old_registry_fingerprint"]
            and fingerprint(draft) == review["draft_registry_fingerprint"],
            "Correction registry fingerprint differs")
    before, after = set(current["retained_release_ids"]), set(draft["retained_release_ids"])
    outgoing, incoming = review["outgoing"], review["incoming"]["target_release_id"]
    require(len(before) == len(after) == 3 and before - after == {outgoing}
            and after - before == {incoming}
            and set(review["before"]) == before and set(review["after"]) == after,
            "Correction retained inventory differs")
    prior, next_ = review["current_control"], review["proposed_control"]
    stable = prior["stable_release_id"]
    source = current["active"]["target_release_id"]
    require(current["active"]["enabled"] is False
            and current["active"]["source_release_id"] == stable
            and stable in before & after and source in before & after
            and source != stable and outgoing not in (stable, source)
            and draft["active"] == {"source_release_id": stable, "target_release_id": incoming,
                                    "revision": prior["revision"] + 1, "enabled": False}
            and next_ == {**prior, "revision": prior["revision"] + 1}
            and review["engineering_source"] == release_record(current, source)["snapshot"]
            and review["incoming"] == release_record(draft, incoming)["snapshot"]
            and review["projected_retention"]["blockers"] == [],
            "Correction control, protected source or target differs")
    require_closed_managed_binding(current, review["catalog_unchanged"], prior)
    require_closed_managed_binding(draft, review["catalog_unchanged"], next_)
    archive = verified_rows(draft, review["archive_reference_draft"])
    require(before | after <= set(archive), "Correction archive coverage differs")
    snapshots = {rid: release_record(draft, rid)["snapshot"] for rid in sorted(before | after)}
    return {"mode": FILESYSTEM_MODE, "correction_review_sha256": fingerprint(review),
            "current_registry_fingerprint": fingerprint(current),
            "proposed_registry_fingerprint": fingerprint(draft),
            "stable_release_id": stable, "control_revision": prior["revision"],
            "before": sorted(before), "after": sorted(after), "outgoing": outgoing,
            "incoming": incoming, "rotation_snapshots": snapshots,
            "outgoing_snapshot": snapshots[outgoing], "incoming_snapshot": snapshots[incoming],
            "blockers": [], "rotation_authorized": False, "deletion_authorized": False,
            "deployment_authorized": False}


class ClosedCorrectionRotation(PersistentRotation):
    """Execute only the reviewed byte transition; never publish registry bytes.

    The authority observer must report the REAL loaded registry and REAL
    control; it is not permitted to manufacture an old control after rebind.
    An already committed revision allows only exact receipt/file inspection.
    """
    def __init__(self, mount, current, review, *, authority_scope, **options):
        self.review = deepcopy(review)
        self._mutation = False
        super().__init__(mount, filesystem_plan(current, review),
                         authority_scope=authority_scope, **options)

    def _assert_authority(self, expected_binding=None):
        self._check_links()
        state = self.authority()
        require(isinstance(state, dict) and set(state) == {"registry_fingerprint", "control"},
                "Missing locked correction authority")
        binding, control = state["registry_fingerprint"], state["control"]
        classified = classify_binding(self.review, binding, control)["state"]
        require(expected_binding is None or binding == expected_binding,
                "Correction registry changed")
        if self._mutation:
            require(classified != "new_registry_closed", "Correction already rebound; no file mutations")
        return binding, control

    def stage_from(self, source):
        self._mutation = True
        try:
            return super().stage_from(source)
        finally:
            self._mutation = False

    def stage_from_prepared(self, independent_source):
        raise ValueError("Correction never reuses historical qualification aliases")

    def recover(self, *, begin=False, checkpoint=lambda _: None):
        self._mutation = True
        try:
            return super().recover(begin=begin, checkpoint=checkpoint)
        finally:
            self._mutation = False

    def verify_forward_receipt(self):
        binding, control = self._assert_authority(self.plan["proposed_registry_fingerprint"])
        require(control in (self.review["current_control"], self.review["proposed_control"]),
                "Correction control differs")
        mount = self.fds["mount"]
        require(not present(mount) and completion_present(mount, self.plan),
                "Durable forward completion required")
        # A separate exact retirement journal changes only private names.
        # Never reinterpret a missing name as successful rotation or rewrite
        # the historical forward receipt. Retirement starts after the DB CAS.
        from .clientflow_chain_retirement import (
            compile_scope, journal_names, observe_scope, verify_active,
        )
        from .clientflow_rotation_journal import _entry_present
        scope = compile_scope(self.plan, self.review["current_control"])
        if any(_entry_present(mount, name) for name in journal_names(scope)):
            require(control == self.review["proposed_control"],
                    "Retirement requires committed closed control")
            observe_scope(mount, self.fds["active"], scope,
                          artifact_owner=self.artifact_owner)
            verify_active(mount, self.fds["active"],
                          {rid: self.snapshots[rid] for rid in self.plan["after"]},
                          artifact_owner=self.artifact_owner)
            receipt = scope["receipt"]
            self._assert_authority(binding)
            return {**receipt, "completion_receipt_sha256": fingerprint(receipt),
                    "pending_intent_cleared": True}
        receipt = terminal_receipt(self.plan, self.snapshots, **self._observations(),
            registry_fingerprint=binding, control=self.review["current_control"],
            disposition="forward", schema=RECEIPT_SCHEMA)
        _read_record(mount, receipt_name(self.plan), receipt)
        self._assert_authority(binding)
        return {**receipt, "completion_receipt_sha256": fingerprint(receipt),
                "pending_intent_cleared": True}

    def complete_files(self, source, *, checkpoint=lambda _: None):
        binding, control = self._assert_authority(self.plan["proposed_registry_fingerprint"])
        mount = self.fds["mount"]
        if control == self.review["proposed_control"]:
            # Lost commit reply / restart: no mutation even if a pending
            # journal or unexpected file exists; receipt verifier fails closed.
            return self.verify_forward_receipt()
        if not present(mount) and not completion_present(mount, self.plan):
            self.stage_from(source)
            self.recover(begin=True, checkpoint=checkpoint)
        else:
            self.recover(checkpoint=checkpoint)
        return self.verify_forward_receipt()

    def restore_original(self, *, checkpoint=lambda _: None):
        self._assert_authority(self.plan["current_registry_fingerprint"])
        # Existing original-binding restore path is valid only before a
        # forward completion is committed. Never overwrite a forward receipt.
        return self.recover(begin=False, checkpoint=checkpoint)


def _control_row(conn):
    table = ClientFlowReleaseControl.__table__
    keys = ("stable_release_id", "stable_bundle_sha256", "revision",
            "cutover_enabled", "fleet_open", "fresh_install_open")
    return dict(conn.execute(select(*(table.c[k] for k in keys))
        .where(table.c.id == 1).with_for_update(nowait=True)).mappings().one())


def expected_forward_receipt(review, plan):
    """Derive the exact receipt independently of the privileged observer."""
    snapshots = plan["rotation_snapshots"]
    receipt = terminal_receipt(plan, snapshots,
        active={rid: snapshots[rid] for rid in plan["after"]},
        staged={plan["incoming"]: snapshots[plan["incoming"]]},
        parked={plan["outgoing"]: snapshots[plan["outgoing"]]},
        registry_fingerprint=plan["proposed_registry_fingerprint"],
        control=review["current_control"], disposition="forward", schema=RECEIPT_SCHEMA)
    return {**receipt, "completion_receipt_sha256": fingerprint(receipt),
            "pending_intent_cleared": True}


def apply_peer_verified_control_revision(conn, review, plan, receipt, *, now):
    """CAS after the trusted root coordinator verified the actual receipt.

    The peer owns the real DB locks. The root must verify the files again and
    request commit while still locked. This is not a public admission API.
    """
    require(conn.dialect.name == "postgresql" and conn.in_transaction()
            and isinstance(now, datetime) and now.tzinfo is not None
            and receipt == expected_forward_receipt(review, plan),
            "Locked PostgreSQL correction and exact forward receipt required")
    prior, next_ = review["current_control"], review["proposed_control"]
    control = _control_row(conn)
    require(control in (prior, next_), "Original or rebound closed revision required")
    if control == next_:
        return {"state": "already_rebound", "receipt_sha256": receipt["completion_receipt_sha256"],
                "revision": next_["revision"], "ordinary_distribution_authorized": False}
    table = ClientFlowReleaseControl.__table__
    criteria = [table.c.id == 1, *(table.c[key] == value for key, value in prior.items())]
    result = conn.execute(update(table).where(*criteria).values(
        revision=next_["revision"], updated_at=now, updated_by_user_id=None))
    require(result.rowcount == 1 and _control_row(conn) == next_,
            "Exact correction control compare-and-swap failed")
    return {"state": "rebound_in_transaction", "receipt_sha256": receipt["completion_receipt_sha256"],
            "revision": next_["revision"], "ordinary_distribution_authorized": False}


def rebind_locked_control(conn, rotation, *, now):
    """Same-process adapter; caller holds both filesystem locks through commit."""
    require(isinstance(rotation, ClosedCorrectionRotation)
            and conn.dialect.name == "postgresql" and conn.in_transaction()
            and isinstance(now, datetime) and now.tzinfo is not None,
            "Locked PostgreSQL correction context required")
    binding, control = rotation._assert_authority(rotation.plan["proposed_registry_fingerprint"])
    require(_control_row(conn) == control, "Database/authority control differs")
    receipt = rotation.verify_forward_receipt()
    result = apply_peer_verified_control_revision(conn, rotation.review, rotation.plan, receipt, now=now)
    require(rotation._assert_authority(binding)[1] == rotation.review["proposed_control"],
            "Rebound control observation differs")
    require(rotation.verify_forward_receipt() == receipt, "Correction receipt changed after rebind")
    return result
