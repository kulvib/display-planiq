from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys
import tempfile
import uuid

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
RELEASE_LIB = REPO_ROOT / "client/release/lib"
if str(RELEASE_LIB) not in sys.path:
    sys.path.insert(0, str(RELEASE_LIB))

from clientflow_release.transaction import Layout, TransactionError  # noqa: E402
from clientflow_release.update_controller import (  # noqa: E402
    UpdateController,
    UpdateControllerError,
    secure_ingest_verified_artifact,
)
from clientflow_release.updater_config import UpdaterConfig  # noqa: E402
from clientflow_release.updater_state import DeploymentSnapshot  # noqa: E402
from clientflow_release.updater_transport import UpdaterTransportError  # noqa: E402


def _deployment(*, state: str = "verified", bundle: bytes = b"approved-bundle-controller") -> dict:
    return {
        "id": str(uuid.uuid4()),
        "client_id": 23,
        "target_release_id": "clientflow-1.3.1-seq-1301",
        "target_version": "1.3.1",
        "target_release_sequence": 1301,
        "bundle_sha256": hashlib.sha256(bundle).hexdigest(),
        "bundle_size": len(bundle),
        "release_approval_reference": "approval-controller-test",
        "release_candidate_sha256": hashlib.sha256(b"candidate-controller").hexdigest(),
        "source_commit": "b" * 40,
        "allow_downgrade": False,
        "reason": None,
        "requested_by_user_id": 1,
        "requested_at": "2026-08-21T08:00:00Z",
        "state": state,
        "state_updated_at": "2026-08-21T08:00:00Z",
        "completed_at": None,
        "observed_previous_release_id": None,
        "observed_release_id": None,
        "observed_release_sequence": None,
        "failure_code": None,
        "failure_message": None,
    }


def _config(tmp: Path) -> UpdaterConfig:
    return UpdaterConfig(
        backend_url="https://display.example.invalid",
        client_id=23,
        credential_id=str(uuid.uuid4()),
        key_id="test-key-id",
        private_key=tmp / "private-key.pem",
        state_root=tmp / "controller-state",
        ca_file=None,
    )


def _write_updater_state(root: Path, deployment: dict, bundle: bytes) -> DeploymentSnapshot:
    snapshot = DeploymentSnapshot.from_backend(deployment)
    artifacts = root / "artifacts"
    artifacts.mkdir(parents=True, mode=0o700)
    root.chmod(0o700)
    artifacts.chmod(0o700)
    filename = f"{snapshot.deployment_id}-{snapshot.bundle_sha256}.tar"
    artifact = artifacts / filename
    artifact.write_bytes(bundle)
    artifact.chmod(0o600)
    state = {
        "schema_version": 1,
        "deployment": snapshot.to_dict(),
        "pending_event": None,
        "artifact": {
            "deployment_id": snapshot.deployment_id,
            "bundle_sha256": snapshot.bundle_sha256,
            "bundle_size": snapshot.bundle_size,
            "filename": filename,
        },
    }
    state_path = root / "state.json"
    state_path.write_text(json.dumps(state), encoding="utf-8")
    state_path.chmod(0o600)
    return snapshot


def _manifest(snapshot: DeploymentSnapshot) -> dict:
    return {
        "release_id": snapshot.target_release_id,
        "version": snapshot.target_version,
        "release_sequence": snapshot.target_release_sequence,
        "release_approval": {
            "reference": snapshot.release_approval_reference,
            "candidate_sha256": snapshot.release_candidate_sha256,
        },
        "source": {"commit": snapshot.source_commit, "dirty": False},
    }


