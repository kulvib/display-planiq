"""No production grant can be derived from a disposable customer rehearsal."""

import json
import uuid
from copy import deepcopy
import pytest
from scripts import clientflow_lab_customer as customer
from scripts import clientflow_lab_reboot as lab
from scripts import review_clientflow_lab as review
from scripts.tests.test_clientflow_lab_domains import service_request
from service1.clientflow_distribution_route import (
    retained_route,
    next_hop,
    INTERMEDIATE,
)


def test_full_customer_report(tmp_path, promoted_1273):
    req = dict(
        service_request(),
        protocol=customer.PROTOCOL,
        preparation="customer",
        api_sha256="a" * 64,
    )
    boots = [str(uuid.uuid4()) for _ in range(3)]
    ident = dict(identity="d" * 64)
    frames = [
        dict(boot=boots[0]),
        {},
        ident,
        dict(boot=boots[1]),
        ident,
        dict(boot=boots[2]),
        dict(ident, state="b" * 64, handoff="c" * 64),
    ]
    path = tmp_path / "proof"

    def read(items):
        path.write_text(
            "".join(
                json.dumps(dict(item, request_sha256=lab.fingerprint(req), stage=stage))
                + "\n"
                for stage, item in zip(customer.STAGES, items)
            )
        )
        return lab.read_progress(path, req, complete=True)

    data = read(frames)
    seen = set()
    case = lab.validate(data, req, seen)
    assert case["final_status"] == "accepted" and not any(case[k] for k in lab.DENIALS)
    assert set(boots) <= seen
    with pytest.raises(ValueError):
        lab.validate(data, req, seen)
    for change in (
        dict(approval_boot=boots[0]),
        dict(approval_boot=boots[2]),
        dict(state="bad"),
        dict(deployment_authorized=True),
    ):
        with pytest.raises(ValueError):
            lab.validate(dict(data, **change), req, set())
    for change in (
        dict(api_sha256="b" * 64),
        dict(protocol=lab.PROTOCOL),
        dict(preparation="domain_services"),
    ):
        with pytest.raises(ValueError):
            lab.validate(data, dict(req, **change), set())
    for index in (2, 4, 6):
        bad = deepcopy(frames)
        bad[index] = dict(bad[index], identity="9" * 64)
        with pytest.raises(ValueError):
            read(bad)
    with pytest.raises(ValueError):
        read(frames[:-1])


def test_handoff_requires_each_real_gate_and_both_boot_ids():
    old, now = (str(uuid.uuid4()) for _ in range(2))
    state = dict(
        pre_reboot_boot_id=old,
        accepted_boot_id=now,
        status="accepted",
        kiosk_lockdown_status="applied",
        browser_boot_countdown_seconds=10,
        **dict.fromkeys(customer.ACCEPT, True),
    )
    customer.verify_handoff(state, old, now)
    for change in [
        dict(status="pending"),
        dict(browser_boot_countdown_seconds=9),
        dict(accepted_boot_id=old),
        *[{k: 1} for k in customer.ACCEPT],
    ]:
        with pytest.raises(ValueError):
            customer.verify_handoff(dict(state, **change), old, now)


def test_retained_route_requires_exact_identity_and_two_separate_hops():
    plan = lab.matrix()
    total = 0
    for sid, source in plan.sources.items():
        if lab.vm.preparation(plan, sid) != lab.vm.ASSISTED:
            with pytest.raises(ValueError):
                retained_route(plan, sid)
            continue
        total += 1
        route = retained_route(plan, sid)
        for previous, expected in [
            (source, plan.sources[INTERMEDIATE]),
            (plan.sources[INTERMEDIATE], plan.target),
        ]:
            args = dict(
                active=previous["target_release_id"],
                highest=previous["target_release_sequence"],
                staged=None,
                busy=False,
            )
            assert next_hop(route, previous, **args) == expected
            for change in [
                dict(busy=True),
                dict(busy=0),
                dict(staged=sid),
                dict(highest=1273),
                dict(active=plan.target_id),
            ]:
                with pytest.raises(ValueError):
                    next_hop(route, previous, **dict(args, **change))
            with pytest.raises(ValueError):
                next_hop(route, dict(previous, bundle_sha256="0" * 64), **args)
            with pytest.raises(ValueError):
                next_hop(dict(route, via=plan.target), previous, **args)
    assert total == 4


def test_candidate_rotation_preserves_bridge_and_recovery_without_grants(candidate_1274_repo):
    _, _, refs = review.preview.contract.general_candidate(candidate_1274_repo)
    proposal = review.rotation(lab.matrix(), service_request()["edge"]["target"], refs)
    assert (
        proposal["release_slots"] == len(set(proposal["pr_candidate_inventory"])) == 3
    )
    assert {INTERMEDIATE, review.SERVER, review.TOP} == set(
        proposal["pr_candidate_inventory"]
    )
    assert not any(
        proposal[k]
        for k in (
            "rollback_authorized",
            "deletion_authorized",
            "publication_authorized",
        )
    )
    assert set(proposal["candidate_pair_fingerprints"]) == {"server", "local"}


