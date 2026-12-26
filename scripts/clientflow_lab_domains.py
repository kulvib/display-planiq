"""NIC-less Ubuntu guest exercise of the registered desktop and activation transaction.

The PR host validates only the request and a three-boot receipt. All enrollment,
unit setup and process checks run inside the disposable guest. No real API
tokens are issued. A disposable approval proof is separate from ongoing domain requests.
"""

from contextlib import contextmanager
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import pwd
from pathlib import Path
import re
import secrets
import ssl
import subprocess
import threading
import time
import uuid

from service1.clientflow_distribution import DIGEST
from service1.clientflow_managed_release_registry import require
from service1.clientflow_rotation_planning import fingerprint

PROTOCOL = "clientflow-pr-domain-services-v4"
ROOT = Path("/opt/cf-lab")
ETC = Path("/etc/clientflow")
SEQUENCES = [1273, 1274, 1274, 1273, 1274, 1274]
AGENTS = {
    name: "clientflow-" + name.replace("_", "-") + "-agent.service"
    for name in ("status", "display", "livestream", "remote_desktop", "terminal", "system")
}
FIELDS = {
    "gui_sha256",
    "units_sha256",
    "enrollment_sha256",
    "identity_sha256",
    "seal",
    "state_sha256",
    "domains_sha256",
    "local_source_sha256",
    "local_manifest_sha256",
    "local_seal",
}
PR_ID = "clientflow-1.4.24-seq-1274"


def check_edge(plan, edge):
    target = edge["target"]
    require(
        set(edge) == {"source", "target"}
        and fingerprint(edge["source"]) == fingerprint(plan.target)
        and set(target) == set(plan.target)
        and target["target_release_id"] == PR_ID
        and target["target_version"] == "1.4.24"
        and type(target["target_release_sequence"]) is int
        and target["target_release_sequence"] == plan.target["target_release_sequence"] + 1 == 1274
        and target["release_approval_reference"] == "CI-TEST-ONLY/PR/" + PR_ID
        and re.fullmatch("[0-9a-f]{40}", target["source_commit"])
        and type(target["bundle_size"]) is int
        and 0 < target["bundle_size"] < 512 * 1024**2
        and all(DIGEST.fullmatch(target[k]) for k in ("bundle_sha256", "release_candidate_sha256")),
        "Unbound service test",
    )


STEPS = []


def mark(name):
    STEPS.append(name)
    print("CF_PHASE_" + name, flush=True)


def command(*args, timeout=60):
    return subprocess.check_output(args, timeout=timeout, stderr=subprocess.PIPE, text=True)


def enroll(work, etc, source, manifest):
    from scripts.clientflow_lab_install import authority, enrollment, cli, EVENTS, CID
    from clientflow_release.update_auth import generate_update_key

    private = etc / "system-private-key.pem"
    update = etc / "update/private-key.pem"
    public, _ = enrollment.generate_system_key(private)
    update_public, *_ = generate_update_key(update)
    seed = secrets.token_bytes(32)
    binding = cli._fresh_install_binding(
        manifest, bundle_size=source["bundle_size"], bundle_sha256=source["bundle_sha256"]
    )
    with authority(work, source) as (exchange, url, ca):
        args = dict(
            backend_url=url,
            seed=seed,
            install_id=str(uuid.uuid4()),
            fresh_install_binding=binding,
            ca_file=ca,
        )
        response = enrollment.claim(
            **args,
            enrollment_code=exchange.code,
            fresh_install_authorization=exchange.token,
            public_key_pem=public,
            update_auth_public_key_pem=update_public,
            name="Disposable services",
            locality=None,
        )
        require(response["client_id"] == CID, "Unexpected enrollment")
        # Only the public CA is readable by service users. The TLS key
        # and all six domain secrets remain private to this guest.
        ca.chmod(0o644)
        (work / "listener.pem").write_bytes((work / "key.pem").read_bytes())
        (work / "listener.pem").chmod(0o600)
        enrollment.persist_enrollment(
            response,
            seed=seed,
            backend_url=url,
            kiosk_user=cli.KIOSK_USER,
            etc_root=etc,
            private_key=private,
            update_private_key=update,
            tls_ca_file=str(ca),
        )
        try:
            enrollment.complete(**args)
        except enrollment.EnrollmentHTTPError as exc:
            require(exc.status_code == 503, "Unexpected enrollment failure")
        else:
            raise ValueError("Completion outage was not exercised")
        receipt = enrollment.complete(**args)
        require(
            receipt == dict(ok=True, client_id=CID, install_id=args["install_id"])
            and exchange.events == EVENTS[:3],
            "Unverified enrollment receipt",
        )
        expected = {}
        for row in response["credentials"]:
            domain = row["domain"]
            identity = dict(client_id=CID, domain=domain, credential_id=row["credential_id"])
            expected[domain] = dict(
                identity, client_secret=enrollment.derive_domain_secret(seed, **identity)
            )
        return url, expected


