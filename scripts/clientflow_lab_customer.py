"""Customer-flow proof for an isolated, NIC-less disposable KVM guest only."""

from pathlib import Path
import base64
import hashlib
import json
import os
import pty
import pwd
import re
import secrets
import select
import shutil
import subprocess
import sys
import tarfile
import time
import termios
import urllib.error
import urllib.request

from scripts.clientflow_lab_api import HOST, DATA, ADMIN
from scripts.clientflow_lab_domains import (
    ROOT,
    PR_ID,
    AGENTS,
    command,
    mark,
    require,
    unit_scope,
)
from service1.clientflow_rotation_planning import fingerprint

PROTOCOL = "clientflow-customer-reboot-v1"
INSTALL = Path("/var/lib/clientflow/release/install-state.json")
HANDOFF = INSTALL.with_name("customer-handoff.json")
URL = "https://" + HOST
BOOTSTRAP = Path("/usr/local/lib/clientflow-bootstrap")
STAGES = [
    "prepare",
    "verified_media",
    "installed",
    "recovery",
    "approved",
    "rebooted",
    "verified_reboot",
]
ACCEPT = (
    "lockdown_verified_before_reboot",
    "kiosk_session_ready",
    "nautilus_ready",
    "ding_filemanager_ready",
    "account_separation_ready",
    "browser_boot_ready",
    "browser_guard_ready",
    "critical_services_ready",
    "backend_approved_ready",
)
SUCCESS = {
    "required_services": 14,
    "sockets": 13,
    "domains": 6,
    "login": "gdm-wayland",
    "early_approval": 409,
    "final_status": "accepted",
    "browser_countdown_seconds": 10,
    "fixture_catalog": True,
    "https_screen": True,
    "calendar_delivered": True,
    "operator_fixture": True,
}


def repository(seed, digest):
    """No WAN. The offline source contains only the packages verified by provision()."""
    with (seed / "api.tar").open("rb") as f:
        require(
            hashlib.file_digest(f, "sha256").hexdigest() == digest, "Changed server kit"
        )
        f.seek(0)
        with tarfile.open(fileobj=f, mode="r:") as archive:
            archive.extractall(ROOT, filter="data")
    with tarfile.open(ROOT / "python-runtime-amd64.tar") as archive:
        archive.extractall(ROOT, filter="data")
    (ROOT / "python-runtime-amd64.tar").unlink()
    for tree in (ROOT / "deps", ROOT / "python-3.13.14"):
        for path in [tree, *tree.rglob("*")]:
            if path.is_symlink():
                continue
            if path.is_dir() or path.stat().st_mode & 0o111:
                path.chmod(0o755)
            else:
                path.chmod(0o644)
    repo = Path("/var/local/cf-ubuntu")
    shutil.copytree(seed / "graphics", repo)
    repo.chmod(0o755)
    for name in ("Packages", "InRelease", "archive.gpg"):
        shutil.copyfile(ROOT / name, repo / name)
        (repo / name).chmod(0o644)
    for p in repo.glob("*.deb"):
        p.chmod(0o644)
    # Scope the lab key to the sole file source on this ephemeral image.
    (Path("/etc/apt/apt.conf.d/99cf-offline")).write_text(
        'Dir::Etc::sourcelist "/etc/apt/lab.list";\nDir::Etc::sourceparts "-";\nAPT::Update::Error-Mode "any";\n'
    )
    Path("/etc/apt/lab.list").write_text(
        f"deb [signed-by={repo}/archive.gpg] file:{repo} ./\n"
    )
    for path in (Path("/etc/apt/apt.conf.d/99cf-offline"), Path("/etc/apt/lab.list")):
        path.chmod(0o644)
    mark("apt_index")
    command("apt-get", "update", timeout=120)