def _record(snapshot: DeploymentSnapshot, manifest: dict) -> dict:
    return {
        "version": snapshot.target_version,
        "release_sequence": snapshot.target_release_sequence,
        "manifest_sha256": hashlib.sha256(
            json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest(),
        "bundle_sha256": snapshot.bundle_sha256,
        "bundle_size": snapshot.bundle_size,
        "release_approval_reference": snapshot.release_approval_reference,
        "release_candidate_sha256": snapshot.release_candidate_sha256,
        "source_commit": snapshot.source_commit,
        "staged_at": "2026-08-21T08:01:00Z",
    }


class FakeTransport:
    def __init__(
        self,
        deployment: dict,
        actions: list[str],
        *,
        fail_activation_start: bool = False,
        lose_activation_start_response: bool = False,
    ):
        self.deployment = dict(deployment)
        self.actions = actions
        self.fail_activation_start = fail_activation_start
        self.lose_activation_start_response = lose_activation_start_response
        self.rollback_payload = None

    def issue_access_token(self) -> str:
        return "token"

    def get_active_deployment(self, _access_token: str):
        if self.deployment.get("completed_at") is not None:
            return None
        return dict(self.deployment)

    def report_event(self, _access_token: str, event: dict):
        event_type = event["event_type"]
        self.actions.append(event_type)
        transitions = {
            ("verified", "staged"): "staged",
            ("activating", "health_check_started"): "health_check",
            ("health_check", "succeeded"): "succeeded",
            ("activating", "rollback_started"): "rolling_back",
            ("health_check", "rollback_started"): "rolling_back",
            ("rolling_back", "rolled_back"): "rolled_back",
            ("activating", "recovery_failed"): "recovery_failed",
            ("health_check", "recovery_failed"): "recovery_failed",
            ("rolling_back", "recovery_failed"): "recovery_failed",
        }
        key = (self.deployment["state"], event_type)
        if key not in transitions:
            raise AssertionError(f"Unexpected transition: {key}")
        self.deployment["state"] = transitions[key]
        if event_type == "rolled_back":
            self.rollback_payload = dict(event["payload"])
        if self.deployment["state"] in {"succeeded", "rolled_back", "recovery_failed"}:
            self.deployment["completed_at"] = "2026-08-21T08:05:00Z"
        return {"deployment": dict(self.deployment), "replayed": False}

    def get_rollback_terminal(self, _access_token, deployment_id):
        assert deployment_id == self.deployment["id"]
        assert self.rollback_payload is not None
        return {"deployment": dict(self.deployment),
                "restored_release_id": self.rollback_payload["restored_release_id"]}

    def start_activation(self, _access_token: str, *, deployment_id: str, event_id: str, occurred_at: str):
        assert deployment_id == self.deployment["id"]
        assert uuid.UUID(event_id)
        assert occurred_at.endswith("Z")
        self.actions.append("activation_start")
        if self.fail_activation_start:
            raise UpdaterTransportError("activation gate unavailable")
        assert self.deployment["state"] == "staged"
        self.deployment["state"] = "activating"
        if self.lose_activation_start_response:
            self.lose_activation_start_response = False
            raise UpdaterTransportError("activation response lost")
        return dict(self.deployment)


def _controller_fixture(
    tmp: Path,
    *,
    fail_activation_start: bool = False,
    lose_activation_start_response: bool = False,
):
    bundle = b"approved-bundle-controller"
    deployment = _deployment(bundle=bundle)
    updater_root = tmp / "updater"
    updater_root.mkdir(mode=0o700)
    snapshot = _write_updater_state(updater_root, deployment, bundle)
    layout = Layout(tmp / "root")
    layout.releases.mkdir(parents=True, mode=0o755)
    actions: list[str] = []
    transport = FakeTransport(
        deployment,
        actions,
        fail_activation_start=fail_activation_start,
        lose_activation_start_response=lose_activation_start_response,
    )
    local_state = {
        "schema_version": 2,
        "highest_release_sequence": 1200,
        "active_release_id": "clientflow-1.3.0-seq-1200",
        "active_symlink_release_id": "clientflow-1.3.0-seq-1200",
        "previous_release_id": None,
        "staged_release_id": None,
        "installed": {},
        "history": [],
    }

    def stage_func(bundle_path: Path, *, release_id: str, expected_bundle_sha256: str, install_mode: str, layout: Layout):
        actions.append("local_stage")
        assert bundle_path.read_bytes() == bundle
        assert release_id == snapshot.target_release_id
        assert expected_bundle_sha256 == snapshot.bundle_sha256
        assert install_mode == "in_place_update"
        manifest = _manifest(snapshot)
        release_root = layout.releases / snapshot.target_release_id
        release_root.mkdir(parents=True, exist_ok=True)
        manifest_path = release_root / "release-manifest.json"
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        manifest_path.chmod(0o444)
        for relative in (
            "client-runtime/systemd/clientflow-update-controller.service",
            "client-runtime/libexec/update-controller",
            "release/lib/clientflow_release/update_controller.py",
            "release/lib/clientflow_release/update_controller_entrypoint.py",
        ):
            required = release_root / relative
            required.parent.mkdir(parents=True, exist_ok=True)
            required.write_text(
                (REPO_ROOT / "client/systemd/clientflow-update-controller.service").read_text(encoding="utf-8")
                if relative == "client-runtime/systemd/clientflow-update-controller.service"
                else "controller-support\n",
                encoding="utf-8",
            )
            required.chmod(0o444)
        local_state["installed"][snapshot.target_release_id] = _record(snapshot, manifest)
        local_state["highest_release_sequence"] = snapshot.target_release_sequence
        local_state["staged_release_id"] = snapshot.target_release_id
        return {"status": "staged"}

    def activate_func(release_id: str, *, expected_release_approval_reference: str, layout: Layout, expected_update_deployment_id: str):
        actions.append("local_activate")
        assert transport.deployment["state"] == "activating"
        assert release_id == snapshot.target_release_id
        assert expected_release_approval_reference == snapshot.release_approval_reference
        previous = local_state["active_release_id"]
        local_state["previous_release_id"] = previous
        local_state["active_release_id"] = snapshot.target_release_id
        local_state["active_symlink_release_id"] = snapshot.target_release_id
        local_state["staged_release_id"] = None
        local_state["installed"][snapshot.target_release_id]["activated_at"] = "2026-08-21T08:03:00Z"
        return {"status": "active", "release_id": release_id, "previous_release_id": previous}

    controller = UpdateController(
        _config(tmp),
        transport=transport,
        source_state_root=updater_root,
        controller_state_root=tmp / "controller-state",
        layout=layout,
        stage_func=stage_func,
        activate_func=activate_func,
        status_func=lambda _layout: dict(local_state),
        save_state_func=lambda _layout, state: local_state.update(state),
    )
    return controller, transport, snapshot, actions, local_state


def test_controller_secure_ingest_rejects_artifact_that_does_not_match_snapshot():
    with tempfile.TemporaryDirectory() as raw_tmp:
        tmp = Path(raw_tmp)
        bundle = b"approved-bundle-controller"
        deployment = _deployment(bundle=bundle)
        updater_root = tmp / "updater"
        updater_root.mkdir(mode=0o700)
        snapshot = _write_updater_state(updater_root, deployment, bundle)
        artifact = updater_root / "artifacts" / f"{snapshot.deployment_id}-{snapshot.bundle_sha256}.tar"
        artifact.write_bytes(b"tampered-bundle")
        artifact.chmod(0o600)
        with pytest.raises(UpdateControllerError, match="størrelse|SHA-256"):
            secure_ingest_verified_artifact(
                source_state_root=updater_root,
                controller_state_root=tmp / "controller-state",
                snapshot=snapshot,
            )


def test_controller_full_verified_to_succeeded_order_is_fail_closed():
    with tempfile.TemporaryDirectory() as raw_tmp:
        controller, transport, snapshot, actions, _local_state = _controller_fixture(Path(raw_tmp))
        result = controller.run_once()
        assert result["status"] == "succeeded"
        assert result["release_id"] == snapshot.target_release_id
        assert actions == [
            "local_stage",
            "staged",
            "activation_start",
            "local_activate",
            "health_check_started",
            "succeeded",
        ]
        assert transport.deployment["completed_at"] is not None


def test_controller_backend_activation_gate_failure_prevents_local_activation():
    with tempfile.TemporaryDirectory() as raw_tmp:
        controller, _transport, _snapshot, actions, _local_state = _controller_fixture(
            Path(raw_tmp), fail_activation_start=True
        )
        with pytest.raises(UpdaterTransportError, match="activation gate unavailable"):
            controller.run_once()
        assert actions == ["local_stage", "staged", "activation_start"]
        assert "local_activate" not in actions


def test_controller_automatic_local_rollback_is_reported_to_backend():
    with tempfile.TemporaryDirectory() as raw_tmp:
        tmp = Path(raw_tmp)
        controller, transport, snapshot, actions, local_state = _controller_fixture(tmp)

        def rollback_activate(release_id: str, *, expected_release_approval_reference: str, layout: Layout, expected_update_deployment_id: str):
            actions.append("local_activate")
            assert transport.deployment["state"] == "activating"
            local_state["history"].append({
                "event": "automatic_rollback_completed",
                "failed_release_id": release_id,
                "restored_release_id": local_state["active_release_id"],
            })
            local_state["staged_release_id"] = release_id
            raise TransactionError("Aktivering fejlede; tidligere release blev automatisk gendannet")

        controller.activate_func = rollback_activate
        result = controller.run_once()
        assert result["status"] == "rolled_back"
        assert result["release_id"] == snapshot.target_release_id
        assert local_state["staged_release_id"] is None
        assert local_state["highest_release_sequence"] == snapshot.target_release_sequence
        assert snapshot.target_release_id in local_state["installed"]
        assert actions == [
            "local_stage",
            "staged",
            "activation_start",
            "local_activate",
            "rollback_started",
            "rolled_back",
        ]


def test_activation_start_response_loss_recovers_without_repeating_local_stage():
    with tempfile.TemporaryDirectory() as raw_tmp:
        controller, transport, snapshot, actions, _local_state = _controller_fixture(
            Path(raw_tmp), lose_activation_start_response=True
        )
        with pytest.raises(UpdaterTransportError, match="activation response lost"):
            controller.run_once()
        assert transport.deployment["state"] == "activating"
        assert controller.controller_state.phase == "staged"
        assert actions == ["local_stage", "staged", "activation_start"]

        result = controller.run_once()
        assert result["status"] == "succeeded"
        assert result["release_id"] == snapshot.target_release_id
        assert controller.controller_state.phase == "activation_succeeded"
        assert actions == [
            "local_stage",
            "staged",
            "activation_start",
            "local_activate",
            "health_check_started",
            "succeeded",
        ]


def test_old_rollback_history_before_activation_anchor_is_not_reused_for_current_deployment():
    with tempfile.TemporaryDirectory() as raw_tmp:
        controller, transport, snapshot, actions, local_state = _controller_fixture(Path(raw_tmp))
        local_state["history"].append({
            "event": "automatic_rollback_completed",
            "failed_release_id": snapshot.target_release_id,
            "restored_release_id": local_state["active_release_id"],
            "at": "2026-08-20T07:00:00Z",
        })

        def fail_without_transaction_outcome(
            release_id: str, *, expected_release_approval_reference: str, layout: Layout, expected_update_deployment_id: str
        ):
            actions.append("local_activate")
            assert transport.deployment["state"] == "activating"
            raise TransactionError("synthetic crash without transaction outcome")

        controller.activate_func = fail_without_transaction_outcome
        with pytest.raises(UpdateControllerError, match="uden et entydigt deployment-bound recovery-resultat"):
            controller.run_once()
        assert controller.controller_state.phase == "activation_authorized"
        assert actions == ["local_stage", "staged", "activation_start", "local_activate"]
        assert "rollback_started" not in actions
        assert "rolled_back" not in actions


def test_crash_after_local_activation_recovers_from_exact_active_release_without_reactivation():
    with tempfile.TemporaryDirectory() as raw_tmp:
        tmp = Path(raw_tmp)
        controller, transport, snapshot, actions, local_state = _controller_fixture(tmp)

        # Materialize the verified/staged half and the backend activation gate,
        # then simulate a process death after the transaction made the exact
        # target active but before controller outcome state was persisted.
        controller.controller_state.bind(snapshot)
        controller._stage_verified(snapshot)
        deployment = controller._report_staged(snapshot)
        assert deployment is not None and deployment["state"] == "staged"
        deployment = controller._authorize_activation(snapshot)
        assert deployment is not None and deployment["state"] == "activating"
        assert controller.controller_state.phase == "activation_authorized"

        previous = local_state["active_release_id"]
        local_state["previous_release_id"] = previous
        local_state["active_release_id"] = snapshot.target_release_id
        local_state["active_symlink_release_id"] = snapshot.target_release_id
        local_state["staged_release_id"] = None
        local_state["installed"][snapshot.target_release_id]["activated_at"] = "2026-08-21T08:03:00Z"

        controller.activate_func = lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("local activation must not run twice")
        )
        result = controller.run_once()
        assert result["status"] == "succeeded"
        assert controller.controller_state.phase == "activation_succeeded"
        assert actions == [
            "local_stage",
            "staged",
            "activation_start",
            "health_check_started",
            "succeeded",
        ]


