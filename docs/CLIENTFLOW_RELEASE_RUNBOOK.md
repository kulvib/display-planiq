# ClientFlow release runbook — current operational workflow

See [I670 · Distribution qualification](CLIENTFLOW_I670_DISTRIBUTION.md) for the post-promotion review, disposable lab and remaining release gates. The [preparation audit](CLIENTFLOW_I670_DISTRIBUTION.md#i671--preparation-evidence-at-the-reboot-boundary) identifies missing original runtime receipts on 1250–1252 and 1254 when targeting 1273. All 22 supported sources remain required.

See [I669 · Isolated compatibility and closed promotion](CLIENTFLOW_I669_CLOSED_PROMOTION.md) for the 1273 evidence, new archive protocol, separate operator decisions and restart procedure.

See [I668 · Formal release review](CLIENTFLOW_I668_FORMAL_REVIEW.md) for the 1273 technical decision, approved archive replay and remaining distribution requirements.

[I667 · Machine acceptance and closed promotion review](CLIENTFLOW_I667_MACHINE_ACCEPTANCE.md) — For the current 1273 evidence, failure handling and read-only closed catalog review, follow this procedure after live qualification.

Status: 2026-12-14, I335 documentation review for draft 1267; historical I309 gate index preserved; engineering workflow
originated at 69F-I49. This is the current step-by-step entry point for
engineering releases; the [mandatory compatibility policy](CLIENTFLOW_RELEASE_COMPATIBILITY_POLICY.md)
defines the safety and evidence requirements, and the [canonical procedure](../CLIENTFLOW_RELEASE_PROCEDURE.md)
describes the underlying build and transaction contracts. Historical phase notes are evidence,
not instructions to repeat old pins or pilot operations. This runbook does not itself grant authority.

## December 20, 2026 — I440 draft-only source checkpoint

Proposed next source identity: 1.4.18 / 1268. Registry revision 17 remains
closed on 1267, with retained releases 1255/1266/1267 unchanged. Source
preparation is not archive identity reservation or a build admission. The
canonical exact duplicate-build/archive check, reviewed predecessor and
applicable CI admission remain mandatory before a future authorized build.
No merge, build, approval, publication, registration, deployment, installation,
ordinary distribution or reset of qualification attempts is authorized by this
checkpoint. The latest official physical report (50486421173) remains 29/33
on 1267; no test result may be transferred to another runtime or release.
See [I427–I440 regression evidence](CLIENTFLOW_I427_FUNCTIONAL_RDP_DIAGNOSIS.md).
The dated historical checkpoints below are retained as such.

## 1. Operator boundary and release identities

- GitHub main is source of truth; review actual main, exact green CI, Render and installed-client
  observations. No guessing, no routine pilots, no private staging. The current physical client,
  Viborg1 (client 3), is a test client. There are no production clients at this checkpoint.
- Prefer automatic engineering workflows; explicit GitHub or Render upload, approval, test and
  deployment actions are acceptable. Never require technical approval, physical acceptance,
  promotion, signing or recovery confirmation in the ordinary frontend. The superadministrator
  only selects and confirms Update or Rollback and observes automatic per-client status.
- Treat backup and release as independent lifecycles. Backup/restore test coverage inside the
  PostgreSQL smoke job is not a request for a backup or a release authorization dependency.
- Keep source commit, release identity/version/sequence, runtime lock, candidate digest, installer
  digest, approved TAR digest, approval reference, build run ID, approval run ID and archive
  metadata distinct. A GitHub Actions ZIP digest is not the approved TAR digest. The source,
  audit, approval-dispatch, archive-dispatch and deployed backend/frontend commits may differ;
  preserve their individual provenance. A successful CI on one is not proof of another.
- A technically approved artifact for closed engineering verification is not an ordinary selectable
  release. Do not mark an unperformed physical, protocol, rollback or promotion check PASS.

The [current 33-gate index](PLANIQ_DISPLAY_69F_C_QUALIFICATION_GATES.md)
maps the independent producers, state boundaries and I309 handoff.
It explicitly distinguishes source CI from current physical observation,
and the existing protected ordinary browser runner from the keyless
read-only machine surface. The fully unattended ordinary-equivalent
producer is not established by source CI. Do not change trust or gate
criteria to obtain a green report.

## 2. Workflow inventory and when to run each

The [canonical GitHub Actions inventory](GITHUB_WORKFLOWS.md) documents every current
workflow definition, trigger, input, dependency, permission and output, plus historical
sidebar entries. Review actual current source and Actions state before each release.
The historical 1259 checkpoint had 13 active workflow definitions; I335 inventories 20 current YAML definitions (registry state separately checked where available). No historical
sidebar entry or old draft authorizes a pilot, deployment or new release.

Full CI dispatch is the deliberate release-checkpoint option when a fresh complete Ubuntu proof
is required; normal PR/push scope classification may legitimately skip unchanged host jobs.
Never mark a skipped job PASS. Prior executable proof may be reused only after checking exact
unchanged relevant inputs and proof provenance. Manual CI is supplemental; it does not replace
the required successful canonical **push** run. The same applies to independently reviewed
browser and platform evidence. A failed, missing or stale required result blocks the relevant
next state transition.

## 3. Source and candidate

1. Read actual GitHub main and applicable changes; verify version and sequence, support list
   independent of server retention, current registry, catalog, security policy and source gate.
   Review old client wire/API/DPoP, database, identity, configuration, local state, rollback and
   recovery compatibility. Update affected README, policy, runbook, canonical procedure and
   installation/rollback docs together; update tracked SHA256SUMS. No version range alone
   certifies an edge.
2. Run affected PR CI and specialized jobs. Merge only green, verify exact green main push.
   Do not deploy merely because documentation or a test changed.
3. Reuse the exact source-independent runtime lock/transport if unchanged; otherwise qualify
   and pin new input bytes first. Never silently upgrade Python, Chrome or wheels.
4. Verify automatic build admission; if manual start is needed, use canonical release-build
   with exact green main SHA, runtime_inputs_url and runtime_inputs_sha256. Check all jobs and
   read REPRODUCIBILITY.json and exact hashes. Preserve the unapproved handoff; avoid rebuilding
   if later commits only alter audit/docs. If candidate bytes must change, use the reviewed
   source/identity rules, never replace approved bytes under the same identity.
5. Run exact archive preparation matrix with build_run_id from the actual successful build.
   Check every individual row and complete scope, not only a green workflow icon. Require
   preparation, staging, wrong hash/unsigned denial, identity and high-water preservation,
   idempotency, isolated activation, injected failure/recovery and durable failure evidence.
   Verify the exact candidate SHA, source archive digests, audit source, policy digest, run and
   environment. Use the exact historical exception/runtime contracts. The historical six-source checkpoint covered 1250/1251/1252/1254/1255/1256; 1253 is historical qualification-only. Derive current reviewed predecessor scope from the registry and executable matrix.
   This list is not proof that every supported installed identity is covered. Verify actual
   supported inventory separately. Simulated service health is not physical certification.
6. Apply the full compatibility policy: actual authenticated mixed-version protocol and state
   compatibility, required functional health, recovery, rollback, capacity and tenant isolation.
   Existing synthetic CI proves its own contracts, not actual installed historical fleet behavior.
   Do not infer direct_forward_certified from a passing preparation matrix. Missing actual
   engineering evidence remains a blocker for ordinary approval/distribution.

## 4. Technical artifact approval and immutable archive

1. Closed engineering verification may require technically approved bytes. On GitHub main,
   start Canonical ClientFlow release approval with expected_source_sha,
   expected_candidate_sha256, expected_installer_sha256, approval_reference and
   approve_release=true. Record the successful approval run ID, exact APPROVAL.json and
   approved TAR SHA-256/size. Approval transforms the exact reproducible candidate; it
   does not grant release registry/catalog or deployment authority. Before ordinary approval
   all mandatory compatibility evidence must be complete.
2. Verify current main push CI, source CI and approval-dispatch commit CI. The approval
   workflow dispatch commit can be newer than the candidate source because later reviewed
   evidence did not rebuild the package. Verify same-repository main run, canonical workflow,
   successful completion, original successful canonical build, Git ancestry
   source <= approval dispatch <= publication main and unchanged reviewed approval workflow
   definition. Reverify the exact handoff metadata, original source, approval reference,
   TAR bytes and embedded installer/payload independently. A change to the approval workflow
   definition requires reviewed reconciliation, not a bypass.
3. Start Archive exact approved ClientFlow bundle to GitHub Release with approval_run_id,
   expected_source_sha (candidate source, NOT approval dispatch SHA),
   expected_approved_sha256 (TAR, NOT ZIP), expected_approval_reference and
   confirm_archive=true. The canonical transport-only tag is
   clientflow-VERSION-SEQUENCE-approved-transport; archive asset
   clientflow-approved-VERSION-SEQUENCE.tar. This GitHub prerelease flag is a transport
   designation, not a pilot. Do not publish a second tag or overwrite mismatching bytes.
4. Require archive workflow PASS, exact asset ID/tag/size/digest/source and independent
   approved archive download and byte verification. The existing managed archive byte audit
   requires reviewed extension for the incoming 1257 target before it can verify 1257.
   Preserve evidence and keep ordinary authority closed.

## 5. Registry, Render delivery, client transactions and final release

The following are required engineering steps, not assertions that the current transitional
implementation has achieved the permanent workflow.

1. Reconcile current closed registry/catalog/control, actual authenticated client inventory,
   pending deployment/rollback/recovery state and exact archive evidence. Do not promote
   a failed predecessor merely to satisfy a source-pinned planning function. Generate the
   reviewed successor/closed verification plan, preserving all historical rows and edges.
   Explicitly certify only proven direct source edges. No ordinary admission or pilot.
2. Before any mutation, require independent archive audit including the new target, actual
   Render capacity and safety policy, protected source/rollback dependencies and lock/journal
   consistency. Central ordinary store maximum three; bounded transient staging/recovery
   bytes may be required. Do not delete the active client source or last recovery artifact to
   make room. Block safely on insufficient disk. Do not couple backup to release rotation.
3. Merge reviewed implementation and registration changes after required CI/byte audit.
   Deploy Render only when actual runtime code/configuration requires it. Verify exact
   deployed frontend/backend commit and database health. Use read-only Production smoke
   after both match, not against an intentionally older running commit.
4. Use the existing authorized closed engineering update path on Viborg1 (test client 3)
   without ordinary fleet or fresh-install admission. Verify exact reviewed target installation, authenticated
   outcome, correct identity/configuration, reboot, kiosk auto-login, online presence and
   retained local/source evidence. No manual frontend technical approval.
5. Execute authorized Server rollback to the exact older approved package, verifying server
   download/preparation even if local copy exists, then authenticated forward reinstall.
   Verify local-only rollback to a compatible retained local release and automatic failure
   recovery; ensure high-water, secure authorization, journal/reboot, stale/duplicate handling
   and protected dependencies remain correct. Do not silently substitute local bytes for
   unavailable Server bytes. Restore the intended active release using approved authority.
6. Verify all real functionality: System, network, diagnostics, configuration, status updates,
   native Remote Desktop (auto-connect/login, interaction, zoom/1:1/fullscreen, resolution,
   inactivity), Livestream (HLS/fMP4, generation, tab timing, resolution, proportions),
   simultaneous RD/LS, Terminal, files, Shout out, kiosk and reboot/recovery. Review
   actual evidence, including authenticated backend protocol and persisted state; a synthetic
   or browser fixture test cannot certify these. Resolve failures before progression.
7. Only after all mandatory policy evidence is satisfied, verify/review technical promotion
   authority in GitHub/Render and safely close transition/rotation; allow ordinary Update and
   Rollback only for verified eligible clients/versions. Verify accurate UI and permissions,
   automatic progress, recovery and local/server choice. No pilot, backup gate or manual
   technical frontend approval. Record final exact evidence and close 69F only when complete.

## 6. Current checkpoint: 1257, 2026-12-05

| Evidence | Actual verified result |
|---|---|
| Candidate | clientflow-1.4.7-seq-1257; source 8e533d46b7698abaef57aab485ff2436fd1da780 |
| Reproducible build | #64, run 47425563135, five jobs PASS |
| Candidate SHA-256 | ec10e40f0462b54a3d695355656b2e64f3c80bbb9d8c8ec352dc707658d511b5 |
| Installer SHA-256 | 3dda4e7f872c87af474ecb975094d3a4939d5a75f81bb150bcb823fa2e4f0447 |
| Candidate preparation matrix | #5, run 47508620310, six individual PASS; isolated activation/recovery, actual host health and direct_forward_certified remain false |
| Source main CI | #2618, run 47424812525, platform PASS; preclaim skipped by scope |
| Prior full host CI | #2614, run 47420276706, both Ubuntu proofs PASS |
| Latest reviewed main CI | #2626, run 47507824030, 4 applicable jobs PASS, two host jobs scope-skipped |
| PostgreSQL smoke | #978, run 47505915149, PASS |
| Managed archive audit | #173, run 47419545996, three jobs PASS; 1257 not included |
| FreeRDP pinned proof | run 46016976607, native WASM build and Chromium PASS; reviewed asset/probe Git blobs match current main |
| Technical approval | #44, run 47509207684, PASS; approval dispatch 17ec9ecd666a9a255ec4b5fc11cd64b9ab7f654c |
| Approved TAR SHA-256 | cddf54a983f54337dc450c5ee43b9f9c99f5635e3dc83347ea085aa9202ec68c |
| Approved TAR size | 224286720 bytes |
| Approval reference | ClientFlow-1.4.7-1257-build64-matrix5-closed |
| Archive | #15, run 47512393053, PASS; GitHub release 470246139, asset 836339001, exact TAR SHA-256/size verified through GitHub metadata |
| Runtime authority | Closed; catalog stable 1255, registry edge 1255 -> 1256 revision 6, retained 1254/1255/1256 |
| Render | Verified backend LIVE on 8124e35192bef703d0865ef704d03db550601b8c; no further deployment required for audit-only changes |
| Physical qualification | 1257 not installed; real rollback/reinstall/recovery and functionality pending |

Special 69F final engineering checkpoint before archiving: after the reviewed archive provenance
fix is merged and push CI passes, explicitly run main CI (manual full host proofs), main
PostgreSQL smoke, managed archive byte audit and Livestream real Chromium MSE proof. These
are deliberate extra final verification runs; do not make redundant full rebuilds mandatory
for every unchanged release input. The first three do not qualify 1257 archive bytes that do
not yet exist. Standalone Livestream proof history was not independently established for this
checkpoint, so run it fresh. FreeRDP pins and previous proof were verified; no manual upstream
rebuild unless input/recipe changes or the pinned proof fails. Once these four checks are green,
archive the existing exact approved 1257 TAR. Extend the archive audit to 1257 and complete
the remaining closed engineering and ordinary-readiness gates separately. Do not rerun
release-build or release-approve simply because the audit implementation/main commit changed.


## 7. 69F-I43A — archive and corrected rollback proof

The four final-checkpoint workflows ran on 8124e35192bef703d0865ef704d03db550601b8c:
CI #2629 (47511826160) 6/6 PASS, PostgreSQL #980 (47511867081) PASS,
archive audit #174 (47511891019) 3/3 PASS, Livestream MSE #14 (47511904188) PASS.
Archive #15 then passed. The managed byte audit now adds a fourth job for
1257. It independently re-downloads exact approved 1255/1256/1257 TARs,
checks tag, source, approval/dispatch/build/archive run provenance, asset IDs,
size/hash, manifest and source-tree evidence, and compares short and deep
runtime reconstruction using release-library code unchanged from 1257's
source. The JSON report alone is uploaded. All actual results remain pending
until the job runs successfully. No registry record, rotation or client
installation is authorized. The current generic successor planner requires a
promoted predecessor; 1256 is not promoted, so a separate reviewed closed
correction transition is needed. Do not promote it just to satisfy that planner.


## 8. 69F-I43C — closed correction review, not promotion of 1256

Independent archive audit #176 (run 47516737122, job 145663848159) passed all
four jobs. Actual 1257 asset 836339001: manifest SHA256
2861bdfd31855f09401c77a9fd7d0ab3e4ce363ea40ae7db8a99869bb0888c97,
source-tree SHA256 832d91b9e49ea058fec2a9c2d32b6019126a096748b43412b2ddb80d1f1ba9a0.
All 1255/1256/1257 short/deep reconstructions are relocation-equivalent.
Production smoke run 47517212947 passed. The Render 69F-I43B read-only terminal
observation on 347f1cfbdef68d6237509c90448c1d31c68550ca reports three exact retained TARs, 1,084,018,688 bytes
available against 291,395,584 needed, no DB blockers, stable 1255 revision 6,
and sole online client 3 on 1256 with authenticated floor 1256, previous 1255
and 11 retained local identities. No writes or authority changes occurred.

The reviewed correction compiler uses that historical observation and the
actual archive report, checks a fresh CI byte/reconstruction report, preserves
all historical registry/approval/edge and archive rows, and produces only a
non-authorizing draft: retained 1255/1256/1257, stable 1255 unchanged, new
closed control revision 7, proposed engineering source 1256 -> 1257 for
Viborg1. The primary 1255 -> 1257 edge in the draft is a structural closed
catalogue binding, NOT ordinary compatibility certification. No old
release is promoted. No local release is pruned. No registry/catalog
file is replaced or active control mutated. The existing ordinary rotation
executor intentionally rejects this different review mode. A separate
history-compatible machine order scope and crash-safe control rebind,
startup rotation/recovery integration, fresh locked authority and actual
physical verification are still required before installation or ordinary
release. The new registry/old control combination is blocked and must not
be treated as a completed cutover. Backup is not part of this artifact
transition. No pilot workflow, no private release channel, no manual
technical frontend approval.


## 9. 69F-I43D — closed correction transaction implementation

PR #535 and CI #2632, PostgreSQL #982, archive audit #177, main CI #2633 and
automatic build admission #9 passed. The review fingerprint is
08feda652ea665a5ab50cbe4b4709e3aba674b57210e63aaca2434ecf7be2b2b.
The correction transaction now has a distinct executable filesystem plan:
reuse descriptor-bound mount/store locks, exact hash checking, durable intent,
parking, publication, original-state restore and immutable terminal receipt.
The receipt records closed revision 6 (stable 1255); only after re-verifying
all final and recovery bytes may the caller-owned PostgreSQL transaction CAS
revision 6 -> 7, leaving stable identity and all admission flags unchanged.
A lost DB commit response is reconciled from the actual control and receipt;
already-rebound mode is inspection-only. Tests exercise real temporary files,
SIGKILL at each durable checkpoint, original-state recovery, corrupted bytes,
and actual disposable PostgreSQL rollback/commit/re-entry. This implementation
is not yet wired into Render startup, live locked authority collection or the
new machine installation/rollback scope. Do not deploy the proposed registry,
advance the DB revision or run this module manually on Render. No changes to
approved 1257 bytes, ordinary release authority or local inventories.


## 10. 69F-I43E — startup and peer authority integration

PR #536, corrected CI #2635 (47519441353), PostgreSQL #984 (47519441311),
main CI #2636 (47519855123) and build admission #10 passed. The new startup
coordinator recognizes only the exact old and draft registry fingerprints,
reuses the pinned predecessor receipt, verifies prior retirement journals,
downloads independently verified affected archive bytes off the mount, and
holds the real mount/store fences through the peer PostgreSQL commit response.
The local display_app worker re-reads the closed control and actual client
history, checks quiescent release authority and a fresh authenticated old
registry survey, and accepts only the exact forward receipt before the revision
CAS. The root re-verifies bytes/receipt/control before requesting commit.
EOF or a missing commit rolls back the database transaction. A completed
receipt and rebound control are reverified on restart without new staging.
An original-binding interrupted intent can only restore original bytes.
Forward correction remains source-disabled; the current registry is unchanged.
A stale survey before revision commit stops forward startup; do not bypass it
or reinterpret an immutable forward receipt as an old-registry restore receipt.
This remaining extended-outage recovery path requires explicit engineering
review before activation. The first machine-installation path now recognizes separate immutable 1256 and
1257 bindings, selects the installed 1256 engineering source rather than the
primary stable 1255 source, and scopes attempt deduplication to the exact target.
Creation of 1257 orders is separately source-disabled. Historical 1256 receipts
remain unchanged and validate without a current readiness gate. Correction
rollback/reinstall scope, archive reference update, extended-outage recovery and
final activation source review are still needed. Do not deploy merely for the CI changes.

## 69F-I43F — closed correction recovery and rollback/reinstallation scope

The existing root-owned exact rotation intent or forward completion receipt
distinguishes restart recovery from new admission. Resume revalidates the
actual staged, parked and active bytes and exact closed control under the
existing filesystem and PostgreSQL locks; current security policy,
quiescence and durable installed identity remain required. Only a genuinely
new transaction requires a fresh online authenticated survey and independent
archive download. An absent, conflicting or invalid journal/receipt never
authorizes offline initial admission; a stage-only interruption without a
journal must obtain fresh evidence before continuing.

The machine-owned Server rollback and equal-high-water reinstallation use
the exact 1256 -> 1257 engineering edge, not the structural 1255 -> 1257
stable edge. The original 1255 -> 1256 order identity remains valid for
historical reconciliation. The distinct 1257 archive reference adds the
verified asset from independent archive audit 47516737122, job 145663848159,
without modifying historic rows. All ordinary human rollback/update gates,
the current registry, and both source-disabled corrective activation and
first-install flags remain unchanged pending live verification. This is
implementation awaiting CI and live proof, not physical qualification or
permission to open ordinary release authority.

## 69F-I43G — activation-compatible audit, runtime observation and live preflight

Historical 1254/1255/1256 archive, dispatcher and reconstruction checks use
their exact frozen registry identities after the closed corrective registry
switch. They reject any other successor or open authority; historical
verification cannot become live rollback authorization. Generic archive
verification checks the distinct 1257 approval-dispatch commit against
the pinned candidate identity.

Periodic machine observation now selects the exact closed correction scope,
the actual 1256 engineering source and the 1257 target. Historical runtime
observation remains unchanged. No check certifies a missing physical
operation or claims an ordinary compatibility edge.

On the history-compatible deployed predecessor, the read-only Render
preflight runs as display_app with the exact deployed commit:

```sh
gosu display_app env DATABASE_URL="postgresql:///display?host=/run/display-postgres" \
  PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="/opt/display/backend:/opt/display" \
  python /opt/display/scripts/clientflow_closed_correction_preflight.py \
  --expected-commit "$RENDER_GIT_COMMIT"
```

It verifies the exact old and proposed bindings, retained store, capacity,
closed DB dependencies, current authenticated survey and exact release
source CI. It emits only bounded observations and PASS_NOT_AUTHORIZED.
It must not be used as an execution grant; initial rotation still repeats
fresh checks under root/store/DB execution locks. No source flag, active
registry, catalog, release bytes or ordinary distribution authority is
changed in this history-compatible package. Do not claim physical 1257
qualification until the actual installation and rollback/recovery pass.

## 69F-I43I — closed corrective 1257 activation

Authenticated Render preflight 69F-I43H passed on 2026-12-05 at
14:04:55.683343 UTC, exact live predecessor 9925c68be503df3727a330b35d61ebb1830d6c6d.
The actual physical client 3 was installed on 1256 at high-water 1256,
with 11 local releases; server had 1254/1255/1256, control revision 6
and stable 1255. Available bytes 1083936768 exceeded the required
291395584. Original release source CI run 47424812525 passed.
The bounded historical observation is recorded in
docs/CLIENTFLOW_1257_LIVE_PREFLIGHT.json; it is not an execution token.

This source change publishes only the exact closed corrective registry
08feda652ea665a5ab50cbe4b4709e3aba674b57210e63aaca2434ecf7be2b2b and enables the root correction and exact client-3 installation
gates. It leaves the standard catalog, all ordinary control flags,
historical approvals, immutable archive bytes and signing trust unchanged.
The root coordinator must repeat fresh inventory, DB and byte checks
under its startup fences. It rotates to active server 1255/1256/1257,
commits the exact revision-7 control CAS and exports its process-local
proof only after the durable receipt and transaction commit. Automatic
first-install admission separately requires the new authenticated survey,
exact source CI, verified store and startup proof; server rollback and
reinstallation remain exact machine transactions.

Merge only after all PR workflows pass and verify green main CI. Deploy
the exact merge commit from main. Do not manually edit the database,
replace TARs or run a second coordinator. If startup denies initial
admission before durable intent, restore the verified predecessor runtime
and obtain new authenticated evidence; never extend survey expiry or
override security. After a durable forward completion use the corrective
runtime to resume the CAS; do not roll back to the old backend. Inspect
actual startup receipt, database control, active store and client order
before claiming success. Do not delete parked recovery bytes manually.
The active three-release store is not proof of retirement of all aliases.

Historical revision-6 tests select the pinned old registry explicitly;
the real revision-7 source activation has separate regression tests and
the real single-node candidate still has its fail-closed startup test.
No physical acceptance, local rollback, general compatibility certification
or ordinary Update/Rollback authority is granted by this source change.

### 69F-I44B — Immutable runtime after privileged Python startup

On 5 December 2026 the physical 1257 installation succeeded, then the
selected Server rollback stopped before signed execution: the idle root
controller used isolated Python without -B, and the original runtime and
release library acquired 253 extra cache entries. Exact independent source
and manifest digests and the locally recorded preparation seals matched
after projecting out only these entries. The controlled recovery under the
controller and transaction locks quarantined them, verified both unmodified
seals and the original dispatcher, and preserved the state, high-water and
rollback journal. The client subsequently acknowledged expiry cancellation
over the authenticated endpoint. No rollback success is implied.

Never recursively chmod, overwrite a preparation seal, delete a reservation,
or mutate approved release bytes to resume an interrupted rollback. Preserve
any quarantined evidence until a separately reviewed cleanup. Prepared or
approved expired operations are not automatically retryable under the current
machine policy; do not broaden that policy merely to bypass this incident.

The successor source explicitly disables bytecode for the isolated controller,
uses a sealed direct dispatcher on the journal-free path, and provides
PYTHONDONTWRITEBYTECODE at canonical service launch. Preserve the existing
helper and generated console-script shebang format for historical staging and
RECORD reconstruction. Check the original runtime preparation receipt again
at stable promotion and at live service health (including post-boot health).
A new release must have a preparation seal; historical records without seals
are not silently backfilled. The source change is not a new approved artifact:
a distinct successor identity, exact CI, independent archive qualification,
and physical verification are required before distribution.

### 69F-I45B — prepare the distinct cache-safe 1258 source

Physical read-only re-observation on Viborg1 found 38 source bytecode files
in two directories and 116 runtime bytecode files in 15 directories under
1257. Both independently projected digests matched their original references;
the unprojected source and runtime integrity checks failed. The 1256
manifest, bundle, source and runtime seal checks passed. Do not treat the
diagnostic projection as an accepted seal or repeatedly clean the active
package as routine release management.

Advance only the source identity to 1.4.8 / 1258, retaining the reviewed
PR 544 launch and health fixes. The unsigned candidate gate pins the actual
closed revision-7 registry, approved 1257 archive evidence and launch
definitions. Existing exact 1257 build/handoff and historical matrix
contracts remain independently verifiable. The 1258 matrix additionally
downloads and exercises the approved 1257 source using the existing
credential-free isolated transaction path. All seven ordinary source
archives must pass; no historical source range implies approval.

The catalog, registry, release authorization, trust files, signer, runtime
inputs, existing approval bytes and Render configuration remain unchanged.
An exact green main push may dispatch the unsigned canonical build only.
Do not publish, authorize installation or change any local state on the
basis of source eligibility. Independently verify the resulting candidate
and archive before registering it. Preserve all old receipts and use the
existing guarded recovery, rollback and retention mechanisms; there is no
new pilot, backup dependency or private staging environment.

### 69F-I45C — retain the exact 1258 candidate after audit-only correction

Canonical build 47550490076 (source 10d61ed265b985f124aa9b6b7ce3aebb0323c291)
passed all five jobs. Candidate SHA-256:
53e4f146fcf27a11cb94a4f05b976e19f8eec029360b3da1f93055f2a6749a4f.
Installer SHA-256:
c2dad2d015f618251066e98c04d3b6614c9f0a5e539f0de2c377dc4bae77a5ab.
Matrix run 47553997083 failed on canonical approval provenance: the
1257 approval dispatch is the previously reviewed 17ec9ecd666a9a255ec4b5fc11cd64b9ab7f654c,
not the immutable 1257 source 8e533d46b7698abaef57aab485ff2436fd1da780.
Reuse the managed archive verifier's exact registered-dispatch binding for
both metadata observations. Require the exact 1257 snapshot and approval
row, the pinned dispatch SHA, main branch and successful canonical workflow;
do not infer the expected SHA from the live response or relax checks.
After green correction CI, dispatch the compatibility matrix on current main
with the original build run ID. Do not rerun the old failed workflow at its
old audit commit or rebuild 1258. No release authorization changes.

### 69F-I45D — approved 1258 archive and protected correction planning

Build 47550490076, seven-source matrix 47555214196, approval 47555895826
and archive 47556213611 passed. The immutable 1258 asset 837833025
(224296960 bytes, SHA-256
d87969671a26e9be1d9144060717d288bad8a7fc76c86a40860e95141392c824)
is a technical archive only. Independently download it and the exact
retained 1255/1256/1257 archives, recheck dispatch and byte identities,
and reconstruct under the approved 1258 runtime source in both ordinary
and long-path workspaces. Record actual CI evidence before registration.

The closed correction planner must preserve the stable 1255 and the
installed 1257 while staging 1258, so the proposed outgoing active-store
package is 1256, not 1255. This exception is limited to a closed
correction with exact authenticated inventory, high-water and protected
dependencies. Ordinary latest-three planning remains unchanged. Keep
the approved 1256 archive; do not delete parked or local bytes manually.
The synthetic planning test is not a current Render observation.
A fresh authenticated preflight and reviewed history-compatible execution
binding are still required; no registry, control, rotation, or installation
authority is opened by this change.

### 69F-I45E — shared closed fleet successor plan

The 2026-12-05 19:19:43 UTC read-only Render preflight passed at
ee39b10d5d3053d20720f8f5b75b464bab9456b4. It observed closed revision 7,
durable authenticated installed 1257/high-water 1257, 12 local records,
no database blocker, no pending rotation, exact retained 1255/1256/1257
and 859262976 bytes available (291405824 required). It grants no mutation.

Use the version-neutral closed fleet successor planner rather than creating
another designated-client correction rule. It binds provisional source
edges to exact independent archive matrix rows; no version-range inference.
The staged review combines the actual seven PASS rows from matrix
47555214196 and archive job 145790474074 in run 47557337047 with the
observed preflight. It retains all approved archives, proposes three
active server artifacts, preserves the closed standard and active
predecessor, and works for mixed-version fleet inventories (tested at
1/25/50/100 synthetic identities). Existing managed order limit and queue
parallelism remain unchanged. Unknown inventory, high-water conflicts,
missing archive proof, revoked sources and protected dependencies deny
the plan. Offline status alone is not proof of installation; the existing
authenticated collection/freshness rules still apply at execution.

This is a non-authorizing draft; do not treat simulated host health as
physical acceptance, alter historical machine-order bindings, or enable
ordinary distribution. The existing runtime transaction and delivery
admission must consume an independently reviewed generic execution
binding before a registry cutover. No client runtime, signer, deployment,
store or database changes are made here. Keep prior review fingerprints
and receipts unchanged. Run the new review and CI before execution.

### 69F-I45F — common durable successor transaction

The shared fleet review now compiles to the existing persistent rotation
engine and exact closed control revision compare-and-swap. The historical
correction plan shape, journal fingerprint and receipt schema are unchanged.
The fleet plan has a distinct mode and binds the complete immutable
review. It can restore only against the old binding and resume forward
only against the reviewed new binding. No control change may be committed
without an independently verified forward receipt.

A separate fresh dependency gate checks the complete current durable
client inventory, authenticated high-water, prepared direct edges,
independently rehashed before/after archive bytes, staging capacity and
protected dependencies under caller-owned locks. It allows a changed
fleet only with complete valid evidence. It does not treat an old survey
or a synthetic test as live authority. All archives remain preserved.

The same interruption, restore, tamper, receipt and disposable PostgreSQL
CAS/peer tests exercise both historical and 100-client fleet reviews.
The production startup selector and machine delivery admission are not
changed by this package. The next integration must bind the current
reviewed registry/receipt chain and call the live gate under the real
startup locks before admitting the operation. Ordinary distribution is
still closed; no release bytes, keys, live database or store are modified.

### 69F-I45G — shared source-reviewed startup integration

The immutable fleet review chain starts from the already deployed closed
revision-7 registration. It validates each append from its pinned evidence
bytes, independently of the live registry, and preserves archive identities
and the exact historical receipt. Future review entries are data, not
new version or client-ID execution branches.

The startup selector routes only an exact reviewed successor or its exact
interrupted predecessor. Root verifies the historical completion chain,
the inherited mount lock and the exact pending intent, downloads and
rehashes all before/after archives for new work, and uses the existing
persistent engine and display_app locked PostgreSQL peer. A fresh complete
authenticated survey and current dependencies must pass before new intent;
a durable exact journal/receipt allows only its existing recovery. The
root entrypoint clears inherited fleet proof and exports it only after
verified forward completion. Restore does not grant new order authority.
The active registry, catalog, keys and release store remain unchanged.

This is the history-compatible startup baseline. Do not select the new
registry until all existing audit selectors and machine install/rollback/
reinstall history readers understand the general successor and the
delivery path is reviewed. No deploy or ordinary distribution is
authorized by this source-only package.

### 69F-I45H — shared machine order and historical archive compatibility

The closed fleet startup receipt now has a version-neutral machine order
reader. Every order binds the actual client, exact prepared registered
source edge, target, control revision, review fingerprint and root proof.
Legacy 1256/1257 bindings remain unchanged. No version-range inference,
human impersonation or new key is allowed.

The internal closed-install coordinator selects a currently eligible client
from the actual inventory; no designated ID is used for a reviewed fleet
successor. Existing attempt, credential, source CI, store, authenticated
survey and authority-lock requirements remain. Server rollback and exact
reinstall resolve the original immutable order and its retained return
edge. A completed verified cycle does not trigger automatic cycles on
every other client. Historical audits accept only the exact closed
reviewed chain and use immutable predecessor data and approval dispatches.

These are still closed transition mechanisms, not ordinary release
authority. The existing complete fresh fleet survey and quiescence
requirements remain in force for the internal machine path; unavailable
clients can delay this maintenance step. Ordinary user-selected update
queue concurrency and Server/Local rollback controls are unchanged.
No active registry, deployed source, approved archive, signing key or
live database is changed by this package. The 1257 cache-only physical
integrity issue is not certified as repaired by these changes.

The read-only runtime observer also recognizes the exact reviewed fleet
registry, selects the actual approved DB client inventory (bounded at
200), and uses each client's historical order edge for recovery evidence.
It continues to report aggregate machine/functional checks without
creating a human attestation or authorizing promotion.


### 69F-I45I — select the reviewed closed fleet successor

The source-controlled register selects the exact immutable review draft
for 1258, revision 8, fingerprint `e9b28d56bd02e66b1540e48e781f697fba9788fcebe9742738523b6e48633615`.
The standard catalog remains closed on 1255; retained active store
projection is 1255/1257/1258, with 1256 permanently archived. All seven
matrix-prepared edges remain provisional and no ordinary update, selected
local rollback, fresh-install or promotion authority is opened. Do not
rebuild or approve 1258 again; historical build and handoff tests use
the exact revision-7 bytes from the immutable fleet base.

Before deploying this source, verify the history-compatible predecessor
runtime from main (#551) is live on Render and its automatic authenticated
survey is current. Do not merge or deploy this activation source until
all required PR workflows pass and the predecessor runtime is verified.
Root startup must repeat fresh independent archive, inventory, security,
capacity and quiescence checks under existing execution fences. If an
initial admission denies before a durable intent, return to the verified
history-compatible predecessor and obtain fresh evidence; after a durable
forward completion, resume only the exact successor runtime. No manual
database edits, archive replacement, new signer, pilot or private staging.

A source registration is not proof of actual rotation, installation,
rollback, recovery or a repaired physical 1257 integrity seal. Verify
the real durable receipt, control revision, active store and authenticated
client state before any functional acceptance or ordinary authority.


### 69F-I46A — expired, unissued rollback reconciliation

A prepared or approved selected machine rollback does not itself grant
activation authority. After authorization expiry, preserve the reservation
until the original authenticated updater acknowledges cancellation and local
claim release. The bounded internal retry is now eligible after that
acknowledgement even when preparation and approval were recorded, provided
there is no issued fence, permit, result or execution closure. Verify
chronology and the exact preparation digest. Preserve the original journal;
never reopen the cancelled operation. Existing new-operation admission
still requires the exact source/target, store, CI, original credential and
organization, a fresh survey, and the authority lock. The maximum remains
two attempts. An expired prepared/approved operation with no issued permit
is observed as waiting for the client rather than as an active approval.

This change does not certify or repair release 1258 runtime bytes and does
not open ordinary release authority. Before deployment, verify the original
source and target runtime seals on the physical test client and complete
the integrity investigation. Do not write a replacement seal, bypass
verification, or mutate the approved archive. No operation is issued by
the source change or its tests.


The rotation-inventory broker must explicitly pass
`PYTHONDONTWRITEBYTECODE=1` in its sanitized subprocess environment.
The approved helper's historical shebang launches the release interpreter,
which imports encodings before executing the script's own no-bytecode
setting. Preserve the helper identity and restricted environment. The
1258 physical audit identified three encoding cache files and their
directory; excluding precisely those four entries reproduced the original
recorded runtime digest. This establishes a recoverable cache-only
deviation, not attribution to a specific historical process. A future
bundle must carry the broker fix; this source change does not update
already installed brokers or repair a live release. Keep the existing
digest checks and do not replace the recorded seal.


### Multi-client acceptance boundary

The inventory subprocess regression executes real Python helpers for
three independent client identities and trees, repeats their surveys,
checks the trees remain unchanged, and rejects a cross-client receipt.
This is not a fleet throughput measurement. Ordinary installations and
orders must preserve per-client identity, credentials, history, reservation
and outcome under bounded concurrency. A failed or offline client must not
indefinitely block unrelated ordinary orders. The closed qualification and
shared-store rotation fences still require their existing global safety
conditions; do not remove them to improve apparent throughput. The
ordinary fleet queue, independently recoverable enrollment/installations,
and a measured 100-client load/interrupt/retry exercise remain release
acceptance requirements.

Physical 1258 cache quarantine on the test host reproduced the original
runtime SHA256 without rewriting the seal, release state or approved
payload. The historical broker remains installed until a compatible
verified correction is deployed. Do not spend the remaining rollback
attempt solely on this one-time integrity observation.


### 69F-I46D — defense in depth for the broker

All fixed privileged helper launches through the common broker runner and
the inventory runner share the same explicit sanitized no-bytecode startup
environment. The real subprocess regression covers the stdin recovery
helper boundary as well as read-only inventory. The broker unit marks
the release store and optional independent System runtime read-only in its
mount namespace. The update controller retains its separate write
authority. Do not remove capabilities needed by existing OS package
maintenance as an incidental change to this protection; a service
namespace is protection against accidental writes, not containment of
malicious root. Verify the effective mount namespace and live System
functionality on the physical host before releasing the change.
Previously approved bundle bytes remain immutable; their broker does not
gain this change through backend deployment alone.


Historical 1258 build, handoff and compatibility tests now reconstruct
the exact original system-broker unit from a digest-verified fixture
from the approved source commit. The new broker unit is deliberately
different. Keep the historical candidate pins unchanged and continue to
deny rebuilding the registered 1258 identity. The fixture is test data
only, never a deployment input. A negative source-gate test also covers
rehashed changes to this historical broker unit.


### 69F-I47 — sealed historical activation and terminal closure

The physical 1257 rollback returned a failed authenticated result and restored
1258. The 1258 runtime seal still matched; the newly server-staged 1257 runtime
had 191 mode deviations, with reported examples consisting of Python bytecode
and cache directories. These observations do not establish which process
created every entry or prove that excluding them reproduces the recorded
1257 seal. Never backfill or replace a preparation seal.

The original 1257 source (8e533d46b7698abaef57aab485ff2436fd1da780)
lacks no-bytecode startup configuration in several privileged services.
The current controller uses explicit -I -B; isolated Python ignores
PYTHON* environment variables. A historical unit swap must not silently
remove host-level protection. The transaction now materializes a shared
ClientFlow service-prefix no-bytecode drop-in plus distinct read-only mount
drop-ins for platform preparation, display platform preparation and the
System broker before applying immutable unit files. The updater retains
separate release-store write authority. These mount rules protect against
accidental writes, not arbitrary privileged code. Never mutate the signed
payload or change historical approval pins. Existing unrelated drop-ins
are preserved; an unexpected file at an owned path fails closed.

Authenticated acknowledged rollback outcomes now enter the existing
cleanup/close protocol automatically, including failure, without relying
on the historical closure opt-in flag. The protocol retains its exact
operation, receipt, state and credential checks. Closure never means
rollback success and never authorizes a third attempt or forward
reinstallation after a failed rollback.

Runtime-integrity errors record a bounded category in the existing durable
failure history, not arbitrary paths, command output or secret-bearing
exception text. CI tests exercise historical unit materialization,
idempotence, conflicting files, automatic closure dispatch and bounded
failure evidence. Existing installed historical runtimes require separate
compatible host remediation and physical verification. These changes do
not repair 1257, reopen release authority, or certify fleet capacity.


### 69F-I48A — distinct sealed-runtime successor build admission

The next unsigned source identity is ClientFlow 1.4.9 / 1259, based on the
exact closed revision-8 registry and the green #554 runtime protection and
closure corrections. Prior release identities and approval pins remain
unchanged. The source and handoff gates admit only the pinned new source;
the duplicate-build guard and automatic canonical build still require the
exact successful main CI and unoccupied release identity. A green build
alone confers no publication, installation, rollback or promotion authority.

The exact archived compatibility matrix now includes the approved 1258
archive in addition to the seven previously reviewed ordinary sources.
1253 remains qualification-only. The matrix exercises actual historical
preparation and isolated activation/recovery code; it is not physical host
qualification. A new approved archive and separately verified review and
storage plan are required before registry registration. The closed failed
1258 rollback operation and its two attempts remain immutable. Do not retry
that operation or widen its budget. The new source is not an environment
change, a pilot, or an instruction to deploy Render.

### 69F-I49A — exact approved 1259 archive evidence

Build 47650978314, eight-source matrix 47653080652, approval 47653825833
and archive 47654069816 passed at source 9b543c4c8753c392f4edadf937457caee6d621ae.
The approved TAR is 224296960 bytes, SHA-256
e27da7e0f7a15267c9ffcdc47bf33de3180844cf3311791a66e8850d07d01729,
GitHub release 471201168, asset 841008481. Approval and archival grant no
ordinary deployment authority. The additional read-only archive audit independently
verifies the exact revision-8 retained 1255/1257/1258 archives and 1259,
including credential-free ordinary and long-path runtime reconstruction.
Require actual green audit evidence and fresh authenticated live inventory before
compiling a successor review. Do not change the existing registry, catalog,
rotation, release authority, client state, or approved archive bytes in this step.

### 69F-I49C — register reviewed closed successor 1259

The exact revision-8 preflight at 2026-12-06T13:32:41.245258+00:00 observed
634454016 available bytes and authenticated 1258 high-water 1258, no
previous pointer and no outstanding authority. The independent archive
run 47654400960 job 146097402029 and eight-source matrix 47653080652 job
146093283096 bind the next immutable review. Revision 9 selects 1259 with
fingerprint e43dcad40c91c552bbb39d390b5e51e1b75f7719a9fcc9d6e41b56d140ce74f4; standard 1255 stays closed, retained projection
1255/1258/1259. Preserve every archive, historical edge and local release.
The runtime fence remains owned by the entrypoint. A live read-only
preflight uses only the separate shared store lock, checks journal absence
and exact directory identity, and reads a repeatable-read transaction.
Startup repeats fresh checks with its inherited exclusive mount fence,
store lock and authority worker. Source registration is not physical proof
or authority to open ordinary updates, rollback, fresh installs or promotion.
No duplicate build, pilot, archive replacement or manual state edits.


### 69F-I50A — verified server cycle and bounded fleet observation

Operator read-only output from deployed bbf8c56bbf1c042f4c6b0bf4a730a7280becbb65:
original installation d2e12aee-5d23-42f9-bd5d-6d0847a84e0d succeeded;
server rollback 2a9ed3a0-2b4c-4588-947e-0b110af15ed4 succeeded with authenticated
closure, target 1258 and high-water 1259; forward reinstall
49b00add-2b7f-44eb-b2cc-51e6dfce961b succeeded; cycle_complete and online 1.4.9.
This is one real test client, not physical proof of 100 simultaneous release
operations. Selected server rollback and forward reinstall checks PASS. It is
not the separate failed-update recovery exercise, local-only rollback, physical
browser/media/input/terminal/files/Shout out proof, or release promotion.

A fleet qualification scan now collects the complete durable database inventory
once within the existing repeatable-read transaction, at one observation time,
and evaluates every individual client against it. No snapshot from a caller,
persistent cache or permission to bypass any individual gate. This eliminates
repeated full-fleet inventory scans, not all per-client queries. Bounded synthetic
regressions for 1/25/50/100/200 clients assert one inventory collection per run;
they do not establish physical or concurrent fleet capacity. All existing
authority, recovery, local rollback and functional evidence requirements remain
unchanged. No approved client runtime, archive, registry or release authority
changes. Deployment is separate from this code review.


### 69F-I50B — exact archived local rollback pair proof

The deployed 1259 server rollback/reinstall cycle is complete. Its independent
periodic qualifier subsequently reported 19 of 32 gates passed. Local rollback
and separate authenticated failed-update recovery remain unproven.

The approved 1259 client already contains selected local rollback preparation,
full source and prepared-runtime seal verification, stable dispatcher and
reentry controller code. The current backend machine admission is Server-only:
two installations are bounded to the original and one reinstall, and historical
actor/order/permit validation must not be bypassed to manufacture a second
cycle. Ordinary selected local/server flags and pair policy remain closed.

The archive audit now reuses the already downloaded approved TARs. The local
pair verifier selects the exact immutable successor review, derives the local-only
candidate from outgoing retention plus a reviewed return edge, reconstructs the
active 1259, non-selected previous 1258 and local-only 1257 in a disposable
layout from actual approved TARs, and executes the approved 1259 preparation and
pair verifier. Each original fresh fixture seal and independent manifest/source
tree is checked; missing or changed seal is denied. Exact archived dispatcher
bytes must match Git source, and the dispatcher is exercised across synthetic
pointer/closure/reentry boundaries, including tampered closure denial. No
signer, client network, systemd, actual activation, seal repair, promotion or
rollback authority. The isolated evidence is a separate artifact and does not
rewrite previous archive reports. The actual physical local tree and signed
selected-local cycle must still be verified independently.

### 69F-I50C — history-compatible local qualification cycle

Pinned actual archive audit run 47661078173, job 146118530020, artifact 15991844534.
The report is non-authorizing. The second machine cycle is bound to the exact
prior authenticated Server reinstall, original organization/Update identity,
reviewed local-only target, fresh survey, independently verified archive and
existing signer/lock/permit/closure gates. The bounded history admits a third
installation only for the exact local reinstall, never an arbitrary retry.
The source remains retained; the selected local target must not be retained.
No physical seal is created or copied from the isolated archive fixture.
New local creation deliberately remains closed until this history-compatible
backend is verified live; already recorded operations remain readable without
that creation flag. Ordinary human release flags are unchanged. Physical local
cycle, separate recovery and functional qualification remain required.

The new-local-order creation gate never prevents return from an already
successfully closed local downgrade. Reinstall admission still verifies the
exact authenticated closure, signer, current policy, fresh high-water survey,
credential and bounded history. A failed local rollback is not reinstalled
or silently retried. The third-order observer verifies the successful closure,
chronology, preserved high-water and exact prior Update identity.


### 69F-I51A — local machine cycle creation and independent component smoke

History-compatible backend 48bde5b995ee5f6219a85516ccfb43aa202588e7 was
deployed to Render as dep-dcancgou01pc73dpiueg, live 2026-12-06T14:52:05Z.
Runtime fence and revision-9 successor receipt were observed; database health
HTTP 200. Operator read-only 69F-I50F output verified the pinned local pair,
authenticated Server anchor, Server cycle_complete, local history_compatible_baseline,
complete durable online 1259 inventory, fresh authenticated survey, exact 1257
and 1259 manifest identities, high-water 1259 and no database or authority changes.
This is operational checkpoint evidence, not a physical local seal or promotion grant.

Enable machine local creation only via the already implemented pinned-pair,
closed-scope, exact authenticated Server anchor, fresh survey, server-first,
retained return edge, source CI, store lock, signer and bounded history gates.
The original client runtime and all ordinary human release flags are unchanged.
No third arbitrary retry or synthetic recovery. The client must independently
verify both prepared runtime seals before physical rollback. A failed operation
remains failed and is not silently repeated; closed success can return even
if new local creation is disabled again.

The default Production smoke test still requires both component identities to
equal the dispatched main SHA. For a deliberately independent component deployment,
provide both expected_frontend_commit and expected_backend_commit as exact full
SHAs verified from Render deployment evidence. The checker verifies each
component independently, never infers an expected SHA from its HTTP response,
and rejects partial/ambiguous inputs. Existing HTTPS, no-store, product,
component, request-ID and database health gates remain intact. This is a
read-only smoke test, not permission to deploy arbitrary component combinations.
Do not redeploy an unchanged frontend solely to match the backend SHA.
The previously unlisted smoke workflow, checker and checker tests are now
included in SHA256SUMS.


### 69F-I51B — authenticated Server and selected local cycle complete

The operator read-only checkpoint on backend
deea8746a19de9d6ce658bb727ca0bc0d2332610 (Render deploy
dep-dcanlc97lnhs73c6d2mg) on 2026-12-06 reported
LOCAL_CYCLE=cycle_complete, AUTHENTICATED_SERVER_CYCLE=PASS,
AUTHENTICATED_LOCAL_CYCLE=PASS, FORWARD_REINSTALLATION=PASS,
DATABASE_CHANGES=NONE and RELEASE_AUTHORITY_CHANGES=NONE.
The periodic coordinator logged cycle_complete at 15:22:51 UTC.

For client 3, registry revision 9 and target 1259, the independently
revalidated chronological journal identified these two selected cycles:

| Source | Original deployment | Rollback operation | Reinstall deployment |
| --- | --- | --- | --- |
| Server | d2e12aee-5d23-42f9-bd5d-6d0847a84e0d | 2a9ed3a0-2b4c-4588-947e-0b110af15ed4 | 49b00add-2b7f-44eb-b2cc-51e6dfce961b |
| Local | 49b00add-2b7f-44eb-b2cc-51e6dfce961b | 18569608-12d7-42b5-b101-ec0208e271f7 | f57d5b36-d8b7-49a7-a843-81ef0b51feb9 |

Server closure SHA256:
6f2c547093ae2ecd676dc2aea237820aebf74c0d72fd5c15ceaa9becd5576f6b.
Local closure SHA256:
42542a5c7766b78ee30f17c7f33be239c9702f6b1ca123b66a696acd84905f08.
The local target 1257 was not retained on the server. Return to 1259 and
preserved high-water were verified through the existing authenticated cycle
verifier. The qualification observation reported 20 PASS, one FAIL
(authenticated_recovery) and 11 NOT_OBSERVED. This checkpoint is historical
operational evidence, not a new order or grant. Do not repeat either selected
cycle merely to collect the same evidence.

### 69F-I52A — bounded recovery rejection diagnostics

The recovery observer reports candidate counts and fixed rejection-stage counts
without exception messages, credentials, or raw journals. A missing candidate
and rejected historical candidates are distinguishable, but neither can pass
the recovery gate. Exact historical binding, release direction, separate
qualification authority, authenticated arm and restoration journal requirements
are unchanged. Selected rollback evidence is never substituted for failed-update
recovery. The per-client observation contains these diagnostics; the periodic
aggregate continues to expose bounded check counts and blockers only.
No fault injection, new release authority, client protocol or runtime bundle
change is included in this diagnostics package.


### 69F-I53 — automatic technical approval and archive continuation

After a successful exact-main preparation matrix, the trusted continuation
workflow checks current source eligibility, green source CI, unused release
identity, original canonical build provenance, exact matrix and bounded
reproducibility metadata. It dispatches the existing canonical approval with
a deterministic release/build/matrix reference. After successful approval it
checks the matching small APPROVAL.json metadata, matrix artifact identity and
report digest and dispatches the existing no-replace canonical archive.
Both downstream workflows independently verify the full original bytes.
Downloaded metadata is not executed. The dispatcher has actions:write and
contents:read only, no release-store, signer or runtime authority.

An intervening main change, any existing dispatch attempt at that source,
missing metadata, failed or mismatched verification, or ambiguous inventory
stops automatic continuation. Do not retry an uncertain dispatch automatically.
Historical manual approval/archive remains a separately reviewed engineering
recovery route. No new candidate identity is introduced by this change; 1259
remains immutable. The new workflow is a source contract until real successful
runs are observed for an eligible new candidate. Automatic technical archive
is not standard promotion or physical qualification.


### 69F-I54 — general unsigned candidate source and historical matrix

Future candidate identity is declared in the existing source VERSION and
release-input.json; no new hardcoded version branch is required. The same
general contract is used by source admission, candidate handoff, duplicate
build prevention and archive compatibility scope. It requires the exact
closed reviewed fleet predecessor (full append-only evidence chain), three
retained packages, reconciled high-water, exact closed catalog, unused next
sequence, a newer version, matching platform/runtime inputs and every
ordinary reviewed archive registration. An unresolved qualification,
revocation/support mismatch, missing evidence or changed registry fails
closed. Historical source gates and review entries remain unchanged.

The actual historical transaction matrix requires structured health failure
journals from 1254 onward and prepared-runtime seals from 1255 onward; future
sources must satisfy those same invariants, not fall back on failure. The
1259 archive is included for a subsequent candidate; 1253 remains archived
qualification-only. CI still executes actual archived code in the isolated
runner, not physical host health. The generic source contract does not
approve, build, register, publish, promote or install a release by itself.
No change to the checked-in 1259 version or runtime bytes is made here.
The separate independent approved-archive reconstruction and physical
qualification/standard authority must still be generalized and verified.


### 69F-I55 — general approved archive verification

The canonical successful archive at exact current main triggers a read-only
audit for the new general candidate. A manual exact-run recovery is supported.
It resolves a unique successful approval attempt, verifies the original build,
matrix and approval metadata, and derives the incoming registration identity
from these exact bytes. Independently download the three reviewed retained
predecessors and the new TAR; compare exact immutable metadata and actual tag
commit, byte digest, source tree, manifest and embedded installer. The
credential-free isolated worker then reconstructs each runtime at short and
long paths using the exact reviewed candidate source. Only non-authorizing
evidence is uploaded, with all runtime and registry authority flags false.
No candidate-specific code or per-version audit job is required for this path.
The independent historical archive jobs remain unchanged.

Missing/ambiguous workflow metadata, main changes, unsupported scope, byte
mismatch or failed reconstruction stops this path. This is archive evidence
for the existing closed successor planner, not a live fleet observation,
registry write, server rotation, local pair review or standard promotion.
Those still require authenticated evidence and explicit reviewed authority.
No new release identity is introduced here.


### 69F-I55-B — generic closed successor review intake

The new scripts/clientflow_general_successor_preflight.py observes the exact retained store, closed control, complete durable fleet, latest authenticated inventory, high-water and free capacity in one repeatable-read read-only transaction under a shared store lock. Unknown registrations block review; no survey or order is created.

The general review compiler scripts/review_clientflow_general_successor.py requires a fresh observation, exact main ancestry with identical deployed registry/catalog/security bytes, actual successful archive audit and original matrix job, and re-resolves approved metadata. It calls the existing closed successor planner and writes only a new non-authorizing review document. Startup repeats every live gate under its authority locks. A reviewed append-only registry change and evidence pin remain required before rotation; no automatic commit, deploy or ordinary authority is granted here.


### 69F-I56 — authenticated machine standard terminal qualification

A bounded periodic server-owned probe uses the existing Terminal v2
authenticated agent connection and the real standard PTY broker. It does
not create or impersonate a browser user, invoke a root grant, accept
arbitrary commands, or expose a new API. The only input is a fixed printf
challenge with a cryptographically random split token and successful shell
exit. A complete returned line, not the command echo, plus the authenticated
PTY start and exit journals, are required. No command/output content enters
the server evidence. The proof binds exact reviewed release, successful
installation, current backend commit, same authenticated boot and terminal
credential/version. A committed attempt is not automatically repeated at
the same binding, even if its response is lost. Changed boot or deployment
invalidates earlier evidence. Four clients per maintenance tick is a
bounded fair scan, not a simultaneous capacity test.

Only the machine standard-PTY round-trip check can pass from this evidence.
Browser UI, root terminal, remote desktop, livestream, files, shout-out,
kiosk content and actual recovery remain distinct requirements. Ordinary
authority and historical recovery/rollback checks are unchanged.


### 69F-I57 / I58 — physical acceptance and durable observation boundary

2026-12-06, Viborg1 (client 3), ClientFlow 1.4.9 / 1259, source
9b543c4c8753c392f4edadf937457caee6d621ae, deployed backend and frontend
e63174cb608bc5b3da5b26077ebe0da1ebd23719. Operator reported 17/17 physical
functional checks PASS (kiosk, RD, LS, both terminal modes, files, shout out,
system/network/diagnostics/configuration/updates and release administration).
The read-only I57D diagnostic separately verified seven live runtime gates
and exactly one authenticated standard PTY attempt, started at 16:58:54 UTC,
disconnected with exit code zero and one server-owned proof. Render's
17:01:35 UTC aggregate no longer listed the terminal round-trip blocker.
Recovery inventory contained two completed historical recoveries, both denied
at release_edge_binding; zero current-edge proofs. The selected rollback
cycles are not failed-update recovery. No database or authority changes were
made by that diagnostic. Operator physical acceptance is not an imported
machine PASS or a release promotion grant.

A separate Shell does not inherit the API's process-local root startup
receipt. Read-only terminal proof observation now validates the exact current
reviewed registry, immutable machine order, control, installation, boot,
credential and durable lifecycle without that receipt. Reservation and proof
recording independently still require the exact runtime startup receipt.
No environment workaround or external receipt injection is authorized.
Machine-owned failed-update recovery additionally rebinds both journal
events to the original immutable machine Update credential.

The completed three machine installations and selected rollback cycles are
not permission to issue a fourth equal-high-water attempt. A physical
failed-update exercise requires a separately reviewed machine recovery path,
its exact authorized target/source and safe reentry; do not turn on the
historic one-client qualification flags, invent a journal or manufacture a
disposable release. Existing ordinary authority remains closed.


The runtime observer and API log now explicitly report the three gate counts
and observed fleet size. The observer separately counts client/check
observations; a fleet-wide gate passes only if every observed client passes.
Failure takes priority over missing evidence. An empty fleet has zero PASS
gates and cannot authorize promotion. Aggregate coverage is independently
validated before the API logs it; no raw terminal, credential or user data
is emitted. The existing blocker list and closed authority remain unchanged.


### 69F-I59 — authenticated recovery reentry

The ordinary incoming compatibility matrix already executes a deliberately
failed health check using each immutable historical source transaction, proves
automatic predecessor restoration and preserved target high-water, then
stages the exact cached candidate again and successfully activates it under a
new isolated operation. This is not a physical acceptance result.

A machine-owned order may now receive exactly one distinct recovery retry
only after an original, explicitly armed incoming recovery on the exact
reviewed fleet edge. The original Update credential, organization, policy,
registry, rotation plan and completed authenticated journal are bound to
the new immutable order. The new survey must postdate the original recovery,
cover the complete fleet, report the restored active predecessor, the
unchanged higher floor, idle root coordinator/controller and exact cached
source and target manifests matching independently verified archive bytes.
Existing verified store, source CI, startup receipt, interlocks, client and
database locks remain mandatory. The original failed row is never rewritten;
only the verified logical installation tail may anchor subsequent selected
rollback cycles. An unexpected, unarmed, failed recovery, changed identity or
second retry is not automatically repeated. No extra release, private staging,
pilot, fault injection or ordinary authority is opened by this package.

The machine-owned physical exercise order producer and root arming admission
must be implemented and reviewed before any new controlled exercise. There is
currently no such armed original machine recovery on 1259. Do not reuse the
historic human qualification flags, mint a journal or reset high-water.


### 69F-I60 — machine-owned physical recovery exercise (default closed)

An append-only reviewed pin binds the exact closed fleet registry, retained
source and target release IDs and bundle digests, candidate source commit
and independently verified target guard and systemd unit hashes. No actual
pin is added here. No historic qualification flag or client ID allowlist
is used. The existing ordinary Server release file is delivered.

Under existing authority locks, only one original machine exercise per
reviewed release may carry that immutable pin. It remains invisible and has
no slot until the attended root console persists its exact guard receipt
and authenticates the existing arm endpoint. Preview, arm, download and
activation validate the exact closed scope and bounded window. Historical
proof requires ordered window, arm, activation and both authenticated
recovery events using the same credential. The I59 retry has a new
operation identity and never inherits the fault receipt.

Expired authorized exercises with no arm, slot or credential-bound
deployment activity may be cancelled under existing locks. Armed, staged
or ambiguous orders are never treated as harmless expiry. Cancellation
does not authorize another exercise. Before live use independently review
the real ordinary successor archive and exact guard/unit bytes, confirm
physical attendance and verify the backend and client evidence. Routine
updates do not intentionally fail. No current authority is opened.


### 69F-I61 — authenticated private file round trip

An agent explicitly advertises a versioned file-probe capability. The
existing authenticated Remote Desktop file socket accepts one server-owned
64-byte random challenge, with no supplied path. The actual FileArea
implementation offers, writes in two chunks, atomically commits, downloads
and deletes only the challenge within a temporary private staging area.
The backend validates the actual download frames and bytes, session ID and
connection object, then revalidates the exact deployment, release, boot,
runtime commit and active credential before recording only hashes and
lifecycle in the server-owned Remote Desktop journal. Agent and browser
event routes cannot create that proof. No user's home files are accessed.
This is the machine file round-trip gate, not evidence of browser UI,
normal kiosk-home permissions or cross-filesystem behavior; those remain
separate physical and compatibility coverage. Old clients remain
NOT_OBSERVED until a capable approved release is installed. A failed
bounded attempt may retry at most twice after expiry plus a five-minute
cooldown, never after a recorded success. The per-tick scan is bounded to
four clients. No release identity, distribution authority or deployed
client is changed by this source-only package.


### 69F-I62 — truthful Shout out readiness

The existing unprivileged GTK helper reports a versioned readiness line on
its private child stdout only after GTK reports the window and label mapped,
fullscreen state and a nonzero label allocation. The requested duration starts
at readiness. The capture broker checks the exact bounded receipt from its own
child and rejects exit, timeout and invalid output; failed children are stopped
and reaped. The RD agent requires the corresponding local RPC receipt before
returning success over the existing authenticated control channel. No user
message is included in the receipt. This is a GTK readiness observation, not
physical pixel, dwell-time, browser, or kiosk restoration evidence. The
shout_out_round_trip gate remains NOT_OBSERVED until an independently verified
functional producer exists. No automatic shout is sent to any client, and no
release or deployment authority changes.


### 69F-I62B — live fleet selection and exact review invalidation

The ordinary Update panel reconciles live eligibility and capacity. If a
server-provided limit falls below the selected eligible count, the selection
is cleared, never silently truncated to an arbitrary subset. An unsubmitted
review is invalidated on closed authority or changed exact policy, destination,
organization or eligible target set; the password and selection are cleared
and the operator must review again. Confirmation independently rechecks
those values before the existing receipt and authenticated order path.
Malformed organization metadata is rejected before rendering. The isolated
Chromium regression now renders 100 synthetic clients, reviews all 100, lowers
the cap while the confirmation dialog is open, checks that the stale review
closes without submitting, verifies the reduced limit and organization reset.
This is browser regression evidence only, not a physical 100-client load test,
production browser proof, a release gate PASS, or release authority.


### 69F-I62M — release recovery scope and restored functional evidence epoch

The release-level authenticated-recovery gate requires a real independently
verified recovery of the exact approved release (incoming failed update or
outgoing qualified restore). The observer verifies the per-client report's
complete bounded recovery inventory, release/bundle, client, direction and
revision binding before aggregating. One real verified release recovery is
sufficient for this release-level gate when all recovery observations are
available; other clients are not required to deliberately fail an update.
Their individual missing-proof observations are preserved in the per-client
counts, not rewritten to PASS. An unavailable verifier, incomplete coverage,
empty fleet or absence of all verified proofs cannot pass. All other gates
retain their existing per-client aggregation and independent requirements.
There is no promotion, order, fault injection or deletion authority in this
observation. Legacy reports without explicit scope retain their original
stricter aggregation.

Terminal, private file round trip, native RD transport and Shout out now use
one exact closed-installation binding. When the latest deployment is an
authenticated outgoing restoration, the actual newest successful original
machine order and full restored-target history must be revalidated. The
restoration's ID and completion time become the new observation epoch;
pre-restoration receipts cannot match. A failed, foreign, unfinished, open
or unverified history is rejected. The root-proven execution gate remains
mandatory for active terminal/file probes; a read-only observation cannot
inherit or mint it. No human attestation or supporting graphical observation
is promoted by this change.

This is source-level coverage of the recovery aggregation and functional
evidence lifecycle, including 100-client aggregation. It does not create an
actual recovery or complete the remaining graphical/browser qualification
producers, nor does it grant standard-promotion authority or authorize a
new release. Ordinary operator orders and their existing permissions are
unchanged. A fresh exact live observation is needed after deployment.


### 69F-I62N — reviewed qualification-only machine admission and root arm

A new fleet machine installation now requires the single exact independently
reviewed recovery exercise, both when selecting a client and inside the locked
creation boundary. The only other automatic first-installation path is the
existing one-shot authenticated recovery retry. No ordinary fleet installation
can be created merely because a client is approved and online. Historical
machine order validation and already-authorized rollback/reinstall closure are
preserved. The human standard order path is not widened by this change.

For general candidates starting at sequence 1260, the qualification observer
selects the actual server-owned reviewed exercise marker, not every approved
client. Zero or ambiguous exercise markers cannot produce a qualified release.
The full approved fleet count is reported separately from the observed
qualification clients; the existing durable inventory gate still inspects the
complete fleet. This does not claim that every client was updated or tested,
and does not authorize ordinary deployment, promotion or deletion. The prior
sequence reports preserve their original scope.

The root controller can discover its own existing machine exercise through the
DPoP Update credential. The endpoint returns only the exact existing receipt
contract, never an order or new fault authority. An idle root controller
verifies the active source tree, source bundle, client, high-water and empty
coordinator under the existing lock order, and uses the sealed guard's durable
receipt writer. Only afterwards does it submit the same authenticated arm
POST. The normal unprivileged updater, activation, recovery and retry protocol
are unchanged. Ordinary orders cannot be armed through discovery; old servers
return 404 and remain compatible. A lost response retains the operation-scoped
receipt. The new source controller must be installed before it can discover
and arm automatically; installed 1259 does not have this producer. A first
transition from such a predecessor still needs the existing attended exact
arm path if an exercise is reviewed. No review pin or release is fabricated.

No graphical/browser functional gate has been promoted. No review pin,
authorization, deployment or release activation is created by this source
change. Independent actual functional producers and promotion authority remain
required.


### 69F-I62O — actual configured kiosk browser-compositor qualification

The fullscreen document observer now samples a bounded PNG from the actual
Chrome compositor surface using the existing loopback CDP. The exact page
target is fullscreen before and after; the configured document frame/loader,
viewport, browser PID, applied revision, fresh boot and fullscreen timestamp
must agree. PNG bytes are decoded in memory, strictly bounded and discarded.
Only integer geometry and a nonuniform-pixel observation leave the process.
Neither page text, URLs, image data, colours nor image hashes are exported.
Legacy document-only evidence remains supporting evidence and cannot pass.

The current boot and kiosk content gate now has an actual software-rendered
content producer, not a paint-timing or synthetic CI substitute. It also
requires the independent live same-boot, fullscreen, lockdown and applied
configuration gates. This certifies the actual configured browser surface,
not a physical monitor, a separate desktop compositor, or semantic
correctness of arbitrary external page content. Blank/ambiguous/stale
observations remain unqualified. The other graphical gates are unchanged.

The runtime observer also emits a fixed bounded aggregate kiosk diagnostic
reason (missing/invalid runtime, not running, missing browser identity,
unknown/windowed/invalid/stale fullscreen). No raw agent errors or URL data
are emitted. CI exercises a real isolated Chrome page and strict negative
geometry/PNG, target transition and backend epoch cases. A new approved
ClientFlow release and physical runtime observation are still required.


### 69F-I62P — authenticated machine Shout visual round trip

The reviewed release exercise is the only eligible client for the new visual
producer (general candidates from sequence 1260). The server reserves a
bounded, server-owned RD session under the client lock and sends a random
24-bit visual challenge over the existing authenticated control connection.
No browser or agent event API can create these journal events. The ordinary
Shout path is unchanged. The local GTK Shout uses its usual mapped/fullscreen/
dwell/unmap lifecycle, with a fixed qualification message and synthetic
color bands. The same real Mutter/PipeWire JPEG worker samples the same
monitor before, twice during, and twice after the overlay, rejects cached
frames and requires both fullscreen bands to match the challenge. Pixels are
decoded in memory in the unprivileged worker, not exported. The overlay
self-closes after 12 seconds even if transport is lost. No input or arbitrary
command is issued. A conflicting operator RD admission is denied for the
bounded qualification lease (maximum 75 seconds); ordinary clients are not
selected for this exercise. Existing operator sessions block reservation.

The independent verifier requires the server-owned exact installation,
credential, boot, runtime, bounded attempt inventory, challenge and chronology,
and a new independently verified current configured browser surface after
the overlay closes. Operator lifecycle-only evidence remains support-only.
This verifies actual software compositor Shout and disappearance plus
subsequent browser surface, not panel hardware, arbitrary content semantics
or browser UI interaction. General functional probe identity is also fenced
to the exact reviewed release exercise rather than other approved clients.
No physical PASS, release pin, promotion or deployment authorization is
created by these source changes. The test-only RGB buffer and simulated
broker lifecycle contracts are not physical evidence.

The visual challenge additionally carries a bounded server issuance/expiry
window. Delayed or future-dated control messages are refused before any local
capture; the network agent and local capture broker independently refuse to
start the overlay near expiry. The test display still self-closes on its own.


### 69F-I62Q — bounded machine Livestream browser playback

The current HLS capture uses MPEG-TS; fMP4 is also supported by the frontend
and the independent snapshot verifier. The ordinary producer, encoder, HLS
transport and human viewer lifecycle are not replaced. Actual source caps
are observed after real source buffers, with generation identity and
geometry-change rejection. The reviewed general-release exercise is the
only eligible machine browser job. No human user, MFA bypass or normal
superadmin token is created.

The backend reserves a single durable machine viewer using the existing
generation and viewer lifecycle, never overrides an explicit stop or adds
a machine viewer during an existing operator viewing session. Only a
bounded job can read the exact generation's selected contiguous segments
under the matching current Livestream credential and one-time claim.
Canonical HLS files are revalidated by SHA-256; no second persistent media
store, screenshot or user credentials are introduced. A separate agent
thread handles the machine job; human start/stop/restart remains on the
existing queue. Lost jobs expire and the viewer is closed. At most three
attempts per exact installation/boot/backend/credential binding.

The one-shot browser runs on the reviewed client, not the 512-MiB Render
backend. A socket-activated dedicated non-login UID has no domain
credential, a private network namespace, isolated temporary profile,
Chrome sandbox enabled, resource ceiling and bounded lifetime. It serves
only the exact finite snapshot and locked Hls.js + shared frontend
presentation observer over its private loopback. The Hls.js archive is
verified against the exact frontend package-lock integrity at image build.
The source caps must agree with actually advancing decoded browser frames
and both intrinsic media dimensions; a manifest or configured dimensions
alone never suffice. Real Chrome CI exercises generated TS and fMP4
fixtures. Those CI fixtures do not qualify a live release.

The resulting gate is software playback of authentic published HLS media
and native pixel proportions, not the entire human Control Room UI,
actual live tab visibility/resume, concurrent native RDP or physical
monitor evidence. The new isolated systemd service/sandbox and actual
client resource availability still require verification on the next
approved physical release. The worker refuses to start below 1 GiB
available memory or two available CPUs. No new service, deployment,
release review pin, physical PASS or promotion is authorized by this
source change.


### 69F-I62R — shared Livestream fullscreen presentation

Both Control Room Livestream and overview tiles use a presentation-only
viewport: fit without upscaling, native 1:1 CSS pixels, 25–200% explicit
zoom, mouse drag / scroll / touch panning, decoded intrinsic resolution
and accessible fullscreen exit. The actual video and stream stay mounted
during display-mode transitions; no client resolution, playback seek,
encoder, viewer lease or credential changes. Unavailable source geometry
disables zoom. Element fullscreen is preferred; iPhone native-video-only
fullscreen retains its native player without custom HTML zoom controls.
Unit tests compare the native RDP geometry contract and real Chromium CI
exercises canvas-stream video, fullscreen, zoom, fit, overflow and exit.
The synthetic fixture never supplies physical release qualification.

The bounded Livestream browser job also revalidates the current negotiated
source geometry at claim, media access, successful completion and active
job reconciliation. The local agent checks its actual producer geometry
before handing media to the isolated browser and again before submitting
the receipt. Missing, stale, changed or wrong-generation geometry cannot
complete a verified job; the failure cleanup remains available. This
strengthens the actual frame/proportions gate without changing normal
Livestream controls or qualifying tab visibility/concurrent Remote Desktop.

### Native RDP independent browser visual observation

The same bounded two-band synthetic visual challenge used by the real
Mutter/PipeWire observation can now be checked independently on the actual
Chrome-composited native RDP canvas. The observer accepts only an existing
caller-owned isolated CDP connection. It checks the exact same-origin viewer
frame and loader, fitted source geometry, canvas visibility and layout before
and after a bounded PNG capture. It rejects a blank or wrong challenge, changed
source/loader/layout or an occluded sample. Only geometry and the challenge
match leave the process; no image bytes, text, URL, credentials or colours
are returned. The regular kiosk decoder contract is unchanged.

Real Chromium CI uses the shipped native viewer and viewport code with a
synthetic canvas. This does not open GNOME RDP, exercise remote input or
establish an authenticated release gate. The observer still needs to be
connected to the reviewed machine-only session, sealed autologin, independent
actual client challenge lifecycle, input and fullscreen/zoom exercise. No
human impersonation, new authority, deployment or graphical PASS is created.

### Native RDP ordered client input challenge

A fixed fullscreen GTK4 fixture receives local pointer motion, primary-button
click, drag with intermediate crossing, downward scroll and unmodified
space press/release in order. Each completed step changes the same bounded
two-band visual pattern to a distinct seed-derived marker. An independent
browser compositor can therefore distinguish actual local state transitions
from mere browser input dispatch or encrypted transport counters. No
arbitrary keyboard content, coordinate history, screenshot, command,
network or persistent state is retained. The fixture refuses to advance
unless mapped, fullscreen, active and focused, and self-closes on loss of
that state, deadline or completion. It is not exposed through ordinary
Shout, capture or input RPC. Its invocation and remote input must still be
fenced to the exact reviewed machine session, including prevention of
input reaching normal kiosk content if the fixture closes. The synthetic
state tests do not establish GTK/Wayland behavior, native RDP login, remote
input, or physical release qualification.

The isolated real-Chromium native-viewer fixture also exercises all five
ordered input transitions using actual Chrome CDP input and the shared
Python input challenge state machine. Each action must produce its distinct
next compositor-visible marker before the following action is dispatched.
The HTTP event adapter is confined to the synthetic loopback test, never
the production viewer or client. This connects the two observation
components in CI without pretending to verify the real GNOME RDP transport,
GTK focus behavior or physical qualification. An actual automated native
input exercise still requires a positively enforced compositor-level
input fence or isolated test surface/session that cannot deliver input to
ordinary kiosk content on loss of focus; polling GTK focus alone does not
provide that guarantee. No runtime input authority is opened here.

### Authenticated Control Room read projection

The automatic qualification observer now independently compares the exact
production hot-read projection used by GET /clients/{id}/chrome-status with
the authenticated same-boot Status, Display and System observations and the
applied desired configuration. The existing HTTP route still requires its
normal authorization; the shared internal projection is not an endpoint.
System, network/time, diagnostic services, configured URL/refresh interval,
APT and firmware counts/freshness must agree. No private projection values
are returned in qualification evidence. The result remains supporting
evidence (NOT_OBSERVED for the functional gate); the real browser rendering
and live refresh are not inferred from a valid server projection.


### 69F-I63F: ordinary historical staging path boundary

Build 47858316613 at eb0f2c4fa618788a5c5b4f1a79011c8d1b1a6671 produced
the unsigned 1260 candidate with SHA-256
417b92d6e5b6bf91e59354c057ca13669facd4a5d478dc0593328ab3b4abf8df.
Matrix 47868307449 failed staging for 1250, 1251, 1252, 1254, 1255 and 1256;
1257–1259 passed. The log retained only RuntimePreparationError. The
ordinary staging fixture had crossed the pip/distlib 127-byte shebang
boundary (128 including prefix and newline for 1.4.10, versus 126 for 1.4.9),
where older archived relocation rejects the generated shell wrapper.
The exact failure reason remains subject to a new full matrix.

Use a separately allocated private short temporary root for the real
historical Layout, include all three header bytes in both source and target
path checks, and retain only fixed diagnostic codes and lengths on failure.
Do not patch archived updater code, reduce source coverage, change actual
client paths, or bypass any staging, activation, recovery or provenance
predicate. Long-path recovery remains separately audited.

The failed matrix supplies no approval authority. The unsigned candidate
attempt is not an approved or published release. A corrected main source
must satisfy green CI and the exact canonical build, complete matrix,
approval and independent archive chain; no old evidence may be relabelled
to a different source commit. Automatic duplicate admission remains
fail-closed; use the existing explicit canonical engineering build only
if the candidate has no approved identity/tag/release collision.


### 69F-I63K — reviewed closed 1260 successor registration

The independently verified 1.4.10/1260 archive is bound to source
4aea84547a8a4f29a16e84eecbc28b129c48ed15, canonical build 47877325736, complete 9/9
compatibility matrix 47877956955, approval 47879515575, archive 47879953663
and independent archive audit 47880174364. The Render read-only review at
2026-12-07T18:32:57.397089+00:00 returned
CLOSED_FLEET_SUCCESSOR_REVIEW=PASS_NOT_AUTHORIZED.
The exact review bytes are pinned at 87fbccdb042fe4a45a282218d57b7e9ff1131d9f36d61accf6abafe864120cf9.
The closed registry draft fingerprint is 2b8045fce7c876657d3f319ef27149103c3b0e760cf268ce31fea25764787b16.

The existing startup coordinator must revalidate the actual database,
authenticated fleet inventory, immutable archive bytes and available space
under its original locks. It rotates only the server store:
1255/1258/1259 -> 1255/1259/1260, retaining all GitHub archives and leaving
client-local retention untouched. Stable remains 1255, control revision
advances 9 -> 10, and ordinary distribution and fresh install remain closed.
The historical review is not live rotation evidence. Physical recovery,
installation and promotion require their separate exact evidence and
authority. No recovery exercise pin or order is introduced in this registration.


### 69F-I63N — exact reviewed 1259 -> 1260 recovery exercise

The 69F-I63M live read-only preflight on b8197e4c79c262a971f2f04dd6a2597cdd1f7c27 verified
the exact 1260 fleet rotation receipt and store, revision 10 closed control,
quiescent database and durable online 1259 installation. The approved 1260
bundle was independently checked for the exact guard and stable promotion
unit bytes. Both files also match the immutable 1259 source bytes.

The appended pin admits one original machine qualification exercise for
the exact retained 1259 -> 1260 edge only. The order can be created by
the machine coordinator after deployment; it cannot be delivered or staged
until the authenticated root arm has been persisted. Do not deploy this
registration until the operator has confirmed physical attendance and
local console access on the eligible host. The 1259 source lacks automatic
arm discovery, so this first exercise needs the existing attended exact
arm protocol. Never use a remote PTY as a substitute for physical attendance.
The 30-minute admission window starts when the order is created; inspect
the actual committed order, never invent a deployment ID. The recovery
retry is independently authenticated and must use its own operation ID.
No ordinary distribution, fresh installation, promotion or human UI approval
is opened. All physical results remain unobserved until they actually occur.


### 69F-I64A — independent registered local-pair archive audit

The physical 1260 incoming recovery and subsequent Server rollback/reinstall
cycle completed on 2026-12-07; the authenticated backend journal reports
cycle_complete. This does not certify local rollback or other browser gates.
The separate reviewed local-pair audit resolves the exact successor registry,
its predecessor and independently pinned archive references, downloads only
the four registered approved TARs with read-only GitHub permissions, then
runs the existing isolated credential-free preparation and dispatcher proof.
The default scope is the registered active successor; an explicitly supplied
historical successor must resolve to a unique reviewed chain entry.
For 1260 the selected local-only predecessor is 1258, with 1259 retained
as the non-selected previous release. Never infer a live local seal from
archive preparation or reuse the 1259 local review for 1260. The output
must be independently inspected and pinned before a new machine local
exercise can be admitted. No runtime, signer, deployment, rollback, registry
or promotion authority is changed by this audit.

### 69F-I64C — exact reviewed 1260/1258 local cycle registration

The final green PR #582 audit (run 47914161715, job 146959366828,
artifact 16099839818) used merge-test commit
c45314dc4f9892b14e828e42580dee1553188b2e. The independently downloaded ZIP
SHA-256 is b928a7c6dce9929f4c9c05ffaa2204a0653c664309f33b11c89d7822326214d2;
original report SHA-256 is f1d6840e7973f2a54e5d5f476a9f1ca0b9de5a4eca4da38e334ffc9b1aca716b.
The report and its workflow identities are appended as an immutable pin
(ec374f8d25aa0423999dd80d2f65b63725e813277c0d0dd44d74f93162f0f133); the 1259/1257 pin remains unchanged.
The local-only target is 1258, the source and return are 1260, and the
reviewed Server predecessor is 1259. The actual authenticated Server
anchor must match this predecessor, in addition to the existing complete
chronological journal, signer, fresh inventory, store and runtime checks.
The current machine coordinator may admit the exact local exercise after
verified deployment; no ordinary distribution, promotion, new user
permission or physical PASS is implied by the pin. Do not copy fixture
seals onto a physical host. The return must preserve high-water 1260.
Inspect actual signed rollback closure and automatic reinstall before
counting the local functional gate. No new client bundle is required.

### 69F-I65A — original recovery edge after the signed local return

The authenticated 69F-I64H runtime observation on d05c4d99fe491fb5f21d4a39ca4673d7cc1d4c0b
confirmed completed local operation a0470dc9-8917-44f6-b1f3-6e63386cfa7b
and reinstall 260a981e-f893-4dd2-b870-62ed7cd5dfb6, completed at
2026-12-07 21:23:52.566274 UTC. Local closure SHA-256:
139889765b28a4e85eb4ba816a683e55521aed0364395d2aff3ccc5c5899b3ff.
The current installed edge is 1258 -> 1260, but the original incoming
armed recovery is 1259 -> 1260. Keep live qualification on the actual
installed edge. For recovery observation only, resolve the original edge
through the bounded authenticated machine installation/cycle history,
including exact reviewed Server anchor, original retry parent and local
closure. Missing, mismatched or unverified history fails closed. The
existing exact recovery verifier is unchanged; neither selected rollback
alone nor a new source edge constitutes recovery evidence. No new order,
client release, standard authority or promotion is introduced by this fix.

### 69F-I65B — browser admission diagnostics

After the successful local return, the Render browser coordinator logged
only ManagedRolloutDenied / ValueError, without the rejecting stage.
Report fixed allowlisted phases for installation identity, exercise scope,
same-boot status, applied configuration, Livestream credential, quiescence,
job history, immutable browser assets and generation start. Preserve all
existing denial, transaction rollback, active-job cleanup and explicit
operator stop conditions. Never log exception strings, credentials, URLs,
media or raw journal payloads. Unknown failures remain unclassified.
These diagnostics are not new authority and do not certify rendered frames.

### 69F-I65E — avoid clipped screenshot viewport changes on the visible kiosk

Physical 1260 A/B/A observation: fullscreen blinks approximately every ten
seconds, windowed does not blink, fullscreen again blinks. The installed
runtime probes every ten seconds and requests a scaled Page.captureScreenshot
clip only in fullscreen. Chromium PageHandler::CaptureScreenshot explicitly
sets a temporary view size and emulation viewport when a clip is supplied.
This supports a concrete correction, not yet a physical no-blink proof.
Replace only the kiosk pixel sample with one bounded Page.startScreencast
frame, scaled by the compositor capture path (max 128 x 128), acknowledge it
and stop in finally. Retain the existing exact page, document loader,
geometry, fullscreen and PNG checks; no clipped screenshot fallback. No
navigation, input, image export, new authority, or changed protocol schema.
The real Chromium CI fixture must still decode actual nonuniform pixels.
A physical acceptance of the successor must verify uninterrupted fullscreen
kiosk, current boot and document evidence, and regression of RD/LS. The
current approved 1260 artifact is immutable; this source change alone does
not change Viborg1 and does not authorize an update.

### 69F-I65F / I66A — physical component evidence and completed history fence

On 2026-12-08 05:55:25–05:55:43 UTC, the isolated screencast component
was exercised six times on the installed 1260 kiosk without mutating its
release files or restarting services. All six captures and stop acknowledgements
succeeded. The 2560 x 1080 viewport yielded 128 x 54 decoded nonuniform pixels;
PID 266873, fullscreen and configuration revision 1 remained unchanged.
Measured round trips: 51, 46, 44, 58, 62 and 50 ms. The operator observed no
new blink at the six capture samples; the existing ten-second blink continued.
This is physical component evidence only, not a successor installation or
continuous blink-free acceptance. Keep the approved 1260 artifact immutable.

The local-return recovery observer now explicitly requires three distinct,
successful completed logical orders and the existing verifier's succeeded
terminal result. Pending or failed returns cannot project the original edge
as a completed return. Fleet cycle selection filters the reviewed local pair
on the exact previously completed Server predecessor, rather than selecting
an unrelated candidate and failing later in the anchor verifier. No changes
to the original recovery, closure, release authority or ordinary operator
admission. Regression cases cover alternate predecessors and incomplete,
duplicate or failed return history across distinct client identities.

### 69F-I66C — isolated browser resource diagnostics

The installed 1260 worker failed at 2026-12-08 05:45:58 UTC with Python
RuntimeError: can't start new thread while ThreadingHTTPServer started a
request thread. The unit had TasksMax=128, MemoryMax=768M, CPUQuota=100%,
PrivateNetwork=yes and NoNewPrivileges=yes. Systemd reported 442.7M peak
memory. This is direct thread-start failure evidence, not proof of the
specific cgroup limit that caused it. No Chrome OOM or relevant AppArmor
denial was identified in the provided kernel journal. Preserve the resource
and sandbox limits pending an isolated measurement of pids.events.max.
The worker now reports only fixed failure stages and numeric cgroup v2
resource counters, including PID-limit events and memory events, before
cleanup; no raw request traceback, media, URLs or credentials. Visual
Shout similarly reports fixed local failure stages while preserving its
existing denial, cleanup, timeout and proof contract. No automatic retry
reset or change to the signed 1260 installation. This is diagnostics,
not a claim that the underlying HLS or visual Shout problem is fixed.

### 69F-I66D-B — measured isolated Chromium task budget

Physical Viborg1 test, 2026-12-08 06:28:53 UTC onward, unchanged signed
1260 runtime and Chrome 152.0.7977.82. Two temporary services ran the same
2560x1080 Canvas animation and 128 local HTTP requests, with the same
768 MiB memory cap, one-core CPU quota, dedicated account, Chrome sandbox
and private network. At TasksMax=128, pids.peak=128, pids.events.max=8,
four HTTP-handler RuntimeErrors, workload_completed=false, memory peak
306421760 bytes. At TasksMax=256, pids.peak=136, pids.events.max=0,
no HTTP-handler errors, workload_completed=true, 188 animation frames,
128 requests in 4172 ms, memory peak 338898944 bytes. Neither run had
memory max or OOM events. This reproduces the observed thread-start
failure under the original task limit. Set the versioned one-shot unit
TasksMax=256; leave memory, CPU, sandbox, identity, network, runtime timeout
and cleanup unchanged. The additional capacity is a bounded measured
correction, not an unlimited task budget. The Canvas probe does not decode
HLS; actual Hls.js playback under the new installed service remains a
required successor acceptance. No qualification PASS was created and no
signed client files or existing service configuration were modified.

### 69F-I67A — Livestream presentation and fullscreen status

Both actual Livestream routes use the common fullscreen viewport. The
status paper is now a reserved layout row in element fullscreen, independent
of mouse movement, and not an overlay that obscures the fitted video or
controls. Client details hide the duplicate inline status only in element
fullscreen; native-only Safari continues to use the native player fallback.
Connection contact and manifest availability do not produce green playback
status. Both pages use the existing actual frame callback observer with a
five-second advancing-frame freshness budget; duplicate callbacks cannot
extend freshness, and pause, source reset, hidden page and disposal clear
it. No network polling, media reload, resolution change, new user authority
or machine qualification PASS is introduced by this presentation change.
Unit and frontend contract tests distinguish actual frame freshness from
metadata and verify the shared fullscreen integration. Physical browser
acceptance remains required. Native RDP input is not yet automatically
qualified; the isolated challenge surface still lacks compositor-level
input routing isolation and verified browser session orchestration.

### 69F-I67B — scoped Home status projection

Home presents the existing authorized Control Room bulk list rather than
opening per-client endpoints or starting any RD/LS sessions. One request
per visible page every 60s, no overlap, ten-second timeout, cancellation
on hidden/unmount/logout and principal-keyed component identity. The
local five-second expiry clock does not generate network traffic. Expired
snapshot or canonical domain lease cannot remain green; same-boot Display
and System reports are independently required. A reported stopped kiosk
is neutral, an expected but stopped kiosk is red, pending operations and
windowed mode are warning, and absent evidence stays neutral. Version
and last contact are explicitly last reported. The existing display
projection's browser_requested boolean is added to the narrow list schema;
no additional database query, mutation, credential or privilege. The list
is paged at 12 and preserves backend organization/role scope. This first
Home view deliberately does not claim RD, LS or release-operation health
from the shared Status/Display/System projection; these need their own
current authenticated lifecycle evidence. No operator acceptance or
functional qualification gate is awarded by the Home presentation.

### 69F-I68B — native RDP independent presentation observation

The existing content-free browser observation formerly checked only fit
geometry. It now checks explicitly selected fit, native and 25–200 percent
zoom against the independent source and actual viewport, including the
expected fullscreen state, complete unscrolled canvas, centered placement,
unchanged frame tree and geometry, and matching actual challenge pixels.
Qualification requires a sufficiently large viewport for complete native
or zoom observation; operator scroll/zoom behavior remains unchanged.
No input, navigation, emulation, credentials or new session authority is
introduced. The existing clipped pixel capture is confined to the
caller-owned dedicated qualification browser, not the physical kiosk.
Synthetic CDP tests exercise actual PNG decoding and negative navigation,
geometry, fullscreen, mode and marker cases. These are component tests,
not an actual native RDP login, input or concurrent Livestream PASS.
The ordinary encrypted transport currently does not independently prove
successful RDP login; do not infer it from forwarded byte counters. Native
GNOME desktop sharing routes input to the real desktop, and the isolated
GTK challenge surface's focus polling alone cannot guarantee input routing
on focus loss. No machine input admission has been opened.

### 69F-I69A — actual browser presentation matrix

CI run 48033204140 observed the native RDP synthetic challenge in actual
Chromium, but the prior six-field expected result did not include the two
new independently checked mode fields. Correct the exact result contract
and extend the same isolated real Chromium fixture, not just the mock CDP
path: fit, 25% zoom, 1:1, 200% zoom, actual fullscreen entry/exit, followed
by the existing ordered synthetic input exercise. The fixture uses the
shipped viewer and CSS presentation controller, actual browser screenshot
pixels and fixed fixture-only mode selection. No GNOME desktop, live RDP
connection, operator credential, or qualification PASS is created. Keep
the separate cold-browser startup bound and per-observation deadlines.

### 69F-I70B — ordinary 1261 unsigned candidate source

PR #584 merged to e040afb80217ab03340d7f2d6fd638098702c032; main CI
48037826992 passed and both Render services are live at that exact commit.
The 2026-12-08T11:38:31.731056+00:00 read-only successor preflight returned
PASS_NOT_AUTHORIZED: closed registry revision 10, fingerprint
2b8045fce7c876657d3f319ef27149103c3b0e760cf268ce31fea25764787b16,
complete database with no blockers, authenticated online client 3 active
1260, local previous 1258, high-water 1260 and 15 retained local records.
All three registered server archives (1255, 1259, 1260) verified. Recovery,
Server/local rollback and forward reinstall are observed PASS; aggregate
qualification remains 22/32 PASS, 1 FAIL (fullscreen_windowed) and 9
NOT_OBSERVED. This does not certify the new client source.

Advance only the candidate identity to 1.4.11/1261, retaining the registered
1260 bytes, catalog, closed authority, platform inputs and reviewed chain.
All ten ordinary supported source archives remain in the exact compatibility
scope; archived qualification 1253 remains outside ordinary scope. Existing
main CI, duplicate identity checks, canonical independent builds, executable
candidate gate, full matrix, signer approval and independent archive audit
remain required. The source change itself authorizes no release operation.

Capacity is a separate blocking condition for Render staging. Observed
available_bytes=183685120; current 1260 bundle_size=224348160; the unchanged
rotation reserve is 67108864 bytes. At the old bundle size the required
capacity would be 291457024 bytes (shortfall 107771904). Do not use that
estimate as the new archive size. Require fresh capacity >= actual approved
1261 bundle size + 64 MiB before staging, preserve all protected artifacts
and never pre-prune or relax the reserve. Unsigned GitHub build does not use
Render disk capacity. No repeat 1260 exercise, no manual archive deletion,
no pilot, no ordinary distribution, fresh install, rotation or promotion
authority is introduced by this source-only stage.

## 69F-I71B – automatic completed chain retirement (fixed 2 GB Render disk)

The ordinary store remains exactly three approved TARs. A completed rotation
may leave its outgoing artifact parked and its incoming artifact linked under
the private staging directory. Across several generations these are physical
disk allocations, not additional ordinary release registrations.

The 8 December 2026 read-only live audit observed eight distinct TAR inodes:
three active (1255, 1259, 1260) and five historical (1251, 1254, 1256, 1257,
1258). The five historical inodes accounted for 1,120,718,848 allocated bytes.
This is evidence of the original backlog, not permission to remove any file.

The closed fleet startup coordinator compiles the completed review prefix,
including the historical prepared alias and correction, from source-pinned
plans. The existing completed retirement of 1256's predecessor is left under
its original protocol. It checks the immutable forward receipts, verifies the
exact three ordinary TARs and complete hardlink graph, downloads and verifies
the required independent GitHub archive bytes off the persistent mount, and
uses a separate display_app peer with locked PostgreSQL authority and fresh
authenticated complete fleet inventory. Only then can it publish a separate
chain retirement intent and remove the named private aliases. No ordinary
store name, database record, local client release or GitHub asset is deleted.
The mount lifetime fence and 64 MiB staging reserve are unchanged. Backup is
not an authority input for this artifact-only operation.

A restart validates the original receipt plus the exact retirement prefix.
If a retirement is interrupted, resumption requires the same closed registry,
unchanged locked durable dependency digest, exact intent and freshly verified
remote archive. A new scope always requires fresh authenticated survey
admission. Unknown paths, unexpected hardlinks, stale/mismatched authority
and altered receipts fail closed. A failure before writing an intent can
defer maintenance; no new successor may begin while earlier completed
retirement remains incomplete. A write-phase failure stops startup for exact
recovery. No operator should manually remove a private TAR or journal.

The root coordinator emits DISPLAY_CHAIN_RETIREMENT=COMPLETE (or
DEFERRED_FRESH_EVIDENCE before mutation) on stderr. These markers are not a
release approval, deployment or promotion authorization. After deployment,
perform the read-only disk/registry/receipt audit and check the actual
available capacity against the exact approved incoming bundle size plus
64 MiB. Do not equate the candidate ZIP size to the approved TAR size.

Once private bytes are retired, a Render image predating this journal-aware
restart verifier is not a valid backend rollback image. Recover with a
journal-aware source and the authoritative GitHub archives. ClientFlow
release rollback continues to use the normal signed server/local protocols.

### 69F-I72B — immutable source across technical continuation

A successful canonical build is never rebuilt merely because trusted main has
advanced for server-only work. The candidate source SHA, matrix audit SHA and
current green workflow SHA are independent bindings. Automatic technical
continuation obtains the candidate source from the exact bounded artifact
inventory of the successful evidence run, verifies the canonical build and
matrix, requires ancestor relationships and unchanged candidate inputs and
release-policy blobs, and independently verifies both source and current CI.

The downstream automatic approval and archive workflows receive a separate
expected workflow SHA, recheck current checkout/continuity, and retain every
canonical byte, metadata, approval-reference and archive gate. Attempts are
deduplicated across workflow commits by original candidate source; ambiguous
or failed previous attempts do not cause automatic retries. Build admission
also recognizes an existing attempt before new-build-only checks. Constant
stage labels identify a blocked step without exposing credentials or remote
responses. No new runtime or publication authority is created by a matrix.

For engineering recovery only, run **ClientFlow automatic technical release
continuation** on green main with the exact successful matrix or approval
run ID as `evidence_run_id`. The same verifier and duplicate guards apply;
no new candidate build, manual byte substitution, or client deployment is
permitted. A changed client tree, release policy, or verifier contract blocks
continuation and requires a separately reviewed resolution. The controller
does not bypass standard promotion, physical qualification, or rotation.

The independent general archive audit also resolves the exact original
candidate SHA from the successful canonical archive run and verifies the
unique approval run by immutable source identity across dispatch commits.
It records the real approval, archive and matrix audit commits separately,
then reconstructs bytes from the original candidate source. The successor
review rechecks these bindings and the original metadata and matrix; its
current audit checkout must remain on the same green main until review.
No historical reviewed evidence or existing registry registration is rewritten.

### 69F-I72F — exact matrix-selected build and preapproval recovery

The canonical approval resolves the successful matrix first, then downloads
its exact bounded metadata artifact and checks the original build run by
ID. It never searches a limited list of successful builds or selects a
different build. The downstream exact handoff, installer, candidate hash
and full matrix verification remain mandatory.

Engineering recovery is available only through explicit continuation
dispatch with `evidence_run_id` and `recover_approval_run_id`. The latter
must identify the single earlier, failed first approval attempt for the
same immutable source, with the exact canonical job and an early failure
at the build lookup, skipped approval/record/upload steps and zero
artifacts. Both the dispatcher and canonical approval recheck this
evidence. Automatic continuation without an explicit recovery ID never
retries a prior attempt. Independent archive audit requires a unique
successful approval and accepts at most one older, independently proven
preapproval failure. Any executed approval, additional attempt, artifact,
ambiguous job or rerun fails closed. No client, registry, release identity,
Render store or promotion authority changes in this recovery.

### 69F-I74 — central successor review (no operator workstation)

The existing canonical build, preparation, approval and archive producers
remain unchanged. The central reviewer may consume an earlier successful
archive audit only if its actual commit is an ancestor, its producer blobs
and candidate continuity match, and all original evidence is independently
resolved by immutable run and artifact IDs.

The Render internal successor-evidence POST route accepts only signed
short-lived GitHub Actions OIDC tokens for the exact repository ID,
canonical main review workflow, runner environment, audience and issuer.
No operator password, PAT, new environment secret, browser action, or
database mutation is required. The route runs the existing bounded
repeatable-read authenticated inventory and store observation, with no
rollout or deletion authority. The compiler independently checks deployed
source ancestry, observation-producer equality, registry, catalog, policy,
ten-minute freshness, canonical evidence and green main CI.

The central review workflow has separate read/OIDC and PR-write jobs.
The second job re-resolves the evidence, generates exactly the new review
document, registry JSON, registry digest pin, append-only chain pin and
source checksum manifest, then replays the generated registry in an isolated
credential-free local worktree. Only one new immutable branch per successor
can be created; it is never overwritten, force-pushed, merged or deployed.
The stable catalog remains closed and unchanged. No release is installed or
promoted by either job.

GitHub may require an administrator to enable creation of pull requests
by Actions, and an authorized human to approve workflow-created PR CI runs.
Do not weaken the required green CI or human merge boundary. A failed
publisher leaves its evidence artifact available for explicit engineering
review; no automatic overwrite or ambiguous retry.

The separate technical reconciliation workflow uses a half-hourly fallback
and an optional explicit engineering dispatch. It discovers exact canonical
build, matrix, approval, archive and audit attempts, waits for incomplete
work and refuses ambiguous or failed attempts. It prepares and uploads a
durable per-stage intent before any explicit workflow dispatch, re-reads
current state, verifies the uploaded intent bytes, and never redispatches
a prior unresolved intent. Existing canonical workflow concurrency and
validation remain mandatory. No new build, rotation, install or promotion
is authorized by the reconciliation workflow. If a native event races the
fallback, observed ambiguity blocks further automatic advancement.

Initial integration: after green main CI, deploy the reviewed backend once
to introduce the new route. For an existing successful audit, run the
central review on main with the exact audit run ID, or use the reconciler
after the route is available. Preserve existing audit artifacts; do not
rebuild or reapprove an unchanged candidate. Later client-only main changes
can use an unchanged deployed observation producer without redeploying it.
Review, merge and deploy the generated registry PR only through the usual
verified gates. No Mac or local checkout is required.

### 69F-I75D — closed 1261 recovery admission after actual rotation

The deployed revision 11 registry fingerprint is
`27d7208bf1abf3349b973bfecf0fb47fc1e62852cffbf85ebcd4c57f78efdf71`.
69F-I75B observed exactly 1255, 1260 and 1261 in the ordinary store, complete
closed database dependencies, authenticated online 1260 installation and
high-water 1260, and 1,078,808,576 available bytes. Five earlier chain
retirements were completed; the newest had two private names and no pending
intent. Do not remove these manually. The next reviewed backend deployment
rechecks that closed binding and attempts existing journaled retirement.
A deferred retirement is not a successful retirement.

69F-I75C independently verified the actual 1260 and 1261 approved bundle
hashes and both exact recovery component hashes inside the immutable payload
at `client-runtime/libexec/qualification-health-guard.py` and
`client-runtime/systemd/clientflow-stable-rollback-promote.service`.
The corresponding original source manifests match, and the 1260 controller
has the authenticated automatic arm discovery producer.

Append only the exact 1260-to-1261 recovery review pin. Keep 1260 historical
review, all registry and catalog bytes, client binaries, security policy,
closed ordinary distribution and three-release retention unchanged.
After green PR and main CI, coordinate the backend deployment with the
available physical test environment. The existing machine admission,
authenticated root arm, bounded fault/recovery, one exact retry, and
qualification observers remain responsible for actual execution. The review
pin is not evidence that any of those actions succeeded. Do not manually
create a second order or assume a release is qualified from server rotation.

### 69F-I77 — exact reviewed 1261/1259 local qualification cycle

The existing PR #591 archive audit (run `48351818832`, job
`148474158421`, artifact `16309060008`) completed successfully on the exact
merge-test commit `143747030fb08ba38d28f458554a8f70f5eea11a`.
The independently downloaded artifact ZIP SHA-256 is
`dcd228904034fe92a74f597b91f8216629c1d16b6191862d283ec8afb19b4569`;
the original report SHA-256 is
`426751acbc63ca0c019fac8a44d1fdfb9235202d8eb10b39b931aceece6b3e56`.
The report and workflow identities are appended as an immutable pin
`79ecf8e28e6aabc2fc85a79c0cb8acad41047c01bdd4594821b2618061818710`; existing historical pins remain unchanged.

