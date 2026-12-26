"""Registered archive coverage must not be inferred from isolated transactions."""

from copy import deepcopy
import uuid

import pytest

from scripts import clientflow_lab_guest as guest, review_clientflow_lab as review
from scripts.tests.test_clientflow_lab_reboot import request, lab
from service1.clientflow_distribution_route import (
    registered_path,
    select_transition,
    protected_bridges,
    INTERMEDIATE,
)
from service1.clientflow_managed_release_registry import load_registry
from service1 import clientflow_rollback_pair_policy as policy

COMMIT = "a" * 40


def sample(plan, sid, lane):
    req = request(plan, sid)
    req.update(
        protocol=lab.registered.PROTOCOL,
        nonce=lab.fingerprint(sid),
        graphics_sha256=lab.fingerprint(lane),
        service_route=dict(
            commit=COMMIT, operations=[str(uuid.uuid4()) for _ in registered_path(plan, sid)[1:]]
        ),
    )
    if req["preparation"] == lab.vm.ASSISTED:
        req["delivery"] = dict(
            operation=req["uuid"],
            commit=COMMIT,
            credential_sha256=lab.fingerprint(req),
            edge_sha256=lab.fingerprint(req["edge"]),
            successful_downloads=1,
            replay_status=403,
        )
    proof = {k: lab.fingerprint([sid, k]) for k in guest.proof_fields(req)}
    proof.update(
        service_plan=lab.registered.binding(req),
        boot=str(uuid.uuid4()),
        reboot=str(uuid.uuid4()),
        request_sha256=lab.fingerprint(req),
    )
    if "delivery" in req:
        proof["approved_preparer_sha256"] = guest.bridge.checked_record(plan.target)[
            "transaction_sha256"
        ]
    return lab.validate(proof, req, set())


def test_complete_vs_substituted_service_paths():
    plan = lab.matrix()
    cases = [sample(plan, sid, lane) for lane in range(4) for sid in lab.sources(plan, lane)]
    routes = [
        dict(source=a["source"], operations=a["request"]["service_route"]["operations"])
        for a in cases
        if "delivery" in a["request"]
    ]

    def run(items, routes=routes):
        return review.review_services(
            plan,
            items,
            routes,
            COMMIT,
            set(),
            *[dict(request=dict(graphics_sha256=lab.fingerprint(lane))) for lane in (2, 3)],
        )

    result = run(cases)
    counts = {1273: (22, 26, 980, 420), 1274: (23, 27, 1022, 438)}
    assert (result["registered_service_paths"], result["registered_transitions"],
            result["service_checks"], result["agent_checks"]) == counts[plan.target["target_release_sequence"]]
    assert all(not any(a[key] for key in lab.DENIALS) for a in cases)
    for attr in lab.registered.FIELDS:
        bad = deepcopy(cases)
        bad[-1]["proof"][attr] = bad[0]["proof"][attr]
        with pytest.raises(ValueError):
            run(bad)
    for attr, value in [("protocol", guest.PROTOCOL), ("graphics_sha256", "f" * 64)]:
        bad = deepcopy(cases)
        bad[0]["request"][attr] = value
        with pytest.raises(ValueError):
            run(bad)
    with pytest.raises(ValueError):
        run(cases, [dict(r, operations=r["operations"][::-1]) for r in routes])
    with pytest.raises(ValueError):
        run(cases[:-1])
    with pytest.raises(ValueError):
        lab.validate(cases[0]["proof"], cases[1]["request"], set())


def test_transition_requires_full_stable_history_and_free_capacity():
    plan = lab.matrix()
    for sid in plan.sources:
        path = registered_path(plan, sid)
        for i, snap in enumerate(path[:-1]):
            kwargs = dict(
                active=snap["target_release_id"],
                highest=snap["target_release_sequence"],
                staged=None,
                busy=False,
                pending=False,
                permanent={r["target_release_id"]: r["bundle_sha256"] for r in path[: i + 1]},
            )
            assert select_transition(plan, sid, snap, **kwargs) == path[i + 1]
    sid = lab.sources(plan, 0)[0]
    source, via, target = registered_path(plan, sid)

    def step(**kwargs):
        return select_transition(
            plan,
            sid,
            via,
            **dict(
                dict(
                    active=INTERMEDIATE,
                    highest=1255,
                    staged=None,
                    busy=False,
                    pending=False,
                    permanent={sid: source["bundle_sha256"], INTERMEDIATE: via["bundle_sha256"]},
                ),
                **kwargs,
            ),
        )

    assert step() == target
    for changes in [
        dict(active=sid),
        dict(highest=True),
        dict(highest=1273),
        dict(staged="x"),
        dict(pending=True),
        dict(busy=True),
        dict(permanent={INTERMEDIATE: via["bundle_sha256"]}),
        dict(permanent={sid: "0" * 64}),
        dict(permanent={r["target_release_id"]: r["bundle_sha256"] for r in (source, via, target)}),
    ]:
        with pytest.raises(ValueError):
            step(**changes)


