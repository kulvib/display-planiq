"""Domain VM receipts are isolated from both archive and desktop qualification."""

from pathlib import Path
import json
import shutil
import ssl
import urllib.error
import urllib.request
import uuid

import pytest

from scripts import clientflow_lab_domains as domains
from scripts import clientflow_lab_reboot as lab
from clientflow_release import transaction as tx


def service_request():
    source = lab.matrix().target
    target = dict(
        source,
        target_release_id=domains.PR_ID,
        target_release_sequence=1274,
        target_version="1.4.24",
        release_approval_reference="CI-TEST-ONLY/PR/" + domains.PR_ID,
        source_commit="0" * 40,
        bundle_sha256="b" * 64,
        release_candidate_sha256="c" * 64,
    )
    return dict(
        protocol=domains.PROTOCOL,
        nonce="1" * 64,
        uuid=str(uuid.uuid4()),
        edge=dict(source=source, target=target),
        preparation="domain_services",
        image_sha256=lab.SHA,
        kit_sha256="2" * 64,
        graphics_sha256="3" * 64,
    )


def test_separate_proof(promoted_1273):
    req = service_request()
    proof = dict(
        request_sha256=lab.fingerprint(req),
        boot=str(uuid.uuid4()),
        reboot=str(uuid.uuid4()),
        recovery_boot=str(uuid.uuid4()),
        **{key: "f" * 64 for key in domains.FIELDS},
    )
    with pytest.raises(ValueError):
        lab.validate(proof, req, set())
    proof["gui_sha256"] = domains.gui_binding(req)
    seen = set()
    case = lab.validate(proof, req, seen)
    assert case["registered_gui_sequences"] == [1273, 1274, 1274, 1273, 1274, 1274]
    assert case["domain_agents"] == 6 and case["required_sockets"] == 13
    assert case["approval_token_grants"] == 1
    assert not any(
        case[k]
        for k in (
            *lab.DENIALS,
            "desktop_verified",
            "activation_verified",
            "runtime_token_grants",
            "canonical_build",
        )
    )
    with pytest.raises(ValueError):
        lab.validate(proof, req, seen)
    with pytest.raises(ValueError):
        lab.vm.validate_request(req)
    for field in domains.FIELDS:
        with pytest.raises(ValueError):
            lab.validate({k: v for k, v in proof.items() if k != field}, req, set())
    for change in (
        dict(protocol=lab.PROTOCOL),
        dict(graphics_sha256=""),
        dict(preparation="native"),
        dict(edge=dict(req["edge"], source=lab.matrix().edge(lab.sources(lab.matrix(), 1)[0])["source"])),
        dict(
            edge=dict(
                req["edge"], target=dict(req["edge"]["target"], release_approval_reference="production")
            )
        ),
    ):
        with pytest.raises(ValueError):
            lab.check_request(dict(req, **change))


def test_units(tmp_path):
    source = Path(__file__).resolve().parents[2] / "client/systemd"
    units = tmp_path / "client-runtime/systemd"
    shutil.copytree(source, units)
    assert len(domains.unit_scope(tx, tmp_path)) == 27
    next(units.glob("*.socket")).unlink()
    with pytest.raises(ValueError):
        domains.unit_scope(tx, tmp_path)