def certificates(private, ca):
    require(
        not ca.exists()
        and not (private / "ca.key").exists()
        and private.stat().st_mode & 0o077 == 0,
        "Private fixture required",
    )
    ca.parent.mkdir(parents=True, exist_ok=True)
    command(
        "openssl",
        "req",
        "-x509",
        "-newkey",
        "rsa:2048",
        "-nodes",
        "-days",
        "1",
        "-subj",
        "/CN=Disposable offline CA",
        "-addext",
        "basicConstraints=critical,CA:TRUE,pathlen:0",
        "-addext",
        "keyUsage=critical,keyCertSign,cRLSign",
        "-addext",
        "subjectKeyIdentifier=hash",
        "-keyout",
        str(private / "ca.key"),
        "-out",
        str(ca),
    )
    ca.chmod(0o644)
    command(
        "openssl",
        "req",
        "-new",
        "-newkey",
        "rsa:2048",
        "-nodes",
        "-subj",
        "/CN=" + HOST,
        "-keyout",
        str(private / "tls.key"),
        "-out",
        str(private / "tls.csr"),
    )
    (private / "extensions").write_text(
        "subjectAltName=DNS:"
        + HOST
        + "\nextendedKeyUsage=serverAuth\nbasicConstraints=critical,CA:FALSE\n"
        "keyUsage=critical,digitalSignature,keyEncipherment\nsubjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid:always\n"
    )
    command(
        "openssl",
        "x509",
        "-req",
        "-in",
        str(private / "tls.csr"),
        "-CA",
        str(ca),
        "-CAkey",
        str(private / "ca.key"),
        "-set_serial",
        "1",
        "-extfile",
        str(private / "extensions"),
        "-days",
        "1",
        "-out",
        str(private / "tls.crt"),
    )
    (private / "ca.key").unlink()
    command(
        "openssl",
        "verify",
        "-x509_strict",
        "-purpose",
        "sslserver",
        "-verify_hostname",
        HOST,
        "-CAfile",
        str(ca),
        str(private / "tls.crt"),
    )


def browser_ca(directory, ca):
    # The display service runs with ProtectHome=read-only and uses a separate
    # XDG directory for each Chrome version. Keep trust independent of both,
    # constrained to the HTTPS host inside this NIC-less disposable machine.
    import ssl

    cert = base64.b64encode(ssl.PEM_cert_to_DER_cert(ca.read_text())).decode()
    policy = {
        "CACertificatesWithConstraints": [
            {"certificate": cert, "constraints": {"permitted_dns_names": [HOST]}}
        ]
    }
    previous = os.umask(0o022)
    try:
        directory.mkdir(mode=0o755, parents=True, exist_ok=True)
        target = directory / "cf-disposable.json"
        with target.open("x") as handle:
            json.dump(policy, handle)
        target.chmod(0o644)
    finally:
        os.umask(previous)


def setup_api(req):
    mark("api_setup")
    with Path("/etc/hosts").open("a") as out:
        print("\n127.0.0.1 " + HOST, file=out)
    mark("backend_user")
    command(
        "useradd", "-r", "-M", "-d", str(DATA), "-s", "/usr/sbin/nologin", "cflabapi"
    )
    DATA.mkdir(mode=0o700)
    (DATA / "operator").write_text(secrets.token_urlsafe(48))
    keys = {
        k: base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()
        for k in (
            "CLIENTFLOW_FRESH_INSTALL_AUTH_KEY_B64",
            "CLIENTFLOW_ROOT_TERMINAL_KEY_B64",
            "CLIENTFLOW_TERMINAL_AUTH_KEY_B64",
            "CLIENTFLOW_REMOTE_DESKTOP_AUTH_KEY_B64",
        )
    }
    keys.update(
        SECRET_KEY=secrets.token_urlsafe(48),
        CLIENTFLOW_ROOT_TERMINAL_KEY_ID="disposable",
        LIVESTREAM_V2_CREDENTIAL_PEPPER=secrets.token_urlsafe(48),
    )
    (DATA / "environment.json").write_text(json.dumps(keys))
    mark("api_tls")
    ca = Path("/usr/local/share/ca-certificates/cf-lab.crt")
    certificates(DATA, ca)
    mark("api_ca")
    command("update-ca-certificates", timeout=90)
    command(
        "openssl",
        "verify",
        "-x509_strict",
        "-purpose",
        "sslserver",
        "-verify_hostname",
        HOST,
        str(DATA / "tls.crt"),
    )
    for path in [DATA, *DATA.iterdir()]:
        shutil.chown(path, user="cflabapi", group="cflabapi")
    (ROOT / "candidate.json").write_text(json.dumps(req["edge"]["target"]))
    (ROOT / "candidate.json").chmod(0o444)
    os.link(ROOT / "target.tar", ROOT / (PR_ID + ".tar"))
    service = Path("/etc/systemd/system/cf-lab-api.service")
    service.write_text("""[Unit]
Description=Isolated enrollment backend
ConditionVirtualization=kvm
After=local-fs.target
[Service]
User=cflabapi
WorkingDirectory=/var/lib/cf-lab-api
ExecStart=/opt/cf-lab/python-3.13.14/bin/python3 -IB /opt/cf-lab/scripts/clientflow_lab_api.py
AmbientCapabilities=CAP_NET_BIND_SERVICE
CapabilityBoundingSet=CAP_NET_BIND_SERVICE
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
ReadWritePaths=/var/lib/cf-lab-api
PrivateTmp=yes
UMask=0077
[Install]
WantedBy=multi-user.target
""")
    service.chmod(0o644)
    command("systemctl", "daemon-reload")
    command("systemctl", "enable", "--now", service.name)


