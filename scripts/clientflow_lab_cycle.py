"""One disposable, non-host lifecycle with two signed selected rollbacks.

Use the original release builder in a throwaway checkout whose only change is
a disposable public test key. Never sign for, edit or reuse the real PR build.
The client transaction, verifier, publication and closure code are unmodified.
Only the control plane, systemd boundary and kiosk UID are test fixtures.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch
import uuid

from clientflow_release import managed_rollback_preparation as prep
from clientflow_release import managed_rollback_execution as execution
from clientflow_release import transaction as tx
from clientflow_release.crypto import sha256_file
from clientflow_release.filesystem import atomic_write_json, atomic_write_bytes
from clientflow_release.local_retention import _bounded_source_tree, _digest, _inventory
from clientflow_release_format import forward_reinstall_permit as forward
from clientflow_release_format import rollback_permit as rollback
from scripts import clientflow_lab_install as install
from scripts.clientflow_isolated_client import runtime_health
from service1.clientflow_managed_release_registry import require

ROOT = Path(__file__).resolve().parents[1]
REASON = "Disposable signed lifecycle"
TRUST = "client/release/rollback-trust.json"
LOCAL = "clientflow-1.4.20-seq-1270"
SERVER = "clientflow-1.4.23-seq-1273"
TOP = "clientflow-1.4.24-seq-1274"


class Signer:
    def __init__(self, work):
        self.work = work
        self.key = work / "disposable.pem"
        subprocess.run(
            ["openssl", "genpkey", "-algorithm", "ED25519", "-out", self.key], check=True, timeout=10
        )
        self.key.chmod(0o600)
        der = subprocess.check_output(
            ["openssl", "pkey", "-in", self.key, "-pubout", "-outform", "DER"], timeout=10
        )
        require(der[:-32] == rollback.ED25519_SPKI_PREFIX, "Wrong disposable public key")
        self.kid = hashlib.sha256(der).hexdigest()[:32]
        self.trust = dict(
            schema_version=1,
            enabled=True,
            keys=[
                dict(
                    key_id=self.kid,
                    public_key_b64=rollback.b64_encode(der[-32:]),
                    min_policy_revision=1,
                    minimum_safe_release_sequence=1239,
                )
            ],
        )

    def sign(self, user, src, dst, **fields):
        now = int(time.time())
        payload = dict(
            schema_version=1,
            algorithm="Ed25519",
            issuer_key_id=self.kid,
            client_id=user.client_id,
            update_credential_id=user.credential_id,
            from_release_id=src["target_release_id"],
            from_sequence=src["target_release_sequence"],
            to_release_id=dst["target_release_id"],
            to_sequence=dst["target_release_sequence"],
            bundle_sha256=dst["bundle_sha256"],
            release_approval_reference=dst["release_approval_reference"],
            policy_revision=1,
            minimum_safe_release_sequence=1239,
            issued_at=now,
            not_before=now,
            expires_at=now + 300,
            **fields,
        )
        (rollback if payload["purpose"] == rollback.PURPOSE else forward).validate_payload(payload)
        with tempfile.NamedTemporaryFile(dir=self.work) as message:
            message.write(rollback.canonical_bytes(payload))
            message.flush()
            signature = subprocess.check_output(
                ["openssl", "pkeyutl", "-sign", "-rawin", "-inkey", self.key, "-in", message.name],
                timeout=10,
            )
        return rollback.canonical_bytes(dict(payload=payload, signature_b64=rollback.b64_encode(signature)))


def checkout(work, signer, commit):
    repo = work / "source"
    require(
        commit == subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
        "Review checkout changed",
    )
    subprocess.run(
        ["git", "clone", "--quiet", "--local", "--no-hardlinks", "--no-checkout", ROOT, repo],
        check=True,
        timeout=90,
    )

    def git(*args):
        return subprocess.check_output(
            ["git", "-c", "core.hooksPath=/dev/null", *args], cwd=repo, text=True, timeout=60
        ).strip()

    git("checkout", "--quiet", "--detach", commit)
    git("remote", "remove", "origin")
    require(
        not git("status", "--porcelain") and (repo / TRUST).read_bytes() == (ROOT / TRUST).read_bytes(),
        "Dirty disposable source",
    )
    (repo / TRUST).write_bytes(rollback.canonical_bytes(signer.trust))
    git("add", TRUST)
    git(
        "-c",
        "user.name=ClientFlow Lab",
        "-c",
        "user.email=lab@disposable.invalid",
        "commit",
        "--quiet",
        "--no-gpg-sign",
        "-m",
        "Disposable test trust only",
    )
    require(
        git("diff", "--name-only", commit, "HEAD") == TRUST and not git("remote"),
        "Unexpected signing fixture delta",
    )
    return repo, git("rev-parse", "HEAD")


class OfflineControl:
    def __init__(self, layout, signer, config, src, ref, artifact):
        self.layout = layout
        self.signer = signer
        self.config = config
        self.artifact = artifact
        self.downloads = 0
        self.grants = 0
        self.result = None
        self.envelope = None
        self.closure = None
        self.op = str(uuid.uuid4())
        target = ref["snapshot"]
        inventory = _inventory(tx.load_state(layout), layout, owner=os.geteuid())
        require(
            target["target_release_id"] == (SERVER if artifact else LOCAL)
            and ref["downloaded_bytes_verified"] is True
            and src["target_release_id"] == TOP,
            "Unexpected recovery pair",
        )
        self.doc = dict(
            schema_version=2,
            operation_id=self.op,
            client_id=config.client_id,
            credential_id=config.credential_id,
            rollback_authorized=False,
            installation_source="server" if artifact else "local",
            coordination_id=tx._manual_rollback_coordination_id(
                permit_id=self.op,
                active=TOP,
                target=target["target_release_id"],
                approval=target["release_approval_reference"],
                reason=REASON,
            ),
            source=src,
            target=target,
            highest_release_sequence=1274,
            inventory_sha256=_digest(inventory),
            target_manifest_sha256=ref["manifest_sha256"],
            target_source_tree_sha256=ref["source_tree_sha256"],
        )
        self.status = dict(
            request=self.doc, request_sha256=_digest(self.doc), rollback_authorized=False, state="requested"
        )

    def issue_access_token(self):
        return "loopback-only"

    def download_rollback_artifact(self, operation, output):
        require(
            self.artifact is not None
            and not self.downloads
            and operation["request"] == self.doc
            and operation["request_sha256"] == _digest(self.doc),
            "Repeated or unbound download",
        )
        self.downloads += 1
        with self.artifact.open("rb") as f:
            shutil.copyfileobj(f, output)
        return sha256_file(self.artifact)

    def _json_request(self, *, method, path, access_token, payload):
        require(method == "POST" and access_token == self.issue_access_token(), "Unknown control request")
        if path == prep.PATH + "/status":
            require(payload["operation_id"] in (None, self.op), "Unknown operation")
            return dict(operation=self.status, rollback_authorized=False)
        require(
            payload["operation_id"] == self.op and payload["request_sha256"] == _digest(self.doc),
            "Changed request",
        )
        if path == prep.PATH + "/observe":
            require(
                self.status["state"] == "requested"
                and payload["coordination_id"] == self.doc["coordination_id"],
                "Unexpected observation",
            )
            proof = {k: payload[k] for k in ("coordination_id", "inventory", "state_sha256")}
            self.status.update(
                state="prepared",
                proof_sha256=_digest(dict(proof, local_claim_reported=True, rollback_authorized=False)),
                execution=dict(state="approved", delivery_enabled=True, approval_sha256=_digest(payload)),
            )
            return self.status
        if path == execution.PATH + "/grant":
            pair = {r["release_id"]: r for r in payload["verified_pair"]}
            target = self.doc["target"]["target_release_id"]
            require(
                len(payload["verified_pair"]) == 2
                and set(pair) == {TOP, target}
                and pair[target]["manifest_sha256"] == self.doc["target_manifest_sha256"]
                and pair[target]["source_tree_sha256"] == self.doc["target_source_tree_sha256"]
                and payload["stable_dispatcher_verified"] is True
                and payload["proof_sha256"] == self.status["proof_sha256"]
                and payload["approval_sha256"] == self.status["execution"]["approval_sha256"],
                "Unverified pair",
            )
            self.grants += 1
            if self.envelope is None:
                self.envelope = self.signer.sign(
                    self.config,
                    self.doc["source"],
                    self.doc["target"],
                    purpose=rollback.PURPOSE,
                    permit_id=self.op,
                    reason_sha256=rollback.reason_hash(REASON),
                )
            binding = {
                k: payload[k] for k in ("operation_id", "request_sha256", "proof_sha256", "approval_sha256")
            }
            return dict(
                binding,
                mode="managed_rollback_execution_grant",
                rollback_authorized=True,
                evidence_sha256=_digest(
                    dict(pair=payload["verified_pair"], stable_dispatcher_verified=True)
                ),
                envelope_sha256=hashlib.sha256(self.envelope).hexdigest(),
                signed_envelope=self.envelope.decode("ascii"),
                reason=REASON,
            )
        if path == execution.PATH + "/reconcile":
            require(
                payload["receipt"]["outcome"] == "succeeded"
                and payload["previous_release_id"] == TOP
                and payload["active_release_id"] == self.doc["target"]["target_release_id"]
                and payload["highest_release_sequence"] == 1274
                and self.result is None,
                "Unexpected rollback outcome",
            )
            self.result = payload
            return dict(state="result_recorded", result_sha256=_digest(payload), closure_authorized=False)
        require(self.result and payload["result_sha256"] == _digest(self.result), "Missing result")
        if path == execution.PATH + "/cleanup":
            grant = dict(payload, local_cleanup_authorized=True)
            self.cleanup = _digest(grant)
            return dict(grant=grant, grant_sha256=self.cleanup)
        require(
            path == execution.PATH + "/close"
            and payload["grant_sha256"] == self.cleanup
            and tx.install_coordinator.snapshot(root=prep._root(self.layout)) is None,
            "Unreleased rollback",
        )
        self.closure = dict(
            payload,
            installation=dict(
                snapshot=self.doc["target"], highest_release_sequence=1274, previous_release_id=TOP
            ),
            closure_authorized=True,
        )
        return dict(closure=self.closure, closure_sha256=_digest(self.closure))


def stage(layout, snapshot, bundle, *, reinstall=None):
    rid = snapshot["target_release_id"]
    deployment = str(uuid.uuid4())
    binding = dict(owner="update_clientflow", operation_id=deployment, root=prep._root(layout))
    tx.install_coordinator.claim(**binding)
    staged = tx.stage_bundle(
        bundle, layout=layout, release_id=rid, expected_bundle_sha256=snapshot["bundle_sha256"]
    )
    require(staged["status"] == ("already_staged" if reinstall else "staged"), "Unexpected staging")
    args = dict(
        layout=layout,
        expected_update_deployment_id=deployment,
        expected_release_approval_reference=snapshot["release_approval_reference"],
    )
    if reinstall:
        before = tx.load_state(layout)
        record = before["installed"][rid]
        token = layout.state_root / "test-reinstall.json"
        value = reinstall.signer.sign(
            reinstall.config,
            reinstall.doc["target"],
            snapshot,
            purpose=forward.PURPOSE,
            deployment_id=deployment,
            rollback_operation_id=reinstall.op,
            rollback_closure_sha256=_digest(reinstall.closure),
            highest_release_sequence=1274,
            manifest_sha256=record["manifest_sha256"],
            source_tree_sha256=_bounded_source_tree(layout.releases / rid),
        )
        atomic_write_bytes(token, reinstall.envelope, mode=0o600)
        for permit in (None, token):
            try:
                tx.activate_release(rid, **args, forward_reinstall_permit_file=permit)
            except tx.TransactionError as exc:
                require(
                    isinstance(exc.__cause__, rollback.RollbackPermitError)
                    and tx.load_state(layout) == before
                    and tx._read_active_release_id(layout) == before["active_release_id"],
                    "Unexpected reinstall denial",
                )
            else:
                raise RuntimeError("Missing or wrong-purpose permit accepted")
        atomic_write_bytes(token, value, mode=0o600)
        with patch.object(tx, "_disable_target", side_effect=InterruptedError("after consumption")):
            try:
                tx.activate_release(rid, **args, forward_reinstall_permit_file=token)
            except InterruptedError:
                durable = tx.load_state(layout)
                require(
                    durable["activation_intent"]["release_id"] == TOP
                    and durable["forward_reinstall_activation"]["deployment_id"] == deployment,
                    "Reinstall was not consumed atomically",
                )
            else:
                raise RuntimeError("Missing reinstall interruption")
        token.unlink()
    require(tx.activate_release(rid, **args)["status"] == "active", "Activation failed")
    tx.install_coordinator.release(**binding)
    state = tx.load_state(layout)
    require(
        tx._read_active_release_id(layout) == state["active_release_id"] == rid
        and state["activation_intent"] is state["staged_release_id"] is None
        and state["highest_release_sequence"] == snapshot["target_release_sequence"],
        "Invalid activation state",
    )
    tx.promote_durable_rollback_host(layout=layout)
    if reinstall:
        token = layout.state_root / "used-rollback.json"
        atomic_write_bytes(token, reinstall.envelope, mode=0o600)
        before = tx.load_state(layout)
        try:
            tx.rollback_release(
                layout=layout,
                release_id=reinstall.doc["target"]["target_release_id"],
                expected_release_approval_reference=reinstall.doc["target"]["release_approval_reference"],
                reason=REASON,
                permit_file=token,
            )
        except tx.TransactionError as exc:
            require(
                "allerede brugt" in str(exc)
                and before == tx.load_state(layout)
                and tx._read_active_release_id(layout) == TOP,
                "Wrong replay denial",
            )
        else:
            raise RuntimeError("Replayed rollback permit")
        token.unlink()


class Crash(Exception):
    pass


def cycle(layout, control, top):
    server = control.artifact is not None
    expected = (["server_old_parked"] if server else ["journal_durable"]) + [
        "grant_durable",
        "activation_returned",
        "cleanup_state_durable",
        "reinstall_closure_receipt_durable",
    ]
    pending = list(expected)

    def checkpoint(stage):
        if pending and stage == pending[0]:
            pending.pop(0)
            raise Crash(stage)

    for step in expected:
        try:
            prep.run_once(control, control.config, layout=layout, start=True, checkpoint=checkpoint)
        except Crash as exc:
            require(str(exc) == step, "Skipped interruption")
        else:
            raise RuntimeError("Checkpoint missed: " + step)
    result = prep.run_once(control, control.config, layout=layout)
    state = tx.load_state(layout)
    target = control.doc["target"]["target_release_id"]
    require(
        result["status"] == "rollback_closed"
        and control.closure
        and not pending
        and control.downloads == int(server)
        and control.grants == 2
        and tx._read_active_release_id(layout) == state["active_release_id"] == target
        and state["highest_release_sequence"] == 1274
        and state["previous_release_id"] == TOP
        and state["used_rollback_permits"][control.op] == target
        and not state["rollback_reports"]
        and not prep.has_pending(layout)
        and not execution.has_pending(layout)
        and tx.install_coordinator.snapshot(root=prep._root(layout)) is None,
        "Unclosed rollback",
    )
    stage(layout, control.doc["source"], top, reinstall=control)
    return dict(
        target=target,
        transport=control.doc["installation_source"],
        downloads=control.downloads,
        interruptions=expected + ["reinstall_intent"],
        closure_sha256=_digest(control.closure),
        replay_denied=True,
        wrong_purpose_denied=True,
        forward_reinstalled=True,
    )


def exercise(work, signer, media, refs, top, snapshot):
    require(
        work.is_absolute()
        and work.resolve() == work
        and work.stat().st_uid == os.geteuid()
        and os.geteuid() != 0
        and not work.stat().st_mode & 0o077
        and snapshot["target_release_id"] == TOP
        and snapshot["release_approval_reference"] == "CI-TEST-ONLY/SIGNED/" + TOP,
        "Unsafe test boundary",
    )
    layout = tx.Layout(work / "clean")
    layout.root.mkdir(mode=0o700)
    local = refs[LOCAL]["snapshot"]
    print("CYCLE_PHASE=install", flush=True)
    install.install(layout, local, media / (LOCAL + ".tar"), work, runtime_health)
    first = install.verify_installed(layout, local, runtime_health)
    identity = layout.path("/etc/clientflow/identity.json")
    update = layout.path("/etc/clientflow/update/credential.json")
    ids = identity.read_bytes(), update.read_bytes()
    credential = tx.load_secure_json(update, forbidden_mode_bits=0o077)
    config = SimpleNamespace(client_id=credential["client_id"], credential_id=credential["credential_id"])
    require(config.client_id == install.CID, "Wrong enrollment")
    atomic_write_json(
        layout.path("/var/lib/clientflow/update-controller/state.json"),
        dict(
            schema_version=1, phase="idle", deployment=None, previous_release_id=None, reboot_boundary=None
        ),
        mode=0o600,
    )
    apply = tx._apply_definitions
    health = tx._health_check
    observed = []

    def definitions(value, release):
        require(value == layout, "Host access denied")
        return apply(value, release, kiosk_uid=424243)

    def probe(value, rid, *, timeout):
        require(value == layout, "Wrong health layout")
        health(value, rid, timeout=timeout)
        manifest = tx.load_secure_json(
            layout.releases / rid / "release-manifest.json", forbidden_mode_bits=0o022
        )
        tx._verify_live_runtime_seal(layout, rid, manifest)
        require(runtime_health(layout, rid, manifest["version"], False), "Failed active process")
        observed.append(rid)

    results = []
    with (
        patch.object(tx, "_run", side_effect=RuntimeError("Host operation denied")),
        patch.object(tx, "_apply_definitions", definitions),
        patch.object(tx, "_health_check", probe),
    ):
        print("CYCLE_PHASE=upgrade", flush=True)
        stage(layout, refs[SERVER]["snapshot"], media / (SERVER + ".tar"))
        stage(layout, snapshot, top)
        for target in (SERVER, LOCAL):
            print("CYCLE_PHASE=" + target, flush=True)
            control = OfflineControl(
                layout,
                signer,
                config,
                snapshot,
                refs[target],
                media / (SERVER + ".tar") if target == SERVER else None,
            )
            results.append(cycle(layout, control, top))
    state = tx.load_state(layout)
    require(
        observed == [SERVER, TOP, SERVER, TOP, LOCAL, TOP]
        and set(state["installed"]) == {LOCAL, SERVER, TOP}
        and set(p.name for p in layout.releases.iterdir()) == set(state["installed"])
        and len(state["used_rollback_permits"]) == 2
        and ids == (identity.read_bytes(), update.read_bytes())
        and tx.install_coordinator.snapshot(root=prep._root(layout)) is None,
        "Release count, identity, ownership or activation sequence changed",
    )
    return dict(
        results=results,
        first_install_sha256=first,
        active=TOP,
        highest_release_sequence=1274,
        installed=sorted(state["installed"]),
        health_order=observed,
        fixture_bundle_sha256=snapshot["bundle_sha256"],
        fixture_commit=snapshot["source_commit"],
        test_trust=True,
        systemd_simulated=True,
        counts_as_live=False,
        rollback_authorized=False,
        production_approved=False,
    )


def run(media, refs, commit, canonical, build, plan):
    require(
        os.geteuid() != 0
        and os.environ.get("GITHUB_EVENT_NAME") == "pull_request"
        and commit == os.environ.get("GITHUB_SHA")
        and not any(
            os.environ.get(k)
            for k in (
                "GH_TOKEN",
                "GITHUB_TOKEN",
                "CLIENTFLOW_ARCHIVE_READ_TOKEN",
                "CLIENTFLOW_ROLLBACK_SIGNING_KEY_PEM_B64",
            )
        ),
        "Unsafe signing exercise",
    )
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="") as directory:
        work = Path(directory)
        signer = Signer(work)
        repo, fixture = checkout(work, signer, commit)
        package = work / "pkg"
        package.mkdir()
        _, _, top, _, snapshot = build(
            package, media / (SERVER + ".tar"), plan, fixture, "1.4.24", 1274, fixture_repo=repo
        )
        require(
            fixture != commit
            and snapshot["bundle_sha256"] != canonical["bundle_sha256"]
            and snapshot["release_candidate_sha256"] != canonical["release_candidate_sha256"],
            "Mixed signed fixture and review envelope",
        )
        evidence = exercise(work, signer, media, refs, top, snapshot)
    require(not os.path.lexists(directory), "Signing exercise left behind")
    print("PR_SIGNED_CYCLE=" + json.dumps(dict(evidence, review_commit=commit), sort_keys=True), flush=True)
