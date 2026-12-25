#!/usr/bin/env python3
"""Independent exact-artifact preparation evidence; NOT direct-update certification.

Run archived release code only in an unprivileged ephemeral runner, without
credentials. The candidate is never ordinarily approved, staged into a real client or
activated. A normal deployable=True check must continue denying the candidate.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "backend"), str(ROOT / "client/release/lib"), str(ROOT / "scripts")]

from scripts.verify_clientflow_managed_archive import (  # noqa: E402
    api, download, registered_metadata, require, verify_download,
)
from service1.clientflow_managed_release_registry import load_registry  # noqa: E402
from service1.clientflow_rollback_archive_reference import load_reference  # noqa: E402
from clientflow_release.bundle import open_verified_bundle, extract_verified_payload  # noqa: E402
from clientflow_release.runtime_prepare import prepare_runtime  # noqa: E402
from clientflow_release.approval import approve_bundle  # noqa: E402
from clientflow_release.crypto import sha256_file  # noqa: E402
from scripts.verify_clientflow_candidate_handoff import verify as verify_handoff  # noqa: E402

REPOSITORY = "kulvib/display-planiq"
SHA = re.compile(r"[0-9a-f]{40}\Z")
SCOPE = frozenset({1250, 1251, 1252, 1254, 1255, 1256})
CACHE_FIXED_SCOPE = SCOPE | {1257}
SEALED_SUCCESSOR_SCOPE = CACHE_FIXED_SCOPE | {1258}
REGISTRY = "backend/service1/clientflow_managed_release_registry.json"
POLICY = "backend/service1/clientflow_release_security_policy.json"
# Each process imports the actual archive's release lib, not the current repo.
# Test the old runtime preparation path separately from authorization.
OLD_CODE = r"""
import json
import os
from pathlib import Path
import sys

library, candidate, work, expected_id, expected_sha = sys.argv[1:]
sys.path.insert(0, library)
from clientflow_release import bundle, runtime_artifacts, runtime_prepare, transaction
from clientflow_release_format import constants
for module in (bundle, runtime_artifacts, runtime_prepare, transaction, constants):
    if not Path(module.__file__).resolve().is_relative_to(Path(library).resolve()):
        raise RuntimeError("historical_module_not_loaded_from_archive")
try:
    bundle.verify_bundle(Path(candidate), require_deployable=True,
                         required_install_mode=constants.INSTALL_MODE_UPDATE)
except bundle.BundleError:
    pass
else:
    raise RuntimeError("unsigned_candidate_was_accepted_for_installation")
manifest, payload, size, digest, handle = bundle.open_verified_bundle(
    Path(candidate), require_deployable=False,
    required_install_mode=constants.INSTALL_MODE_UPDATE)
with handle:
    if manifest["deployable"] is not False or manifest["release_id"] != expected_id or digest != expected_sha:
        raise RuntimeError("candidate_identity_changed")
    runtime_artifacts.validate_runtime_artifacts(payload, manifest)
    parent = Path(work)
    extracted = bundle.extract_verified_payload(payload, parent / "payload",
                                                 expected_root=manifest["payload"]["root"])
    payload.assert_unchanged()
    staged = parent / expected_id
    os.replace(extracted, staged)
    transaction._validate_release_tree(staged, manifest)
    runtime_prepare.prepare_runtime(staged, manifest)
    transaction._validate_prepared_release_tree(staged, manifest)
    print("HISTORICAL_PREPARATION_EVIDENCE=" + json.dumps({
        "candidate_sha256": digest, "candidate_size": size,
        "candidate_id": expected_id, "unsigned_install_denied": True,
        "historical_format_verified": True, "historical_runtime_prepared": True,
        "activation_verified": False, "direct_forward_certified": False,
    }, sort_keys=True))
"""


# Exact historical health-error contracts independently checked in the archived
# transaction.py implementations. A changed or unknown contract is a failure,
# not a reason to fall back to a generic exception.
HEALTH_FAILURE_CODE = r"""
def historical_health_failure(transaction, sequence):
    unit = "clientflow-status-agent.service"
    if sequence in (1250, 1251, 1252):
        if hasattr(transaction, "HealthCheckError"):
            raise RuntimeError("unexpected_legacy_health_error_contract")
        return transaction.TransactionError("Health checks fejlede for: " + unit)
    if sequence >= 1254:
        error_type = getattr(transaction, "HealthCheckError", None)
        if not isinstance(error_type, type) or not issubclass(error_type, transaction.TransactionError):
            raise RuntimeError("missing_structured_health_error_contract")
        return error_type([unit])
    raise RuntimeError("unreviewed_historical_health_error_contract")
