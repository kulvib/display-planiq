# Phase 69 — release independence and safe retention

## Baseline and acceptance boundary (2026-11-28)

Operator reported 25/25 functional physical checks on Viborg1 after normal
Control Room deployment 92e7df3c-0d5e-4546-8460-8f54eadc973b. Read-only backend
review reported succeeded, observed 1252, previous 1251, authenticated outcome,
canonical presence, exact store, no active deployment and no unacknowledged
recovery failure. This does not prove a failed update recovers. The first
update used the 1251 updater. The active standard remains 1251 revision 3;
1252 is a proven installed candidate, not formally promoted. Independent
physical recovery and off-host database restore remain outstanding. Do not
invent acceptance or a reviewer. No new package, live mutation or deletion
is authorized by this phase draft.

## Target architecture

Separate append-only registration (identity, digest, approval, certified
compatibility and security revocations), installed evidence, package location
and operation authority. Render steady state: three most recent safe approved
packages, subject to exact catalog/active-order/repair pins. GitHub: same
three plus necessary intermediates and independently required recovery
packages. A historical installed source alone is not a package pin.
An unknown/offline client is not absent: use durable installation evidence
and fail closed if it cannot be resolved. Keep all existing data until a
complete dependency audit, exact destination-byte proof and guarded execution.

## Delivery sequence in the same draft

1. Pure retention/compatibility planning with exact snapshot inputs, complete
   inventory, security policy and protected artifact dependencies. Historical
   graph paths are planning evidence only, not current execution authority.
2. Integrate permanent source identity admission: prove authenticated completed
   deployment/enrollment and recovery history independent of stored source TAR.
   Preserve exact credential, platform, security floor, canonical presence,
   active deployment and recovery restrictions. Do not weaken download or
   activation checks for target bytes. Cover closed and active policy modes,
   including old registered runtime without a TAR and revoked/unknown runtime.
3. Certify explicit forward transitions independent of source retention.
   Actual client updater compatibility, package format and migration are
   required. Multi-hop routes require reviewed authorization at every step;
   do not infer direct compatibility from a version interval or chain alone.
4. Generic read-only inventory of every non-deleted client, active orders,
   enrollment, rollback/recovery and catalog pins; compare artifact bytes and
   approval identities on both stores. Design resumable staged publication
   and locked revalidation before deletion, no pruning on partial evidence.
   No automatic deletion until reviewed live proof and independent backup.
5. Tests: mixed/offline fleets, >=100 clients, unknown and revoked versions,
   failed recovery, interrupted publication, absent/corrupt target bytes,
   concurrent order/cleanup and stale/replayed evidence. Separate functional
   physical test of an approved subsequent candidate and bounded failure
   injection with repair path. Do not downgrade 1252 to manufacture evidence.

The pure planner is deliberately not wired to runtime endpoints or a cleanup
executor yet. It cannot authorize deletion or deployment. Future integration
must distinguish actual byte-verified inventory from registry metadata, and
must verify current active-revision authority for every operation. Formal
promotion is a separate reviewed process; phase 69 code review may proceed
without falsely recording recovery or promotion.


## Source identity separation (second implementation batch)

Explicit secondary edges in the active revision may point from an older
registered source outside the retained inventory. The primary stable catalog
and target remain retained pins. Security checks apply to the selected source
and target at client validation, queue admission and artifact/activation
access, not merely the primary policy. The generic native RDP path uses
registered identity, platform, central revocation and installation evidence
instead of opening an installed version's TAR. Existing legacy bootstrap
paths without managed proof retain their original admission rules. Target
artifact validation at publication/download/activation remains unchanged.
No historical direct edge has been added to the live registry; no new
compatibility certification is implied by synthetic tests.

## Phase 71 proposed client lifecycle: suspend, resume and selective retire

Operator decision: suspension disables customer use and kiosk content, NOT
PlanIQ superadministrator management. Keep subscription entitlement distinct
from enrolled device identity, connectivity, authorization and release safety.
This replaces the earlier proposal to fence ordinary administrative domains
at suspension. No runtime, schema, client package or destructive command is
changed by this documentation.

### Reversible suspension

