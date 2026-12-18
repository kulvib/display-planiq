# Dependency- og runtimevedligeholdelse – PlanIQ Display

## Fastlåste runtimes

- Backend/CI Python: `3.13.16`
- Node.js: `24.21.0` LTS
- npm: `11.19.0`
- ClientFlow 1.3.30/1231 embedded runtime Python: `3.13.14` (compatibility boundary; intentionally unchanged until an authentic physical in-place runtime bridge is proven)
- pip i Render/CI: `26.1.2`

Render, GitHub Actions, `backend/.python-version`, `frontend/package.json` og lockfilerne skal ændres samlet for backend/frontend toolchains.

ClientFlow release-artifact production is a separate compatibility boundary. The 1.3.30/1231 release line remains on embedded Python `3.13.14` until an authentic physical in-place runtime bridge has been proven; the general backend/CI runtime does not share that freeze. Both backend and embedded-runtime PyJWT remain pinned to `2.15.1`. The deterministic Python `3.13.15` embedded-runtime candidate remains historical/candidate evidence and is not adopted by 1.3.30/1231.

## Python

`backend/requirements.txt` indeholder eksakte direkte produktionsafhængigheder. `backend/requirements.lock.txt` og `requirements-ci.lock.txt` indeholder den fulde resolverede graf med SHA-256-hashes.
Backendens `cryptography`-pin er `50.0.2`; lockfilerne indeholder kun godkendte SHA-256-hashes for den resolverede artifact-kæde.

Installation og kontrol:

```bash
python -m pip install --upgrade pip==26.1.2
python -m pip install --require-hashes -r requirements-ci.lock.txt
python -m pip check
python -m pip_audit --disable-pip --no-deps --progress-spinner off -r backend/requirements.lock.txt
python scripts/validate_dependency_contract.py
python -m pytest -q backend/tests scripts/tests
```

Lockfiler skal genereres fra rene Python 3.13-miljøer og må ikke indeholde interne index-URL'er eller credentials.

## ClientFlow release-build toolchain

Release artifact production has its own narrower deterministic toolchain contract in `client/release/release-build-toolchain.json`. The canonical workflow pins Python `3.13.14`, pip `26.1.2`, and setuptools `83.0.0`; the setuptools wheel is installed with hashes from `client/release/release-build-requirements.lock.txt`. `client/runtime/pyproject.toml` must declare the same setuptools build backend version.

Changing this toolchain is a release-format/build-input change: update the toolchain contract, hash lock, pyproject build requirement and release-build tests together, then prove two-runner byte-for-byte reproducibility before approving a candidate.

## Frontend

`npm ci` er den eneste installation i CI og Render. `frontend/package-lock.json` er source of truth.

```bash
cd frontend
npm ci
npm run audit:dependencies
npm run test:dependency-runtime
npm run lint
npm run test:api-error
npm run test:remote-desktop-urls
npm run build
```

Audit-undtagelser skal være specifikke, tidsbegrænsede og dokumenterede i `frontend/dependency-audit-allowlist.json`. Nye eller udløbne advisories blokerer CI.

Status 2026-10-14: Den sidste midlertidige `brace-expansion` 1.1.21-undtagelse er fjernet efter at GitHub CI (`npm audit`) rapporterede **0 sårbarheder / 0 undtagelser**. De tre dokumenterede GitHub-advisories (`GHSA-q2hr-2g5m-vwhr`, `GHSA-qhr7-859c-m2p7`, `GHSA-6j4f-fj2g-mc7p`) angiver alle den låste version 1.1.21 som rettet. `npm audit` kører uændret og må ikke omgås; nye advisories skal behandles som fejl indtil separat verificeret.


## Lukning af frontend security-advisories (16. december 2026)

CI 49784312983 på PR #627 afviste den uventede advisory GHSA-rfgr-cjwv-66j6 (CVE-2026-137201) for den transitive, dev-only `semver@6.3.1`. Den lokale audit identificerede også GHSA-p4f5-76q4-ffq7 (CVE-2026-140097), hvis berørte Vite 8.1-range blev opdateret samme dag. Begge rettes i én selvstændig dependency-commit på den eksisterende PR, så dens obligatoriske audit-gate kan lukkes:

