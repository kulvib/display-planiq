# 69F-I237 — live operator browser observation

This is a live-browser producer, not another synthetic API fixture. It launches
a disposable, headed Chromium profile on an attended operator workstation,
uses the ordinary login (including normal MFA/passkey where supported), and
observes the actual release administration, RD, Livestream and Control Room
pages. No synthetic superadmin, service account, token export, acceptance UI,
new endpoint, release order, configuration mutation or power command is added.
The normal RD and Livestream pages can create their ordinary viewing sessions;
closing Chrome retires those sessions through the existing lifecycle.

Run only after review, deployment and the exact installed release have been
verified independently. Supply the actual HTTPS frontend and API origins, the
exact client ID, expected deployed frontend and backend SHAs and trusted Chrome executable:

    node frontend/scripts/runLiveOperatorQualification.mjs --origin FRONTEND_HTTPS_ORIGIN --api-origin API_HTTPS_ORIGIN --client CLIENT_ID --commit FRONTEND_FULL_SHA --backend-commit BACKEND_FULL_SHA --chrome ABSOLUTE_CHROME_PATH

The ordinary login is attended; the runner does not collect credentials.
Once authenticated it drives the browser using loopback CDP. It requires real
tab visibility, video clock advancement, hidden timeout/resumption, absolute
expiry and restart, the same connected RD iframe, exact fresh API read paths,
and actual Control Room and release administration rendering. Timing is real;
the exact 29/30 and 179/180 boundary contract remains tested separately in CI.
No screen pixels, cookie, storage, response body, raw API URL or credentials
are exported. Only the bounded content-free report is printed. The disposable
profile is removed on normal termination.

This report is explicitly not a trusted server receipt. The initial browser
observation alone does not verify backend, installation, boot, credential,
media generation, server-side order/receipt or calendar. The existing
qualification observer must not award any gate from this report. A reviewed
server-owned trust and journal binding remains required for fully automatic
qualification. A normal interactive login is not a manual acceptance screen,
but this runner is not an unattended release qualification job. Do not change
release authority or reduce the 33 required gates to use it.

## 69F-I238 — independent live server correlation

A new rate-limited GET under the ordinary release administration router
requires a real active, non-impersonated superadmin session. A PostgreSQL
repeatable-read read-only transaction independently verifies the current
closed installation, RD and Livestream credentials, release administration
projection and Control Room projection. It selects only the same user's
current ordinary connected RD session and its exact server-owned relay
receipt. It observes the actual current HLS publication during that session.
Raw credential, boot, user-session and generation identifiers are replaced
with domain-separated digests; only bounded comparison metadata is returned.

The headed browser runner now requires exact backend SHA as well as frontend
SHA and obtains four checkpoints: before RD, initial concurrent playback,
after a real short tab switch, and after the full browser sequence. It rejects
a changed installation, login context, relay, or absent HLS sequence advance.
No browser-supplied success flags enter the server. No database schema,
release authorization, qualification gate or ordinary UI has changed.
The endpoint issues no client commands and creates no durable journal.
This correlates live observations independently but does not authenticate
the local CDP runner itself, nor establish an unattended trusted browser
receipt. The three browser qualification gates still require that trust
boundary; this report cannot independently award physical PASS.

## 69F-I239 — mounted route and exact active ordinary relay

The checkpoint is registered only on the mounted managed administration
router, not the historical offline router. Before and after the bounded
read-only DB transaction the event-loop owner checks the exact active ordinary
native relay, its parent login binding, token version, current authenticated
agent control channel and bidirectional traffic. The database read requires
the receipt for that exact tunnel; an older receipt for the same user or
client is not sufficient. No new traffic, credentials or durable PASS
authority is introduced. CI exercises the mounted route and rejects a
foreign login, credential or closed relay. This is still correlation, not
a trusted browser-rendering receipt.

## 69F-I240 — completed live reads and actual presented video frames

The live runner now correlates CDP request, response and loading completion
for exact GET endpoints. A request begun before the relevant observation
cannot satisfy a later Control Room tab; cached, redirected, failed and
foreign responses do not count. The normal viewer heartbeat and leave
POSTs are tracked separately without retaining their bodies or credentials.
Video progress requires two requestVideoFrameCallback observations with
increasing presentedFrames and mediaTime from the same visible video element.
A short hidden interval must not retire the viewer; the long interval must
retire it and a fresh heartbeat must follow the return. The original absolute
period is conservatively bracketed by navigation and the first heartbeat
request, not the first decoded frame; an ambiguous start fails closed.
The expiry also checks the presence of the frozen-frame canvas, and explicit
restart requires a new successful heartbeat and presented frames. This does
not independently authenticate the workstation or establish pixel identity
for the frozen frame. No 5/20-second requirements, UI changes, release
authority or physical PASS are introduced. Exact 29/30 and 179/180 tests
remain the responsibility of the existing deterministic CI contract.

## 69F-I241 — checkpoint boundary and mounted HTTP regression

Schema v2 distinguishes an active native relay whose durable receipt is not
yet present from an absent relay. A control-plane session without its binary
tunnel also blocks the baseline; the diagnostic must not displace another
operator. The exact tunnel receipt is retrieved by its canonical primary key,
not from a truncated historical event list. The endpoint independently
verifies PostgreSQL's read-only transaction state. The browser validates the
exact response field set, types, non-authority flags and the absent baseline.
Mounted HTTP regression exercises the actual handler with substituted external
IO: missing login, ordinary user, revoked session, read-write transaction,
changed relay and non-production context fail closed. These CI tests do not
substitute for a live authenticated browser result or a physical PASS.

The remaining trust boundary is explicit: ordinary human authentication
authorizes the observed views, not arbitrary local CDP assertions. The
automatic observer must not promote a report from this runner until a
separately reviewed trusted execution mechanism and independently verified
durable browser receipt exist. No synthetic superadmin or release-authority
exception is permitted.

## 69F-I243 — trusted runner and durable browser receipt

An optional independently provisioned Ed25519 runner identity closes the
local report trust gap for the Livestream visibility/concurrent RD gate.
This is a software execution trust boundary: the dedicated restricted
workstation account, reviewed runner and its private key must be protected
from ordinary operator scripts. It is not hardware remote attestation.
Do not reuse a release-signing key or expose the private key to Chrome.
The existing ordinary superadmin MFA/passkey login is still required;
the runner is attended for login, not a manual acceptance form.

The backend is closed by default. Configure only the separately reviewed
raw 32-byte Ed25519 public key (64 lowercase hex characters) in
CLIENTFLOW_OPERATOR_BROWSER_PUBLIC_KEY. The runner's private PEM must
belong to its dedicated non-root OS account, have no group/other access,
and be supplied via CLIENTFLOW_OPERATOR_BROWSER_SIGNING_KEY_FILE.
No private key belongs in GitHub or Render. Both frontend/backend must
be deployed from the exact same reviewed SHA. Without this provisioning
the existing diagnostic runner remains non-authoritative.

Four exact server observations are MAC-bound to one random challenge
using a domain-separated server key. The runner signs only after actual
browser observations complete. The dedicated authenticated POST verifies
the signature, chronology, current closed installation, current ordinary
login and exact active RD transport, then consumes the challenge in the
existing server-only Remote Desktop event journal. Generic agent events
cannot create this receipt. The automatic observer independently verifies
the stored signature, MACs, current key, installation, boot, credentials
and ordinary relay; only in combination with the existing independent
functional RD proof may it award the Livestream tab/concurrency gate.
A key change or new installation/boot/runtime invalidates old evidence.
No new database table, release order, acceptance screen or release authority.
Control Room and release administration observations remain supporting
evidence until exact rendered values/live refresh and browser order/receipt
coverage are completed; no PASS is awarded for those gates here.

## 69F-I244 — exact live administrative rendering and automatic refresh

The runner now reads the three exact completed display GET responses through
their local CDP locators. Raw display values remain transient in the runner
and disposable browser; credentials, auth bodies, arbitrary endpoints, raw
configuration/network values, screenshots and secrets never enter the
signed receipt. The runner compares actual system/version/update counts,
network rows, configuration inputs, diagnostics and the live media label
with those fresh values. A second naturally arriving same-boot status
report must advance and appear in the rendered System panel. No injected
clock, synthetic status change or configuration save. The closed release
screen is compared to the exact catalog and client row, and its normal
read-only refresh is exercised. The signing key path is removed from the
Chrome child environment.

The version-2 signed report requires the exact additional administrative
observation set. The automatic observer now combines its verified
Control Room rendered-value and automatic-refresh receipt with the
independently revalidated current installation/boot/server projections.
The release-administration gate still requires actual browser order/receipt
coverage; live read-only rendering and refresh cannot substitute for that
coverage. No order, power action, authority change or physical PASS is
generated by this source change or its CI.

## 69F-I245 — historical browser order receipt recovery

The authenticated read-only history endpoint locates genuine existing human
update and selected Server/local rollback receipts for the exact approved
client and same active non-impersonated superadministrator. It exports only
the original browser locator fields. Discovery is bounded to 100 events
anchored to the client; absent receipts remain absent. Machine operations
are not relabelled human orders. Existing source receipt validators,
organization, actor, deployment, release, closure and cancellation bindings
remain authoritative.

