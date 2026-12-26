"""NIC-less Ubuntu guest exercise of real systemd domain services, without desktop authority.

The PR host validates only the request and a two-boot receipt. All enrollment,
unit setup and process checks run inside the disposable guest. No real API
tokens are issued. The fixture only observes correctly bound token requests.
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

PROTOCOL = "clientflow-pr-domain-services-v3"
ROOT = Path("/opt/cf-lab")
ETC = Path("/etc/clientflow")
CAPTURE = "clientflow-remote-desktop-capture.service"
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
def listener(work, url, expected):
    events = {k: threading.Event() for k in AGENTS}
    rejected = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            try:
                n = int(self.headers["Content-Length"])
                require(0 < n <= 8192, "Unexpected request length")
                body = json.loads(self.rfile.read(n))
                require(matches(self.path, body, expected), "Wrong domain credential")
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
    for name in ("ExecMainStatus", "NRestarts"):
        value = command("systemctl", "show", unit, "-p", name, "--value").strip()
        if value.isdecimal():
            mark(name + "_" + value[:4])


def observe(units, events, timeout=150):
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
    require(len(paths) == 13, "Wrong socket inventory")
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


def unit_scope(tx, release):
    services, sockets = tx._expected_active_units(release)
    require(
        set(AGENTS.values()) <= set(services)
        and len(set(sockets)) == len(sockets) == 13
        and all(re.fullmatch(r"clientflow-[a-z0-9-]+\.socket", s) for s in sockets),
        "Incomplete domain service scope",
    )
    return [*sockets, *AGENTS.values()]


def kiosk_runtime(user, phase):
    # The display agent queries the lockdown broker before requesting a token.
    # Its release-owned namespace requires the kiosk user's /run/user/<uid>.
    # Provide the real systemd runtime directory, without a graphical login.
    uid = pwd.getpwnam(user).pw_uid
    require(uid >= 1000, "Invalid kiosk UID")
    unit = f"user-runtime-dir@{uid}.service"
    if phase == "prepare":
        drop = Path("/etc/systemd/system") / (unit + ".d")
        drop.mkdir(mode=0o755)
        (drop / "10-lab-order.conf").write_text("[Unit]\nBefore=clientflow-display-agent.service\n")
        command("systemctl", "daemon-reload")
        command("systemctl", "add-wants", "multi-user.target", unit)
        command("systemctl", "start", unit)
    runtime = Path("/run/user") / str(uid)
    require(
        runtime.is_dir()
        and not runtime.is_symlink()
        and runtime.stat().st_uid == uid
        and runtime.stat().st_mode & 0o777 == 0o700,
        "Missing kiosk runtime directory",
    )


def gui_binding(req):
    return fingerprint(
        dict(
            edge=req["edge"],
            media=req["graphics_sha256"],
            client_id=424242,
            size=[1920, 1080],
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
        for line in re.findall(r'File "[^"]*/clientflow_lab_desktop.py", line ([0-9]+)', proc.stderr)[-5:]:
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
        req["protocol"] == PROTOCOL and phase in ("prepare", "rebooted") and guest.boundary() == req,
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
        require(result["status"] == "staged", "Expected new staging")
        return layout.releases / rid

    def start(release, units):
        # Isolated service fixture, not an authorized activation transaction.
        mark("definitions")
        tx._switch_active(layout, release.name)
        tx._apply_definitions(layout, release)
        mark("users")
        command("systemd-sysusers", str(layout.sysusers_file))
        mark("tmpfiles")
        command("systemd-tmpfiles", "--create", str(layout.tmpfiles_file))
        command("systemctl", "daemon-reload")
        # The approved predecessor requests capture cleanup even on
        # pre-handshake transport errors. Bring up its real socket service
        # and platform prerequisites before accepting any agent observations.
        mark("platform_capture")
        try:
            command("systemctl", "start", "clientflow-remote-desktop-capture.socket", CAPTURE, timeout=180)
            command("systemctl", "is-active", CAPTURE)
        except subprocess.SubprocessError:
            failure_details("clientflow-platform-prepare.service")
            failure_details(CAPTURE)
            raise
        mark("start")
        command("systemctl", "start", *units, timeout=240)

    if phase == "prepare":
        from scripts import clientflow_lab_graphics

        clientflow_lab_graphics.provision(req["graphics_sha256"], mark)
        mark("enroll")
        command("useradd", "--create-home", "--shell", "/usr/sbin/nologin", cli.KIOSK_USER)
        kiosk_runtime(cli.KIOSK_USER, phase)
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
    url, expected = credentials(ROOT, ETC)
    before_identity = graph.identity()
    launches = []
    with listener(ROOT, url, expected) as events:

        def graphical(release, units, timeout=150):
            invocations = observe(units, events, timeout=timeout)
            launches.append(registered_gui(cli.KIOSK_USER, release, units, events, invocations))
            return invocations

        if phase == "prepare":
            mark("source_services")
            units = unit_scope(tx, release)
            start(release, units)
            prior = graphical(release, units)
            previous = graph.enrolled_graph(tx, layout, release.name)

            def stop_units():
                command(
                    "systemctl",
                    "stop",
                    *reversed(units),
                    CAPTURE,
                    "clientflow-kiosk-lockdown-broker.service",
                    timeout=150,
                )
                for event in events.values():
                    event.clear()

            stop_units()
            mark("candidate_services")
            release = stage("target", target)
            units = unit_scope(tx, release)
            start(release, units)
            current = graphical(release, units)
            require(not set(prior.values()).intersection(current.values()), "Predecessor still running")
            require(
                previous["enrollment_sha256"]
                == graph.enrolled_graph(tx, layout, PR_ID)["enrollment_sha256"],
                "Changed enrollment",
            )
            mark("restart_status")
            command("systemctl", "stop", AGENTS["status"])
            require(
                command("systemctl", "show", AGENTS["status"], "--property=ActiveState", "--value").strip()
                == "inactive",
                "Status stop not observed",
            )
            events["status"].clear()
            command("systemctl", "start", AGENTS["status"])
            restored = observe(units, events)
            require([k for k in AGENTS if current[k] != restored[k]] == ["status"], "Wrong restart scope")
            # Exercise loss of a required agent and a full service-set restore.
            # Only the disposable service fixture owns these swaps.
            baseline = tx.load_state(layout)
            command("systemctl", "stop", AGENTS["status"])
            require(
                command("systemctl", "show", AGENTS["status"], "-p", "ActiveState", "--value").strip()
                == "inactive",
                "Fault not observed",
            )
            used = set(prior.values()) | set(current.values()) | set(restored.values())
            for snap in (source, target):
                mark("recover_source" if snap == source else "retry_target")
                stop_units()
                rid = snap["target_release_id"]
                release = layout.releases / rid
                manifest = tx.load_secure_json(release / "release-manifest.json", forbidden_mode_bits=0o022)
                tx._verify_live_runtime_seal(layout, rid, manifest)
                units = unit_scope(tx, release)
                start(release, units)
                active = graphical(release, units)
                require(
                    not used.intersection(active.values())
                    and tx._read_active_release_id(layout) == rid
                    and tx.load_state(layout) == baseline
                    and credentials(ROOT, ETC) == (url, expected)
                    and graph.identity() == before_identity,
                    "Recovery did not preserve enrollment and staging",
                )
                used.update(active.values())
            command("systemctl", "add-wants", "multi-user.target", *units)
        else:
            mark("reboot_services")
            units = unit_scope(tx, layout.releases / PR_ID)
            kiosk_runtime(cli.KIOSK_USER, phase)
            graphical(layout.releases / PR_ID, units, timeout=310)
        require(
            launches == ([source["target_release_id"], PR_ID] * 2 if phase == "prepare" else [PR_ID]),
            "Missing registered desktop transition",
        )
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
