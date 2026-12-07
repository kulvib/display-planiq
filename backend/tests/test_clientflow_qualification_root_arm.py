"""Actual local durable receipt path with isolated filesystem and transport."""
import json
from pathlib import Path
import shutil
from types import SimpleNamespace
from uuid import uuid4

import pytest

from clientflow_release import qualification_arm as arm, install_coordinator
from clientflow_release.transaction import Layout, _initial_state, TransactionError
from tests.test_clientflow_qualification_health_guard import guard

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def local(tmp_path, monkeypatch):
    layout = Layout(tmp_path)
    source = "clientflow-1.4.9-seq-1259"
    target = "clientflow-1.4.10-seq-1260"
    offer = {"schema_version": 1, "mode": "fail_before_stable_promotion",
        "deployment_id": str(uuid4()), "client_id": 27, "source_release_id": source,
        "source_bundle_sha256": "a" * 64, "target_release_id": target,
        "target_bundle_sha256": "b" * 64}
    root = layout.releases / source
    root.mkdir(parents=True)
    layout.active.symlink_to("releases/" + source)
    guard_path = root / "client-runtime/libexec/qualification-health-guard.py"
    guard_path.parent.mkdir(parents=True)
    shutil.copyfile(ROOT / "client/libexec/qualification-health-guard.py", guard_path)
    (root / "release-manifest.json").write_text(json.dumps({"release_id": source}))
    (root / "release-manifest.json").chmod(0o444)
    layout.state_root.mkdir(parents=True, mode=0o700)
    state = _initial_state()
    state.update(active_release_id=source, highest_release_sequence=1259,
                 installed={source: {"bundle_sha256": "a" * 64}})
    def save():
        layout.state_file.write_text(json.dumps(state))
        layout.state_file.chmod(0o600)
    save()
    # The complete immutable tree verifier has independent integration tests.
    # This fixture only substitutes that verifier, not the guard or receipt.
    checked = []
    monkeypatch.setattr(arm, "_validate_prepared_release_tree", lambda path, manifest: checked.append(path))
    posts = []
    def post(token, did, digest):
        receipt = tmp_path / "var/lib/clientflow/qualification" / (did + ".json")
        assert json.loads(receipt.read_text()) == offer
        assert digest == guard.receipt_digest(offer)
        posts.append((token, did, digest))
        return {"deployment_id": did, "armed": True}
    coordinator = tmp_path / "var/lib/clientflow/install-coordinator"
    transport = SimpleNamespace(pending_qualification_arm=lambda token: offer, arm_qualification=post)
    controller = SimpleNamespace(layout=layout, config=SimpleNamespace(client_id=27),
        transport=transport, _installation_lock_root=lambda: coordinator)
    return controller, offer, state, save, posts, checked, coordinator


def test_arm_persists_exact_guard_receipt_before_ack_and_is_idempotent(local):
    controller, offer, _, _, posts, checked, _ = local
    expected = {"status": "qualification_armed", "deployment_id": offer["deployment_id"],
                "release_id": offer["target_release_id"]}
    assert arm.maybe_arm(controller, "token") == expected
    assert arm.maybe_arm(controller, "token") == expected
    assert len(posts) == len(checked) == 2


@pytest.mark.parametrize("case", ["wrong_client", "wrong_source_hash", "wrong_source",
                                 "wrong_highwater", "staged", "activation", "retention", "busy"])
def test_arm_never_posts_or_persists_on_wrong_or_busy_source(local, case):
    controller, offer, state, save, posts, _, coordinator = local
    if case == "wrong_client":
        offer["client_id"] = 28
    elif case == "wrong_source_hash":
        offer["source_bundle_sha256"] = "c" * 64
    elif case == "wrong_source":
        offer["source_release_id"] = "clientflow-1.4.8-seq-1258"
    elif case == "wrong_highwater":
        state["highest_release_sequence"] = 1260
    elif case == "staged":
        state["staged_release_id"] = offer["target_release_id"]
    elif case == "activation":
        state["activation_intent"] = {}
    elif case == "retention":
        state["retention_intent"] = {}
    else:
        install_coordinator.claim(owner="update_os", operation_id=str(uuid4()), root=coordinator)
    save()
    if case == "busy":
        assert arm.maybe_arm(controller, "token") is None
    else:
        with pytest.raises(TransactionError):
            arm.maybe_arm(controller, "token")
    assert posts == []
    assert not (controller.layout.root / "var/lib/clientflow/qualification").exists()


def test_no_offer_does_not_touch_local_release_and_lost_ack_retains_receipt(local):
    controller, offer, _, _, posts, checked, _ = local
    discover = controller.transport.pending_qualification_arm
    controller.transport.pending_qualification_arm = lambda _: None
    assert arm.maybe_arm(controller, "token") is None
    assert not checked
    controller.transport.pending_qualification_arm = discover
    def lost(*_):
        raise OSError("connection lost after arm")
    controller.transport.arm_qualification = lost
    with pytest.raises(OSError):
        arm.maybe_arm(controller, "token")
    path = controller.layout.root / "var/lib/clientflow/qualification" / (offer["deployment_id"] + ".json")
    assert json.loads(path.read_text()) == offer
    assert path.stat().st_mode & 0o777 == 0o600
