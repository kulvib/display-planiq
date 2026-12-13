from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import tarfile

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _tiny_lock(tmp_path: Path) -> tuple[Path, dict[str, bytes]]:
    contents = {
        "python-runtime-amd64.tar": b"python-runtime",
        "evdev.whl": b"evdev",
        "pip.whl": b"pip",
    }
    artifacts = []
    for name, data in contents.items():
        artifacts.append(
            {
                "file": name,
                "size": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
            }
        )
    lock = {
        "schema_version": 1,
        "runtime_python": "3.13.14",
        "architecture": "amd64",
        "artifacts": artifacts,
    }
    path = tmp_path / "lock.json"
    path.write_text(json.dumps(lock), encoding="utf-8")
    return path, contents


def _transport(path: Path, contents: dict[str, bytes], *, extra: tuple[str, bytes] | None = None, symlink=False):
    with tarfile.open(path, mode="w") as tf:
        for name, data in contents.items():
            member_name = name if name == "python-runtime-amd64.tar" else f"wheelhouse/{name}"
            info = tarfile.TarInfo(member_name)
            if symlink and name == "evdev.whl":
                info.type = tarfile.SYMTYPE
                info.linkname = "../python-runtime-amd64.tar"
                info.size = 0
                tf.addfile(info)
                continue
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
        if extra:
            info = tarfile.TarInfo(extra[0])
            info.size = len(extra[1])
            tf.addfile(info, io.BytesIO(extra[1]))


def test_current_platform_lock_is_source_independent_and_matches_physically_verified_inputs():
    data = json.loads((ROOT / "client/release/runtime-platform-inputs.lock.json").read_text())
    assert data["schema_version"] == 1
    assert data["runtime_python"] == "3.13.14"
    assert data["architecture"] == "amd64"
    actual = {item["file"]: (item["size"], item["sha256"]) for item in data["artifacts"]}
    assert actual == {
        "evdev-1.9.3-cp313-cp313-linux_x86_64.whl": (76711, "8fa20b121c58bf286520f65149d1dd9f37c1e8eedea3811a5e1e1f5755d8f71d"),
        "pip-26.1.2-py3-none-any.whl": (1813144, "382ff9f685ee3bc25864f820aa50505825f10f5458ffff07e30a6d96e5715cab"),
        "pyjwt-2.15.1-py3-none-any.whl": (33860, "42d59d631f7768a1028a64c7ff581a9bf7519804daf91fc5b6c56e30eec5e193"),
        "python-runtime-amd64.tar": (77547520, "a57cd52a31a466a9c3290cf05cf20bf10e293afae736526d76d3593ca3ea0d15"),
        "websockets-12.0-cp313-cp313-linux_x86_64.whl": (122647, "98b9b9088ca8dca67bf538fad84b14f69196a534f21d6a363ad1f4f1f50b0243"),
    }
    assert not any(name.startswith("clientflow_runtime-") for name in actual)
    platform = {item["file"]: item for item in data["platform_artifacts"]}
    assert platform == {
        "google-chrome-stable_152.0.7977.82-1_amd64.deb": {
            "file": "google-chrome-stable_152.0.7977.82-1_amd64.deb",
            "package": "google-chrome-stable",
            "version": "152.0.7977.82-1",
            "architecture": "amd64",
            "size": 141157492,
            "sha256": "4d25e4a028c78a7ae910683551c2f234792cc5595e7e3e34939f599342ada446",
        }
    }
    assert data["preclaim_bootstrap_artifacts"] == [{
        "file": "apt_3.2.0_amd64.deb",
        "package": "apt",
        "version": "3.2.0",
        "architecture": "amd64",
        "size": 1485978,
        "sha256": "c8f0ba37e66fc367f57a887fba686c67d9487b290ca83bc992baeedc994bf47a",
        "bootstrap_role": "apt-recovery",
        "trust_authority": "ubuntu-signed-apt-repository",
        "ubuntu_suite": "resolute",
        "ubuntu_component": "main",
        "archive_url": "https://archive.ubuntu.com/ubuntu/pool/main/a/apt/apt_3.2.0_amd64.deb",
    }]


