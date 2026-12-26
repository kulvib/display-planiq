"""One registered systemd installation beside the unprivileged archive replay.

Use the reviewed transaction implementation with the actual released bundles.
The historical transport and interrupt/retry tests remain independent.
"""

import hmac
import json
from pathlib import Path
import subprocess
import threading
import time
import re
import uuid

from scripts import clientflow_lab_domains as domains
from scripts.clientflow_legacy_preparation import match
from service1.clientflow_distribution import matrix
from service1.clientflow_distribution_route import registered_path, select_transition
from service1.clientflow_managed_release_registry import require
from service1.clientflow_rotation_planning import fingerprint

PROTOCOL = "clientflow-registered-archive-v1"
FIELDS = {"service_identity", "service_history", "service_state", "service_graph", "service_plan"}
ROOT = domains.ROOT
HISTORY = ROOT / "registered-history.json"


def sockets(sequence):
    require(
        type(sequence) is int and 1250 <= sequence <= 1274 and sequence != 1253,
        "Unknown systemd inventory",
    )
    return 10 + sum(sequence >= boundary for boundary in (1260, 1262, 1266))


def stops(req):
    return registered_path(matrix(), req["edge"]["source"]["target_release_id"])


def schedule(req):
    route = stops(req)
    return [
        dict(
            sequence=row["target_release_sequence"],
            services=14,
            sockets=sockets(row["target_release_sequence"]),
            agents=6,
            legacy_status=int(row["target_release_sequence"] < 1256),
        )
        for row in [*route, route[-1]]
    ]


def binding(req):
    return fingerprint(dict(request=fingerprint(req), route=stops(req), observations=schedule(req)))


def check(req):
    meta = req["service_route"]
    route = stops(req)
    ops = meta["operations"]
    require(
        set(meta) == {"commit", "operations"}
        and re.fullmatch("[0-9a-f]{40}", meta["commit"])
        and type(ops) is list
        and len(set(ops)) == len(ops) == len(route) - 1
        and all(str(uuid.UUID(op)) == op and op != req["uuid"] for op in ops)
        and (("delivery" in req) == (len(route) == 3))
        and ("delivery" not in req or meta["commit"] == req["delivery"]["commit"]),
        "Wrong registered path",
    )


class LegacyStatus:
    """One disposable HTTPS PUT for each historical blocking RD startup.

    Releases before 1256 report online before starting their retry loop.
    No token is valid on a control channel or another release. Even inside
    this guest, only the exact, unconsumed token can acknowledge a status.
    """

    def __init__(self, path, active=Path("/opt/clientflow/active")):
        self.active = active
        self.pending = [
            row["target_release_id"] for row in path if row["target_release_sequence"] < 1256
        ]
        self.received = []
        self.lock = threading.Lock()
        self.token = None
        self.until = 0

    def issue(self, credential_id):
        from scripts.clientflow_lab_install import ISSUER

        with self.lock:
            if (
                not self.pending
                or self.token
                or self.active.resolve(strict=True).name != self.pending[0]
            ):
                return None
            now = int(time.time())
            domain = "remote_desktop"
            common = dict(
                client_id=424242,
                credential_id=credential_id,
                domain=domain,
                scope="clientflow:" + domain,
                token_version=1,
            )
            audience = "clientflow-domain:" + domain
            self.until = now + 20
            claims = dict(
                common,
                iss=ISSUER,
                aud=audience,
                sub=f"client:424242:{credential_id}",
                iat=now,
                nbf=now,
                exp=self.until,
                principal="client_domain",
                jti=str(uuid.uuid4()),
            )
            # Use the verified release's JWT library. No persistent signing key.
            self.token = subprocess.check_output(
                [
                    str(self.active / "runtime/bin/python"),
                    "-IB",
                    "-c",
                    "import json,jwt,secrets,sys; print(jwt.encode(json.load(sys.stdin),secrets.token_bytes(32),algorithm='HS256'))",
                ],
                input=json.dumps(claims),
                text=True,
                timeout=5,
            ).strip()
            return dict(
                common, issuer=ISSUER, audience=audience, access_token=self.token, token_type="bearer"
            )

    def accept(self, route, auth, body):
        with self.lock:
            require(
                route == "/api/remote-desktop-agent/clients/424242/status"
                and self.token
                and time.time() < self.until
                and hmac.compare_digest(auth, "Bearer " + self.token)
                and self.active.resolve(strict=True).name == self.pending[0]
                and body["boot_id"] == Path("/proc/sys/kernel/random/boot_id").read_text().strip()
                and body["schema_version"] == 1
                and body["observed_state"] == "online"
                and isinstance(body["status_payload"], dict),
                "Wrong legacy startup status",
            )
            self.token = None
            self.received.append(self.pending.pop(0))