def credentials(work, etc):
    from clientflow_release.filesystem import load_secure_json

    expected = {}
    urls = set()
    for domain in AGENTS:
        row = load_secure_json(etc / "credentials" / (domain + ".json"), forbidden_mode_bits=0o077)
        require(
            row["domain"] == domain
            and row["client_id"] == 424242
            and row["tls_ca_file"] == str(work / "ca.pem")
            and re.fullmatch(r"https://127\.0\.0\.1:[1-9][0-9]{3,4}", row["backend_url"]),
            "Unexpected persisted credential",
        )
        urls.add(row["backend_url"])
        expected[domain] = {k: row[k] for k in ("client_id", "domain", "credential_id", "client_secret")}
    require(
        len(urls) == 1 and len({row["credential_id"] for row in expected.values()}) == len(AGENTS),
        "Mixed enrollment",
    )
    return urls.pop(), expected


def matches(path, body, expected):
    domain = body.get("domain")
    route = {"terminal": "terminal", "remote_desktop": "remote-desktop"}.get(domain, "client")
    return (
        domain in expected
        and path == f"/api/{route}-auth/token"
        and hmac.compare_digest(fingerprint(body), fingerprint(expected[domain]))
    )


@contextmanager
def listener(work, url, expected, *, approval=None, startup=None):
    events = {k: threading.Event() for k in AGENTS}
    rejected = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, body):
            raw = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_PUT(self):
            try:
                n = int(self.headers["Content-Length"])
                require(startup is not None and 0 < n <= 8192, "Unrequested status")
                startup.accept(
                    self.path, self.headers.get("Authorization", ""), json.loads(self.rfile.read(n))
                )
                self.reply({"ok": True})
            except Exception:
                rejected.set()
                self.send_error(403)

        def do_POST(self):
            try:
                n = int(self.headers["Content-Length"])
                require(0 < n <= 8192, "Unexpected request length")
                body = json.loads(self.rfile.read(n))
                # The stable updater is never given a deployment or token.
                if self.path.startswith("/api/clientflow-update/"):
                    self.send_error(503)
                    return
                require(matches(self.path, body, expected), "Wrong domain credential")
                if approval is not None and approval and body["domain"] == "status":
                    from scripts.clientflow_lab_install import ISSUER

                    code = approval.pop(0)
                    raw = json.dumps(
                        dict(
                            client_id=424242,
                            credential_id=body["credential_id"],
                            domain="status",
                            token_type="bearer",
                            access_token=secrets.token_urlsafe(),
                            audience="clientflow-domain:status",
                            issuer=ISSUER,
                        )
                        if code == 200
                        else {}
                    ).encode()
                    self.send_response(code)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                if startup is not None and body["domain"] == "remote_desktop":
                    grant = startup.issue(body["credential_id"])
                    if grant is not None:
                        self.reply(grant)
                        return
                events[body["domain"]].set()
            except Exception:
                rejected.set()
            # A request proves LoadCredential and TLS delivery, not a command grant.
            self.send_response(503)
            self.send_header("Content-Length", "0")
            self.end_headers()

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(work / "ca.pem", work / "listener.pem")
    with ThreadingHTTPServer(("127.0.0.1", int(url.rsplit(":", 1)[1])), Handler) as server:
        server.socket = context.wrap_socket(server.socket, server_side=True)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield events
            require(not rejected.is_set(), "Unexpected domain request")
        finally:
            server.shutdown()
            worker.join(timeout=5)


