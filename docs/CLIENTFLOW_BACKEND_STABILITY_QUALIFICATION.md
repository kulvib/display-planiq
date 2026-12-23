# Integrated runtime stability and qualification

## Baseline and authority

The December 23, 2026 observed backend incident on main
`e88e2db44aedfd0202a955ae97c7431b35952858` included a terminal-agent
SQLAlchemy pool checkout timeout, followed by PostgreSQL fast shutdown and
cross-domain gateway failures. The restart trigger itself is not established.
Current-manifest membership denials were independently observed during
coordinated HLS qualification. Neither proves the cause of the restart.

The last ordinary qualification baseline was 30/32, excluding the calendar
cycle, before the outage. This is not a new qualified measurement. The installed
Viborg1 client (3), ClientFlow 1.4.22 / sequence 1272, must remain unchanged.
A machine candidate at `review_ready` is diagnostic only, never PASS or release
authority. No release, rollout, promotion, or physical acceptance is implied.

## Connection and request budgets

- Terminal HTTPS relay polls, sends and closes release their authenticated
  session before asynchronous relay operations. An isolated one-connection
  pool regression requires zero checked-out connections while polling and a
  successful simultaneous read; invalid relay bindings remain denied.
- Independent authenticated HLS and browser-receipt operations release the
  authentication session before opening another database session. HLS control
  reuses its authorized inventory row; the inventory guard must execute one
  SELECT, not two. Capability-based media access remains database-free.
- Move the targeted Terminal and RD database transactions out of the ASGI
  event loop; maintain exact connection identity, cancellation cleanup and
  credential/session revalidation. Avoid holding connections through socket
  sends or relay waits. No new authorization cache, polling worker, database
  tier, pool-size increase, or increased concurrency setting.
- Capture local pool counters only on an observed checkout timeout; the
  counters themselves issue no database query. Compare existing Server-Timing,
  database hotpath aggregates and service resource telemetry across equivalent
  concurrent workloads. Do not equate SQLite tests with production capacity.
- Coordinated HLS recovery shares the existing bounded rebuild budget, keeps
  viewer/generation/deadline and visibility constraints, and must use fresh
  authorized playlists and current segments. At most two fast contact retries
  before normal cadence; no extra recurring poll. Do not serve out-of-window
  media or extend the existing 30-second/180-second lifecycle.

## CI and subsequent live verification

1. Require green PR CI, including isolated pool tests, browser/media tests,
   security and exact source/integrity contracts. Existing scheduled GitHub
   qualification and release reconciliation remain in force; do not introduce
   additional schedules or bypass a pending receipt.
2. Require green main CI and deployment of both Render services on the exact
   main commit by the operator. Inspect service and database logs before and
   after, existing query and connection telemetry, 502s, CPU and memory. Compare
   identical concurrent RD, Livestream, Terminal and Control Room workloads.
   Require no pool checkout timeout, no unexplained restart and no sustained
   gateway failure in the observed normal-load window; report measurement
   window, request counts and available telemetry, not assumed savings.
3. Exercise a transient media failure within the existing coordinator's
   deadline. The browser fixture injects a temporary manifest denial; it must
   still independently observe real decoded frames and original lifecycle
   requirements. This is not a production restart test. For a real interruption,
   observe the natural recovery or an explicitly authorized isolated fault test;
   never deliberately restart the live database merely to manufacture evidence.
   If a coordinated order expires, require a fresh authorized order, not
   continuation with stale evidence.
4. Require the original authenticated simultaneous RD + Livestream proof:
   input and actual frame evidence, short tab switch, 30-second stop and
   absolute 180-second stop. Require the Control Room proof for system, network,
   diagnostics, configuration and update inventory with matching projection
   digests and same-document/same-window evidence. Existing ordinary signed
   trusted-browser receipt authority is unchanged. Machine receipts alone
   must remain pending or review-ready, not be elevated to PASS.
5. Re-run the complete ordinary runtime observer for client 3 and record exact
   commits, boot, release and both receipts. Only the authoritative observer can
   establish 32/32 excluding calendar; 33/33 also requires the calendar gate.

## Post-655 live follow-up (2026-12-23)

After both Render services were live on
`c6d5399fc20aec86b9d985e6388256e760c9764d`, the ordinary gates
regenerated from 26/32 to 28/32 (file and visual Shout), zero FAIL.
The December 23 earlier 30/32 observation included exact decoded Livestream
and browser release evidence; it is not carried over as current-commit proof.
At 17:28:41 UTC the observer still had four pending ordinary gates and the
separate calendar gate. The three browser jobs closed at 17:09:01
(`live_same_boot`), 17:15:48 (`claim_expired`, one claim) and 17:24:04
(`job_deadline`, no claim/visual binding). The second claim's ingress
response was HTTP 499 after 4,998 ms, matching the installed agent's
five-second request budget. The third generation accepted more than 100
manifests and eventually reached sequence 214; the exact historical
publication predicate that failed cannot be reconstructed from current
idle agent status. The previous `manifest_membership` denials from the
coordinated RD/Livestream session remain an independent known issue.

This follow-up preserves all original qualification requirements:
* Observe publication after the locked reads, not using the older request
  clock; no freshness tolerance or absolute marker/job duration changes.
  Report only a fixed failing publication phase, not credential or payload.
* Share the exact installation and same-boot sample within one transaction
  for visual admission, browser claim, coordinated receipt and keyless /
  private Control Room scope; independently revalidate credentials, journals,
  viewer ownership, media and all authority checks. No cross-request
  authorization cache.