- `semver@6.3.2`, inden for Babels eksisterende `^6.3.1`-range.
- `vite@8.1.7`, inden for samme minor-release, og den af npm resolverede `rolldown@1.1.8` inklusive tilhørende platform-bindings. Der er ingen ændringer i produktets direkte runtime-dependencies.
- Npm-lockfilen er regenereret med Node 24.21.0 / npm 11.19.0; security-regressionstests og den eksakte Vite dependency-kontrakt følger den nye baseline. Audit-undtagelseslisten er fortsat tom; ingen audit- eller kvalifikationsgate er ændret.

Upstream: https://github.com/advisories/GHSA-rfgr-cjwv-66j6 og https://github.com/advisories/GHSA-p4f5-76q4-ffq7. Dette er en sikkerhedsrettelse, ikke fysisk funktionel kvalifikation eller releasegodkendelse.

## Produktspecifik status

Display bevarer HLS-, WebSocket-, ClientFlow- og Remote Desktop-afhængighederne. Dependency-opdateringer må ikke kombineres med produktændringer.

For ClientFlow 1.3.30/1231 er `hls.js` eksplicit release-fastlåst til `1.6.16`, som allerede er den resolverede og testede runtime-version i lockfilen. Den må ikke løftes som del af den sidste pre-freeze closure. Nyere HLS.js skal vurderes særskilt efter 1.3.30 med den fysiske Livestream-regressionssuite og målte startup/reconnect/live-edge-resultater, før en ny version kan accepteres. Dette er en release-risiko-disposition, ikke en security-undtagelse.

## Midlertidig spærring i upstream: picomatch GHSA-fc5q-39xc-vjpf (18. november 2026)

GitHubs gennemgåede advisory (opdateret 17. november 2026) markerer **picomatch <=4.0.7** som påvirket af ReDoS og oplyser **ingen patchet version**. PlanIQ Display har picomatch 4.0.5 **udelukkende i frontendens development/build-kæde**, transitivt via Vite/tinyglobby/fdir. Disse pakker leveres ikke til browserens produktionsbundle eller backendens Python-runtime. Advisory: https://github.com/advisories/GHSA-fc5q-39xc-vjpf

Kun den eksakte GHSA, den eksakte låste version `picomatch@4.0.5` og `dev-only` er accepteret frem til og med **2026-11-25**. Metafund på `fdir`, `tinyglobby`, `vite` og `@vitejs/plugin-react` accepteres *kun*, hvis hver eneste arvede afhængighed faktisk peger på dette ene accepterede fund, og alle trin er dokumenteret i `package-lock.json` som `dev=true`. Der findes **ingen generel Vite-undtagelse**. Enhver direkte Vite-advisory, ny GHSA, ekstra årsag, ulåst version, ændret produktionsscope, overskredet dato, ukendt ID eller manglende auditrapport medfører CI FAIL. `npm audit --json` kører uændret.

Remediation: Ved første officielle patched picomatch-udgivelse regenereres den eksakte npm-lock (under pinnen Node 24.21.0 / npm 11.19.0), der køres den komplette CI- og build-gate, undtagelsen fjernes, og dev-dependencies gennemgås samlet. Dette er en begrænset, risikovurderet beslutning for at holde CI operationel, ikke en erklæring om, at sårbarheden er løst. Indtil da bør Vites udviklingsserver kun bruges lokalt, og der må ikke accepteres brugerleverede glob-mønstre i buildværktøjerne.

## Lukket: picomatch GHSA-fc5q-39xc-vjpf (26. november 2026)

Den ovenstående disposition er historisk. GitHub trak advisoryen officielt tilbage 18. november 2026, fordi forholdet ikke længere klassificeres som et sikkerhedsproblem (opdateret 19. november): https://github.com/advisories/GHSA-fc5q-39xc-vjpf. CI 45790259057 rapporterede 0 sårbarheder under npm ci, men den tidligere undtagelse udløb 25. november og blokerede begge dependency-gates. Den aktive allowlist er nu tom; den særlige dormant-waiver er fjernet. Der er ikke tale om en ny patchet picomatch-version: package.json og package-lock.json er uændrede. Nye eller genindførte advisories, udløbne undtagelser og mangelfulde auditrapporter blokerer fortsat CI. Den fulde npm audit og regression skal bestå før merge. Fortsat kun betroede glob-mønstre i buildværktøjer.

## Afsluttet engangsopgradering (68N-C3)

Den tidligere `.github/workflows/dependency-maintenance-candidate.yml` var en specifik, allerede gennemført versionsmigration, ikke en generel løbende opdateringsmekanisme. Workflowet pensioneres. Nye opdateringer skal fortsat ske i en isoleret kandidat med eksplicit gennemgåede versionsmål, hash-fastlåste lockfiler, dependency-kontrakt, sikkerhedsaudit og fuld CI før merge. Hvis en ny opskrift genintroduceres under samme filnavn, kontrolleres dens Python-toolchain fortsat. Produktionens read-only smoke-test og alle faste dependency-gates bevares.

