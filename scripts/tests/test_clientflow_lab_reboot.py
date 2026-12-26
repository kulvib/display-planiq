"""Disposable archive tests have no live or enrolled-machine authority."""

import json
from pathlib import Path
import subprocess
import uuid

import pytest
import yaml

from scripts import clientflow_lab_reboot as lab
from scripts import clientflow_lab_guest as guest
from scripts import prepare_clientflow_distribution_lab as kit

ROOT = Path(__file__).resolve().parents[2]


def request(plan, sid):
    return dict(
        protocol=lab.PROTOCOL,
        nonce="1" * 64,
        uuid=str(uuid.uuid4()),
        edge=plan.edge(sid),
        preparation=lab.vm.preparation(plan, sid),
        image_sha256=lab.SHA,
        kit_sha256="2" * 64,
    )


def test_matrix_has_no_optional_or_duplicated_edges():
    plan = lab.matrix()
    groups = [lab.sources(plan, lane) for lane in range(lab.LANES)]
    assert [len(g) for g in groups] == {1273: [6, 6, 5, 5], 1274: [6, 6, 6, 5]}[plan.target["target_release_sequence"]]
    assert set(sum(groups, [])) == set(plan.sources)
    for group in groups:
        assert sum(lab.vm.preparation(plan, s) == lab.vm.ASSISTED for s in group) == 1
    for lane in (-1, True, 4):
        with pytest.raises(ValueError):
            lab.sources(plan, lane)


def test_guest_proof_cannot_be_substituted_or_promoted():
    plan = lab.matrix()
    req = request(plan, lab.sources(plan, 0)[0])
    data = dict(
        request_sha256=lab.fingerprint(req),
        boot=str(uuid.uuid4()),
        reboot=str(uuid.uuid4()),
        identity_sha256="3" * 64,
        approved_preparer_sha256=guest.bridge.checked_record(plan.target)["transaction_sha256"],
        state_sha256="4" * 64,
        seal="5" * 64,
    )
    seen = set()
    case = lab.validate(data, req, seen)
    assert case["preparation"] == lab.vm.ASSISTED and not any(case[k] for k in lab.DENIALS)
    with pytest.raises(ValueError):
        lab.validate(data, req, seen)
    with pytest.raises(ValueError):
        lab.vm.validate_request(req)
    for bad in [
        dict(seal=""),
        dict(approved_preparer_sha256="a" * 64),
        dict(boot=data["reboot"]),
        dict(request_sha256="0" * 64),
        dict(counts_as_live=True),
        dict(state_sha256=None),
    ]:
        with pytest.raises(ValueError):
            lab.validate(dict(data, **bad), req, set())
    for bad in [
        dict(image_sha256="f" * 64),
        dict(preparation="native_preparation"),
        dict(protocol=lab.vm.PROTOCOL),
        dict(edge=dict(req["edge"], policy_revision=0)),
    ]:
        with pytest.raises(ValueError):
            guest.check_request(dict(req, **bad))


def test_seed_and_disk_boundaries(tmp_path):
    plan = lab.matrix()
    req = request(plan, lab.sources(plan, 0)[-1])
    cmd = lab.command(tmp_path, req)
    assert cmd[cmd.index("-nic") + 1] == "none"
    assert cmd[cmd.index("-machine") + 1] == "q35,accel=kvm"
    assert cmd[cmd.index("-monitor") + 1] == "none"
    for role in ("cf-source", "cf-target", "cf-seed"):
        cmd = lab.vm.readonly_media(tmp_path / "probe", role)
        (drive,) = [item for item in cmd if "id=" + role + "," in item]
        assert "if=none" in drive and "serial=" not in drive
        assert f"virtio-blk-pci,drive={role},serial={role}" in cmd
        assert "readonly=on" in drive and "format=raw" in drive
    cmd = lab.command(tmp_path, req)
    assert sum("serial=cf-seed" in item for item in cmd) == 1
    assert not any(word in " ".join(cmd) for word in ("hostfwd", "-virtfs", "-netdev", "/opt/clientflow/"))
    assert kit.allowed("scripts/clientflow_lab_guest.py") and kit.allowed(
        "scripts/clientflow_lab_transaction.py"
    )
    assert not kit.allowed("scripts/clientflow_lab_reboot.py")
    assert not kit.allowed(".env")
    subprocess.run(["bash", "-n"], input=lab.USER_DATA.encode(), check=True)
    assert "sha256sum --check" in lab.USER_DATA and "ConditionVirtualization=kvm" in lab.USER_DATA


