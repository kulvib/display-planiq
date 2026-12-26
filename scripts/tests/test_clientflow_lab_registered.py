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
    assert result["registered_service_paths"] == 22 and result["registered_transitions"] == 26
    assert result["service_checks"] == 980 and result["agent_checks"] == 420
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
