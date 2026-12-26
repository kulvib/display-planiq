"""Private first-install exercise using the review installer and an approved payload.

The loopback fixture speaks the enrollment wire protocol. It has no production
keys, database, route to an external service or power to approve a client.
"""

import base64
from contextlib import contextmanager, redirect_stdout
from datetime import datetime, timedelta, timezone
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import json
import os
from pathlib import Path
import secrets
import ssl
import subprocess
import threading
import uuid
from unittest.mock import patch

from clientflow_release import cli, enrollment, transaction as tx
from service1 import clientflow_fresh_install_auth as auth
from service1.clientflow_managed_release_registry import require
from service1.clientflow_rotation_planning import fingerprint
from scripts.clientflow_legacy_preparation import match

CID = 424242
ISSUER = "disposable.invalid"
EVENTS = [
    "claim",
    "complete_unavailable",
    "complete",
    "pending",
    "approved",
    "approved",
]


def key_id(pem):
    der = subprocess.check_output(
        ["openssl", "pkey", "-pubin", "-outform", "DER"],
        input=pem.encode("ascii"),
        timeout=10,
    )
    return hashlib.sha256(der).hexdigest()[:32]


class Exchange:
    def __init__(self, snapshot):
        self.events = []
        self.code = secrets.token_hex(16).upper()
        self.token = auth.issue_fresh_install_authorization(
            enrollment_token_id=CID,
            snapshot=snapshot,
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=12),
        )

    def dispatch(self, path, body):
        if path == "/api/enrollment/claim":
            require(
                not self.events and body["enrollment_code"] == self.code,
                "Duplicate or wrong claim",
            )
            grant = auth.verify_fresh_install_authorization(
                body["fresh_install_authorization"], enrollment_token_id=CID
            )
            binding = dict(
                release_id=grant.release_id,
                version=grant.version,
                release_sequence=grant.release_sequence,
                bundle_sha256=grant.bundle_sha256,
                bundle_size=grant.bundle_size,
                release_candidate_sha256=grant.candidate_sha256,
                release_approval_reference=grant.approval_reference,
                source_commit=grant.source_commit,
            )
            seed = base64.urlsafe_b64decode(body["credential_seed_b64"] + "=")
            self.install_id = body["install_id"]
            self.completion = dict(
                install_id=self.install_id,
                fresh_install_binding=binding,
                resume_proof=enrollment.derive_resume_proof(seed, self.install_id),
            )
            require(
                len(seed) == 32 and all(body[k] == v for k, v in self.completion.items()),
                "Unbound claim",
            )
            ids = {domain: str(uuid.uuid4()) for domain in cli.DOMAIN_NAMES}
            self.status = dict(client_id=CID, domain="status", credential_id=ids["status"])
            self.secret = enrollment.derive_domain_secret(seed, **self.status)
            self.events.append("claim")
            return 200, dict(
                client_id=CID,
                name=body["name"],
                status="pending",
                system_encryption_key_id=key_id(body["system_encryption_public_key_pem"]),
                credentials=[dict(domain=k, credential_id=v, token_issuer=ISSUER) for k, v in ids.items()],
                root_terminal_broker=dict(
                    terminal_credential_id=ids["terminal"],
                    key_id="disposable",
                    algorithm="Ed25519",
                    audience="lab",
                    issuer=ISSUER,
                    verification_key_b64=base64.b64encode(secrets.token_bytes(32)).decode(),
                ),
                update_auth=dict(
                    credential_id=str(uuid.uuid4()),
                    algorithm="Ed25519",
                    key_id=key_id(body["update_auth_public_key_pem"]),
                    token_audience="lab",
                    access_token_issuer=ISSUER,
                    access_token_audience="lab",
                ),
            )
        if path == "/api/enrollment/complete":
            require(
                self.events in (EVENTS[:1], EVENTS[:2]) and body == self.completion,
                "Unexpected completion",
            )
            if len(self.events) == 1:
                self.events.append("complete_unavailable")
                return 503, {}
            self.events.append("complete")
            return 200, dict(ok=True, client_id=CID, install_id=self.install_id)
        require(
            path == "/api/client-auth/token"
            and 3 <= len(self.events) < len(EVENTS)
            and body == dict(self.status, client_secret=self.secret),
            "Unexpected approval",
        )
        if len(self.events) == 3:
            self.events.append("pending")
            return 403, {}
        self.events.append("approved")
        return 200, dict(
            self.status,
            token_type="bearer",
            access_token=secrets.token_urlsafe(),
            audience="clientflow-domain:status",
            issuer=ISSUER,
        )