For closed registry revision 11, the reviewed Server predecessor is 1260,
local-only rollback target is 1259, and the forward reinstall returns to
1261. The existing coordinator must first verify the authenticated completed
Server cycle and exact local inventory, seals, signer and return authority.
The high-water remains 1261. This isolated archive proof is non-authorizing;
no physical PASS, ordinary distribution, fresh install or promotion is
inferred. No client bundle or new release build is required. Do not deploy
while the authenticated incoming recovery retry or another machine operation
is in flight; verify actual runtime state and green main CI first.


### 69F-I94 — ordinary 1.4.12 / 1262 functional qualification source

The reviewed closed revision-11 registry retains exactly 1255, 1260 and 1261.
The current source incorporates #594 and #595; main push CI 48593046452
for 698b0986b0236468474e588d08cde8d4044dafb3 passed. Automatic admission
48593958631 correctly reported NO_NEW_BUILD_ELIGIBLE_SOURCE while the
registered 1261 identity remained in source. Advance the source identity
only to 1.4.12 / 1262; preserve historical approved bytes, registry, stable
catalog, trust policy, runtime lock and three-release retention unchanged.
The existing general candidate contract and automatic technical pipeline
must independently prove this exact new source, build, matrix, approval,
archive, audit and successor review. No installation or release promotion
is authorized by this source-only stage. Confirm actual backend deployment,
quiescent authority, exact approved archive size and fresh staging capacity
before any registry or rotation step. Never rebuild or replace approved 1261.

