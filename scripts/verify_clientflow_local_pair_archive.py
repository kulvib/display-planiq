#!/usr/bin/env python3
"""Prove a selected local rollback pair using actual approved archive bytes.

This is an isolated engineering proof, not a physical rollback, signature,
release approval or a way to create or backfill a real installation seal.
The source is the exact reviewed successor commit, not mutable main.
"""
from __future__ import annotations

import argparse
import ast
from copy import deepcopy
import hashlib
import json
import os
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
from types import ModuleType
from uuid import NAMESPACE_URL, uuid4, uuid5

ROOT = Path(__file__).resolve().parents[1]
FLAGS = ("actual_client_rollback_verified", "actual_activation_verified",
         "direct_forward_certified", "rollback_authorized", "reinstall_authorized",
         "promotion_authorized", "deployment_authorized", "rotation_authorized",
         "deletion_authorized", "registry_write_authorized")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def scope(source_id):
    """Select the immutable post-rotation registration, never live retention by guess."""
    from service1.clientflow_fleet_review_chain import reviewed_chain
    from service1.clientflow_managed_release_registry import validate_registry
    from service1.clientflow_rotation_planning import fingerprint

    entries = [entry for entry in reviewed_chain()
               if entry["review"]["registry_draft"]["active"]["target_release_id"] == source_id]
    require(len(entries) == 1, "Exact successor review required")
    entry = entries[0]
    predecessor = validate_registry(entry["predecessor"])
    registry = validate_registry(entry["review"]["registry_draft"])
    active = registry["active"]
    from service1.clientflow_managed_release_registry import require_closed_managed_binding

    review = entry["review"]
    prior, proposed = review["current_control"], review["proposed_control"]
    # A closed promotion consumes its own control revision between registrations.
    require_closed_managed_binding(predecessor, review["catalog_unchanged"], prior)
    require_closed_managed_binding(registry, review["catalog_unchanged"], proposed)
    require(active["enabled"] is False
            and active["revision"] == prior["revision"] + 1
            and proposed == dict(prior, revision=active["revision"]),
            "Closed successor scope differs")
    before = set(predecessor["retained_release_ids"])
    after = set(registry["retained_release_ids"])
    require(len(before) == len(after) == 3 and after - before == {source_id},
            "Unexpected retained successor transition")
    records = {row["snapshot"]["target_release_id"]: row for row in registry["releases"]}
    reference = {row["snapshot"]["target_release_id"]: row for row in entry["reference"]["verified"]}
    ids = before | {source_id}
    require(ids <= set(reference) and ids <= set(records)
            and all(reference[rid]["snapshot"] == records[rid]["snapshot"]
                    and reference[rid]["downloaded_bytes_verified"] is True for rid in ids),
            "Exact independently reviewed archives required")
    source = records[source_id]["snapshot"]
    edges = {edge["source_release_id"] for edge in registry["transitions"]
             if edge["target_release_id"] == source_id and edge["revision"] == active["revision"]}
    archived = set(registry.get("archived_qualification_ids", []))
    local = sorted((before - after) & edges - archived)
    require(bool(local) and all(records[rid]["snapshot"]["target_release_sequence"]
                               < source["target_release_sequence"] for rid in local),
            "No reviewed local-only return edge in supplied archives")
    previous = max(after - {source_id}, key=lambda rid: records[rid]["snapshot"]["target_release_sequence"])
    require(previous not in local and previous not in archived, "Non-selected predecessor required")
    return {"registry_sha256": fingerprint(registry), "source_id": source_id,
            "source_commit": source["source_commit"], "previous_id": previous,
            "local_targets": local, "references": {rid: reference[rid] for rid in sorted(ids)}}


RECOVERY_COMPONENTS = {
    "guard_sha256": "libexec/qualification-health-guard.py",
    "unit_sha256": "systemd/clientflow-stable-rollback-promote.service",
}