def test_reboot_job_limits_access_and_expense():
    workflow = yaml.safe_load((ROOT / ".github/workflows/clientflow-lab-reboot.yml").read_text())
    job = workflow["jobs"]["archive"]
    assert workflow["permissions"] == {"contents": "read", "actions": "read"}
    assert set(workflow["on"]) == {"pull_request", "workflow_dispatch"}
    assert job["runs-on"] == "ubuntu-26.04"
    assert "repository.visibility == 'public'" in job["if"]
    assert "pull_request.head.repo.full_name == github.repository" in job["if"]
    assert job["strategy"]["matrix"]["lane"] == list(range(lab.LANES))
    checkout, prepare, fetch, builder, candidate, replay = job["steps"]
    assert builder["if"] == candidate["if"] == "github.event_name == 'pull_request'"
    assert "env" not in candidate and "--require-hashes" in candidate["run"]
    assert "clientflow_lab_candidate.py" in candidate["run"] and "sudo" not in candidate["run"]
    assert not any("upload-artifact" in step.get("uses", "") for step in job["steps"])
    assert checkout["with"]["persist-credentials"] is False
    assert "test -c /dev/kvm" in prepare["run"]
    assert "env" not in replay and "env" not in prepare and set(fetch["env"]) == {"GH_TOKEN"}
    assert " inputs " in fetch["run"] and " replay " in replay["run"]
    assert "sudo" not in replay["run"] and "sudo" not in fetch["run"]


def test_capacity_is_rechecked_and_persistent_denials_are_specific(tmp_path, monkeypatch):
    conditions = iter([["kvm_unavailable"], []] + [["insufficient_available_memory"]] * 4)
    monkeypatch.setattr(lab.vm, "host_blockers", lambda: next(conditions))
    monkeypatch.setattr(lab.time, "sleep", lambda seconds: None)
    lab.require_host(tmp_path)
    with pytest.raises(RuntimeError, match="insufficient_available_memory"):
        lab.require_host(tmp_path)


def test_read_only_seed_pins_both_archives_and_never_takes_a_folder(tmp_path, monkeypatch):
    plan = lab.matrix()
    req = request(plan, lab.sources(plan, 0)[0])
    calls = []
    monkeypatch.setattr(lab.subprocess, "run", lambda cmd, **kw: calls.append(cmd))
    media = tmp_path / "archives"
    lab.make_seed(tmp_path, req, tmp_path / "kit.tar", media)
    (cmd,) = calls
    assert "-graft-points" in cmd and str(media) not in cmd
    for role in ("source", "target"):
        assert role + ".tar=" + str(media / (req["edge"][role]["target_release_id"] + ".tar")) in cmd
    assert "@SHA@" not in (tmp_path / "user-data").read_text()


def test_progress_is_bound_and_two_boot_records_must_match(tmp_path):
    plan = lab.matrix()
    req = request(plan, lab.sources(plan, 0)[0])
    path = tmp_path / "proof"
    proof = dict(identity_sha256="a" * 64, state_sha256="b" * 64, seal="c" * 64)
    proof["approved_preparer_sha256"] = guest.bridge.checked_record(plan.target)["transaction_sha256"]
    frames = [
        dict(request_sha256=lab.fingerprint(req), stage=name, **fields)
        for name, fields in zip(
            lab.PROGRESS, [dict(boot=str(uuid.uuid4())), {}, proof, dict(boot=str(uuid.uuid4())), proof]
        )
    ]

    def write(rows):
        path.write_text("".join(json.dumps(r) + "\n" for r in rows))

    write(frames)
    assert (
        lab.validate(lab.read_progress(path, req, complete=True), req, set())["proof"]["seal"]
        == proof["seal"]
    )
    for rows in [
        frames[:-1],
        frames[::-1],
        frames + [frames[-1]],
        frames[:-1] + [dict(frames[-1], seal="0" * 64)],
        [dict(frames[0], request_sha256="0" * 64)],
    ]:
        write(rows)
        with pytest.raises(ValueError):
            lab.read_progress(path, req, complete=True)
    write(frames[:2])
    with path.open("ab") as f:
        f.write(b'{"sta')
    assert len(lab.read_progress(path, req)) == 2
    with pytest.raises(ValueError):
        lab.read_progress(path, req, complete=True)


