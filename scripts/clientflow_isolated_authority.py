"""Disposable, single-source HTTPS peer. No production engine or deployment API."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import secrets
import shutil
import ssl
import subprocess
from threading import Thread
from time import monotonic
from uuid import uuid4

from fastapi import Request
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, create_engine

from clientflow_release.update_auth import generate_update_key
from service1 import clientflow_update_auth as auth
from service1.clientflow_managed_release_registry import require
from service1.clientflow_rotation_planning import fingerprint

SCOPES = frozenset({"deployment:read", "deployment:report", "artifact:authorize"})
EVENTS = ("staged", "activation_started", "health_failed", "automatic_rollback_completed",
          "staged", "activation_started", "succeeded")
PREFIX = "/api/clientflow-update/"


class Exchange:
    def __init__(self, source, target, final, credential):
        self.target = target
        self.final = final
        self.credential = credential
        self.operations = [str(uuid4()), str(uuid4())]
        self.binding = {"source": source["target_release_id"], "source_sha256": source["bundle_sha256"],
                        "target": target["target_release_id"], "target_sha256": target["bundle_sha256"]}
        self.events = []
        self.downloads = 0
        self.ticket = None
        self.deadline = 0
        self.failed = False

    def dispatch(self, db, request, body):
        path = request.url.path
        proof = request.headers["dpop"]
        if request.method == "POST" and path == PREFIX + "token":
            require(body["client_assertion_type"] == "urn:ietf:params:oauth:client-assertion-type:jwt-bearer",
                    "Unexpected assertion type")
            credential, client, jti, expiry = auth.verify_client_assertion(db, assertion=body["client_assertion"])
            require(credential.id == self.credential and auth.normalize_scopes(body["scope"]) == SCOPES,
                    "Unexpected isolation identity or scope")
            auth.consume_replay(db, credential_id=credential.id, kind="client_assertion", jti=jti, expires_at=expiry)
            thumb = auth.verify_dpop_proof(db, request=request, proof=proof, credential=credential, access_token=None)
            token, ttl = auth.issue_update_access_token(credential=credential, client=client,
                scopes=SCOPES, dpop_thumbprint=thumb)
            return dict(access_token=token, token_type="DPoP", scope=body["scope"], expires_in=ttl)
        artifact = "/api/clientflow/release-artifacts/" + self.binding["target"]
        if request.method == "GET":
            require(path == artifact and self.ticket and monotonic() <= self.deadline
                    and request.headers["authorization"] == "DPoP " + self.ticket,
                    "Unexpected artifact request")
            credential = db.get(auth.ClientFlowUpdateCredential, self.credential)
            auth.require_update_client_active(db, credential)
            auth.verify_dpop_proof(db, request=request, proof=proof, credential=credential, access_token=self.ticket)
            self.ticket = None
            self.downloads += 1
            return self.final
        index = len(self.events)
        attempt = int(index >= 4)
        operation = self.operations[attempt]
        base = PREFIX + "deployments/" + operation + "/"
        download = path == base + "artifact-authorization"
        principal = auth.authenticate_update_request(db, request=request,
            required_scope="artifact:authorize" if download else "deployment:report")
        require(principal.credential.id == self.credential, "Credential changed")
        if download:
            require(index in (0, 4) and self.ticket is None and self.downloads == attempt, "Artifact replay")
            self.ticket = secrets.token_urlsafe(32)
            self.deadline = monotonic() + 120
            return dict(access_token=self.ticket, token_type="DPoP", expires_in=120, artifact_url=artifact,
                        release_id=self.binding["target"], bundle_sha256=self.binding["target_sha256"],
                        bundle_size=self.target["bundle_size"])
        require(path == base + "events" and index < len(EVENTS) and self.downloads == attempt + 1
                and body["event_type"] == EVENTS[index] and body["payload"] == self.binding
                and body["event_id"] not in {e["event_id"] for e in self.events}, "Unexpected event")
        self.events.append(dict(body, deployment_id=operation))
        return {"deployment": {"id": operation, "accepted": body["event_id"]}}

    def evidence(self):
        require(not self.failed and self.downloads == 2 and self.ticket is None
                and tuple(e["event_type"] for e in self.events) == EVENTS, "Incomplete isolated proof")
        return {**self.binding, "journal_sha256": fingerprint(self.events), "events": list(EVENTS),
                "credential_sha256": fingerprint(self.credential), "authenticated_downloads": self.downloads}


@contextmanager
def authority(work, source, target, final):
    # A new database, CA, client key and two operation IDs for every edge.
    key = work / "identity" / "update.key"
    public, key_id, _, _ = generate_update_key(key)
    cert, private = work / "tls.crt", work / "tls.key"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-subj", "/CN=localhost", "-addext", "subjectAltName=IP:127.0.0.1",
                    "-keyout", str(private), "-out", str(cert)], check=True, capture_output=True, timeout=30)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, private)
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    try:
        for model in (auth.Client, auth.ClientFlowUpdateCredential, auth.ClientFlowUpdateReplay):
            model.__table__.create(engine)
        with Session(engine) as db, db.begin():
            db.add(auth.Client(id=424242, name="archive", status="approved"))
            db.flush()
            credential = auth.create_update_credential(db, client_id=424242, public_key_pem=public)
            exchange = Exchange(source, target, final, credential.id)

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                try:
                    headers = [(k.lower().encode(), v.encode()) for k, v in self.headers.items()]
                    req = Request(dict(type="http", scheme="https", path=self.path, query_string=b"",
                                       method=self.command, headers=headers))
                    length = int(self.headers.get("Content-Length", 0))
                    require(0 <= length <= 65536, "Oversized request")
                    data = json.loads(self.rfile.read(length)) if length else {}
                    with Session(engine) as db, db.begin():
                        result = exchange.dispatch(db, req, data)
                except Exception:
                    exchange.failed = True
                    self.send_error(403)
                    return
                self.send_response(200)
                if isinstance(result, Path):
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Length", str(result.stat().st_size))
                    self.end_headers()
                    with result.open("rb") as stream:
                        shutil.copyfileobj(stream, self.wfile)
                else:
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps(result).encode())

            do_GET = do_POST

        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            server.socket = context.wrap_socket(server.socket, server_side=True)
            thread = Thread(target=server.serve_forever, args=(0.05,), daemon=True)
            thread.start()
            try:
                yield exchange, dict(backend_url=f"https://127.0.0.1:{server.server_port}", client_id=424242,
                    credential_id=exchange.credential, private_key=str(key), key_id=key_id, state_root=str(work),
                    ca_file=str(cert))
            finally:
                server.shutdown()
                thread.join()
    finally:
        engine.dispose()
