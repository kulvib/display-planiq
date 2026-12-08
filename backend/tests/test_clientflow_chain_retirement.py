"""Real disposable filesystem tests for cross-generation retirement."""
from copy import deepcopy
import hashlib
import os

import pytest

from scripts import clientflow_fleet_successor_startup as fleet
from scripts import clientflow_chain_retirement_startup as startup
from service1.clientflow_chain_retirement import (
    compile_scope, journal_scope, observe_scope, retire_scope, verify_alias_graph,
)
from service1.clientflow_rotation_filesystem import RotationStop
from service1.clientflow_rotation_journal import _publish_record, receipt_name
from service1.clientflow_rotation_transaction import WORKSPACE, DIR_FLAGS
from test_clientflow_closed_correction_transaction import fleet_fixture, open_rotation


AUTH = {"registry_sha256": "a" * 64, "dependency_sha256": "b" * 64,
        "survey_id": "12345678-1234-1234-1234-123456789abc"}


def test_current_source_chain_is_exact_and_generic():
    plans = fleet.scopes()
    scopes = startup.reviewed_scopes(plans[-1][2])
    assert len(scopes) == len(plans) + 2
    assert scopes[-1]["plan"] == plans[-1][2]
    assert all(scope["receipt"]["disposition"] == "forward" for scope in scopes)
    assert [row["area"] for row in scopes[0]["rows"]] == ["staged", "parked", "prepared"]
    assert len({scope["token"] for scope in scopes}) == len(scopes)


@pytest.mark.parametrize("cut", ["intent_durable", "removed_0", "removed_1", "completion_durable"])
def test_restart_accepts_only_exact_retirement_prefix(tmp_path, cut):
    current, review, mount, source, state = fleet_fixture(tmp_path)
    with open_rotation(current, review, mount, state) as rotation:
        receipt = rotation.complete_files(source)
        plan = rotation.plan
    state["control"] = deepcopy(review["proposed_control"])
    scope = compile_scope(plan, review["current_control"])
    active = {rid: plan["rotation_snapshots"][rid] for rid in plan["after"]}
    original = (mount / receipt_name(plan)).read_bytes()
    mfd = os.open(mount, DIR_FLAGS)
    sfd = os.open("store", DIR_FLAGS, dir_fd=mfd)
    try:
        def interrupt(label):
            if label == cut:
                raise InterruptedError(label)
        kw = dict(artifact_owner=os.geteuid(), active_snapshots=active,
                  verified_archive=plan["rotation_snapshots"], authority=AUTH,
                  observe_authority=lambda: AUTH)
        with pytest.raises(InterruptedError):
            retire_scope(mfd, sfd, scope, checkpoint=interrupt, **kw)
        with pytest.raises(RotationStop, match="authority"):
            if cut == "completion_durable":
                # Even an already complete scope must observe current authority.
                retire_scope(mfd, sfd, scope, **{**kw, "observe_authority": lambda: {}})
            else:
                retire_scope(mfd, sfd, scope, **{**kw, "authority": {**AUTH,
                    "dependency_sha256": "c" * 64}})
        # Actual production restart verifier understands the separate journal.
        with open_rotation(current, review, mount, state) as rotation:
            assert rotation.complete_files(source) == receipt
        done = retire_scope(mfd, sfd, scope, **kw)
        assert done == retire_scope(mfd, sfd, scope, **kw)
        assert not journal_scope(mfd, [scope])
        assert observe_scope(mfd, sfd, scope, artifact_owner=os.geteuid())["completed"]
        assert (mount / receipt_name(plan)).read_bytes() == original
        assert {p.stem for p in (mount / "store").glob("*.tar")} == set(active)
    finally:
        os.close(sfd)
        os.close(mfd)


