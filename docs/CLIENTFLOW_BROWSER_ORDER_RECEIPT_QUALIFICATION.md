# 69F-I62K — Browser order and receipt qualification

The real React update and rollback panels are exercised in disposable
Chromium with a loopback-only synthetic API. Exact request payloads,
organization scope, target, source, revision, confirmation and unique
request ID are checked. Synthetic committed responses intentionally have
a mismatched receipt identity; only a subsequent read of the exact
receipt can resolve the result. The fixture requires one update POST and
one POST per selected server/local rollback, with no automatic repost.
Receipt locators must clear only after verification.

Rollback review also now invalidates its inventory, target, password and
confirmation whenever verified live status is lost, even with an unchanged
client and policy revision. Previously the stale review could remain
populated after status returned. Existing pending order locators are not
deleted by this review reset; the existing read-only reconciliation owns them.

The fixture cannot contact Render or Viborg1 and cannot grant installation,
rollback or promotion authority. This is executable synthetic browser
regression, not live browser or physical acceptance. No backend schema,
release policy or production data is changed.


## 69F-I233 — executable desktop session and Control Room browser regression

Extend the same isolated Chromium suite, keeping all existing release
order/receipt assertions. Exercise the actual desktop React session hook,
in-memory decoded-media frame capture and restart overlay at the 29/30 s
and 179/180 s boundaries using a test-only injected wall clock
and synthetic visibility events. These are deliberately not claims about
real browser tab visibility or concurrent live RD. Headless/remote CDP
tab activation did not yield visibility events in the local probe.
Verify the actual rendered Control Room information panels under the
normal AuthProvider and synthetic auth/me, exact bounded read-only
fixture routes, current and stale update inventory, network transitions,
configuration draft preservation/reset and generation-bound diagnostics.
Unexpected routes, mutations and browser exceptions fail CI. The
existing synthetic release administration suite still verifies exact
orders, receipts and the closed policy. No production code, credential,
client, power/configuration state or qualification gate is modified.


## 69F-I234 — boundary regression and live evidence separation

The desktop timeout preserves the last successfully decoded native aspect
ratio rather than reverting to reported display metadata after teardown.
The canvas remains bounded and local. Test the actual 29/30 and 179/180
second boundaries, including absolute expiry during a hidden interval.
The server release administration projection is now observed within the
existing read-only qualification transaction, at most once per fleet
observation. Compare the exact closed policy, current installed version and
post-installation report time; export content-free support only. No
superadmin session is created or impersonated. The browser gate remains
NOT_OBSERVED even on matching projection. Live browser UI, real tab
visibility and simultaneous RD still need an independently reviewed
authenticated producer. Do not equate synthetic UI regressions, ordinary
viewer heartbeats or separate physical RD/LS proofs with that producer.


## 69F-I411 — ordinary operator overlap journal reliability (draft)

The 2026-12-18 I411-K audit of Viborg1, installed release 1267, deployed
main fa7cd6f0b5b71954ec3589c7898494d2b7455eaa, found an ordinary RD session
and an error-free HLS generation overlapping for 40.4 seconds. The
backend logged 69 browser-to-agent and 93 agent-to-browser frames,
but the exact RD journal contained zero native transport proofs.
The browser stopped at server_first_overlap. This is a missing server
receipt, not evidence that the physical overlap gate passed. No historical
exception reason was logged; its exact cause is not established.

The old observer marked the attempt before authorization and a single
persistence attempt, silently losing all subsequent opportunities after
a transient rejection. It also timestamped observation before acquiring a
consistent database snapshot, while fresh-domain evidence denies future
timestamps. The ordinary evidence worker now pins its PostgreSQL
repeatable-read snapshot before the snapshot timestamp, keeps the actual
counter-capture timestamp in the receipt, locks the exact session row,
and retries only a bounded transient failure during the same authenticated
live tunnel (at most three journal attempts, existing ten-second monitor).
No retrospective binding, no altered authorization, no duplicate receipt,
no machine qualification attempt reset. Identity/chronology failures
remain terminal and no missing receipt can satisfy the browser checkpoint.
Fixed diagnostic reason codes distinguish missing native transport
and pending media corroboration without exposing credentials, identities,
payloads or raw exceptions. The existing viewer steady-state heartbeats
are ephemeral by design; an unchanged durable viewer timestamp is not a
reason to change the 30/180-second visibility deadlines.

The isolated PostgreSQL regression uses actual committed session/event
rows and a CI-only binding; tests never establish physical acceptance.
Owner hold I364 remains active. Draft from deployed main only; no merge,
deployment, release preparation, installation, or gate change without
separate owner approval. Actual qualification remains 26/33 PASS until
independently verified.