In the disposable headed browser only, the runner restores a genuine
historical pending locator and reloads the ordinary release administration.
The actual production React panel must issue the exact fresh successful
receipt GET, render its own reconciliation message and clear that locator.
No new update or rollback POST is issued. This is a recovery exercise of an
existing committed order, not a fresh order-submission test. The signature
covers the exact recovered references (or explicit null for absence).
The server independently validates those references at admission and when
observing its journal. The release administration gate requires all three
recovered references, current rendered values and live refresh, exact
current installation and independent authenticated Server/local reinstall
cycles. Existing synthetic Chromium regression still tests new order
submission and mismatched responses. A missing historical human receipt
keeps this gate NOT_OBSERVED without preventing the other browser gates.
No release authority, deployment, user impersonation or new database table.

## 69F-I246 — integration review, write prevention and lifetime fencing

The disposable browser now pauses matching release API requests at CDP's
request stage, for both the backend origin and the frontend proxy. Reads
and CORS preflights may continue; every matched write is blocked before
dispatch, except a single exact receipt POST explicitly armed after the
observations. Service-worker bypass prevents cached worker responses from
being accepted as fresh display reads. The guard is checked before and
after evidence submission. This is runner-side defense in depth, not a
replacement for ordinary server authorization or a general network sandbox.

Historical order discovery now uses the same bounded PostgreSQL read-only
repeatable-read transaction policy as the checkpoint route, including
fresh actor/session validation. The durable receipt verifier requires the
baseline to follow the installation and precede the actual RD session,
and all three concurrent samples to lie within that session's lifetime.
Receipt admission flushes the journal and rechecks the exact in-memory
relay on its owning event loop immediately before committing. A concurrent
disconnect that invalidates a sampled interval also fails later journal
verification. Tests exercise blocked release writes, mounted historical
HTTP admission and invalid RD lifetimes.

This review does not create an order, change a release identity, deploy,
provision a key or establish physical PASS. The runner still requires a
protected, independently provisioned account/key and ordinary attended
login; historical human receipts may be absent.


## 69F-I247 — dedicated key lifecycle and next source identity

The runner and the standalone provisioning CLI share the same strict
Ed25519 key admission code. The key must be a regular, single-link,
account-owned 0600 file in a canonical account-owned 0700 directory.
Symlinks, hardlinks, incorrect ownership or permissions, wrong key type
and malformed or oversized files fail closed. Key creation is exclusive,
never replaces a previous key, and verifies the persisted public identity.
The CLI prints only the raw 32-byte public key as 64 lowercase hex
characters. Tests use disposable fixture keys and verify signing,
exclusive creation, unsafe-path rejection and syntax of the actual runner.

Before the first trusted run, use a protected dedicated non-root OS
account on the qualification workstation, with the reviewed source and
the required Node/Chromium runtime. Keep its browser debugging endpoint
local and do not run untrusted code under that account. For example, from
the reviewed repository root on that workstation:

    umask 077
    mkdir -p "$HOME/.local/share/planiq-operator-qualification"
    chmod 700 "$HOME/.local/share/planiq-operator-qualification"
    KEY_DIR="$(cd "$HOME/.local/share/planiq-operator-qualification" && pwd -P)"
    node frontend/scripts/provisionLiveOperatorSigningKey.mjs create "$KEY_DIR/runner.pem"

Use the printed PUBLIC hex only for the existing backend environment
setting CLIENTFLOW_OPERATOR_BROWSER_PUBLIC_KEY. The public value must be
checked against the output of the CLI with show instead of create. Do not
put the private PEM in Render, GitHub, a chat, a shared directory or an
ordinary browser profile. Do not provision on the kiosk under its graphical
user. Keep the signer separate from all release-signing keys. No key is
created by CI except disposable test fixtures. A key rotation invalidates
the old trusted receipts; rerun the live qualification after rotation.

After the planned normal deployment of the reviewed main commit and the
closed installation on the selected client, invoke the existing headed
runner from that same dedicated account:

    export CLIENTFLOW_OPERATOR_BROWSER_SIGNING_KEY_FILE="$KEY_DIR/runner.pem"
    node frontend/scripts/runLiveOperatorQualification.mjs \
      --origin "$VERIFIED_FRONTEND_ORIGIN" --api-origin "$VERIFIED_API_ORIGIN" \
      --client "$VERIFIED_CLIENT_ID" --commit "$DEPLOYED_MAIN_SHA" \
      --backend-commit "$DEPLOYED_MAIN_SHA" --chrome "$ABSOLUTE_CHROME_PATH"
    unset CLIENTFLOW_OPERATOR_BROWSER_SIGNING_KEY_FILE

All variables in this example must be resolved from the actual deployment,
not guessed; do not use a disabled Render subdomain. Complete normal
interactive login in the dedicated browser. This is attended authentication,
not a manual PASS or a release order. The actual live proof, historical
order availability, ordinary RD functional exercise and real calendar
cycle must still be observed. No broadening of the allowed release writes.


## 69F-I252 — keyless machine observation boundary

The existing canonical GitHub OIDC verifier now supports a distinct fixed
audience and workflow identity for read-only qualification evidence. The
scheduled workflow receives the sanitized output of the existing independent
runtime observer, only when its main SHA exactly equals the deployed backend.
No long-lived key, superadministrator account, login cookie, browser session,
release order or authority is issued. Missing, stale, or mismatched observations
remain pending; the workflow reports observation, never physical acceptance.

The runtime observer also automatically inventories bounded historical order
coverage using the existing genuine receipt validators and active human actor
identity. A complete set must belong to one actor; machine orders or receipts
from different actors are not combined. Older and non-anchor records may be
outside the bounded scan. Only aggregate states leave the runtime. These are
diagnostics and do not alter any of the 33 gates.

This is the machine trust and evidence transport boundary for a subsequent
fully unattended real browser producer. It does not yet authenticate the
ordinary browser, provision its ephemeral signer, execute UI interactions,
or authorize promotion. Keep the existing attended runner available as a
diagnostic path; no manual provisioning is required for the new OIDC observer.


## 69F-I253 — unattended ephemeral runner key establishment

The keyless live qualification workflow establishes a fresh Ed25519 key in
Node's process memory using a distinct canonical GitHub OIDC audience. No PEM,
user session, stored public key or Render environment variable is provisioned.
The server selects the actual unique reviewed release exercise, independently
revalidates the current installed release, deployment and RD/LS boot/credential
epoch within a bounded read-only transaction, and issues a one-use challenge
bound to that scope, workflow run, exact OIDC token digest and public key.
The runner signs the domain-separated challenge; the server consumes it once,
checks expiry and revalidates the same live epoch before confirming possession.
Only one pending challenge exists in the process. Restart, expiry, a changed
release/boot, a mismatched token or invalid proof cannot confer trust.
The runner's private key remains in the same process, never in an artifact,
environment variable, browser context or log.

This is key establishment, not an ordinary browser login, authorization to
perform an operation, or a browser or physical qualification receipt. The
workflow may report pending without issuing a key confirmation. The existing
33 gate predicates and the attended operator runner remain unchanged. The
unattended browser producer still needs explicit scoped authorization of its
real application interactions and independent verified journal evidence.


## 69F-I254 — actual isolated machine browser read

The ephemeral key establishment issues an in-memory lease permitting exactly
two sequential, domain-separated Ed25519-signed administration reads within
180 seconds and never beyond the original verified OIDC expiry. The browser
receives only a one-use proof, not the key, OIDC token, human session or a
general-purpose credential. Only the exact production frontend origin is
accepted, with no user cookie or bearer token. No caller-selected client,
operation, URL, release or arbitrary API scope is accepted.

Both reads resolve the actual reviewed installed target, boot and RD/LS
credential epoch in the same bounded read-only transaction as the existing
ordinary Control Room and Releases projection functions and independent
comparators. Only an explicit selected-client projection leaves the API:
no raw kiosk URL, network addresses, MAC, machine identity, credentials,
other client rows or release history. Changed epoch, replay, expiry, process
restart and uncertain reads fail closed. No human authority is created.

The scheduled workflow launches disposable sandboxed Chromium, checks the
actual deployed frontend release metadata, and loads the isolated exact
qualification path. The path never mounts the human AuthProvider. Real
browser clicks trigger two signed live HTTPS reads; CDP verifies the exact
completed noncached network responses and rendered values, including the
shared production ClientFlowFleetOverview component and its search filter.
The existing Ubuntu and firmware presentation policy is reused. No mocked
API, injected ordinary login, raw projection artifact or screenshot is used.
The normal operator UI, its routes and mutation controls remain unchanged.

This is a real but deliberately restricted browser observation. It is not
the full ordinary operator Control Room or Releases workflow, historical
order receipt recovery, automatic refresh lifecycle, concurrent RD/LS
session, or a physical qualification PASS. The 33 gate predicates and
promotion authority remain unchanged. The workflow logs
MACHINE_BROWSER_READ=OBSERVED_NOT_QUALIFIED only after the actual browser
observations; pending or denied operations cannot become a qualification
receipt.


## 69F-I255 — long-lived installation and calendar reboot continuation

The existing server-owned native RD, file round-trip, visual Shout / HLS
marker, and Livestream browser producers now constrain their bounded
attempt queries by the exact installed deployment, boot and backend runtime
before applying the 32-row inventory limit. Previously, older boot epochs
consumed that limit before the current full binding was compared in Python.
This could permanently stop the existing producers on a long-lived
installation with repeated real calendar reboots or backend deployments.