"""

# This runs the actual historical stage_bundle, never a live activation.
STAGING_CODE = HEALTH_FAILURE_CODE + r"""
import json
import os
from pathlib import Path
import stat
import sys

library, archive, candidate, test_bundle, root, source_json, target_json = sys.argv[1:]
sys.path.insert(0, library)
from clientflow_release import transaction
if not Path(transaction.__file__).resolve().is_relative_to(Path(library).resolve()):
    raise RuntimeError("historical_transaction_not_loaded_from_archive")
source, target = json.loads(source_json), json.loads(target_json)
layout = transaction.Layout(Path(root))
if os.geteuid() == 0 or layout.root == Path("/") or not layout.root.is_absolute():
    raise RuntimeError("unsafe_transaction_test_root")
sid, tid = source["target_release_id"], target["release_id"]
seq, target_seq = source["target_release_sequence"], target["release_sequence"]

def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)

def stage(path, rid, digest):
    return transaction.stage_bundle(Path(path), release_id=rid,
                                    expected_bundle_sha256=digest, layout=layout)

def reject(path, rid, digest):
    before = layout.state_file.read_bytes()
    try:
        stage(path, rid, digest)
    except transaction.TransactionError:
        pass
    else:
        raise RuntimeError("unexpected_stage_acceptance")
    require(layout.state_file.read_bytes() == before and not (layout.releases / tid).exists(),
            "denied_stage_changed_state")