@contextmanager
def authority(work, target):
    cert, key = work / "ca.pem", work / "key.pem"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-subj",
            "/CN=localhost",
            "-addext",
            "subjectAltName=IP:127.0.0.1",
            "-keyout",
            str(key),
            "-out",
            str(cert),
        ],
        timeout=30,
        check=True,
        capture_output=True,
    )
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert, key)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            try:
                n = int(self.headers["Content-Length"])
                require(0 < n <= 32768, "Invalid body size")
                status, result = exchange.dispatch(self.path, json.loads(self.rfile.read(n)))
            except Exception:
                status, result = 400, {}
            raw = json.dumps(result).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    with (
        patch.dict(
            os.environ,
            CLIENTFLOW_FRESH_INSTALL_AUTH_KEY_B64=base64.b64encode(secrets.token_bytes(32)).decode(),
        ),
        HTTPServer(("127.0.0.1", 0), Handler) as server,
    ):
        exchange = Exchange(target)
        server.socket = tls.wrap_socket(server.socket, server_side=True)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield exchange, "https://127.0.0.1:" + str(server.server_port), cert
        finally:
            server.shutdown()
            worker.join(timeout=5)
            key.unlink()


def install(layout, target, bundle, work, probe):
    require(
        layout.root == work / "clean"
        and work.is_absolute()
        and work.resolve(strict=True) == work
        and layout.root.resolve() == layout.root
        and work.stat().st_uid == os.geteuid()
        and not work.stat().st_mode & 0o077,
        "Expected private installation fixture",
    )
    rid = target["target_release_id"]
    coordinator = cli._fresh_coordination_root(layout)
    original = tx._apply_definitions
    health = tx._health_check
    attempts = []

    def definitions(value, root, **kwargs):
        require(value == layout and root == layout.releases / rid, "Unexpected definitions")
        return original(value, root, kiosk_uid=424243, **kwargs)

    def runtime(value, release, *, timeout):
        require(value == layout and release == rid, "Unexpected first activation")
        health(value, release, timeout=timeout)
        ok = probe(layout, rid, target["target_version"], not attempts)
        attempts.append(ok)
        if not ok:
            raise tx.HealthCheckError(["clientflow-status-agent.service"])

    with (
        authority(work, target) as (exchange, url, ca),
        patch.object(tx, "_apply_definitions", definitions),
        patch.object(tx, "_health_check", runtime),
        patch.object(tx, "_run", side_effect=RuntimeError("Host operation denied")),
        redirect_stdout(io.StringIO()),
    ):
        args = cli.build_parser().parse_args(
            [
                "install",
                "--root",
                str(layout.root),
                "--bundle",
                str(bundle),
                "--expected-bundle-sha256",
                target["bundle_sha256"],
                "--backend-url",
                url,
                "--name",
                "Disposable kiosk",
                "--ca-file",
                str(ca),
            ]
        )
        args.fresh_install_authority_stdin = True
        stdin = io.TextIOWrapper(io.BytesIO(f"{exchange.code}\n{exchange.token}\n".encode()))
        try:
            with patch("sys.stdin", stdin):
                cli.install_fresh(args)
        except enrollment.EnrollmentHTTPError as error:
            require(
                error.status_code == 503 and exchange.events == EVENTS[:2],
                "Wrong outage",
            )
        else:
            raise ValueError("Missing completion outage")
        journal = cli._install_state_path(layout)
        owner = dict(schema_version=1, owner="fresh_install", operation_id=exchange.install_id)
        require(
            cli.load_secure_json(journal)["status"] == "credentials_persisted"
            and tx.install_coordinator.snapshot(root=coordinator) == owner
            and not layout.active.is_symlink(),
            "Failed installation not resumable",
        )
        args.fresh_install_authority_stdin = False
        require(
            cli.install_fresh(args)["status"] == "pending_manual_activation",
            "Resume failed",
        )
        pending = cli.load_secure_json(journal)
        require(
            "credential_seed_b64" not in pending
            and pending["install_id"] == exchange.install_id
            and exchange.events == EVENTS[:3],
            "Unexpected pending identity",
        )
        activate = [
            "activate",
            "--root",
            str(layout.root),
            "--release-id",
            rid,
            "--expected-release-approval-reference",
            target["release_approval_reference"],
        ]
        for cause in (enrollment.EnrollmentHTTPError, tx.HealthCheckError):
            before = tx.load_state(layout)
            try:
                cli.main(activate)
            except tx.TransactionError as error:
                require(isinstance(error.__cause__, cause), "Unexpected activation failure")
                if cause is enrollment.EnrollmentHTTPError:
                    require(
                        error.__cause__.status_code == 403 and before == tx.load_state(layout),
                        "Unsafe pending activation",
                    )
            else:
                raise ValueError("Expected activation rejection")
            state = tx.load_state(layout)
            require(
                state["active_release_id"] is None
                and not layout.active.is_symlink()
                and state["activation_intent"] is None
                and state["staged_release_id"] == rid
                and tx.install_coordinator.snapshot(root=coordinator) == owner
                and cli.load_secure_json(journal) == pending,
                "Pending installation changed",
            )
        require(
            state["history"][-1]["event"] == "automatic_rollback_completed"
            and cli.main(activate) == 0
            and attempts == [False, True]
            and exchange.events == EVENTS,
            "Missing first activation retry",
        )