def linked_generations(tmp_path):
    """Two real reviewed plan shapes, synthetic small bytes and linked names."""
    selected = fleet.scopes()[:2]
    assert len(selected) == 2
    scopes, payloads = [], {}
    for _, review, original in selected:
        plan = deepcopy(original)
        for rid, snap in plan["rotation_snapshots"].items():
            raw = ("fixture " + rid).encode() * 32
            payloads[rid] = raw
            snap.update(bundle_size=len(raw), bundle_sha256=hashlib.sha256(raw).hexdigest())
        plan["incoming_snapshot"] = plan["rotation_snapshots"][plan["incoming"]]
        plan["outgoing_snapshot"] = plan["rotation_snapshots"][plan["outgoing"]]
        control = {**review["current_control"], "stable_bundle_sha256":
                   plan["rotation_snapshots"][plan["stable_release_id"]]["bundle_sha256"]}
        scopes.append(compile_scope(plan, control))
    mount = tmp_path / "mount"
    mount.mkdir(mode=0o700)
    store = mount / "store"
    store.mkdir(mode=0o700)
    work = mount / WORKSPACE
    work.mkdir(mode=0o700)
    mfd = os.open(mount, DIR_FLAGS)
    try:
        paths = {}
        last = scopes[-1]["plan"]
        active = {rid: last["rotation_snapshots"][rid] for rid in last["after"]}
        for rid in active:
            path = store / (rid + ".tar")
            path.write_bytes(payloads[rid])
            paths[rid] = path
        for scope in scopes:
            operation = work / scope["token"]
            operation.mkdir(mode=0o700)
            for area in ("staged", "parked"):
                (operation / area).mkdir(mode=0o700)
            for row in scope["rows"]:
                path = operation / row["area"] / row["name"]
                rid = row["snapshot"]["target_release_id"]
                if rid in paths:
                    os.link(paths[rid], path)
                else:
                    path.write_bytes(payloads[rid])
                    paths[rid] = path
            _publish_record(mfd, receipt_name(scope["plan"]), scope["receipt"])
    finally:
        os.close(mfd)
    return mount, scopes, active


def test_cross_generation_graph_preserves_active_and_reclaims_last_links(tmp_path):
    mount, scopes, active = linked_generations(tmp_path)
    mfd = os.open(mount, DIR_FLAGS)
    sfd = os.open("store", DIR_FLAGS, dir_fd=mfd)
    try:
        owner = os.geteuid()
        archive = {row["snapshot"]["target_release_id"]: row["snapshot"]
                   for scope in scopes for row in scope["rows"]}
        states = verify_alias_graph(mfd, sfd, scopes, active, artifact_owner=owner)
        assert all(not state["completed"] for state in states)
        # A link outside the reviewed graph must prevent admission.
        path = mount / "store" / (next(iter(active)) + ".tar")
        os.link(path, mount / "unknown.tar")
        with pytest.raises(RotationStop, match="Unreviewed hardlink"):
            verify_alias_graph(mfd, sfd, scopes, active, artifact_owner=owner)
        (mount / "unknown.tar").unlink()
        for scope in scopes:
            kw = dict(artifact_owner=owner, active_snapshots=active,
                      authority=AUTH, observe_authority=lambda: AUTH)
            with pytest.raises(RotationStop, match="archive"):
                retire_scope(mfd, sfd, scope, verified_archive={}, **kw)
            retire_scope(mfd, sfd, scope, verified_archive=archive, **kw)
        assert all(state["completed"] for state in verify_alias_graph(
            mfd, sfd, scopes, active, artifact_owner=owner))
        assert not list((mount / WORKSPACE).rglob("*.tar"))
        assert all(path.stat().st_nlink == 1 for path in (mount / "store").glob("*.tar"))
    finally:
        os.close(sfd)
        os.close(mfd)


def test_missing_private_name_without_intent_is_not_success(tmp_path):
    mount, scopes, active = linked_generations(tmp_path)
    scope = scopes[0]
    row = scope["rows"][0]
    (mount / WORKSPACE / scope["token"] / row["area"] / row["name"]).unlink()
    mfd = os.open(mount, DIR_FLAGS)
    sfd = os.open("store", DIR_FLAGS, dir_fd=mfd)
    try:
        with pytest.raises(RotationStop, match="missing without"):
            verify_alias_graph(mfd, sfd, scopes, active, artifact_owner=os.geteuid())
    finally:
        os.close(sfd)
