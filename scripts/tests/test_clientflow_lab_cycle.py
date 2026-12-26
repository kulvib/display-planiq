"""Small signed transaction fixtures. KVM runner lanes exercise the full package bytes."""

from types import SimpleNamespace
import uuid

import pytest

from scripts import clientflow_lab_candidate as preview
from scripts import clientflow_lab_cycle as lab
from clientflow_release import transaction as tx
from clientflow_release import rollback_verifier
from clientflow_release.server_rollback_publication import _snapshot


def test_disposable_authority_is_distinct(tmp_path):
    signer = lab.Signer(tmp_path)
    assert signer.kid not in (lab.ROOT / lab.TRUST).read_text()
    user = SimpleNamespace(client_id=424242, credential_id=str(uuid.uuid4()))
    plan = preview.lab.matrix()
    src, dst = plan.target, plan.sources[lab.LOCAL]
    envelope = signer.sign(
        user,
        src,
        dst,
        purpose=lab.rollback.PURPOSE,
        permit_id=str(uuid.uuid4()),
        reason_sha256=lab.rollback.reason_hash(lab.REASON),
    )
    payload, signature = lab.rollback.verify_envelope_structure(envelope)
    key = lab.rollback.b64_decode(signer.trust["keys"][0]["public_key_b64"], 32)
    rollback_verifier._verify_signature(payload, signature, key)
    with pytest.raises(lab.rollback.RollbackPermitError):
        rollback_verifier._verify_signature(dict(payload, client_id=3), signature, key)
    with pytest.raises(lab.rollback.RollbackPermitError):
        lab.forward.parse_envelope(envelope)


def test_local_selection_across_restarts(tmp_path, monkeypatch):
    layout = tx.Layout(tmp_path / "client")
    signer = lab.Signer(tmp_path)
    config = SimpleNamespace(client_id=424242, credential_id=str(uuid.uuid4()))
    tx.atomic_write_json(layout.path("/etc/clientflow/update/credential.json"), vars(config))
    tx.atomic_write_json(
        layout.path("/var/lib/clientflow/update-controller/state.json"),
        dict(schema_version=1, phase="idle"),
    )
    with tx.TransactionLock(layout):
        state = tx.load_state(layout)
    snaps = {}
    for rid in (lab.TOP, lab.SERVER, lab.LOCAL):
        root = layout.releases / rid
        version, sequence = rid.removeprefix("clientflow-").split("-seq-")
        manifest = dict(
            release_id=rid,
            version=version,
            release_sequence=int(sequence),
            release_approval=dict(reference="CI-TEST-ONLY/" + rid, candidate_sha256="b" * 64),
            source=dict(commit="c" * 40),
            activation=dict(health_timeout_seconds=120),
        )
        tx.atomic_write_json(root / "release-manifest.json", manifest)
        tx.atomic_write_json(root / "release/rollback-trust.json", signer.trust)
        tx.atomic_write_bytes(root / "runtime/fixture", b"fixture", mode=0o444)
        (root / "runtime").chmod(0o555)
        record = dict(
            version=version,
            release_sequence=int(sequence),
            manifest_sha256=tx._manifest_digest(manifest),
            prepared_runtime_sha256=tx._prepared_runtime_digest(root),
            **tx._manifest_provenance(manifest, bundle_size=123, bundle_sha256="f" * 64),
        )
        state["installed"][rid] = record
        snaps[rid] = _snapshot(rid, record)
    state.update(active_release_id=lab.TOP, previous_release_id=lab.SERVER, highest_release_sequence=1274)
    tx.save_state(layout, state)
    tx._switch_active(layout, lab.TOP)
    ref = dict(
        snapshot=snaps[lab.LOCAL],
        downloaded_bytes_verified=True,
        manifest_sha256=state["installed"][lab.LOCAL]["manifest_sha256"],
        source_tree_sha256=lab._bounded_source_tree(layout.releases / lab.LOCAL),
    )

    def restage(_, **kwargs):
        current = tx.load_state(layout)
        current["staged_release_id"] = kwargs["release_id"]
        tx.save_state(layout, current)
        return dict(status="already_staged")

    monkeypatch.setattr(tx, "stage_bundle", restage)
    monkeypatch.setattr(lab.execution, "_dispatcher_verified", lambda *a: True)
    for name in (
        "_apply_definitions",
        "_health_check",
        "_validate_prepared_release_tree",
        "promote_durable_rollback_host",
    ):
        monkeypatch.setattr(tx, name, lambda *a, **kw: None)
    control = lab.OfflineControl(layout, signer, config, snaps[lab.TOP], ref, None)
    result = lab.cycle(layout, control, None)
    assert result["downloads"] == 0 and result["forward_reinstalled"]
    assert tx.load_state(layout)["active_release_id"] == lab.TOP


def test_collect_rejects_mixed_authorities_and_missing_recovery():
    from scripts.review_clientflow_lab import validate_cycle, review

    target = dict(source_commit="c" * 40, test_bundle_sha256="b" * 64)

    def row(kind, rid, first, sha):
        return dict(
            transport=kind,
            target=rid,
            downloads=int(kind == "server"),
            closure_sha256=sha * 64,
            replay_denied=True,
            wrong_purpose_denied=True,
            forward_reinstalled=True,
            interruptions=[
                first,
                "grant_durable",
                "activation_returned",
                "cleanup_state_durable",
                "reinstall_closure_receipt_durable",
                "reinstall_intent",
            ],
        )

    server = row("server", lab.SERVER, "server_old_parked", "d")
    local = row("local", lab.LOCAL, "journal_durable", "e")
    proof = dict(
        fixture_commit="f" * 40,
        fixture_bundle_sha256="0" * 64,
        review_commit="c" * 40,
        first_install_sha256="1" * 64,
        installed=sorted([lab.TOP, lab.SERVER, lab.LOCAL]),
        highest_release_sequence=1274,
        active=lab.TOP,
        health_order=[lab.SERVER, lab.TOP, lab.SERVER, lab.TOP, lab.LOCAL, lab.TOP],
        test_trust=True,
        systemd_simulated=True,
        counts_as_live=False,
        rollback_authorized=False,
        production_approved=False,
        results=[server, local],
    )
    validate_cycle(proof, target)
    for change in (
        dict(fixture_commit=target["source_commit"]),
        dict(counts_as_live=True),
        dict(highest_release_sequence=1273),
        dict(results=[server, dict(local, downloads=1)]),
        dict(results=[dict(server, interruptions=[]), local]),
        dict(results=[server, dict(local, closure_sha256=server["closure_sha256"])]),
    ):
        with pytest.raises(ValueError):
            validate_cycle(dict(proof, **change), target)
    with pytest.raises(ValueError):
        review(dict(PR_SIGNED_CYCLE=[proof]), target["source_commit"])