def test_backend_inactive_clears_stale_root_handoff_state():
    with tempfile.TemporaryDirectory() as raw_tmp:
        tmp = Path(raw_tmp)
        controller, transport, snapshot, _actions, _local_state = _controller_fixture(tmp)
        controller.controller_state.bind(snapshot)
        handoff_root = controller.controller_state_root / "handoff"
        handoff_root.mkdir(mode=0o700)
        stale = handoff_root / "stale.tar"
        stale.write_bytes(b"stale")
        stale.chmod(0o600)
        transport.deployment["completed_at"] = "2026-08-21T08:05:00Z"
        transport.deployment["state"] = "cancelled"

        result = controller.run_once()
        assert result == {"status": "idle", "deployment_id": None, "release_id": None}
        assert controller.controller_state.phase == "idle"
        assert not stale.exists()


def test_target_release_without_controller_support_is_not_authorized_for_activation():
    with tempfile.TemporaryDirectory() as raw_tmp:
        controller, _transport, snapshot, actions, _local_state = _controller_fixture(Path(raw_tmp))
        original_stage = controller.stage_func

        def stage_without_helper(*args, **kwargs):
            result = original_stage(*args, **kwargs)
            missing = controller.layout.releases / snapshot.target_release_id / "client-runtime/libexec/update-controller"
            missing.unlink()
            return result

        controller.stage_func = stage_without_helper
        with pytest.raises(UpdateControllerError, match="mangler canonical update-controller support"):
            controller.run_once()
        assert actions == ["local_stage"]
        assert "staged" not in actions
        assert "activation_start" not in actions