The intended functional observations are Shout out, actual Livestream frames
and proportions, and native RDP login, input and presentation. Each requires
fresh authenticated physical evidence for the installed release. The other
three functional gates remain open; the 32-gate contract is unchanged.
Calendar already has dedicated schedule, conditional delivery, override,
reboot and UI regression tests, but no independent physical calendar gate
in the existing 32-gate contract. Do not equate service health, observed
planned sleep or a mocked test with a full scheduled OFF-to-ON/reboot proof.
Review the physical calendar acceptance scope separately before declaring
whole-product completion; never manufacture a PASS or force an unscheduled
reboot just to obtain evidence.


### 69F-I95 — mandatory Calendar qualification (33 gates)

Calendar is an additional mandatory functional gate, not a CI-only assertion.
Observe a natural scheduled ON-to-OFF transition with actual completed local
power and stopped-kiosk evidence, then the next scheduled OFF-to-ON request
with an accepted canonical reboot broker response. Persist only bounded
client/credential/plan/boot-correlated evidence in the existing scheduler
state. Require a different actual Linux boot, independently corroborated by
fresh authenticated Status uptime, current Display delivery revision and
server calendar boundaries, exact completed installation chronology, healthy
Calendar service, power ON and current authenticated fullscreen compositor
proof. Missing, stale, mismatched, overridden, prior-installation or legacy
proof cannot pass. A same-day manual boot cannot substitute for the scheduled
reboot. Do not force a calendar change or extra reboot to obtain this gate.
The 33-gate aggregate must reject a report lacking Calendar. No extra polling,
DB migration, service privilege, command endpoint or release authority.