def test_closed_rotation_and_server_precedence(monkeypatch):
    plan = lab.matrix()
    reg = load_registry()
    assert protected_bridges(reg) == {INTERMEDIATE}
    with pytest.raises(ValueError):
        protected_bridges(dict(reg, retained_release_ids=list(plan.retained - {INTERMEDIATE})))
    target = plan.sources[INTERMEDIATE]
    pair = plan.target["bundle_sha256"], target["bundle_sha256"]
    assert not policy.permits(plan.target, target, "server", plan.retained)
    monkeypatch.setattr(policy, "REVIEWED_LOCAL_PAIRS", {pair})
    assert not policy.permits(plan.target, target, "local", plan.retained)
    assert policy.permits(plan.target, target, "local", plan.retained - {INTERMEDIATE})
    assert not policy.permits(plan.target, target, "server", plan.retained)
    monkeypatch.setattr(policy, "REVIEWED_SERVER_PAIRS", {pair})
    assert policy.permits(plan.target, target, "server", plan.retained)
    assert not policy.permits(plan.target, dict(target, bundle_sha256="b" * 64), "server", plan.retained)


def test_bridge_is_rechecked_against_locked_predecessor_after_loading_successor(monkeypatch):
    from service1 import clientflow_distribution as distribution
    from service1 import clientflow_release_security_policy as security

    old = load_registry()
    monkeypatch.setattr(distribution, "load_registry", lambda: pytest.fail("Loaded successor instead"))
    assert protected_bridges(old) == {INTERMEDIATE}
    actual = security.read_release_security_policy()
    monkeypatch.setattr(
        security,
        "read_release_security_policy",
        lambda: dict(actual, revoked_release_ids=[INTERMEDIATE]),
    )
    with pytest.raises(ValueError):
        protected_bridges(old)