def observe(req, phase):
    from clientflow_release import accounts, cli, transaction as tx
    from scripts import clientflow_lab_seat as seat, clientflow_distribution_guest as graph
    from scripts import clientflow_lab_graphics as graphics
    from scripts import clientflow_lab_guest as guest
    import secrets

    require(
        req["protocol"] == PROTOCOL and phase in ("prepare", "rebooted") and guest.boundary() == req,
        "Wrong registered guest",
    )
    path = stops(req)
    source = path[0]
    sid = source["target_release_id"]
    layout = tx.Layout()
    first = phase == "prepare"
    mark = domains.mark
    if first:
        graphics.provision(req["graphics_sha256"], mark)
        mark("registered_accounts")
        accounts.provision_human_accounts(
            prompt_admin_password=False, admin_password=secrets.token_urlsafe(32)
        )
        for directory in (layout.install_root, layout.state_root.parent):
            directory.mkdir()
            directory.chmod(0o755)
        mark("registered_stage_source")
        require(
            tx.stage_bundle(
                ROOT / "source.tar",
                release_id=sid,
                install_mode="fresh_install",
                expected_bundle_sha256=source["bundle_sha256"],
            )["status"]
            == "staged",
            "Existing source",
        )
        release = layout.releases / sid
        manifest = tx.load_secure_json(
            release / "release-manifest.json", max_bytes=8 * 1024 * 1024, forbidden_mode_bits=0o022
        )
        mark("registered_enroll")
        issued = domains.enroll(ROOT, domains.ETC, source, manifest)
        require(issued == domains.credentials(ROOT, domains.ETC), "Changed claim")
        cli._write_public_client_metadata(
            layout, client_id=424242, client_name="Disposable services", locality=None
        )
        cli._copy_install_configuration(layout, sid, ca_file=None, kiosk_user=cli.KIOSK_USER)
        cli._persist_updater_tls_ca(layout, str(ROOT / "ca.pem"))
        mark("registered_definitions")
        tx.install_staged_definitions(sid, kiosk_user=cli.KIOSK_USER, client_id=424242)
        tx.install_stable_updater_host(sid)
        cli._validate_stable_updater_install(layout, sid)
    accounts.validate_human_accounts()
    url, expected = domains.credentials(ROOT, domains.ETC)
    approval = [200] if first else []
    history = [] if first else json.loads(HISTORY.read_bytes())
    require(len(history) == (0 if first else len(path)), "Incomplete registered history")

    def registration():
        current = domains.credentials(ROOT, domains.ETC)
        require(current == (url, expected), "Changed domain identity")
        return fingerprint(
            dict(
                identity=graph.identity(),
                domains=current,
                update=tx.load_secure_json(
                    domains.ETC / "update/credential.json", forbidden_mode_bits=0o077
                ),
            )
        )

    identity = registration()
    startup = LegacyStatus(path if first else [])
    with domains.listener(ROOT, url, expected, approval=approval, startup=startup) as events:
        seat.setup(first)

        def verify(index):
            snap = path[index]
            rid = snap["target_release_id"]
            count = sockets(snap["target_release_sequence"])
            mark("registered_health_" + str(snap["target_release_sequence"]))
            release = layout.releases / rid
            units = domains.unit_scope(tx, release, socket_count=count)
            tx._health_check(layout, rid, timeout=150)
            invocations = domains.observe(units, events, socket_count=count)
            require(
                startup.received
                == (
                    [
                        row["target_release_id"]
                        for row in path[: index + 1]
                        if row["target_release_sequence"] < 1256
                    ]
                    if first
                    else []
                ),
                "Missing legacy startup status",
            )
            seat.verify_gui(release)
            state = tx.load_state(layout)
            require(
                tx._read_active_release_id(layout) == state["active_release_id"] == rid
                and state["highest_release_sequence"] == snap["target_release_sequence"]
                and state["staged_release_id"] is state["activation_intent"] is None
                and set(state["installed"]) == {row["target_release_id"] for row in path[: index + 1]}
                and (not index or state["previous_release_id"] == path[index - 1]["target_release_id"])
                and identity == registration()
                and not approval,
                "Inconsistent registered state",
            )
            for row in path[: index + 1]:
                match(state["installed"][row["target_release_id"]], row)
            observed = graph.enrolled_graph(tx, layout, rid)
            require(
                not any(set(invocations.values()) & set(row["processes"]) for row in history),
                "Reused domain invocation",
            )
            if first:
                history.append(dict(graph=observed, processes=sorted(invocations.values())))
            else:
                require(history[-1]["graph"] == observed, "Unit graph changed at reboot")
            return state, observed

        if first:
            mark("registered_activate_source")
            result = tx.activate_release(
                sid,
                expected_release_approval_reference=source["release_approval_reference"],
                first_activation_authorizer=cli._prove_backend_client_approved,
            )
            require(result["status"] == "active", "Source not active")
            state, observed = verify(0)
            for i, operation in enumerate(req["service_route"]["operations"]):
                snap = select_transition(
                    matrix(),
                    sid,
                    path[i],
                    active=tx._read_active_release_id(layout),
                    highest=state["highest_release_sequence"],
                    staged=state["staged_release_id"],
                    busy=tx.install_coordinator.snapshot() is not None,
                    pending=state["activation_intent"] is not None,
                    permanent={rid: item["bundle_sha256"] for rid, item in state["installed"].items()},
                )
                rid = snap["target_release_id"]
                role = "target" if snap == path[-1] else "via"
                mark("registered_stage_" + role)
                owner = dict(owner="update_clientflow", operation_id=operation)
                tx.install_coordinator.claim(**owner)
                require(
                    tx.stage_bundle(
                        ROOT / (role + ".tar"),
                        release_id=rid,
                        expected_bundle_sha256=snap["bundle_sha256"],
                    )["status"]
                    == "staged",
                    "Not staged",
                )
                for event in events.values():
                    event.clear()
                mark("registered_activate_" + role)
                result = tx.activate_release(
                    rid,
                    expected_release_approval_reference=snap["release_approval_reference"],
                    expected_update_deployment_id=operation,
                )
                require(
                    result["status"] == "active"
                    and result["previous_release_id"] == path[i]["target_release_id"],
                    "Wrong active transition",
                )
                tx.install_coordinator.release(**owner)
                state, observed = verify(i + 1)
            with HISTORY.open("x") as f:
                json.dump(history, f)
        else:
            state, observed = verify(len(path) - 1)
        require(tx.install_coordinator.snapshot() is None, "Pending owner")
        return dict(
            service_identity=identity,
            service_history=fingerprint(history),
            service_state=fingerprint(state),
            service_graph=fingerprint(observed),
            service_plan=binding(req),
        )