- Model desired and observed entitlement separately, with monotonic revision,
  immutable client/organization and enrollment generation, authenticated
  acknowledgements, retry/reconciliation and audit. Connectivity is orthogonal:
  an offline client is not a suspended client, and a pending suspension is
  not a confirmed local suspension.
- Suspended denies customer/organization access and customer content delivery,
  including existing customer sessions and cached/alternate content routes.
  Keep enrolled device identity, status, system and management credentials,
  update authority and superadministrator access to all existing management
  functions (RD, Livestream, Terminal/files, diagnostics, configuration, power,
  ClientFlow/Ubuntu/firmware updates). Existing security, step-up, compatibility
  and recovery gates continue to apply. No automatic privilege elevation.
  Access must remain contractually authorized and restricted to device
  administration; do not extend access to unrelated customer data.
- Stop the kiosk browser and prevent kiosk watchdogs, autostart, power schedules,
  reconnect and reboot from starting customer content while suspended.
  Preserve the managed graphical session and capture infrastructure needed
  by RD/Livestream. Operator decision: show an explicit local suspension screen
  ("Klienten er suspenderet"), without access to the Ubuntu desktop or cached
  customer content. The screen must work offline after acknowledged suspension.
  Suggested neutral help text: contact the administrator; do not disclose
  billing details or the reason for suspension. Administrative maintenance is allowed
  but must not bypass customer entitlement. Ensure kiosk does not reappear
  merely because an administrator restarts the browser or device.
- Persist authenticated suspension locally across restarts and loss of network.
  Deny customer content centrally immediately. Offline suspension remains
  pending until local acknowledgement; cannot guarantee immediate removal of
  already cached content on a disconnected machine. An offline entitlement
  lease may bound cached playback if explicitly designed and agreed, but
  ordinary outages must not themselves silently trigger destructive action.
  Lease duration and outage grace remain separate design decisions.
- Resume only on a newer authorized revision, with fresh local acknowledgement
  and normal runtime/security gates. Restore normal kiosk/calendar behavior
  without reinstalling or rotating identity merely because of suspension.
  Do not resume a claimed retirement or retired enrollment.

### Irreversible retirement (separate from subscription and purge)

Existing local wipe.py and lifecycle.py are building blocks, not a remote
retirement protocol. Permanent backend deletion can remove credentials and
deployment evidence before a remote client acknowledges cleanup. Do not expose
the current local wipe as a remote shell command, or call it from an unpaid
invoice, ordinary suspension or subscription cancellation automatically.

- Final contractual offboarding: check ownership, continued authority to
  administer, exact client/organization, enrollment generation and local
  customer access. A superadmin explicitly requests selective retirement,
  reauthenticates, supplies reason and confirms irreversible consequences.
  Recommend independent approval for destructive/high-impact actions.
  No arbitrary commands, paths or bulk action by default.
- Durable idempotent retirement request, bounded validity and cancellation
  only before claim. While awaiting claim, keep suspension and authorized
  management access. At irreversible claim, fence concurrent ordinary sessions
  and new commands (including admin operations that conflict with cleanup);
  preserve only the restricted identity-bound retirement/receipt channel.
  Block during active activation/recovery or other conflicting operations.
  Offline remains pending; expired or superseded requests must not run.
- Local least-privilege cleanup worker verifies the exact enrollment
  generation, command authorization and owned resources, preserves OS,
  networking, unrelated customer accounts/data and legitimate owner access.
  Remove only ClientFlow-owned credentials, cached content/browser profile,
  managed runtime/state and proven owned service/autologin/sudoers definitions.
  Restore only settings ClientFlow changed, with ownership/conflict checks.
  Verify customer access before removing any ClientFlow-created local admin
  account that may be the only working administration path.
- Durable progress and authenticated completion receipt, then final credential
  revocation/tombstone. The protocol must accurately distinguish completed
  managed-data cleanup from any final local removal that cannot be observed
  remotely. Lost receipt or partial cleanup remains unverified; require
  trusted local evidence rather than claim success. Never run old requests
  against a new enrollment. Reuse requires fresh explicit enrollment.
- Separate retirement from backend record purge. Keep minimal necessary audit
  and status evidence per contractual/legal retention; purge customer content
  and credentials separately, not before evidence is captured. Local unlink
  is not forensic disk sanitization. Stronger erasure requires independently
  designed encrypted managed-data storage/key destruction or an owner-approved
  disposal procedure.
