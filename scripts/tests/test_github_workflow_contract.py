from __future__ import annotations

from pathlib import Path
import json
import re

import yaml


ROOT = Path(__file__).resolve().parents[2]
WORKFLOW_DIR = ROOT / ".github" / "workflows"


def _load(name: str) -> tuple[str, dict]:
    path = WORKFLOW_DIR / name
    source = path.read_text(encoding="utf-8")
    parsed = yaml.safe_load(source)
    assert isinstance(parsed, dict)
    return source, parsed


def test_external_actions_are_immutable_and_checkout_drops_credentials():
    # Keep required workflows explicit; discover additional source workflows
    # rather than making a retired one-off recipe a permanent dependency.
    required = {
        "ci.yml", "deployment-smoke.yml", "release-build.yml",
        "release-approve.yml", "release-archive-approved.yml",
        "single-node-smoke.yml", "freerdp-wasm-pilot.yml",
        "livestream-mse-chromium.yml", "runtime-input-transport.yml",
        "python-runtime-input-build.yml",
    }
    names = {path.name for pattern in ("*.yml", "*.yaml")
             for path in WORKFLOW_DIR.glob(pattern)}
    assert required <= names
    for name in sorted(names):
        _, workflow = _load(name)
        for job in workflow["jobs"].values():
            # Include reusable workflow references as well as action steps.
            for step in (job, *job.get("steps", [])):
                if "uses" not in step:
                    continue
                action = step["uses"]
                assert isinstance(action, str)
                if action.startswith("./"):
                    continue
                assert re.fullmatch(
                    r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_./-]+)?@[0-9a-f]{40}",
                    action,
                ), (name, action)
                if action.startswith("actions/checkout@"):
                    assert step.get("with", {}).get("persist-credentials") is False, name


def test_ci_uses_read_only_permissions_and_safe_triggers():
    source, workflow = _load("ci.yml")
    assert workflow["permissions"] == {"contents": "read"}
    assert set(workflow["on"]) == {"push", "pull_request", "workflow_dispatch"}
    assert workflow["on"]["push"] == {"branches": ["main"]}
    assert workflow["on"]["pull_request"] == {"branches": ["main"]}
    assert "pull_request_target" not in source
    assert "secrets." not in source


def test_production_smoke_is_manual_main_only_and_uses_dispatched_sha():
    source, workflow = _load("deployment-smoke.yml")
    assert workflow["permissions"] == {"contents": "read"}
    assert set(workflow["on"]) == {"workflow_dispatch"}
    assert 'test "$GITHUB_REF" = "refs/heads/main"' in source
    assert "EXPECTED_COMMIT: ${{ github.sha }}" in source
    inputs = workflow["on"]["workflow_dispatch"]["inputs"]
    assert set(inputs) == {"expected_frontend_commit", "expected_backend_commit"}
    assert all(value["required"] is False and value["type"] == "string"
               and value["default"] == "" for value in inputs.values())
    assert 'args+=(--expected-commit "$EXPECTED_COMMIT")' in source
    assert 'args+=(--expected-frontend-commit "$EXPECTED_FRONTEND_COMMIT" --expected-backend-commit "$EXPECTED_BACKEND_COMMIT")' in source
    assert "^[0-9a-f]{40}$" in source
    assert "python scripts/check_production_readiness.py" in source
    assert "secrets." not in source

def test_pyjwt_security_floor_survives_retirement_of_dependency_maintenance_recipe():
    assert "PyJWT==2.15.1" in (ROOT / "backend/requirements.txt").read_text().splitlines()
    for path in ("backend/requirements.lock.txt", "requirements-ci.lock.txt"):
        source = (ROOT / path).read_text()
        assert re.search(r"(?m)^pyjwt==2\.15\.1 \\\n\s+--hash=sha256:[0-9a-f]{64}", source), path
    assert '"PyJWT==2.15.1"' in (ROOT / "client/runtime/pyproject.toml").read_text()
    lock = json.loads((ROOT / "client/release/runtime-platform-inputs.lock.json").read_text())
    rows = [row for row in lock["artifacts"] if row["file"].lower().startswith("pyjwt-")]
    assert len(rows) == 1
    assert rows[0]["file"] == "pyjwt-2.15.1-py3-none-any.whl"
    # If a replacement recipe is added, retain the original safeguards too.
    if (WORKFLOW_DIR / "dependency-maintenance-candidate.yml").exists():
        source, _ = _load("dependency-maintenance-candidate.yml")
        assert 'text.count("PyJWT==2.15.1") != 1' in source
        assert '"security_floor": {"PyJWT": "2.15.1"}' in source