def test_controller_resumes_exact_transaction_activation_intent_after_symlink_swap_crash():
    with tempfile.TemporaryDirectory() as raw_tmp:
        tmp = Path(raw_tmp)
        controller, transport, snapshot, actions, local_state = _controller_fixture(tmp)

        controller.controller_state.bind(snapshot)
        controller._stage_verified(snapshot)
        deployment = controller._report_staged(snapshot)
        assert deployment is not None and deployment["state"] == "staged"
        deployment = controller._authorize_activation(snapshot)
        assert deployment is not None and deployment["state"] == "activating"

        previous = local_state["active_release_id"]
        local_state["activation_intent"] = {
            "release_id": snapshot.target_release_id,
            "previous_release_id": previous,
            "release_approval_reference": snapshot.release_approval_reference,
            "started_at": "2026-08-26T10:00:00Z",
        }
        local_state["active_symlink_release_id"] = snapshot.target_release_id

        def resume_activate(release_id: str, *, expected_release_approval_reference: str, layout: Layout, expected_update_deployment_id: str):
            actions.append("local_resume")
            assert release_id == snapshot.target_release_id
            assert expected_release_approval_reference == snapshot.release_approval_reference
            assert local_state["activation_intent"]["previous_release_id"] == previous
            local_state["previous_release_id"] = previous
            local_state["active_release_id"] = snapshot.target_release_id
            local_state["active_symlink_release_id"] = snapshot.target_release_id
            local_state["staged_release_id"] = None
            local_state["activation_intent"] = None
            local_state["installed"][snapshot.target_release_id]["activated_at"] = "2026-08-26T10:01:00Z"
            return {"status": "active", "release_id": release_id, "previous_release_id": previous}

        controller.activate_func = resume_activate
        result = controller.run_once()

        assert result["status"] == "succeeded"
        assert "local_resume" in actions
        assert controller.controller_state.phase == "activation_succeeded"


