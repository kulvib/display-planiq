"""I670. Evidence contracts only. Synthetic rows do not represent field tests."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import uuid

import pytest

from scripts import clientflow_distribution_vm as vm
from service1 import clientflow_distribution as dist
from service1 import clientflow_distribution_fleet as fleet
from service1.clientflow_rotation_planning import fingerprint

NOW = datetime(2026, 12, 25, 17, tzinfo=timezone.utc)
ROOT = Path(__file__).resolve().parents[2] / "backend/service1"
RUNTIME = "1" * 40


def test_registry_independent_of_storage():
    plan = dist.matrix()
    top = plan.target["target_release_sequence"]
    count = {1273: 22, 1274: 23}[top]
    assert len(plan.sources) == count
    assert {s["target_release_sequence"] for s in plan.sources.values()} == set(range(1250, top)) - {1253}
    assert len(plan.retained) == 3 and len(set(plan.sources) - plan.retained) == count - 2
    assert len({fingerprint(plan.edge(s)) for s in plan.sources}) == count
    with pytest.raises(ValueError):
        plan.edge("clientflow-1.4.3-seq-1253")


@pytest.mark.parametrize("case", ["missing", "extra", "wrong", "floor", "revoked", "reused"])
def test_invalid_scope_cannot_shrink_denominator(case):
    registry = dist.load_registry()
    security = dist.read_release_security_policy()
    if case == "missing":
        registry["transitions"].pop()
    if case == "extra":
        registry["transitions"].append(registry["transitions"][-1])
    if case == "wrong":
        registry["transitions"][-1]["revision"] += 1
    if case == "floor":
        security["minimum_safe_release_sequence"] = 1251
    if case == "revoked":
        security["revoked_release_ids"] = [registry["active"]["target_release_id"]]
    if case == "reused":
        registry["releases"][0]["snapshot"]["bundle_sha256"] = registry["releases"][1]["snapshot"][
            "bundle_sha256"
        ]
    with pytest.raises(ValueError):
        dist.compile_matrix(registry, security)


def proof(sid, index):
    return dict(
        source=sid,
        journal_sha256=fingerprint([index, "update"]),
        recovery_sha256=fingerprint([index, "recovery"]),
        failed_deployment_id=str(uuid.uuid4()),
    )


def test_direct_original_history_only():
    plan = dist.matrix()
    newest = list(plan.sources)[-1]
    measured = {3: proof(newest, 3), 4: proof(newest, 4)}
    result = dist.direct_coverage(plan, measured)
    assert result["authenticated_update_count"] == result["live_recovery_count"] == 1
    assert len(result["paths"]) == len(plan.sources) and len(result["blockers"]) == 2
    measured = {i: proof(s, i) for i, s in enumerate(plan.sources, 1)}
    assert dist.direct_coverage(plan, measured)["blockers"] == []
    for key in ("journal_sha256", "recovery_sha256", "failed_deployment_id"):
        reused = deepcopy(measured)
        reused[2][key] = reused[1][key]
        with pytest.raises(ValueError):
            dist.direct_coverage(plan, reused)
    measured[1].update(recovery_sha256=None, failed_deployment_id=None)
    assert dist.direct_coverage(plan, measured)["blockers"] == ["incomplete_live_recovery_coverage"]


def observation(plan):
    data = dict(
        runtime_commit=RUNTIME,
        source_commit=plan.target["source_commit"],
        release_id=plan.target_id,
        observed_at=NOW.isoformat(),
        observed_client_count=1,
        deployment_authorized=False,
        promotion_authorized=False,
        all_required_checks_passed=True,
        blockers=[],
        checks={k: {"pass": 1, "fail": 0, "not_observed": 0} for k in dist.GATES},
    )
    data["qualification_counts"] = dist.aggregate_counts(data)
    return data


@pytest.mark.parametrize("gate", dist.GATES)
def test_all_33_including_calendar_are_independently_required(gate):
    plan = dist.matrix()
    report = observation(plan)
    assert dist.verify_observation(plan, report, runtime=RUNTIME, now=NOW)["gate_counts"]["pass"] == 33
    report["checks"][gate] = {"pass": 0, "fail": 0, "not_observed": 1}
    with pytest.raises(ValueError):
        dist.verify_observation(plan, report, runtime=RUNTIME, now=NOW)
    report.update(all_required_checks_passed=False, blockers=[gate])
    report["qualification_counts"] = dist.aggregate_counts(report)
    assert dist.verify_observation(plan, report, runtime=RUNTIME, now=NOW)["gate_counts"]["pass"] == 32


@pytest.mark.parametrize("change", ["runtime_commit", "release_id", "source_commit", "observed_at"])
def test_stale_pass_is_not_reusable(change):
    plan = dist.matrix()
    report = observation(plan)
    report[change] = (NOW - timedelta(seconds=121)).isoformat() if change == "observed_at" else "0" * 40
    with pytest.raises(ValueError):
        dist.verify_observation(plan, report, runtime=RUNTIME, now=NOW)


@pytest.mark.parametrize("ordinary", [True, False])
def test_modes_must_agree_without_opening_closed_projection(ordinary, promoted_1273):
    plan = dist.matrix()
    catalog = json.loads((ROOT / "clientflow_release_catalog.json").read_bytes())
    original = deepcopy(catalog)
    revision = plan.revision + (2 if ordinary else 1)
    control = dict(
        revision=revision,
        stable_release_id=plan.target_id,
        fleet_open=ordinary,
        cutover_enabled=ordinary,
        fresh_install_open=False,
        stable_bundle_sha256=plan.target["bundle_sha256"],
    )
    projection = dict(
        control,
        phase="standard_baseline",
        managed_catalog=True,
        authorization_active=False,
        rollback_available=False,
        stable_version=plan.target["target_version"],
        client_inventory_complete=True,
        active_deployments_complete=True,
        closed_standard_transition_pending=False,
        successor_pilot_review_available=False,
        standard_order_review_available=ordinary,
        available_releases=[
            dict(
                release_id=plan.target_id,
                version=plan.target["target_version"],
                status="stable",
                deployment_authorized=ordinary,
            )
        ],
    )
    args = dict(catalog=catalog, control=control, projection=projection, ordinary=ordinary)
    if ordinary:
        with pytest.raises(ValueError):
            dist.verify_mode(plan, **args)
        args["approved_revision"] = revision
        with pytest.raises(ValueError):
            dist.verify_mode(plan, **args)
        catalog["managed_closed_standard"] = False
        catalog["releases"][0]["update_allowed"] = True
    assert dist.verify_mode(plan, **args) == ("ordinary" if ordinary else "closed")
    for key in ("fresh_install_open", "fleet_open", "cutover_enabled", "client_inventory_complete"):
        copy = deepcopy(args)
        copy["projection"][key] = not projection[key]
        with pytest.raises(ValueError):
            dist.verify_mode(plan, **copy)
    if ordinary:
        control["fresh_install_open"] = projection["fresh_install_open"] = True
        catalog["default_install_version"] = plan.target["target_version"]
        catalog["retention_policy"]["max_installable_versions"] = 1
        catalog["releases"][0].update(installable=True, install_modes=["fresh_install", "in_place_update"])
        with pytest.raises(ValueError):
            dist.verify_mode(plan, **args)
        review = dict(operation="fresh_install", revision=revision, target=plan.target,
                      registry_sha256=plan.registry_sha256, security_sha256=plan.security_sha256,
                      catalog_sha256=fingerprint(catalog))
        assert dist.verify_mode(plan, **args, fresh_review=review) == "ordinary_with_fresh_install"
        for key in review:
            with pytest.raises(ValueError):
                dist.verify_mode(plan, **args, fresh_review={**review, key: None})
        catalog["releases"][0]["installable"] = False
        with pytest.raises(ValueError):
            dist.verify_mode(plan, **args, fresh_review=review)
    assert original == json.loads((ROOT / "clientflow_release_catalog.json").read_bytes())


@pytest.mark.parametrize("size", [100, 200])
def test_bounded_mixed_fleet_reconnect_and_scope(size):
    plan = dist.matrix()
    sources = list(plan.sources)
    clients = {
        i: dict(
            organization_id=i % 5 + 1,
            release_id=sources[i % len(sources)],
            online=i % 3 != 0,
            busy=False,
            evidence="durable_installation",
        )
        for i in range(1, size + 1)
    }
    orders = {
        i: dict(requested_at=NOW, organization_id=c["organization_id"], release_id=c["release_id"])
        for i, c in clients.items()
    }
    changes = [
        ("organization_id", 9),
        ("release_id", "unknown"),
        ("online", None),
        ("busy", True),
        ("evidence", "unclassified_registration"),
    ]
    for index, (key, value) in enumerate(changes, 1):
        clients[index][key] = value
    orders[6]["requested_at"] -= timedelta(days=1)
    active = {7, 8}

    def run():
        return fleet.preview_fleet(
            plan, clients, verified_sources=set(sources), active=active, selected=orders, now=NOW
        )

    first = run()
    assert not first["deployment_authorized"] and sum(first["counts"].values()) == size
    assert list(first["clients"].values())[:8] == [
        "expired",
        "organization_changed",
        "source_changed",
        "unverified",
        "conflict",
        "unverified",
        "in_progress",
        "in_progress",
    ]
    assert first["counts"]["revalidate"] == 2 and first["counts"]["waiting_capacity"] > 0
    assert first["clients"][9] == "waiting_offline"
    clients[9]["online"] = True
    assert run()["clients"][9] == "revalidate"
    active.update((10, 11))
    assert "revalidate" not in run()["counts"]
    assert run() == run()
    orders[999] = orders[9]
    with pytest.raises(ValueError):
        run()


def test_expiry_never_cancels_admitted_or_machine_work(monkeypatch):
    calls = []
    monkeypatch.setitem(
        sys.modules,
        "service1.clientflow_deployments",
        SimpleNamespace(cancel_deployment=lambda *a, **k: calls.append(k["deployment_id"])),
    )
    row = SimpleNamespace(
        id="test",
        state="authorized",
        requested_by_user_id=1,
        requested_at=NOW.replace(tzinfo=None),
        completed_at=None,
    )
    assert fleet.order_window(None, row, now=NOW)
    assert not fleet.order_window(None, row, now=NOW + fleet.QUEUE_WINDOW)
    row.state = "activating"
    with pytest.raises(ValueError):
        fleet.order_window(None, row, now=NOW + fleet.QUEUE_WINDOW)
    row.state, row.requested_by_user_id = "authorized", None
    with pytest.raises(ValueError):
        fleet.order_window(None, row, now=NOW + fleet.QUEUE_WINDOW)
    assert calls == ["test"]


def test_retention_and_server_precedence():
    plan = dist.matrix()
    prev, older, oldest = list(plan.sources)[-3:][::-1]
    known = {**plan.sources, plan.target_id: plan.target}
    inv = {s: known[s]["bundle_sha256"] for s in (plan.target_id, prev, older, oldest)}
    args = dict(inventory=inv, active=plan.target_id, previous=prev, complete=True, protected=set())
    assert fleet.retention(plan, **args)["review_candidates"] == [oldest]
    assert fleet.rollback_route(plan, prev, verified_server=inv, verified_local=inv) == "server"
    assert fleet.rollback_route(plan, older, verified_server={}, verified_local=inv) == "local"
    with pytest.raises(ValueError):
        fleet.rollback_route(plan, prev, verified_server={}, verified_local=inv)
    for change in (
        dict(complete=False),
        dict(protected={older, oldest}),
        dict(inventory={**inv, oldest: "x"}),
    ):
        result = fleet.retention(plan, **{**args, **change})
        assert result["blockers"] and not result["deletion_authorized"] and not result["review_candidates"]


def lab_fixture(plan, source):
    request = dict(
        protocol=vm.PROTOCOL,
        preparation=vm.preparation(plan, source),
        runner_sha256=vm.runner_digest(),
        uuid=str(uuid.uuid4()),
        edge=plan.edge(source),
        image_sha256=fingerprint([source, "image"]),
        nonce=fingerprint([source, "nonce"]),
    )
    exchange = dict(
        source=source,
        source_sha256=plan.sources[source]["bundle_sha256"],
        target=plan.target_id,
        target_sha256=plan.target["bundle_sha256"],
        journal_sha256=fingerprint([source, "journal"]),
        credential_sha256=fingerprint([source, "credential"]),
        authenticated_downloads=2,
        events=vm.EVENTS,
    )
    result = dict(
        request=request,
        preparation=request["preparation"],
        boot=str(uuid.uuid4()),
        reboot=str(uuid.uuid4()),
        active=plan.target_id,
        restored=source,
        interruption="staged_sigkill_resumed",
        failure="health_check",
        high_water=plan.target["target_release_sequence"],
        identity_sha256="a" * 64,
        prepared_runtime_sha256=fingerprint([source, "prepared"]),
        exchange=exchange,
        services=["source", "restored", "target", "rebooted"],
        graphs=[
            dict(
                release_id=rid,
                services=12,
                sockets=8,
                units_sha256=fingerprint(rid),
                enrollment_sha256=fingerprint([source, "enrolled"]),
            )
            for rid in (source, source, source, plan.target_id, plan.target_id)
        ],
    )
    return result


def test_guest_proof_binds_source_target_fault_downloads_and_reboot(tmp_path):
    plan = dist.matrix()
    source = list(plan.sources)[-1]
    result = lab_fixture(plan, source)
    exchange = result["exchange"]
    request = result["request"]
    case = dict(vm.validate_result(result, request), proof=result)
    assert case["source"] == source
    batch = tmp_path / "report.json"
    batch.write_text(json.dumps(vm.summary(plan, [case], [])))
    images = {rid: fingerprint(rid) for rid in plan.sources}
    with pytest.raises(ValueError):
        vm.collect([batch], images)
    images[source] = request["image_sha256"]
    merged = vm.collect([batch], images)
    assert not merged["vm_matrix_complete"] and not merged["counts_as_live"]
    with pytest.raises(ValueError):
        vm.collect([batch, batch], images)
    for change in (
        dict(interruption=None),
        dict(prepared_runtime_sha256=""),
        dict(high_water=float(plan.target["target_release_sequence"])),
        dict(reboot=result["boot"]),
        dict(high_water=plan.target["target_release_sequence"] - 1),
        dict(services=[]),
        dict(request={**request, "nonce": "0" * 64}),
        dict(restored=plan.target_id),
        dict(exchange={**exchange, "authenticated_downloads": 1}),
        dict(exchange={**exchange, "events": vm.EVENTS[::-1]}),
    ):
        with pytest.raises(ValueError):
            vm.validate_result({**result, **change}, request)


def test_no_guest_host_bridge_or_unverified_media(tmp_path):
    cmd = vm.command("overlay", "approved", "proof", "config", str(uuid.uuid4()))
    assert cmd[cmd.index("-nic") + 1] == "none"
    assert "readonly=on" in " ".join(cmd) and "-virtfs" not in cmd
    path = tmp_path / "image"
    path.write_bytes(b"test")
    alias = tmp_path / "alias"
    alias.symlink_to(path)
    for p in (path, alias):
        with pytest.raises(ValueError):
            vm.verified_file(p, "0" * 64)
    with pytest.raises(ValueError):
        vm.verified_file(path, "0" * 64, size=1)


def test_closed_33_and_distribution_have_independent_verdicts():
    plan = dist.matrix()
    report = observation(plan)
    report["observed_at"] = datetime.now(timezone.utc).isoformat()
    coverage = dict(
        dist.direct_coverage(plan, {3: proof(list(plan.sources)[-1], 3)}),
        target=plan.target_id,
        registry_sha256=plan.registry_sha256,
        security_sha256=plan.security_sha256,
        revision=plan.revision + 1,
    )
    result = dist.distribution_report(report, coverage, RUNTIME)
    assert result["gate_counts"]["pass"] == 33 and result["authenticated_update_count"] == 1
    assert set(result["blockers"]) == {
        "missing_authenticated_direct_updates",
        "incomplete_live_recovery_coverage",
        "selected_rollback_review_required",
        "ordinary_server_rollback_pair_missing",
        "ordinary_local_rollback_pair_missing",
        "ordinary_fresh_install_review_required",
        "fresh_qualification_not_observed",
    }
    assert all(result[k] is False for k in dist.NO_GRANT)
    with pytest.raises(ValueError):
        dist.distribution_report(report, dict(coverage, revision=plan.revision), RUNTIME)


def test_authenticated_local_rollback_dependency_survives_retention():
    plan = dist.matrix()
    latest, middle, old = list(plan.sources)[-3:][::-1]
    inventory = dict(
        active_release_id=plan.target_id,
        previous_release_id=latest,
        highest_release_sequence=plan.target["target_release_sequence"],
        records=[plan.target, plan.sources[latest], plan.sources[middle], plan.sources[old]],
    )
    rollback = dict(state="observed", candidates=[dict(source="local", sequence=plan.sources[old]["target_release_sequence"])])
    result = dist.review_local(plan, inventory, rollback, complete=True)
    assert old in result["keep"] and result["review_candidates"] == [middle]
    rollback["candidates"].append(dict(source="local", sequence=plan.sources[middle]["target_release_sequence"]))
    result = dist.review_local(plan, inventory, rollback, complete=True)
    assert result["blockers"] and result["review_candidates"] == []
    rollback["candidates"].append(dict(source="local", sequence=plan.sources[latest]["target_release_sequence"]))
    with pytest.raises(ValueError):
        dist.review_local(plan, inventory, rollback, complete=True)


def test_blocked_paths_remain_in_matrix_and_cannot_reenter_after_reconnect():
    from service1.clientflow_distribution_seals import MISSING, review_matrix, require_supported_preparation

    plan = dist.matrix()
    status = review_matrix(plan)
    assert len(status) == len(plan.sources)
    assert {plan.sources[s]["target_release_sequence"] for s in status if status[s]} == {
        1250,
        1251,
        1252,
        1254,
    }
    for sid, snap in plan.sources.items():
        policy = SimpleNamespace(target=plan.target, source=snap)
        if status[sid]:
            with pytest.raises(ValueError, match=MISSING):
                require_supported_preparation(policy)
            req = lab_fixture(plan, sid)["request"]
            assert req["preparation"] == vm.ASSISTED
            vm.validate_request(req)
            with pytest.raises(ValueError):
                vm.validate_request(dict(req, preparation="native_preparation"))
            args = dict(organization_id=1, release_id=sid)
            result = fleet.preview_fleet(
                plan,
                {1: dict(args, online=True, evidence="durable_installation", busy=False)},
                verified_sources={sid},
                active=set(),
                selected={1: dict(args, requested_at=NOW)},
                now=NOW,
            )
            assert result["clients"] == {1: MISSING}
        else:
            require_supported_preparation(policy)
    policy.source = dict(snap, source_commit="0" * 40)
    with pytest.raises(ValueError):
        require_supported_preparation(policy)


def test_pinned_target_verifier_rejects_missing_and_changed_receipts():
    from scripts import audit_clientflow_distribution_seals as audit

    target = dist.matrix().target
    raw = (audit.ROOT / audit.MODULE).read_bytes()
    assert audit.inspect_producer(target, raw)
    with pytest.raises(ValueError):
        audit.inspect_producer(target, raw + b" ")
    assert audit.verify_consumer(target) == ["seal_missing", "seal_mismatch", "matching_fixture_accepted"]


def test_no_outdated_runner_or_duplicate_json_keys(tmp_path):
    path = tmp_path / "map"
    path.write_text('{"one":1,"one":2}')
    with pytest.raises(ValueError):
        vm.read_json(path, 4096)
    with pytest.raises(ValueError):
        vm.read_json(path, 1)
    plan = dist.matrix()
    req = lab_fixture(plan, list(plan.sources)[-1])["request"]
    for change in (dict(protocol="clientflow-disposable-systemd-v1"), dict(runner_sha256="0" * 64)):
        with pytest.raises(ValueError):
            vm.validate_request(dict(req, **change))


def test_all_eligible_checkpoint_reuse_cannot_shrink_denominator(tmp_path):
    plan = dist.matrix()
    images = {sid: fingerprint([sid, "image"]) for sid, v in vm.review_matrix(plan).items() if not v}
    assert len(images) == len(plan.sources) - 4
    files = []
    for sid in images:
        data = lab_fixture(plan, sid)
        case = dict(vm.validate_result(data, data["request"]), proof=data)
        vm.checkpoint(tmp_path, plan, case)
        assert vm.previous_case(tmp_path, plan, sid, images) == case
        with pytest.raises(FileExistsError):
            vm.checkpoint(tmp_path, plan, case)
        files.append(tmp_path / (sid + ".json"))
    result = vm.collect(files, images)
    assert len(result["completed"]) == len(plan.sources) - 4 and result["required"] == len(plan.sources)
    assert len(result["missing_sources"]) == 4 and not result["vm_matrix_complete"]
    assert not result["counts_as_live"] and not any(result[k] for k in dist.NO_GRANT)
    broken = json.loads(files[-1].read_bytes())
    broken["completed"][0]["proof"]["prepared_runtime_sha256"] = "f" * 64
    files[-1].write_text(json.dumps(broken))
    with pytest.raises(ValueError):
        vm.previous_case(tmp_path, plan, sid, images)
    with pytest.raises(ValueError):
        vm.collect(files, images)


def test_resume_runs_once_then_rechecks_each_result_without_starting_guests(tmp_path, monkeypatch):
    plan = dist.matrix()
    sid = list(plan.sources)[-1]
    images = {sid: fingerprint([sid, "image"])}
    calls = []

    def execute(base, target, edge, digest, scratch):
        calls.append(edge)
        data = lab_fixture(plan, sid)
        return dict(vm.validate_result(data, data["request"]), proof=data)

    target = tmp_path / (plan.target_id + ".tar")
    target.write_bytes(b"fixture")
    tmp_path.chmod(0o700)
    monkeypatch.setattr(vm, "host_blockers", lambda: [])
    monkeypatch.setattr(vm, "verified_file", lambda path, *a, **k: path.stat())
    monkeypatch.setattr(vm, "execute", execute)
    result = vm.run(tmp_path, images, selected=sid, resume=True)
    assert vm.run(tmp_path, images, selected=sid, resume=True) == result
    with pytest.raises(ValueError):
        vm.run(tmp_path, {sid: "a" * 64}, selected=sid, resume=True)
    assert calls == [plan.edge(sid)]


def test_assisted_lab_cannot_claim_native_or_ordinary_qualification(tmp_path):
    plan = dist.matrix()
    images, paths = {}, []
    for sid in plan.sources:
        data = lab_fixture(plan, sid)
        req = data["request"]
        other = "native_preparation" if req["preparation"] == vm.ASSISTED else vm.ASSISTED
        with pytest.raises(ValueError):
            vm.validate_request(dict(req, preparation=other))
        with pytest.raises(ValueError):
            vm.validate_result(dict(data, preparation=other), req)
        case = dict(vm.validate_result(data, req), proof=data)
        vm.checkpoint(tmp_path, plan, case)
        images[sid] = req["image_sha256"]
        paths.append(tmp_path / (sid + ".json"))
    result = vm.collect(paths, images)
    assert result["vm_matrix_complete"] and result["required"] == len(plan.sources)
    assert len(result["assisted_sources"]) == 4
    assert result["assisted_sources"] == sorted(result["native_preparation_blockers"])
    assert not result["counts_as_live"] and not result["direct_forward_certified"]
    assert not any(result[k] for k in dist.NO_GRANT)


def test_preflight_separates_absent_and_corrupt_inputs_without_writes(tmp_path, monkeypatch):
    plan = dist.matrix()
    images = {sid: fingerprint(sid) for sid in plan.sources}
    tmp_path.chmod(0o700)
    monkeypatch.setattr(vm, "host_blockers", lambda: ["kvm_unavailable"])
    first, second = list(images)[:2]
    base = tmp_path / (first + ".raw")
    base.write_bytes(b"bad")
    link = tmp_path / (second + ".raw")
    link.symlink_to(base)
    result = vm.preflight(tmp_path, images)
    assert not result["ready_for_lab"] and "kvm_unavailable" in result["host_blockers"]
    assert result["invalid_inputs"] == [first, second]
    assert set(result["missing_inputs"]) == (set(plan.sources) - {first, second}) | {plan.target_id}
    assert set(tmp_path.iterdir()) == {link, base}
    tmp_path.chmod(0o755)
    with pytest.raises(ValueError):
        vm.preflight(tmp_path, images)


def test_legacy_requires_exact_operation_and_never_adopts_an_existing_tree(tmp_path, monkeypatch):
    from scripts import clientflow_legacy_preparation as bridge

    monkeypatch.syspath_prepend(str(vm.ROOT / "client/release/lib"))
    from clientflow_release import transaction as tx

    plan = dist.matrix()
    sid = next(s for s in plan.sources if vm.preparation(plan, s) == vm.ASSISTED)
    native = next(s for s in plan.sources if vm.preparation(plan, s) != vm.ASSISTED)
    operation = str(uuid.uuid4())
    tmp_path.chmod(0o700)
    layout = tx.Layout(tmp_path)
    edge = plan.edge(sid)
    with pytest.raises(ValueError, match="legacy edge"):
        bridge.context(layout, plan.edge(native), operation)
    with pytest.raises(ValueError, match="legacy edge"):
        bridge.context(layout, dict(edge, policy_revision=0), operation)
    tx.install_coordinator.claim(
        owner="update_clientflow",
        operation_id=operation,
        root=layout.path("/var/lib/clientflow/install-coordinator"),
    )
    with pytest.raises(ValueError, match="operation binding"):
        bridge.context(layout, edge, str(uuid.uuid4()))
    artifact = tmp_path / "synthetic"
    with artifact.open("xb") as handle:
        handle.truncate(plan.target["bundle_size"])
    artifact.chmod(0o600)
    state = tx._initial_state()
    state["highest_release_sequence"] = edge["source"]["target_release_sequence"]
    monkeypatch.setattr(bridge, "context", lambda *a: (tx, state))
    monkeypatch.setattr(
        tx, "stage_bundle", lambda *a, **k: pytest.fail("Attempted to adopt existing bytes")
    )
    orphan = layout.releases / plan.target_id
    orphan.mkdir(parents=True)
    with pytest.raises(ValueError, match="Fresh preparation"):
        bridge.prepare(layout, edge, operation, artifact)
    orphan.rmdir()
    state["installed"][plan.target_id] = {}
    with pytest.raises(ValueError, match="Fresh preparation"):
        bridge.prepare(layout, edge, operation, artifact)


def test_offline_legacy_proof_gets_no_repository_credential():
    import yaml

    workflow = yaml.safe_load((vm.ROOT / ".github/workflows/release-archive-audit.yml").read_text())
    steps = workflow["jobs"]["verify"]["steps"]
    fetch, replay = [
        step for step in steps if "verify_clientflow_legacy_preparation.py" in step.get("run", "")
    ]
    assert "download" in fetch["run"] and list(fetch["env"]) == ["GH_TOKEN"]
    assert "env" not in replay and "replay" in replay["run"] and "clientflow-runtime-proof" in replay["run"]
    assert steps[0]["with"]["persist-credentials"] is False
    assert workflow["permissions"] == {"contents": "read", "actions": "read"}


@pytest.mark.parametrize(
    "index,key,bad",
    [
        (0, "services", True),
        (1, "sockets", 0),
        (2, "units_sha256", "b" * 64),
        (3, "release_id", "unknown"),
        (4, "units_sha256", "a" * 64),
        (4, "enrollment_sha256", "0" * 64),
    ],
)
def test_enrolled_graph_is_mandatory_across_update_recovery_and_boot(index, key, bad):
    plan = dist.matrix()
    data = lab_fixture(plan, next(iter(plan.sources)))
    data["graphs"][index][key] = bad
    with pytest.raises(ValueError):
        vm.validate_result(data, data["request"])


def test_clean_install_retention_never_guesses_a_predecessor():
    plan = dist.matrix()
    inv = {plan.target_id: plan.target["bundle_sha256"]}
    args = dict(active=plan.target_id, previous=None, inventory=inv, protected=set(), complete=True)
    result = fleet.retention(plan, **args)
    assert result["keep"] == [plan.target_id] and not result["blockers"]
    sid = next(iter(plan.sources))
    inv[sid] = plan.sources[sid]["bundle_sha256"]
    result = fleet.retention(plan, **args)
    assert result["blockers"] and not result["review_candidates"]


def test_server_rotation_protects_active_dependencies_and_reviewed_pairs(monkeypatch):
    from service1 import clientflow_rollback_pair_policy as pairs

    plan = dist.matrix()
    observed = fleet.server_rotation(plan, [])
    assert observed["permanent_limit"] == 3 and not observed["oldest_required"]
    oldest = observed["retained"][0]
    assert fleet.server_rotation(plan, [oldest])["oldest_required"]
    monkeypatch.setattr(
        pairs,
        "REVIEWED_SERVER_PAIRS",
        frozenset({(plan.target["bundle_sha256"], plan.sources[oldest]["bundle_sha256"])}),
    )
    protected = fleet.server_rotation(plan, [])
    assert protected["oldest_required"] and not protected["deletion_authorized"]
    with pytest.raises(ValueError):
        fleet.server_rotation(plan, ["unknown"])


def test_closed_review_recomputes_each_deficit_and_rejects_replaced_paths():
    plan = dist.matrix()
    report = observation(plan)
    report["observed_at"] = datetime.now(timezone.utc).isoformat()
    coverage = dict(
        dist.direct_coverage(plan, {3: proof(list(plan.sources)[-1], 3)}),
        target=plan.target_id,
        registry_sha256=plan.registry_sha256,
        security_sha256=plan.security_sha256,
        revision=plan.revision + 1,
        blockers=[],
    )
    result = dist.distribution_report(report, coverage, RUNTIME)
    assert not result["production_authorized"]
    assert all(len(v) == len(plan.sources) - 1 for v in result["outstanding_sources"].values())
    assert "missing_authenticated_direct_updates" in result["blockers"]
    assert {"ordinary_server_rollback_pair_missing", "ordinary_local_rollback_pair_missing",
            "ordinary_fresh_install_review_required", "fresh_qualification_not_observed"} <= set(result["blockers"])
    for change in (
        dict(authenticated_update_count=True),
        dict(live_recovery_count=len(plan.sources)),
        dict(paths=coverage["paths"][:-1]),
        dict(paths=coverage["paths"][:1] * len(plan.sources)),
    ):
        with pytest.raises(ValueError):
            dist.distribution_report(report, {**coverage, **change}, RUNTIME)