def failure_details(unit):
    # Only bounded metadata. Never forward a journal message or credentials.
    log = command("journalctl", "--boot", "--no-pager", "-o", "cat", "-n", "50", "-u", unit)
    for reason in re.findall(r"\b([A-Za-z]+Error|CLIENTFLOW_PLATFORM_PREPARE_FAILED)\b", log)[-3:]:
        mark("unit_" + reason[:40])
    for frame in (
        "_capture_lifecycle_call",
        "_close_mutter_if_idle",
        "read_message",
        "report_status",
        "access_token",
        "_channel",
        "json_request",
        "_raw_request",
    ):
        if "in " + frame + "\n" in log:
            mark("frame_" + frame)
    for name in ("ExecMainStatus", "NRestarts"):
        value = command("systemctl", "show", unit, "-p", name, "--value").strip()
        if value.isdecimal():
            mark(name + "_" + value[:4])


def observe(units, events, timeout=150, *, socket_count=13):
    deadline = time.monotonic() + timeout
    for name, event in events.items():
        if not event.wait(max(0, deadline - time.monotonic())):
            mark("missing_" + name)
            for domain, unit in AGENTS.items():
                status = command("systemctl", "show", unit, "-p", "ExecMainStatus", "--value").strip()
                if status.isdecimal():
                    mark(domain + "_exit_" + status[:3])
            raise RuntimeError("Missing authenticated request")
    mark("unit_health")
    paths = set()
    for unit in units:
        # Keep each state attached to its own unit even on systemd releases
        # that return aggregate success for a mixed list.
        state = command("systemctl", "show", unit, "--property=ActiveState", "--value").strip()
        if state != "active":
            mark("inactive_" + unit.replace("-", "_").replace(".", "_"))
            if state in {"activating", "deactivating", "failed", "inactive", "reloading"}:
                mark(state)
            if unit in AGENTS.values():
                failure_details(unit)
            raise ValueError("Inactive unit")
        if unit.endswith(".socket"):
            definition = (Path("/etc/systemd/system") / unit).read_text()
            (path,) = re.findall(r"^ListenStream=(/run/clientflow/[a-z0-9-]+[.]sock)$", definition, re.M)
            require(Path(path).is_socket() and path not in paths, "Missing or duplicate socket")
            paths.add(path)
    require(len(paths) == socket_count, "Wrong socket inventory")
    invocations = {}
    for domain, name in AGENTS.items():
        mark("verify_" + domain)
        values = command(
            "systemctl",
            "show",
            name,
            "--property=MainPID,ActiveState,SubState,Result,NRestarts,InvocationID,FragmentPath",
        )
        props = dict(line.split("=", 1) for line in values.splitlines())
        pid = int(props["MainPID"])
        if props["NRestarts"] != "0" or props["SubState"] != "running" or props["Result"] != "success":
            failure_details(name)
        require(
            props["ActiveState"] == "active"
            and props["SubState"] == "running"
            and props["Result"] == "success"
            and props["NRestarts"] == "0"
            and pid > 1
            and props["FragmentPath"] == "/etc/systemd/system/" + name
            and re.fullmatch("[0-9a-f]{32}", props["InvocationID"])
            and Path(f"/proc/{pid}/exe")
            .resolve(strict=True)
            .is_relative_to(Path("/opt/clientflow/active/runtime").resolve(strict=True)),
            "Unhealthy or substituted service",
        )
        invocations[domain] = props["InvocationID"]
    require(len(set(invocations.values())) == 6, "Duplicate invocation")
    return invocations