def test_controller_idle_bootstrap_does_not_issue_second_active_deployment_request():
    with tempfile.TemporaryDirectory() as raw_tmp:
        controller, transport, _snapshot, _actions, _local_state = _controller_fixture(Path(raw_tmp))

        def bootstrap():
            return "token", True, None

        def unexpected_get(_access_token: str):
            raise AssertionError("bootstrap ACK must suppress the historical active-deployment GET")

        transport.issue_access_token_with_active_deployment = bootstrap
        transport.get_active_deployment = unexpected_get

        result = controller.run_once()

        assert result == {"status": "idle", "deployment_id": None, "release_id": None}
        assert controller.controller_state.phase == "idle"


def test_controller_recovers_exact_failed_local_rollback_before_reporting_backend_failure():
    """A recoverable 1240-style failure must report rolled_back, never succeeded."""
    with tempfile.TemporaryDirectory() as raw_tmp:
        controller, transport, snapshot, actions, local_state = _controller_fixture(Path(raw_tmp))
        previous = local_state["active_release_id"]

        def fail_activation(release_id: str, *, expected_release_approval_reference: str, layout: Layout, expected_update_deployment_id: str):
            actions.append("local_activate")
            local_state["activation_intent"] = {
                "release_id": release_id,
                "previous_release_id": previous,
                "release_approval_reference": expected_release_approval_reference,
            }
            local_state["history"].append({
                "event": "automatic_rollback_failed",
                "release_id": release_id,
                "previous_release_id": previous,
            })
            raise TransactionError("Aktivering og automatisk rollback fejlede")

        def resume(*, expected_failed_release_id, expected_previous_release_id,
                   expected_release_approval_reference, layout):
            assert expected_failed_release_id == snapshot.target_release_id
            assert expected_previous_release_id == previous
            assert expected_release_approval_reference == snapshot.release_approval_reference
            assert layout == controller.layout
            actions.append("local_recover_rollback")
            local_state["activation_intent"] = None
            local_state["history"].append({
                "event": "automatic_rollback_completed",
                "failed_release_id": snapshot.target_release_id,
                "restored_release_id": previous,
            })
            return {"status": "rolled_back", "restored_release_id": previous}

        controller.activate_func = fail_activation
        controller.recovery_func = resume
        result = controller.run_once()
        assert result["status"] == "rolled_back"
        assert transport.deployment["state"] == "rolled_back"
        assert controller.controller_state.phase == "rolled_back"
        assert actions == [
            "local_stage", "staged", "activation_start", "local_activate",
            "local_recover_rollback", "rollback_started", "rolled_back",
        ]
        assert "succeeded" not in actions
        assert "recovery_failed" not in actions