def test_backend_ci_does_not_duplicate_dedicated_python_gates():
    source, workflow = _load("ci.yml")
    manifest = json.loads((ROOT / "client/legacy-client-parity.json").read_text(encoding="utf-8"))

    # An excluded file must have an explicit, mandatory execution path.
    # Parse the actual step rather than accepting a new ignore-list exception.
    steps = workflow["jobs"]["backend-operational"]["steps"]
    browser_name = "Execute isolated real Chromium document and native RDP browser contracts"
    browser_steps = [step for step in steps if step.get("name") == browser_name]
    assert len(browser_steps) == 1
    browser = browser_steps[0]
    assert set(browser) == {"name", "shell", "run"}
    assert browser["shell"] == "bash"
    assert browser["run"].splitlines() == [
        "set -euo pipefail",
        "python -m pytest -q -rA scripts/tests/test_clientflow_browser_document.py",
    ]
    assert steps.index(browser) < next(
        i for i, step in enumerate(steps) if step.get("name") == "Execute ClientFlow synthetic end-to-end operational gate")
    assert not workflow["jobs"]["backend"].get("continue-on-error", False)

    core_steps = workflow["jobs"]["backend-core"]["steps"]
    broad = next(step["run"] for step in core_steps if step["name"] == "Run Python test suite")
    operational = next(step["run"] for step in steps if step["name"] == "Execute ClientFlow synthetic end-to-end operational gate")
    operational += next(step["run"] for step in steps if step["name"] == "Execute isolated 5 / 10 / 15 / 50 / 100 ClientFlow fleet load gate")
    legacy = next(step["run"] for step in core_steps if step["name"] == "Execute legacy 1.1.19 capability parity gate")

    path_re = re.compile(r"(?:backend|scripts)/tests/[A-Za-z0-9_./-]+\.py")
    ignored = {item.removeprefix("--ignore=") for item in re.findall(r"--ignore=((?:backend|scripts)/tests/[A-Za-z0-9_./-]+\.py)", broad)}
    operational_paths = set(path_re.findall(operational))
    legacy_paths = {
        proof["path"]
        for capability in manifest["capabilities"]
        for proof in capability.get("proofs", [])
        if proof.get("scope") == "python" and proof.get("execution", "gate") == "gate"
    }

    assert operational_paths
    assert legacy_paths
    browser_paths = set(path_re.findall(browser["run"]))
    assert browser_paths == {"scripts/tests/test_clientflow_browser_document.py"}
    assert not (operational_paths & legacy_paths)
    assert not (browser_paths & (operational_paths | legacy_paths))
    assert ignored == operational_paths | legacy_paths | browser_paths
    assert "python -m pytest -q" in broad
    assert "backend/tests scripts/tests" in broad
    assert "--scope python" in legacy


def test_backend_ci_uses_fast_postgres_health_probe_and_hash_lock_cache():
    source, _ = _load("ci.yml")
    assert '--health-interval 1s' in source
    assert '--health-interval 10s' not in source
    assert 'cache: "pip"' in source
    assert 'cache-dependency-path: requirements-ci.lock.txt' in source