* A slow claim returns pending before consuming the READY job. A lost
  response may be redelivered once from the existing immutable in-memory
  snapshot, only to the same current credential and exact active job before
  its first accepted asset request; the same digest, token and original
  expiry are used, with no second claim write. No retry after expiry, asset
  delivery, closed viewer or process restart. No client protocol change.
* The coordinated viewer may read an exact reference from its own recently
  returned manifest, within a bounded RAM-only ten-second window and the
  existing disk grace, with the original live lane/current-generation and
  post-read generation checks. Never serve a foreign/unserved or retired
  generation. No extra storage retention or database rows.
* An initially pending GitHub key challenge may retry twice at eight-second
  intervals on the existing scheduled run. An uncertain one-use verification
  is never retried. Fixed scope failure phases identify ordinary Releases
  and private Control Room blockers without retaining projection values.

The existing authenticated ordinary-browser proof authority, bounded
coordinated and same-document Control Room receipt contracts, 30-second /
180-second deadlines, release stop and calendar requirements are unchanged.
Neither the new regressions nor a machine receipt constitute an ordinary PASS.
Compare actual runtime and database telemetry after the next reviewed
deployment; do not infer savings or capacity from synthetic tests.

## Post-656 receipt serialization follow-up (2026-12-23)

On `0206863921aae79e0e0dddeace92ee1c6aeb96b9`, the ordinary observer
recorded 29/32 at 18:31:03 and again at 18:37:34 UTC (zero FAIL; calendar
not observed). Livestream actual decoded frames and native RD regenerated.
The canonical GitHub job 51404897635 verified its ephemeral key at
18:34:58 UTC, then failed at 18:36:20 UTC on the final read-receipt
HTTP 503. PostgreSQL explicitly reported a concurrent-update serialization
failure at `SELECT client.id ... FOR UPDATE`. The fleet SELECT previously
established the repeatable-read snapshot before taking the client lock.
The same shared scope is used by private Control Room read/result writers.

Take the lock first, using only the verified internal runner lease's client
or the independently authenticated Status client. Revalidate the exact
unique reviewed fleet/exercise, installation, scope and credentials in the
same repeatable-read transaction. If that first lock reports SQLSTATE 40001
without connection invalidation, unwind its whole transaction and retry
once with a fresh transaction; do not retry an uncertain flush/commit or
anything after the validated scope has been yielded. The original signed
lease is consumed exactly once, with its original expiry. Local read/worker
expiry and journal validation remain unchanged. No new writes, polls,
database tier, pool change, schema or client release. Require unit tests
and isolated real-PostgreSQL competing Client update regression, then
the ordinary post-deployment observer. The 29/32 is not a new 32/32 claim.

## I658 end-to-end media transfer and receipt recovery (2026-12-23)

On deployed main `235e14c8a325e6dd75f2db568b14efc5d41321d0`, Viborg1
(1272 / 1.4.22) exhausted three attempts in the same boot/installation
epoch. The 18:59 UTC worker failure coincided with the eighth sequential
media request ending HTTP 499 after the aggregate agent transfer deadline,
with 7 successful requests and no browser resource exhaustion. The 19:05 UTC
attempt was denied by viewer exclusivity; that denial is required. The
19:12 UTC attempt fetched all 8 assets, then the socket worker deactivated
successfully at 19:12:51 UTC. No complete/fail request reached Render before
claim expiry. The exact third failure cause is not established by the logs.

* Transfer the exact ordered snapshot in one authenticated media-bundle
  request, one client lock, one current execution identity check, and one
  bounded database transaction. Every listed asset is independently
  digest/size checked by server, agent and isolated worker. Both ends retain
  24 MiB/8 MiB total/item guards; close the database session before returning
  bytes. No new storage, schema, idle polling, credential or connection pool.
  A legacy backend's missing endpoint (404/405) alone permits fallback to
  the existing per-asset path. No fallback on an explicit denial. One
  transient batch redelivery is allowed only within the original aggregate
  13-second transfer budget. Verify the finite bytes before opening the
  socket worker, whose existing 12-second idle and 15-second transfer limits
  remain unchanged.
* The final receipt has at most one exact retry on transient transport or
  server failure, within a conservative local budget and the original
  independently enforced 60-second lease/180-second job deadline. A
  process-local one-entry digest ticket cannot create evidence: only the
  exact already committed VERIFIED row, matching live authenticated
  credential, claim digest, historical epoch, result and original deadline
  may be acknowledged without another write. A rolled-back transaction
  requires full validation on retry. Do not send a contradictory failure
  after an uncertain completion. The existing observer and journal remain
  authoritative; a restart loses the transient acknowledgment only.
* Fixed content-free local agent phase logs distinguish media, socket, result,
  source geometry, completion delivery and failure delivery. No raw screen,
  claim token, credential, result values or exception text is logged.
* Require the original qualification criteria, viewer exclusivity, three
  attempts per epoch, cooldown, RD/Livestream simultaneous receipt and
  same-document Control Room proof, and all current release safeguards.
  The next candidate needs new installed client bytes; source identity
  1.4.23/1273 is proposed against closed registry revision 22. Automatic
  green-main admission must independently verify inventory and all predecessor
  gates; source preparation is not build, promotion, installation or deployment
  approval. Validate real PostgreSQL rollback/commit/replay, exact byte
  contracts, denial and legacy compatibility, failures before and after the
  worker, and the complete required CI suite. Then measure actual database
  transactions, media/receipt latency and ordinary 32-gate evidence on the
  exact reviewed deployment/client release. Calendar remains separately
  required for 33/33. No historical or synthetic proof is counted as a PASS.