def test_controller_failed_retry_keeps_terminal_recovery_failed_and_pending_intent():
    with tempfile.TemporaryDirectory() as raw_tmp:
        controller, transport, snapshot, actions, local_state = _controller_fixture(Path(raw_tmp))
        previous = local_state["active_release_id"]

        def fail_activation(release_id, *, expected_release_approval_reference, layout, expected_update_deployment_id):
            local_state["activation_intent"] = {
                "release_id": release_id,
                "previous_release_id": previous,
                "release_approval_reference": expected_release_approval_reference,
            }
            local_state["history"].append({
                "event": "automatic_rollback_failed",
                "release_id": release_id,
                "previous_release_id": previous,
            })
            raise TransactionError("activation failure")

        def fail_recovery(**_kwargs):
            actions.append("local_recovery_attempt")
            raise TransactionError("recovery health check failed")

        controller.activate_func = fail_activation
        controller.recovery_func = fail_recovery
        result = controller.run_once()
        assert result["status"] == "recovery_failed"
        assert controller.controller_state.phase == "recovery_failed"
        assert transport.deployment["state"] == "recovery_failed"
        assert local_state["activation_intent"] is not None
        assert actions[-2:] == ["local_recovery_attempt", "recovery_failed"]
        assert "succeeded" not in actions


def test_controller_restart_retries_pending_recovery_before_reporting_backend_terminal():
    with tempfile.TemporaryDirectory() as raw_tmp:
        controller, transport, snapshot, actions, local_state = _controller_fixture(Path(raw_tmp))
        controller.controller_state.bind(snapshot)
        controller._stage_verified(snapshot)
        deployment = controller._report_staged(snapshot)
        assert deployment and deployment["state"] == "staged"
        deployment = controller._authorize_activation(snapshot)
        assert deployment and deployment["state"] == "activating"
        previous = local_state["active_release_id"]
        local_state["activation_intent"] = {
            "release_id": snapshot.target_release_id,
            "previous_release_id": previous,
            "release_approval_reference": snapshot.release_approval_reference,
        }
        local_state["history"].append({
            "event": "automatic_rollback_failed",
            "release_id": snapshot.target_release_id,
            "previous_release_id": previous,
        })
        from clientflow_release.update_controller import LocalActivationOutcome
        controller.controller_state.mark_outcome(LocalActivationOutcome("recovery_failed"))

        def resume(**_kwargs):
            actions.append("resume_after_restart")
            local_state["activation_intent"] = None
            local_state["history"].append({
                "event": "automatic_rollback_completed",
                "failed_release_id": snapshot.target_release_id,
                "restored_release_id": previous,
            })
            return {"status": "rolled_back", "restored_release_id": previous}

        controller.recovery_func = resume
        controller.activate_func = lambda *_args, **_kwargs: pytest.fail("must not reactivate failed target")
        result = controller.run_once()
        assert result["status"] == "rolled_back"
        assert controller.controller_state.phase == "rolled_back"
        assert transport.deployment["state"] == "rolled_back"
        assert actions[-3:] == ["resume_after_restart", "rollback_started", "rolled_back"]