The full binding, genuine server start event, proof validators, attempt
caps, original expiry, cooldown, physical cleanup and independent transport
requirements remain unchanged. Missing start rows and incomplete current
epoch bindings are not silently discarded. No history is deleted or
rewritten; an old boot or backend commit is never counted as a current
proof. The existing actual calendar sleep/wake/reboot producer and its
cross-boot verification are unchanged. The change does not require a new
client payload. These are server-side corrections, not evidence that the
current physical blockers have been resolved.


The existing independent runtime observer also reports a fixed, count-checked
RD diagnostic derived from the exact current journal: live identity or binding
pending, no current attempt, active attempt, cooldown, retry eligible, exhausted
attempt budget, or invalid journal. The safe aggregate is published through the
existing runtime log and keyless evidence snapshot; no raw client IDs, credential
values or exception details are exported. This is diagnostic information only,
never an admission decision or a new PASS.


## 69F-I256 — durable isolated browser read receipts

The same verified canonical GitHub OIDC runner that establishes the ephemeral
key must sign the completed two-read browser report. Each server-side read
records a SHA256 of the exact JSONResponse body in the in-memory lease.
Chromium CDP obtains and hashes the actual completed noncached responses; the
runner signs those ordered digests only after verifying the rendered values,
real fleet search interaction and refreshed read pair. No private key,
bearer token, raw projection or screenshot is retained.

Finalization requires the original OIDC token identity, the same ephemeral key,
a completed unexpired lease, matching server-side response digests and the
unchanged installed release/boot/credential epoch. A fixed internal endpoint
records an immutable, separately named server audit receipt in the same
bounded transaction as the current epoch check; no release order, user
session, or other write operation is exposed. One existing valid receipt per
epoch is reused, rather than accumulating one on every scheduled run. The
independent qualification observer rechecks the signature and current epoch
and exposes only verified/not-observed/unavailable coverage, separately from
the canonical 33 gate counts. Receipt expiration or a changed epoch cannot
be repaired by fabricating a new human or physical observation.

This proves only the actual isolated machine surface's two reads and fleet
search, not ordinary Control Room tabs/automatic refresh, historical order
recovery, simultaneous native RD and live HLS playback, or promotion. The
existing 33 predicates and authorization requirements remain unchanged.



## 69F-I283 — coordinated machine marker admission and bounded closure diagnostics

The 1265 read-only audit recorded three terminal failed HLS jobs, none claimed
by the browser worker, none with a staged snapshot, and one with a visual
binding. The first job overlapped a native RD qualification. Exact historical
closure reasons were not stored. Do not infer the remaining causes from this
overlap. The three-attempt limit remains unchanged.

Under the existing per-client lock, HLS now checks the visual lane's current
RD occupancy, exact shared binding, current compositor surface and independent
marker retry eligibility before creating a generation/viewer/job. Other
autonomous native RD and file probes defer while the HLS job is active. The
ordinary user RD, file and livestream routes remain unchanged; ordinary user
activity is never blocked by this new machine-lane admission check. The visual
reservation still independently revalidates the binding and all prerequisites.
No cooldown, lease, explicit-stop rule, proof predicate or attempt cap is
relaxed.

Failed HLS jobs now retain only a fixed allowlisted `failure_phase` in the
existing payload; `result` remains null and viewer/claim cleanup is unchanged.
The fixed phase is also logged without exception strings, credentials, IDs or
media. Historical failed jobs without the field remain valid. Snapshot
binding, geometry, publication, asset and sequence checks remain fail-closed.
This is diagnosis and scheduling, not a new authorization or PASS producer.

Calendar remains bound to actual next-day scheduled sleep/wake/reboot and
the current installation/credential. The 1265 calendar audit at 18:27 CET
showed the first eligible sleep on December 12 at 20:00 CET and wake on
December 13 at 09:00 CET. Do not reset the installation just to qualify it.

The isolated OIDC Chromium journal is supporting evidence only. Ordinary
Control Room, Releases, historical order receipts and concurrent RD/LS still
require an independently authenticated full functional producer. This change
does not satisfy those gates or authorize promotion. Track the remaining work
in #614 and consolidate the final procedure in #613.


## 69F-I284 — actual automatic refresh in the keyless browser lane (v2)

The canonical OIDC runner remains an isolated, read-only machine principal.
It still receives exactly two one-use signed reads, with no user cookie or
general API credential. The first is initiated by the real Chromium click.
The second is consumed by a visible mounted React page after a 20-second
automatic refresh interval; a hidden/unmounted page cancels that scheduled
read. The runner must not click or issue an injected network request for
the second read. The page renders the additional content-free diagnostic
service states, uptime, UTC time and diagnostic/status timestamps from the
verified production projection. It uses existing production presentation
functions; no ordinary operator UI or layout has changed.

The server independently records the exact response digests and durable
Status-agent observation times, requires the second sample to advance by at
least 20 seconds and the durable Status observation to be strictly newer,
and refuses stale or early refreshes. HTTP pending does not become a PASS.
The lease lifetime and two-read cap remain unchanged. The v2 signature has
a distinct domain and covers the automatic refresh assertion; finalization
requires the actual original OIDC caller, exact epoch and server-observed
response digests. Older v1 journals remain independently readable and
cannot become v2 automatic-refresh evidence.

The receipt is still explicitly non-authorizing and does not prove the
ordinary realtime subscription, human-order receipt completeness or
simultaneous ordinary RD/LS. These are separate remaining integration
requirements in #614. No gate predicate has been relaxed, no calendar
deadline is bypassed, and no new client release is created by this change.



## 69F-I285 — bounded historical order discovery across multi-client batches

The ordinary managed update receipt is anchored only to the first deployment
in a batch. The previous historical discovery joined only that anchor's client
and could omit a genuine receipt for another client in the same order. Both
ordinary locator discovery and readiness diagnostics now select the exact
client's anchor or structural JSONB target membership before applying the
existing 100-row bound. SQLite regression coverage uses equivalent JSON
membership; the PostgreSQL statement is checked for structural containment.

This is candidate selection only. The original verified receipt, immutable
actor, every deployment reference, target release, historical completion and
anchor are still independently validated. Invalid, foreign-actor or
incomplete receipts remain non-qualifying. Rollback candidates remain
client-anchor scoped. No new order, actor session, receipt, client privilege or
PASS is minted. A partial human order history on Viborg1 may still be genuinely
partial; the audit does not establish that the missing receipts exist.

The full ordinary functional browser contract still requires active human
authorization, an actual ordinary native RD relay and a trusted signed browser
report. The machine-only OIDC read journal cannot satisfy those predicates.
An automated principal for actual UI and media exercise must be explicitly
purpose-bound and reviewed as a distinct authority boundary; it must never
impersonate a superadmin or manufacture historical human order receipts.


## 69F-I286-A — calendar revision transitions remain non-qualifying

The actual Calendar scheduler publishes its current fetched plan revision
and retains the preceding accepted cycle in its local journal. A legitimate
calendar edit can therefore temporarily leave a prior-revision cycle or a
not-yet-delivered plan. The former observer treated any revision difference
as invalid evidence before checking the installation epoch. The server now
distinguishes a well-formed authenticated historical cycle from malformed
identity or chronology: current plan delivery pending and prior schedule
revision are explicit bounded NOT_OBSERVED reasons. Both still block
promotion. No historical cycle is accepted across revisions; malformed
client/credential/revision or impossible chronology still fails, and all
exact boundary, reboot, uptime and kiosk checks remain necessary for PASS.
The client scheduler is unchanged.

On December 12 the operator changed Viborg1's sleep from 20:00 to 22:00 CET.
Render reported calendar_evidence_invalid afterward. This is consistent with
the identified revision mismatch path, but the exact live revision pair has
not been independently read. Preserve the active installation and allow the
actual scheduled sleep/wake/reboot cycle. No forced reboot or simulated
calendar boundary is required.


## 69F-I286-B — exact marker-bound snapshot segment selection

The finite HLS snapshot contract previously selected the last four segments
before applying the visual challenge sequence floor. When exactly three of
those segments were post-challenge, an otherwise eligible snapshot could be
rejected because the fourth was pre-challenge. Select only the published
contiguous suffix strictly after the marker floor and within the currently
reported publication start, then retain the last three or four segments.
Reject a shorter suffix. Full original manifest integrity, current generation,
asset hashes, visual journal, marker-frame decoding, native geometry,
bounded job lifetime and independent restored kiosk proof remain required.
No old frames, longer media retention, additional viewer, retry expansion or
new release authority is introduced. TS and fMP4 selection and exact asset
reads are covered by regression tests. This fixes a demonstrated source
contract defect, not a confirmed cause of every historical failed job.


## 69F-I287 — actual machine order history in shared Releases browser UI

The automated runner must not depend on invented historical human orders.
Machine orders retain distinct authority. The exact current successful
installation, verified Server rollback/return and Local rollback/return
are independently revalidated with existing machine-install and
selected-reinstall verifiers. Three successful logical deployments form
one exact chain, including the verified recovery-retry link where present.
Both rollback documents carry validated machine authority and authenticated
closed physical outcomes. Only the selected client's ordinary history
presentation fields are exposed; no credentials, signed grants, or raw
approval documents leave the server.

The v3 OIDC browser read surface renders the shared production
ClientFlowOperationHistory component (ordinary Releases layout unchanged).
Actual Chromium opens and closes each details control, observes every
deployment/rollback ID, version, terminal outcome and Server/Local
source, and repeats after automatic refresh. It signs both exact HTTPS
response digests and the machine-history digest. The server requires the
same verified history on both reads, again inside finalization, and
independently when observing the persisted receipt. Earlier v1/v2
journals remain verifiable as supporting evidence only.