def recovery_component_expectations(plan, *, root=ROOT, read_git=None):
    """Read static review data without importing runtime/database modules."""
    if read_git is None:
        from scripts.verify_clientflow_1257_archive import _git_bytes
        read_git = lambda commit, path: _git_bytes("show", commit + ":" + path)
    tree = ast.parse((root / "backend/service1/clientflow_machine_recovery_exercise.py").read_text())
    assignments = [node for node in tree.body if isinstance(node, ast.Assign)
                   and any(isinstance(target, ast.Name) and target.id == "REVIEW_PINS"
                           for target in node.targets)]
    require(len(assignments) == 1, "Missing static recovery pin inventory")
    pins = ast.literal_eval(assignments[0].value)
    matches = [pin for pin in pins if pin["target_release_id"] == plan["source_id"]]
    require(len(matches) <= 1, "Ambiguous recovery pin")
    if not matches:
        # Before exercise admission verify the actual pair against both
        # original commits. This read-only audit creates no machine pin.
        if plan["source_id"] != "clientflow-1.4.24-seq-1274":
            return {}
        from service1.clientflow_closed_selection import SUCCESSOR_REGISTRY
        require(plan["registry_sha256"] == SUCCESSOR_REGISTRY
                and plan["previous_id"] == "clientflow-1.4.23-seq-1273",
                "Unexpected recovery review")
        expected = {}
        for rid in (plan["source_id"], plan["previous_id"]):
            commit = plan["references"][rid]["snapshot"]["source_commit"]
            expected[rid] = {}
            for path in RECOVERY_COMPONENTS.values():
                raw = read_git(commit, "client/" + path)
                require(0 < len(raw) <= 128 * 1024, "Invalid recovery component")
                expected[rid][path] = hashlib.sha256(raw).hexdigest()
        require(expected[plan["source_id"]] == expected[plan["previous_id"]],
                "Recovery components changed before review")
        return expected
    pin = matches[0]
    source, previous = plan["source_id"], plan["previous_id"]
    refs = plan["references"]
    require(pin["source_release_id"] == previous and pin["registry_sha256"] == plan["registry_sha256"]
            and pin["target_source_commit"] == refs[source]["snapshot"]["source_commit"]
            and pin["source_bundle_sha256"] == refs[previous]["snapshot"]["bundle_sha256"]
            and pin["target_bundle_sha256"] == refs[source]["snapshot"]["bundle_sha256"],
            "Recovery pin differs from exact reviewed pair")
    result = {}
    for rid in (source, previous):
        commit = refs[rid]["snapshot"]["source_commit"]
        result[rid] = {}
        for key, path in RECOVERY_COMPONENTS.items():
            raw = read_git(commit, "client/" + path)
            require(0 < len(raw) <= 128 * 1024 and hashlib.sha256(raw).hexdigest() == pin[key],
                    "Recovery pin differs from original Git component")
            result[rid][path] = pin[key]
    return result


def verify_recovery_components(release, expected):
    for path, digest in expected.items():
        component = release / "client-runtime" / path
        require(component.is_file() and not component.is_symlink()
                and 0 < component.stat().st_size <= 128 * 1024
                and hashlib.sha256(component.read_bytes()).hexdigest() == digest,
                "Approved recovery component bytes differ")


def download_inputs(directory, source_id, *, reuse=None):
    """Independently download the exact registered archives, without authority."""
    from service1.clientflow_fleet_review_chain import reviewed_chain
    from scripts.verify_clientflow_managed_archive import (
        download, registered_metadata, verify_download,
    )

    plan = scope(source_id)
    entries = [entry for entry in reviewed_chain()
               if entry["review"]["draft_registry_fingerprint"] == plan["registry_sha256"]]
    require(len(entries) == 1, "Exact successor archive review required")
    rows = {row["snapshot"]["target_release_id"]: row
            for row in entries[0]["review"]["registry_draft"]["releases"]}
    require(all(rows[rid]["snapshot"] == ref["snapshot"]
                for rid, ref in plan["references"].items()),
            "Registered archive snapshots differ")
    directory.mkdir(mode=0o700, parents=False, exist_ok=False)
    evidence = []
    for rid, ref in plan["references"].items():
        row = rows[rid]
        metadata = registered_metadata(row)
        require(all(metadata[key] == ref[key] for key in
                    ("github_release_id", "asset_id", "tag", "approval_run_id")),
                "Registered archive metadata differs")
        path = directory / (rid + ".tar")
        cached = reuse / path.name if reuse is not None else None
        if cached is not None and (cached.exists() or cached.is_symlink()):
            require(reuse.is_dir() and not reuse.is_symlink()
                    and cached.is_file() and not cached.is_symlink()
                    and cached.stat().st_size == ref["snapshot"]["bundle_size"],
                    "Unsafe same-run archive")
            # Reuse only bytes. Recheck metadata, full digest, verified TAR,
            # manifest, source tree and immutable reference for every input.
            shutil.copyfile(cached, path)
        else:
            download(metadata["asset_id"], path, ref["snapshot"]["bundle_size"])
        observed = {**metadata, **verify_download(path, row),
                    "snapshot": row["snapshot"], "downloaded_bytes_verified": True}
        require(observed == ref and registered_metadata(row) == metadata,
                "Registered archive byte evidence differs")
        evidence.append(observed)
    with (directory / "references.json").open("x", encoding="utf-8") as handle:
        json.dump(evidence, handle, sort_keys=True)
    read_inputs(directory, plan)
    print("APPROVED_LOCAL_PAIR_ARCHIVES_DOWNLOADED=PASS_NOT_AUTHORIZED")