@pytest.mark.parametrize("directive", [
    "ProtectHome=yes", "BindPaths=/home", "BindPaths=/home/other-user",
])
def test_controller_rejects_target_with_incompatible_home_isolation_before_backend_gate(directive):
    with tempfile.TemporaryDirectory() as raw_tmp:
        controller, transport, snapshot, actions, _local_state = _controller_fixture(Path(raw_tmp))
        original_stage = controller.stage_func

        def stage_unsafe(*args, **kwargs):
            result = original_stage(*args, **kwargs)
            unit = controller.layout.releases / snapshot.target_release_id / (
                "client-runtime/systemd/clientflow-update-controller.service"
            )
            text = unit.read_text(encoding="utf-8")
            if directive.startswith("ProtectHome"):
                text = text.replace("ProtectHome=tmpfs", directive)
            else:
                text = text.replace("BindPaths=/home/clientflow-kiosk", directive)
            unit.chmod(0o644)
            unit.write_text(text, encoding="utf-8")
            unit.chmod(0o444)
            return result

        controller.stage_func = stage_unsafe
        with pytest.raises(UpdateControllerError, match="kiosk-home sandkasse"):
            controller.run_once()
        assert transport.deployment["state"] == "verified"
        assert actions == ["local_stage"]


def test_staged_update_waits_for_active_kiosk_without_activation_authorization():
    with tempfile.TemporaryDirectory() as raw_tmp:
        controller, transport, snapshot, actions, local_state = _controller_fixture(Path(raw_tmp))
        controller._kiosk_session_ready = lambda: False
        result = controller.run_once()
        assert result["status"] == "waiting_for_kiosk_session"
        assert transport.deployment["state"] == "staged"
        assert actions == ["local_stage", "staged"]
        assert local_state.get("activation_intent") is None
        controller._kiosk_session_ready = lambda: True
        assert controller.run_once()["status"] == "succeeded"
        assert actions.count("local_stage") == 1
        assert actions.count("activation_start") == 1


@pytest.mark.parametrize("expire", [False, True])
def test_display_only_rollback_wait_is_durable_and_bounded(monkeypatch, expire):
    from clientflow_release import update_controller as module
    with tempfile.TemporaryDirectory() as raw_tmp:
        controller, transport, snapshot, actions, local_state = _controller_fixture(Path(raw_tmp))
        previous = local_state["active_release_id"]
        available = True
        clock = "2026-11-29T11:00:00Z"
        monkeypatch.setattr(module, "_now", lambda: clock)
        controller._kiosk_session_ready = lambda: available

        def fail_activation(release_id, *, expected_release_approval_reference, layout, expected_update_deployment_id):
            nonlocal available
            available = False
            actions.append("local_activate")
            local_state["activation_intent"] = {"release_id":release_id,
                "previous_release_id":previous,
                "release_approval_reference":expected_release_approval_reference}
            local_state["history"].append({"event":"automatic_rollback_failed",
                "release_id":release_id,"previous_release_id":previous,
                "rollback_failure":{"step":"health_check","error_type":"HealthCheckError",
                                    "failed_units":["clientflow-display-runtime.service"]}})
            raise TransactionError("simulated rollback display health failure")

        def recover(**kwargs):
            assert available
            actions.append("local_recover")
            local_state["activation_intent"] = None
            local_state["history"].append({"event":"automatic_rollback_completed",
                "failed_release_id":snapshot.target_release_id,"restored_release_id":previous})
            return {"status":"rolled_back","restored_release_id":previous}

        controller.activate_func = fail_activation
        controller.recovery_func = recover
        first = controller.run_once()
        assert first["status"] == "waiting_for_recovery_session"
        assert transport.deployment["state"] == "rolling_back"
        marker = dict(controller.controller_state._state["session_recovery_wait"])
        assert marker["attempted"] is False
        # Reload from disk on every run, not a fresh timer or new authorization.
        assert controller.run_once()["status"] == "waiting_for_recovery_session"
        assert controller.controller_state._state["session_recovery_wait"] == marker
        assert actions.count("local_activate") == 1
        assert actions.count("rollback_started") == 1
        assert "local_recover" not in actions
        available = True
        if expire:
            clock = "2026-11-29T11:10:01Z"
            assert controller.run_once()["status"] == "recovery_failed"
            assert "local_recover" not in actions
            assert local_state["activation_intent"] is not None
            assert controller.run_once()["status"] == "recovery_failed"
        else:
            assert controller.run_once()["status"] == "rolled_back"
            assert actions.count("local_recover") == 1
            assert "recovery_failed" not in actions
            assert local_state["activation_intent"] is None
        assert "succeeded" not in actions


