# PlanIQ Display

See [I670 · Distribution qualification](docs/CLIENTFLOW_I670_DISTRIBUTION.md) for the post-promotion review, disposable lab and remaining release gates.

Canonical source repository for **PlanIQ Display**, a general-purpose platform for digital screen management, and its ClientFlow client runtime.

The repository is under active construction and review. The goal of the v2 baseline is to represent the currently validated architecture directly, without historical installer overlays or legacy control-plane paths.

## Repository layout

```text
.
├── backend/                  FastAPI backend, Alembic migrations and tests
├── frontend/                 React/Vite frontend and tests
├── client/
│   ├── runtime/              Canonical ClientFlow runtime source
│   ├── systemd/              Canonical systemd definitions
│   ├── sysusers.d/           ClientFlow system-user definitions
│   ├── tmpfiles.d/           Runtime/state directory definitions
│   ├── config-examples/      Installed configuration templates
│   ├── libexec/              Fixed-function privileged helpers
│   └── release/              Release transaction, builder inputs and docs
├── scripts/                  Repository/release validation and build tools
├── render-single-node.yaml   Docker backend topology reference (not a live-state export)
└── render.yaml               Historical external-DB blueprint; not the active backend
```

## Runtime domains

ClientFlow has separate functional/security domains:

- Status
- Display
- System
- Livestream
- Terminal
- Remote Desktop

Status, Display and System share the reviewed shared-domain control plane. Livestream, Terminal and Remote Desktop own isolated credentials and runtime/session state.

The physically validated Livestream, Terminal and Remote Desktop runtime behavior is treated as frozen baseline. Structural changes around packaging, provisioning or shared infrastructure must not change their functional runtime behavior without a documented root cause and physical regression test.

## Active deployment architecture

The active Display backend uses Render Docker (`backend/Dockerfile.single-node`) with local PostgreSQL 18.4 on a persistent disk. `backend/scripts/start_single_node.sh` fixes the database URL to a local Unix socket, starts PostgreSQL without TCP, uses a non-superuser application role and runs Alembic before the API starts. The React frontend is a separate Render static service. Display does not use Neon in the active topology.

Neither checked-in Blueprint is a live export of the existing Render services. `render.yaml` is retained as historical external-database infrastructure evidence, not instructions to provision a new service. `render-single-node.yaml` is a backend topology reference; do not apply either file to the active workspace without a reviewed reconciliation. No additional paid service is implied.

Viborg1 (client 3) is a test client. This repository is not yet in customer production. Derive installed versions, central control revision, retained artifact inventory and deployment authority from the current authenticated runtime evidence and reviewed registry; historical stage documents are not live status or permission to deploy. Backend restart can interrupt long-lived connections. Existing transitional gates remain binding until replaced by reviewed, tested implementation. The 69F-I43F/G closed correction recovery, machine rollback/reinstallation, historical audit and runtime preflight scope does not open ordinary release authority; see the runbook for admission and recovery evidence.

## Database

Alembic is authoritative for schema changes. Application startup must not create or mutate database schema implicitly.

Run migrations from `backend/` through:

```bash
python scripts/run_migrations.py
```

The canonical shared-foundations base is `20260819_50a_canonical`. Determine the current repository head from Alembic rather than copying an old revision into operational instructions. The reviewed 61A migration defines `20261115_61a_cf_release_admin`. `/health/db` checks readiness against the running source. The Docker startup owns migrations; do not run an additional live migration or point Display at an external database as part of routine deployment.

## Mandatory ClientFlow release compatibility policy

**Every new ClientFlow release MUST be backward compatible with all supported installed source releases, including older clients whose source TAR is no longer retained on Render.** Direct version skips must be verified, not inferred from version ranges or local files. A release must not be approved for ordinary distribution if a supported source cannot update safely to it; resolve incompatibility before approval. Preserve authenticated installation evidence and verified local recovery/rollback dependencies independently of the three-package central store.

The permanent operator workflow is organization and client selection, version selection, and confirmation of Update or Rollback, with truthful automatic progress and recovery. No routine pilot, separate physical acceptance/promotion screen, Render environment changes or shell commands. These are binding development requirements, not a claim that the current transitional implementation already satisfies them. See the [mandatory release compatibility and operations policy](docs/CLIENTFLOW_RELEASE_COMPATIBILITY_POLICY.md) for the verification matrix and release gates.