def test_ubuntu_2604_required_gate_parallelizes_and_scopes_expensive_executable_proofs():
    source, workflow = _load("ci.yml")
    jobs = workflow["jobs"]

    scope = jobs["client-host-ubuntu-2604-scope"]
    required = jobs["client-host-ubuntu-2604"]
    preclaim = jobs["client-host-ubuntu-2604-preclaim"]
    platform = jobs["client-host-ubuntu-2604-platform"]

    assert scope["name"] == "Ubuntu 26.04 executable proof scope"
    assert scope["runs-on"] == "ubuntu-latest"
    assert set(scope["outputs"]) == {"preclaim_required", "platform_required"}

    assert required["name"] == "Ubuntu 26.04 client host executable contracts"
    assert set(required["needs"]) == {
        "client-host-ubuntu-2604-scope",
        "client-host-ubuntu-2604-preclaim",
        "client-host-ubuntu-2604-platform",
    }
    assert required["if"] == "${{ always() }}"
    assert required["runs-on"] == "ubuntu-latest"

    assert preclaim["needs"] == "client-host-ubuntu-2604-scope"
    assert preclaim["if"] == "${{ needs.client-host-ubuntu-2604-scope.outputs.preclaim_required == 'true' }}"
    assert preclaim["runs-on"] == "ubuntu-26.04"

    assert platform["needs"] == "client-host-ubuntu-2604-scope"
    assert platform["if"] == "${{ needs.client-host-ubuntu-2604-scope.outputs.platform_required == 'true' }}"
    assert platform["runs-on"] == "ubuntu-26.04"

    scope_source = source[
        source.index("  client-host-ubuntu-2604-scope:"):
        source.index("  client-host-ubuntu-2604:")
    ]
    assert 'if [ "$GITHUB_EVENT_NAME" = "workflow_dispatch" ]' in scope_source
    assert "client/release/runtime-platform-inputs.lock.json" in scope_source
    assert "client/release/lib/clientflow_release/*" in scope_source
    assert "client/*" in scope_source
    assert "backend/clientflow_release_format/*" in scope_source

    required_source = source[
        source.index("  client-host-ubuntu-2604:"):
        source.index("  client-host-ubuntu-2604-preclaim:")
    ]
    assert 'test "$SCOPE_RESULT" = "success"' in required_source
    assert 'test "$PRECLAIM_RESULT" = "skipped"' in required_source
    assert 'test "$PLATFORM_RESULT" = "skipped"' in required_source

    preclaim_source = source[
        source.index("  client-host-ubuntu-2604-preclaim:"):
        source.index("  client-host-ubuntu-2604-platform:")
    ]
    platform_source = source[
        source.index("  client-host-ubuntu-2604-platform:"):
        source.index("  frontend:")
    ]
    assert "verify_clientflow_preclaim_bootstrap_ubuntu2604.py" in preclaim_source
    assert "--install-platform-requirements" not in preclaim_source
    assert "verify_clientflow_ubuntu2604_host.py" in platform_source
    assert "--install-platform-requirements" in platform_source
    assert "--scope host" in platform_source