def test_runtime_input_materializer_accepts_only_hash_locked_regular_members(tmp_path: Path):
    module = _load_module("materialize_51k", ROOT / "scripts/materialize_clientflow_runtime_inputs.py")
    lock, contents = _tiny_lock(tmp_path)
    archive = tmp_path / "inputs.tar"
    _transport(archive, contents)
    out = tmp_path / "out"
    result = module.materialize(archive, out, lock)
    assert {item["file"] for item in result["artifacts"]} == set(contents)
    assert (out / "python-runtime-amd64.tar").read_bytes() == contents["python-runtime-amd64.tar"]
    assert (out / "wheelhouse/evdev.whl").read_bytes() == contents["evdev.whl"]
    assert (out / "wheelhouse/pip.whl").read_bytes() == contents["pip.whl"]

    extra_archive = tmp_path / "extra.tar"
    _transport(extra_archive, contents, extra=("wheelhouse/undeclared.whl", b"bad"))
    with pytest.raises(ValueError, match="Undeclared"):
        module.materialize(extra_archive, tmp_path / "extra-out", lock)

    symlink_archive = tmp_path / "symlink.tar"
    _transport(symlink_archive, contents, symlink=True)
    with pytest.raises(ValueError, match="regular file"):
        module.materialize(symlink_archive, tmp_path / "symlink-out", lock)


def test_runtime_input_materializer_rejects_tampered_bytes(tmp_path: Path):
    module = _load_module("materialize_51k_tamper", ROOT / "scripts/materialize_clientflow_runtime_inputs.py")
    lock, contents = _tiny_lock(tmp_path)
    tampered = dict(contents)
    tampered["pip.whl"] = b"PIP"
    archive = tmp_path / "tampered.tar"
    _transport(archive, tampered)
    with pytest.raises(ValueError, match="size mismatch|SHA-256 mismatch"):
        module.materialize(archive, tmp_path / "out", lock)


def test_release_build_toolchain_is_single_pinned_contract_and_builder_checks_it():
    toolchain = json.loads((ROOT / "client/release/release-build-toolchain.json").read_text())
    assert toolchain == {
        "schema_version": 1,
        "python": "3.13.14",
        "pip": "26.1.2",
        "setuptools": "83.0.0",
    }
    pyproject = (ROOT / "client/runtime/pyproject.toml").read_text()
    assert 'requires = ["setuptools==83.0.0"]' in pyproject
    build_lock = (ROOT / "client/release/release-build-requirements.lock.txt").read_text()
    assert "setuptools==83.0.0" in build_lock
    assert "sha256:29b23c360f22f414dc7336bb39178cc7bcbf6021ed2733cde173f09dba19abb3" in build_lock
    build_source = (ROOT / "scripts/build_clientflow_release.py").read_text()
    assert "validate_toolchain(repo)" in build_source
    assert build_source.index("validate_toolchain(repo)") < build_source.index('"wheel"')
    assert '"--no-build-isolation"' in build_source


def test_release_build_workflow_is_manual_ci_gated_reproducible_and_non_publishing():
    path = ROOT / ".github/workflows/release-build.yml"
    source = path.read_text()
    workflow = yaml.safe_load(source)
    assert set(workflow["on"]) == {"workflow_dispatch"}
    assert workflow["permissions"] == {}
    inputs = workflow["on"]["workflow_dispatch"]["inputs"]
    assert set(inputs) == {"expected_source_sha", "runtime_inputs_url", "runtime_inputs_sha256", "automatic_release_id"}
    assert inputs["automatic_release_id"]["required"] is False
    assert "automatic release identity mismatch" in source
    assert "verify_github_ci_run.py" in source
    assert 'test "$GITHUB_SHA" = "$EXPECTED_SOURCE_SHA"' in source
    assert "matrix:" in source and "replica: [a, b]" in source
    assert "verify_clientflow_reproducible_builds.py" in source
    assert "scripts/clientflow_build_transport.py" in source
    assert "scripts/materialize_clientflow_runtime_inputs.py" in source
    assert "candidate-runtime:" in source
    assert "runs-on: ubuntu-26.04" in source
    assert "verify_clientflow_release_candidate_runtime.py" in source
    assert "--display-platform-install-only" in source
    assert "Require exact embedded Display platform install on Ubuntu 26.04" in source
    assert "needs: [preflight, build, candidate-runtime]" in source
    assert "runtime-platform-inputs.lock.json" not in source  # materializer owns the canonical default
    assert "--require-hashes" in source
    assert "--only-binary=:all:" in source
    assert "actions/attest@508db95dd578ae2727ebd6217d5ba78e4fbda05d" in source
    assert "approve_clientflow_release.py" not in source
    assert "publish_clientflow_release.py" not in source
    assert "secrets." not in source
    assert source.count("persist-credentials: false") == 4