### 69F-I106 — exact closed 1262 recovery admission

On 10 December 2026, deployed main `dabce8da37eaaf1a6aa09e89437bbdc8eda6b121`
reported completed successor startup with registry fingerprint
`8c33078efa3354691ae3d502f5267f26738d622f21ad5bb8fe5e0428fca58280`.
Operator read-only I104 confirmed revision 12, all ordinary control flags
closed, stable 1255, exactly 1255/1261/1262 in the verified store,
1,301,282,816 available bytes, no DB blockers, and authenticated online
client 3 on 1261 with high-water 1261. This is a point-in-time observation,
not installation authority.

I104's subsequent component lookup failed with a TAR KeyError because the
diagnostic omitted the version-specific payload root. This was a script
error, not an archive corruption finding. For future diagnostics derive the
member name from the verified manifest payload root (verify it equals
`clientflow-<version>`) plus the canonical relative component path. Do not
guess a member path or search by basename. I105 independently verified
both complete approved bundle identities, the exact versioned member paths,
and matching original source manifest hashes:
`9472be3c453004a5995293dfed27cc7d9d17d9aaf4058ed4888ab5e695f02156`
(qualification health guard) and
`76fdbccad29ef1a0a4daf478b6377caf3e2451b58acffc544e072c3537bc1ec8`
(stable rollback promotion unit). I105 ended PASS_NOT_AUTHORIZED without
database changes. Both original archive bytes remain unchanged.