def exercise(base, target, bundle, phase, probe):
    require(
        base == Path("/cf")
        and os.geteuid() == 65534
        and base.stat().st_uid == 65534
        and base.resolve() == base
        and phase in ("prepare", "rebooted"),
        "Expected disposable guest",
    )
    layout = tx.Layout(base / "clean")
    if phase == "prepare":
        layout.root.mkdir(mode=0o700)
        install(layout, target, bundle, base, probe)
    return verify_installed(layout, target, probe)


def verify_installed(layout, target, probe):
    rid = target["target_release_id"]
    state = tx.load_state(layout)
    match(state["installed"][rid], target)
    journal = cli.load_secure_json(cli._install_state_path(layout))
    root = layout.releases / rid
    manifest = tx.load_secure_json(root / "release-manifest.json", forbidden_mode_bits=0o022)
    tx._verify_live_runtime_seal(layout, rid, manifest)
    cli._validate_stable_updater_install(layout, rid)
    services, sockets = tx._expected_active_units(root)
    require(
        services and sockets and "clientflow-status-agent.service" in services,
        "Missing required units",
    )
    units = {name: (layout.unit_root / name).read_text() for name in services + sockets}
    require(
        all(text and "@CLIENTFLOW_" not in text for text in units.values())
        and set(state["installed"]) == {rid}
        and state["previous_release_id"] is None
        and state["active_release_id"]
        == tx._read_active_release_id(layout)
        == journal["activated_release_id"]
        == rid
        and state["highest_release_sequence"] == target["target_release_sequence"]
        and state["staged_release_id"] is state["activation_intent"] is None
        and journal["status"] == "activated"
        and "credential_seed_b64" not in journal
        and tx.install_coordinator.snapshot(root=cli._fresh_coordination_root(layout)) is None
        and cli._all_credentials_present(layout)
        and cli._secure_json(layout.path("/var/lib/clientflow/client-public.json"), secret=False)[
            "client_id"
        ]
        == CID
        and probe(layout, rid, target["target_version"], False),
        "Incomplete first installation",
    )
    identity = cli._secure_json(layout.path("/etc/clientflow/identity.json"))
    require(identity["client_id"] == CID, "Wrong enrollment identity")
    return fingerprint(dict(state=state, units=units, journal=journal, identity=identity))