def test_frontend_proof_lanes_are_mandatory_parallel_and_preserve_required_gate():
    _, workflow = _load("ci.yml")
    jobs = workflow["jobs"]
    gate = jobs["frontend"]
    expected = {
        "frontend-core": (
            "Audit frontend dependencies",
            "Run dependency and upgrade contracts",
            "Run complete frontend test suite",
            "Execute ClientFlow frontend/backend API contract gate",
            "Execute legacy 1.1.19 frontend capability parity gate",
            "Lint frontend",
            "Build production frontend",
            "Execute actual production-built machine browser read contract",
            "Execute isolated rendered ClientFlow browser qualification",
            "Build exact isolated native RDP qualification browser",
            "Execute exact built native RDP browser-worker startup proof",
        ),
        "frontend-livestream": (
            "Build exact isolated native RDP qualification browser",
            "Install coordinated Livestream fixture media dependency",
            "Execute actual coordinated Livestream browser lifecycle",
        ),
        "frontend-native-worker": (
            "Build exact isolated native RDP qualification browser",
            "Install coordinated Livestream fixture media dependency",
            "Execute exact coordinated Python browser-worker lifecycle",
        ),
        "frontend-control-room": (
            "Execute isolated local Control Room presentation and automatic refresh",
            "Execute isolated local Control Room worker and retirement proof",
        ),
    }
    assert gate["name"] == "Frontend contracts and build"
    assert set(gate["needs"]) == set(expected)
    assert gate["if"] == "${{ always() }}"
    assert not gate.get("continue-on-error", False)
    proof = gate["steps"]
    assert len(proof) == 1
    assert proof[0]["env"] == {
        "CORE_RESULT": "${{ needs.frontend-core.result }}",
        "LIVESTREAM_RESULT": "${{ needs.frontend-livestream.result }}",
        "NATIVE_WORKER_RESULT": "${{ needs.frontend-native-worker.result }}",
        "CONTROL_ROOM_RESULT": "${{ needs.frontend-control-room.result }}",
    }
    assert proof[0]["run"].splitlines() == [
        "set -euo pipefail",
        'test "$CORE_RESULT" = "success"',
        'test "$LIVESTREAM_RESULT" = "success"',
        'test "$NATIVE_WORKER_RESULT" = "success"',
        'test "$CONTROL_ROOM_RESULT" = "success"',
    ]
    for lane, required_steps in expected.items():
        job = jobs[lane]
        assert job["runs-on"] == "ubuntu-latest"
        assert not any(key in job for key in ("needs", "if", "continue-on-error"))
        steps = job["steps"]
        names = [step["name"] for step in steps]
        assert names[:4] == [
            "Checkout repository", "Set up Node.js", "Verify Node.js toolchain",
            "Install locked frontend dependencies",
        ]
        assert steps[3]["run"] == "npm ci"
        assert all(names.count(name) == 1 for name in required_steps)
        assert [name for name in names if name in required_steps] == list(required_steps)
        assert not any("if" in step or "continue-on-error" in step for step in steps)
    node = jobs["frontend-livestream"]["steps"]
    python = jobs["frontend-native-worker"]["steps"]
    assert 'node scripts/runCoordinatedLivestreamIntegration.mjs "$RUNNER_TEMP/native-rdp-browser"' in node[-1]["run"]
    assert 'python scripts/prove_clientflow_native_rdp_browser_start.py --archive "$RUNNER_TEMP/native-rdp-qualification.tar" --coordinated' in python[-1]["run"]
    core = jobs["frontend-core"]["steps"]
    assert any("python -m pip install --require-hashes -r requirements-ci.lock.txt" in step.get("run", "") for step in core)

def test_backend_parallel_proof_lanes_are_mandatory_and_isolated():
    _, workflow = _load("ci.yml")
    jobs = workflow["jobs"]
    gate = jobs["backend"]
    assert gate["name"] == "Backend, migrations and contracts"
    assert gate["needs"] == ["backend-core", "backend-operational"]
    assert gate["if"] == "${{ always() }}"
    assert not gate.get("continue-on-error", False)
    assert len(gate["steps"]) == 1
    step = gate["steps"][0]
    assert step["env"] == {
        "CORE_RESULT": "${{ needs.backend-core.result }}",
        "OPERATIONAL_RESULT": "${{ needs.backend-operational.result }}",
    }
    assert step["run"].splitlines() == [
        "set -euo pipefail",
        'test "$CORE_RESULT" = "success"',
        'test "$OPERATIONAL_RESULT" = "success"',
    ]
    core, operational = jobs["backend-core"], jobs["backend-operational"]
    assert core["services"] == operational["services"]
    assert core["env"] == operational["env"]
    for lane in (core, operational):
        assert lane["runs-on"] == "ubuntu-latest"
        assert not any(key in lane for key in ("needs", "if", "continue-on-error"))
        assert not any("if" in step or "continue-on-error" in step for step in lane["steps"])
        assert [step["name"] for step in lane["steps"]].count("Migrate empty PostgreSQL database to canonical head") == 1
        assert any(step.get("run") == "python -m pip install --require-hashes -r requirements-ci.lock.txt" for step in lane["steps"])
    core_names = [step["name"] for step in core["steps"]]
    operational_names = [step["name"] for step in operational["steps"]]
    assert "Verify migration runner is idempotent at head" in core_names
    assert "Verify real GStreamer visual RGB and ordinary JPEG capture contracts" in core_names
    assert "Audit production Python dependencies" in core_names
    assert "Run Python test suite" in core_names
    assert operational_names[-3:] == [
        "Execute isolated real Chromium document and native RDP browser contracts",
        "Execute ClientFlow synthetic end-to-end operational gate",
        "Execute isolated 5 / 10 / 15 / 50 / 100 ClientFlow fleet load gate",
    ]