def unit_scope(tx, release, *, socket_count=13):
    services, sockets = tx._expected_active_units(release)
    require(
        len(set(services)) == len(services) == 14
        and set(AGENTS.values()) <= set(services)
        and len(set(sockets)) == len(sockets) == socket_count
        and all(re.fullmatch(r"clientflow-[a-z0-9-]+\.socket", s) for s in sockets),
        "Incomplete domain service scope",
    )
    return [*sockets, *services]


def gui_binding(req):
    return fingerprint(
        dict(
            edge=req["edge"],
            media=req["graphics_sha256"],
            client_id=424242,
            size=[1920, 1080],
            sequences=SEQUENCES,
            required_services=14,
            protocol=PROTOCOL,
            request=fingerprint(req),
        )
    )


def registered_gui(user, release, units, events, invocations):
    mark("desktop_" + release.name.split("-")[-1])
    account = pwd.getpwnam(user)
    require(account.pw_uid >= 1000 and account.pw_gid > 0, "Invalid desktop account")
    proc = subprocess.run(
        ["/usr/bin/python3", "-IB", ROOT / "scripts/clientflow_lab_desktop.py"],
        env=dict(PATH="/usr/bin:/bin", LANG="C.UTF-8", CF_LAB_RELEASE=release.name),
        user=account.pw_uid,
        group=account.pw_gid,
        extra_groups=(),
        cwd="/",
        timeout=165,
        capture_output=True,
        text=True,
    )
    if proc.returncode:
        for line in re.findall(r'File "[^"]*/clientflow_lab_desktop.py", line ([0-9]+)', proc.stderr)[
            -5:
        ]:
            mark("gui_line_" + line)
        proc.check_returncode()
    require(
        proc.stdout.splitlines().count("PR_GNOME_REGISTERED=" + release.name) == 1
        and observe(units, events) == invocations,
        "Unverified desktop or changed service",
    )
    return release.name