- Acceptance: active/suspended/resumed, role/tenant isolation, admin RD and
  Livestream while kiosk is stopped, reboot/reconnect/watchdog persistence,
  updates while suspended, offline and stale-command handling, conflicting
  actions, replay, partial cleanup and failed receipt on disposable hardware.
  No production retirement operation is authorized or implemented by this batch.

Future UI: client status and observed state in Control Room and client list;
separate Suspend/Resume actions, and a clearly segregated irreversible
retirement workflow. The explicit local suspension screen is approved in
principle; its exact visual design, offline policy, retention durations and
approval roles need review before implementation.


### Central administration, client list and removal authority (phase 71)

Operator requires a dedicated offboarding module in Administration and a
redesign of the client-list delete flow. Proposed navigation name:
Klientlivscyklus (superadministrator only). Include overview of active,
suspended, pending suspension/resume, retirement requested/in progress,
unverified/failed cleanup and verified retired enrollments, with organization
filter (all/specific/unassigned), search, explicit observed status, online
state, last acknowledgement and audit timeline. Individual Control Room
configuration and central module must use the same backend lifecycle service;
the list links to that workflow rather than exposing a separate delete path.
Bulk reversible actions may be considered with exact scope/review; no bulk
destructive retirement by default.

Source review at 7ad523a:
- frontend/src/pages/ClientInfoPage.jsx contains remove-to-trash, restore
  and permanent purge actions, including an online-client warning.
- backend/service1/routers/clients.py exposes DELETE /clients/{id}/remove,
  POST /clients/{id}/restore and DELETE /clients/{id}/purge. Soft deletion
  sets deleted_at and status=deleted, keeps secrets and enrollment data;
  this is not subscription suspension and does not prove local cleanup.
  Purge requires trash state, invokes prepare_client_for_permanent_delete,
  and protects existing TOMBSTONE_REASON identities. Neither is remote
  selective retirement.
- backend/service1/routers/organizations.py DELETE /organizations/{id}/
  unlinks enrollment associations and invokes permanent deletion for each
  associated client. This is a separate path that must be guarded too.
- frontend/src/pages/adminpages/AdminPage.jsx has Installation and
  ClientFlow Releases sections but no central lifecycle module.

Required redesign (proposal, not deployed behavior):
- Active and suspended enrolled clients stay in the operational list for
  authorized superadmins. Separate subscription/lifecycle state, local
  observed state and connection status. Customer views respect entitlement.
  Show normal Control Room access for suspended clients; retirement actions
  deep-link to the central module. Retired entries move to a separate
  history view; do not treat them as restorable live enrollments.
- Remove ordinary trash/purge affordances for enrolled clients. Server-side
  authorization must reject old direct API calls as well, including from
  stale frontend versions. A verified never-enrolled erroneous registration
  may be discarded via an audited, narrowly scoped path only after proving
  absence of consumed enrollment, device identity, local installation and
  outstanding commands; unknown is not never-enrolled.
- Review historical trash without automatically restoring, purging,
  re-enrolling or sending wipes. Classify from durable identity evidence.
  Legacy retired tombstones remain non-restorable. Unverified offline or
  unreachable clients remain visible as outstanding cases; do not silently
  erase the evidence that local ClientFlow may still be installed.
- Block organization deletion before unlinking any identity, if it has
  unresolved enrollments, retirement work or required retained evidence.
  Offer organization suspension/archiving and reviewed resolution instead.
  Use common service and transaction/locking rules across all deletion,
  organization and enrollment paths. Do not cascade local destruction.
- Separate a legally authorized forced administrative closure for a lost
  or inaccessible device, if needed, from verified retirement. Revoke
  access but keep a minimal non-restorable tombstone, record that local
  cleanup is unverified, and do not claim wipe success. This is an exception
  requiring explicit design and approval, not a way around normal retirement.
- Backend data minimization/purge is a subsequent bounded process according
  to approved retention requirements, not a user-facing hard-delete button
  for active clients. Preserve necessary audit and security evidence without
  retaining customer content indefinitely.