This completes the machine-order-history browser lane, not the complete
ordinary release-administration gate. The actual shared Control Room,
concurrent native RD/LS browser exercise and purpose-bound full functional
receipt remain outstanding. No human receipt is reclassified, no new
order authority is created, and all 33 promotion predicates are unchanged.
No physical PASS is inferred from this journal. Track integration in
#614 and final procedure in #613.


## 69F-I288 — purpose-bound shared Releases browser verification

The machine-authorized path remains distinct from the attended operator
receipt. The closed release projection must have complete client,
deployment, rollback and recovery inventories, no active order or pending
recovery, a verified history, and the exact installed client. Only aggregate
counts, the selected client, and the independently verified logical
install/Server/Local cycle history reach the machine browser.

The runner exercises shared Releases presentation components: catalog,
active inventory, fleet search, collapsed history, history pagination and
each actual operation's details. The second signed HTTPS read is
automatic and requires advancing authenticated status. v4 binds the stable
surface digest to both response digests and the same machine history.
Finalization and independent observation revalidate that surface. Earlier
v1-v3 receipts cannot satisfy the machine release gate. Receipts stay
immutable, one per exact surface, bounded to 32 per installation/boot/
runtime epoch; changed surfaces require fresh observation.

The release-administration gate now distinguishes the existing ordinary
human receipt from the reviewed machine exercise with exact v4 shared
presentation and both independently verified rollback/forward-reinstall
cycles. The machine route does not test a human login or initiate new
orders. The receipt alone is not a physical PASS or authorization. No
human receipt is reclassified. Other gates, ordinary superadmin
authorization and release permission remain unchanged. Actual live
observation, not CI or the existence of this code, determines PASS.


### 69F-I288-B — shared read-surface regression closure

CI run 49017442902 passed 5657 tests but failed the existing Python
source gate for event-driven operator history: the assertion still
expected ClientFlowDeploymentHistory to be directly mounted by
ClientFlowReleaseAdministration. The history is now mounted via the
shared ReleaseActionStatus and ReleaseHistoryAccordion components.
The source gate follows both actual consumers and retains the
bounded superadmin endpoint, on-demand client history, event-driven
realtime refresh and no periodic database reads. No test is skipped.

A second source-contract audit identified that the machine release
surface required an empty pending rollback inventory but did not
validate the accompanying rollback_queue before rendering it as verified.
The ordinary activeRollbackHistory path also validates queue completeness,
authorization=false, boolean delivery state, a positive safe-integer
observation timestamp and exact entries. The machine path now requires
the equivalent verified empty queue. Missing, incomplete, malformed or
nonempty queues are rejected; both valid delivery modes remain supported.
No authorization or raw queue contents are exported. Regression cases
cover the malformed and valid empty-queue variants. This does not claim
physical observation or complete ordinary-browser equivalence.


## 69F-I289-A — shared Control Room read presentation

Extract the actual ordinary diagnostic row/status dot and browser refresh
configuration field as pure shared components, preserving ordinary labels,
layout, copy controls and permission-controlled inputs. Share actual date,
uptime, network, version, fullscreen and critical-service presentation.
The scoped machine surface uses these production primitives rather than a
separate list of simulated green strings. Chromium compares visible row
values, diagnostic levels and the disabled numeric configuration input
against the two exact authenticated HTTPS projections. The selected
public fields include separate NTP enabled/synchronized, actual service
state, package counts and formatted timestamps. No private IP, MAC,
kiosk URL or arbitrary client data is exported to the machine runner.
No new database polling, login, order or configuration mutation is added.

This is a shared read-presentation implementation, not the complete
Control Room gate. The original full operator evidence additionally
requires actual network type/address/interface, kiosk URL and actual
current Livestream diagnostics. Those requirements remain in the
independent operator verifier; no PASS is awarded from the restricted
machine presentation. RD/LS concurrent playback and actual media
qualification remain independent. Regression checks retain the
ordinary rendering and read-only constraints.


### 69F-I289-B — complete failed-CI source-contract closure

CI 49019830385 failed five tests after the shared Control Room refactor:
two backend source contracts for browser-refresh configuration, frontend
fullscreen and independent global liveness source contracts, and the
repository-wide JSX binding guard for the injected copy component.
5668 Python tests and 602 frontend tests passed; PostgreSQL smoke and
Ubuntu 26.04 executable proofs passed. The source contracts now follow
the actual ordinary consumer and shared implementation. The single
kiosk/refresh desired-state write, authorization, allowed interval,
fullscreen values, independent network diagnostics and canonical online
authority remain unchanged. The injected copy component is explicitly
bound in the ordinary row implementation, with regression coverage
ensuring the restricted machine does not supply it. The global JSX
guard is unchanged. No test is skipped or replaced by a physical PASS.


## 69F-I290 — exact bounded Livestream snapshot delivery

Source audit: the marker-stage verifier hashes the real, generation-scoped
segments, then the agent claims and fetches them through separate HTTP
requests. Ordinary HLS publication may rotate those files between these
requests. This is a real race in the delivery contract; it is not evidence
that the three earlier unclaimed physical jobs failed for that reason.

The marker-stage transaction now collects exactly the selected immutable
media bytes while hashing them, applying the existing aggregate byte
bound before each read. A single process-local copy is eligible for
reads for at most 30 seconds (and never past the job deadline). Expired
bytes are discarded on the next cache access or existing qualification
tick; normal completion discards immediately. No disk or database
media storage, no increased ordinary HLS retention, and no new endpoint,
client capability, credential, or permission. The copy is tied to exact
job/generation/manifest/asset descriptors, accessible only through the
existing authenticated running-job asset boundary. Static assets remain
locked and individually verified. A new job cannot fall back to current
rotating files if its cache is unavailable. An expired READY copy closes
with a fixed diagnostic, and close/tick remove the copy. A process restart
fails closed; legacy staged jobs retain their existing exact-file
contract. The ordinary HLS reader and browser session are unchanged.

Regression cases exercise actual file deletion after staging, expiry,
wrong job/generation/descriptor, unlisted data, aggregate byte bounds,
single-cache admission, actual claim closure, the running-job asset
boundary with wrong credential/token/generation/geometry/viewer and
explicit stop, and legacy compatibility. This does not claim
physical marker playback, ordinary operator playback, concurrent RD/LS,
or a new PASS. The same independent compositor, decoded-frame, geometry,
cleanup and current installation verifiers remain mandatory.


## 69F-I291 — executable integration of the complete machine browser read path

All prior machine read contracts, the shared Releases presentation and
the shared Control Room diagnostics were covered by source/unit checks
but the exact production-built machine route and the actual live CDP
driver were not exercised together before deployment. This is now a
mandatory frontend CI step, using the existing pinned Node/Chromium
environment and the actual preceding production build, not a duplicate
React fixture or injected application state. The live runner and CI
execute the same browser interaction and response-digest implementation.
The live entry point still accepts no fixture configuration.

The synthetic test has a disposable browser profile, blocked external DNS,
deny-by-default CDP request interception, and a fresh synthetic Ed25519
key/lease. It serves only exact built static assets and the two signed
read responses; no user cookie, OIDC token, real client or order endpoint
is available. It verifies the actual frontend route and build identity,
manual first read, page-owned automatic second read after at least 20
seconds, actual visible diagnostic values and disabled configuration,
fleet search, both rollback sources and every history detail, the exact
response-byte digests and complete two-read inventory. It exercises
advanced status/inventory/configuration values on the second read and
rejects pending, wrong scope, stale status and wrong frontend commit.
No synthetic fixture can enter live receipt persistence or authorize
a release. No raw private client fields are added to the existing
restricted machine projection.

This is an executable pre-deployment integration contract, not a
physical acceptance or new PASS. The ordinary full Control Room evidence
still requires the exact private values and active Livestream diagnostic
state; ordinary concurrent native RD/LS remains separate. These
requirements are not reclassified or relaxed by this fixture.

## 69F-I291-B — MUI native refresh input contract

The first production-built Chromium CI run reached the signed read and
observed state, but returned a null rendered projection. Inspection found
that the shared browser refresh field still used legacy `inputProps`
while the repository uses MUI 9.4.0. Use `slotProps.htmlInput` to place
limits and the proof marker on the actual native input in both ordinary
configuration and the read-only machine surface. The source contract now
requires that slot; the executable DOM proof additionally requires a
visible, disabled number input with min=0, max=86400 and step=1. Missing
DOM fields now produce precise structural errors rather than an opaque
null; exact rendered values, response bytes, scope, history and timing
remain mandatory. This addresses an identified code defect, not a
confirmed successful browser rerun or a physical PASS.

## 69F-I291-C — bounded shared Chromium startup and failure isolation

CI run 49024936496 passed backend, PostgreSQL, Ubuntu, frontend lint and
production build, but the new browser step failed with an unhandled
DOMException TimeoutError and no stack location. The fixture had a direct
two-second fetch of the local debugger target list that could terminate
on the first transient timeout; the live driver had a separate polling
implementation. The exact origin of the observed timeout is not proven.
Both now use the same direct loopback HTTP probe, bounded to 15 seconds
overall, with per-request deadlines, no proxy/redirect, a response size
limit, and retries restricted to startup transport failures or absence
of the blank target. Malformed responses, HTTP errors and a dead process
fail closed. No signed read, interaction or evidence assertion is retried.
The CI fixture reports mode, connection stage, read count and fixture
errors on failure. Loopback regression tests cover transient timeout,
HTTP failure, exited process and missing-target deadline. All existing
browser, security, physical gate and calendar requirements remain.
New CI and physical qualification remain separate.