def exercise(req, phase):
    from scripts import clientflow_lab_guest as guest
    from scripts import clientflow_distribution_guest as graph
    from scripts.clientflow_legacy_preparation import match
    from clientflow_release import transaction as tx, cli

    require(
        req["protocol"] == PROTOCOL
        and phase in ("prepare", "recovery", "rebooted")
        and guest.boundary() == req,
        "Wrong guest",
    )
    layout = tx.Layout()
    source, target = req["edge"]["source"], req["edge"]["target"]

    def stage(role, snapshot):
        mark("stage_" + role)
        rid = snapshot["target_release_id"]
        result = tx.stage_bundle(
            ROOT / (role + ".tar"),
            release_id=rid,
            expected_bundle_sha256=snapshot["bundle_sha256"],
            layout=layout,
            install_mode="fresh_install" if role == "source" else "in_place_update",
        )
        require(
            result["status"] == ("already_staged" if phase == "recovery" else "staged"),
            "Unexpected staging",
        )
        return layout.releases / rid

    from scripts import clientflow_lab_seat as seat
    from clientflow_release import accounts, enrollment

    first = phase == "prepare"
    sid = source["target_release_id"]
    ownership = dict(owner="update_clientflow", operation_id=req["uuid"])
    bound = dict(schema_version=1, **ownership)

    if first:
        from scripts import clientflow_lab_graphics

        clientflow_lab_graphics.provision(req["graphics_sha256"], mark)
        mark("accounts")
        accounts.provision_human_accounts(
            prompt_admin_password=False, admin_password=secrets.token_urlsafe(32)
        )
        for directory in (layout.install_root, layout.state_root.parent):
            directory.mkdir()
            directory.chmod(0o755)
        release = stage("source", source)
        manifest = tx.load_secure_json(
            release / "release-manifest.json", max_bytes=8 * 1024 * 1024, forbidden_mode_bits=0o022
        )
        mark("claim")
        issued = enroll(ROOT, ETC, source, manifest)
        require(issued == credentials(ROOT, ETC), "Persisted credential substitution")
        cli._write_public_client_metadata(
            layout, client_id=424242, client_name="Disposable services", locality=None
        )
        cli._copy_install_configuration(layout, release.name, ca_file=None, kiosk_user=cli.KIOSK_USER)
        cli._persist_updater_tls_ca(layout, str(ROOT / "ca.pem"))
        mark("definitions")
        tx.install_staged_definitions(sid, kiosk_user=cli.KIOSK_USER, client_id=424242)
        tx.install_stable_updater_host(sid)
        cli._validate_stable_updater_install(layout, sid)

    accounts.validate_human_accounts()
    url, expected = credentials(ROOT, ETC)
    before_identity = graph.identity()
    launches = []
    approval = [403, 200] if first else []
    with listener(ROOT, url, expected, approval=approval) as events:
        seat.setup(first)
        used = set()

        def graphical(rid, high):
            mark("health_" + rid.split("-")[-1])
            release = layout.releases / rid
            units = unit_scope(tx, release)
            tx._health_check(layout, rid, timeout=150)
            invocations = observe(units, events, timeout=180)
            require(not used.intersection(invocations.values()), "Reused service process")
            used.update(invocations.values())
            pid = seat.verify_gui(release)
            launches.append(registered_gui(cli.KIOSK_USER, release, units, events, invocations))
            require(pid == seat.verify_gui(release), "Runtime GUI restarted")
            state = tx.load_state(layout)
            require(
                tx._read_active_release_id(layout) == state["active_release_id"] == rid
                and state["activation_intent"] is None
                and state["highest_release_sequence"] == high
                and state["staged_release_id"] is None
                and credentials(ROOT, ETC) == (url, expected)
                and graph.identity() == before_identity,
                "Uncommitted activation or changed enrollment",
            )
            return invocations

        def update():
            mark("stage_candidate")
            stage("target", target)
            require(tx.install_coordinator.snapshot() == bound, "Wrong update owner")
            for event in events.values():
                event.clear()
            mark("activate_candidate")
            result = tx.activate_release(
                PR_ID,
                expected_release_approval_reference=target["release_approval_reference"],
                expected_update_deployment_id=req["uuid"],
            )
            require(
                result["status"] == "active" and result["previous_release_id"] == sid,
                "Update not committed",
            )
            return graphical(PR_ID, 1274)

        units = unit_scope(tx, layout.releases / sid)
        if first:
            mark("activation_denial")
            prior = tx.load_state(layout)

            def activate():
                return tx.activate_release(
                    sid,
                    expected_release_approval_reference=source["release_approval_reference"],
                    first_activation_authorizer=cli._prove_backend_client_approved,
                )

            try:
                activate()
            except tx.TransactionError as error:
                require(
                    isinstance(error.__cause__, enrollment.EnrollmentHTTPError)
                    and error.__cause__.status_code == 403
                    and approval == [200]
                    and tx.load_state(layout) == prior
                    and not layout.active.is_symlink(),
                    "Wrong approval rejection",
                )
            else:
                raise RuntimeError("Activated while pending")
            mark("activate_source")
            require(activate()["status"] == "active" and not approval, "Missing first approval")
            graphical(sid, 1273)
            tx.install_coordinator.claim(**ownership)
            current = update()
            mark("restart_status")
            command("systemctl", "stop", AGENTS["status"])
            require(
                command("systemctl", "show", AGENTS["status"], "-p", "ActiveState", "--value").strip()
                == "inactive",
                "Fault not observed",
            )
            events["status"].clear()
            command("systemctl", "start", AGENTS["status"])
            restored = observe(unit_scope(tx, layout.releases / PR_ID), events)
            require(
                [k for k in AGENTS if current[k] != restored[k]] == ["status"], "Wrong restart scope"
            )
        elif phase == "recovery":
            mark("verify_first_boot")
            require(tx.install_coordinator.snapshot() == bound, "Lost deployment")
            graphical(PR_ID, 1274)
            before = json.loads(guest.INITIAL.read_bytes())
            require(
                before["state_sha256"] == fingerprint(tx.load_state(layout))
                and before["identity_sha256"] == before_identity,
                "First restart changed release",
            )
            mark("post_boot_fault")
            command("systemctl", "stop", AGENTS["status"])
            try:
                tx._health_check(layout, PR_ID, timeout=8)
            except tx.HealthCheckError as error:
                require(list(error.failed_units) == [AGENTS["status"]], "Unrelated health failure")
            else:
                raise RuntimeError("Missing post-boot health failure")
            args = dict(
                expected_failed_release_id=PR_ID,
                expected_previous_release_id=sid,
                expected_release_approval_reference=target["release_approval_reference"],
            )
            tx.prepare_post_boot_recovery(
                **args,
                expected_bundle_sha256=target["bundle_sha256"],
                deployment_id=req["uuid"],
                requested_boot_id=before["boot"],
                failed_boot_id=graph.boot(),
            )
            mark("recover_source")
            for event in events.values():
                event.clear()
            tx.recover_failed_update(**args)
            history = tx.load_state(layout)["history"][-1]
            require(
                history["event"] == "automatic_rollback_completed"
                and history["restored_release_id"] == sid
                and history["failed_release_id"] == PR_ID,
                "Unverified recovery",
            )
            graphical(sid, 1274)
            update()
            tx.install_coordinator.release(**ownership)
        else:
            mark("verify_final_boot")
            require(tx.install_coordinator.snapshot() is None, "Leaked update claim")
            graphical(PR_ID, 1274)
        units = unit_scope(tx, layout.releases / PR_ID)
        wanted = {"prepare": [sid, PR_ID], "recovery": [PR_ID, sid, PR_ID], "rebooted": [PR_ID]}
        require(launches == wanted[phase], "Missing registered desktop transition")
        require(tx._read_active_release_id(layout) == PR_ID, "Unexpected runtime link")
        state = tx.load_state(layout)
        require(
            state["highest_release_sequence"] == 1274
            and set(state["installed"]) == {PR_ID, source["target_release_id"]},
            "Changed staging history",
        )
        for snap in (source, target):
            rid = snap["target_release_id"]
            match(state["installed"][rid], snap)
            manifest = tx.load_secure_json(
                layout.releases / rid / "release-manifest.json",
                max_bytes=8 * 1024 * 1024,
                forbidden_mode_bits=0o022,
            )
            tx._verify_live_runtime_seal(layout, rid, manifest)
        require(
            before_identity == graph.identity() and credentials(ROOT, ETC) == (url, expected),
            "Enrollment changed",
        )
        mark("local_rollback_inventory")
        from clientflow_release.local_retention import _inventory, _bounded_source_tree

        local = _inventory(state, layout, owner=os.geteuid())
        sid = source["target_release_id"]
        (old,) = [r for r in local["records"] if r["target_release_id"] == sid]
        require(
            old == dict(source, manifest_sha256=state["installed"][sid]["manifest_sha256"]),
            "Unexpected local rollback inventory",
        )
        proof = graph.enrolled_graph(tx, layout, PR_ID)
        return dict(
            gui_sha256=gui_binding(req),
            units_sha256=proof["units_sha256"],
            enrollment_sha256=proof["enrollment_sha256"],
            identity_sha256=graph.identity(),
            seal=state["installed"][PR_ID]["prepared_runtime_sha256"],
            state_sha256=fingerprint(state),
            domains_sha256=fingerprint(units),
            local_source_sha256=_bounded_source_tree(layout.releases / sid),
            local_manifest_sha256=old["manifest_sha256"],
            local_seal=state["installed"][sid]["prepared_runtime_sha256"],
        )