- Test direct API bypass, cross-organization requests, stale UI, consumed
  enrollment with no current connection, old trash records, organization
  cascade, concurrent transfer/update/retire, restart and recovery,
  authorization revocation and preservation of old tombstones. Migrate
  non-destructively, with no automatic cleanup of existing records.

No live lifecycle operation is authorized by this documentation; phase 69
continues independently. Exact approval rules, retention periods, archive
migration and lost-device exception require review in phase 71.

## Phase 69 observational inventory integration

The new `scripts/audit_clientflow_managed_retention.py` connects the existing
managed installation/recovery evidence and pure retention planner to a bounded
repeatable-read, read-only production PostgreSQL snapshot and byte-verified
local TAR inventory. It includes all registered clients, including the trash;
unknown or unclassified records block cleanup. Offline durable installation
history is not treated as fresh presence. The existing quiescence check detects
outstanding deployment, enrollment, recovery, rollback, rollout and system
authority; the catalog and current retained contract remain protected.
Optional staged archive copies are not independent GitHub/off-host proof.
No cross-store execution locks, external installation census, independent
backup or remote archive verification are claimed. Both removal candidate
lists remain empty and all operation authority flags remain false. A PASS
marker means the observation completed, not that pruning or promotion is safe.
The script is not a live endpoint or an executor. Publication/cleanup execution,
independent archive proof, and real recovery/restore acceptance remain open.

## Independent GitHub archive observation and publication planning

The read-only managed archive workflow downloads each registered retained TAR
from its exact GitHub asset ID, checks the actual tag commit and canonical
successful approval run, verifies all bytes and inner manifest/payload/installer
against the reviewed registry, and rechecks remote identity after download.
Temporary files are removed. A bounded paginated listing reports unclassified
legacy approved archives, without granting removal authority. Runtime-input
transport artifacts are a separate inventory. A successful workflow is a
point-in-time independent archive observation, not a database restore or
durable execution token. All mutation permissions remain absent.

The planner now exposes explicit verified-copy requirements for both stores
and refuses to report removal candidates until the required copies exist at
their respective destinations. A historical registry edge and a proposed copy
do not authorize publication or rollout. The existing strict three-release
publisher remains unchanged; a safe locked rotation executor, independent
database restore and live dependency reconciliation remain to be implemented.

## Resumable staging and additive publication

The managed publication command is an actual non-destructive executor. It uses
the same active-store flock as the existing publisher/pruner, verifies the
registered immutable approved TAR, stages in a private same-filesystem directory,
and makes the ready copy durable before exposing it. An interrupted partial
copy can be retried; a verified ready copy can be resumed without another source
download. No-replace hard linking and postflight inventory bind publication to
the verified bytes. Only an explicit publication into a free slot of the current
reviewed retained contract can expose a package; the three-package cap remains.
The staged copy is retained (a hard link after publication) and no active package
is removed. The legacy destructive cleanup now denies any store containing a
managed registered release even if both old operator attestations are present.
A full store requires the separately reviewed rotation path, not an automatic
deletion. Neither the staging command nor CI opens deployment authority.
This is not yet a full rotation executor; dependency locks spanning database
and both stores, independent restore and protected historical archive removal
remain open. No live execution is implied by these source changes.

## Two-registry rotation and lock rehearsal

An active exact-store runtime cannot safely rotate under its current registry.
First close the managed rollout, promote the previous target with independent
acceptance, and review the next append-only registry with the new stable as
source and the next approved release as target. A one-out/one-in plan requires
three exact current active packages, the verified incoming stage, independent
archive observations for the union, the current stable control revision and
all client routes. Preserve old and new archive bytes during the rotation and
recovery window. Unclassified legacy archives are never deletion candidates.
The pure reconciliation function recognizes parked/empty-slot/published/
registry-switched states without granting execution. Unknown combinations
stop for manual investigation. No real successor release is registered here.

The new lock rehearsal uses the same store flock as the publisher and a
short PostgreSQL SHARE ROW EXCLUSIVE NOWAIT transaction on named authority
relations. It hashes the active store before taking the database locks; the
transaction performs no DML and is rolled back. This is deliberately not a
PostgreSQL READ ONLY transaction, since the lock mode needs write-capable
transaction semantics. Real disposable PostgreSQL CI checks competing
insert/update/delete and second-rotation lock contention. It cannot fence
already-started read-only HTTP responses, processes ignoring the flock,
remote GitHub mutation, or undiscovered authority tables. Exclusive runtime
maintenance, independent restore, external inventory and freshly verified
archive/registry transition remain required before any live rotation.
No destructive executor or automatic archive removal is enabled.