## 69F-I291-D — rejected read completion and negative browser proof

CI run 49025603948 proved the positive Chromium scenario (including
both actual signed reads, automatic refresh and full rendered history).
The following pending HTTP 409 scenario failed in network observation
after one fixture read; the prior log did not record the exact CDP
invalidation event. Inspection found a concrete contract mismatch:
the page returned immediately from a non-success fetch without consuming
its body, while the independent driver required loadingFinished.
Non-success bodies are now drained with a 16 KiB bound and never
retained or rendered; interrupted or oversized bodies fail closed.
A completed pending read must additionally prove pending DOM state,
no visible projection, disabled manual button and the exact finished
request inventory, with no new evidence accepted. CI covers first-read
409/429 and second-read 409, plus exact wrong-scope and stale-status
assertions rather than accepting arbitrary assertion errors. The driver
now reports the first network invalidation category, HTTP status and
safe failure flags without logging proofs or response data. Unit tests
cover rejected body completion, status policy, overflow and interruption.
The exact original CDP failure mechanism still requires CI verification;
the positive synthetic proof is not a physical PASS or release authority.

## 69F-I292 — current network and measured Status evidence

The existing ordinary Control Room proof matched the active network type,
interface and address in the real UI to the completed application read,
but the independent server comparator only checked connection status.
It now requires all three values to equal the authenticated current
Status payload, with no fallback to cached Client-row values. Missing,
blank, non-string, oversized or mismatched values fail closed. No IP,
interface, network type, URL or new private field is exported in the
machine browser projection, signed report or qualification evidence.
The ordinary browser's automatic refresh proof now requires both
measured diagnostics and client time to advance with presence, rather
than accepting a lightweight heartbeat as fresh telemetry. The real
Diagnostics DOM also has to match the observed formatted client time.
Regression tests cover private network projection mismatches, missing
and invalid values, and heartbeat-only or partial telemetry advancement.
This strengthens the existing ordinary-browser and independent server
proof together; it is not a new machine identity grant, actual RD/LS
concurrency, or a physical PASS. Existing scoped release and machine
browser contracts and all authorization boundaries remain unchanged.

## 69F-I294 — native RDP terminal result and cleanup boundary

Physical 1265 journal on 2026-12-13 (08:02 and 08:13 UTC) records
both attempts reaching actual exercise_complete and browser_retired,
then worker_failed, with the authenticated agent reporting browser_cleanup.
Both server orders have one independent transport receipt and zero
functional proofs. The exact failing cleanup operation is not recorded
by that version. Source audit identifies an independent protocol race:
the worker's binary uplink can write behind result, while the agent has
already left its binary relay and expects only browser_closed. Serialize
the last forwarded frame and terminal result under one uplink lock,
stop forwarding after result, and keep the sole wire reader alive for
exact stop even if the uplink completes normally. In-flight downlink
bytes before stop are not rendered after the completed exercise.
Premature disconnect, unexpected controls and failed exercise remain
fail closed. Add fixed result/stop/CDP/profile/relay/HTTP/ack milestones
without sensitive content. Browser retirement, profile and local server
cleanup and explicit root cleanup are still required; no synthetic PASS,
retry-limit change, protocol expansion or authorization change.
Regression tests cover concurrent binary/result ordering, late data,
normal post-result uplink completion and premature closure. The identified
race is not asserted to be the exclusive cause of the physical failures;
actual execution on a qualified successor is required. Calendar and
actual Livestream playback were independently PASS in the 08:14 UTC
1265 observation (27/33, 0 FAIL, 6 NOT_OBSERVED).

## 69F-I295 — ordinary browser viewer identity and transition evidence

The existing trusted ordinary runner checked completed heartbeat/leave URLs
but did not bind those requests to the actual desktop viewing period or
require the exact reason for retirement. The bounded in-memory CDP journal
now retains only the two allowlisted fields of exact viewer lifecycle POSTs,
not headers, login data, media capability response bodies or raw request
bodies. Warm hide/show must keep one viewer and observe both presence
transitions; hidden timeout must retire that viewer for the exact reason
and resume with a new lease under the original period. Absolute timeout must
retire the resumed viewer inside the original expiry bracket; the explicit
button must create a different root period and preserve the ordinary RD
viewer. Failed, malformed or ambiguous observations cannot certify these
steps. The runner still requires actual advancing presented video frames,
server correlation, authenticated Control Room and Releases, signed receipt,
and all existing independent physical gates. No protocol, timeout, UI layout,
release authority or PASS criteria are relaxed. New regression coverage
exercises the full sequence and rejects mismatched identity, wrong reason,
missing/failed completion and overflow. This is not a physical PASS.

## 69F-I296 — Control Room tab freshness and automatic read deadline

Source review found that the ordinary live runner waits at most 18s for a
new read while stable Control Room reconciliation is 60s. In addition,
selecting a data tab did not wake the parent hot-read loop. Reuse the
existing visible poll's wake/one-follow-up latch on explicit data-tab
selection, never a parallel fetch, timer, hidden request or calendar action.
The ordinary runner's per-tab budget is bounded at 25s, and automatic
measured refresh has one shared 70s deadline, not nested 18s waits. The
existing exact same-boot advancing measured status and DOM comparison remain
mandatory; no manual refresh is used to prove automatic refresh. Regression
contracts exercise coalescing, hidden scope, route wiring and timeout budget.
No change to the 5s/60s reconciliation or 100-client fleet polling policy.
The 08:23 UTC keyless workflow 49086790291 recorded a genuine scoped read
journal (JOURNAL_VERIFIED_NOT_QUALIFIED); it is not an ordinary receipt or
an extra PASS. The third RD attempt on 1265 exhausted its retry budget at
08:26 UTC; normal kiosk restoration was confirmed physically by the user.
The observed count remains 27/33; current installation is preserved.

## 69F-I297 — ordinary browser cookie transport and integrated preflight

The production API configuration keeps ordinary data GETs on the direct API
origin but deliberately performs login/refresh through the frontend's
same-origin /api/auth rewrite. The access cookie is HttpOnly, host-only,
and path /. The ordinary runner's three evidence requests previously used
the direct API origin without the application's in-memory Authorization
header. This cannot reliably carry the frontend cookie. Use the existing
same-origin /api compatibility rewrite for only checkpoint, historical
receipt inventory and the single signed evidence POST, with same-origin
fetch mode/credentials and no redirects. Do not read, forward or copy a
credential or alter authentication. The write guard still blocks both
origins and admits exactly one armed POST, now only at the frontend origin
and exact client receipt path. Production data observation remains pinned
to the direct API origin. Regression coverage includes different origins,
foreign/wrong paths and unarmed/repeated writes. The actual configured
rewrite and authenticated browser execution must be verified live; source
and CI are not physical proof.

## 69F-I308 — trusted ordinary browser admission and checkpoint lifecycle

I307 source CI 49097246900, PostgreSQL 49097246874 and Chrome maintenance
49097246854 passed on 6d80fd07. The latest live Render observation remains
27/33 on main dc529172, release 1265; RD attempts are exhausted for that
installation. The existing scoped OIDC exercise remains non-authorizing.

Before this change an ordinary runner with a different private key could
finish the entire browser exercise before signature rejection at receipt
submission. The authenticated historical read now supplies only a SHA256
fingerprint of the currently configured public runner key and the backend
commit, after the active non-impersonated ordinary session and selected
client have been revalidated. A key change during that read fails closed.
The runner compares both values before recovering history or creating any
ordinary viewing sessions. No credential, new route or permission is
introduced; the existing signed receipt verification remains mandatory.
Only HTTP 409 with absent current evidence is retryable at checkpoints;
auth failures, throttling and unavailable trust fail closed. Baseline
requires no ordinary RD; first/second overlap require actual journalled
relay and advancing same-generation publication; final requires the same
actual relay, not a pending control session. Source and mounted HTTP
regressions cover wrong/missing/changed trust, runtime and relay identity.

The existing separate workstation key and ordinary real login are still
necessary to observe the ordinary operator UI. Scoped OIDC machine reads
are not interchangeable with that proof. Provision and verify the existing
key once using the documented I247 procedure, not a new account/role or
an authentication exception. This patch cannot establish a live ordinary
receipt without the authorized workstation and actual installed successor.
The machine release surface, three independent RD gates, ordinary
concurrency and Control Room must be verified on the exact next live
runtime; no physical gate change, release authority, deployment or PASS
is claimed by this commit.

## 69F-I308-B — retain actual HTTP response headers in ASGI tests

I308 CI 49098451322 backend job 151030813516 failed all eight
historical admission scenarios (5732 passed, 2 skipped); each failed
only because the existing dependency-free ASGI response wrapper had
no headers attribute. HTTP status and actor-scoping assertions before
that access succeeded. Frontend, all four Ubuntu jobs, PostgreSQL and
Chrome maintenance were green. Preserve every admission assertion;
carry the actual ASGI response.start header list into Starlette's
case-insensitive Headers, preserving duplicate values. Add a mounted
HTTP fixture proving success headers, case-insensitive lookup, duplicate
preservation and absence on denial. A local isolated FastAPI/ASGI
reproduction passed these four checks; the complete repository suite
still requires replacement CI. No production code, gate, authorization,
release, Render or client change in this repair.

