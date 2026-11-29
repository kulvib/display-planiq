#!/usr/bin/env python3
"""Root-only attestation of an ALREADY committed canonical local repair.

Run with the verified installed source's Python. No new update/rollback or
release-state write in report/finalize. A separate finalized staging closure
can retire only the exact inactive staging pointer. Report first; finalize only after exact server-side
superadmin acknowledgement. The separate qualification modes support the
already approved legacy controller with a pre-arm anchor and an authenticated
new automatic rollback. No mode changes release bytes or grants deployment
authority. Keep the original journal and high-water mark.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import uuid

RID = re.compile(r"clientflow-\d+\.\d+\.\d+-seq-[1-9]\d*\Z")
SHA = re.compile(r"[a-f0-9]{64}\Z")


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
        ensure_ascii=True).encode("ascii")).hexdigest()


def local_history(state, source, target):
    """Require the committed restoration after a real failed rollback."""
    history = state["history"]
    require(isinstance(history, list) and 0 < len(history) <= 200, "Invalid release history")
    sid, tid = source["target_release_id"], target["target_release_id"]
    anchors = [i for i, row in enumerate(history)
               if row.get("event") == "activation_intent_committed"
               and row.get("release_id") == tid and row.get("previous_release_id") == sid
               and row.get("release_approval_reference") == target["release_approval_reference"]]
    require(bool(anchors), "Original activation anchor missing")
    tail = history[anchors[-1]:]
    failures = [i for i, row in enumerate(tail)
                if row.get("event") == "automatic_rollback_failed"
                and row.get("release_id") == tid and row.get("previous_release_id") == sid]
    require(bool(failures), "Original rollback failure missing")
    last = tail[-1]
    require(last.get("event") == "automatic_rollback_completed"
            and last.get("failed_release_id") == tid and last.get("restored_release_id") == sid
            and last.get("resumed_after_recovery_failure") is True
            and any(row.get("event") == "rollback_health_verified"
                    and row.get("failed_release_id") == tid and row.get("restored_release_id") == sid
                    and row.get("resumed_after_recovery_failure") is True
                    for row in tail[failures[-1]+1:-1]), "Committed repair health boundary missing")
    return digest(tail)


def system_value(*args):
    return subprocess.check_output(args, text=True, timeout=10).strip()


def require_graphical_session(kiosk_user):
    sid = system_value("/usr/bin/loginctl", "show-seat", "seat0", "-p", "ActiveSession", "--value")
    require(bool(sid), "Active kiosk session missing")
    for key, expected in {"Name":kiosk_user, "Type":"wayland", "Seat":"seat0",
                          "Remote":"no", "Active":"yes", "State":"active", "LockedHint":"no"}.items():
        require(system_value("/usr/bin/loginctl", "show-session", sid, "-p", key, "--value")
                == expected, "Kiosk session not ready: " + key)


def local_proof(preview, deployment_id, client_id, layout, txn, coordinator, *, allow_released, allow_unstaged=False):
    source, target = preview["source"], preview["target"]
    sid, tid = source["target_release_id"], target["target_release_id"]
    require(RID.fullmatch(sid) and RID.fullmatch(tid) and preview["deployment_id"] == deployment_id
            and preview["client_id"] == client_id and preview["automatic_recovery_passed"] is False
            and preview["deployment_authorized"] is False, "Backend repair binding mismatch")
    state = txn.load_state(layout)
    require(state["active_release_id"] == sid and txn._read_active_release_id(layout) == sid
            and state["previous_release_id"] is None and state["activation_intent"] is None
            and (state["staged_release_id"] == tid
                 or (allow_unstaged and state["staged_release_id"] is None))
            and state["highest_release_sequence"] == target["target_release_sequence"],
            "Committed local repair state mismatch")
    for record in (source, target):
        rid = record["target_release_id"]
        installed = state["installed"][rid]
        for key in ("bundle_sha256", "bundle_size", "release_candidate_sha256",
                    "release_approval_reference", "source_commit"):
            require(installed.get(key) == record[key], "Local immutable provenance mismatch: " + key)
        txn._canonical_activation_approval(layout, state, rid,
            expected_approval_reference=record["release_approval_reference"])
    ctl = txn.load_secure_json(Path("/var/lib/clientflow/update-controller/state.json"),
                              forbidden_mode_bits=0o077)
    require(ctl["phase"] == "idle" and ctl["deployment"] is None
            and ctl.get("reboot_boundary") is None and ctl.get("post_boot_recovery") is None,
            "Update controller is not idle")
    expected = {"schema_version": 1, "owner": "update_clientflow", "operation_id": deployment_id}
    binding = coordinator.snapshot()
    require(binding == expected or (allow_released and binding is None), "Unexpected installation binding")
    journal = local_history(state, source, target)
    require_graphical_session(txn._definition_kiosk_user(layout, None))
    # Canonical prepared tree and all mandatory services/sockets; no bypass.
    txn._health_check(layout, sid, timeout=5)
    units = txn._expected_active_units(layout.releases / sid)
    for unit in ["clientflow.target", "clientflow-updater.timer",
                 "clientflow-update-controller.service", *units[0], *units[1]]:
        require(system_value("/usr/bin/systemctl", "show", unit, "-p", "NeedDaemonReload", "--value")
                == "no", "Systemd reload required")
    for unit in ("clientflow.target", "clientflow-updater.timer"):
        require(system_value("/usr/bin/systemctl", "is-active", unit) == "active",
                "Required service or target inactive")
    return {"schema_version":1, "deployment_id":deployment_id, "client_id":client_id,
            "policy_revision":preview["policy_revision"], "source":source, "target":target,
            "journal_sha256":journal, "highest_release_sequence":state["highest_release_sequence"],
            "healthy":True, "need_daemon_reload":False}


def staging_plan(state, target_id, deployment_id, client_id, proof_sha, existing):
    """Only retire the pointer; never delete a tree, record, history or high-water."""
    require(state.get("staged_release_id") in {target_id, None}, "Unexpected staged release")
    require(state.get("activation_intent") is None
            and state.get("previous_release_id") is None
            and state.get("active_release_id") != target_id
            and target_id in state["installed"], "Unsafe staging closure")
    before = dict(state, staged_release_id=target_id)
    after = dict(state, staged_release_id=None)
    receipt = {"schema_version": 1, "deployment_id": deployment_id,
               "client_id": client_id, "proof_sha256": proof_sha,
               "retired_release_id": target_id, "before_sha256": digest(before),
               "after_sha256": digest(after)}
    require(existing is None or existing == receipt, "Staging closure receipt mismatch")
    require(state["staged_release_id"] == target_id or existing == receipt,
            "Missing staging closure receipt")
    return after, receipt


def qualification_receipt(document, args):
    expected = {"schema_version": 1, "mode": "fail_before_stable_promotion",
                "deployment_id": args.deployment_id, "client_id": args.client_id,
                "source_release_id": args.source_release_id, "source_bundle_sha256": args.source_sha256,
                "target_release_id": args.target_release_id, "target_bundle_sha256": args.target_sha256}
    require(document == expected and RID.fullmatch(args.target_release_id or "")
            and SHA.fullmatch(args.target_sha256 or "")
            and int(args.target_release_id.rsplit("-seq-", 1)[1]) >
                int(args.source_release_id.rsplit("-seq-", 1)[1]), "Exact qualification receipt required")
    return expected


def qualification_baseline(state, document):
    sid, tid = document["source_release_id"], document["target_release_id"]
    require(state.get("active_release_id") == sid and state.get("previous_release_id") is None
            and state.get("activation_intent") is None
            and state.get("highest_release_sequence") == int(tid.rsplit("-seq-", 1)[1])
            and state["installed"][sid]["bundle_sha256"] == document["source_bundle_sha256"]
            and state["installed"][tid]["bundle_sha256"] == document["target_bundle_sha256"],
            "Unexpected qualification release state")
    return digest({k: v for k, v in state.items() if k not in {"history", "staged_release_id"}})


def qualification_anchor(state, document):
    require(state.get("staged_release_id") is None, "Existing staging reservation")
    history = state["history"]
    require(isinstance(history, list) and 0 < len(history) <= 190, "Insufficient journal capacity")
    return {"schema_version": 1, "receipt_sha256": digest(document),
            "baseline_sha256": qualification_baseline(state, document),
            "history_count": len(history), "history_sha256": digest(history)}


def qualification_history(state, document, anchor, approval):
    """Prove a NEW direct automatic rollback; never accept an earlier repair."""
    sid, tid = document["source_release_id"], document["target_release_id"]
    require(set(anchor) == {"schema_version", "receipt_sha256", "baseline_sha256",
                             "history_count", "history_sha256"}
            and anchor["schema_version"] == 1 and anchor["receipt_sha256"] == digest(document)
            and anchor["baseline_sha256"] == qualification_baseline(state, document),
            "Qualification baseline changed")
    history = state["history"]
    count = anchor["history_count"]
    require(type(count) is int and 0 < count <= 190 and len(history) <= 200
            and digest(history[:count]) == anchor["history_sha256"],
            "Original history prefix changed")
    tail = history[count:]
    require(len(tail) >= 4, "New qualification journal missing")
    stages, intent, healthy, completed = tail[:-3], *tail[-3:]
    require(bool(stages) and all(event.get("event") == "stage_idempotent"
                and event.get("release_id") == tid
                and event.get("bundle_sha256") == document["target_bundle_sha256"]
                and event.get("release_approval_reference") == approval for event in stages),
            "Exact retained artifact restaging missing")
    require(intent.get("event") == "activation_intent_committed"
            and intent.get("release_id") == tid and intent.get("previous_release_id") == sid
            and intent.get("release_approval_reference") == approval, "New activation intent missing")
    for event, kind in ((healthy, "rollback_health_verified"), (completed, "automatic_rollback_completed")):
        require(event.get("event") == kind and event.get("failed_release_id") == tid
                and event.get("restored_release_id") == sid
                and event.get("resumed_after_recovery_failure") is not True,
                "Direct automatic rollback not proved")
    return digest(tail)


def run_qualification(args, transport, txn, coordinator, layout, controller_root,
                      ControllerLock, atomic_write_json, load_secure_json):
    """Attended compatibility closure; never arms or executes a fault."""
    preparing = args.phase == "qualification-prepare"
    endpoint = "/api/clientflow-update/deployments/" + args.deployment_id
    endpoint += "/qualification-arm" if preparing else "/qualification-staging-close"
    with ControllerLock(controller_root), txn.TransactionLock(layout):
        token = transport.issue_access_token()
        response = transport._json_request(method="GET", path=endpoint, access_token=token)
        document = qualification_receipt(response if preparing else response["receipt"], args)
        if not preparing:
            proof = response["recovery"]
            require(response["deployment_authorized"] is False
                    and proof["kind"] == "outgoing_qualification_restore"
                    and proof["deployment_id"] == args.deployment_id
                    and proof["client_id"] == args.client_id
                    and proof["failed_release_id"] == args.target_release_id
                    and proof["failed_bundle_sha256"] == args.target_sha256
                    and proof["restored_release_id"] == args.source_release_id
                    and proof["restored_bundle_sha256"] == args.source_sha256,
                    "Exact authenticated qualification rollback required")
        state = txn.load_state(layout)
        qualification_baseline(state, document)
        require(txn._read_active_release_id(layout) == args.source_release_id, "Active symlink differs")
        ctl = txn.load_secure_json(controller_root / "state.json", forbidden_mode_bits=0o077)
        require(ctl["phase"] == "idle" and ctl["deployment"] is None
                and ctl.get("reboot_boundary") is None and ctl.get("post_boot_recovery") is None,
                "Wait for idle legacy controller")
        for side in ("source", "target"):
            rid = document[side+"_release_id"]
            record = state["installed"][rid]
            if not preparing:
                snapshot = response[side]
                require(snapshot["target_release_id"] == rid
                        and all(record.get(key) == snapshot[key] for key in ("bundle_sha256", "bundle_size",
                            "release_candidate_sha256", "release_approval_reference", "source_commit")),
                        "Immutable server provenance differs")
            txn._canonical_activation_approval(layout, state, rid,
                expected_approval_reference=record["release_approval_reference"])
            release_root = layout.releases / rid
            manifest = load_secure_json(release_root / "release-manifest.json",
                max_bytes=8*1024*1024, forbidden_mode_bits=0o022)
            txn._validate_prepared_release_tree(release_root, manifest)
        require_graphical_session(txn._definition_kiosk_user(layout, None))
        txn._health_check(layout, args.source_release_id, timeout=5)
        units = txn._expected_active_units(layout.releases / args.source_release_id)
        for unit in ["clientflow.target", "clientflow-updater.timer",
                     "clientflow-update-controller.service", *units[0], *units[1]]:
            require(system_value("/usr/bin/systemctl", "show", unit, "-p", "NeedDaemonReload", "--value")
                    == "no", "Systemd reload required")
        for unit in ("clientflow.target", "clientflow-updater.timer"):
            require(system_value("/usr/bin/systemctl", "is-active", unit) == "active",
                    "Required service or target inactive")
        anchor_path = controller_root / ("qualification-anchor-" + args.deployment_id + ".json")
        closure_path = controller_root / ("qualification-closure-" + args.deployment_id + ".json")
        fault_path = Path("/var/lib/clientflow/qualification") / (args.deployment_id + ".json")
        def optional(path):
            return (load_secure_json(path, max_bytes=4096, forbidden_mode_bits=0o077)
                    if path.exists() or path.is_symlink() else None)
        with coordinator._locked(coordinator.DEFAULT_ROOT):
            require(coordinator._load(coordinator.DEFAULT_ROOT) is None, "Another installation is active")
            require(txn.load_state(layout) == state, "Release state changed during verification")
            if preparing:
                require(optional(fault_path) is None and optional(closure_path) is None,
                        "Qualification already armed or closed")
                planned = qualification_anchor(state, document)
                existing = optional(anchor_path)
                require(existing is None or existing == planned, "Existing pre-arm anchor differs")
                if existing is None:
                    atomic_write_json(anchor_path, planned, mode=0o600)
                print("QUALIFICATION_PREARM_ANCHOR=COMMITTED", flush=True)
                print("QUALIFICATION_ARMED=False", flush=True)
                return
            require(optional(fault_path) == document, "Original local qualification receipt missing")
            anchor = optional(anchor_path)
            require(isinstance(anchor, dict), "Pre-arm anchor missing")
            journal = qualification_history(state, document, anchor,
                response["target"]["release_approval_reference"])
            proof_sha = digest({"response": response, "anchor": anchor, "journal_sha256": journal})
            existing = optional(closure_path)
            after, planned = staging_plan(state, args.target_release_id, args.deployment_id,
                                         args.client_id, proof_sha, existing)
            if args.phase == "qualification-close":
                if existing is None:
                    atomic_write_json(closure_path, planned, mode=0o600)
                if state != after:
                    txn.save_state(layout, after)
                require(txn.load_state(layout) == after, "Qualification closure not committed")
                print("QUALIFICATION_STAGING_CLOSURE=COMMITTED", flush=True)
            else:
                print("QUALIFICATION_STAGING_CLOSURE=PREFLIGHT_PASS", flush=True)
            print("QUALIFICATION_DEPLOYMENT=" + args.deployment_id, flush=True)
            print("DIRECT_AUTOMATIC_ROLLBACK_EVIDENCE=PASS", flush=True)
            print("QUALIFICATION_HISTORY_SHA256=" + journal, flush=True)
            print("HIGH_WATER=" + str(after["highest_release_sequence"]), flush=True)
            print("PHYSICAL_ACCEPTANCE=NOT_PERFORMED", flush=True)


def run(args):
    require(os.geteuid() == 0 and sys.stdin.isatty(), "Root attended terminal required")
    deployment_id = str(uuid.UUID(args.deployment_id))
    require(deployment_id == args.deployment_id and args.client_id > 0
            and RID.fullmatch(args.source_release_id) and SHA.fullmatch(args.source_sha256),
            "Exact client and source identity required")
    source = Path("/opt/clientflow/releases") / args.source_release_id
    require(Path("/opt/clientflow/active").resolve(strict=True) == source,
            "Active release differs from expected source")
    sys.path.insert(0, str(source / "release/lib"))
    from clientflow_release import transaction as txn, install_coordinator
    from clientflow_release.update_controller import ControllerLock
    from clientflow_release.filesystem import atomic_write_json, load_secure_json
    from clientflow_release.updater_config import UpdaterConfig
    from clientflow_release.updater_transport import UpdaterTransport

    config = UpdaterConfig.from_paths(
        credential_file=Path("/etc/clientflow/update/credential.json"),
        private_key=Path("/etc/clientflow/update/private-key.pem"),
        state_root=Path("/var/lib/clientflow/updater"))
    require(config.client_id == args.client_id, "Wrong Update identity")
    transport = UpdaterTransport(config)
    if args.phase.startswith("qualification-"):
        return run_qualification(args, transport, txn, install_coordinator, txn.Layout(),
            Path("/var/lib/clientflow/update-controller"), ControllerLock,
            atomic_write_json, load_secure_json)
    token = transport.issue_access_token()
    endpoint = "/api/clientflow-update/deployments/" + deployment_id + "/local-repair"
    preview = transport._json_request(method="GET", path=endpoint, access_token=token)
    require(preview["source"]["target_release_id"] == args.source_release_id
            and preview["source"]["bundle_sha256"] == args.source_sha256,
            "Backend restored source differs from expected identity")
    layout = txn.Layout()
    controller_root = Path("/var/lib/clientflow/update-controller")
    with ControllerLock(controller_root), txn.TransactionLock(layout):
        closing = args.phase in {"staging-preflight", "close-staging"}
        if closing:
            require(preview["stage"] == "finalized", "Finalized repair required")
        elif args.phase == "report":
            require(preview["stage"] in {"awaiting_client", "awaiting_admin", "awaiting_local_finalize"},
                    "Unexpected repair reporting phase")
        else:
            require(preview["stage"] in {"awaiting_local_finalize", "finalized"},
                    "Superadmin acknowledgement required before releasing coordinator")
        receipt = controller_root / ("repair-finalization-" + deployment_id + ".json")
        existing_receipt = None
        if receipt.exists() or receipt.is_symlink():
            existing_receipt = load_secure_json(receipt, max_bytes=4096, forbidden_mode_bits=0o077)
        closure_path = controller_root / ("repair-staging-closure-" + deployment_id + ".json")
        closure = None
        if closing and (closure_path.exists() or closure_path.is_symlink()):
            closure = load_secure_json(closure_path, max_bytes=4096, forbidden_mode_bits=0o077)
        document = local_proof(preview, deployment_id, args.client_id, layout, txn,
                              install_coordinator,
                              allow_released=(args.phase == "finalize" or closing) and existing_receipt is not None,
                              allow_unstaged=closing and closure is not None)
        proof_sha = digest(document)
        require(preview["proof_sha256"] in {None, proof_sha}, "Server proof does not match local journal")
        if closing:
            expected_final = {"schema_version": 1, "deployment_id": deployment_id,
                              "client_id": args.client_id, "proof_sha256": proof_sha}
            require(existing_receipt == expected_final and preview["proof_sha256"] == proof_sha,
                    "Exact completed local and server repair proof required")
            # Hold the same short cross-plane lock used by every coordinator
            # claim, in addition to the controller and transaction locks above.
            with install_coordinator._locked(install_coordinator.DEFAULT_ROOT):
                require(install_coordinator._load(install_coordinator.DEFAULT_ROOT) is None,
                        "Another installation is active")
                state = txn.load_state(layout)
                after, planned = staging_plan(state, preview["target"]["target_release_id"],
                                               deployment_id, args.client_id, proof_sha, closure)
                if args.phase == "close-staging":
                    # Durable intent precedes the atomic state write. On retry
                    # the exact before or after state must match this receipt.
                    if closure is None:
                        atomic_write_json(closure_path, planned, mode=0o600)
                    if state != after:
                        txn.save_state(layout, after)
                    require(txn.load_state(layout) == after, "Staging closure not committed")
                    print("STAGING_CLOSURE=COMMITTED", flush=True)
                else:
                    print("STAGING_CLOSURE=PREFLIGHT_PASS", flush=True)
                print("PROOF_SHA256=" + proof_sha, flush=True)
                print("RETAINED_RELEASE_ID=" + planned["retired_release_id"], flush=True)
                print("HIGH_WATER=" + str(after["highest_release_sequence"]), flush=True)
                print("ORIGINAL_AUTOMATIC_RECOVERY=FAILED_PRESERVED", flush=True)
                return
        if args.phase == "report":
            response = transport._json_request(method="POST", path=endpoint, access_token=token,
                payload={"journal_sha256":document["journal_sha256"],
                         "highest_release_sequence":document["highest_release_sequence"],
                         "proof_sha256":proof_sha})
            expected_stages = {"awaiting_admin", "awaiting_local_finalize"}
        else:
            require(preview["proof_sha256"] == proof_sha, "Exact acknowledged proof required")
            # Persist exact acknowledged finalization intent before CAS.
            # An absent coordinator is resumable only with this receipt;
            # arbitrary absence is not evidence that the binding was released.
            expected_receipt = {"schema_version": 1, "deployment_id": deployment_id,
                                "client_id": args.client_id, "proof_sha256": proof_sha}
            if existing_receipt is None:
                atomic_write_json(receipt, expected_receipt, mode=0o600)
            else:
                require(existing_receipt == expected_receipt, "Finalization receipt mismatch")
            install_coordinator.release(owner="update_clientflow", operation_id=deployment_id)
            require(install_coordinator.snapshot() is None, "Installation coordinator not clear")
            response = transport._json_request(method="POST", path=endpoint + "-finalize",
                                               access_token=token, payload={"proof_sha256":proof_sha})
            expected_stages = {"finalized"}
        require(response["deployment_id"] == deployment_id and response["client_id"] == args.client_id
                and response["proof_sha256"] == proof_sha and response["stage"] in expected_stages
                and response["automatic_recovery_passed"] is False
                and response["deployment_authorized"] is False, "Server repair result not verified")
    print("LOCAL_REPAIR_STAGE=" + response["stage"], flush=True)
    print("PROOF_SHA256=" + proof_sha, flush=True)
    print("ORIGINAL_AUTOMATIC_RECOVERY=FAILED_PRESERVED", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--phase", choices=("report", "finalize", "staging-preflight", "close-staging",
        "qualification-prepare", "qualification-preflight", "qualification-close"), required=True)
    parser.add_argument("--deployment-id", required=True)
    parser.add_argument("--client-id", type=int, required=True)
    parser.add_argument("--source-release-id", required=True)
    parser.add_argument("--source-sha256", required=True)
    parser.add_argument("--target-release-id")
    parser.add_argument("--target-sha256")
    run(parser.parse_args())


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        # Never print tokens, private keys, raw transport responses or state.
        print("LOCAL_REPAIR_STOP:" + type(exc).__name__, file=sys.stderr, flush=True)
        raise SystemExit(1)