def test_disposable_server_chain_is_strict_and_bound_to_one_hostname(tmp_path):
    import ssl
    import socket
    import threading
    import subprocess

    ca = tmp_path / "test.crt"
    customer.certificates(tmp_path, ca)
    assert not (tmp_path / "ca.key").exists()
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(tmp_path / "tls.crt", tmp_path / "tls.key")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        sock.settimeout(8)

        def peer():
            conn, _ = sock.accept()
            with server.wrap_socket(conn, server_side=True) as tls:
                tls.sendall(b"ok")

        thread = threading.Thread(target=peer, daemon=True)
        thread.start()
        client = ssl.create_default_context(cafile=str(ca))
        client.verify_flags |= ssl.VERIFY_X509_STRICT
        with socket.create_connection(sock.getsockname(), timeout=8) as raw:
            with client.wrap_socket(raw, server_hostname=customer.HOST) as tls:
                assert tls.recv(2) == b"ok"
        thread.join(timeout=8)
        assert not thread.is_alive()
    with pytest.raises(subprocess.CalledProcessError):
        customer.command(
            "openssl",
            "verify",
            "-x509_strict",
            "-verify_hostname",
            "different.invalid",
            "-CAfile",
            str(ca),
            str(tmp_path / "tls.crt"),
        )


def test_coloured_installer_failure_does_not_log_authority(monkeypatch):
    lines = []
    monkeypatch.setattr(customer, "mark", lines.append)
    customer.terminal_diagnostics(
        b'File "\x1b[35m/private/host_bootstrap.py\x1b[0m", line 376\nHostBootstrapError: Host-bootstrap kommando fejlede (100): apt-get --with-new-pkgs upgrade\nCF-TEST-TEST-TEST'
    )
    assert all(
        tag in lines
        for tag in [
            "frame_host_bootstrap_376",
            "exit_100",
            "HostBootstrapError",
            "tty_upgrade",
        ]
    )
    assert "TEST" not in str(lines) and "private" not in str(lines)


def test_snapshot_install_is_exact_and_unambiguous():
    from scripts.clientflow_lab_graphics import snapshot_versions, package_diagnostics

    entry = (
        "Package: example-1.0+lib\nVersion: 1:3.2~rc-1ubuntu1.4\nArchitecture: amd64\n"
    )
    assert snapshot_versions(entry, 1) == {"example-1.0+lib": "1:3.2~rc-1ubuntu1.4"}
    for index in (
        entry + "\n" + entry,
        entry.replace("example", "--option"),
        entry.replace("1:3.2", "1: 3.2"),
    ):
        with pytest.raises(ValueError):
            snapshot_versions(index, 1)
    with pytest.raises(ValueError):
        snapshot_versions(entry, 2)
    tags = []
    package_diagnostics(
        b"1 downgraded, 0 to remove\nInst linux-image [old] (new)\n", tags.append
    )
    assert tags == ["plan_downgraded_1", "plan_to_remove_0", "Inst_linux_image"]


def test_private_guest_apt_configuration_drops_runner_variants(tmp_path):
    import os
    import shutil
    import subprocess
    from scripts.clientflow_lab_graphics import baseline_index

    if not shutil.which("apt-config"):
        pytest.skip("APT unavailable")
    runner = tmp_path / "host.conf"
    runner.write_text('APT::Architecture-Variants "amd64v3";\n')
    env = dict(os.environ, APT_CONFIG=str(runner))
    flags = baseline_index(tmp_path)
    output = subprocess.check_output(["apt-config", *flags, "dump"], env=env, text=True)
    assert 'APT::Architecture "amd64";' in output
    assert not any(
        "amd64v3" in row
        for row in output.splitlines()
        if row.startswith("APT::Architecture")
    )
    assert f'Dir::State::lists "{tmp_path}/lists";' in output
    assert 'Dir::Etc::sourcelist "/etc/apt/sources.list.d/ubuntu.sources";' in output
    assert 'APT::Update::Error-Mode "any";' in output
    assert "AllowInsecureRepositories" not in (tmp_path / "guest.conf").read_text()


def test_display_delivery_must_be_observed_on_acceptance_boot():
    screen = "b /screen"
    calendar = "b /api/display-agent/clients/1/calendar"
    assert customer.display_proof(screen + "\n" + calendar, "b")
    assert not customer.display_proof(screen + "\n" + calendar, "a")
    assert not customer.display_proof(
        screen + "\na /api/display-agent/clients/1/calendar", "b"
    )
    assert not customer.display_proof(calendar, "b")
    assert not customer.display_proof(screen, "b")


def test_browser_policy_permits_only_guest_hostname(tmp_path):
    import base64
    import ssl

    ca = tmp_path / "ca.crt"
    customer.certificates(tmp_path, ca)
    root = tmp_path / "policies/managed"
    customer.browser_ca(root, ca)
    path = root / "cf-disposable.json"
    assert path.stat().st_mode & 0o777 == 0o644
    assert json.loads(path.read_text()) == {
        "CACertificatesWithConstraints": [
            {
                "certificate": base64.b64encode(
                    ssl.PEM_cert_to_DER_cert(ca.read_text())
                ).decode(),
                "constraints": {"permitted_dns_names": [customer.HOST]},
            }
        ]
    }
    with pytest.raises(FileExistsError):
        customer.browser_ca(root, ca)


def test_browser_observations_never_export_raw_values():
    assert customer.browser_tags(
        {
            "state": "starting",
            "internet_access": "online",
            "error": "kiosk-navigation https://private.test/?s=secret",
            "step": "secret",
        }
    ) == ["starting", "online", "kiosk_navigation"]