## 69F-I310 — canonical login and process isolation; explicit unattended boundary

I309 CI 49099837831, PostgreSQL 49099837834 and Chrome maintenance
49099837829 were successful on 00ea230e (5743 Python passed, 2 skipped,
20 subtests). Render at 10:48:48 UTC still reports 27/33 on main
dc529172, release 1265, manual_key=missing, partial_verified_in_scope=1.
This is not a new source-CI defect.

Before I310 the headed operator runner accepted arbitrary HTTPS origins,
verified the frontend only after ordinary login, and passed the parent
environment to Chrome except for the private signer path. Require the
canonical display.planiq.dk and api.display.planiq.dk origins, matching
reviewed frontend/backend SHA, a bounded positive client identifier and
a dedicated non-root workstation account for either trusted or diagnostic
execution. Verify public frontend release metadata without credentials,
redirects or cached reads before launching Chrome; keep the existing
actual browser verification and authenticated server admission. Restrict
Chrome to the explicit graphical session environment allowlist, with no
runner secrets, token variables or arbitrary dynamic-loader settings.
Require the canonical origin during normal login. These are source trust
boundary corrections, not proof of workstation configuration, successful
normal login, physical pixels or a signed live receipt.

### Permanent unattended architecture decision

The existing canonical OIDC lease is only a two-read administration scope
and must not become a generic ordinary superadministrator bearer token.
The three RD functional gates already have a separate authenticated
client worker, real native relay, fixed challenge/input and verified
cleanup. The I294 correction must be verified on the actual successor;
no additional arbitrary ordinary RD authorization is necessary for these
three gates. The Releases gate has the independently verified shared
v4 surface and two actual rollback-return cycles, not a human receipt.

Two remaining gates (ordinary Control Room and concurrent RD/LS tab
lifecycle) require the existing trusted ordinary receipt, including
actual private Network and configuration values, visible production
components, real ordinary RD relay and independently verified
publication and viewer identity/timing. The keyless read-only surface
cannot establish these predicates. A permanent unattended equivalent
must be reviewed as a distinct, purpose-bound physical execution
contract: selected approved exercise client, exact installation/boot/
runtime, authenticated domain credential and short-lived dedicated
machine session, fixed non-arbitrary input and read-only component
adapter, independently correlated RD/HLS server journals and mandatory
cleanup. Actual private render observations must stay inside the
authorized local execution boundary; GitHub-hosted read leases must not
receive private network or kiosk values. No ordinary principal, generic
API capability, release/power/configuration order, arbitrary selector
or persistent superadministrator credential. Require actual production
rendering and real tab events including 30s/180s and restart, not a
fixture or a widened predicate. Current code does not implement that
complete producer; changing the ordinary-proof definition or expanding
machine authority requires explicit review rather than silently making
the scoped existing journal sufficient.

The existing I247 attended engineering procedure remains a supported
fallback for actual source-bound verification and is distinct from
ordinary release acceptance. Do not treat it as the final unattended
feature. No key is created, no Render setting or deployment changed,
no physical attempt reset, and no new gate PASS is claimed by I310.

## 69F-I311 — local-only Control Room presentation execution slice

I310 workflows 49100784098, 49100784100 and 49100784097 passed on
310c66cd. Render at 10:54:58 UTC still observed the installed 1265 on
dc529172: 27 PASS/0 FAIL/6 NOT_OBSERVED. No source result has yet become
a physical successor result.

The ordinary network rows and kiosk URL input now use shared presentation
primitives also used by a separately built, non-public local qualification
entry. The existing public OIDC read retains its exact restricted schema;
it rejects private values. Local-only schema separately admits the three
private network values and configured kiosk URL, with exact epoch, client,
release/runtime and fresh measured public status, no authorization flags.
The local view only runs at its exact localhost path, makes at most two
bounded, credential-free reads on that origin, renders the actual shared
read-only controls, and requires visible timer-driven refresh with advancing
same-epoch telemetry. It does not report raw data, export pixels or issue
orders. The new isolated real Chromium CI test uses synthetic loopback
data, verifies actual private field DOM values and shared public rows,
disabled native inputs, two automatic-timer-bounded reads and stale
second-read rejection. The normal public build and current native RDP
archive/wire remain separate; no protocol change for older clients.

This is a concrete local rendering component and executable CI contract,
not the complete unattended producer. The local view has no live transport
or journal authority yet. A separately reviewed exact client/domain-owned
job must supply the actual independently verified live projection to its
private loopback server and correlate browser observation/cleanup with the
server journal; the present code does not do that. The actual live
Livestream diagnostics generation and concurrent native RD/LS with real
tab events, 30s/180s and restart also remain required. Do not reclassify
the synthetic fixture, expose the private fields on the hosted OIDC route,
or change any gate until the independent authenticated producers exist.
No change to the 33-gate consumer, release authority, client, deployment,
retry bounds or physical PASS.

## 69F-I311-B — preserve the kiosk URL source regression after extraction

I311 CI 49101734522 frontend job 151041186038 reported 626 passed,
1 failed, 0 skipped. The sole observed frontend failure was
`clientflowReadinessUiContract.test.mjs`: it still expected the unchanged
HTTPS helper copy inside ClientDetailsInfoSection after extraction into
ControlRoomReadPrimitives.KioskUrlField. The existing hostname
normalization assertion remains in the ordinary form source; follow the
actual shared component for the helper copy and additionally verify the
ordinary field value/change/permission binding, native label, disabled
state, loopback HTTP restriction copy and read-only copy. All seven
focused source assertions were checked against the exact pinned source
before publishing. No production code, runtime contract or gate changes.
The original frontend job stopped before the new Chromium integration;
the backend was still running when inspected. Complete replacement CI,
including the mandatory local Control Room Chromium fixture, is pending.

## 69F-I312 — authenticated selected-client Control Room transport

I311-B workflows 49102026609, 49102026599 and 49102026601 all passed,
including 627 frontend tests and actual separate Chromium fixture. Render
11:07:16 UTC still reports 27/33 on main dc529172, release 1265.

The normal Status agent's measured durable checkpoint interval is 60s
(not its 15s presence ping). Keep the local view's 20s timer, but allow
only explicitly pending second reads to wait for advancing measured
telemetry, bounded by 90s and 16 attempts; invalid or denied responses
still fail closed. No ordinary UI or public OIDC refresh change.

Add a separate Status-domain-authenticated, exact reviewed client read
endpoint. It is dormant until the installed client reports the specific
local browser capability. Each call verifies the actual live reviewed
scope and current credential again in the existing production transaction
and client lock. The private projection is constructed from the same
independently compared ordinary hot read, never the hosted OIDC surface.
The exact local epoch includes the Status credential/version and desired
configuration revision. Server issues a random one-use lease, stores
only its digest and content-free timestamps, allows at most three
attempts per epoch with cooldown and a 180s deadline, then records only
an advancing measured read pair in a separate audit journal. No raw
private projection, human principal, browser PASS or deployment authority
is persisted. The local browser never receives an agent bearer token.
Client-side transport adapter uses the existing Status domain credential
and exact HTTPS backend with redirects denied; no automatic invocation
until the isolated live browser worker and cleanup protocol are connected.

This is the transport and read-pair journal, NOT the browser proof journal:
the next slice must bind actual worker/DOM results and cleanup to this
exact lease, add the capability only when that worker is installed and
verified, and independently observe live media diagnostics. Concurrent
RD/LS still requires its own real browser exercise. The existing 33-gate
consumer is unchanged; no gate PASS is derived from these reads.

## 69F-I313-A — correct I312 CI and deliver exact private browser assets

I312 CI 49102842174 backend job 151044666921 stopped at Ruff F401,
unused datetime.timezone. Frontend and all four Ubuntu jobs, PostgreSQL
and Chrome maintenance passed. Remove only the unused import; actual
backend tests were not reached. In the reviewed live_scope context,
convert local Denied to HTTP 403 inside the context so its existing
ValueError-to-Pending mapping cannot cause retries of a rejected lease.

The previously synthetic-only local Chromium entry now has a shared
separate build function used by both the actual Chromium CI fixture and
the backend image build. Package only the exact local HTML and bounded
JS/CSS assets in a deterministic USTAR archive, with no extraction,
absolute paths, symlinks, credentials or public frontend mount.
The backend serves the root-owned immutable image archive only to the
current Status credential and an unexpired, incomplete selected-client
read lease in the exact reviewed scope; client adapter rejects redirects,
foreign runtime, oversized, malformed or digest-mismatched packages.
The asset read is non-authorizing and does not change the read journal.
Add mounted HTTP and bounded archive regressions, build/package CI and
checksums. The existing native RDP archive and ordinary frontend remain
separate. No capability advertisement, worker process launch, browser
DOM/cleanup proof, release operation or gate consumer change yet.
The isolated worker and independent authenticated browser result remain
the next required integration; no physical PASS claimed. Complete new
CI is required.

## 69F-I313-B — mounted HTTP regression and isolated actual worker core

I313-A CI 49103337835 backend job 151046223887 completed 5761 passed,
6 failed, 2 skipped, 20 subtests. All six failed before route execution:
the existing ASGI test client's post method accepts json, not json_body.
Use its actual signature and retain every authorization scenario.
Frontend, all four Ubuntu jobs, PostgreSQL and Chrome maintenance passed.

