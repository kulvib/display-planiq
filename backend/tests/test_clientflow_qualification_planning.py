from copy import deepcopy

import pytest

from service1.clientflow_managed_release_registry import (
    RegistryDenied, closed_managed_catalog, load_registry, release_record,
)
from service1.clientflow_qualification_planning import propose_qualification
from service1.clientflow_successor_planning import propose_successor


def inputs():
    from scripts.tests.qualification_registry_fixture import baseline_registry
    current = baseline_registry()
    current["active"]["enabled"] = False
    active = current["active"]
    source = release_record(current, active["target_release_id"])
    stable = release_record(current, active["source_release_id"])["snapshot"]
    candidate = deepcopy(source)
    version = source["snapshot"]["target_version"]
    seq = max(row["snapshot"]["target_release_sequence"] for row in current["releases"]) + 1
    parts = version.split(".")
    parts[-1] = str(int(parts[-1]) + 1)
    new_version = ".".join(parts)
    incoming = f"clientflow-{new_version}-seq-{seq}"
    candidate["snapshot"].update(target_release_id=incoming, target_version=new_version,
        target_release_sequence=seq, bundle_sha256="b"*64)
    candidate["release"].update(release_id=incoming, revision=incoming, version=new_version,
        release_sequence=seq, min_current_version=version, max_current_version=version)
    candidate["approval"]["github_release_tag"] = incoming + "-approved"
    render = {rid: release_record(current, rid)["snapshot"] for rid in current["retained_release_ids"]}
    control = dict(stable_release_id=stable["target_release_id"], stable_bundle_sha256=stable["bundle_sha256"],
        revision=active["revision"], cutover_enabled=False, fleet_open=False, fresh_install_open=False)
    database = dict(database_snapshot_complete=True, blockers=[], control_revision=control["revision"],
        stable_release_id=control["stable_release_id"], retained_contract=list(render),
        clients={19: dict(release_id=active["target_release_id"], online=True, evidence="durable_installation")})
    opts = dict(control=control, candidate=candidate, client_id=19, database=database,
        verified_render=render, verified_archive={**render, incoming: candidate["snapshot"]},
        security_policy=dict(minimum_safe_release_sequence=1239, revoked_release_ids=[]),
        free_bytes=candidate["snapshot"]["bundle_size"]+1000000, reserve_bytes=1000000)
    return current, opts


def test_qualification_preserves_active_contract_and_all_history():
    current, opts = inputs()
    before = deepcopy(current)
    plan = propose_qualification(current, **opts)
    assert current == before
    assert plan["registry"]["active"] == before["active"]
    assert plan["registry"]["retained_release_ids"] == before["retained_release_ids"]
    assert plan["registry"]["releases"][:-1] == before["releases"]
    assert plan["registry"]["transitions"][:-1] == before["transitions"]
    assert plan["qualification_revision"] == before["active"]["revision"]+1
    assert plan["order_evidence"]["client_id"] == 19
    assert not any(v for k, v in plan.items() if k.endswith("_authorized"))


@pytest.mark.parametrize("case", ["open", "stale", "incomplete", "unknown", "offline",
    "missing_archive", "bad_bytes", "capacity", "revoked", "bad_client", "active_order", "open_fleet"])
def test_qualification_denies_unsafe_inputs(case):
    current, opts = inputs()
    if case == "open":
        current["active"]["enabled"] = True
    elif case == "stale":
        opts["database"]["control_revision"] += 1
    elif case == "incomplete":
        opts["database"]["database_snapshot_complete"] = False
    elif case == "unknown":
        opts["database"]["clients"][20] = {"release_id": None}
    elif case == "offline":
        opts["database"]["clients"][19]["online"] = False
    elif case == "missing_archive":
        del opts["verified_archive"][opts["candidate"]["snapshot"]["target_release_id"]]
    elif case == "bad_bytes":
        rid = opts["candidate"]["snapshot"]["target_release_id"]
        opts["verified_archive"][rid] = {**opts["verified_archive"][rid], "bundle_sha256": "e"*64}
    elif case == "capacity":
        opts["free_bytes"] -= 1
    elif case == "revoked":
        opts["security_policy"]["revoked_release_ids"] = [opts["candidate"]["snapshot"]["target_release_id"]]
    elif case == "bad_client":
        opts["client_id"] = True
    elif case == "active_order":
        opts["database"]["blockers"] = ["outstanding_release_or_system_authority"]
    else:
        opts["control"]["fleet_open"] = True
    with pytest.raises(RegistryDenied):
        propose_qualification(current, **opts)


def test_preregistered_candidate_can_be_planned_for_later_rotation_without_duplicate_history():
    current, opts = inputs()
    qualification = propose_qualification(current, **opts)
    registered = qualification["registry"]
    stable = qualification["source"]
    control = {**opts["control"], "stable_release_id": stable["target_release_id"],
               "stable_bundle_sha256": stable["bundle_sha256"], "revision": qualification["qualification_revision"]}
    result = propose_successor(registered, catalog=closed_managed_catalog(registered, stable["target_release_id"]),
        control=control, candidate=opts["candidate"], certified_sources=[stable["target_release_id"]],
        security_policy=opts["security_policy"], verified_archive=opts["verified_archive"])
    assert result["registry"]["releases"] == registered["releases"]
    assert result["registry"]["transitions"] == registered["transitions"]
    assert result["incoming"] == qualification["temporary_release_id"]
    assert not result["rotation_authorized"]
