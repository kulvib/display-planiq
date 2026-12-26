"""Revalidate bounded I682 records from one successful PR run. No deployment authority."""

import argparse
from collections import Counter
import uuid
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "backend")]
from scripts import clientflow_lab_candidate as preview
from scripts.clientflow_lab_candidate import lab, require
from scripts.clientflow_lab_cycle import TOP, SERVER, LOCAL
from clientflow_release.local_retention import _digest


def validate_cycle(cycle, target):
    require(
        cycle["review_commit"] == target["source_commit"]
        and re.fullmatch("[0-9a-f]{40}", cycle["fixture_commit"])
        and cycle["fixture_commit"] != target["source_commit"]
        and lab.DIGEST.fullmatch(cycle["fixture_bundle_sha256"])
        and cycle["fixture_bundle_sha256"] != target["test_bundle_sha256"]
        and lab.DIGEST.fullmatch(cycle["first_install_sha256"])
        and cycle["installed"] == sorted([TOP, SERVER, LOCAL])
        and cycle["highest_release_sequence"] == 1274
        and cycle["active"] == TOP
        and cycle["health_order"] == [SERVER, TOP, SERVER, TOP, LOCAL, TOP]
        and cycle["test_trust"] is cycle["systemd_simulated"] is True
        and cycle["rollback_authorized"]
        is cycle["counts_as_live"]
        is cycle["production_approved"]
        is False,
        "Unbound signing fixture",
    )
    server, local = cycle["results"]
    require(server["closure_sha256"] != local["closure_sha256"], "Reused closure")
    for result, kind, rid, first in [
        (server, "server", SERVER, "server_old_parked"),
        (local, "local", LOCAL, "journal_durable"),
    ]:
        require(
            result["target"] == rid
            and result["transport"] == kind
            and type(result["downloads"]) is int
            and result["downloads"] == int(kind == "server")
            and result["interruptions"]
            == [
                first,
                "grant_durable",
                "activation_returned",
                "cleanup_state_durable",
                "reinstall_closure_receipt_durable",
                "reinstall_intent",
            ]
            and lab.DIGEST.fullmatch(result["closure_sha256"])
            and result["replay_denied"]
            is result["wrong_purpose_denied"]
            is result["forward_reinstalled"]
            is True,
            "Incomplete rollback cycle",
        )


def release_review(plan):
    """Report the exact closed baseline. Lab records cannot confer approval."""
    from service1.clientflow_rollback_pair_policy import REVIEWED_SERVER_PAIRS, REVIEWED_LOCAL_PAIRS

    catalog = preview.contract.document(ROOT, preview.contract.CATALOG)
    registry, _ = preview.contract.reviewed_predecessor(ROOT)
    preview.contract.closed_catalog(ROOT, registry)
    (stable,) = catalog["releases"]
    require(
        stable["release_id"] == plan.target_id
        and not REVIEWED_LOCAL_PAIRS
        and not REVIEWED_SERVER_PAIRS
        and stable["rollback_allowed"] is False
        and stable["installable"] is False
        and stable["update_allowed"] is False
        and catalog["default_install_version"] is None
        and len(plan.retained) == 3,
        "Distribution policy changed. Reassess the release independently.",
    )
    return dict(
        stable=plan.target_id,
        retained=sorted(plan.retained),
        registry_sha256=plan.registry_sha256,
        security_sha256=plan.security_sha256,
        catalog_sha256=lab.fingerprint(catalog),
        reviewed_server_pairs=0,
        reviewed_local_pairs=0,
        production_approved=False,
    )