def test_all_six_credentials_over_tls(tmp_path, promoted_1273):
    src = lab.matrix().target
    manifest = dict(
        release_id=src["target_release_id"],
        version=src["target_version"],
        release_sequence=1273,
        release_approval=dict(
            reference=src["release_approval_reference"], candidate_sha256=src["release_candidate_sha256"]
        ),
        source=dict(commit=src["source_commit"]),
    )
    etc = tmp_path / "etc"
    url, expected = domains.enroll(tmp_path, etc, src, manifest)
    assert domains.credentials(tmp_path, etc) == (url, expected)
    assert set(expected) == set(domains.AGENTS)
    tls = ssl.create_default_context(cafile=str(tmp_path / "ca.pem"))
    with domains.listener(tmp_path, url, expected) as events:
        for domain, row in expected.items():
            kind = {"remote_desktop": "remote-desktop", "terminal": "terminal"}.get(domain, "client")
            path = f"/api/{kind}-auth/token"
            assert not domains.matches(path, dict(row, client_secret="incorrect"), expected)
            assert not domains.matches("/different", row, expected)
            with pytest.raises(urllib.error.HTTPError) as err:
                urllib.request.urlopen(url + path, json.dumps(row).encode(), timeout=5, context=tls)
            assert err.value.code == 503 and events[domain].is_set()


def test_server_preparation_rejects_mixed_inputs_before_reading_media(tmp_path, candidate_1274_repo):
    from scripts import clientflow_lab_candidate as preview

    source = service_request()["edge"]["target"]
    ref = preview.contract.general_candidate(candidate_1274_repo)[2][lab.matrix().target_id]
    for wrong in [dict(ref, downloaded_bytes_verified=False), dict(ref, snapshot=source)]:
        with pytest.raises(ValueError):
            preview.server_preparation(tmp_path / "absent.tar", wrong, source)
    with pytest.raises(ValueError):
        preview.server_preparation(tmp_path / "absent.tar", ref, lab.matrix().target)


def test_partial_unit_success_is_insufficient(monkeypatch):
    states = iter(["active\n", "inactive\n"])
    monkeypatch.setattr(domains, "command", lambda *args: next(states))
    with pytest.raises(ValueError, match="Inactive unit"):
        domains.observe(["a.service", "b.service"], {})
    assert "inactive_b_service" in domains.STEPS


def test_packaged_gui_requires_recent_matching_contact(tmp_path):
    import ast

    gui = Path(__file__).resolve().parents[2] / "client/libexec/local-gui"
    tree = ast.parse(gui.read_text())
    tree.body = [
        f
        for f in tree.body
        if isinstance(f, ast.FunctionDef)
        and f.name in {"_backend_sync_display", "_read_json", "_format_age"}
    ]
    path = tmp_path / "success"
    scope = dict(
        Path=Path,
        Any=object,
        STATUS_SYNC_PATH=path,
        BACKEND_SYNC_WARN_SECONDS=45,
        BACKEND_SYNC_FAILED_SECONDS=120,
        COLOR_RED="red",
        COLOR_ORANGE="orange",
        COLOR_GREEN="green",
        json=json,
    )
    exec(compile(tree, str(gui), "exec"), scope)

    def sync(state="active"):
        return scope["_backend_sync_display"](service_state=state, client_id="42", now=1000)

    assert sync() == ("Afventer sync", "orange", False)
    good = dict(schema_version=1, client_id=42, updated_at=955)
    path.write_text(json.dumps(good))
    assert sync()[1:] == ("green", True)
    for service in ("failed", "inactive", "activating", "unknown"):
        assert not sync(service)[2]
    for patch in [
        dict(client_id=43),
        dict(client_id="42"),
        dict(schema_version=True),
        *(dict(updated_at=v) for v in [954.99, 880, 1001, None, "999", True, float("nan")]),
    ]:
        path.write_text(json.dumps(dict(good, **patch)))
        assert sync()[1] != "green" and not sync()[2]


def test_media_inventory_rejects_replacements_and_unsafe_paths(tmp_path):
    from scripts.clientflow_lab_graphics import inventory, root_extent

    table = dict(label="gpt", unit="sectors", sectorsize=512, partitions=[dict(start=2048, size=6000000)])
    assert root_extent(table) == (1048576, 3072000000)
    for change in (dict(label="dos"), dict(partitions=[]), dict(partitions=table["partitions"] * 2)):
        with pytest.raises(ValueError):
            root_extent(dict(table, **change))
    with pytest.raises(ValueError):
        inventory(tmp_path)
    deb = tmp_path / "0000.deb"
    deb.write_bytes(b"first")
    prior = inventory(tmp_path)
    deb.write_bytes(b"second")
    assert inventory(tmp_path) != prior
    (tmp_path / "0001.deb").symlink_to(deb)
    with pytest.raises(ValueError):
        inventory(tmp_path)