def api(path, body=None, *, operator=False, expected=200):
    req = urllib.request.Request(
        URL + path,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    if operator:
        req.add_header(ADMIN, (DATA / "operator").read_text())
    try:
        with urllib.request.urlopen(req, timeout=35) as response:
            require(response.status == expected, "Unexpected API success")
            return json.load(response)
    except urllib.error.HTTPError as error:
        mark("http_" + str(error.code))
        require(error.code == expected, "Wrong API rejection")
        return None


def wait_for(predicate, timeout):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            if predicate():
                return
        except urllib.error.URLError as error:
            import ssl

            if isinstance(error.reason, ssl.SSLCertVerificationError):
                mark("tls_verify_" + str(error.reason.verify_code))
                raise
            if time.monotonic() + 3 >= end:
                mark("network_" + type(error.reason).__name__)
        except (FileNotFoundError, ConnectionError):
            pass
        time.sleep(2)
    raise TimeoutError("Customer phase expired")


def terminal_diagnostics(output):
    # PTY tracebacks may include terminal colour escapes. Only known categories
    # and Python source locations are permitted to leave the machine.
    output = re.sub(rb"\x1b\[[0-9;]*[a-zA-Z]", b"", output)
    for name, line in re.findall(
        rb'File "[^"]*/([a-z0-9_]+)\.py", line ([0-9]+)', output
    )[-9:]:
        mark("frame_" + name.decode() + "_" + line.decode())
    for name in re.findall(rb"\b([A-Za-z]+Error|RegistryDenied):", output)[-4:]:
        mark(name.decode())
    for tag in (
        "package-index",
        "package-removal",
        "dpkg --audit",
        "apt-get check",
        "upgrade",
        "--with-new-pkgs",
        "upgrade --",
        "not understood",
        "not supported",
        "not allowed",
        "interactive mode",
        "Interrupted",
        "dpkg was interrupted",
        "dpkg: error",
        "dpkg returned",
        "Read-only file system",
        "Operation not permitted",
        "Insufficient",
        "Command line option",
        "Problem with MergeList",
        "List directory",
        "no longer",
        "downgraded",
        "unauthenticated",
        "not authenticated",
        "Unable to correct",
        "held packages",
        "Essential packages",
        "invalid operation",
        "Internal Error",
        "not possible",
        "Syntax error",
        "Could not open",
        "conflicting values",
        "unable to write",
        "Unknown option",
        "Error:",
        "Traceback",
        "error occurred",
        "unmet dependencies",
        "Failed to fetch",
        "Failed to download",
        "Unable to locate",
        "permission denied",
        "Permission denied",
        "Unable to acquire",
        "Could not get lock",
        "is locked",
        "unconfigured",
        "not installed",
        "not found",
        "kernel",
        "conflicts",
        "disabled",
        "has no installation candidate",
        "not available",
        "not signed",
        "not valid yet",
        "held broken",
        "post-installation",
        "error processing",
        "not enough",
        "No space",
        "Sub-process",
        "Hash Sum",
        "Release file",
        "dependency",
        "No such file",
        "WARNING",
        "E: ",
        "Problem executing",
        "dpkg: warning",
        "upgraded,",
        "Kommando",
        "NetworkManager",
        "SSL",
        "curl",
        "[OK]",
        "fresh-install",
        "HTTP Error",
        "mangler",
        "Stager",
        "credentials",
        "integrity",
        "pending_manual_activation",
        "activation waiter",
        "defekt",
        "ikke gyldig",
        "afvist",
        "Claim",
        "status",
        "installer",
        "systemd",
        "superuser",
        "changed",
        "canonical",
        "ubuntu-desktop",
        "/dev/tty",
        "reboot",
        "cannot open",
        "configuration",
        "Cannot open",
        "invalid",
        "not permitted",
        "unsupported",
        "must be",
        "unrecognized",
        "deprecated",
        "lists/",
        "unable to",
        "not executable",
        "wrong",
        "failed to",
        "Host-bootstrap",
        "interactive",
        "trigger",
        "audit",
        "error code",
        "root-owned",
        "kiosk-user",
        "afbrudt",
    ):
        if tag.encode() in output:
            mark("tty_" + re.sub("[^A-Za-z0-9]", "_", tag))
    for rc in re.findall(
        rb"(?:fejlede \(|exit status |error code \()([0-9]{1,3})", output
    )[-2:]:
        mark("exit_" + rc.decode())


def interactive(code):
    # The unmodified customer launcher requires a real terminal and raw key input.
    # No terminal bytes, temporary codes, cookies or HTTP response bodies leave the guest.
    master, slave = pty.openpty()
    termios.tcsetwinsize(slave, (40, 120))
    child = subprocess.Popen(
        ["/usr/bin/python3", "-IB", BOOTSTRAP / "clientflow-fresh-install"],
        stdin=slave,
        stdout=slave,
        stderr=slave,
        close_fds=True,
        umask=0o022,
        env=dict(
            PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
            HOME="/root",
            LANG="C.UTF-8",
            TERM="dumb",
            NO_COLOR="1",
        ),
    )
    os.close(slave)
    steps = [
        (b"Lokation/rum", b"\n", "customer_code"),
        (
            b"Indtast aktiveringskode:",
            code[3:].replace("-", "").encode() + b"\r",
            "customer_install",
        ),
        (b"Vil du genstarte nu?", b"n\n", "customer_pending"),
    ]
    output = b""
    end = time.monotonic() + 480
    try:
        while time.monotonic() < end:
            if not select.select([master], [], [], 1)[0]:
                if child.poll() is not None:
                    break
                continue
            try:
                chunk = os.read(master, 8192)
            except OSError:
                break
            if not chunk:
                break
            output = (output + chunk)[-24000:]
            if steps and steps[0][0] in output:
                _, payload, step = steps.pop(0)
                mark(step)
                output = b""
                os.write(master, payload)
        require(
            child.wait(timeout=10) == 0 and not steps, "Installer did not reach pending"
        )
    except Exception:
        terminal_diagnostics(output)
        raise
    finally:
        if child.poll() is None:
            child.kill()
        child.wait()
        os.close(master)


def network():
    # The server image uses networkd. Let NetworkManager own one isolated
    # software bridge instead of assigning an Ethernet profile to a veth.
    from clientflow_release.network_bootstrap import _device_rows

    mark("network")
    conf = Path("/etc/NetworkManager/conf.d/99-cf-lab.conf")
    conf.write_text(
        "[device-cf-lab]\nmatch-device=interface-name:cfbridge\nmanaged=1\nignore-carrier=yes\n"
    )
    conf.chmod(0o644)
    command("systemctl", "restart", "NetworkManager")
    mark("nm_bridge")
    try:
        command(
            "nmcli",
            "connection",
            "add",
            "save",
            "no",
            "type",
            "bridge",
            "ifname",
            "cfbridge",
            "con-name",
            "cf-isolated",
            "connection.autoconnect",
            "no",
            "bridge.stp",
            "no",
            "ipv4.method",
            "manual",
            "ipv4.addresses",
            "192.0.2.1/30",
            "ipv4.never-default",
            "yes",
            "ipv6.method",
            "disabled",
        )
        command("nmcli", "--wait", "20", "connection", "up", "cf-isolated")
        mark("bridge_carrier")
        command("ip", "link", "add", "cfwire", "type", "veth", "peer", "name", "cfpeer")
        command("ip", "link", "set", "cfwire", "master", "cfbridge")
        for port in ("cfwire", "cfpeer"):
            command("ip", "link", "set", port, "up")
        wait_for(
            lambda: any(
                row["state"] == "connected"
                and row["type"] == "bridge"
                and row["device"] == "cfbridge"
                for row in _device_rows()
            ),
            25,
        )
        require(
            not command("ip", "route", "show", "default").strip()
            and Path("/sys/class/net/cfbridge/carrier").read_text().strip() == "1",
            "Invalid isolated carrier",
        )
    except subprocess.CalledProcessError as e:
        mark("network_rc_" + str(e.returncode))
        for tag in (
            "unmanaged",
            "not found",
            "unavailable",
            "not compatible",
            "suitable device",
            "invalid",
            "not allowed",
            "permission",
            "unknown",
            "timeout",
            "carrier",
            "failed",
            "not supported",
            "missing",
        ):
            if tag in (e.stderr or "").lower():
                mark("nm_" + tag.replace(" ", "_"))
        raise


def enroll(req):
    from scripts import clientflow_lab_graphics
    from clientflow_release import accounts

    clientflow_lab_graphics.provision(
        req["graphics_sha256"], mark, api=req["api_sha256"]
    )
    mark("verify_desktop_packages")
    for args in (
        ["dpkg", "--audit"],
        ["apt-get", "check"],
        ["apt-get", "-s", "-y", "--with-new-pkgs", "upgrade"],
    ):
        result = subprocess.run(
            args,
            timeout=120,
            capture_output=True,
            env=dict(
                PATH="/usr/sbin:/usr/bin:/sbin:/bin",
                LANG="C.UTF-8",
                DEBIAN_FRONTEND="noninteractive",
            ),
        )
        if result.returncode or (
            args[0] == "dpkg" and (result.stdout + result.stderr).strip()
        ):
            mark("desktop_" + args[-1].strip("-") + "_" + str(result.returncode))
            terminal_diagnostics(result.stderr + result.stdout)
            clientflow_lab_graphics.package_diagnostics(
                result.stdout + result.stderr, mark
            )
            if args[-1] == "upgrade":
                plan = subprocess.run(
                    ["apt-get", "-s", "--with-new-pkgs", "upgrade"],
                    capture_output=True,
                    timeout=120,
                    env=dict(PATH="/usr/sbin:/usr/bin:/sbin:/bin", LANG="C.UTF-8"),
                )
                clientflow_lab_graphics.package_diagnostics(
                    plan.stdout + plan.stderr, mark
                )
            raise RuntimeError("Unhealthy desktop snapshot before customer claim")
    network()
    setup_api(req)
    mark("factory")
    accounts.provision_human_accounts(
        prompt_admin_password=False, admin_password=secrets.token_urlsafe(32)
    )
    command("useradd", "-m", "-s", "/bin/bash", "cfoperator")
    sys.path.insert(0, str(ROOT / "client/bootstrap"))
    import clientflow_bootstrap_common as common

    for name in (
        "planiq-display-mark.png",
        "planiq-display-mark-on-dark.png",
        "planiq-display-desktop-wallpaper-3840x2160.png",
    ):
        shutil.copyfile(
            ROOT / "frontend/public/brand/planiq-display" / name,
            ROOT / "client/bootstrap" / name,
        )
    common.install_persistent_bootstrap(ROOT / "client/bootstrap")
    mark("browser_ca")
    browser_ca(
        Path("/etc/opt/chrome/policies/managed"),
        Path("/usr/local/share/ca-certificates/cf-lab.crt"),
    )
    mark("factory_login")
    common.prepare_factory_graphical_login()
    mark("factory_sudoers")
    common.install_customer_activation_sudoers()
    mark("factory_state")
    common.write_factory_state(
        client_name="Disposable kiosk", operator_user="cfoperator", handoff_ready=True
    )
    mark("backend")
    wait_for(lambda: api("/health")["status"] == "ok", 70)
    code = api(
        "/api/admin/enrollment-tokens",
        dict(expires_in_hours=1),
        operator=True,
        expected=201,
    )["code"]
    mark("customer_prompt")
    interactive(code)
    mark("pending_state")
    state = json.loads(INSTALL.read_bytes())
    require(
        state["status"] == "pending_manual_activation"
        and state["fresh_install_binding"]["bundle_sha256"]
        == req["edge"]["target"]["bundle_sha256"]
        and not os.path.lexists("/opt/clientflow/active")
        and not Path("/etc/sudoers.d/clientflow-factory-activation").exists(),
        "Wrong pending state",
    )
    api(
        "/api/clients/1/approve",
        {"organization_id": 1, "kiosk_url": URL + "/screen"},
        operator=True,
        expected=409,
    )
    require(
        not Path("/var/lib/clientflow-bootstrap/pending-approved-bundle.tar").exists(),
        "Cache not retired",
    )


def identities():
    result = {}
    for name in AGENTS:
        row = json.loads(
            Path("/etc/clientflow/credentials", name + ".json").read_bytes()
        )
        require(
            row["domain"] == name
            and row["backend_url"] == URL
            and row["client_id"] == 1,
            "Unexpected client",
        )
        result[name] = {
            k: row[k] for k in ("client_id", "credential_id", "domain", "client_secret")
        }
    require(len({v["credential_id"] for v in result.values()}) == 6, "Duplicate domain")
    return result


def approval_ready():
    return (
        "/api/client-auth/approval-readiness 200"
        in (DATA / "events").read_text().splitlines()
    )


def verify_credentials(approved):
    for name, row in identities().items():
        route = {"remote_desktop": "remote-desktop", "terminal": "terminal"}.get(
            name, "client"
        )
        token = api(
            "/api/" + route + "-auth/token", row, expected=200 if approved else 401
        )
        if approved:
            require(
                token["client_id"] == 1
                and token["credential_id"] == row["credential_id"]
                and token["domain"] == name
                and token["access_token"],
                "Mixed domain proof",
            )


def display_proof(events, boot):
    return {boot + " /screen", boot + " /api/display-agent/clients/1/calendar"} <= set(
        events.splitlines()
    )


def verify_handoff(payload, previous, current):
    require(
        previous != current
        and payload["pre_reboot_boot_id"] == previous
        and payload["accepted_boot_id"] == current
        and payload["status"] == "accepted"
        and payload["kiosk_lockdown_status"] == "applied"
        and payload["browser_boot_countdown_seconds"] == 10
        and all(payload[k] is True for k in ACCEPT),
        "Incomplete post-reboot acceptance",
    )


def run(req, phase, boot, emit):
    from clientflow_release import transaction as tx
    from scripts import clientflow_lab_seat as seat

    if phase == "prepare":
        enroll(req)
        state = json.loads(INSTALL.read_bytes())
        require(state["preclaim_boot_id"] == boot, "Preclaim changed boot")
        initial = dict(
            boot=boot,
            identity=fingerprint(identities()),
            install_id=state["install_id"],
        )
        (ROOT / "initial.json").write_text(json.dumps(initial))
        os.sync()
        emit(req, "installed", identity=initial["identity"])
        command("systemctl", "--no-block", "reboot")
        return
    initial = json.loads((ROOT / "initial.json").read_bytes())
    state = json.loads(INSTALL.read_bytes())
    require(
        initial["identity"] == fingerprint(identities())
        and initial["install_id"] == state["install_id"]
        and initial["boot"] != boot,
        "Registration changed",
    )
    # The in-memory bridge does not survive a reboot. Restore its isolated
    # carrier only after the guest boundary has reverified loopback-only I/O.
    network()
    mark("wait_api")
    wait_for(lambda: api("/health")["status"] == "ok", 180)
    if phase == "recovery":
        mark("wait_gdm")
        wait_for(approval_ready, 180)
        require(
            command("systemctl", "is-active", "display-manager").strip() == "active"
            and not os.path.lexists("/opt/clientflow/active"),
            "Expected pending GDM session",
        )
        mark("pending_domains")
        verify_credentials(False)
        mark("approve")
        api(
            "/api/clients/1/approve",
            {"organization_id": 1, "kiosk_url": URL + "/screen"},
            operator=True,
        )
        (ROOT / "before.json").write_text(json.dumps(dict(boot=boot)))
        os.sync()
        emit(req, "approved", identity=initial["identity"])
        mark("wait_automatic_reboot")
        time.sleep(320)
        raise TimeoutError("Activation did not reboot")
    previous = json.loads((ROOT / "before.json").read_bytes())["boot"]
    mark("final_acceptance")
    observed = set()

    def accepted_on_boot():
        runtime = Path("/var/lib/clientflow/display-runtime/runtime-status.json")
        if runtime.is_file():
            try:
                status = json.loads(runtime.read_bytes())
                for tag in browser_tags(status):
                    if tag not in observed:
                        mark("browser_" + tag)
                        observed.add(tag)
            except (OSError, ValueError):
                pass
        return json.loads(HANDOFF.read_bytes())["status"] == "accepted"

    wait_for(accepted_on_boot, 270)
    accepted = json.loads(HANDOFF.read_bytes())
    verify_handoff(accepted, previous, boot)
    mark("display_proof")
    wait_for(lambda: display_proof((DATA / "display-events").read_text(), boot), 90)
    verify_credentials(True)
    mark("confirm_handoff")
    state = json.loads(INSTALL.read_bytes())
    require(
        state["status"] == "activated"
        and "credential_seed_b64" not in state
        and state["activated_release_id"] == PR_ID
        and tx.install_coordinator.snapshot() is None
        and not (BOOTSTRAP / "clientflow-fresh-install").exists(),
        "Bootstrap not retired",
    )
    try:
        pwd.getpwnam("cfoperator")
    except KeyError:
        pass
    else:
        raise RuntimeError("Temporary account retained")
    layout = tx.Layout()
    tx._health_check(layout, PR_ID, timeout=60)
    unit_scope(tx, layout.releases / PR_ID)
    seat.verify_gui(layout.releases / PR_ID)
    emit(
        req,
        "verified_reboot",
        identity=initial["identity"],
        handoff=fingerprint(accepted),
        state=fingerprint(tx.load_state(layout)),
    )
    command("systemctl", "--no-block", "poweroff")


def collect(req, frames):
    start, media, pending, second, approved, final, accepted = frames
    require(
        set(start) == set(second) == set(final) == {"boot"}
        and media == {}
        and pending == approved
        and set(pending) == {"identity"}
        and set(accepted) == {"identity", "handoff", "state"}
        and accepted["identity"] == pending["identity"],
        "Changed registration",
    )
    return dict(
        request_sha256=fingerprint(req),
        boot=start["boot"],
        approval_boot=second["boot"],
        reboot=final["boot"],
        **accepted,
    )


def validate(req, proof, seen, denials):
    import uuid

    boots = ("boot", "approval_boot", "reboot")
    ids = {proof.get(k) for k in boots}
    digests = {"identity", "handoff", "state"}
    require(
        set(proof) == {*boots, *digests, "request_sha256"}
        and proof["request_sha256"] == fingerprint(req)
        and all(re.fullmatch("[a-f0-9]{64}", proof[k]) for k in digests)
        and all(str(uuid.UUID(proof[k])) == proof[k] for k in boots)
        and len(ids | {req["nonce"], req["uuid"]}) == 5
        and not seen.intersection({*ids, req["nonce"], req["uuid"]}),
        "Invalid customer proof",
    )
    seen.update([*ids, req["nonce"], req["uuid"]])
    return dict(request=req, proof=proof, **SUCCESS, **denials)


def browser_tags(status):
    tags = []
    for name in ("state", "internet_access", "step"):
        tag = status.get(name)
        if tag in (
            "stopped",
            "failed",
            "waiting_internet",
            "starting",
            "running",
            "countdown",
            "offline",
            "online",
            "checking",
            "waiting_session",
            "update_maintenance",
            "start_chrome",
            "chrome_closed_manual",
            "chrome_closed_programmatically",
        ):
            tags.append(tag)
    for reason in (
        "early_protection_failed",
        "kiosk-navigation",
        "launch identity",
        "Running Chrome",
        "DevTools",
        "installed version",
        "Connection refused",
        "timed out",
        "Permission denied",
        "Handshake",
        "denied",
        "refused",
        "browser_exited",
        "Wayland",
        "Chrome-profilen",
        "not match",
        "not found",
    ):
        if reason in str(status.get("error")):
            tags.append(reason.replace(" ", "_").replace("-", "_"))
    return tags


def diagnostics():
    # Keep logs private even on setup failure. Emit only fixed tags and source locations.
    for path in ("events", "display-events"):
        if (DATA / path).is_file():
            observed = (DATA / path).read_text()
            for item in ("/screen", "/calendar", " 404", " 409", " 500"):
                if item in observed:
                    mark("seen_" + item[1:])
    for name in (
        "NetworkManager",
        "cf-lab-api",
        "gdm",
        "clientflow-first-activation",
        "clientflow-preactivation-gui",
        "clientflow-post-final-reboot-acceptance",
        "clientflow-display-agent",
        "clientflow-display-runtime",
        "clientflow-kiosk-lockdown-broker",
    ):
        try:
            status = command(
                "systemctl", "show", name, "-p", "ActiveState", "--value"
            ).strip()
            if status in {"activating", "inactive", "failed", "active", "deactivating"}:
                mark(name.replace("-", "_") + "_" + status)
            logs = command(
                "journalctl", "-b", "--no-pager", "-o", "cat", "-n", "90", "-u", name
            )
            for rc in sorted(set(re.findall(r"net_error (-[0-9]{1,4})\b", logs)))[:8]:
                mark("chrome_net_error_" + rc[1:])
            for tag in (
                "DevTools listening",
                "ERR_NAME_NOT_RESOLVED",
                "handshake failed",
                "Unable to load",
                "Failed to parse",
                "NSS",
                "browser_start_retry",
                "unmanaged",
                "unavailable",
                "carrier",
                "not compatible",
                "Traceback",
                "ModuleNotFoundError",
                "Permission denied",
                "no such table",
                "No such file",
                "Wayland",
                "activation",
                "token",
                "Exception",
                "readiness",
                "session",
                "Lockdown",
                "lockdown",
                "D-Bus",
                "Browser",
                "Nautilus",
                "kiosk-URL",
                "Chrome",
                "approval",
                "configuration",
                "SSL",
                "systemctl",
                "Failed to",
                "timed out",
                "TimeoutError",
                "FileManager1",
                "canonical Chrome",
                "SSL handshake",
                "ERR_CERT",
                "ikke identitetsverificeres",
                "Chrome-version",
                "DevTools",
                "Browser Guard",
                "ikke verificeret running",
                "Browser boot-marker",
                "Kritiske ClientFlow",
                "ikke complete",
                "ikke observeret aktiv",
                "kiosk-side matcher",
                "cookie-mode",
                "fejl er observeret",
                "ikke aktiv på seat0",
                "ikke verificeret applied",
                "Approved-status",
            ):
                if tag in logs:
                    mark(re.sub("[^a-zA-Z0-9]", "_", tag))
            for path, num in re.findall(
                r'File "[^"]*/([a-z0-9_-]+)(?:\.py)?", line (\d+)', logs
            )[-5:]:
                mark(path.replace("-", "_") + "_" + num)
            for module in re.findall(r"No module named '([a-zA-Z0-9_.]+)'", logs)[-2:]:
                mark("missing_" + module.replace(".", "_"))
        except (OSError, subprocess.SubprocessError):
            mark("journal_unavailable")