## Executable isolated filesystem rotation and recovery

The filesystem rehearsal owns an exclusive temporary workspace; it has no
production path argument, HTTP route or CLI. It exercises real file descriptors,
no-replace hard links, directory fsync, a shared directory flock, exact SHA256
and inode validation, not mocked filesystem calls. Before removing an active
link the old bytes are durably parked under the identical inode. The incoming
stage survives publication. The state machine can resume from each observed
durable intermediate state or restore the original three active packages.
Both recovery copies survive either direction. A corrupt stage, unrelated
file, busy lock or different recovery inode denies mutation. Tests interrupt
after every durable forward transition and during restoration. These are
exception checkpoints in an isolated test process, not proof of actual power
loss or a live Render rotation.

This does not grant live rotation, permanent pruning, promotion or archive
deletion. Integration with actual independent restore, external inventory,
exclusive runtime maintenance and reviewed registry cutover is still required.
The next physical evidence window must use an approved subsequent candidate
and preserve Viborg1's current 1252 installation until a real repair path has
been demonstrated. No downgrade or synthesized human acceptance.

## Operator-managed Dropbox ZIP backups

Operator explicitly chose a plain, unencrypted ZIP, manual Dropbox upload and
no paid backup service. The generic backup command binds a consistent logical
database dump and all three exact retained TARs to a trusted clean source
checkout, catalog, release registry and security policy. A source ZIP is the
tracked snapshot, not Git history. The package is private on disk (0600), uses
SHA256, and is verified by extraction into an isolated temporary directory
with a strict fixed entry inventory. No path traversal or archive-provided
code execution. The Mac command --create collects using SSH/SCP with host-key
verification; it requires the matching deployed source and configured SSH.
--verify-zip verifies from a matching trusted checkout; --restore-test calls
the existing network-isolated Docker restore test, never a production restore.
All commands remain untested on the actual Mac/Render workflow until CI and
operator acceptance. No automatic server secret export: preserve necessary
environment variables and signing keys separately in a protected location.
The SQL dump itself contains confidential data; private Dropbox folder, MFA
and restricted device access are recommended. ZIP hashes detect corruption,
not malicious substitution by someone with write access. Remote temporary
capture remains for explicit operator cleanup. No off-site durability, real
restore, atomic database/filesystem snapshot or rotation authority is claimed
by creation. No live execution, deployment or new service is authorized.

## Administration information architecture and browser backup boundary

The operator wants a simple, ordinary ZIP downloaded from Administration
and manually uploaded to a private Dropbox folder, with no paid integration.
Organize existing admin leaf routes into four areas: Organisation og brugere
(organisation, access); Klientadministration (installation, clientflow-releases,
future lifecycle); Driftsovervågning (incidents, livestream); System og
sikkerhed (audit, maintenance, future backup). Keep existing leaf query keys
and deep links. Group membership is not permission; filter leaves first.
Viewer cannot use UserAdministration and should not be shown its dead link.
Do not expand backend privileges. Keep the ordinary client list and Control
Room as daily operational tools. Lifecycle consolidation, replacing trash
and deletion, remains Phase 71 and must use one backend service. A user-specific
audit and update failure summary may share underlying data without collapsing
their distinct contexts. Existing pages are not yet rewritten or merged.

The future browser backup must be strictly superadmin-only, deny impersonation,
require fresh security reauthentication and audit, and allow at most one
bounded capture per service. The active Render service has a 2 GB persistent
disk; do not stage a second full retained package inventory on it. Capture a
logical dump in a private bounded temporary directory off the persistent
mount; verify exact active source/catalog/registry and package descriptors
under the shared store lock, and stream a verified ZIP without exposing a
public URL or GitHub credential. A full tracked source archive must be tied to
the deployed commit (the current Docker image copies backend/client/scripts,
not the full repository); a reviewed build-time source artifact or another
verified source delivery mechanism is needed before implementing browser
download. Define cancellation, expiry, temp cleanup, no-store response,
resource limits, one-time authorization, and successful/failed download
audit without claiming the server knows whether Dropbox received the file.
Server environment secrets are excluded. The database itself is confidential;
the requested unencrypted ZIP must be kept in a private access-controlled
folder. Restore testing remains isolated and explicitly separate from any
production restore. No inactive mock backup button or fake success state.
The browser download endpoint is not implemented by this navigation change.