@pytest.mark.parametrize("valid", [False, True])
def test_waiting_staged_cancellation_requires_exact_authenticated_terminal_proof(valid):
    from clientflow_release import install_coordinator
    with tempfile.TemporaryDirectory() as raw_tmp:
        controller, transport, snapshot, actions, local_state = _controller_fixture(Path(raw_tmp))
        controller._kiosk_session_ready = lambda: False
        assert controller.run_once()["status"] == "waiting_for_kiosk_session"
        root = controller._installation_lock_root()
        assert install_coordinator.snapshot(root=root)["operation_id"] == snapshot.deployment_id
        transport.deployment.update(state="cancelled",completed_at="2026-11-29T11:05:00Z")
        # No terminal endpoint is not proof of cancellation.
        assert controller.run_once()["status"] == "staged_backend_inactive"
        assert controller.controller_state.phase == "staged"
        assert install_coordinator.snapshot(root=root) is not None
        transport.get_pre_activation_terminal = lambda token, ident: (
            dict(transport.deployment) if valid else {**transport.deployment, "state":"recovery_failed"})
        if valid:
            assert controller.run_once()["status"] == "idle"
            assert controller.controller_state.phase == "idle"
            assert install_coordinator.snapshot(root=root) is None
            assert local_state["staged_release_id"] is None
            assert local_state["highest_release_sequence"] == snapshot.target_release_sequence
            assert snapshot.target_release_id in local_state["installed"]
        else:
            with pytest.raises(UpdateControllerError,match="terminal proof mismatch"):
                controller.run_once()
            assert install_coordinator.snapshot(root=root) is not None
        assert "local_activate" not in actions
        assert local_state.get("activation_intent") is None


@pytest.mark.parametrize("bad_proof", [False, True])
def test_lost_terminal_rollback_response_closes_only_exact_proven_staging(bad_proof):
    from clientflow_release import install_coordinator
    with tempfile.TemporaryDirectory() as raw_tmp:
        controller, transport, snapshot, actions, local = _controller_fixture(Path(raw_tmp))
        def rollback_activate(release_id, **_kwargs):
            local["history"].append({"event": "automatic_rollback_completed",
                "failed_release_id": release_id, "restored_release_id": local["active_release_id"]})
            raise TransactionError("rolled back")
        controller.activate_func = rollback_activate
        report = transport.report_event
        def lose_response(token, event):
            response = report(token, event)
            if event["event_type"] == "rolled_back":
                raise UpdaterTransportError("terminal response lost")
            return response
        transport.report_event = lose_response
        with pytest.raises(UpdaterTransportError, match="terminal response lost"):
            controller.run_once()
        root = controller._installation_lock_root()
        assert local["staged_release_id"] == snapshot.target_release_id
        assert install_coordinator.snapshot(root=root)["operation_id"] == snapshot.deployment_id
        before = dict(local)
        if bad_proof:
            original = transport.get_rollback_terminal
            transport.get_rollback_terminal = lambda token, ident: {
                **original(token, ident), "restored_release_id": "wrong"}
            with pytest.raises(UpdateControllerError, match="Terminal rollback proof mismatch"):
                controller.run_once()
            assert local == before
            assert install_coordinator.snapshot(root=root) is not None
        else:
            assert controller.run_once()["status"] == "idle"
            assert local == dict(before, staged_release_id=None)
            assert install_coordinator.snapshot(root=root) is None
            assert controller.controller_state.phase == "idle"


def test_failed_staging_commit_never_releases_coordinator():
    from clientflow_release import install_coordinator
    with tempfile.TemporaryDirectory() as raw_tmp:
        controller, transport, snapshot, _actions, local = _controller_fixture(Path(raw_tmp))
        controller._kiosk_session_ready = lambda: False
        assert controller.run_once()["status"] == "waiting_for_kiosk_session"
        transport.deployment.update(state="cancelled", completed_at="2026-11-29T11:05:00Z")
        transport.get_pre_activation_terminal = lambda _token, _ident: dict(transport.deployment)
        persist = controller.save_state_func
        def fail(_layout, _state):
            raise OSError("injected staging commit failure")
        controller.save_state_func = fail
        root = controller._installation_lock_root()
        with pytest.raises(OSError, match="injected staging commit failure"):
            controller.run_once()
        assert local["staged_release_id"] == snapshot.target_release_id
        assert install_coordinator.snapshot(root=root) is not None
        controller.save_state_func = persist
        assert controller.run_once()["status"] == "idle"
        assert local["staged_release_id"] is None
        assert install_coordinator.snapshot(root=root) is None