Build a separate fixed self-contained DOM observer from the same
presentation functions. The observer is not a script of the page and is
never served by the worker's HTTP server. The isolated CDP world compares
the independently supplied exact projection to unique actual DOM rows,
status levels, private network fields and disabled native inputs; only a
boolean leaves the evaluation. The archive requires that fixed observer
and the actual React application. The existing real Chromium integration
also exercises the isolated observer, including rejection of a wrong
private value.

Add the credential-free Python worker core: one fresh trusted non-root
Chrome, fixed local document, bounded in-memory loopback server, exact
first and second projections, monotonic read budget, actual CDP checks
for both renders, advancing pair validation, and verified CDP/process/
profile/HTTP retirement before returning content-free supporting results.
The second projection is provided by an asynchronous bounded caller
adapter; no URL, bearer, lease or user authority goes to Chrome.
Production sandbox/namespace and service invocation are intentionally
not yet wired. CI adds an actual Chromium execution of the worker core
with synthetic projections from the separately built archive. It is not
a physical gate proof. No capability advertisement or 33-gate consumer
change. The next integration must connect the existing agent transport
to this worker over a dedicated authenticated local socket, install and
enable the isolated service through the reviewed release lifecycle, and
bind the result/retirement to the server journal before any gate can
consume it. Composite RD/LS actual exercise remains outstanding.

## 69F-I313-C — connect worker, local socket, Status scheduling and server receipt

I313-B is fully green on d73508bf: CI 49104194369, PostgreSQL
49104194373 and Chrome maintenance 49104194411; 5769 Python passed,
2 skipped, 20 subtests, 628 frontend passed. Both actual Chromium
fixtures completed, including LOCAL_CONTROL_ROOM_REAL_WORKER=PASS
(synthetic only). Render 11:31:59 UTC remains main dc529172, 1265,
27/33 and no promotion authority.

Install a dedicated no-login Control Room browser service and root-owned
Status-group socket through the ordinary release payload/target and
health contract; worker has PrivateNetwork, no domain credentials,
no host state/home/devices, bounded resources, and service cgroup cleanup.
The Status agent advertises capability only with the installed trusted
socket and trusted Chrome; after a successful durable Status checkpoint
it can schedule one nonblocking job at most every 480s, preserving the
normal 15s heartbeat/60s measured checkpoint. Server remains authoritative
for selected exact reviewed scope, lease and three-attempt budget. The
agent alone fetches authenticated projections and exact archive. The
local bounded wire has fixed message types, UID checks, private data
without bearer or lease, and exact result/EOF before the agent submits
a supporting result. No new human identity or generic remote authority.
The existing real worker Chromium CI proof now traverses the actual
agent/worker wire over an isolated socket pair, including pending refresh
and retirement. No production sandbox override.

Server result route rechecks the Status credential and exact current
scope under the existing lock, verifies one completed advancing read
pair, unexpired lease, exact image asset digest, strict content-free
result, and rejects duplicate receipt. Journal contains no private
values or raw lease. It is supporting evidence, NOT an independent
physical or browser gate: server corroborates its own read chronology
and assets, not a human ordinary session or raw pixels. No 33-gate
consumer change. The previous completed-read-pair limit is retained;
a failed post-read browser attempt does not automatically clear it.
Live installation/activation, actual media diagnostics, full
independent gate admission and combined RD/LS tab exercise still
require integration and physical successor evidence. New CI not yet
verified.

## 69F-I314-A — exact media diagnostics in the local Control Room producer

I313-C green: CI 49105018050, PostgreSQL 49105018048, Chrome maintenance
49105018053 on 93bc261e. Render 11:44:22 UTC still observes 27/33 on
release 1265 and main dc529172. No physical successor yet.

Extract the existing ordinary Livestream diagnostics read projection without
changing its endpoint authorization or normal behavior. The private local
producer now requires the same rendered diagnostic values independently
corroborated by authenticated current generation/producer/uploader and
server-accepted manifest progress. The v2 local contract binds fresh upload,
manifest and agent times, same generation and advancing sequence across
both measured reads. The browser and fixed isolated DOM observer use the
same media presentation helper as the ordinary UI. Worker archive remains
credential-free, no private media content or viewer start is introduced.
Journal read-pair metadata retains only generation binding and chronology.
Add positive and negative regression coverage and update both real Chromium
fixtures. No hosted public schema change or gate predicate relaxation.

Important: a running generation must actually exist throughout the local
read pair. The read-only Status worker cannot start one and does not prove
concurrent playback or tab timing. Coordinated RD/LS execution and final
independent gate admission are still outstanding; no merge or physical PASS
is claimed. New complete CI remains pending. The 130-file draft must receive
final cumulative integration review before merge, followed by main CI and
one authorized physical successor cycle.

## 69F-I314-B — exact projection receipts and durable independent revalidation

I314-A CI 49105969951, PostgreSQL 49105969939 and Chrome maintenance
49105969930 completed success on cd9c4d1a. Render 11:50:35 UTC remains
27/33 on main dc529172, 1265. The scheduled qualification task completed
without changing HEAD before I314-B work began.

Bind each server-owned read journal entry to the SHA256 of the entire
exact canonical projection. The credential-free worker calculates both
projection digests only after actual DOM comparison, advancing pair and
cleanup; the Status agent cross-checks the exact data it delivered, and
the authenticated server result verifies both hashes against the original
read pair and exact browser package. The v3 local epoch separates the
strengthened receipt contract; no previous weaker receipt is reclassified.
No raw projection or lease is retained in the journal. Both existing
browser results still explicitly disclaim gate and release authority.

A completed read pair followed by a failed browser or lost receipt no
longer permanently blocks the epoch. A new read is allowed only after the
original full 180s deadline plus 300s cooldown, within the same three
attempt budget, and only absent any accepted worker receipt. No reset.
Historical journal validation independently enforces chronology/cooldown.
Result submission no longer requires starting another live generation
once both exact measured reads have completed. Read-only observation
reconstructs the current installation/credential/configuration epoch,
revalidates the durable result, both read rows, exact asset and actual
server generation history after it has stopped. The Control Room gate
can expose this as supporting evidence, not a PASS branch. The current
ordinary receipt predicate remains unchanged; no fabricated equivalence.

Outstanding: implement the coordinated real RD/live browser session and
schedule the local Control Room read pair inside its verified running
window, actual short/long visibility and 180s/restart, independently
corroborated gate admission, final cumulative review. No worker was
physically executed here; no merge/deployment or new physical PASS.

## 69F-I315-A — dedicated live machine viewer lane

I314-B workflows 49106762308, 49106762309 and 49106762288 all completed
success on b26790de. Render 12:03:00 UTC still observes 27/33 on main
dc529172, release 1265.

Create an internal server-side viewer lane for the actual native machine
relay, after its independently recorded bidirectional transport and
the existing decoded Livestream marker proof. No ordinary principal or
public media capability is minted. Admission requires the exact live
relay/credential, the reviewed installed RD and Livestream bindings,
quiescent release authority, absence of the isolated marker job, no
ordinary viewer and no active generation. It uses the actual production
v3 desktop viewer heartbeat/leave and expiry functions with a distinct
machine principal derived from the exact session. Bound the lane to the
existing native order deadline, two viewing roots, three total leases,
and bounded server-only transition history. A warm tab retains its ID,
hidden retirement permits only a new child in the original viewing
period, absolute retirement permits only one fresh root. An explicit
stop or foreign viewer fences new reads and heartbeats; cleanup retires
only the lane's own leases and does not issue an explicit stop or touch
another viewer. Reserve the three journal event names against public
event submission. A scoped live HLS read serves only the exact current
generation's validated manifest and namespaced bounded files, never a
snapshot substitute, arbitrary path or exported capability. All calls
are internal; no public endpoint or automatic capture starts in this
slice.

The server journal can independently corroborate actual viewer sequence
and chronology (short hidden/visible, long hidden retirement and resume,
absolute retirement, new root and cleanup). This is not a browser tab,
decoded frame or concurrency PASS. The separate browser/agent wire,
actual CDP tab exercise and scheduling of the local Control Room job
within this lane still need integration. The existing independent RD
functional input challenge remains unchanged. This lane must not be
activated for the old worker. Add lifecycle and malformed trace tests
and protect the server journal. No changes to the 33 gate predicates,
no physical PASS, no merge or deployment. Complete new CI required.

## 69F-I315-B — actual coordinated Livestream browser surface and timing fixture

I315-A is fully green on 1741cb32: CI 49108101502, PostgreSQL
49108101473 and Chrome maintenance 49108101535. Render 12:15:20 UTC
still observes 27/33 on main dc529172, release 1265.

Add the dedicated, non-public local-only Livestream entry to the exact
native browser build and archive. It reuses the actual desktop viewing
hook, one-use viewer lease, Hls.js reserve and visibility recovery,
decoded frame observer, retained native-aspect frame and existing
Restart overlay. Browser requests are restricted to the fixed
credential-free local viewer adapter and exact v3 viewer media path.
The adapter returns only the exact viewer ID and current generation.
No direct backend URL, bearer, ordinary session, arbitrary source,
new browser privilege or PASS. No separate timers approximating the
production 30s and 180s model.