def review_routes(plan, records, commit, seen):
    from service1.clientflow_distribution_route import retained_route

    sources = {sid for sid in plan.sources if lab.vm.preparation(plan, sid) == lab.vm.ASSISTED}
    require(
        len(records) == len(sources) == 4 and {r["source"] for r in records} == sources,
        "Incomplete retained delivery routes",
    )
    for record in records:
        ops = record["operations"]
        sid = record["source"]
        require(
            type(ops) is list
            and len(set(ops)) == len(ops) == 2
            and all(str(uuid.UUID(op)) == op and op not in seen for op in ops)
            and lab.DIGEST.fullmatch(record["seal"])
            and lab.fingerprint(record)
            == lab.fingerprint(
                dict(
                    commit=commit,
                    source=sid,
                    route_sha256=lab.fingerprint(retained_route(plan, sid)),
                    operations=ops,
                    seal=record["seal"],
                    permanent=3,
                    downloads=2,
                    host_health_simulated=True,
                    deployment_authorized=False,
                )
            ),
            "Invalid or reused retained path",
        )
        seen.update(ops)


def review_services(plan, archives, routes, commit, seen, domain, customer):
    count = len(plan.sources)
    by_id = {a["source"]: a for a in archives}
    assisted = {r["source"]: r["operations"] for r in routes}
    require(
        len(archives) == len(by_id) == count and set(by_id) == set(plan.sources),
        "Incomplete service matrix",
    )
    observations = []
    identities = {a["proof"]["identity_sha256"] for a in archives}
    for lane in range(lab.LANES):
        cases = [by_id[sid] for sid in lab.sources(plan, lane)]
        media = {a["request"].get("graphics_sha256") for a in cases}
        if lane in (2, 3):
            media.add((domain if lane == 2 else customer)["request"]["graphics_sha256"])
        require(len(media) == 1 and None not in media, "Mixed registered desktop media")
        for a in cases:
            req = a["request"]
            require(
                req["protocol"] == lab.registered.PROTOCOL
                and req["service_route"]["commit"] == commit
                and a["systemd_transaction"] is a["logind_wayland"] is True
                and a["registered_path"] == lab.registered.schedule(req)
                and a["proof"]["service_plan"] == lab.registered.binding(req),
                "Missing registered service proof",
            )
            ops = req["service_route"]["operations"]
            if a["source"] in assisted:
                require(ops == assisted[a["source"]], "Unrelated retained transfer")
            else:
                require(len(ops) == 1 and ops[0] not in seen, "Replayed update")
                seen.update(ops)
            observations.extend(a["registered_path"])
            identities.add(a["proof"]["service_identity"])
    require(
        len(identities) == 2 * count
        and len(observations) == 3 * count + 4
        and sum(s["legacy_status"] for s in observations) == 9
        and all(len({a["proof"][key] for a in archives}) == count for key in lab.registered.FIELDS),
        "Reused credentials or incomplete service history",
    )
    return dict(
        registered_service_paths=len(archives),
        registered_service_observations=len(observations),
        registered_transitions=len(observations) - 2 * len(archives),
        disposable_legacy_status_puts=sum(s["legacy_status"] for s in observations),
        agent_checks=sum(entry["agents"] for entry in observations),
        service_checks=sum(entry["services"] for entry in observations),
        socket_checks=sum(entry["sockets"] for entry in observations),
    )


def rotation(plan, candidate, refs):
    from service1.clientflow_distribution_route import INTERMEDIATE, protected_bridges
    from service1.clientflow_managed_release_registry import load_registry
    from service1.clientflow_rollback_pair_policy import permits, transport_for

    require(
        protected_bridges(load_registry()) == {INTERMEDIATE}
        and plan.retained == {INTERMEDIATE, SERVER, "clientflow-1.4.22-seq-1272"}
        and candidate["target_release_id"] == TOP
        and candidate["target_release_sequence"] == 1274,
        "Unexpected retention policy",
    )
    projected = [INTERMEDIATE, SERVER, TOP]
    pairs = {}
    for kind, tid in (("server", SERVER), ("local", LOCAL)):
        ref = refs[tid]
        require(
            ref["snapshot"]["target_release_id"] == tid
            and transport_for(tid, projected) == kind
            and not permits(candidate, ref["snapshot"], kind, projected),
            "Rollback authority changed",
        )
        pairs[kind] = lab.fingerprint(
            dict(
                source=candidate,
                target=ref["snapshot"],
                target_manifest_sha256=ref["manifest_sha256"],
                target_source_tree_sha256=ref["source_tree_sha256"],
                transport=kind,
            )
        )
    return dict(
        review_only=True,
        pr_candidate_inventory=projected,
        release_slots=len(projected),
        candidate_pair_fingerprints=pairs,
        deletion_authorized=False,
        publication_authorized=False,
        rollback_authorized=False,
    )