Append the exact 1261-to-1262 recovery review pin and extend the historical
review regression matrix. Do not open ordinary distribution, create a
second order, change the stable catalog or rebuild the approved client.
The existing runtime coordinator must recheck live authority, source CI,
inventory, store and authenticated root arm; the bounded recovery and exact
retry must supply actual evidence. After green PR and main CI, coordinate
backend deployment with the attended test environment. Physical qualification
and promotion remain separate; no new PASS is claimed by this review.

### 69F-I123 — immutable scope performance and recovery observation

I121 on deployed main `63e74c7eaef2ddb9dd8ac5cdc45fa36e7837b7d7` recorded
original 1262 recovery `225af43d-71b9-4467-99a7-390678f571a3` rolled back
and exact retry `628e7bca-d7a9-44f5-9b75-4a2b81c259c4` succeeded
at 2026-12-10T19:31:57Z. Seven live-runtime checks passed in the bounded
read-only diagnostic, including isolated livestream, remote desktop and
terminal domains within the same-boot gate. No DB changes.

The full I122 observer took 45.81 seconds (source CI 1.43, store 2.693,
fleet qualification 15.915, rollback observation 23.08). Its periodic
stack dumps identified repeated immutable scope resolution, filesystem
plan compilation, registry validation and archive reference verification
inside authenticated recovery and success-history validation. I122 ended
11/33 PASS, 1 FAIL (same boot), 21 NOT_OBSERVED, rollback waiting_inventory.
Render's separate 19:43:35Z aggregate then observed 19/33 PASS, 3 FAIL,
11 NOT_OBSERVED; later browser jobs still reported same-boot pending and
one OperationalError. These observations are not interchangeable, and
the database error cause has not been established.

Cache only the already verified source-controlled historical target index
and exact filesystem plan digest, bounded by the existing review-chain
limit, with no mutable caller inputs or live authority cached. Every
request still verifies the complete supplied source/target snapshots,
release metadata, revision, closed policy and valid client identity.
All live startup proofs, current registry checks, credentials, store
hashes, inventory freshness, security checks, transactions, locks and
journal evidence remain mandatory. Regression tests exercise 100 clients,
every current edge, mutated policies on cache hits, independent returned
scopes, and historical plan digest equivalence. Do not count CI as a new
physical gate. Re-measure runtime after green CI and an attended, quiescent
backend-only deployment; no client release rebuild or archive rotation.

### 69F-I128 — targeted recovery review lookup, exact local pair and DB diagnostics

I127 on deployed main `1eec02d3c75f0d0a9440165136af3af1f0b52ed4` observed 19/33 PASS, 0 FAIL,
14 NOT_OBSERVED. Rollback observation improved from 23.08 to 6.711 s;
fleet qualification rose from 15.915 to 39.998 s and total from 45.81
to 55.909 s. The two samples had different live-gate coverage, so this
is not a controlled regression benchmark. The scope cache reported 3270
hits / 3 misses. I127 stacks explicitly identified the repeated full
reviewed_chain deepcopy in recovery exercise review during nested
authenticated parent-history validation. Replace that full copy with
immutable exact historical retention membership, and copy only the
selected entry for local review. All policy, pin, credential, journal,
authority and live evidence validation remain in place.

Record exact 1262-to-1260 isolated local-only archive review from green
workflow 48618524143, job 149410083334, artifact 16439232909. The report
was retrieved from the actual successful GitHub job log and crosschecked
against the independently reviewed 1262 archive report and approved
dispatcher source manifest; artifact ZIP digest was retrieved from
GitHub metadata and is not a new local download/hash observation.
Pin the non-authorizing report bytes in the same format as prior
reviewed local pairs. The retained Server predecessor is 1261; 1260 is
outside the three-release server store. Require actual successful
Server rollback and return, authenticated inventory, signer, locks,
local bytes, permit, execution and return proofs before physical local
qualification. No additional release, promotion, rotation or deletion
authority is created by the archived fixture or its pin.

Render 20:06:33Z still reported rollback_admission:OperationalError.
Preserve the exact transaction and fail-closed behavior; emit only a
bounded driver SQLSTATE if available (never SQL or parameters), to
distinguish timeout, lock and other DB conditions. Do not infer the
cause from the exception class. Re-observe after green CI and an
attended quiescent backend deployment; no client release rebuild.


### 69F-I144 — graphical qualification failure lifecycle and bounded diagnostics

Baseline: deployed main c08346edc69268e5734626bdb3de08d967a78655,
1262, Render observation 2026-12-10 20:55:36Z: 25/33 PASS, zero FAIL,
eight NOT_OBSERVED, promotion unauthorized. I138 confirmed both exact
Server and local rollback/reinstall cycles complete, with no DB changes
in the verification command; do not repeat them just to obtain evidence.
I140's diagnostic import failed without HLS_BASE_DIR=/tmp/display-hls;
I140-B explicitly supplied the existing startup value with display_app
and the exact live commit. Use bounded systemctl/journalctl commands:
I143's unbounded systemctl diagnostic stalled; I143-B restored bounded
observation. Two reported RD worker attempts (20:37:23–39Z and
20:48:23–37Z) reached root_mapped, then closed/failed after about 4–5 s.
IncompleteReadError is downstream, not a proven browser root cause.
The installed worker suppresses raw errors by design; add allowlisted
exercise and compositor guard stages without exporting pixels, URL,
credentials, challenge or exception text. This is diagnostic only; it
does not relax any input, geometry, marker or root cleanup requirement.

