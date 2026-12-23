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