def test_release_approval_workflow_is_manual_exact_source_target_host_and_non_publishing():
    path = ROOT / ".github/workflows/release-approve.yml"
    source = path.read_text()
    workflow = yaml.safe_load(source)
    assert set(workflow["on"]) == {"workflow_dispatch"}
    assert workflow["permissions"] == {}
    inputs = workflow["on"]["workflow_dispatch"]["inputs"]
    assert set(inputs) == {
        "expected_source_sha",
        "expected_workflow_sha",
        "superseded_approval_run_id",
        "expected_candidate_sha256",
        "expected_installer_sha256",
        "approval_reference",
        "approve_release",
    }
    assert inputs["expected_workflow_sha"]["type"] == "string"
    assert inputs["expected_workflow_sha"]["required"] is False
    assert inputs["expected_source_sha"]["required"] is True
    assert inputs["approve_release"]["required"] is True
    assert inputs["approve_release"]["default"] is False
    assert "runs-on: ubuntu-26.04" in source
    assert "ref: ${{ inputs.expected_source_sha }}" in source
    assert "clientflow-reproducible-unapproved-${{ inputs.expected_source_sha }}" in source
    assert "actions/workflows/release-build.yml/runs" not in source
    assert inputs["superseded_approval_run_id"]["required"] is False
    assert inputs["superseded_approval_run_id"]["type"] == "string"
    assert "run-id: ${{ steps.release_run.outputs.run_id }}" in source
    approval_job = workflow["jobs"]["approve"]
    steps_by_name = {step["name"]: step for step in approval_job["steps"]}
    guard = steps_by_name["Require explicit immutable approval inputs"]
    assert guard["env"]["EXPECTED_WORKFLOW_SHA"] == "${{ inputs.expected_workflow_sha }}"
    assert guard["env"]["EXPECTED_SOURCE_SHA"] == "${{ inputs.expected_source_sha }}"
    matrix_step = steps_by_name["Resolve successful canonical compatibility matrix"]
    assert "require_candidate_continuity" in matrix_step["run"]
    assert "verify_github_ci_run.py" in matrix_step["run"]
    lookup = steps_by_name["Resolve successful exact-source release-build run"]
    assert lookup["env"]["MATRIX_RUN_ID"] == "${{ steps.matrix.outputs.matrix_run_id }}"
    assert lookup["env"]["MATRIX_ARTIFACT_ID"] == "${{ steps.matrix.outputs.matrix_artifact_id }}"
    assert "resolve_build_from_matrix" in lookup["run"]
    assert "require_current_approval_attempt" in lookup["run"]
    names = list(steps_by_name)
    assert names.index(matrix_step["name"]) < names.index(lookup["name"]) < names.index("Checkout exact candidate source commit")
    record_step = steps_by_name["Write immutable approval record"]
    assert record_step["env"]["RELEASE_BUILD_RUN_ID"] == "${{ steps.release_run.outputs.run_id }}"
    assert 'int(os.environ["RELEASE_BUILD_RUN_ID"])' in record_step["run"]
    assert "approve_clientflow_release.py" in source
    assert "--expected-candidate-sha256" in source
    assert "--expected-installer-sha256" in source
    assert "--expected-source-commit" in source
    assert "--approval-reference" in source
    assert "--approve-release" in source
    assert "publish_clientflow_release.py" not in source
    assert "--publish-release" not in source
    assert "secrets." not in source