The functional and visual Shout coordinators previously removed
in-memory jobs but did not finalize persistent unsuccessful machine
sessions. Close only the exact server-owned order under the existing
per-client transaction lock, with a matching server start and no success
proof; retain the original deadline and attempt/cooldown history.
Reconcile expired graphical orders in bounded batches (32), including
offline clients, after restart. Never treat a failed/expired session as
actual physical cleanup or PASS; leave human sessions and completed
proofs untouched. No manual SQL, schema or release authority changes.
The diagnostics change client source and therefore cannot diagnose the
already installed worker without a separately reviewed client release;
do not install one automatically. Preserve the natural scheduled
calendar cycle. Outstanding: actual RD assertion/root cause, Shout
proof, concurrent Livestream/RD, real Control Room and release UI
browser producers, calendar evidence and final qualification. No new
PASS may be claimed from this implementation or CI.


### 69F-I144-B — independent graphical failure boundaries

I144-A confirmed deployment d8263359-3833-4579-a845-ce63f9b0c51a
(1262, completed 2026-12-10 20:33:48.640392Z), three persistent RD
orders (two connected with transport receipts, third authorized with
only start), two authorized Shout orders without proof, and six of
seven live checks PASS. The kiosk check was NOT_OBSERVED with the
explicit planned_display_sleep diagnostic: schedule off, no manual
override, calendar running. Render reported 23/33 after the natural
22:00 local sleep. No database or client changes were made by either
diagnostic. Do not treat this scheduled sleep as a new failure.

I144-B reproduced visual Shout denial before_surface at 20:44:48Z
and 20:56:42Z. The overlay had not been admitted. The third RD
attempt reached root_mapped at 21:00:02Z and worker_failed at
21:00:06Z. It overlapped scheduled sleep but repeated the earlier
4–5 second post-map pattern. Neither observation establishes the
exact failed assertion. The initial CI on #601 passed (48647450157,
PostgreSQL smoke 48647450049); subsequent edits need new CI.

Separate Shout RPC, response shape, marker, nonuniformity, monitor
identity and fresh-sample denial stages. Distinguish the existing
Mutter stream start, GStreamer pipeline, fresh sample, RGB layout
and buffer path, and pixel measurement; log only fixed codes and
bounded attempt ordinal, not exception strings, raw pixels or
monitor identities. Preserve every existing positive acceptance
guard and the capture cleanup. Serialize admission of the two
graphical coordinator ticks before reservation and registration;
do not allow independent async ticks to start competing graphical
jobs. This lock does not prevent the future dedicated, explicitly
coordinated Livestream/RD integration exercise. No deadline or
retry bound is extended. These changes do not assert physical PASS
or establish the root cause of a previously failed capture.

### 69F-I145 — viewer lifecycle ordering across browser visibility

The I144-B head d3493bc5351bc73ec4b5c3f956751a3fad40a8ae passed
CI 48649714498 and PostgreSQL smoke 48649714593. The running backend
remains c08346ed and 1262 remains installed. The authenticated scheduled
sleep continues; do not interrupt it or promise that old-boot browser,
terminal and file evidence automatically carries forward across reboot.

Both ordinary Livestream detail and wall previously reused a desktop
viewer ID after explicit leave. The server reopened ended rows on
heartbeat, including delayed requests. An old async response or late
cleanup could therefore affect a newly activated viewer. I145 introduces
one server-fenced cf-viewer-v2 identity per activation, single-flight
heartbeats and stale-response isolation shared by both views. Explicit
leave is terminal for these identities, even if it overtakes the first
heartbeat; a closed row uses the existing per-client transaction lock and
never registers presence or creates a capture generation. An unseen
viewer tombstone does not reset the stop-grace boundary. Ordinary
lease expiry remains recoverable until explicit leave. Legacy viewer
identities retain their existing contract, so frontend/backend rollout
order remains compatible. Existing authentication, explicit-stop latch,
25-second heartbeat, 30-second warm grace, media permissions and
server-owned capture lifecycle are unchanged. No per-heartbeat durable
write or database migration is introduced. Test races in both directions,
principal isolation, short tab switch identity, stale responses, timeout
and recovery. These are functional lifecycle corrections, not proof of
simultaneous live RDP and HLS or a new release qualification PASS.


### 69F-I146-C/D — visual capture source compatibility

Natural wake/reboot on 2026-12-11 restored the two kiosk gates and
qualified the calendar cycle. Render at 08:13:10Z reports 26/33,
zero FAIL and seven NOT_OBSERVED on 1262/c08346ed. I146-A repeated
the four-second post-root-map RDP denial on the new boot, while the
installed RGB synthetic component passed. I146-B reached actual
Mutter ScreenCast and pipeline startup but received no frame.
I146-C on libmutter-18-0 50.1-0ubuntu2.5 observed zero source/sink
buffers in normal and bounded modes. The reviewed Livestream
DMA-BUF GPU import chain yielded one source and one sink buffer,
and a decoded RGB sample, but pixel measurement failed an assertion.
This is source compatibility evidence, not proof of visible content
or a complete Shout challenge. The failing pixel assertion was not
individually reported. No client configuration or database changed.

I146-D uses that exact package and available GL elements to select
the known DMA-BUF path for visual capture only. It retains the
ordinary RD capture path and existing normal/ bounded fallback for
other platforms. At most two additional actual RGB samples after
a uniform DMA-BUF sample are permitted; each must have new sample
provenance and strictly increasing read timestamp. The agent's
marker, nonuniformity, monitor, timestamp and overlay acceptance
guards remain unchanged. No sandbox permission, broker timeout or
release proof requirement changes. This is a candidate correction
requiring green CI and actual installed-release verification, not
a physical PASS. RDP post-map denial remains separately unresolved.


### 69F-I147 — bind stable real viewer geometry before physical mapping

The prior I146-D head 71a149cd passed CI 48746491823, PostgreSQL
48746491814 and real Chromium MSE 48746491854. Render remained
26/33 on the installed 1262. The RD worker previously accepted
any unoccluded canvas dimensions after transport progress, without
checking the same fit/centering/outer-viewport contract that its
first actual challenge observation requires, without establishing
stable geometry and without preserving the viewer tree across
the root mapping. Transport readiness is not proof of desktop
paint. I147 applies the existing complete-fit contract before
begin, requires two matching observations in the existing startup
budget, retains exact document and iframe identity, and confirms
that native 1:1 can fit without clipping. A changed document fails
closed rather than being adopted by the exercise. The challenge
marker, actual compositor screenshot, input sequence and physical
root cleanup receipts are still required. No extension of physical
challenge lifetime or relaxation of proof. These are independently
identified contract gaps; the earlier post-map failure is not
proven to originate here. Verify installed candidate physically.

The I145 viewer reconciliation excludes only unseen leave
tombstones, preserving nullable historical end reasons in the
grace lookup. The sweep delegates to the same locked per-client
reconciliation; no duplicate sweep policy or schema change.


### 69F-I148 — canonical realtime visibility and restart reconciliation

I147 head c9961872 passed CI 48748600561, PostgreSQL smoke 48748600646
and real Chromium MSE 48748600578. Running 1262/c08346ed remained
26/33 at 09:00:57Z on 2026-12-11. The list and detail Control Room
consumers used Number(wake.generation || generation) and Math.max,
which could mask a valid generation zero after backend restart.
They also retained capability waits in hidden tabs. I148 shares
strict capability/wake validation across list, detail, detail
deployment state and release administration. A lower generation
forces reissue and snapshot-after-subscription instead of keeping
an obsolete high-water mark. List/detail subscriptions are
visibility-owned and abort on hide, route teardown and logout.
The detail hot-read also aborts on logout/unmount; a cancelled
response cannot update the mounted presentation. Preserve the
ordinary 25-second long wait, reconciliation cadences, backend
authorization and release review/receipt behavior. No new
endpoints, human login bypass, database migration or operator
qualification UI. Tests cover generation zero, malformed replies,
restart, hide/show, logout and no duplicate scope. These are
functional browser lifecycle corrections, not authenticated live
browser qualification producers; the three outstanding browser
gates remain NOT_OBSERVED until independently exercised.


### 69F-I150 — stage next ordinary 1.4.13/1263 candidate

PR 601 merged at 32524a79fb53d4f1762336bf493d2a1e3d134b24.
Exact main CI 48754765387 succeeded. Automatic build admission
48755653557 succeeded with NO_NEW_BUILD_ELIGIBLE_SOURCE; the
existing source still identified 1.4.12/1262. Both Render services
were still on c08346ed. The latest inspected runtime observation
at 09:36:42Z on 2026-12-11 was 26/33 PASS, 0 FAIL, 7 NOT_OBSERVED.
Prepare only the next ordinary candidate version and sequence, using
the version-neutral reviewed predecessor contract. Registry revision
12 stays closed with retained 1255, 1261 and 1262. No registry,
policy, catalog, signer, deployment, rotation or database changes.
The canonical build admission must independently check the complete
reviewed predecessor and remote unpublished identity before dispatch.
The exact signed archive, independent audit, closed successor review
and actual store/capacity observations are separate requirements.
I146-D and I147 remain physically unverified until the new candidate
is installed through the authorized procedure. Existing 1262 PASS
observations are not transferable proof of the next release. Recheck
same-boot, installation-specific rollback and natural calendar evidence
without forcing calendar changes or counting synthetic tests as PASS.
No pilot or special distribution. Preserve the three-release limit.


### 69F-I162 — exact closed 1263 recovery and local pair registration

PR 603 merged at 0ccb7d9c69e567f1979e31dd815a6291321e49ac; main CI 48797251050 passed.
Render backend dep-dce05sc9v7es73ejkbug and frontend
dep-dce07cflot8c739ugp6g became live on this source. Backend logged
DISPLAY_FLEET_SUCCESSOR=COMPLETE:fcc979c98fbd9d5f32aef5c8b37451c29a2194f6fabbec7d2275e1ed6b8a3b66
and DISPLAY_CHAIN_RETIREMENT=DEFERRED_FRESH_EVIDENCE; retirement is not
claimed complete. I161 operator read-only output independently matched
registry revision 13, exactly retained 1255/1262/1263, 1,075,609,600
available bytes, no DB blockers, and online client 3 with durable
1262 installation. Both approved TARs and version-rooted recovery
component bytes matched their original manifests; no database or store
changes. Register only the exact 1262->1263 recovery edge. Existing
fresh locked live checks, automatic root arm, one recovery and exact
retry remain mandatory.

Register the isolated local pair from successful workflow 48793565891,
job 150012680440, artifact 16525868278. Report recovered from the actual
successful job log, with manifest/tree identities crosschecked against
the registered independent archive evidence and dispatcher hash against
the original source manifest. Artifact ZIP digest is GitHub metadata,
not a separately downloaded ZIP observation. Local 1261 and return 1263
require the completed authenticated Server 1262 rollback/reinstall anchor,
actual local inventory/seals, signer and live locks. Extend historical
and multi-client regression cases without altering authorization guards.
Ordinary catalog, registry, release source and three-package store remain
unchanged. No rebuild or pilot. No physical PASS is inferred. Render
reported 0/33 on the new target before admission; old 1262 evidence
remains historical. After green PR/main CI, deploy the backend only
when the actual test runtime is quiescent and verify authenticated execution.


### 69F-I200 — stage next ordinary 1.4.14/1264 candidate

PR 605 merged at c4ef653c5cf8fe4c753d3fa569a93bc6222dcec8.
Exact PR head 95df1524e192ca5b4fb2daab7915d80cd2408ffa passed
CI 48868447263, PostgreSQL smoke 48868447153 and real Chromium
MSE 48868447100. Exact main CI 48870036983 passed; automatic
build admission 48870890130 reported NO_NEW_BUILD_ELIGIBLE_SOURCE.
Both Render services were still live on 43ad6fc38343 with manual
Deploy. Registry revision 13 is closed and retains 1255/1262/1263.
Advance only the source version and sequence, preserving registry,
policy, catalog, signer, database and three-package storage cap.
The ordinary automatic admission must independently verify the
reviewed predecessor, full manifest and unpublished remote identity.
I195-I199 capture, expected-content challenge, Shout and RDP marker
and desktop viewer deadlines are not physical release PASS evidence.
The 24/33 uncontested handoff count is historical, not a new-release
receipt. Require signed archive, independent audit, closed successor
review and live capacity/authority checks before installation.
Observe authenticated actual RD, LS, Shout, browser integrations and
calendar evidence on the exact new installation; retain all attempt
bounds and exact rollback/reinstall requirements. No pilot, bypass,
intermediate deployment or inference of physical success.

### 69F-I213 — exact closed 1264 recovery and local pair registration

PR 607 merged at 88f707d27d10ec8789e150a4eb58a355cd795213; main CI
48952951403 passed. Render backend dep-dceggcs9v7es73b0k2bg and frontend
dep-dceggdugekts73bqae00 were live on this source. Backend logged
DISPLAY_CHAIN_RETIREMENT=COMPLETE and DISPLAY_FLEET_SUCCESSOR=COMPLETE
with fingerprint e4df06cd6440e0467660fb08866c4e2693cf5b4132ab84f6c6068f599b5c4212.
I212 read-only operator evidence at 2026-12-12T08:45:54.383710Z
verified closed revision 14, exactly retained 1255/1263/1264,
1,298,264,064 available bytes, no DB blockers, authenticated online
client 3 active on 1263 with high-water 1263 and 18 local records.
Both approved TARs and version-rooted recovery guard/unit bytes
matched their original manifests. No live mutation or install occurred.

Register only the exact 1263->1264 recovery exercise. Preserve the
existing automatic root arm, one exercise, authenticated recovery and
exact retry gates. Register the isolated local pair from successful
workflow 48952372345, job 150562386744, artifact 16607427772.
Report recovered from the successful job log; both manifest/tree
identities matched the independent archive evidence, and dispatcher
hash matched the original source manifest. Artifact ZIP digest is
GitHub metadata, not a separately downloaded ZIP observation.
Local 1262 and return 1264 require the completed authenticated Server
1263 rollback/reinstall anchor, fresh local inventory/seals, signer and
live locks. Extend existing historical and multi-client regressions.
Ordinary catalog, registry, release source and three-package store
remain unchanged. No rebuild or pilot. No physical PASS is inferred.
After green PR/main CI, verify quiescence before backend-only deployment;
then verify actual authenticated installation and qualification.


### 69F-I230 — final functional qualification work branch (not release authority)

Release 1264 on Viborg1 reached 26/33, with 0 FAIL and 7 NOT_OBSERVED
in the Render observation at 2026-12-12T09:55:52Z. The independently
verified installation/recovery/Server+local rollback/reinstall chain
completed. The three native functional RD attempts failed before the
root mapping receipt; the capture journal reported the missing
cairo.Context foreign converter on each of them. The canonical Ubuntu
host lock omitted python3-gi-cairo. Declare both Ubuntu system Cairo
bindings, require the foreign converter before opening the input surface,
and exercise the GTK snapshot -> Pycairo Context conversion in the
existing mandatory Ubuntu host capability gate. Host-free tests cover
additive installation, idempotency and fail-closed surface startup.
No attempt reset or actual GTK/RDP functional PASS is inferred.

Keep the remaining functional work on this branch until reviewed as a
coherent package: native RDP physical exercise, Livestream visibility
and concurrent RD, authenticated Control Room and release administration
browser evidence, and Calendar. The Calendar gate must observe a real
scheduled sleep and wake/reboot after the final installation, with
restored kiosk and current same-boot evidence. Do not copy earlier
release or boot proofs. Plan around the natural calendar boundary;
do not force or silently modify the customer's schedule. No new release,
deployment, promotion, or widening of release authority is implied.


I231 CI 48961086417: Ubuntu 26.04 platform proof and PostgreSQL smoke
succeeded; backend suite failed 11 historical fixture/transport tests.
Freeze the original exact 1259 platform lock (SHA-256
00f91a5bb65845223d5a75e6529f060a8bce8f63134140dd032b3074997d6cad) in the historical fixture; do not modify sealed pins.
The only current lock change is two additive Ubuntu host packages;
all runtime/platform/bootstrap artifact declarations are identical.
The deterministic transport builder writes only locked artifact members,
not the host requirements. GitHub release metadata confirms the existing
1251 transport asset digest 14c5fee3193b8a8c93559643afa5bf96de910ca64233e483628aafee643021fb
and size 222248960. Rebind the exact full current lock digest to that
unchanged transport. No claim of a new archive download; the canonical
build still independently checks the entire archive/member bytes.
Keep the historical hash checks and fail-closed full-lock binding intact.


I232: exact CI 48961682542 completed with 10 failing historical tests,
all at the remaining sealed automatic-build-transport.json pin; host
and frontend proofs and PostgreSQL smoke succeeded. Compare the entire
branch diff against the 1259 sealed pin set: only the platform lock
and automatic transport record changed. Preserve both original files
as independently pinned historical fixtures, never rewrite the pins.
Calendar is already a required physical cross-boot verifier. Add
bounded reason codes through the existing read-only observer, shared
fleet count contract and periodic runtime log (no new polling).
Distinguish prior installation/credential, missing cycle, boot grace,
manual override, pending reboot and invalid evidence without inferring
PASS or changing power/reboot behavior. Validate reason counts for
1/25/100/200 clients. Observe only a real scheduled sleep and wake after
final installation; re-observe same-boot functional checks after reboot.
No calendar configuration edit, reboot request, attempt reset, release
or authority change. Remaining authenticated browser producers are
not completed by this change.


I233: exact branch CI 48962451864 and PostgreSQL smoke 48962451866
passed after I232. Extend the actual rendered isolated Chromium
qualification fixture with desktop session lifecycle, frozen frame and
explicit restart, and authenticated-fixture Control Room panels.
The existing release administration browser order/receipt contract
remains mandatory. Synthetic fixture scope and physical_acceptance=false
are unchanged. This establishes executable regression coverage for
the browser portions; it is not the missing live evidence producer.
Production browser exercise still requires a reviewed narrowly scoped
real-client/real-server protocol, no synthetic production principal,
no unverified order, no borrowed CI PASS. No release identity or
authority change.


I234: exact I233 CI 48963658845 and PostgreSQL smoke 48963658955
passed. Use 29/30 and 179/180 second desktop boundaries instead of
the arbitrary 5/20 second cases. Preserve native decoded aspect
through local frame capture and teardown (no layout redesign, no
mobile or other-viewer changes). Observe the canonical closed release
administration server projection once per read-only fleet transaction,
bound to the actual verified installation epoch. It is supporting
evidence only; the authenticated HTTP superadmin route, authorization,
rollback orders and gate requirements remain unchanged. No real
browser session, overlap proof, new physical PASS or release authority.


I235: I234 CI 48964708490, actual Chromium MSE 48964708488 and
PostgreSQL smoke 48964708486 all passed. Include existing manual
Sleep/Wake controls in isolated Chromium regression. The current Wake
contract is display-only, not an automatic kiosk Start or host reboot.
Add read-only support for the latest two actual operator Display power
commands after the installation epoch, requiring canonical successful
completion timestamps, retained attempt count, exact off/on result and
current on record. All claim fields including claimed_at are cleared on completion; do not infer original
boot or credential, panel illumination or browser acceptance. Manual
override cannot supply the scheduled Calendar gate. Never issue power
orders from the observer, change customer schedule or require a new
manual acceptance screen. The authenticated live browser producer
and actual RD/LS concurrent presentation remain unfinished.


I236: exact I235 CI 48965658545, Chromium MSE 48965658537 and
PostgreSQL smoke 48965658567 all passed. Add server-owned optional
media overlap journal to the existing native functional tunnel.
Sample authenticated current HLS manifest publication after independently
counted bidirectional traffic and at actual relay closure. Require exact
installation, boot, both current credential bindings, unchanged generation
and a real sequence advance inside that interval. Persist only after the
independently verified RD proof has committed; no new viewer, capture,
command or privilege. Reserve the event against public submission.
The optional read is bounded and does not change ordinary RD or LS.
Revalidate on observation; missing samples remain unobserved. Publication
overlap is not real simultaneous browser playback or tab visibility.
The existing 33 gates and closed authority remain unchanged. No completed
authenticated operator-browser producer is claimed. Manual Wake remains
display-only; no calendar or power action is initiated.


### 69F-I247 — prepare the next ordinary source candidate 1.4.15 / 1265

Exact I246 head 8022144ab80bb9ba2575e3a4ba8db98a80fc2013 completed
CI 48979279888, PostgreSQL smoke 48979279911 and real Chromium MSE
48979279913 successfully. Reviewed source registry active revision 14
is disabled, with high-water 1264, exactly three retained releases
1255/1263/1264 and no registered pending qualification edge. The GitHub
1.4.15 tag prefix has no matching refs. Stage only the next source version
and sequence; preserve the registry, catalog, approval and security
policy, lock/transport identity and storage cap. The canonical admission
still independently verifies the reviewed predecessor, source manifest
and remote unpublished identity before any build. No unsigned or signed
artifact, registration, deployment, approval or installation is created
by this source change. Use the existing main-based general release path
after reviewed green CI and main CI. Do not reuse the registered 1264
identity for modified client bytes.

The separate live operator runner key has a tested exclusive provisioning
and validation CLI (see CLIENTFLOW_LIVE_OPERATOR_BROWSER_OBSERVATION.md).
The private key remains on the protected dedicated workstation; the
backend receives only the public key. Ordinary login and independent
physical qualification remain required. Do not treat successful
provisioning or CI as one of the 33 physical PASS gates.


### 69F-I263 — closed revision 15 qualification admission

Backend and frontend live on 17d2a8f78faba9b480809226f8b7119553bca5b7;
startup logged DISPLAY_FLEET_SUCCESSOR=COMPLETE for
a8dfb350e0e2962b8d4b790b0e652f77528755b8d25633e9903f91599bb857f6. First observer reported zero
selected exercise clients, 33 NOT_OBSERVED; installation selection
returned history_compatible_baseline. The recovery pin for 1265 was
absent, and the local pair review was not registered. Do not interpret
this as installation failure or carry forward 1264 PASS.

Append only 1264 -> 1265 recovery review and 1265 -> 1263 -> 1265
local pair, with 1264 as the reviewed Server predecessor.
The original local pair artifact 16623904115 from run 48992318287,
job 150689474209, was downloaded and ZIP SHA256 independently matched
GitHub metadata; the report also matches the successful job log.
The approved archive report independently binds both local pair
manifest and source tree digests. Both original Git source component
bytes matched their manifest digests. The updated archive audit must
also independently verify extracted guard/unit bytes from both
approved TARs against those pins before merge. No client rebuild,
ordinary authority, physical PASS or retention change.

Future registrations must include exact recovery pin and local pair
evidence before deployment intended to initiate qualification. The
audit now validates a registered recovery pin against original Git
source and approved extracted archive bytes without changing runtime
authority. Existing fresh inventory, store, authenticated root arm,
bounded attempts, locks and signer requirements are unchanged.

### 69F-I298/I299 — Chrome platform maintenance admission