## Browser backup with private-repository compatibility

Operator will make the repository private before production. Do not fetch
public GitHub source URLs at runtime. A separate Docker build stage packages
the source checkout, excluding .git and local secret inputs; runtime receives
only the source ZIP and build metadata. Render's non-secret RENDER_GIT_COMMIT
build argument binds it to the deployed checkout. The single-node CI verifies
every embedded source byte and filename against git ls-files. No runtime
GitHub credential or paid service. A local build without a commit keeps
backup disabled. A private-repository transition also requires separate
verification of Render GitHub authorization, enrollment/install URLs,
release transport and CI permissions; this change does not certify those.

Administration / System og sikkerhed / Backup og gendannelse offers a plain
ZIP via a short-lived single-use POST capability, reauthenticated password,
live superadmin session, canonical frontend Origin, denial of impersonation,
and audit committed before download. No token in URLs. One process-local
backup slot matches the single worker topology. The ZIP is prepared off the
persistent mount, with capped pg_dump, explicit free-space budget, shared
store flock, exact registry bytes and before/after control checks. Actual
streamed source bytes are hashed and ZIP CRCs checked before native browser
download; no large JS Blob. Server response completion is not local save or
Dropbox proof. No environment secret export. No new cloud service, no live
restore, no physical recovery proof and no rotation authority.
The runtime source binding, browser transfer and temporary disk availability
on real Render still need operator acceptance after CI. The backup may stop
on active deployments or insufficient temporary space. Long request and
browser download behavior require physical validation. Do not publish or
merge until the code review and CI are complete.

## Browser backup acceptance hardening

Use the existing same-origin /api rewrite for the native POST download:
the deployed frontend CSP permits form-action 'self', not a direct API
origin. Do not weaken CSP or put tickets in URLs. This makes the actual
Render static-site rewrite transfer limit a physical acceptance criterion.
Expired reservations are cleared, the busy state includes outstanding
grants, and a download rechecks the active superadmin session at bounded
intervals. A 15-minute response deadline and shielded cleanup limit
temporary data lifetime; server completion is not Dropbox durability.

The policy read and pg_dump now share one exported read-only repeatable
read PostgreSQL snapshot. The database policy is bound to the captured
dump, but the filesystem and DB are still not one atomic transaction.
The offline CLI compares all repo ZIP files to a matching trusted Git
checkout before restore. An executable single-node smoke step constructs
a complete browser ZIP using a real disposable database and synthetic
retained package bytes, then restores its dump to a network-isolated
PostgreSQL container and compares the captured policy and durable marker.
No real release, production backup, physical recovery or transfer proof
is fabricated by CI. The browser backup still requires a real Render
acceptance, including capacity and same-origin download behavior.

## 69B: actual backup acceptance and rotation prerequisites

Operator reported 17/17 acceptance on 28 November: administration 4/4,
browser backup 7/7, Viborg1 6/6. Main 8abab51adc044a9a91a00840aead72bdcb0a8568
is deployed on backend and frontend. Actual backup metadata observes the
closed catalog/control at stable 1251 revision 3 with all three retained
packages and a database-policy snapshot binding. Viborg1 remains 1252.
This is not a recorded independent physical failure-recovery acceptance
or an independently restored actual database. The operator's complete
ZIP stays local/Dropbox; never commit a dump or actual backup manifest.

Separate the current retained contract from direct active catalog/control
dependencies in the audit. Outstanding authorization still blocks the
whole review. The inventory path recognizes a fully bound closed promoted
target without weakening source-only production order authority. The new
read-only rotation readiness report also distinguishes installed target,
current stable control, policy closure, actual free disk capacity, unknown
client inventory and outstanding independent execution evidence. It
holds a shared store flock during observation, not an exclusive runtime
maintenance gate. It never authorizes rotation, deletion or promotion.
No new registry entry or policy switch. No live invocation or merge here.