try:
    result = stage(archive, sid, source["bundle_sha256"])
    require(result["status"] == "staged", "source_stage_failed")
    state = transaction.load_state(layout)
    predecessor = state["installed"][sid].copy()
    require(predecessor["bundle_sha256"] == source["bundle_sha256"]
            and state["highest_release_sequence"] == seq, "source_state_identity")
    # Explicit fixture: predecessor active state, not actual activation.
    state["active_release_id"] = sid
    state["staged_release_id"] = None
    layout.active.symlink_to("releases/" + sid)
    transaction.save_state(layout, state)
    probe = None
    runtime_probes = []
    if "isolated" in target:
        import runpy
        module = runpy.run_path(target["isolated"]["helper"])
        probe = module["Client"](target["isolated"], library)
        test_bundle = probe.download(0)
    if candidate:  # Approved TAR replay has no unsigned candidate.
        reject(candidate, tid, target["candidate_sha256"])
    reject(test_bundle, tid, "0" * 64)
    result = stage(test_bundle, tid, target["test_bundle_sha256"])
    require(result["status"] == "staged" and result["release_sequence"] == target_seq,
            "target_stage_failed")
    state = transaction.load_state(layout)
    installed = state["installed"][tid]
    require(state["installed"][sid] == predecessor and state["active_release_id"] == sid
            and layout.active.readlink() == Path("releases/" + sid)
            and state["staged_release_id"] == tid and state["highest_release_sequence"] == target_seq
            and state["activation_intent"] is None, "stage_state_contract")
    require(installed["bundle_sha256"] == target["test_bundle_sha256"]
            and installed["release_candidate_sha256"] == target["candidate_sha256"]
            and installed["release_approval_reference"] == target["test_reference"]
            and installed["source_commit"] == target["source_commit"], "target_provenance_contract")
    sealed = "prepared_runtime_sha256" in installed
    require(sealed == (seq >= 1255), "historical_runtime_seal_contract")
    require(stat.S_IMODE((layout.releases / tid).stat().st_mode) == 0o555,
            "target_release_not_immutable")
    repeated = stage(test_bundle, tid, target["test_bundle_sha256"])
    again = transaction.load_state(layout)
    require(repeated["status"] == "already_staged" and again["installed"] == state["installed"]
            and again["highest_release_sequence"] == target_seq
            and again["active_release_id"] == sid, "idempotent_stage_contract")
    # Explicit simulated service/health boundary. Keep historical transaction,
    # durable filesystem, approval checks, coordinator and unit definitions real.
    from uuid import uuid4
    identity = layout.path("/etc/clientflow/identity.json")
    transaction.atomic_write_json(identity, {"client_id": 424242, "kiosk_user": "ci-kiosk"}, mode=0o600)
    identity_bytes = identity.read_bytes()
    coordinator = layout.path("/var/lib/clientflow/install-coordinator")
    operation = probe.operation if probe else str(uuid4())
    transaction.install_coordinator.claim(owner="update_clientflow", operation_id=operation, root=coordinator)
    original_apply = transaction._apply_definitions
    events = []
    boot_enabled = True
    fail_target = True
    healthy = []
    injected_failure = historical_health_failure(transaction, seq)
    original_health = transaction._health_check

    def safe_layout(value):
        require(value == layout and value.root != Path("/"), "unexpected_live_host_access")

    def unexpected_command(*args, **kwargs):
        raise RuntimeError("unmodeled_host_command_denied")

    def disable(value):
        global boot_enabled
        safe_layout(value)
        boot_enabled = False
        events.append("disable")

    def quiesce(value, **kwargs):
        safe_layout(value)
        require(not boot_enabled, "quiesce_before_boot_disable")
        events.append("quiesce")

    def no_host_action(value):
        safe_layout(value)

    def apply(value, release_root):
        safe_layout(value)
        require(not boot_enabled and release_root in (layout.releases / sid, layout.releases / tid),
                "definition_switch_not_isolated")
        names = original_apply(value, release_root, kiosk_user="ci-kiosk",
                               kiosk_uid=424243, client_id=424242)
        require(bool(names) and all((layout.unit_root / name).is_file() for name in names),
                "missing_real_rendered_definitions")
        events.append("definitions:" + release_root.name)
        return names

    def start(value):
        safe_layout(value)
        require(not boot_enabled, "start_before_durable_health")
        events.append("start:" + transaction._read_active_release_id(layout))

    def health(value, release_id, *, timeout):
        safe_layout(value)
        require(not boot_enabled and transaction._read_active_release_id(layout) == release_id
                and timeout > 0, "invalid_health_boundary")
        # Historical health performs real manifest/tree validation in a non-host
        # Layout, before returning without querying the host service manager.
        original_health(value, release_id, timeout=timeout)
        events.append("health:" + release_id)
        fault = release_id == tid and fail_target
        if probe:
            snapshot = target["isolated"]["target"] if release_id == tid else source
            ok = module["runtime_health"](value, release_id, snapshot["target_version"], fault)
            require(ok == (not fault), "active_process_health_mismatch")
            runtime_probes.append({"release": release_id, "healthy": ok})
            if not ok:
                probe.report("health_failed")
        if fault:
            raise injected_failure
        healthy.append(release_id)

    def enable(value):
        global boot_enabled
        safe_layout(value)
        active = transaction._read_active_release_id(layout)
        durable = transaction.load_state(layout)
        require(not boot_enabled and healthy and healthy[-1] == active, "enable_without_simulated_health")
        history = durable["history"]
        if active == tid:
            require(durable["activation_intent"]["release_id"] == tid
                    and bool(durable["activation_intent"].get("health_verified_at"))
                    and history[-1]["event"] == "activation_health_verified", "enable_before_durable_target_health")
        else:
            require(active == sid and history[-1]["event"] == "rollback_health_verified",
                    "enable_before_durable_recovery_health")
        boot_enabled = True
        events.append("enable:" + active)

    transaction._run = unexpected_command
    transaction._disable_target = disable
    transaction._quiesce_runtime = quiesce
    transaction._disable_power_lifecycle_reporters = no_host_action
    transaction._enable_power_lifecycle_reporters = no_host_action
    transaction._systemd_prepare = no_host_action
    transaction._apply_definitions = apply
    transaction._start_target = start
    transaction._health_check = health
    transaction._enable_target = enable

    def activate(reference, deployment_id):
        return transaction.activate_release(tid, expected_release_approval_reference=reference,
                                            layout=layout, expected_update_deployment_id=deployment_id)

    before = layout.state_file.read_bytes()
    for reference, deployment_id in ((source["release_approval_reference"], operation),
                                      (target["test_reference"], str(uuid4()))):
        try:
            activate(reference, deployment_id)
        except transaction.TransactionError:
            pass
        else:
            raise RuntimeError("wrong_activation_authority_accepted")
        require(layout.state_file.read_bytes() == before and not events
                and transaction._read_active_release_id(layout) == sid, "denied_activation_mutated_state")

    if probe:
        probe.report("staged")
        probe.report("activation_started")
    try:
        activate(target["test_reference"], operation)
    except transaction.TransactionError as error:
        require(error.__cause__ is injected_failure, "unexpected_activation_failure")
    else:
        raise RuntimeError("injected_health_failure_accepted")
    restored = transaction.load_state(layout)
    require(restored["active_release_id"] == sid and restored["activation_intent"] is None
            and restored["highest_release_sequence"] == target_seq
            and restored["installed"][sid] == predecessor
            and transaction._read_active_release_id(layout) == sid
            and restored["history"][-1]["event"] == "automatic_rollback_completed"
            and boot_enabled and healthy == [sid]
            and identity.read_bytes() == identity_bytes, "automatic_recovery_state_contract")
    failure_record = restored["history"][-1]
    require(failure_record["error"] == type(injected_failure).__name__
            and failure_record["activation_failure"]["step"] == "health_check"
            and failure_record["activation_failure"]["error_type"] == type(injected_failure).__name__,
            "historical_failure_journal_contract")
    if seq >= 1254:
        require(failure_record["activation_failure"]["failed_units"] == ["clientflow-status-agent.service"],
                "structured_health_failure_units")
    else:
        require("failed_units" not in failure_record["activation_failure"],
                "unexpected_legacy_structured_failure")
    transaction.install_coordinator.release(owner="update_clientflow", operation_id=operation, root=coordinator)
    if probe:
        probe.report("automatic_rollback_completed")
        test_bundle = probe.download(1)
    # A new exact test operation, not a bypass of a real backend authorization.
    require(stage(test_bundle, tid, target["test_bundle_sha256"])["status"] == "already_staged",
            "retry_stage_not_idempotent")
    operation = probe.operation if probe else str(uuid4())
    transaction.install_coordinator.claim(owner="update_clientflow", operation_id=operation, root=coordinator)
    if probe:
        probe.report("staged")
        probe.report("activation_started")
    fail_target = False
    result = activate(target["test_reference"], operation)
    committed = transaction.load_state(layout)
    require(result["status"] == "active" and committed["active_release_id"] == tid
            and committed["previous_release_id"] == sid and committed["activation_intent"] is None
            and committed["staged_release_id"] is None and committed["highest_release_sequence"] == target_seq
            and committed["installed"][sid] == predecessor
            and committed["installed"][tid]["bundle_sha256"] == target["test_bundle_sha256"]
            and transaction._read_active_release_id(layout) == tid and boot_enabled
            and healthy == [sid, tid] and committed["history"][-1]["event"] == "activated"
            and identity.read_bytes() == identity_bytes, "successful_activation_state_contract")
    transaction.install_coordinator.release(owner="update_clientflow", operation_id=operation, root=coordinator)
    require(transaction.install_coordinator.snapshot(root=coordinator) is None,
            "test_installation_coordinator_not_released")
    if probe:
        probe.report("succeeded")
        print("ISOLATED_RUNTIME_PROBES=" + json.dumps(runtime_probes))
    print("HISTORICAL_STAGING_EVIDENCE=" + json.dumps({
        "source_release_id": sid, "candidate_sha256": target["candidate_sha256"],
        "test_bundle_sha256": target["test_bundle_sha256"],
        "staging_transaction_verified": True, "idempotency_verified": True,
        "unsigned_stage_denied": bool(candidate), "wrong_hash_denied": True,
        "predecessor_preserved": True, "high_water_verified": True,
        "historical_runtime_seal_present": sealed,
        "isolated_activation_transaction_verified": True,
        "isolated_automatic_recovery_verified": True,
        "historical_health_error_type": type(injected_failure).__name__,
        "historical_failure_journal_verified": True,
        "wrong_activation_authority_denied": True,
        "simulated_health_boundary_order_verified": True,
        "identity_fixture_preserved": True,
        "activation_verified": False, "direct_forward_certified": False,
    }, sort_keys=True))