def review(records, commit):
    require(
        re.fullmatch("[a-f0-9]{40}", commit)
        and set(records)
        == {
            "PR_CANDIDATE_LANE",
            "PR_ARCHIVE_PAIR",
            "PR_DOMAIN_REBOOT",
            "PR_RETAINED_ROUTE",
            "PR_CUSTOMER_REBOOT",
            "ARCHIVE_REBOOT_OBSERVED",
            "PR_ROLLBACK_PREPARATION",
            "PR_SIGNED_CYCLE",
            "PR_GNOME_GUI",
        },
        "Missing or unknown record family",
    )
    plan = lab.matrix()
    _, rows, refs = preview.contract.general_candidate(ROOT)
    sources = {**plan.sources, plan.target_id: plan.target}
    lanes = records["PR_CANDIDATE_LANE"]
    require(
        all(type(s["lane"]) is int for s in lanes)
        and len(lanes) == 4
        and {s["lane"] for s in lanes} == set(range(4)),
        "Incomplete lanes",
    )
    target = lanes[0]["target"]
    for lane in lanes:
        group = preview.partition(plan, rows, lane["lane"])
        fresh = lane["fresh_install_sha256"]
        require(
            lane["target"] == target
            and lane["sources"] == [r["snapshot"]["target_release_id"] for r in group]
            and all(lane[k] is False for k in (*lab.DENIALS, "canonical_build", "approval_authorized"))
            and lane["host_health_simulated"] is True
            and (lab.DIGEST.fullmatch(fresh) if lane["lane"] == 3 else fresh is None),
            "Mixed review lanes",
        )
    (domain,) = records["PR_DOMAIN_REBOOT"]
    edge = domain["request"]["edge"]
    candidate = edge["target"]
    require(
        domain["request"]["protocol"] == lab.domains.PROTOCOL
        and candidate["source_commit"] == commit
        and target
        == dict(
            release_id=TOP,
            release_sequence=1274,
            source_commit=commit,
            candidate_sha256=candidate["release_candidate_sha256"],
            test_reference=candidate["release_approval_reference"],
            test_bundle_sha256=candidate["bundle_sha256"],
        ),
        "Candidate differs from service guest",
    )
    pairs = records["PR_ARCHIVE_PAIR"]
    require(
        len(pairs) == len(sources) == 23 and {p["source_release_id"] for p in pairs} == set(sources),
        "Incomplete or repeated candidate coverage",
    )
    for pair in pairs:
        source = sources[pair["source_release_id"]]
        require(
            pair["source_bundle_sha256"] == source["bundle_sha256"]
            and pair["source_commit"] == source["source_commit"]
            and pair["candidate_sha256"] == target["candidate_sha256"]
            and pair["test_bundle_sha256"] == target["test_bundle_sha256"]
            and pair["status"] == "PASS"
            and pair["activation_verified"] is pair["direct_forward_certified"] is False
            and all(
                pair[key] is True
                for key in (
                    "staging_transaction_verified",
                    "unsigned_stage_denied",
                    "wrong_hash_denied",
                    "isolated_automatic_recovery_verified",
                    "predecessor_preserved",
                    "wrong_activation_authority_denied",
                    "idempotency_verified",
                    "high_water_verified",
                )
            ),
            "Unverified pair",
        )
    archives = records["ARCHIVE_REBOOT_OBSERVED"]
    require(
        len(archives) == 22
        and {a["source"] for a in archives} == set(plan.sources)
        and len({c["request"]["kit_sha256"] for c in [*archives, domain]}) == 1,
        "Mixed reboot matrix",
    )
    seen = set()
    for case in [*archives, domain]:
        require(
            lab.fingerprint(case) == lab.fingerprint(lab.validate(case["proof"], case["request"], seen)),
            "Unverified guest case",
        )
    require(
        len(seen) == 116 and sum(a["preparation"] == lab.vm.ASSISTED for a in archives) == 4,
        "Incomplete multi-boot receipts",
    )
    transfers = [a["request"].get("delivery") for a in archives if a["preparation"] == lab.vm.ASSISTED]
    require(
        len(transfers) == 4
        and all(t and t["commit"] == commit for t in transfers)
        and len({t["credential_sha256"] for t in transfers}) == 4,
        "Missing or mixed assisted transfers",
    )
    (customer,) = records["PR_CUSTOMER_REBOOT"]
    require(
        customer["request"]["protocol"] == lab.customer.PROTOCOL
        and customer["request"]["edge"] == edge
        and customer["request"]["kit_sha256"] == domain["request"]["kit_sha256"]
        and lab.fingerprint(customer)
        == lab.fingerprint(lab.validate(customer["proof"], customer["request"], seen)),
        "Customer installation differs from release review",
    )
    require(len({c["proof"]["identity_sha256"] for c in archives}) == 22, "Reused enrollment")
    review_routes(plan, records["PR_RETAINED_ROUTE"], commit, seen)
    services = review_services(
        plan, archives, records["PR_RETAINED_ROUTE"], commit, seen, domain, customer
    )
    (rollback,) = records["PR_ROLLBACK_PREPARATION"]
    ref = refs[SERVER]
    require(
        rollback["manifest_sha256"] == ref["manifest_sha256"] == domain["proof"]["local_manifest_sha256"]
        and rollback["source_tree_sha256"]
        == ref["source_tree_sha256"]
        == domain["proof"]["local_source_sha256"]
        and rollback["source_bundle_sha256"] == target["test_bundle_sha256"]
        and rollback["source"] == TOP
        and rollback["target"] == plan.target_id == SERVER
        and rollback["transport"] == "offline"
        and lab.DIGEST.fullmatch(rollback["prepared_runtime_sha256"])
        and rollback["activated"] is rollback["rollback_authorized"] is False
        and rollback["request_sha256"]
        == _digest(
            dict(
                schema_version=2,
                installation_source="server",
                rollback_authorized=False,
                source=candidate,
                target=plan.target,
                target_manifest_sha256=ref["manifest_sha256"],
                target_source_tree_sha256=ref["source_tree_sha256"],
            )
        ),
        "Server and local evidence differ",
    )
    (cycle,) = records["PR_SIGNED_CYCLE"]
    validate_cycle(cycle, target)
    (desktop,) = records["PR_GNOME_GUI"]
    require(
        desktop
        == dict(
            size=[1920, 1080],
            launches=2,
            commit=commit,
            preactivation=True,
            counts_as_live=False,
            desktop_matrix_complete=False,
        ),
        "Wrong desktop proof",
    )
    return dict(
        review_commit=commit,
        candidate_sha256=target["candidate_sha256"],
        pairs=len(pairs),
        reboots=Counter(a["preparation"] for a in archives),
        distinct_boot_ids=50,
        customer_handoff=customer["final_status"],
        registered_archive_identities=len(archives),
        **services,
        retained_delivery_routes=len(records["PR_RETAINED_ROUTE"]),
        rotation=rotation(plan, candidate, refs),
        authenticated_assisted_deliveries=len(transfers),
        agents=domain["domain_agents"],
        required_services=domain["required_services"],
        post_boot_recovery=domain["post_boot_recovery"],
        logind_wayland=domain["logind_wayland"],
        sockets=domain["required_sockets"],
        signed_test_cycles=2,
        preactivation_launches=desktop["launches"],
        registered_gui_sequences=domain["registered_gui_sequences"],
        graphics_sha256=domain["request"]["graphics_sha256"],
        release_review=release_review(plan),
        **lab.DENIALS,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--commit", required=True)
    args = parser.parse_args()
    raw = sys.stdin.buffer.read(512 * 1024 + 1)
    require(0 < len(raw) <= 512 * 1024, "Invalid record size")
    print(
        json.dumps(
            review(json.loads(raw, object_pairs_hook=lab.vm.unique_pairs), args.commit), sort_keys=True
        )
    )