## Documentation maintenance

Start with the [documentation index and consolidation audit](docs/CLIENTFLOW_DOCUMENTATION_INDEX.md), [operations guide](DRIFTSVEJLEDNING.md), [33-gate index](docs/PLANIQ_DISPLAY_69F_C_QUALIFICATION_GATES.md) and [terminal/Wi-Fi guide](docs/CLIENTFLOW_TERMINAL_HJAELP_OG_WIFI_VEJLEDNING_20261113.md). The latest source candidate is not the installed release. Historical reports are evidence, not current operating instructions.

Every change to ClientFlow runtime, release handling, API/schema, security or operator UX must update the affected current documentation in the same reviewed change. Current normative entry points are this README, [compatibility policy](docs/CLIENTFLOW_RELEASE_COMPATIBILITY_POLICY.md), [release procedure](CLIENTFLOW_RELEASE_PROCEDURE.md), [current release runbook and workflow checklist](docs/CLIENTFLOW_RELEASE_RUNBOOK.md) and the two installation/rollback guides under `client/release/docs/`. Treat phase reports, historic README notes, approved records and archived test evidence as point-in-time evidence, not current operating instructions. Preserve immutable historical evidence and distinguish actual verified behavior, planned behavior and open gates. Review cross-references, actual source, and current authenticated deployment evidence before claiming documentation is current; update the integrity manifest for changed tracked documents. See the compatibility policy for mandatory release documentation and evidence requirements.

## ClientFlow release model

ClientFlow uses a keyless runtime-release model with explicit fresh-install and in-place-update modes:

- source version: `client/VERSION`
- monotonically increasing sequence: `client/release/release-input.json`
- canonical runtime wheel is rebuilt from `client/runtime/` for every release candidate
- source-independent Python/runtime platform inputs are packaged by the deterministic `scripts/build_clientflow_runtime_input_transport.py` helper and must match `client/release/runtime-platform-inputs.lock.json` byte-for-byte
- canonical release builds run in `.github/workflows/release-build.yml` from an exact CI-green source SHA with a pinned Python/pip/setuptools build toolchain
- two independent GitHub runners must produce byte-identical release output before an unapproved candidate is handed to the separate approval gate
- release candidates are non-deployable by default
- manifest schema 8 declares `artifact_type: runtime_release`, explicit `install_modes`, and the exact fresh-installer file/size/SHA-256
- backend deployment authority is derived from the exact approved bytes published in `CLIENTFLOW_RELEASE_ARTIFACT_DIR`
- artifact download requires a deployment-bound, DPoP-bound updater authorization; legacy System-domain bearer tokens are not accepted
- a separate explicit approval step binds approval to the exact candidate SHA-256, source commit, and fresh-installer SHA-256
- activation and reboot follow the currently authorized transaction and the release's verified requirements; historical manual activation rules must not be generalized to ordinary managed updates. The permanent automation policy above is the target, not a grant of additional runtime authority

See:

- `client/release/docs/CLIENTFLOW_RELEASE_AND_ROLLBACK.md`
- `client/release/docs/CLIENTFLOW_INSTALLATION.md`
- `CLIENTFLOW_RELEASE_PROCEDURE.md`

## Development checks

Backend source-contract checks:

```bash
python -m pytest -q backend/tests/test_*source*.py
```

Frontend:

```bash
cd frontend
npm ci
npm run lint
npm run audit:dependencies
node --test tests/*.test.mjs
npm run build
```

Client runtime/release code should compile before a release candidate is built:

```bash
python -m compileall -q client/runtime client/release/lib scripts backend/service1 backend/migrations
```

## Review principle

Actual source code is the implementation source of truth. Physical Ubuntu tests are the source of truth for observed runtime behavior. Documentation supports the review but does not override working, physically verified behavior.

Changes to runtime behavior require a documented category A/B finding, root cause and relevant regression plan. Production-readiness hardening is handled separately from the current correctness/isolation review.

## Quality and operations