Additive publication removes a verified redundant staging hardlink after
the active copy is fsynced and verified. Resume removes only a partial
alias of the same verified ready inode; an unexpected independent partial
is a hard stop. Interrupted publication after the active link but before
ready cleanup still requires explicit reconciliation; no automatic removal
of arbitrary staged files. Actual successor rotation and GitHub deletion
remain separate reviewed execution work.

## 69C: operator-reported actual independent restore and automatic download

Operator reported PHASE69_BACKUP_VERIFICATION=PASS from a local Mac
Docker run of the separately delivered verification tool v4. Full ZIP
and all three TARs, exact GitHub tree, dump integrity, isolated PostgreSQL
restore, restored policy, client and deployment history, and container
removal passed; production writes NONE, physical recovery NOT_RUN.
This is operator-provided evidence, not a new independent CI execution or
proof of Dropbox durability. Do not copy backup data into this repo.

The backup UI now reserves the native browser download target during
the confirmation gesture, before the asynchronous password request.
After a valid session-bound one-use grant it immediately submits the
existing same-origin native POST without a second click. No new endpoint,
CSP exception, URL token, storage or buffered ZIP. Blocked popups stop
before grant issuance, invalid grants and logout cancel the reserved
window, and a closed window does not trigger an automatic retry. An
unused grant still expires under the existing server policy. Browsers
may present their own download/save dialog. Physical Safari/Chrome
download acceptance remains required; frontend regression tests
exercise the native submission contract and cancellation with fixtures.

1252 remains installed on the test client; no physical failure recovery
has been attested. No registry, release-control, store or client mutation
is included in this UI change.

## 69D: reusable successor and post-rotation retention contracts

69C operator acceptance 6/6 PASS; main 40d6a18441790a06f1ca2fd62221e99dc3c00e70
live on both Render services. No further backup UI change.

Generate a closed successor proposal only after the previous target is
actually promoted and the exact stable catalogue/control is observed.
Preserve all historical registrations and edges; accept only explicitly
certified sources, never infer compatibility from a version range. Require
the independently observed candidate snapshot and safe latest-three policy.
The output is a proposal, not a production registry write. No actual 1253
registration or archive evidence is fabricated by the synthetic tests.

Separate post-rotation GitHub asset retention review from Render rotation.
Keep required compatibility paths, registered recovery holds and all
unclassified tags. Only verified registered assets outside the final
protection set may be reviewed, never delete tags, and never authorize
deletion from this report. A future executor must bind fresh asset IDs
and digests, independently verify all execution gates and revalidate
dependencies before action.

Extend the isolated filesystem regression from raised exceptions to
actual child-process SIGKILL after each fsynced durable step. Reopen
descriptors in the parent-owned fixture and verify forward resumption
or restoration. This proves process interruption behavior on the CI
filesystem, not power-loss durability, real Render rotation or physical
client recovery.

Production integration remains gated by actual physical failure recovery,
independent superadmin acceptance, closed promotion, exclusive startup/
maintenance fencing, real successor approval and live archive verification.
Do not rotate or delete 1250/1251/1252 now.

### 69D runtime exclusion and interrupted-rotation startup fence

Single-node entrypoint now takes an exclusive flock on the persistent
mount directory inode before initializing PostgreSQL, running migrations
or starting the API. The shell retains its descriptor until shutdown.
A cooperating offline maintenance operation takes the identical mount
lock (separate from the store publication lock). A persistent pending
rotation journal entry stops startup before any DB mutation, including
a malformed file or dangling symlink. No implicit journal deletion,
rollback, registry transition or startup override.

CI exercises two real containers sharing one disposable mount, a normal
shutdown releasing the lock, startup blocked by a fixture journal and
dangling symlink, then normal restart and durable data verification.
The helper only supplies a lease and presence check; no production
journal writer or rotation executor. Old/non-cooperating deployments
and legacy direct publishers are not fenced by this helper. The live
Render backend has not been redeployed with this contract. A production
executor still needs a supported offline maintenance/recovery path,
fresh archive and dependency proof, journal reconciliation and reviewed
registry cutover. Never create a live journal with this PR alone.

### 69D durable intent and cooperating store-writer fence