The single release authority for Chrome is the reviewed ClientFlow platform
lock, not client-side Google APT or unattended upgrades. See
[Dependency maintenance: Chrome](../DEPENDENCY_MAINTENANCE.md#clientflow-chrome-maintenance-69f-i298)
for the signed discovery workflow, exact candidate checks, physical baseline,
failure handling, required regression and open implementation items. The
workflow may produce a proposed lock and optional transport-only artifact;
neither grants build, publication, deployment or promotion authority.
Do not install directly on a client or enable a competing package source.
For a verified newer Chrome candidate, the reviewed lock, canonical transport
descriptor, staged successor identity, archive and existing green PR/main CI
and reproducible release-build chain must agree before general release
admission. Verify actual installed and running browser version and complete
the broad physical 33-gate qualification including refresh and rollback.
No pilot or separate retention exception. Until the automatic handoff, fleet
telemetry and live verification are completed, they remain open in #614/#613.
The daily observation's matching result is not a security guarantee or a
physical PASS. Preserve the exact observation and candidate provenance before
the seven-day workflow artifact expires.

### 69F-I302 — session-wide kiosk pointer inactivity

The existing Browser Guard hides the cursor only in the main document by
CSS. That cannot cover native browser chrome, cross-origin frames, the
local status GUI or GNOME desktop. The managed kiosk cursor extension uses
GNOME Shell 49/50 Mutter cursor visibility inhibition and compositor idle
measurement, scoped to clientflow-kiosk and fenced by its presence in the
active release. The required inactivity threshold is **5000 ms (5 seconds)**
for both compositor and Browser Guard. The compositor checks every 250 ms
and pairs exactly one visibility inhibition with its release on real
activity. On disable, invalid observation, or rollback to an older release
without the extension, release it. Do not change cfadmin, input handling,
sleep/wake, RDP or media policies; no X11 tools, cursor warping, downloaded
third-party extensions or forced Shell/GDM restart. Platform preparation
copies fixed release-owned files to the system extension directory; existing
kiosk session policy reconciles only this UUID. An existing Shell may need
the next controlled login before discovery; configuration is not active
runtime or physical proof. API reference:
https://gjs.guide/extensions/upgrading/gnome-shell-49.html (Meta.CursorTracker).
Verify GNOME version and actual extension state, then physical cursor
visibility on kiosk, embedded page, local GUI, after refresh, RD/LS use,
sleep/wake, login and rollback. Record actual idle timing and restore normal
kiosk. Do not declare the exact cause of Viborg1's reported cursor observation
without physical evidence. Browser Guard CSS remains a fallback, not global
cursor authority. No new gate count or release exception.

### 69F-I303 — source-reviewed transport recipe handoff

The existing immutable schema-1 transport remains supported. A newer Chrome
candidate may instead be admitted by a reviewed schema-2 transport recipe
paired with the exact platform lock in the same source commit. The Chrome
workflow produces the proposed pair and a read-only actual reconstruction
proof; it never commits the pair itself. Canonical build preflight derives
the exact Google package URL from the locked Chrome row, fetches the
existing pinned reusable transport, independently regenerates and verifies
the final TAR size/hash, and then applies the unchanged materializer and
two independent release builds. The automatic dispatcher requires exact
green main CI, source identity and existing release gates before dispatch.
No reliance on expiring PR artifacts or alternate approval path. Review
actual running browser version and profile compatibility across the planned
upgrade and both Server/Local downgrade cycles before admitting a newer
Chrome pin. The fixed shared browser-profile may contain newer-version
state; a safe migration/rollback policy must be verified, not assumed.

### 69F-I305 — browser version isolation across release rollback

The exact signaturally verified Chrome 159 candidate lock and schema-2
transport recipe are paired on the review branch using I304's actual
reconstruction evidence. This is source review only. Existing 152 uses
its original profile and XDG paths, so older release code can still open
its own unmodified state. New Chrome versions get private separate
profile and XDG directories keyed by exact Debian version. No implicit
cookie acceptance, migration or deletion of previous profile state.
A first visit may need new site authentication; verify the exact kiosk
content, running browser identity, refresh, cursor, graphical services,
calendar and both rollback sources in the physical regression. Inactive
profile storage is not automatically removed; assess disk separately
from the release archive retention policy. The committed recipe is
reconstructed and materialized on PR CI even when it matches upstream.
The release runtime still requires actual approved source and existing
release gates; source candidate selection is not physical PASS.

### 69F-I317 — exact 1266 recovery and local pair registration

PR 619 merged to 610b576c69626d641dd36f79f3e0d0df60d6d942; main CI
49145538561 passed. Closed revision 16 retains 1255/1265/1266.
Local pair audit 49141032965, job 151165749151, artifact 16687915372,
ZIP SHA256 2549532b7922637c406e583b1aeae53ac481d20470e4c20b74e7d39f051ce04c, independently downloaded and checked against artifact metadata and job report.
Register 1265 -> 1266 recovery and 1266 -> 1264 -> 1266 local pair,
with 1265 the exact Server predecessor. Both original Git guard/unit
components match pinned source digests. Require archive CI to verify
actual extracted component bytes and emit APPROVED_RECOVERY_COMPONENTS=PASS_NOT_AUTHORIZED:2 before merge.
Preserve closed registry, all existing live authority and retention gates;
no client rebuild, physical PASS, rotation or promotion is implied.
Green main CI precedes one coordinated deployment. Actual client local
inventory and protected retention dependencies must be verified, not pruned
from the reported count alone. CI optimization PR 618 remains separate.

### I330–I335 — consolidated 1266 to candidate 1267 handoff

Dated evidence, not present-tense physical certification. [I330–I334 engineering record](https://github.com/kulvib/display-planiq/issues/614) and [documentation closure #613](https://github.com/kulvib/display-planiq/issues/613) remain the detailed audit trail.

- #620 registered exact 1266 recovery/local return pair at main 5e0d166908d6dc652dafcbf2e0c312ff6adfe7c6; CI 49147985304 success. Render deployed that backend commit; current live component identities must be rechecked. Closed revision 16 retained 1255/1265/1266. The authenticated 1266 return cycle completed at 20:21 UTC (21:21 CET) on 13 December per I330. Last I330 aggregate was 27 PASS/0 FAIL/6 NOT_OBSERVED. [Evidence](https://github.com/kulvib/display-planiq/issues/614#issuecomment-7679714631). Do not copy this count to a new boot/release.
- I325-B: all three physical native worker attempts reached mapped GTK surface and failed input_pointer_pixels / marker_nonuniform_mismatch. Ordinary operator pointer and concurrent LS/RD observations did not establish the automated gate. #622 fixes the ambiguous unchanged neutral-arm marker with an independently observed seed-bound intermediate marker before pointer motion; no gesture/gate/timeout weakening. Actual physical root cause not demonstrated.
- #618 merged 8c7765ac030f12a9f7e237e0f125fe63a7f2de2d; #622 merged 603b4c40c60b736dcab921b5f211c28d4d8d7ccc; #623 merged 925e8721833a6cee7588f1e0a725bf468b66183c. Main CI 49161982025, 49163096452, 49164987968 green respectively. #623 preserves literal SSID/PSK whitespace and backslashes; no actual NM/network activation test performed. #618 mandatory lanes and historic source verification are in the workflow inventory.
- Branch inventory and dispositions: 346 refs including main, 608 then-closed PRs; exact ancestry, squash-merge and actual source comparison, not blind merges. Seven historical RD PRs closed, no branch deletion. Identity #389 and predecessor intentionally not integrated pending G1 security/provider qualification. [I333 audit](https://github.com/kulvib/display-planiq/issues/614#issuecomment-7680451636).
- 1266 automatic build admission 49165472909: NO_NEW_BUILD_ELIGIBLE_SOURCE; reconciliation 49165708618: NO_NEW_CANDIDATE; keyless live observation 49165092390: PENDING. Successful workflow outcomes, none is a new physical gate/build.
- #624 initial draft 016a67620987c1236d7657ef06821134c084ced3 sets VERSION 1.4.17 and release sequence 1267, preserving authority and lock inputs; CI 49167927507 and single-node smoke 49167927443 passed before I335. Final I335 head requires its own CI. No candidate artifact, promotion, installation, rotation or deployment has been performed by preparation.

**Ordered continuation:** protect natural 1266 calendar cycle; fresh read-only observation after scheduled wake (planned 09:00 CET, 14 December; verify actual delivery/revision/boot). Review actual necessity and current runtime/key evidence. Do not manually wake/reboot or reset attempts to manufacture evidence. Review #624 exact head and source integrity, green PR and main CI, then existing canonical automatic unsigned build, matrix, technical approval, immutable archive, independent general audit, closed successor review, recovery/local-pair pins and reviewed registry. Registration remains closed until exact approval/interlocks. Known successor publisher failure (generic ValueError, run 49140756487, review artifact 16687062407) recovered through already-created exact branch/PR #619, not regenerating or overwriting refs. See #613 for unresolved permanent diagnosis. Verify both Render component deployments, then perform only authorized engineering transactions, no ordinary UI acceptance. Reobserve all 33 gates for current identity; a new release must re-establish boot-bound evidence. Keep required compatibility and promotion checks independent. No closure until genuine 33/33 plus separate promotion admission.

The independently protected ordinary workstation key remains unresolved in last documented 1266 observation. Use [existing browser guide](CLIENTFLOW_LIVE_OPERATOR_BROWSER_OBSERVATION.md); normal non-impersonated superadmin login, private key only on dedicated non-root workstation, public key only at backend. Scoped OIDC receipts are not ordinary RD/LS/Control Room receipts. Do not add a duplicate producer or weaken authority. Four server MAC checkpoints, actual video frames and rendered Control Room refresh remain required for ordinary path.

**Retention:** maximum three ordinary server packages; permanent local active plus two previous is the policy target, not a deletion command. Observed directories, approved history, transient staging and protected dependencies differ. Independently validate authenticated inventory, compatibility, security, active/previous references and recovery obligations before pruning. Historical local inventory count of 20 is not 20 approved permanent packages. Keep archive provenance.

**Documentation closure:** see [documentation index](CLIENTFLOW_DOCUMENTATION_INDEX.md). I335 corrects current hierarchy and known contradictions; final deployed-version audit, real physical tests and script execution evidence remain outstanding.

### 69F-I353 — exact 1267 registration, recovery and local pair

PR 626 recovers the existing closed revision 17 proposal after successor
publisher 49382040719 failed at revalidate_before_pr. Exact source
8e655c4155a4a6275fed87ae6debc30533751af9; approved archive 49379112800, audit 49380467983.
Retain 1255/1266/1267. Isolated local pair audit 49382783231, job
151985637857, artifact 16804788813, ZIP SHA256
40b63d417bfffeb10daffe4af6f6950f03f25747553f144c5665dbc11f8caacd
independently downloaded and checked against metadata and job report.
Register 1266 -> 1267 recovery and 1267 -> 1265 -> 1267 local cycle,
with 1266 the exact Server predecessor. Both original Git guard/unit
components match pinned SHA256 values. Require actual extracted archive
component verification (APPROVED_RECOVERY_COMPONENTS=PASS_NOT_AUTHORIZED:2),
all applicable green PR CI and green main CI before one coordinated deployment.
The static review grants no physical PASS, rotation, deletion or promotion
and does not bypass existing authenticated arm, retention or live gates.


### 69F-I442 — exact 1268 recovery and local pair registration

Closed revision 18 was merged by #633 to
9d745786ad18ba0426fa83b006f182be82fca3b6 (main CI 50609271588 PASS).
1268 source 278d7db9bf3aa06501c741f338f83f25df3a02fd, approved archive
50607809044 and independent general audit 50608064697. Retain
1255/1267/1268; do not promote or make 1268 ordinarily installable.
Local pair audit 50608670951, job 156159804405, artifact 17358967682,
ZIP SHA256 73c517b01891e8fdbc91b47ddf75e58b89e3f859eb0f7919e43b319f62c1a93c
independently downloaded and checked against artifact metadata and job report.
The audit checkout 8ba76da063700ca2f4860eaf18d5dcdbef121b2e has the same
Git tree (1034531fc5b3717dff7fd5cb1580c2b896464337) as #633 merged main.
Register exactly 1267 -> 1268 recovery and 1268 -> 1266 -> 1268 local
return cycle, with 1267 the Server predecessor. Both original Git
guard/unit component bytes match the existing SHA256 pins. Require the
real archive CI to independently verify extracted components for both
1267 and 1268 and emit APPROVED_RECOVERY_COMPONENTS=PASS_NOT_AUTHORIZED:2.
No client source, registry, artifact, catalog, security policy, PASS criteria,
attempt counter or runtime authority is changed by this registration PR.
Full applicable PR CI and green main push CI are required before separately
authorized coordinated deployment. Confirm fresh protected live inventory,
capacity, lock/journal consistency and the closed startup rotation receipt;
then use the existing machine arm and qualification path. This is not a
physical PASS, installation, rollback, rotation or ordinary promotion.

### Exact 1269 recovery and local pair registration

Closed revision 19 was merged by #637 to
efef44e3dd7694c05e2b112e952e0af04074d78f (main CI 50634865773 PASS).
1269 source fb146e6ba85b897acca42b34280935cbe6e25656, approved archive
50631819402 and independent general audit 50632641422. Retain
1255/1268/1269; do not promote or make 1269 ordinarily installable.
Both Render deployments are live at the merged commit; startup logged
DISPLAY_FLEET_SUCCESSOR=COMPLETE with the exact revision-19 fingerprint.
Local pair audit 50634362551, job 156240160324, artifact 17369671014,
ZIP SHA256 51b4d065b204e5ebf89694d0d971dd7ad097c81a242479ed652faa33d40e2b23
independently downloaded and checked against artifact metadata and job report.
The audit checkout 26e4a543cfd4ff1cf6834da7accb2e1fc385345a and merged main
have the same five changed paths and blob identities versus the common base.
Register exactly 1268 -> 1269 recovery and 1269 -> 1267 -> 1269 local
return cycle, with 1268 the Server predecessor. Both original Git
guard/unit component bytes match the existing SHA256 pins. Require the
real archive CI to independently verify extracted components for both
1268 and 1269 and emit APPROVED_RECOVERY_COMPONENTS=PASS_NOT_AUTHORIZED:2.
No client source, registry, artifact, catalog, security policy, PASS criteria,
attempt counter or runtime authority is changed by this registration PR.
Full applicable PR CI and green main push CI are required before separately
authorized coordinated deployment. Confirm fresh protected live inventory,
capacity, lock/journal consistency and the closed startup rotation receipt;
then use the existing machine arm and qualification path. This is not a
physical PASS, installation, rollback, rotation or ordinary promotion.

### I533: Exact 1270 recovery and local pair registration

Closed revision 20 was merged by #642 to
8e04d2575f64eeb9af17b7a0245d3a53013fdb58 (main CI 50857956542 PASS).
1270 source 3f20487c2c957b453435f290115d79a5cc80ff54, approved archive
50852527066 and independent general audit 50854586289. Retain
1255/1269/1270; no ordinary install, promotion or policy opening.
Both Render deployments were verified live at that merge commit; startup
logged DISPLAY_FLEET_SUCCESSOR=COMPLETE for the revision-20 fingerprint
648b5faa7353be616f45b019fb03709da264c5e6c07e10b5c0f9e6aba57b2cd5.
The attended read-only I532-B audit verified all three retained TARs,
both 1269/1270 recovery component byte sets, closed database revision 20,
online durable 1269 installation (client 3), no database blockers and the
exact 1269/1270 policy; the exercise was not yet registered. Both original
Git guard/unit blobs were independently confirmed identical.

Local pair audit 50857011889, job 156968519506, artifact 17460679822,
ZIP SHA256 3950eabd1b7ec119778bae2639037d8f641342b58506bffdbe13a3b0b8c5b866
was independently downloaded and checked against artifact metadata and
the job report. The audit checkout 27ff3837d3716ce9885baec37225d448762125f3
and merged main have the identical Git tree
569d71c12524d1a63d9be2bd616d640167403a8f.
Register exactly 1269 -> 1270 recovery and 1270 -> 1268 -> 1270 local
return cycle, with 1269 the Server predecessor. Archive CI must
independently reverify the actual extracted recovery components for both
1269 and 1270 (APPROVED_RECOVERY_COMPONENTS=PASS_NOT_AUTHORIZED:2).
No client source, registry, artifact, catalog, security policy, PASS
criteria, attempt counter or ordinary runtime authority changes.
Full applicable PR CI and green main CI are required before separately
authorized coordinated deployment. Confirm fresh protected live inventory,
capacity, lock/journal consistency and the closed rotation receipt;
then use the existing machine arm and qualification path. This isolated
archive evidence and registration are not a physical PASS or authorization
to promote, deploy, roll back or rotate.

### I569 — 33/33 live qualification baseline and accelerated qualification design

On 2026-12-22, the independent Render runtime observer recorded **33 of 33
gates PASS, zero FAIL, zero NOT_OBSERVED and no blockers** for the single
reviewed physical exercise, Viborg1 (client 3), installed
`clientflow-1.4.20-seq-1270` under runtime
`0019945a9107533b784cb674980d2f81faa3ce98`. Main CI
[50879282501](https://github.com/kulvib/display-planiq/actions/runs/50879282501)
succeeded on that exact commit; frontend and backend were both live on it.
The keyless live workflow
[50993000510](https://github.com/kulvib/display-planiq/actions/runs/50993000510)
completed the independently scoped Releases observation. I567 recovered the
existing isolated VM over strict known-host SSH. The normal authenticated
browser observation submitted its receipt successfully at 06:53:05 UTC
(07:53:05 CET); HTTP 200 alone was not counted as qualification. The full
read-only server observer recorded 33/33 at 06:56:04 UTC (07:56:04 CET) and
07:02:37 UTC (08:02:37 CET). Fifteen consecutive observations through
08:27:52 UTC (09:27:52 CET) retained all 33 passes, including the actual
cross-day calendar sleep/wake/reboot gate. The observer log retained
`promotion_authorized=false`. These are historical observations for the
exact installation and runtime, not an authorization or evidence for its
successor. No private actor/session/key/credential material is recorded.

The agreed target is an ordinary 32-gate live qualification plus an
independently reported natural 1-gate calendar cycle; the full 33-gate
report remains available. A normal release must not wait for an unrelated
calendar cycle once a separately reviewed release admission contract can
establish calendar impact. Calendar, sleep, wake, reboot and relevant
dependencies require fresh real calendar evidence when affected; unknown
impact fails closed. A prior proof is historical, not a PASS for another
installation. Never simulate a calendar transition or move the system
clock to pass. The existing verifier explicitly requires a local day
boundary. Canonical full completion and release/promotion/deployment
authority are unchanged by this initial implementation.

The initial implementation adds independent ordinary/calendar diagnostic
counts, full-count preservation, elapsed observer duration, and coalesced
post-commit refresh requests for the trusted ordinary browser, verified
scoped machine Releases receipt and native RD functional journal. The
existing serial maintenance loop consumes requests on its next successful
pass, without increasing the baseline poll frequency, overlapping release
observers, starting release orders, or treating notification as evidence.
The normal periodic observer remains the restart/missed-notification
fallback. Timing depends on actual maintenance and observer duration; it is
not a 60-second end-to-end guarantee. Existing authorization, cooldown,
lease, cleanup, receipt and freshness predicates are unchanged.

Before marking this package complete: implement the exact reviewed
calendar-impact admission contract (including transitive dependencies and
unknown impact); add boot-aware least-privilege unattended browser
execution with actual ordinary-equivalent UI/media/Control Room evidence;
automate local test-environment recovery without weakening the signer or
authentication boundary; replace fixed idle waits with bounded readiness
coordination where independently verified; quantify per-lane/critical-path
timing, preserve CI proof coverage and tune CI from measured job durations.
Do not declare unattended operation or a successor ready based on these
initial diagnostics. Target ordinary 32/32 in 10–15 minutes once
installation/recovery prerequisites exist; measure end-to-end at physical
client after the final reviewed package deploy. The next intended general
candidate is 1.4.21-seq-1271, not yet built, registered, promoted or deployed.
Keep the registry closed and three-release retention unchanged.

#### I569-B — source-bound ordinary/calendar review

The green draft CI following the scheduler regression fix is
[51013960341](https://github.com/kulvib/display-planiq/actions/runs/51013960341).
The canonical keyless live workflow now additionally preserves a separate
non-authorizing calendar-impact review of its validated same-job Render
snapshot. This is not a second source of PASS and does not replace the
original evidence artifact. Compare complete immutable Git trees for both
the actual registered bundle source (baseline 1270:
`3f20487c2c957b453435f290115d79a5cc80ff54`) and deployed main
(baseline `0019945a9107533b784cb674980d2f81faa3ce98`), using the observed
33/33 baseline documented above. Only explicitly independent source-only
docs/tests/tools, checksum metadata and a verified paired increasing
release-version/sequence-only change are excluded from impact. All unknown,
shared runtime, lifecycle, package, dependency, infrastructure and
workflow changes require fresh calendar proof. Renames are tree deletions
and additions; unsafe modes/symlinks and missing/mismatched objects never
justify deferral. No generic token or new workflow authority is granted.
The decision validates the full current report and preserves an actual
calendar FAIL as a blocker. If all 32 ordinary gates pass and calendar
remains NOT_OBSERVED, a fully verified unchanged impact permits ordinary
review completion while still reporting full 33-gate completion false.
A known-good historical cycle is never copied into the current report.
When ordinary evidence is incomplete or a current real calendar PASS is
already present, no Git fetch is needed. The workflow retains its existing
scope, time bounds, original evidence artifact and periodic trigger.

This is a deliberately conservative initial impact policy. In particular
the I569 automation package changes shared backend and workflow code and
is expected to require its own real next calendar cycle; future
independent changes can qualify without waiting. The impact report does
not arm a release, approve promotion or alter the registry. A future real
calendar success that changes protected surfaces needs a separately
reviewed baseline update, not automatic trust in an arbitrary historical
report. The unattended actual-browser producer and physical time budget
are still open.

#### I569-C — repeatable engineering VM recovery and preflight

The physical I567 recovery and I568 ordinary signed browser observation
used the existing dedicated KVM/QEMU guest on test installation Viborg1
(client 3). The transient VM unit disappears on host reboot. Do not
rebuild the guest, regenerate its signer, or install a second VM merely
because the unit is not present.

`scripts/clientflow_qualification_vm.py` consolidates the recurring host
recovery and guest preflight into one explicitly invoked engineering
entry point. It is not a general ClientFlow client component or a
privileged public endpoint. Run only a separately reviewed, verified copy
as root on the authorized qualification host. Example for the observed
1270/0019945 baseline (not a command to install or promote a successor):

```bash
sudo -n /usr/bin/python3 -I -B scripts/clientflow_qualification_vm.py \
  --release clientflow-1.4.20-seq-1270 \
  --runtime-commit 0019945a9107533b784cb674980d2f81faa3ce98 \
  --guest-source /opt/planiq-qualification-i501-source \
  --source-digest 2be9c23b37f372f29ac2de564d965147dede4b44168f2c9dfdc76acf1ad32d92
```

For a new deployment independently obtain the exact current deployed
frontend/backend commit and the SHA-256 of the sorted ten-file runner
manifest from the reviewed source. Do not reuse the example identities
without checking them. The program does not download, update or trust
unreviewed guest code. The required existing Node version is v24.21.0
and the existing Chromium snap and private qualifier temp directory
must be available.

The exclusive root lock prevents concurrent tool invocations. Verify
the active release before and after preparation; reuse only a running
qualification unit on the expected unprivileged user. Start the fixed
VM configuration only when its transient unit is missing, its account
has no process, and the loopback SSH and Unix socket have no listener.
Remove only an owned stale mode-0700 socket. Keep VNC local and SSH
host-key pinned with batch authentication and forwarding disabled.
The guest checks the exact ten root-owned non-writable regular source
files, checksum, syntax, Node, Chromium, signer metadata (never key
contents), private temp directory, X11 readiness, and real deployed
frontend identity as the unprivileged qualifier. No ordinary
credentials, cookies, browser profile or database data are inspected.
Output is a bounded JSON readiness result or a fixed failure reason;
no failure produces qualification evidence. A failed preflight leaves
the existing VM alone for diagnosis rather than rebuilding or repeatedly
restarting it.

This replaces the recovery/preflight heredoc logic with source-tested
tooling; it does not yet provision this tool on Viborg1, enable boot
activation, launch the trusted browser, inject ordinary login, or
submit receipts. Ordinary browser login and independent admission
still apply. An authorized physical verification is needed before
enabling unattended boot orchestration. Future automatic execution must
retain the exact source pin and the real ordinary-equivalent UI
evidence boundary; a machine read token must not become an ordinary
user session. Local tests exercise recovery/reuse, ownership, path and
digest rejection, pinned SSH, lock contention, failure and release
recheck without a physical VM. The root/guest tool is independent of
the client runtime and has no registry, retention or gate authority.

#### I569-D — opt-in boot recovery, exact pin generation and source rehydration

I569-C passed exact PR CI 51019459068 and PostgreSQL smoke 51019459062.
The engineering tool now has a read-only pin derivation mode. On a
reviewed Git checkout use the exact deployed main commit (not a branch,
moving tag or worktree content):

```bash
python3 -I -B scripts/clientflow_qualification_vm.py \
  --pin-from-git . --runtime-commit "$RENDER_GIT_COMMIT"
```

This checks the immutable commit, regular blob inventory, byte bounds
and each of the ten source hashes against the same commit's
SHA256SUMS.txt. The canonical keyless evidence workflow now preserves
the resulting non-authorizing source pins as a separate same-job
artifact, only after it has seen a validated snapshot for its exact main
commit. The artifact includes the commit-specific guest source path
and aggregate digest; it does not contain any machine ID, credential,
signer, physical evidence or release permission. Verify the associated
actual deployed commit and release identity before approving any job.

After a separately authorized physical test, install the reviewed
root-owned tool at
`/opt/clientflow-qualification-tools/clientflow_qualification_vm.py`
and the two engineering-only unit files in
`scripts/qualification-vm-systemd/` into the host systemd unit directory.
These files are not included in the general client unit set. Keep the
tool and parent directory root-owned and non-writable by other users.
Create the private root-owned mode-0600
`/var/lib/clientflow-qualification-vm/admin/qualification-preflight.json`
on Viborg1 only. Its exact schema is:

```json
{
  "schema_version": 1,
  "client_id": 3,
  "machine_id": "REPLACE_WITH_THIS_HOSTS_LOCAL_MACHINE_ID",
  "release_id": "clientflow-1.4.20-seq-1270",
  "runtime_commit": "0019945a9107533b784cb674980d2f81faa3ce98",
  "guest_source": "/opt/planiq-qualification-i501-source",
  "source_digest": "2be9c23b37f372f29ac2de564d965147dede4b44168f2c9dfdc76acf1ad32d92",
  "recover_pinned_source": false
}
```

The example identities refer to the observed historical 1270 baseline,
not automatically to a current deployment. Obtain the actual host's
machine-id locally; never send it to GitHub or chat. For the new
commit-specific directory use the derived matching pins and explicitly
set recover_pinned_source true if source recovery is authorized. The
tool will refuse wrong host, wrong client, invalid/missing/extra fields,
unsafe config metadata, release mismatch, existing invalid source, or
an existing wrong/failed VM unit. It will not read user credentials.

The boot timer is disabled unless expressly enabled on that host; it
fires once 45 seconds after each boot and starts a network-ordered
oneshot, not an ordinary boot-critical service or recurring retry
loop. It uses the previously reviewed VM ownership and loopback host
key checks. The guest source recovery mode only fills a missing
directory: fetch the fixed ten paths from the exact approved GitHub
commit over TLS without redirects or proxies, bound each download,
verify the full independently supplied digest in a private stage,
then atomically rename with no replacement. An existing invalid
directory is never deleted or overwritten. A guest-side hard timeout,
host-side timeout, bounded X11 readiness wait and systemd service
deadline contain failure; a readiness result now includes measured
SSH-ready and total preflight milliseconds. No credentials or signer
contents are copied and downloaded source is checked before execution
as the existing unprivileged qualifier.

Physical installation and activation are expressly separate. First
start only the preflight service manually and validate its JSON result
and unchanged active release; then, if authorized, enable the timer at
the next boot. Disable that timer to stop automatic preparation.
Changing release/runtime requires a freshly reviewed host-bound job;
the CI pin artifact alone cannot update the host or enable this unit.
No timer, service or host job is installed by this PR. No ordinary
browser launch, login, signed receipt, release mutation or physical
PASS is granted by preflight. The ordinary-equivalent unattended
browser trust and exact live functional evidence remain unresolved.

### I569-E — stronger unattended machine browser evidence

The existing coordinated native RD and local HLS Chromium exercise now
records a version-2 supporting receipt. A conservative lower bound is
measured from confirmed hidden visibility to the beginning of reactivation;
the upper bound spans the start of hiding through confirmed visible
visibility. Round the lower bound down and the upper bound up in
milliseconds, require 27,000 <= minimum <= maximum < 30,000, and correlate
the bracket with the independent server viewer timeline (existing three
second transport tolerance). A slow visibility acknowledgement cannot turn
a too-short or too-long real hidden interval into a green observation.
The same native RD document, initial HLS document, generation on short
resume, and HLS document on long resume/restart remain required. The
existing real hidden timeout, 180-second absolute expiry and restart remain
unchanged. Legacy receipts remain independently readable as supporting
evidence and cannot assert the new bounded observation. A legacy server
may decline the new optional coordinated receipt; the separately committed
functional RD receipt still has its existing contract. Deploy the reviewed
server support before qualifying a successor with the v2 worker.

The private local Control Room now renders the ordinary System operational
rows and the read-only portions of ordinary ClientFlow, Ubuntu and firmware
update cards using their actual shared presentation primitives. The local
separate CDP observer checks the unique rendered values for connection,
uptime, last seen, installed versions and exact two update counts on each
of its two independently measured reads, including legitimate zero.
The existing real-Chromium CI proof now changes the synthetic inventory
from 0/0 to 3/1 across refresh; it does not produce physical evidence.
No new projection fields, generic API, order controls, ordinary session
or permissions are introduced. Ordinary update controller actions, target
selection, existing layout and permissions remain unchanged.

Neither change substitutes for a genuine ordinary signed operator browser
receipt. The official gate observer deliberately still reports supporting
machine-only concurrency as NOT_OBSERVED (and rejects malformed evidence).
The next review must explicitly evaluate the remaining ordinary UI and
trust boundaries, including exact release administration, before any
unattended evidence can satisfy a gate. Fresh physical qualification is
required on the installed successor; no new PASS, promotion, deployment or
calendar exemption is asserted by this implementation.

### I569-F — shared-window unattended evidence review, no new PASS authority

I569-E.1 exact PR CI 51028787469 and PostgreSQL smoke 51028787615
completed successfully. The next increment versions the private local
Control Room receipt. Both independently supplied projections are checked
in the real disposable browser's isolated CDP world, with five exact
content-free domain outcomes (System, Network, Configuration, Diagnostics,
update inventory). The ordinary shared Network connection heading is now
checked too. Both reads must agree with the exact selected client and
the advancing measured pair; the same browser document is independently
checked before marking the first read and at the end. Only five booleans
per read, document continuity and existing projection digests cross the
worker wire. The server verifies both sets and the existing lease,
credential, archive digest, journal chronology and publication history.
Legacy receipts and workers remain accepted as *supporting-only*, not
version-2 evidence. The old boolean DOM observer remains available on
the new archive for installed v1 workers. A v2 worker requires the
reviewed matching server archive; deploy server support before installing
the successor runtime. No generic API, human session or authority added.

The completed private result now requests the existing coalesced observer
refresh **after** the transaction commits; no refresh on refusal or failed
commit. This removes a possible wait until periodic reconciliation without
shortening the 20-second automatic read separation, actual measured Status
checkpoint or media/RD timeouts.

The independent runtime observer, keyless aggregate and logs expose
`unattended_browser_candidate` with bounded per-client counts:
review_ready, ordinary_path_observed, prerequisites_pending,
machine_release_pending, coordinated_receipt_pending,
control_room_receipt_pending, shared_window_pending, failed.
Review-ready requires all seven live checks and the four independent
native functional RD / expected-content Livestream gates PASS; the
existing machine Releases proof PASS (not the human historical order
path); version-2 real bounded coordinated tab-switch proof; independently
verified private five-domain rendered pairs and digest/continuity; and
both local reads inside the exact coordinated RD/HLS child's server media
window. The two remaining ordinary gates must still be NOT_OBSERVED;
a mixed or legacy result cannot qualify as an unattended candidate. The
validated counts never alter blockers, gate totals, or any authority.

For the next physical reviewed successor, first collect this diagnostic
without performing a new ordinary VM login, leaving the known-good
ordinary signed-browser method available as fallback. If review_ready
is not observed, use the specific pending reason to diagnose the actual
lane; do not reset attempts or manufacture a result. If it is observed,
review the full machine evidence against the documented ordinary
functional criteria and authorize any separate admission-contract change
explicitly. This package cannot prove normal interactive login or make
human-order permissions pass from a machine read. No new physical
qualification, deployment, promotion or calendar admission is claimed.

### I574 — 1270 full qualification and proposed immutable 1271 source

Before source preparation, exact current main and both active Render services
were verified at `fe8d36ed1937dbec15b7cb1c155f1993cd052fa2` (I569/#645),
with successful main CI 51033741253. The active physical client 3 (Viborg1)
was observed on immutable 1.4.20/1270; its registry archive source is
`3f20487c2c957b453435f290115d79a5cc80ff54`.

The I572 actual ordinary signed browser run used the exact deployed commits,
verified login, and obtained HTTP 200 on historical order discovery, the
server checkpoints and final signed receipt submission at 14:14:12 UTC on
2026-12-22. No historical order was manufactured. GitHub keyless live
evidence runs 51079555941 (manual, 14:15:48 UTC) and 51079655057 (scheduled,
14:17:12 UTC) independently reported all 33 required gates PASS, zero FAIL,
zero NOT_OBSERVED and one observed client. The latter reported a completed
calendar impact review at 14:18:38 UTC: calendar PASS, not deferred,
qualification review complete and promotion not authorized. Both runs
reported ordinary_path_observed=1 and review_ready=0 in the separate
unattended-browser diagnostic. This is genuine current 1270 qualification,
not proof that the new unattended producer has satisfied ordinary gates.

The reviewed registry remains disabled at revision 20, targets 1270 and
retains 1255/1269/1270. The proposed next source identity is 1.4.21/1271.
Only the canonical version/sequence, this runbook, README and corresponding
manifest entries advance in this draft; all merged I569 code remains intact.
No claim is made here that a release tag, asset or build can be reused; the
canonical automated build admission must independently verify the complete
remote inventory, prior build attempts, reviewed predecessor, compatibility,
source integrity and exact green main CI before an unsigned build can start.
No registry/catalog, security policy, platform input, attempt budget, gate
predicate, signer, installed runtime or deployment permission changes.

After an independently reviewed candidate is eventually installed through
its authorized canonical lifecycle, collect fresh version-2 unattended
browser diagnostic evidence before ordinary VM login, as specified by
I569-F. Review the real coordinated RD/HLS and Control Room shared-window
observations and exact Releases proof; no gate is passed merely because
the diagnostic is review_ready. Keep the ordinary fallback and all 33
acceptance requirements. Calendar impact is tracked separately but not
removed. Do not copy previous PASS values into the successor epoch.

This draft is source preparation only: no merge, build dispatch, signing,
archive publication, registration, installation, promotion, deployment or
attempt reset is authorized by the source proposal.

### I577: Exact 1271 recovery and local pair registration

Closed revision 21 was merged by #647 to
fe8b56890d76108c3793c91a5aeada7c880eb5dd (main CI 51109975223 PASS).
1271 source 3e3f11875cc783433386a4f9afa62384bfdd9580, canonical
build 51088970559, compatibility matrix 51091041363, approval
51094912149, approved archive 51101340204 and independent general audit
51104247485. Retain 1255/1270/1271; registry remains disabled.
Both Render deployments were observed live at that merge commit.
I575 read-only audit verified three retained TAR identities, closed
database revision 21, online durable 1270 installation (client 3),
no database blockers, exact source/target policy and no prior recovery
review for 1271. I576 verified all four guard/unit bytes directly in
the two retained approved TARs against the original Git component SHA256
values; both original Git blobs are identical in 1270 and 1271.
Registry raw file SHA256:
dee621ce1ab8b1029a34a8b889c938d1a122531fea1d1cb40a83ee54819057b7.
Reviewed registry fingerprint:
6f82bd0623d48f30c435bba55a9a8ad4bc6438b11bfefaf786c4a31d67136120.

Local pair audit 51108542636, job 157822380249, artifact 17567474317,
ZIP SHA256 0e562a3bd01f8db41973229d6daeaaea8cbcdd459f61ccf379c552bff2afa376
independently downloaded and checked against artifact metadata and the
job report. The five successor proposal files are byte-identical between
audit checkout 4d6923f2e1a37344856fa29739e0e3edf9ff8348 and merged main.
Register only the exact 1270 -> 1271 recovery and 1271 -> 1269 -> 1271
local return cycle, with 1270 the Server predecessor. Archive CI must
independently reverify actual extracted recovery components for both
1270 and 1271 (APPROVED_RECOVERY_COMPONENTS=PASS_NOT_AUTHORIZED:2).
No client source, registry, artifact, catalog, security policy, PASS
criteria, attempt counter or ordinary runtime authority changes.

Full applicable PR CI and green main CI are required before separately
authorized coordinated deployment. Confirm fresh protected live inventory,
capacity, lock/journal consistency and the closed rotation receipt;
then use the existing machine arm and qualification path. This isolated
archive evidence and registration are not a physical PASS or authority
to promote, deploy, roll back or rotate. Collect unattended version-2
browser evidence on the actual 1271 installation first. Preserve the
ordinary fallback and full 33-gate contract; historical 1270 evidence
does not qualify the successor. Unattended release-chain transitions
and admission evidence collection still need a separately reviewed
automation improvement; this registration does not change those flows.

### I597 — 1272 immutable successor source preparation

PR #651 builds on main `376fe9b557ee6026c28b8444ff7e98ecaf0d1429`
and the exact I596 source `afed39da7bfe6d924f9ed8a83a53673c2eb93f7d`.
CI 51168491201 and PostgreSQL smoke 51168491150 completed successfully.
The coordinated worker job 158031950739 explicitly reported
`COORDINATED_REAL_HTTPS_CHUNKED=PASS` and
`COORDINATED_REAL_PYTHON_WORKER=PASS`. It exercised the real candidate
HTTPS reader under certificate and hostname verification, plus actual
Chromium playback, short tab switch, hidden and absolute expiry, restart
and viewer retirement. Its HLS and RD are synthetic fixture stand-ins;
it is not a physical PASS or proof of the actual Render response framing.
See I595/I596 in CLIENTFLOW_I427_FUNCTIONAL_RDP_DIAGNOSIS.md.

I589 observed physical 1271 at 30/33 PASS, zero FAIL and three
NOT_OBSERVED (coordinated RD/livestream, Control Room and calendar).
I594 independently confirmed functional RDP but not the coordinated
browser receipt. No historical qualification is copied into 1272.

The reviewed registry remains disabled at revision 21, retains
1255/1270/1271 and has 1271 as its reviewed high-water. Its exact bytes
and predecessor chain are preserved. The unchanged generic candidate
admission contract was executed locally on the new version/sequence and
exact fetched review dependencies: 21 ordinary archive sources and
22 reviewed registrations, with closed catalog and platform/security
policy intact. The existing unpublished-inventory checker accepted
the observed GitHub inventory of 46 tag names, 46 releases and 46
release asset names (no 1272 collision). These are point-in-time
source-preparation observations, not build authority.

Advance only client/VERSION (1.4.22), client/release/release-input.json
(sequence 1272), documentation and corresponding source checksums on
this branch. Preserve existing I595/I596 runtime and test changes.
The full required PR CI must pass again on the resulting commit before
separate merge approval. On green exact main CI the canonical automatic
build admission must independently repeat source, complete remote
inventory and prior build attempt checks. Only proceed via the canonical
unsigned build, compatibility matrix, approval/immutable archive,
independent general archive audit, reconciliation, closed successor
review and exact recovery/local-pair registration. If any workflow
handoff is absent, inspect the actual run and its admission conditions;
do not infer success, overwrite artifacts or bypass a missing stage.

After authorized deployment and installation through the established
recovery lifecycle, independently observe fresh unattended browser,
coordinated RD/HLS and shared Control Room proof on Viborg1 (client 3).
Use the new content-free phase logs to identify any remaining blocker;
retain ordinary signed-browser fallback as a distinct proof path.
The ordinary target is 32/32 with calendar tracked separately (all 33
existing qualification checks and their acceptance predicates remain).
Do not reset attempts, weaken timing/authentication, or treat synthetic
CI or the green workflow conclusion alone as a physical PASS.

This source proposal grants no merge, build dispatch, signing, archive,
registration, promotion, installation, deployment or release authority.

### I600 — exact 1272 recovery and local return review

The immutable 1272 source is 5ce25f886083bd55d34b5b2e7b3aaf2ec1fb223e;
canonical build 51298540949, compatibility matrix 51300084286, approval
51302344806, approved archive 51305778140 and independent general audit
51306187701. Closed registry revision 22 was merged by #652 to
ca4dbdfe4b0c93e9e22eff1fdeb6b750c467a12b (main CI 51311724346 PASS).
Both Render services were observed live at that commit. Retain exactly
1255/1271/1272; ordinary release authority remains closed. Registry raw SHA256:
34038bcbf6ccf30bb89397b45051e65384d7de617bc2920a662eb7ef85ecf59a.
Registry fingerprint:
90be5b39de18fae8c858e1f7659023bfcb858aad255a7f59787d80903ce67975.

I599 operator read-only audit verified all three retained archive identities,
then stopped at an unlabeled assertion. I599-B verified the two exact retained
1271/1272 bundle hashes and all four recovery component bytes under a shared
store lock, using the validated versioned payload root plus client-runtime.
Original Git guard/unit bytes at both immutable sources match the same SHA256
values. I599-B also observed database revision 22, no database blockers,
durable online client 3 on 1271, exact closed 1271 to 1272 policy, and no
registered recovery exercise for 1272. The earlier failed assertion is not
proof of archive corruption. All these are point-in-time observations.

Local pair audit 51309771902, job 158505660421, artifact 17651518433:
ZIP SHA256 4853622e8d0cc194c2dc7b310b36e6adc091fdaae6912b898ac324e2424b4bdb.
The independently downloaded artifact report matches the successful job log
exactly. The audit checkout 489126c5ce5aa37c220f55dda46cfb2bb0d74218 and merged
main ca4dbdfe4b0c93e9e22eff1fdeb6b750c467a12b have identical tree SHA
6323cce3bcf64aaf3b22fc8ef2779e23b44e0df6. The isolated local pair covers
1272 to 1270 to 1272 with 1271 as the exact Server predecessor; it is not
physical rollback, installation or deployment evidence.

Append only the exact recovery and local pair review for 1272. Full applicable
PR CI must independently reverify both recovery component sets in their
approved archives. Preserve the existing authenticated machine arm, source
and target identity, fresh physical qualification, ordinary closed policy,
attempt limits, existing retention and all historical review pins. Require
green main CI and separately authorized coordinated deployment. No new
build, registry change, promotion or ordinary release authorization follows
from registration. Physical qualification must be observed on 1272; the
ordinary 32-gate result is tracked separately from the calendar gate within
the full 33-gate contract. GitHub technical release-chain transition and
admission automation remain follow-up work; no manual proof is silently
replaced by these archive reviews.

### 1273 recovery and local return review after #659

The 1.4.23 / 1273 source is d88c0ae268b7639a115a840b1d2f5734c349b564.
Build 51423913734, matrix 51429611562, approval 51433024595, archive
51434529692 and independent audit 51436578290 precede closed revision 23.
Main 9d6c88bec1575d04ba0fc5992a544ab35c3e0727 passed CI 51550997676.
Both Render services were live on that commit on 2026-12-24.

At 09:18:53 UTC a read-only database snapshot showed revision 23, no
reported release blockers and one online client (3) with durable 1272.
The closed 1272 to 1273 policy had no registered exercise. At 09:19:56
UTC the shared-lock inventory verified the retained 1255, 1272 and 1273
archives. An initial count of all directory entries included a fourth
entry. The production store verifier confirmed exactly three release TARs.
Both 1272 and 1273 bundle digests matched the registry. In each version,
the health guard and stable rollback promote unit matched the corresponding
original Git bytes beneath the versioned payload root and client-runtime.

Local pair audit 51550025678, job 159319530445, artifact 17752914195,
ZIP SHA256 5c9c3fb09748c8adf57dd7371fed42de45df4cb49e5caf7eed1af2ee2ef07991.
The downloaded JSON matches the successful job report. The audit checkout
07aa1a24664bf16ece0b22e32939705fa0c81c63 and merged main share Git tree
acb129fde1823ef1609cc2990f9fef593a243dea. The isolated path is 1273 to
1271 to 1273 with 1272 as the exact Server predecessor.

Require fresh archive verification of both component sets, green PR and
main CI, and separately authorized coordinated deployment. Keep ordinary
rollout closed. The existing machine process can select the exact reviewed
exercise after deployment subject to all live checks, including the
authenticated arm before activation. Preserve the attempt limits.
Require fresh physical evidence on 1273 for all 32 ordinary checks and
the calendar cycle. Recheck coordinated media denials and Control Room
receipts on the installed client. No archive result counts as physical
rollback, successful installation or live browser qualification.

### I682 — Recovering a closed successor proposal

Keep automatic event delivery and the reserve checks at minutes 17 and 47
of each hour. Retain the five-minute grace period and manual reconciliation.
After an interruption, repeat the normal review with fresh evidence.
The publisher can resume the same proposal only for the exact parent and
regenerated tree. It rechecks the proposal ref and accepts at most one
matching open PR for this repository and current main. A changed parent,
tree, branch or ambiguous/closed PR stops publication. Inspect the reported
stage before retrying. Never reset a proposal ref to make a review pass.