def test_only_latest_predecessor_carries_the_independent_clean_install():
    plan = lab.matrix()
    requests = [request(plan, sid) for sid in plan.sources]
    (req,) = [r for r in requests if "fresh_install_sha256" in guest.proof_fields(r)]
    assert req["edge"]["source"]["target_release_sequence"] == plan.target["target_release_sequence"] - 1
    data = dict(
        request_sha256=lab.fingerprint(req),
        boot=str(uuid.uuid4()),
        reboot=str(uuid.uuid4()),
        identity_sha256="3" * 64,
        state_sha256="4" * 64,
        seal="5" * 64,
    )
    with pytest.raises(ValueError):
        lab.validate(data, req, set())
    with pytest.raises(ValueError):
        lab.validate(dict(data, fresh_install_sha256=True), req, set())
    case = lab.validate(dict(data, fresh_install_sha256="6" * 64), req, set())
    assert not case["fresh_install_authorized"] and not case["enrolled_services_verified"]
    assert kit.allowed("scripts/clientflow_lab_install.py")


def test_pr_candidate_reuses_every_archive_once_including_current_target():
    from scripts import clientflow_lab_candidate as preview
    from scripts.clientflow_approved_direct import scope

    plan = lab.matrix()
    rows, _, _ = scope()
    groups = [preview.partition(plan, rows, lane) for lane in range(lab.LANES)]
    assert [len(g) for g in groups] == {1273: [6, 6, 5, 6], 1274: [6, 6, 6, 6]}[plan.target["target_release_sequence"]]
    assert sorted(row["snapshot"]["target_release_sequence"] for g in groups for row in g) == sorted(
        set(range(1250, plan.target["target_release_sequence"] + 1)) - {1253}
    )
    for lane, group in enumerate(groups):
        media = set(lab.sources(plan, lane)) | {plan.target_id}
        assert all(row["snapshot"]["target_release_id"] in media for row in group)
    for altered in [
        rows[:-1],
        [*rows, rows[0]],
        [*rows[:-1], {"snapshot": dict(plan.target, bundle_size=1)}],
    ]:
        with pytest.raises(ValueError):
            preview.partition(plan, altered, 0)