The isolated rotation now durably publishes an immutable exact intent
before the first filesystem transition. A canonical journal binds the
reviewed plan fingerprint, old/new registry fingerprints, stable control
revision and all four immutable artifact snapshots (including common
retained releases). No-replace publication fsyncs file and directory.
On resumption a missing intent in a noninitial state, a substituted or
malformed journal, unknown bytes or registry mismatch stops. The actual
verified filesystem and registry binding determine reconciliation, not
a mutable progress label. An observed final state still cannot clear
startup or authorize deletion. Real SIGKILL tests now reopen and recheck
the durable intent; tamper tests preserve active files.

Current legacy publisher/pruner and managed additive publisher now
check for the pending mount journal under their existing store flock.
A future executor must hold mount lease then store flock before journal
publication. Old/noncooperating binaries and direct shell writes are not
covered. No production journal writer CLI, clearance executor, actual
registry cutover or archive deletion is enabled. A supported Render
offline execution environment and independent execution evidence still
need verification; do not write a pending journal on live Render.

### 69D terminal completion and selected Render integration topology

The rotation plan itself now binds all four exact snapshots. A common
retained artifact cannot be substituted in the journal. Terminal
completion requires exact verified inventory, the appropriate old/new
registry fingerprint, unchanged stable release and bundle digest,
expected control revision and all three control gates closed. Persist a
no-replace completion receipt and fsync its directory before unlinking
the pending intent. Verify idempotent recovery from a real process kill
on either side of journal removal, for both forward and restored state.
No staged or parked recovery bytes are removed at completion. A completed
fixture cannot be advanced/restored again. This code only closes the
isolated rehearsal, not a live Render journal.

Render's persistent-disk documentation (https://render.com/docs/disks)
explicitly excludes build, pre-deploy and one-off job disk access; only
the single running instance has the disk. Its disk-backed deploy stops
the old instance before starting the new one. Use the existing service's
startup path as the intended future maintenance window, before opening
HTTP/WS or admitting orders, rather than buying a separate worker or
assuming shell access to a stopped instance. A planned redeploy has
downtime. No production startup override has been added in this PR.

Next production integration must use a reviewed source-bound transition
with actual approved successor bytes, old/new immutable registry binding,
closed promotion, current database dependency locks and fresh independent
archive/restore/recovery/inventory evidence. The startup supervisor must
retain the mount lease, acquire the store lease, verify the existing
database without silently initializing/migrating it during a pending
rotation, reconcile durable state, record completion, then admit traffic.
An older image must not serve a new inventory; a failed deployment or
rollback must be included in the live test plan. Any recovery hold may
be removed only after separate verified retention review. No production
journal creation, automatic deletion or live rotation is authorized yet.

## 69E: close completed order policy before promotion

69D operator operational acceptance 7/7 PASS, deployed main
b893cc4706e135ec37e97a5496c80d3e97275317 on both services. Close the
revision-3 managed new-order policy only; preserve all registrations,
historical edges, stable catalog and retained artifacts. Before deploying
this closure, independently check that no deployment or outstanding
authority remains. The read-only promotion readiness command reports
actual local PostgreSQL dependency, signed rollback, active superadmin
count, target provenance and physical acceptance inventory under the
store observation lock. It never writes an acceptance or asserts that
an observed rollback is a human physical recovery attestation.

The prior operational acceptance and independent backup restore do not
prove physical failed-update recovery of 1252. Do not invent a second
reviewer or downgrade Viborg1 just to generate proof. The 1252 stable
promotion and real successor rotation remain blocked until a supported
recovery exercise and independent acceptance are established. No 1253
registration or executable startup rotation is included.

### 69E: permanent managed single-administrator approval

The operator confirmed that one active superadministrator is sufficient
in test AND production. Managed acceptance supports explicit self
approval with the authenticated reviewer also recorded as tester, or
independent approval with a distinct active superadministrator. Evidence
and audit rows bind approval_mode and independent_review; historical
independent records remain valid. No self approval is represented as
independent review. Existing managed HTTP step-up, exact artifact,
closed policy, physical test/recovery attestations, client provenance,
duplicate protection and separate closed promotion remain mandatory.
Legacy wave controls are unchanged. CI covers the full managed closed
promotion with one and two administrators and invalid mode/recovery cases.
Actual physical recovery has not been performed or attested.