See `docs/PLANIQ_DISPLAY_68J8_QUALITY_REVIEW.md` for the scoped findings, evidence and open acceptance gates. A green CI run does not replace physical media or recovery tests. An isolated CI backup restore is not a verified off-host restore of the actual database. Retain immutable historical release evidence; do not remove files merely because they are old.

Current release readiness and the limits of historical recovery proofs: see [`68J-10 release readiness`](docs/PLANIQ_DISPLAY_68J10_RELEASE_READINESS.md). Do not use the historical 62B/62E release pins as a current backup inventory.

69F-I43I publishes the exact closed corrective 1257 registry and source-reviewed machine activation gates after 69F-I43H live preflight. It is not ordinary release authorization or physical acceptance; see the release runbook.

### I440 — proposed immutable successor source (draft only)

The proposed engineering source identity is ClientFlow 1.4.18 / 1268.
The reviewed closed registry still targets 1267; this change does not
publish, register, approve, install or deploy a release. The last official
physical observation is 29/33 (four NOT_OBSERVED, zero FAIL), on 1267.
See the [RD diagnostic evidence and scope](docs/CLIENTFLOW_I427_FUNCTIONAL_RDP_DIAGNOSIS.md)
and [release runbook](docs/CLIENTFLOW_RELEASE_RUNBOOK.md). CI proofs are not
physical evidence; the independent 33-gate contract remains unchanged.

### I446 — proposed immutable successor source (draft only)

The proposed engineering source identity is ClientFlow 1.4.19 / 1269.
The reviewed closed registry still targets 1268. No existing archive,
registry, install or promotion authority is changed. The actual I445
RD geometry correction is already merged and CI-verified, but not
installed in the immutable 1268 runtime. The latest 1268 observation
was 27/33 PASS, six NOT_OBSERVED and zero FAIL on 2026-12-20 at
12:35:12 UTC. These proofs do not qualify a new installation. See
[technical evidence](docs/CLIENTFLOW_I427_FUNCTIONAL_RDP_DIAGNOSIS.md).

### I512 — proposed immutable successor source (draft only)

The proposed engineering source identity is ClientFlow 1.4.20 / 1270.
Reviewed registry revision 19 remains closed and targets 1269. The
I507 native RDP input/focus/physical geometry correction and I508
diagnostic reconciliation are merged and CI-verified, including all
nine private X11 native RDP trials. They are not installed in immutable
release 1269. The latest official 1269 observation (I504) was 29/33
PASS, four NOT_OBSERVED and zero FAIL. No physical PASS is inferred
for the successor. This source proposal changes no archive, registry,
release, installation or promotion authority. See the [technical
evidence](docs/CLIENTFLOW_I427_FUNCTIONAL_RDP_DIAGNOSIS.md) and
[release runbook](docs/CLIENTFLOW_RELEASE_RUNBOOK.md).

### I574 — proposed immutable successor source (draft only)

ClientFlow 1.4.21 / 1271 is the proposed next engineering source identity.
Reviewed registry revision 20 remains closed, targeting 1.4.20 / 1270.
On 2026-12-22, actual physical-client qualification on 1270 was independently
observed as 33/33 PASS in GitHub runs 51079555941 and 51079655057. The
ordinary signed-browser fallback supplied the final observations; the new
unattended version-2 machine receipts still require fresh successor-runtime
observation and separate review before they can satisfy the ordinary gates.
See the [release runbook](docs/CLIENTFLOW_RELEASE_RUNBOOK.md). This source
proposal grants no release, installation, promotion or deployment authority.

### I597 — proposed immutable 1272 source

ClientFlow 1.4.22 / 1272 advances the source identity on the I595/I596
coordinated HTTPS correction branch. Exact prior PR CI passed the real
loopback TLS/chunked agent-to-Chromium lifecycle with synthetic RD/HLS.
The closed revision 21 registry and the approved 1271 archive stay unchanged.
Fresh physical qualification must still establish all 32 ordinary gates
and the separate calendar gate; neither CI nor historical PASS is a
substitute. See the [release runbook](docs/CLIENTFLOW_RELEASE_RUNBOOK.md)
for evidence, automatic build admission and the remaining release interlocks.