Mandatory CI uses the real built entry, actual Chromium, two real tabs,
an independently recorded local viewer request journal and a rolling
HLS playlist from FFmpeg-generated synthetic moving media. It verifies
advancing presented frames, warm switch without changing viewer,
long hidden retirement and fresh child in the original root, the
absolute unscaled 180s viewing boundary, frozen last frame, actual
restart button click and a new root. Synthetic HTTP fixture only:
the other tab is intentionally not an RDP session, and no physical,
concurrent RD, production network or server authorization is claimed.
The isolated RDP startup fixture continues to exercise the exact
same combined archive.

The production adapter is not yet attached to the worker or agent.
The existing functional worker closes the relay shortly after its
physical input challenge; a coordinated exercise must explicitly
own the longer relay and independently preserve root lease cleanup.
Connect bounded local requests to the reviewed server viewer lane,
coordinate the Status read window and verify the actual real RD
session before admitting the final gates. No activation of a partial
producer, gate changes, merge, deployment or new physical PASS.

## I331–I335 — integrated source and remaining trust boundary
I315-C2 through C9 are merged via #615 (b043d8e6); the prior I315-B unfinished adapter description above is historical. Combined actual coordinated worker is source-tested; 1266's three attempts reached a mapped GTK surface but the pixel challenge failed. #622 (603b4c40) adds a distinct seed-bound intermediate armed marker exposed only by a valid local neutral press/release, independently observed at unchanged geometry before pointer motion; disarm restores the initial marker. Preserve all phase, gesture, deadline and root cleanup contracts. This addresses an evidence defect; not proof of physical root cause or PASS.

Use existing dedicated workstation provisioning script `frontend/scripts/provisionLiveOperatorSigningKey.mjs` with create/show and an absolute protected key path; non-root account, private account-owned 0700 directory and single-link 0600 key file. Do not send private key or credentials to GitHub, Render or chat. Only reviewed public key belongs in CLIENTFLOW_OPERATOR_BROWSER_PUBLIC_KEY; use CLIENTFLOW_OPERATOR_BROWSER_SIGNING_KEY_FILE locally. Confirm actual deployed frontend/backend identities and current installed release before ordinary attended runner invocation, and use only normal non-impersonated superadministrator login. Provisioning/configuration and actual qualification are separate reviewed engineering actions. No key created or environment changed by I335.

The v3 ordinary signed receipt requires actual current ordinary RD/LS lifecycle, rendered values/refresh and four server MAC observations. Keyless scoped OIDC v4 machine Releases read proof cannot impersonate a human or satisfy ordinary private surface predicates. The current isolated coordinated worker and machine Control Room support results have their own narrow authority; evaluate exact accepted receipt predicates, not aggregate traffic or source CI. Latest 1266 ordinary key admission remains missing in documented checkpoint. Candidate 1267 must be independently verified after authorized installation. No duplicate producer, new gate, manual acceptance UI or release authority.

## 69F-I414 — final two gate scheduling and diagnostics

The 2026-12-18 I413 qualification observed 31/33, zero FAIL, with
`browser_release_administration` and
`livestream_actual_frames_and_proportions` not observed. The signed
ordinary browser receipt was valid but only the historical update
locator existed; both human rollback locators were absent. This does
not invalidate the independently verified physical machine rollback
cycles, nor authorize reconstructing historical human orders.

The scheduled machine workflow's first signed application read returned
200; its automatic second read returned 409, immediately before the
next durable full status submission. The fixed 20 s minimum was shorter
than the client's existing 60 s durable status checkpoint. The isolated
page now schedules its single automatic read from the first authenticated
server sample/status timestamps, with the original 20 s minimum and a
bounded 70 s checkpoint-plus-publication window. The existing two-read
lease, advanced durable status predicate, stable surface/history digests,
visibility, signature, and final independent observation are unchanged.
No extra requests or browser session credentials are introduced.

All three current-runtime HLS jobs in I414-B terminated before the
visual marker was bound, before geometry or snapshot evidence, and
without a browser claim. The final job had actual HLS media publication
but expired without a visual marker. The previous visual tick shared
the release inventory loop, including the bounded external CI observer.
A committed unbound WAITING job now signals a separate visual
coordinator task. Its idle 60 s cadence and existing shared graphical
lock, viewer exclusivity, credential, release/boot identity, budgets,
claim, visual/geometry and immutable media contracts remain. No attempt
counter or prior journal is reset. A fixed, content-free phase identifies
marker admission or media precondition denial; the machine browser's
pending phase is emitted through the serving logger.

No historical receipt is fabricated, gate weakened, or physical PASS
claimed. The exact deployed runtime continues to bind all live proofs;
a later authorized deployment requires ordinary observation of that
new runtime. Release 1267 and its existing closed authority are unchanged.

### 69F-I416: native RDP fullscreen focus handoff

The 2026-12-18 release-1267 journal contained one complete functional RDP
exercise and nine failures at `input_pointer_armed_pixels /
marker_nonuniform_mismatch`, on one boot with no relevant graphical-package
changes. Six failures preceded the I414 deployment. The I416-C isolated
physical-host Chrome fixture delivered trusted, correctly positioned
pointer-down/up events in 12/12 trials. The four original and four
no-final-clip trials had an unfocused iframe and canvas on pointer-down
and focused on pointer-up; explicit focus was present throughout all four
intervention trials. This identifies a concrete browser focus precondition,
not conclusive attribution of the downstream GTK/RDP marker mismatch.

Only the admitted machine qualification entry restores focus after exiting
its own fullscreen panel. The controller checks the same visible local
document, iframe and ready canvas before focusing without scrolling, and
reconciles at most two animation frames against that same identity. A
replacement, unrelated fullscreen, hidden document or cleanup cancels the
operation. It dispatches no input and does not change ordinary operator
RD, FreeRDP assets, installed worker, gesture or pixel requirements,
attempt limits, timeouts, admission, receipts or release authority.

The existing frontend CI runs the unit contract and a real Chromium
loopback regression using the same CDP fullscreen, clipped observation
and mouse sequence against an explicit synthetic canvas. The corrected
fixture must receive a focused, trusted, centered down/up pair in 4/4
trials; the original sequence is reported as a control. Neither the
fixture nor CI grants physical qualification. After separately approved
merge, green main CI and deployment, the actual release-1267 worker must
still independently complete the unchanged GTK challenge and coordinated
live proofs on the new runtime. Do not copy previous-runtime evidence
or reset attempts; I364 remains in force.

## I497 — ordinary checkpoint failure isolation and bounded overlap

Observed on the 1.4.19 / sequence 1269 test installation (Viborg1, 2026-12-21):
I494 completed ordinary login, a stable fitted 2560×1080 RDP canvas and an
actual 27.101–27.185 second bounded hidden interval. The last checkpoint
returned HTTP 409 three times before browser retirement. I495 independently
confirmed a single ordinary RDP session with a valid one-hour lease and a
transport observation, closed only when the browser disconnected. I496
confirmed all seven current runtime checks, both credential bindings, the
shared installation epoch, both server projections and the historical
transport receipt against the current identity. Those later reads cannot
reconstruct the failed request's live relay/snapshot. They do not prove the
historical cause and do not award a gate: 28/33 remained the authoritative
qualification result.

The ordinary checkpoint GET retains its original authorization, read-only
repeatable-read isolation, DB timeouts, rate limit, live relay checks before
and after the snapshot, signature/envelope and generic HTTP 409 response.
A request-local trace records a fixed phase, a fixed reason code and elapsed
milliseconds on denial. It distinguishes missing/changed relay channels and
credentials, installation/binding/projection/transport/media checks, snapshot
setup/cleanup and seal failures. Only known SQLSTATE classifications are
logged; arbitrary messages, exception details, identity, challenge, SQL and
payloads never enter the trace or the public response. A pending optional
media sample remains optional for a final checkpoint; both overlap
checkpoints still require actual matching progressing media.

The attended runner incorporates the verified I492/I494 exact token POST
observation (canonical frontend proxy or API only), one normal auth boot
reload requiring a new completed authenticated GET, stable same-document
canvas geometry matching fresh reported dimensions, and conservative measured
27–30 second tab switch. No login/session token body is read. It also labels
each checkpoint attempt with a fixed outcome and time, and observes the
System panel's existing measured automatic refresh during the remaining
absolute-viewing interval after the long-hidden resume. The Livestream and
System sections are siblings in the same page. Absolute expiry is still
sampled on the visible page using the original navigation/heartbeat time
bracket, actual retirement and frozen-frame canvas. Both independent bounded
observations must finish before the real restart click, and either failure
prevents signature submission. Afterwards the same RD document and real
restarted playback, all remaining rendered Control Room reads, and the same
four independently sealed checkpoints are still required. This overlaps
waiting rather than shortening the required 180 seconds or asserting a
particular improvement on the live workstation.

Physical RD failure review: the existing machine exercise already demands
the original marker plus a fresh independent pointer-position band in one
compositor image; it does not issue the neutral click until right/center
motion is proved. `pointer_marker_mismatch` does not identify whether the
presentation is stale or the pointer delivery failed. `geometry_before_source`
rejects a canvas whose source dimensions do not match the independently
bound display dimensions, prior to capturing pixels. The regression matrix
now explicitly proves before/after source mismatch and missing pointer
evidence fail closed without an extra input event. No physical input,
geometry tolerance, attempt budget, kiosk code, client bundle, release
ledger or release authorization is modified. The older diverged #627 branch
is not merged or cherry-picked wholesale. No new physical attempt, release,
merge or deployment is implied by this source review or its tests.