def read_inputs(directory, plan):
    ids = set(plan["references"])
    require(directory.is_dir() and not directory.is_symlink()
            and {p.name for p in directory.iterdir()} == {"references.json", *(rid + ".tar" for rid in ids)}
            and all(p.is_file() and not p.is_symlink() for p in directory.iterdir()),
            "Unexpected approved archive inputs")
    path = directory / "references.json"
    require(0 < path.stat().st_size <= 2_000_000, "Archive evidence exceeds bound")
    rows = json.loads(path.read_bytes())
    require(isinstance(rows, list) and len(rows) == len(ids)
            and {r["snapshot"]["target_release_id"]: r for r in rows} == plan["references"],
            "Archive observations differ from immutable reference")


def private_json(path, value):
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    path.write_text(json.dumps(value, sort_keys=True, separators=(",", ":")), encoding="utf-8")
    path.chmod(0o600)


def worker(source_root, directory, plan):
    """Unprivileged subprocess: no systemd, network, signing or live paths."""
    require(os.geteuid() != 0 and sys.flags.isolated and sys.dont_write_bytecode
            and not os.environ.get("GH_TOKEN") and not os.environ.get("GITHUB_TOKEN"),
            "Require isolated credential-free worker")
    source_root = source_root.resolve(strict=True)
    sys.path[:0] = [str(source_root / "client/release/lib"), str(source_root / "backend")]
    from clientflow_release import transaction as txn
    from clientflow_release import local_retention as retention
    from clientflow_release import managed_rollback_preparation as prep
    from clientflow_release import managed_rollback_execution as execution
    from clientflow_release_format import archive

    for module in (txn, retention, prep, execution, archive):
        require(Path(module.__file__).resolve().is_relative_to(source_root),
                "Module resolved outside approved source")
    source_id = plan["source_id"]
    source_ref = plan["references"][source_id]
    previous_id = plan["previous_id"]
    targets = plan["local_targets"]
    require(source_id != previous_id and previous_id not in targets and source_id not in targets,
            "Local pair must differ from active and previous")
    with tempfile.TemporaryDirectory(prefix="cf-local-pair-") as work:
        layout = txn.Layout(root=Path(work))
        layout.releases.mkdir(parents=True)
        layout.state_root.mkdir(parents=True, mode=0o700)
        state = txn._initial_state()
        state.update(active_release_id=source_id, previous_release_id=previous_id,
                     highest_release_sequence=source_ref["snapshot"]["target_release_sequence"])

        # Construct only disposable installed fixtures from independently approved TARs.
        # The seal is recorded at fresh preparation; never repair or bless an existing tree.
        for rid in (source_id, previous_id, *targets):
            ref = plan["references"][rid]
            snap = ref["snapshot"]
            manifest, payload, size, digest, handle = txn.open_verified_bundle(
                directory / (rid + ".tar"), require_deployable=True,
                required_install_mode=txn.INSTALL_MODE_UPDATE)
            with handle:
                require(size == snap["bundle_size"] and digest == snap["bundle_sha256"]
                        and manifest["release_id"] == rid
                        and manifest["version"] == snap["target_version"]
                        and manifest["release_sequence"] == snap["target_release_sequence"]
                        and txn._manifest_digest(manifest) == ref["manifest_sha256"],
                        "Exact approved TAR identity differs")
                provenance = txn._manifest_provenance(manifest, bundle_size=size, bundle_sha256=digest)
                require(provenance == {key: snap[key] for key in ("bundle_size", "bundle_sha256",
                    "release_approval_reference", "release_candidate_sha256", "source_commit")},
                    "Approved source provenance differs")
                with tempfile.TemporaryDirectory(prefix="extract-", dir=work) as stage:
                    extracted = txn.extract_verified_payload(payload, Path(stage) / "payload",
                        expected_root=manifest["payload"]["root"])
                    payload.assert_unchanged()
                    release = layout.releases / rid
                    os.replace(extracted, release)
                retention._tree(release, owner=os.geteuid(), device=layout.releases.lstat().st_dev)
                require(retention._bounded_source_tree(release) == ref["source_tree_sha256"],
                        "Extracted source differs from independent archive")
                txn._validate_release_tree(release, manifest)
                verify_recovery_components(release, plan.get("recovery_components", {}).get(rid, {}))
                txn.prepare_runtime(release, manifest)
                txn.atomic_write_json(release / "release-manifest.json", manifest, mode=0o444)
                txn._validate_prepared_release_tree(release, manifest)
                require(retention._bounded_source_tree(release) == ref["source_tree_sha256"],
                        "Preparation changed approved source")
                txn._make_immutable(release)
                state["installed"][rid] = {"version": manifest["version"],
                    "release_sequence": manifest["release_sequence"],
                    "manifest_sha256": ref["manifest_sha256"], **provenance,
                    "prepared_runtime_sha256": txn._prepared_runtime_digest(release)}

        raw = (layout.releases / source_id / "client-runtime/libexec/managed-rollback-controller.py").read_bytes()
        expected = (source_root / "approved-dispatcher.py").read_bytes()
        require(0 < len(raw) <= 128 * 1024 and raw == expected,
                "Archived dispatcher differs from exact approved Git source")
        dispatcher_sha = hashlib.sha256(raw).hexdigest()
        dispatch = ModuleType("approved_local_pair_dispatch")
        exec(compile(raw, "approved-dispatcher.py", "exec"), dispatch.__dict__)
        stable = layout.stable_updater_root / "managed-rollback-controller.py"
        stable.parent.mkdir(parents=True)
        stable.write_bytes(raw)
        stable.chmod(0o555)
        dropin = layout.unit_root / "clientflow-update-controller.service.d/70-planiq-managed-rollback.conf"
        dropin.parent.mkdir(parents=True)
        dropin.write_bytes(b"[Service]\nExecStart=\nExecStart=/usr/bin/python3 -I /usr/lib/clientflow/updater/managed-rollback-controller.py\n")
        dropin.chmod(0o444)
        private_json(layout.path("/var/lib/clientflow/update-controller/state.json"),
                     {"schema_version": 1, "phase": "idle", "deployment": None,
                      "previous_release_id": None, "reboot_boundary": None})
        layout.active.symlink_to("releases/" + source_id)
        txn.save_state(layout, state)

        def data_for(operation):
            inventory, state_sha = prep._observe(layout, operation, owner=os.geteuid())
            return {"operation": operation, "inventory": inventory,
                    "state_sha256": state_sha, "cancellation": None}

        pairs = []
        for rid in targets:
            opid = str(uuid4())
            doc = {"schema_version": 2, "operation_id": opid, "installation_source": "local",
                   "source": source_ref["snapshot"], "target": plan["references"][rid]["snapshot"],
                   "highest_release_sequence": state["highest_release_sequence"],
                   "rollback_authorized": False,
                   "coordination_id": str(uuid5(NAMESPACE_URL,
                       "planiq-display:manual-rollback:v1:permit:" + opid))}
            operation = {"request": doc, "request_sha256": dispatch.digest(doc)}
            data = data_for(operation)
            require(data["inventory"]["previous_release_id"] == previous_id,
                    "Selected local target must not be the previous pointer")
            rows = execution._pair(layout, data, os.geteuid())
            expected_rows = [{"release_id": name,
                "manifest_sha256": plan["references"][name]["manifest_sha256"],
                "source_tree_sha256": plan["references"][name]["source_tree_sha256"],
                "prepared_runtime_sha256": state["installed"][name]["prepared_runtime_sha256"]}
                for name in sorted((source_id, rid))]
            require(rows == expected_rows, "Actual local execution pair differs from archive")

            # Real verifier must deny missing and different preparation seals.
            for reason in ("seal_missing", "seal_mismatch"):
                altered = deepcopy(state)
                if reason == "seal_missing":
                    altered["installed"][rid].pop("prepared_runtime_sha256")
                else:
                    actual = state["installed"][rid]["prepared_runtime_sha256"]
                    altered["installed"][rid]["prepared_runtime_sha256"] = ("0" if actual[0] != "0" else "1") + actual[1:]
                txn.save_state(layout, altered)
                try:
                    execution._pair(layout, data_for(operation), os.geteuid())
                except txn.RuntimeIntegrityError as exc:
                    require(exc.reason == reason, "Unexpected local seal rejection")
                else:
                    raise ValueError("Invalid local preparation seal accepted")
                finally:
                    txn.save_state(layout, state)

            # Exercise code selection against the actual sealed roots. Pointer and
            # closure changes below are synthetic journal transitions, NOT execution.
            data = data_for(operation)
            journal = layout.root / dispatch.JOURNAL
            closure_path = layout.root / dispatch.REINSTALL_CLOSURE
            private_json(journal, data)
            release = layout.releases / source_id
            command = [str(release / "runtime/bin/python"), "-I", "-B", "-c",
                       dispatch.ENTRY, str(release / "release/lib")]
            require(dispatch.controller_command(layout.root) == command,
                    "Selected local rollback dispatcher differs")
            simulated = deepcopy(state)
            simulated["activation_intent"] = {"release_id": rid,
                "previous_release_id": source_id, "manual_rollback_permit_id": opid}
            txn.save_state(layout, simulated)
            layout.active.unlink()
            layout.active.symlink_to("releases/" + rid)
            require(dispatch.controller_command(layout.root) == command,
                    "Controller lost at simulated local activation boundary")
            simulated.update(active_release_id=rid, previous_release_id=source_id,
                             activation_intent=None, used_rollback_permits={opid: rid})
            txn.save_state(layout, simulated)
            require(dispatch.controller_command(layout.root) == command,
                    "Controller lost before simulated closure")
            closure = {"operation_id": opid, "closure_authorized": True, "local_claim_released": True,
                "installation": {"snapshot": plan["references"][rid]["snapshot"],
                                 "highest_release_sequence": state["highest_release_sequence"],
                                 "previous_release_id": source_id}}
            ack = {"closure": closure, "closure_sha256": dispatch.digest(closure)}
            private_json(closure_path, ack)
            journal.unlink()
            require(dispatch.controller_command(layout.root) == command,
                    "Original controller lost after simulated local closure")
            simulated["activation_intent"] = {"release_id": source_id, "previous_release_id": rid}
            txn.save_state(layout, simulated)
            layout.active.unlink()
            layout.active.symlink_to("releases/" + source_id)
            require(dispatch.controller_command(layout.root) == command,
                    "Original controller lost at simulated reentry boundary")
            private_json(closure_path, {**ack, "closure_sha256": "0" * 64})
            try:
                dispatch.controller_command(layout.root)
            except dispatch.DispatchDenied:
                pass
            else:
                raise ValueError("Tampered synthetic closure accepted")
            closure_path.unlink()
            txn.save_state(layout, state)
            pairs.append({"source_release_id": source_id, "target_release_id": rid,
                          "previous_release_id": previous_id, "installation_source": "local",
                          "verified_pair": rows, "dispatcher_sha256": dispatcher_sha,
                          "actual_archive_pair_preparation_verified": True,
                          "missing_and_wrong_seals_denied": True,
                          "isolated_dispatch_contract_verified": True,
                          "tampered_fixture_closure_denied": True})
        return pairs