def test_timing_is_separate_from_evidence_and_scoped_to_same_image(tmp_path, monkeypatch, capsys):
    plan = lab.matrix()
    req = request(plan, lab.sources(plan, 0)[0])
    console = tmp_path / "console"
    assert not lab.offline_wait(tmp_path, req)
    assert "-smbios" not in lab.command(tmp_path, req)
    assert not lab.timing(console, req)
    monkeypatch.setattr(guest.time, "clock_gettime_ns", lambda _: 135_000_000_000)

    def fake_show(cmd, **kwargs):
        assert cmd[:4] == ["systemctl", "show", "--all", "systemd-networkd-wait-online.service"]
        assert kwargs["timeout"] == 3
        return (
            "ExecMainStartTimestampMonotonic=5000100\nExecMainExitTimestampMonotonic=125000200\n"
            "Result=exit-code\nExecMainStatus=1\nHidden=never-export-this\n"
        )

    def serial(path, *args, **kwargs):
        assert path == "/dev/ttyS0"
        return console.open(*args, **kwargs)

    monkeypatch.setattr(guest.subprocess, "check_output", fake_show)
    monkeypatch.setattr(guest, "open", serial, raising=False)
    guest.boot_metrics(req, "prepare")
    assert b"never-export-this" not in console.read_bytes()
    assert lab.measured_wait(lab.timing(console, req))
    lab.report_boot(tmp_path, console, req, "control", False)
    assert "never-export-this" not in capsys.readouterr().out
    assert lab.offline_wait(tmp_path, req)
    other = {**req, "protocol": lab.registered.PROTOCOL, "uuid": str(uuid.uuid4())}
    assert lab.offline_wait(tmp_path, other)
    assert not lab.offline_wait(tmp_path, {**req, "kit_sha256": "a" * 64})
    assert not lab.offline_wait(tmp_path, {**req, "image_sha256": "b" * 64})
    assert not lab.timing(console, other)
    for protocol in (lab.domains.PROTOCOL, lab.customer.PROTOCOL, "unknown"):
        excluded = {**req, "protocol": protocol}
        assert not lab.offline_wait(tmp_path, excluded)
        with pytest.raises(ValueError):
            lab.command(tmp_path, excluded, optimized=True)
    marker = tmp_path / "measured-wait"
    marker.rename(tmp_path / "different")
    marker.symlink_to(tmp_path / "different")
    assert not lab.offline_wait(tmp_path, req)


def test_missing_boot_data_keeps_stock_configuration(tmp_path, monkeypatch):
    def offline(*args, **kwargs):
        raise subprocess.TimeoutExpired("systemctl", 3)

    monkeypatch.setattr(guest.subprocess, "check_output", offline)
    guest.boot_metrics({}, "prepare")
    assert not lab.measured_wait({})
    sample = b"CF_BOOT_MS " + lab.fingerprint({}).encode() + b" prepare 135000 5000 125000 1 END"
    console = tmp_path / "console"
    for row in [
        sample + sample,
        sample + b" CF_BOOT_MS truncated",
        sample.replace(b" 1 END", b" 0 END"),
        sample.replace(b"prepare", b"rebooted"),
        sample.replace(b"125000", b"90000"),
        sample.replace(b" 5000 125000", b" 1000 134000"),
        sample.replace(b"135000", b"100000"),
        sample.replace(b"135000", b"180000"),
        sample.replace(b"5000 125000", b"0 120000"),
        b"no sample",
    ]:
        console.write_bytes(row)
        assert not lab.measured_wait(lab.timing(console, {}))
    console.write_bytes(sample)
    lab.report_boot(tmp_path, console, {}, "optimized", True)
    assert not (tmp_path / "measured-wait").exists()


def test_only_loopback_wait_condition_is_volatile_and_keeps_real_reboot(tmp_path):
    import base64
    import shlex

    req = {"uuid": str(uuid.uuid4()), "protocol": lab.registered.PROTOCOL}
    stock = lab.command(tmp_path, req)
    cmd = lab.command(tmp_path, req, optimized=True)
    index = cmd.index("-smbios")
    assert cmd[:index] + cmd[index + 2:] == stock
    header = (
        "type=11,value=io.systemd.credential.binary:"
        "systemd.unit-dropin.systemd-networkd-wait-online.service="
    )
    value = cmd[index + 1]
    assert value.startswith(header) and len(value.split("value=")[1]) < 255
    dropin = base64.b64decode(value[len(header):], validate=True).decode()
    assert dropin.startswith("[Service]\nExecCondition=:") and len(dropin.splitlines()) == 2
    shell = shlex.split(dropin.split("ExecCondition=:", 1)[1])
    assert shell[:2] == ["/bin/sh", "-c"]
    networks = tmp_path / "net"
    networks.mkdir()
    shell[-1] = shell[-1].replace("/sys/class/net", str(networks)).replace(
        "/etc/initrd-release", str(tmp_path / "initrd")
    )

    def condition():
        return subprocess.run(shell, check=False).returncode

    assert condition() == 0
    (networks / "lo").touch()
    assert condition() == 1
    (tmp_path / "initrd").touch()
    assert condition() == 0
    (tmp_path / "initrd").unlink()
    (networks / "eth0").touch()
    assert condition() == 0