def test_parallel_source_ci_requires_exact_workflow_job_inventory():
    from scripts import clientflow_qualification_source_ci as ci

    _, workflow = _load("ci.yml")
    assert {job["name"] for job in workflow["jobs"].values()} == ci.PARALLEL_CORE | ci.SCOPED


def test_media_proofs_use_signed_ubuntu_sources_for_refresh_and_install():
    """Third-party runner repositories must not gate Ubuntu-only media proofs."""
    _, workflow = _load("ci.yml")
    cases = (
        ("backend-core", "Verify real GStreamer visual RGB and ordinary JPEG capture contracts",
         "python3-gi gir1.2-gst-plugins-base-1.0 gstreamer1.0-plugins-base gstreamer1.0-plugins-good",
         "/usr/bin/python3 -B scripts/prove_clientflow_visual_rgb_gstreamer.py"),
        ("frontend-livestream", "Install coordinated Livestream fixture media dependency",
         "ffmpeg", "ffmpeg -hide_banner -version"),
        ("frontend-native-worker", "Install coordinated Livestream fixture media dependency",
         "ffmpeg", "ffmpeg -hide_banner -version"),
    )
    for lane, name, packages, proof in cases:
        steps = [step for step in workflow["jobs"][lane]["steps"] if step["name"] == name]
        assert len(steps) == 1
        step = steps[0]
        assert not any(key in step for key in ("if", "continue-on-error"))
        assert step["shell"] == "bash"
        assert step["run"].splitlines() == [
            "set -euo pipefail",
            "# Media packages are Ubuntu packages, not third-party runner packages.",
            "test -r /etc/apt/sources.list.d/ubuntu.sources",
            "apt_source=(-o Dir::Etc::sourcelist=/etc/apt/sources.list.d/ubuntu.sources -o Dir::Etc::sourceparts=-)",
            'sudo apt-get "${apt_source[@]}" -o APT::Update::Error-Mode=any update',
            'sudo apt-get "${apt_source[@]}" install -y --no-install-recommends ' + packages,
            proof,
        ]


def test_real_gtk_input_fixture_is_mandatory_in_scoped_ubuntu_platform_lane():
    source, workflow = _load("ci.yml")
    platform = workflow["jobs"]["client-host-ubuntu-2604-platform"]
    steps = [step for step in platform["steps"]
             if step["name"] == "Execute actual isolated GTK4 input and pixel fixture"]
    assert len(steps) == 1 and not any(k in steps[0] for k in ("if", "continue-on-error"))
    assert "xvfb-run -a" in steps[0]["run"] and "dbus-run-session" in steps[0]["run"]
    assert "scripts/prove_clientflow_native_rdp_gtk_input.py" in steps[0]["run"]
    scope = source[source.index("  client-host-ubuntu-2604-scope:"):source.index("  client-host-ubuntu-2604:")]
    assert "scripts/prove_clientflow_native_rdp_gtk_input.py)" in scope


def test_source_manifest_fails_early_before_expensive_backend_and_docker_work():
    name = "Verify source checksum manifest before expensive work"
    exact_command = "sha256sum --strict --quiet --check SHA256SUMS.txt"
    cases = (
        ("ci.yml", "backend-core", "Set up Python"),
        ("single-node-smoke.yml", "single-node-database-and-api",
         "Prefetch exact isolated restore image"),
    )
    for filename, job, expensive in cases:
        _, workflow = _load(filename)
        steps = workflow["jobs"][job]["steps"]
        positions = [i for i, step in enumerate(steps) if step.get("name") == name]
        assert positions == [1]
        assert steps[0]["uses"].startswith("actions/checkout@")
        assert steps[0]["with"]["persist-credentials"] is False
        assert steps[1] == {"name": name, "shell": "bash", "run": exact_command}
        assert steps[2]["name"] == expensive