def compare(directory, output, source_id):
    require(os.geteuid() != 0 and not os.environ.get("GH_TOKEN") and not os.environ.get("GITHUB_TOKEN"),
            "Require unprivileged credential-free archive comparison")
    sys.path[:0] = [str(ROOT), str(ROOT / "backend")]
    from scripts.verify_clientflow_1257_archive import export_reviewed_runtime, git, _git_bytes

    plan = scope(source_id)
    read_inputs(directory, plan)
    source_commit = plan["source_commit"]
    plan["recovery_components"] = recovery_component_expectations(plan)
    head = git("rev-parse", "HEAD")
    git("merge-base", "--is-ancestor", source_commit, head)
    with tempfile.TemporaryDirectory(prefix="cf-local-reviewed-source-") as work:
        source_root = Path(work)
        export_reviewed_runtime(source_root, source=source_commit)
        raw = _git_bytes("show", source_commit + ":client/libexec/managed-rollback-controller.py")
        require(0 < len(raw) <= 128 * 1024, "Approved dispatcher source exceeds bound")
        (source_root / "approved-dispatcher.py").write_bytes(raw)
        result = subprocess.run([sys.executable, "-I", "-B", str(Path(__file__).resolve()),
            "--worker", str(source_root), str(directory.resolve(strict=True))],
            input=json.dumps(plan), text=True, capture_output=True, timeout=900, check=False,
            cwd=source_root, env={"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
                                 "LANG": "C.UTF-8", "HOME": str(source_root)})
        require(result.returncode == 0, "Isolated local pair proof failed: " + result.stderr[-2500:])
        pairs = json.loads(result.stdout)
        require(isinstance(pairs, list) and [row["target_release_id"] for row in pairs] == plan["local_targets"]
                and all(row["source_release_id"] == source_id
                        and row["previous_release_id"] == plan["previous_id"]
                        and row["installation_source"] == "local"
                        and row["dispatcher_sha256"] == hashlib.sha256(raw).hexdigest()
                        and all(row[key] is True for key in ("actual_archive_pair_preparation_verified",
                            "missing_and_wrong_seals_denied", "isolated_dispatch_contract_verified",
                            "tampered_fixture_closure_denied")) for row in pairs),
                "Worker returned unexpected local pair evidence")
    report = {"schema_version": 1, "mode": "approved_archive_isolated_local_pair",
              "source_release_id": source_id, "reviewed_source": source_commit, "audit_source": head,
              "registry_sha256": plan["registry_sha256"], "pairs": pairs, **dict.fromkeys(FLAGS, False)}
    with output.open("x", encoding="utf-8") as handle:
        json.dump(report, handle, sort_keys=True, indent=2)
        handle.write("\n")
    print(json.dumps(report, sort_keys=True))
    if plan["recovery_components"]:
        print("APPROVED_RECOVERY_COMPONENTS=PASS_NOT_AUTHORIZED:" + str(len(plan["recovery_components"])))
    print("APPROVED_LOCAL_PAIR_ARCHIVE_PROOF=PASS_NOT_AUTHORIZED")


def main():
    if len(sys.argv) == 4 and sys.argv[1] == "--worker":
        print(json.dumps(worker(Path(sys.argv[2]), Path(sys.argv[3]), json.load(sys.stdin)), sort_keys=True))
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-release-id")
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--download", action="store_true")
    parser.add_argument("--reuse", type=Path, help="Same-run inputs to independently reverify")
    args = parser.parse_args()
    sys.path[:0] = [str(ROOT), str(ROOT / "backend"), str(ROOT / "client/release/lib")]
    from service1.clientflow_managed_release_registry import load_registry

    source_id = args.source_release_id or load_registry()["active"]["target_release_id"]
    require(os.geteuid() != 0, "Unprivileged runner required")
    if args.download:
        require(args.output is None, "Download does not produce qualification evidence")
        download_inputs(args.directory, source_id, reuse=args.reuse)
    else:
        require(args.output is not None and args.reuse is None, "Evidence output required")
        compare(args.directory, args.output, source_id)


if __name__ == "__main__":
    main()
