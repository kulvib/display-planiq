"""Run only as the disposable guest's unprivileged archive user.

Exercise original transaction state, definitions and runtime binaries. The initial
active state and failing health probe are fixtures. No client service is enabled.
"""

from pathlib import Path
import json
import os
import runpy
import signal
import sys
import uuid

ROOT = Path(__file__).resolve().parents[1]
WORK = Path("/cf")
sys.path[:0] = [str(ROOT), str(ROOT / "backend")]
from service1.clientflow_distribution import matrix
from service1.clientflow_managed_release_registry import require
from scripts.clientflow_legacy_preparation import checked_library, match


def exercise(request, phase):
    source, target = (request["edge"][k] for k in ("source", "target"))
    sid, tid = source["target_release_id"], target["target_release_id"]
    plan = matrix()
    require(
        os.geteuid() == 65534
        and WORK.stat().st_uid == os.geteuid()
        and WORK.resolve() == WORK
        and plan.edge(sid) == request["edge"],
        "Wrong archive fixture",
    )
    # Use the extracted predecessor until the simulated activation is committed.
    # After an actual reboot use the installed target's interpreter and library.
    rebooted = phase == "rebooted"
    root = WORK / "opt/clientflow/releases" / tid if rebooted else Path(request["extracted"])
    library = checked_library(root, target if rebooted else source)
    sys.path.insert(0, str(library))
    from clientflow_release import transaction as tx

    require(
        Path(sys.prefix).resolve() == root / "runtime"
        and Path(tx.__file__).resolve() == library / "clientflow_release/transaction.py",
        "Wrong archived interpreter",
    )
    layout = tx.Layout(WORK)
    coordination = layout.path("/var/lib/clientflow/install-coordinator")
    binding = dict(owner="update_clientflow", operation_id=request["uuid"], root=coordination)
    identity = layout.path("/etc/clientflow/identity.json")
    expected = json.loads(identity.read_bytes())
    require(
        expected["client_id"] == 424242
        and expected["kiosk_user"] == "clientflow-kiosk"
        and str(uuid.UUID(expected["terminal_credential_id"])) == expected["terminal_credential_id"],
        "Not enrolled",
    )

    def stage(name, snapshot):
        return tx.stage_bundle(
            ROOT / (name + ".tar"),
            release_id=snapshot["target_release_id"],
            expected_bundle_sha256=snapshot["bundle_sha256"],
            layout=layout,
        )["status"]

    if phase == "source":
        require(not layout.state_file.exists() and stage("source", source) == "staged", "Source not clean")
        state = tx.load_state(layout)
        match(state["installed"][sid], source)
        require(state["highest_release_sequence"] == source["target_release_sequence"], "Source high water")
        state["active_release_id"] = sid
        state["staged_release_id"] = None
        layout.active.symlink_to("releases/" + sid)
        tx.save_state(layout, state)
        tx.install_coordinator.claim(**binding)
        return
    require(json.loads(identity.read_bytes()) == expected, "Identity changed")
    if phase == "stage":
        require(stage("target", target) == "staged", "Expected fresh stage")
        os.kill(os.getpid(), signal.SIGKILL)
    probe = runpy.run_path(str(ROOT / "scripts/clientflow_isolated_client.py"))["runtime_health"]
    state = tx.load_state(layout)
    original = state["installed"]
    match(original[sid], source)
    match(original[tid], target)
    require(
        state["highest_release_sequence"] == target["target_release_sequence"]
        and state["activation_intent"] is None,
        "Pending activation or high-water mismatch",
    )
    if rebooted:
        require(
            state["active_release_id"] == tx._read_active_release_id(layout) == tid
            and state["previous_release_id"] == sid
            and state["staged_release_id"] is None
            and state["history"][-1]["event"] == "activated"
            and tx.install_coordinator.snapshot(root=coordination) is None,
            "Reboot state changed",
        )
        manifest = tx.load_secure_json(root / "release-manifest.json", forbidden_mode_bits=0o022)
        tx._verify_live_runtime_seal(layout, tid, manifest)
        require(probe(layout, tid, target["target_version"], False), "Reboot probe failed")
        # Use the actual target trust store. No signing material belongs in CI.
        try:
            tx.rollback_release(
                layout=layout,
                release_id=sid,
                reason="Disposable unsigned request",
                expected_release_approval_reference=source["release_approval_reference"],
            )
        except tx.TransactionError as error:
            require(
                isinstance(error.__cause__, tx.RollbackPermitError)
                and str(error.__cause__) == "Rollback kræver særskilt centralt signeret tilladelse"
                and tx.load_state(layout) == state
                and tx._read_active_release_id(layout) == tid
                and tx.install_coordinator.snapshot(root=coordination) is None,
                "Unexpected rollback rejection or mutation",
            )
        else:
            raise ValueError("Unsigned rollback was accepted")
        return

    require(
        phase == "recover"
        and state["active_release_id"] == tx._read_active_release_id(layout) == sid
        and state["staged_release_id"] == tid
        and probe(layout, sid, source["target_version"], False),
        "Interrupted state changed",
    )
    identity_before = identity.read_bytes()
    apply = tx._apply_definitions
    health = tx._health_check
    observed = []

    def definitions(value, release):
        require(
            value == layout and release in (layout.releases / tid, layout.releases / sid),
            "Definition layout changed",
        )
        return apply(value, release, kiosk_user="clientflow-kiosk", kiosk_uid=424243, client_id=424242)

    def runtime(value, rid, *, timeout):
        require(value == layout and rid in (sid, tid), "Unexpected runtime")
        health(value, rid, timeout=timeout)
        fail = rid == tid and not observed
        snap = target if rid == tid else source
        ok = probe(value, rid, snap["target_version"], fail)
        observed.append((rid, ok))
        if not ok:
            raise injected

    def no_host(*args, **kwargs):
        raise RuntimeError("Host operation denied")

    # The archive's ordinary non-host layout never controls systemd. Supply
    # fixture UID and wrap its original tree health with a real process probe.
    tx._run = no_host
    tx._apply_definitions = definitions
    tx._health_check = runtime
    unit = "clientflow-status-agent.service"
    injected = (
        tx.TransactionError("Health checks fejlede for: " + unit)
        if source["target_release_sequence"] < 1254
        else tx.HealthCheckError([unit])
    )
    for attempt in range(2):
        if attempt:
            binding["operation_id"] = str(uuid.uuid4())
        tx.install_coordinator.claim(**binding)
        require(
            stage("target", target) == "already_staged" and tx.load_state(layout)["installed"] == original,
            "Restage changed installation",
        )
        try:
            result = tx.activate_release(
                tid,
                layout=layout,
                expected_release_approval_reference=target["release_approval_reference"],
                expected_update_deployment_id=binding["operation_id"],
            )
        except tx.TransactionError as error:
            require(not attempt and error.__cause__ is injected, "Unexpected failure")
            expected_id, event = sid, "automatic_rollback_completed"
        else:
            require(attempt and result["status"] == "active", "Missing failure or activation")
            expected_id, event = tid, "activated"
        state = tx.load_state(layout)
        last = state["history"][-1]
        recorded = state["installed"]
        if attempt:
            require(bool(recorded[tid].pop("activated_at", None)), "Missing activation time")
        require(
            last["event"] == event
            and recorded == original
            and state["activation_intent"] is None
            and identity.read_bytes() == identity_before
            and state["highest_release_sequence"] == target["target_release_sequence"]
            and state["active_release_id"] == tx._read_active_release_id(layout) == expected_id,
            "Unexpected durable transaction outcome",
        )
        if not attempt:
            require(
                last["failed_release_id"] == tid
                and last["restored_release_id"] == sid
                and last["activation_failure"]["step"] == "health_check",
                "Recovery journal changed",
            )
        tx.install_coordinator.release(**binding)
    require(observed == [(tid, False), (sid, True), (tid, True)], "Wrong process health sequence")


if __name__ == "__main__":
    exercise(json.load(sys.stdin), sys.argv[1])