@pytest.mark.parametrize("workflow_sha,head,consent,branch,accepted", [
    ("", "a" * 40, "true", "main", True),
    ("", "b" * 40, "true", "main", False),
    ("b" * 40, "b" * 40, "true", "main", True),
    ("b" * 40, "c" * 40, "true", "main", False),
    ("invalid", "invalid", "true", "main", False),
    ("b" * 40, "b" * 40, "false", "main", False),
    ("b" * 40, "b" * 40, "true", "feature", False),
])
def test_approval_workflow_executes_exact_dispatch_fence(
        workflow_sha, head, consent, branch, accepted):
    workflow = yaml.safe_load((ROOT / ".github/workflows/release-approve.yml").read_text())
    steps = workflow["jobs"]["approve"]["steps"]
    guard = next(step for step in steps if step["name"] == "Require explicit immutable approval inputs")
    env = {**os.environ, "EXPECTED_SOURCE_SHA": "a" * 40,
           "EXPECTED_WORKFLOW_SHA": workflow_sha, "GITHUB_SHA": head,
           "GITHUB_REF_NAME": branch, "APPROVE_RELEASE": consent,
           "EXPECTED_CANDIDATE_SHA256": "d" * 64, "EXPECTED_INSTALLER_SHA256": "e" * 64,
           "APPROVAL_REFERENCE": "ClientFlow/clientflow-2.0.0-seq-1260/build-7/matrix-8"}
    result = subprocess.run(["bash", "-c", guard["run"]], env=env,
                            capture_output=True, timeout=10, check=False)
    assert (result.returncode == 0) is accepted


def test_runtime_input_transport_roundtrips_locked_platform_artifact(tmp_path: Path):
    build_module = _load_module("build_transport_53a", ROOT / "scripts/build_clientflow_runtime_input_transport.py")
    materialize_module = _load_module("materialize_53a", ROOT / "scripts/materialize_clientflow_runtime_inputs.py")

    runtime_bytes = b"python-runtime"
    wheel_bytes = b"pip-wheel"
    chrome_bytes = b"exact-google-chrome-deb"
    chrome_name = "google-chrome-stable_test_amd64.deb"
    apt_bytes = b"exact-ubuntu-apt-deb"
    apt_name = "apt_test_amd64.deb"
    lock = {
        "schema_version": 1,
        "runtime_python": "3.13.14",
        "architecture": "amd64",
        "artifacts": [
            {
                "file": "python-runtime-amd64.tar",
                "size": len(runtime_bytes),
                "sha256": hashlib.sha256(runtime_bytes).hexdigest(),
            },
            {
                "file": "pip.whl",
                "size": len(wheel_bytes),
                "sha256": hashlib.sha256(wheel_bytes).hexdigest(),
            },
        ],
        "platform_artifacts": [
            {
                "file": chrome_name,
                "package": "google-chrome-stable",
                "version": "152.0.7977.82-1",
                "architecture": "amd64",
                "size": len(chrome_bytes),
                "sha256": hashlib.sha256(chrome_bytes).hexdigest(),
            }
        ],
        "preclaim_bootstrap_artifacts": [
            {
                "file": apt_name,
                "package": "apt",
                "version": "3.2.0",
                "architecture": "amd64",
                "size": len(apt_bytes),
                "sha256": hashlib.sha256(apt_bytes).hexdigest(),
            }
        ],
    }
    lock_path = tmp_path / "lock.json"
    lock_path.write_text(json.dumps(lock), encoding="utf-8")
    source = tmp_path / "source"
    (source / "wheelhouse").mkdir(parents=True)
    (source / "platform").mkdir()
    (source / "bootstrap").mkdir()
    (source / "python-runtime-amd64.tar").write_bytes(runtime_bytes)
    (source / "wheelhouse/pip.whl").write_bytes(wheel_bytes)
    (source / "platform" / chrome_name).write_bytes(chrome_bytes)
    (source / "bootstrap" / apt_name).write_bytes(apt_bytes)

    archive = tmp_path / "runtime-inputs.tar"
    build_module.build_transport(source, archive, lock_path)
    with tarfile.open(archive, mode="r:") as tf:
        names = {member.name for member in tf.getmembers() if member.isfile()}
    assert f"platform/{chrome_name}" in names
    assert f"bootstrap/{apt_name}" in names

    output = tmp_path / "materialized"
    result = materialize_module.materialize(archive, output, lock_path)
    assert result["platform_artifacts"] == [
        {
            "file": chrome_name,
            "size": len(chrome_bytes),
            "sha256": hashlib.sha256(chrome_bytes).hexdigest(),
        }
    ]
    assert result["preclaim_bootstrap_artifacts"] == [
        {
            "file": apt_name,
            "size": len(apt_bytes),
            "sha256": hashlib.sha256(apt_bytes).hexdigest(),
        }
    ]
    assert {item["file"] for item in result["artifacts"]} == {
        "python-runtime-amd64.tar",
        "pip.whl",
    }
    assert (output / "platform" / chrome_name).read_bytes() == chrome_bytes
    assert (output / "bootstrap" / apt_name).read_bytes() == apt_bytes