def test_closed_successor_rotation_rechecks_bridge_and_every_client(monkeypatch, promoted_1273):
    """Synthetic successor only. Exercise the real prior registry and both planner boundaries."""
    from service1 import clientflow_distribution as distribution
    from service1 import clientflow_fleet_successor_planning as fleet
    from service1.clientflow_managed_release_registry import closed_managed_catalog, release_record
    from service1.clientflow_rollback_archive_reference import load_reference
    from service1.clientflow_release_security_policy import read_release_security_policy

    old, plan = load_registry(), lab.matrix()
    stable = plan.target_id
    incoming = "clientflow-1.4.24-seq-1274"
    source = release_record(old, stable)
    snap = dict(
        plan.target,
        target_version="1.4.24",
        target_release_sequence=1274,
        target_release_id=incoming,
        release_approval_reference="TEST-ONLY",
        source_commit="d" * 40,
        bundle_sha256="b" * 64,
        release_candidate_sha256="c" * 64,
    )
    candidate = dict(
        snapshot=snap,
        release=dict(
            source["release"],
            version="1.4.24",
            max_current_version="1.4.23",
            release_id=incoming,
            revision=incoming,
            release_sequence=1274,
        ),
        approval=dict(approval_run_id=1, github_release_tag="TEST-ONLY", installer_sha256="a" * 64),
    )
    rows = load_reference(old)["verified"] + [
        dict(
            snapshot=snap,
            approval_run_id=1,
            asset_id=1,
            github_release_id=1,
            tag="TEST-ONLY",
            manifest_sha256="1" * 64,
            source_tree_sha256="2" * 64,
            downloaded_bytes_verified=True,
        )
    ]
    supported = {**plan.sources, stable: plan.target}
    pairs = [
        dict(
            source_release_id=rid,
            source_bundle_sha256=s["bundle_sha256"],
            source_commit=s["source_commit"],
            candidate_id=incoming,
            candidate_sha256=snap["release_candidate_sha256"],
            status="PASS",
            activation_verified=False,
            direct_forward_certified=False,
            **dict.fromkeys(fleet.MATRIX_PASS, True),
        )
        for rid, s in supported.items()
    ]
    control = dict(
        stable_release_id=stable,
        stable_bundle_sha256=plan.target["bundle_sha256"],
        revision=plan.revision + 1,
        cutover_enabled=False,
        fleet_open=False,
        fresh_install_open=False,
    )
    clients = dict(enumerate(supported, 1))
    db = dict(
        database_snapshot_complete=True,
        blockers=[],
        required_artifacts=[stable],
        stable_release_id=stable,
        control_revision=control["revision"],
        retained_contract=sorted(plan.retained),
        clients={
            cid: dict(release_id=rid, online=False, evidence="durable_installation")
            for cid, rid in clients.items()
        },
    )
    survey = dict(
        installed=clients,
        installed_high_water={
            cid: supported[rid]["target_release_sequence"] for cid, rid in clients.items()
        },
        trusted_collection_required=True,
        rotation_authorized=False,
        deletion_authorized=False,
    )
    shared = dict(
        database=db,
        survey=survey,
        security_policy=read_release_security_policy(),
        available_bytes=snap["bundle_size"] + fleet.RESERVE,
    )

    def compile_plan():
        return fleet.compile_closed_successor(
            old,
            catalog=closed_managed_catalog(old, stable),
            control=control,
            candidate=candidate,
            archive_rows=rows,
            verified_render={rid: supported[rid] for rid in plan.retained},
            preparation_pairs=pairs,
            **shared,
        )

    result = compile_plan()
    assert result["after"] == [INTERMEDIATE, stable, incoming]
    assert result["outgoing"] == "clientflow-1.4.22-seq-1272"
    assert not result["rotation_authorized"] and not result["deletion_authorized"]
    monkeypatch.setattr(distribution, "load_registry", lambda: result["registry_draft"])

    def revalidate():
        return fleet.validate_live_fleet_dependencies(
            old,
            result,
            verified_archive={rid: supported[rid] for rid in plan.retained} | {incoming: snap},
            **shared,
        )

    assert revalidate()["fleet_count"] == 23
    db["required_artifacts"].append(result["outgoing"])
    with pytest.raises(ValueError, match="Protected"):
        compile_plan()
    with pytest.raises(ValueError, match="Protected"):
        revalidate()


def test_remote_desktop_blocking_start_is_single_use_and_bound_to_boot(tmp_path):
    import sys
    from pathlib import Path
    from scripts.clientflow_lab_registered import LegacyStatus

    plan = lab.matrix()
    src = plan.sources[INTERMEDIATE]
    release = tmp_path / INTERMEDIATE
    (release / "runtime/bin").mkdir(parents=True)
    (release / "runtime/bin/python").symlink_to(sys.executable)
    gate = LegacyStatus([src, plan.target], release)
    path = "/api/remote-desktop-agent/clients/424242/status"
    report = dict(
        schema_version=1,
        boot_id=Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
        observed_state="online",
        status_payload={},
    )
    credential = str(uuid.uuid4())
    grant = gate.issue(credential)
    assert grant["credential_id"] == credential and grant["domain"] == "remote_desktop"
    token = "Bearer " + grant["access_token"]
    assert gate.issue(credential) is None
    for args in [
        (path, "Bearer incorrect", report),
        (path, token, dict(report, boot_id=str(uuid.uuid4()))),
        (path.replace("status", "control"), token, report),
    ]:
        with pytest.raises(ValueError):
            gate.accept(*args)
    gate.accept(path, token, report)
    assert gate.received == [INTERMEDIATE] and gate.issue(credential) is None
    with pytest.raises(ValueError):
        gate.accept(path, token, report)
    assert LegacyStatus([plan.target], release).issue(credential) is None


def test_registered_desktops_do_not_compete_for_the_same_cores(tmp_path):
    assert lab.batch_width(True, tmp_path, registered_desktop=True) == 1
    for protocol, cores in [(lab.registered.PROTOCOL, "4"), (lab.PROTOCOL, "2")]:
        args = lab.command(tmp_path, dict(uuid=str(uuid.uuid4()), protocol=protocol))
        assert args[args.index("-smp") + 1] == cores
        assert args[args.index("-nic") + 1] == "none"