## ClientFlow Chrome maintenance (69F-I298)

Chrome is an immutable platform input, not an independent client-side APT
update authority. The installed browser must match the reviewed release lock;
Google repository opt-out and rollback behavior remain unchanged. The daily
read-only Chrome maintenance workflow checks the signed Google stable amd64
package index against the exact repository lock, using the independently
published primary signing fingerprint (https://www.google.com/linuxrepositories/).
It rejects stale/invalid signatures, unexpected package identity, same-version
repackaging, downgrades and size/hash mismatches. A newer stable package is
fetched and checked against signed SHA256/size and actual Debian control fields.
The workflow produces a non-authorizing JSON report and proposed lock; it
never commits, installs, publishes, merges, deploys or changes a client.
The optional manual transport run uses the existing locked base transport and
canonical two-build reproducibility check. The resulting candidate tar is a
workflow artifact, not release authority. Review the exact version, release
notes and candidate lock/transport together in a reviewed dependency candidate;
run full CI, exact approved build and physical kiosk/fullscreen/RD/LS/browser
refresh/rollback qualification through the ordinary release procedure. No new
Chrome version is adopted merely because upstream metadata is newer. A missing
or invalid upstream result is a failed observation, never evidence of currency.
The daily observation does not yet expose a new frontend fleet Chrome status;
client telemetry and the candidate-to-canonical-release handoff remain separate
work. No key or third-party apt repository is installed on clients.

### Operational evidence and review checklist (I298 / I299)

Physical baseline, 2026-12-13 09:43 CET, Viborg1 (client 3),
ClientFlow 1.4.15/1265: Browser Guard active; configured page reload 900s;
Google Chrome package 152.0.7977.82-1 installed, matching the reviewed lock.
APT policy showed only /var/lib/dpkg/status at priority 100; Ubuntu periodic
updates and unattended upgrades enabled, with Ubuntu security origins, not
Google. This is consistent with the intentional Google repository opt-out,
not proof that the browser is current upstream. Do not repair it by enabling
Google APT or by installing a standalone .deb on the client.

- Daily scheduled observation at 06:37 UTC (GitHub scheduling may be delayed),
  main only, read-only repository permission. Manual invocation may opt in
  to preparing the reproducible transport, without release authority.
- Retrieve the workflow artifact (retention seven days) before review.
  Preserve exact main SHA, current lock SHA, signed Release/index SHA,
  primary signing fingerprint, observed version, package size/hash and run ID
  in the release evidence. Missing artifact or failed verification is
  UNKNOWN/FAIL, never "up to date". CURRENT_LOCK_MATCHES_SIGNED_STABLE is
  only an observed package match; VERIFIED_CANDIDATE_REQUIRES_REVIEW is
  not release approval or physical qualification.
- Review key rotation explicitly against Google's published authority; never
  accept an unknown replacement fingerprint from the same untrusted response.
  A stale/invalid signature, missing package, downgrade, changed bytes under
  the same version, or unreachable repository blocks candidate admission.
  Inspect the failed job and re-run after the verified cause is remedied.
- For a newer verified version use the proposed lock and optional candidate
  transport; review the new Chrome release/security notes. Coordinate the
  canonical runtime lock, transport descriptor, staged successor identity,
  exact transport publication and two-build reproducibility according to
  [the release runbook](docs/CLIENTFLOW_RELEASE_RUNBOOK.md). Do not point
  production at an expiring workflow artifact or change the current lock
  without the matching verified canonical transport.
- Required regression coverage includes actual installed package and running
  browser version, configured automatic page reload including disabled and
  fullscreen behavior, exact URL including query/fragment, kiosk lockdown,
  graphical RD/LS with actual frames and 30/180-second lifetime, terminal,
  files, Shout, calendar, Control Room, Releases, install/reinstall and both
  Server and Local rollback. A new Chrome pin must be verified on a real
  successor including controlled process replacement, restoration and rollback.
  All existing 33 gates remain mandatory; these checks do not add a gate
  or transport authority. Up to 100 clients; no pilots; max three server
  releases and active plus two previous permanently retained client releases.
- Not yet complete: authenticated fleet telemetry comparing observed Chrome
  and reviewed target, visible update status, automated candidate-to-canonical
  release handoff, first real signed upstream workflow execution and complete
  physical successor qualification. Do not label these PASS until observed.

CI incident: I298 commit b3b67468495e1fabda0c86858a578ef184e03926,
CI run 49089098079 backend job 151001302023 at 08:49:14 UTC, failed
Static Python checks (Ruff F401, unused importlib.util in the new test).
Frontend, all four Ubuntu jobs and PostgreSQL smoke run 49089098099 passed.
I299 removes the unused import without suppressing lint or weakening tests,
and adds fixture-based positive/negative observation and no-authority tests.
The full replacement CI must complete green; fixture results cannot establish
a live signed upstream observation. Track closure in #614 and #613.

### I300 — installed Chrome inventory in Control Room

The existing Status agent now reports one bounded read-only dpkg-query sample
and the exact local active release's Chrome platform-lock version. The backend
sanitizes only the three schema fields and derives matching, differing, unknown
or stale from durable Status time (120s maximum, 5s future tolerance) and online
identity. The ordinary full detail and hot-read carry this projection, with no
new database field, endpoint or polling timer. System/Updates and Diagnostics
show installed package and active lock. This is deliberately not a measurement
of the running browser process or the latest upstream version, and grants no
update command. An old agent, unavailable package or invalid/stale sample never
shows green. The read-only same-repository PR workflow now exercises the actual
signed upstream discovery before merge, on exact PR HEAD, no secrets or write
permission. The daily main-only workflow remains unchanged in authority.
Actual upstream observation and automated canonical candidate handoff remain
open until independently verified; physical telemetry testing is required.

### I301 — actual signed repository verification boundary

The first same-repository PR live observation (run 49090280475, job
151004966886, 2026-12-13 09:01:45 UTC) failed in validate_signature_status
*after* successful gpgv execution. The original exception did not identify
the rejected status token; the precise upstream token is not proven.
GnuPG's documented KEYEXPIRED token may refer to an unused subkey; it is
not evidence of an expired actual signer. Require one correlated GOODSIG
and VALIDSIG, reviewed primary fingerprint, strong hash and successful
process exit. Reject EXPKEYSIG, EXPSIG, REVKEYSIG, BADSIG, ERROR and other
explicit invalid-signature states, reporting only fixed rejected codes.
Fixture tests cover unused expiry, expired/revoked signer, missing good
signature and mismatched signer. Source: https://github.com/gpg/gnupg/blob/master/doc/DETAILS
(KEYEXPIRED and EXPKEYSIG). Live verification must still pass; no package
or authority is admitted on a failure. No lock or client changes.

### I302 — reviewed candidate transport preflight

Live same-repository PR run 49090494531, job 151005652072, 2026-12-13
09:03:57 UTC, verified Google's actual signature and reported candidate
159.0.8154.58-1 (amd64, 151925020 bytes, SHA256
5ab9d93f3a84a2b1d9b5f40ef0561a5f67a242c073988054654f97ba2fa98e9a).
Locked package remains 152.0.7977.82-1. The unrelated/unspecified expired
key diagnostic was observed; the actual signer passed. Same-repository PR
observation now automatically requests the existing reproducible transport
builder for a newer verified package, using the exact current descriptor,
without changing the authoritative lock, staging a release or publishing a
release asset. Daily main observations remain lightweight; manual dispatch
may opt in to transport preparation. Tests assert base-lock binding and
new-lock/transport digest binding and no release authority. A successful
transport is a review artifact only. The canonical successor lock and
transport publication still require coordinated admission and green CI;
do not install Chrome 159 or claim physical PASS from discovery.

### I303 — canonical transport reconstruction without additional publication

Actual I302 observation run 49091630692 (job 151009244346, 09:16:10 UTC)
verified candidate 159.0.8154.58-1 and produced reproducible transport
233021440 bytes, SHA256 aed5aadad812375f9907c56dac7acb2dc240487410d3595d0938177f6b91c31a,
proposed lock SHA256 4d874a97750adf42caea26ef3339b6598092cde0ee3215959d376c4568190f68.
All eight I302 CI jobs succeeded. The committed active lock remains unchanged.
The Chrome observer now emits a paired schema-2 proposed automatic-build
transport binding whenever it has a verified transport and actual workflow
run ID. It binds the new lock, exact existing reusable base URL/hash, final
transport hash/size, observation source and run ID. It grants no authority.
The canonical automatic dispatcher understands the same source-reviewed
binding; canonical preflight regenerates from the immutable base plus the
exact lock's Google package URL and checks the final size/SHA256, then uses
the existing materializer and independent build gates. Legacy schema-1
published transports remain supported. No PR artifact download or extra
transport publication is required by the canonical build. The PR workflow
exercises this exact reconstruction against the proposal and compares actual
TAR bytes, without installing or publishing. Adopt the proposed lock and
binding together only after review, including Chrome dependency and shared
browser-profile upgrade/downgrade compatibility; the ordinary staged release
identity and green main CI remain independently mandatory. This change does
not itself adopt Chrome 159 or grant a build/approval/deployment permission.

### I304 — release workflow contract regression

I303 actual Chrome workflow 49092641208 (job 151012422926) verified the
same 159.0.8154.58-1 candidate and reported
CHROME_CANONICAL_TRANSPORT_RECONSTRUCTION=PASS at 09:27:09 UTC.
Canonical CI 49092641234 failed two backend contract tests (job
151012423107, 09:30:47 UTC) because they matched the obsolete display name
of the renamed transport step. I304 asserts ordering of the executable
transport command and the unchanged materializer relative to the actual
source/admission checks instead of depending on the display label. No
release workflow or authority change. All other I303 jobs were green.
Replacement full CI remains required. No new physical qualification or
Chrome adoption is inferred from this evidence.

### I305 — source-reviewed Chrome candidate and version-fenced browser storage

I304 all eight CI jobs green, including Chrome run 49093216094, job
151014203358, actual canonical reconstruction PASS 09:33:10 UTC. The exact
proposed lock (4d874a97750adf42caea26ef3339b6598092cde0ee3215959d376c4568190f68)
and binding (cf5f38bb00bb4136484a0cdb21b57ab9c3ffbd372c045bfca094b2790daee620)
are paired on the review branch, not main or an approved release. The PR
workflow independently reconstructs and materializes this committed recipe.
Existing 152.0.7977.82-1 uses the legacy profile/XDG paths so predecessor
releases can roll back without consuming newer Chrome data. Every other
exact Debian version uses a separate owner-only profile and XDG subtree;
no automatic copying, migration or deletion of previous-version state.
The first launch for a new version uses a new profile (site sessions,
cookies and caches may need to initialize again). On rollback the old
version sees its own existing state. Explicit reset affects only the
active version's profile as before. No automatic deletion of older
profile trees is introduced; disk use and retention of inactive profile
data must be assessed separately from the three-release archive limit.
The runtime checks installed dpkg identity against the active release
lock before profile selection and verifies actual running executable
inode and local CDP Chrome version before navigation; local runtime
status only records a running version tied to the observed process.
No physical compatibility claim from mocked tests. Validate real kiosk
URL/consent/content, actual running version, RD/LS, cursor 5s, calendar,
refresh and both rollback sources on the next ordinary release cycle.
No new release identity, approval, installation or deployment is created
by this source-review pin. Do not change any approved historical lock.

### I306 — reconcile I305 regression contracts

CI 49094596035, backend job 151018584415, reported eight failures after
I305. The exact candidate pin is now reflected in the second independent
platform/builder contract; fullscreen/document test fixtures model the
new PID-bound Chrome identity and reject stale identities; first-run
fixtures exercise the release-bound legacy profile and XDG selection;
SingletonLock tests pass the explicit selected profile; and the CDP
source test inspects the actual launch argument list rather than matching
an unrelated profile-preparation argument. It also checks that running
version verification precedes navigation. No runtime authorization or
protection is relaxed. Full replacement CI and physical upgrade/rollback
remain required; this correction is not a physical PASS.

### I307 — model the real systemd state directory in first-run regression

I306 CI 49096730017, backend job 151025352422: 1 failed, 5735 passed,
2 skipped. The other seven previous failures are resolved; frontend,
all four Ubuntu jobs, PostgreSQL and Chrome-maintenance passed. The
remaining first-run fixture used __new__ and omitted the existing
service-owned StateDirectory. Production systemd explicitly creates it
with mode 0750. The fixture now creates that exact root and checks that
it is preserved, with XDG root/children private at 0700. Added negative
regression cases for a missing, group-writable or symlink state root.
The unchanged directory guard was exercised in an isolated extracted
Python reproduction: all three unsafe roots rejected and the 0750 root
with 0700 XDG children accepted. This is not a full repository pytest
run or physical proof. No runtime code, permissions or release authority
changed; require complete replacement CI before proceeding.