finally:
    # Only disposable directories; allow cleanup of immutable release roots.
    for parent, dirs, files in os.walk(layout.root, followlinks=False):
        os.chmod(parent, 0o700)
"""


def require_build_run(run, *, run_id, expected_sha=None):
    sha = run.get("head_sha", "")
    require(type(run_id) is int and run_id > 0 and run.get("id") == run_id
            and isinstance(sha, str) and SHA.fullmatch(sha)
            and (expected_sha is None or sha == expected_sha)
            and run.get("path") == ".github/workflows/release-build.yml"
            and run.get("event") == "workflow_dispatch"
            and run.get("head_branch") == "main"
            and run.get("status") == "completed" and run.get("conclusion") == "success"
            and (run.get("head_repository") or {}).get("full_name") == REPOSITORY,
            "Untrusted canonical build run")
    return sha


def source_rows(registry, *, expected_scope=SCOPE):
    archived = set(registry["archived_qualification_ids"])
    rows = [r for r in registry["releases"]
            if r["snapshot"]["target_release_id"] not in archived]
    require(len(rows) == len(expected_scope)
            and {r["snapshot"]["target_release_sequence"] for r in rows} == expected_scope
            and all(r["release"]["status"] == "supported" for r in rows),
            "Registered ordinary source scope changed; review required")
    return sorted(rows, key=lambda r: r["snapshot"]["target_release_sequence"])


def scope(candidate_repo=None):
    # Select reviewed scope from the exact candidate source, not a version
    # range or today's catalog alone. Preserve the historical 1257 matrix.
    from scripts.review_clientflow_1257_correction import reviewed_1256_registry
    if candidate_repo is not None:
        identity = ((candidate_repo / "client/VERSION").read_text(encoding="ascii").strip(),
                    json.loads((candidate_repo / "client/release/release-input.json").read_bytes())["release_sequence"])
    else:
        identity = ("1.4.7", 1257)
    if type(identity[1]) is int and identity[1] >= 1260:
        from scripts.clientflow_general_candidate_contract import general_candidate
        return general_candidate(candidate_repo)
    if identity == ("1.4.9", 1259):
        from scripts.clientflow_69f_candidate_contract import verify_sealed_successor_base
        from service1.clientflow_fleet_review_chain import reviewed_chain
        verify_sealed_successor_base(candidate_repo)
        observed = json.loads((candidate_repo / REGISTRY).read_bytes())
        # Use the exact reviewed predecessor, including on later replay.
        current = load_registry()
        if current == observed:
            registry = current
        else:
            matches = [entry["predecessor"] for entry in reviewed_chain()
                       if entry["predecessor"] == observed]
            require(len(matches) == 1, "Unreviewed sealed successor predecessor")
            registry = matches[0]
        rows = source_rows(registry, expected_scope=SEALED_SUCCESSOR_SCOPE)
    elif identity == ("1.4.8", 1258):
        from scripts.clientflow_69f_candidate_contract import verify_cache_fixed_base
        verify_cache_fixed_base(candidate_repo)
        from service1.clientflow_fleet_review_chain import historical_base_for
        registry = historical_base_for(load_registry())
        rows = source_rows(registry, expected_scope=CACHE_FIXED_SCOPE)
    else:
        require(identity == ("1.4.7", 1257), "Unreviewed candidate source scope")
        registry = reviewed_1256_registry(load_registry())
        rows = source_rows(registry)
    refs = {r["snapshot"]["target_release_id"]: r for r in load_reference(registry)["verified"]}
    require(all(row["snapshot"]["target_release_id"] in refs for row in rows),
            "Missing approved source archive reference")
    return registry, rows, refs


def path_for(directory, row):
    return directory / (row["snapshot"]["target_release_id"] + ".tar")


def download_inputs(directory, candidate_repo, source_sha):
    registry, rows, refs = scope(candidate_repo)
    check_source(candidate_repo, source_sha, registry)
    directory.mkdir(mode=0o700, parents=False, exist_ok=False)
    for row in rows:
        snap = row["snapshot"]
        before = registered_metadata(row)
        path = path_for(directory, row)
        download(before["asset_id"], path, snap["bundle_size"])
        observed = {**before, **verify_download(path, row), "snapshot": snap,
                    "downloaded_bytes_verified": True}
        require(registered_metadata(row) == before and observed == refs[snap["target_release_id"]],
                "Source archive differs from immutable reference")
        print("DIRECT_CANDIDATE_ARCHIVE_VERIFIED=" + snap["target_release_id"], flush=True)
    print("DIRECT_CANDIDATE_ARCHIVES_VERIFIED=PASS")


def check_source(candidate_repo, source_sha, registry):
    actual = subprocess.run(["git", "-C", str(candidate_repo), "rev-parse", "HEAD"],
                            check=True, capture_output=True, text=True, timeout=15).stdout.strip()
    require(SHA.fullmatch(source_sha) and actual == source_sha, "Candidate source mismatch")
    require(json.loads((candidate_repo / REGISTRY).read_bytes()) == registry,
            "Candidate source registry differs from reviewed source scope")
    require((candidate_repo / POLICY).read_bytes() == (ROOT / POLICY).read_bytes(),
            "Candidate security policy differs")


def ordinary_stage_shebang_length(root, release_id):
    """Match the historical transaction's actual post-extraction staging path.

    tempfile.mkdtemp appends eight characters. The payload directory has
    already been removed before historical prepare_runtime runs. Distlib
    counts the '#!' prefix AND newline in its 127-byte POSIX threshold.
    """
    require(root.is_absolute() and re.fullmatch(
        r"clientflow-[0-9]+\.[0-9]+\.[0-9]+-seq-[1-9][0-9]*", release_id),
        "Invalid ordinary staging path identity")
    path = root / "opt/clientflow/releases" / (f".{release_id}.abcdefgh") / release_id / "runtime/bin/python"
    executable = os.fsencode(path)
    require(b" " not in executable and all(32 < byte < 127 for byte in executable),
            "Noncanonical ordinary staging path")
    return len(executable) + 3


def historical_staging_failure(stderr):
    # A bounded, fixed reason code is sufficient to distinguish a relocation
    # rejection. Never persist raw archive subprocess output or host paths.
    last = stderr.strip().splitlines()[-1:] or [""]
    error_type = last[0].split(":", 1)[0].strip()
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]{0,120}", error_type):
        error_type = "HistoricalStagingFailed"
    reason = "unclassified"
    if (error_type == "clientflow_release.runtime_prepare.RuntimePreparationError"
            and last[0].split(":", 1)[-1].lstrip().startswith(
                "Installeret runtime-entrypoint peger på uventet Python:")):
        reason = "entrypoint_interpreter_rejected"
    return error_type, reason


def evaluate_one(row, ref, archive, candidate, expected_id, expected_sha, *, test_bundle, test_target):
    snap = row["snapshot"]
    require(verify_download(archive, row) == {
        "source_tree_sha256": ref["source_tree_sha256"],
        "manifest_sha256": ref["manifest_sha256"]}, "Source bytes changed")
    # Use short ordinary staging paths. Long Server-rollback preparation is a
    # separate proof; do not claim it here. No real client state or systemd.
    # Separate private roots: the historical transaction needs a short
    # ordinary path, not the extra nested test-harness directory. This is
    # still a real unprivileged Layout and never the actual host root.
    with (tempfile.TemporaryDirectory(prefix="cf-", dir="/tmp") as temp,
          tempfile.TemporaryDirectory(prefix="", dir="/tmp") as staging_temp):
        work = Path(temp)
        isolated = Path(staging_temp)
        source_shebang_bytes = ordinary_stage_shebang_length(isolated, snap["target_release_id"])
        target_shebang_bytes = ordinary_stage_shebang_length(isolated, expected_id)
        require(max(source_shebang_bytes, target_shebang_bytes) <= 127,
                "Test ordinary path crosses shebang boundary")
        manifest, payload, size, digest, handle = open_verified_bundle(archive)
        with handle:
            require((size, digest) == (snap["bundle_size"], snap["bundle_sha256"]),
                    "Source inode identity changed")
            source = extract_verified_payload(payload, work / "src",
                                              expected_root=manifest["payload"]["root"])
            payload.assert_unchanged()
        prepare_runtime(source, manifest)
        stage = work / "stage"
        stage.mkdir()
        python = source / "runtime/bin/python"
        proc = subprocess.run(
            [str(python), "-I", "-B", "-c", OLD_CODE, str(source / "release/lib"),
             str(candidate), str(stage), expected_id, expected_sha],
            cwd=work, env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8",
                           "PYTHONDONTWRITEBYTECODE": "1", "PIP_CONFIG_FILE": os.devnull,
                           "PIP_NO_INDEX": "1"},
            capture_output=True, text=True, timeout=900, check=False)
        if proc.returncode:
            # Only the bounded exception type is printed; no credentials or raw
            # subprocess output are persisted. A failed pair remains failed.
            last = proc.stderr.strip().splitlines()[-1:] or [""]
            error_type = last[0].split(":", 1)[0].strip()
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]{0,120}", error_type):
                error_type = "HistoricalPreparationFailed"
            return {"source_release_id": snap["target_release_id"],
                    "source_bundle_sha256": snap["bundle_sha256"],
                    "source_commit": snap["source_commit"],
                    "status": "FAILED", "failure_type": error_type,
                    "direct_forward_certified": False}
        prefix = "HISTORICAL_PREPARATION_EVIDENCE="
        lines = [line[len(prefix):] for line in proc.stdout.splitlines() if line.startswith(prefix)]
        require(len(lines) == 1, "Missing historical execution evidence")
        evidence = json.loads(lines[0])
        require(evidence["candidate_id"] == expected_id
                and evidence["candidate_sha256"] == expected_sha
                and evidence["unsigned_install_denied"] is True
                and evidence["historical_format_verified"] is True
                and evidence["historical_runtime_prepared"] is True
                and evidence["activation_verified"] is False
                and evidence["direct_forward_certified"] is False,
                "Invalid historical execution evidence")
        stage_proc = subprocess.run(
            [str(python), "-I", "-B", "-c", STAGING_CODE, str(source / "release/lib"),
             str(archive), str(candidate), str(test_bundle), str(isolated),
             json.dumps(snap, sort_keys=True), json.dumps(test_target, sort_keys=True)],
            cwd=work, env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8",
                           "PYTHONDONTWRITEBYTECODE": "1", "PIP_CONFIG_FILE": os.devnull,
                           "PIP_NO_INDEX": "1"},
            capture_output=True, text=True, timeout=900, check=False)
        if stage_proc.returncode:
            error_type, reason = historical_staging_failure(stage_proc.stderr)
            return {"source_release_id": snap["target_release_id"],
                    "source_bundle_sha256": snap["bundle_sha256"],
                    "source_commit": snap["source_commit"], **evidence,
                    "status": "FAILED", "failure_type": error_type,
                    "failure_reason": reason,
                    "source_stage_shebang_bytes": source_shebang_bytes,
                    "target_stage_shebang_bytes": target_shebang_bytes,
                    "staging_transaction_verified": False}
        marker = "HISTORICAL_STAGING_EVIDENCE="
        observed = [line[len(marker):] for line in stage_proc.stdout.splitlines() if line.startswith(marker)]
        require(len(observed) == 1, "Missing staging transaction evidence")
        staging = json.loads(observed[0])
        require(staging["source_release_id"] == snap["target_release_id"]
                and staging["candidate_sha256"] == expected_sha
                and staging["test_bundle_sha256"] == test_target["test_bundle_sha256"]
                and all(staging[key] is True for key in ("staging_transaction_verified",
                    "idempotency_verified", "unsigned_stage_denied", "wrong_hash_denied",
                    "predecessor_preserved", "high_water_verified",
                    "isolated_activation_transaction_verified", "isolated_automatic_recovery_verified",
                    "wrong_activation_authority_denied", "simulated_health_boundary_order_verified",
                    "identity_fixture_preserved", "historical_failure_journal_verified"))
                and staging["historical_health_error_type"] == (
                    "TransactionError" if snap["target_release_sequence"] in (1250, 1251, 1252)
                    else "HealthCheckError")
                and staging["historical_runtime_seal_present"] is (snap["target_release_sequence"] >= 1255)
                and staging["activation_verified"] is False
                and staging["direct_forward_certified"] is False, "Invalid staging evidence")
        return {"source_release_id": snap["target_release_id"],
                "source_bundle_sha256": snap["bundle_sha256"],
                "source_commit": snap["source_commit"], "status": "PASS", **evidence, **staging}


def compare(directory, candidate_repo, handoff, source_sha, run_id, output):
    require(os.geteuid() != 0 and not os.environ.get("GH_TOKEN")
            and not os.environ.get("GITHUB_TOKEN"), "Require unprivileged credential-free proof")
    registry, rows, refs = scope(candidate_repo)
    check_source(candidate_repo, source_sha, registry)
    require(not directory.is_symlink() and directory.is_dir()
            and {p.name for p in directory.iterdir()} == {path_for(directory, row).name for row in rows},
            "Unexpected archive inventory")
    proof = verify_handoff(candidate_repo, handoff, source_sha=source_sha)
    rid = proof["release_id"]
    candidate = handoff / (rid + "-candidate.tar")
    digest = proof["candidate_sha256"]
    require(proof["release_approved"] is False and proof["deployment_authorized"] is False,
            "Unsigned proof required")
    # Transient test envelope, never a canonical approval run or registered
    # artifact. No keys, no publication, no output outside the temp directory.
    pairs = []
    with tempfile.TemporaryDirectory(prefix="cf-test-envelope-", dir="/tmp") as temp:
        test_bundle = Path(temp) / "CI-TEST-ONLY.tar"
        reference = f"CI-TEST-ONLY/{run_id}/{rid}"
        approved = approve_bundle(candidate, test_bundle, approval_reference=reference,
                                  expected_candidate_sha256=digest,
                                  expected_installer_sha256=proof["installer_sha256"],
                                  expected_source_commit=source_sha)
        _, test_sha = sha256_file(test_bundle)
        target = {"release_id": rid, "release_sequence": approved["release_sequence"],
                  "source_commit": source_sha, "candidate_sha256": digest,
                  "test_bundle_sha256": test_sha, "test_reference": reference}
        require(approved["release_approval"]["reference"] == reference
                and approved["release_approval"]["candidate_sha256"] == digest,
                "Invalid isolated test envelope")
        for row in rows:
            sid = row["snapshot"]["target_release_id"]
            result = evaluate_one(row, refs[sid], path_for(directory, row), candidate, rid, digest,
                                  test_bundle=test_bundle, test_target=target)
            pairs.append(result)
            print(json.dumps(result, sort_keys=True), flush=True)
    require(not test_bundle.exists(), "Test envelope was not destroyed")
    report = {"schema_version": 1, "kind": "exact_archive_candidate_preparation",
              "candidate_source_commit": source_sha, "candidate_release_id": rid,
              "candidate_sha256": digest, "canonical_build_run_id": run_id,
              "audit_source_commit": os.environ.get("GITHUB_SHA"),
              "security_policy_sha256": hashlib.sha256((ROOT / POLICY).read_bytes()).hexdigest(),
              "environment": platform.platform(), "source_scope": (
                  "registered_ordinary_reviewed" if approved["release_sequence"] >= 1260
                  else "registered_ordinary_1250_through_1258" if len(rows) == len(SEALED_SUCCESSOR_SCOPE)
                  else "registered_ordinary_1250_through_1257" if len(rows) == len(CACHE_FIXED_SCOPE)
                  else "registered_ordinary_1250_through_1256"),
              "pairs": pairs, "all_preparation_passed": all(p.get("historical_runtime_prepared") is True for p in pairs),
              "all_staging_passed": all(p.get("staging_transaction_verified") is True for p in pairs),
              "all_isolated_activation_recovery_passed": all(
                  p.get("isolated_activation_transaction_verified") is True
                  and p.get("isolated_automatic_recovery_verified") is True for p in pairs),
              "host_health_is_simulated": True,
              "test_envelope_destroyed": True,
              "complete_support_scope_certified": False, "direct_forward_certified": False,
              "approval_authorized": False, "deployment_authorized": False,
              "promotion_authorized": False}
    with output.open("x", encoding="utf-8") as handle:
        json.dump(report, handle, sort_keys=True, indent=2)
        handle.write("\n")
    return (report["all_preparation_passed"] and report["all_staging_passed"]
            and report["all_isolated_activation_recovery_passed"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["resolve", "download", "compare"])
    parser.add_argument("--directory", type=Path)
    parser.add_argument("--candidate-repo", type=Path)
    parser.add_argument("--handoff", type=Path)
    parser.add_argument("--source-sha")
    parser.add_argument("--run-id", type=int)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    require(os.geteuid() != 0, "Ephemeral unprivileged runner required")
    if args.mode == "resolve":
        require(type(args.run_id) is int and args.run_id > 0, "Invalid build run ID")
        run = api(f"repos/{REPOSITORY}/actions/runs/{args.run_id}")
        sha = require_build_run(run, run_id=args.run_id, expected_sha=args.source_sha)
        with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as handle:
            handle.write(f"sha={sha}\nrun_id={args.run_id}\n")
        return 0
    if args.mode == "download":
        require(args.candidate_repo is not None and args.source_sha is not None,
                "Exact candidate source required for archive download")
        download_inputs(args.directory, args.candidate_repo, args.source_sha)
        return 0
    return 0 if compare(args.directory, args.candidate_repo, args.handoff,
                        args.source_sha, args.run_id, args.output) else 1


if __name__ == "__main__":
    raise SystemExit(main())