def test_closed_release_review_rejects_unexpected_approval(monkeypatch, candidate_1274_repo):
    from scripts import review_clientflow_lab
    monkeypatch.setattr(review_clientflow_lab, "ROOT", candidate_1274_repo)
    from scripts.review_clientflow_lab import release_review
    from service1 import clientflow_rollback_pair_policy as approvals

    review = release_review(lab.matrix())
    assert len(review["retained"]) == 3 and review["production_approved"] is False
    monkeypatch.setattr(approvals, "REVIEWED_SERVER_PAIRS", frozenset({"unexpected"}))
    with pytest.raises(ValueError):
        release_review(lab.matrix())


def test_desktop_media_includes_full_platform_dependencies():
    from scripts.clientflow_lab_graphics import platform_packages

    packages = platform_packages(b"Package: systemd-timesyncd\n")
    assert set(packages) >= {"gnome-shell", "gstreamer1.0-pipewire", "rfkill", "gir1.2-gtk-4.0"}
    assert "chrony" not in packages and "chrony" in platform_packages(b"")


def test_real_seat_and_three_distinct_boot_receipts(tmp_path, promoted_1273):
    from scripts.clientflow_lab_seat import check_session, session_unit

    session = dict(
        Name="clientflow-kiosk",
        Seat="seat0",
        Class="user",
        State="active",
        Type="wayland",
        Remote="no",
        Active="yes",
        LockedHint="no",
    )
    check_session(session)
    for k in session:
        with pytest.raises(ValueError):
            check_session(dict(session, **{k: "wrong"}))
    assert "PAMName=cf-lab-wayland" in session_unit(1001, "--no-x11")
    with pytest.raises(ValueError):
        session_unit(0, "")
    req = service_request()
    proof = dict.fromkeys(domains.FIELDS, "a" * 64)
    proof["gui_sha256"] = domains.gui_binding(req)
    initial = dict(proof, state_sha256="b" * 64)
    boots = [dict(boot=str(uuid.uuid4())) for _ in range(3)]
    frames = [boots[0], {}, initial, boots[1], proof, boots[2], proof]

    def read(items):
        path = tmp_path / "report"
        path.write_text(
            "".join(
                json.dumps(dict(stage=name, request_sha256=lab.fingerprint(req), **data)) + "\n"
                for name, data in zip(lab.stages(req), items)
            )
        )
        result = lab.read_progress(path, req, complete=True)
        return lab.validate(result, req, set())

    assert read(frames)["required_services"] == 14
    for i, bad in [(2, proof), (2, dict(initial, seal="c" * 64)), (3, boots[2]), (5, boots[0])]:
        with pytest.raises(ValueError):
            read([*frames[:i], bad, *frames[i + 1 :]])


def test_archive_delivery_cannot_change_client_or_replay():
    from scripts.tests.test_clientflow_lab_reboot import request

    plan = lab.matrix()
    req = request(plan, lab.sources(plan, 0)[0])
    row = dict(
        commit="f" * 40,
        operation=req["uuid"],
        edge_sha256=lab.fingerprint(req["edge"]),
        credential_sha256="e" * 64,
        successful_downloads=1,
        replay_status=403,
    )
    lab.check_request(dict(req, delivery=row))
    for patch in (
        dict(operation=str(uuid.uuid4())),
        dict(successful_downloads=True),
        dict(edge_sha256="d" * 64),
        dict(replay_status=200),
        dict(commit="bad"),
    ):
        with pytest.raises(ValueError):
            lab.check_request(dict(req, delivery=dict(row, **patch)))
