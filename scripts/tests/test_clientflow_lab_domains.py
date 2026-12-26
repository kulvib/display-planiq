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
    )


def test_separate_proof():
    req = service_request()
    proof = dict(
        request_sha256=lab.fingerprint(req),
        boot=str(uuid.uuid4()),
        reboot=str(uuid.uuid4()),
        **{key: "f" * 64 for key in domains.FIELDS},
    )
    seen = set()
    case = lab.validate(proof, req, seen)
    assert case["domain_agents"] == 6 and case["required_sockets"] == 13
    assert not any(
        case[k]
        for k in (
            *lab.DENIALS,
            "desktop_verified",
            "activation_verified",
            "token_grants",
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
    assert len(domains.unit_scope(tx, tmp_path)) == 19
    next(units.glob("*.socket")).unlink()
    with pytest.raises(ValueError):
        domains.unit_scope(tx, tmp_path)


def test_all_six_credentials_over_tls(tmp_path):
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


def test_server_preparation_rejects_mixed_inputs_before_reading_media(tmp_path):
    from scripts import clientflow_lab_candidate as preview

    source = service_request()["edge"]["target"]
    ref = preview.contract.general_candidate(preview.ROOT)[2][lab.matrix().target_id]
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
