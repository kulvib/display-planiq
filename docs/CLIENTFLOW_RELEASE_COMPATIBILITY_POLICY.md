# ClientFlow mandatory release compatibility and operations policy

See [I670 · Distribution qualification](CLIENTFLOW_I670_DISTRIBUTION.md) for the post-promotion review, disposable lab and remaining release gates. The [preparation audit](CLIENTFLOW_I670_DISTRIBUTION.md#i671--preparation-evidence-at-the-reboot-boundary) identifies missing original runtime receipts on 1250–1252 and 1254 when targeting 1273. All 22 supported sources remain required.

See [I669 · Isolated compatibility and closed promotion](CLIENTFLOW_I669_CLOSED_PROMOTION.md) for the 1273 evidence, new archive protocol, separate operator decisions and restart procedure.

See [I668 · Formal release review](CLIENTFLOW_I668_FORMAL_REVIEW.md) for the 1273 technical decision, approved archive replay and remaining distribution requirements.

[I667 · Machine acceptance and closed promotion review](CLIENTFLOW_I667_MACHINE_ACCEPTANCE.md) — The reviewed 1273 matrix covers 22 preparation paths. Ordinary direct upgrades remain uncertified.

Operator-approved development requirement — 2026-12-01.

This policy applies to all future ordinary ClientFlow releases and to changes in the backend, frontend, updater, package format, runtime inputs, platform contracts and database that can affect deployed clients. It supersedes historical *target design* descriptions where they conflict. It does not rewrite approved release metadata, attest unperformed tests, authorize a deployment, remove an existing executable safety gate or certify an untested transition.

## 1. Backward compatibility is mandatory

**Every new ordinary release MUST support direct in-place update from every supported installed source release.** For example, a supported 1.4.0 client must be able to update straight to a compatible 1.4.5 without installing 1.4.1, 1.4.2, 1.4.3 or 1.4.4 first. This example is the required architecture, not certification of the existing 1255 package.

- Maintain an explicit support and compatibility matrix bound to exact source and target release IDs, approved artifact digests, updater/runtime/host contracts and security-policy revision. Identify supported sources independently of package retention. Include offline clients, the oldest supported installed release, mixed fleets and sources whose TAR is archived rather than on Render.
- New release design must preserve old updater understanding of the new package, manifest, transport, approval and activation protocol. Preserve existing identity/credentials, configuration, customer data, local state and management access; use additive or versioned API/schema changes and safe resumable migrations that remain compatible with supported old clients and verified rollback paths.
- Each direct transition requires executable evidence using the actual approved source implementation and exact candidate identity. Neither a version interval, a chain of individually tested hops, a local release directory, a synthetic fixture nor an archive listing alone proves direct compatibility.
- If a supported source cannot directly update, the release is not ready for ordinary approval. Fix the incompatibility and prove it. Do not silently narrow support, invent a certified edge, force sequential customer updates or rewrite immutable approved metadata. An exceptional security revocation or unavoidable end-of-support/bootstrap change requires explicit documented operator review, a safe migration/repair path and truthful blocked-client visibility; it is not a routine workaround. Never bypass revocation, anti-downgrade or authentication.
- Existing approved releases retain their original compatibility metadata. The 1.4.5/1255 approval currently certifies only 1.4.4 as source. Do not broaden that record without a separately verified and authorized compatibility process. No new release build is authorized by this policy.

## 2. Required release evidence

Before ordinary release approval, the permanent release pipeline MUST enforce a matrix covering each supported source-to-target pair, using exact source updater/runtime evidence and the exact candidate bytes. A missing, stale or failed required result blocks release readiness. Bind the report to source commit, candidate identity/digest, test environment, approved source identities and relevant policy revision. Keep immutable reproducibility and approval evidence; no synthetic acceptance or claimed physical test that was not performed.

Required coverage:

1. Direct update, including oldest supported source and skipped intermediate versions; no reliance on a source TAR in the active Render store.
2. Old updater compatibility: token/DPoP, download, manifest, package format, runtime preparation, platform, transaction and durable activation.
3. Upgrade of persisted local state and backend/API/schema compatibility for mixed-version clients; preserve tenant/client identity, enrollment, configuration and data.
4. Actual health checks for kiosk, status, System, Remote Desktop, Livestream, Terminal/files and concurrent RD/Livestream, including reboot where required.
5. Controlled failure, interruption, resume, automatic recovery to the exact verified predecessor, authenticated outcome and independent preservation of anti-downgrade high-water.
6. Explicitly authorized rollback to each offered compatible retained/local release, including integrity, security floor, signatures/authorization where required, state/schema compatibility and failed-rollback recovery.
7. Offline, reconnect, stale/duplicate events, revoked or unknown source, corrupt/missing bytes, concurrent installation/retention/maintenance, limited disk, and no deletion of protected dependencies.
8. Mixed fleet of at least 100 clients in automated capacity tests, tenant isolation, bounded concurrency and per-client status. Distinguish CI capacity from measured real deployment capacity.

Physical and end-to-end testing remain engineering verification tools, not a separate mandatory physical-release-acceptance task for the superadministrator during ordinary use. Never substitute a machine check for human evidence or remove existing transitional verification until equivalent safety has been implemented and verified. Automated matrix enforcement is a required implementation deliverable; this documentation does not claim that it already exists.

## 3. Central versus local retention

- Render ordinary release store: **maximum three approved packages**. Automatically reconcile to the latest three safe approved packages; keep selection, registry history, exact approved archive evidence and runtime identity independent of storage.
- Temporary verified transfer/staging and crash-recovery holds are not selectable ordinary releases. Bound them by capacity and journal safety, reconcile and retire them automatically when verified safe. Never create a permanent fourth ordinary package. Do not delete active, pending-operation or recovery dependencies to meet the cap. Block rotation with a clear reason if reconciliation is unsafe.
- Keep the currently active local release and verified previous releases needed for recovery/authorized rollback, plus runtime/transaction dependencies. For operator-selected rollback, Server is authoritative when the exact approved release exists both on Server and locally; verify and obtain it from Server. A verified compatible release present only locally remains selectable and is marked Local. If an expected Server copy cannot be verified, block the operation; do not silently substitute the local copy. Automatic transaction recovery is distinct and may reuse the verified local predecessor under its own authority. Prune only after authenticated inventory, dependency and recovery checks; do not infer a local rollback target from its directory name. Local retention is independent of the central three-package limit.
- An older supported installed source must remain eligible for a certified direct update even after its source TAR leaves Render. Preserve immutable approval and installed identity evidence. An unknown/offline client is not absent. Never remove historical evidence just to save space.

## 4. Permanent operator experience

Only an authorized superadministrator can initiate release operations, subject to step-up, exact scope and backend safety checks. Central ClientFlow Releases and individual Control Room Updates must use the same backend service. Select one or all organizations, one/several/all eligible clients, Update or Rollback, and a compatible approved version; show the exact affected scope and blocked-client reasons before confirmation. Queue offline clients only with bounded validity and fresh revalidation before execution. Use bounded concurrency, durable idempotency, audit, tenant isolation and automatic recovery.

The normal workflow must require no pilot, separate physical release acceptance, manual promotion/staging, Render environment changes, or terminal commands. Superadministrator selection is the explicit human authorization; backend automates the verified technical gates, release distribution, signed rollback authority, progress, reconciliation and safe retention. Never expose signing keys, bypass security checks, or claim that all retained versions are automatically compatible.

Both operations MUST show truthful automatic status per client and aggregate status across the selected organization/fleet: waiting/offline, downloading or preparing, verifying, installing or restoring, checking health, succeeded, recovery in progress/restored, blocked and failed. Only mark success after authenticated completion and verified installed identity/health. Distinguish recovery of the previous release from success of the requested target. Show last observed time and stale/disconnected status; do not invent percentages or silently treat an unavailable status as success. Percentages are permitted only when backed by actual measured data. Pair color with text/icons; use consistent semantics across Control Room and Administration.

## 5. Mandatory documentation and compatibility review

The [current release runbook](CLIENTFLOW_RELEASE_RUNBOOK.md) is the ordered engineering procedure and workflow inventory. Technical uploads, tests, approvals and deployments may be performed in GitHub or Render when necessary; prefer safe automation. None of these engineering approvals is a routine superadministrator frontend acceptance step. The runbook does not relax the ordinary release evidence requirements above.

For every new release or affecting backend/frontend change, update the affected normative documents in the same pull request. Document exact supported source identities, platform, API/wire and persistent-state contracts, changes to installation/update/rollback, explicit compatibility exceptions, operational status, and the actual evidence for each claimed compatibility edge. State whether each assertion is a requirement, CI contract result, exact-artifact executable result or physical observation. The support list is not inferred from the three retained Server packages. Keep historical phase documentation and approval digests immutable; archive or label outdated guidance rather than rewriting the outcome of an earlier test. Review active README, compatibility policy, release procedure, installed installation and rollback guides and other affected documentation; correct conflicting live instructions before release. Missing required documentation or compatibility evidence blocks ordinary release readiness. Documentation or green source CI alone cannot satisfy the exact-artifact matrix. This is a mandatory engineering requirement, not evidence that the full automated matrix gate has already been implemented.

## 6. Implementation boundary

The above is binding for future development. Current transitional source-pinned release controls remain in effect. As of this policy, 1254 promotion preparation has passed main CI, and 1255 retains its original narrow approval. No live database change, rotation, new release, deployment authority or compatibility expansion is performed by this document. The general automatic approval/selection/rotation and multi-source executable certification gates are still required before declaring the permanent workflow complete.


### Exact archived-source preparation evidence (69F-I42R)

The new independent preparation matrix is an engineering evidence producer,
not the full release-readiness gate. Its explicit current scope is the six
registered ordinary source releases 1250, 1251, 1252, 1254, 1255 and 1256;
1253 remains qualification-only. It uses exact archived source code and
bundled Python against an exact reproducible unsigned candidate, separately
checking ordinary deployable denial and test-only format/runtime preparation.
It does not certify actual activation, recovery, authenticated protocol,
mixed-version data/health or any release approval. A complete independently
verified support and activation matrix remains mandatory.


### Historical staging evidence (69F-I42U)

Extend the independent preparation matrix with real historical staging
transactions in a disposable unprivileged filesystem, using an ephemeral
test-only candidate envelope and exact approved predecessor archive. Test
unsigned and wrong-hash denial, durable staging, unchanged predecessor,
high-water and idempotent re-stage. The predecessor's active state is a
fixture; the temporary envelope is never published. This is not a full
direct activation, recovery or ordinary approval result.


### Isolated historical activation and recovery evidence (69F-I42V)

The preparation matrix also executes original activation and recovery state
transitions on the actual staged predecessor and exact candidate test envelope.
Real filesystem, approval and coordinator checks remain in force; service-manager
operations and health are explicitly simulated. Verify denial, failure recovery,
boot ordering, durable state, high-water and subsequent successful test activation.
Actual functional health and authenticated backend exchange remain required;
this isolated evidence cannot grant ordinary release approval or deployment.


The 69F-I42X correction preserves the historical health exception contract
(1250–1252 TransactionError; 1254–1256 HealthCheckError). The isolated matrix
must verify the exact injected cause and durable failure record, not accept
an arbitrary activation error as successful recovery. Actual host health
remains unverified by this test.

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

## I335 — consolidated documentation handoff
Permanent local retention target is active plus two previous verified releases; temporary transaction and protected recovery dependencies may require more files until safely reconciled. This is not a reason to delete dependencies or count arbitrary directories as eligible versions. Review actual installed identities, compatibility, archive/registry and authenticated inventory independently of the three ordinary server packages. Candidate 1267 remains source preparation; latest documented 1266 qualification is not portable. The [documentation index](CLIENTFLOW_DOCUMENTATION_INDEX.md) identifies current guidance versus historical evidence. Final #613 audit must be grounded in actual deployed and physically qualified versions, with unresolved deviations explicit. No evidence or authority granted here.
