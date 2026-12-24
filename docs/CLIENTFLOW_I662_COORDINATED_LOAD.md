# Coordinated RD and Livestream under the existing CPU budget

## Observed on 24 December 2026

On 17de7ac3 the physical worker completed geometry mapping, playback, short switching, hidden expiry, resumption and absolute expiry. At 13:19:15 UTC it initiated the final restart. The next generation had media at 13:19:26. The agent reported a failed media request at 13:19:36 and the browser was waiting with readyState 0 at 13:19:37. Two HTTP 499 records near six seconds and a separate manifest membership denial correspond to three agent denials. The independent measurement overlapped the exercise and CPU reached the existing quota. This supports a contention hypothesis. It does not establish a single cause or a physical PASS.

## Scope

* Give the physical exercise and expensive periodic work separate turns on the single application process. Do not acquire a database connection or spend a physical attempt while queued. Retain the normal inventory loop and independent agent channels.
* Defer invalidating an evidence snapshot during a live signed challenge or receipt transaction. Use the existing refresh request and normal expiry. Never replay a signed submission.
* Evaluate the same ten release blockers in one SQL statement on the coordinated path. Preserve the denial order, retention and recovery checks. Reuse viewer information only inside the same request. Keep exact identity, expiry, generation and manifest membership checks.
* Serialize browser requests, prioritize controls and avoid starvation between playlists and fragments. Use the existing bounded player recovery with a fresh manifest after transport failure. Keep the original root lifetime, hidden timeout and worker deadlines.

## Verification and release

Run the normal CI suite. The real Chromium fixture injects a six-second failed segment exchange during resumed viewing and another after delayed restart readiness. Require a refreshed playlist and five frame-progress checks during the resumed interval, plus fresh frames after restart. A successful heartbeat cannot clear a fatal player error.

## Buffering regression

The first server-window replay spent 68 requests on playlists and 68 on media. Two serial 720 ms requests for each second of video cannot sustain real time. Defer a waiting level reload while HLS consumes advertised fragments, for at most four fragment turns and 3.2 seconds from the level update. The idle grace between turns is 160 ms. A dispatched request still drains. Viewer controls always take priority.

After a buffered fragment, a local 503 for a media segment can wait up to four seconds for the ordinary playlist refresh. Cancel that load only if the same viewer and generation have advanced beyond it, with a contiguous current playlist that excludes the old URL. No substitute bytes, success event, repeat of the rejected request or new recovery credits. If the check fails, forward the original error. A new player still requires the existing shared two-rebuild budget.

The server-window replay also reproduced a paused clock at 5.878 s. The old buffered range ended at 8 s and a separate range ran from 9 to 19 s. The remaining 2.122 s could never fill the 2.5 s reserve. The coordinated player can now seek forward on refill only when a later range alone satisfies the full reserve. Normal playback checks run again after the seek.

Both Python replays are mandatory. One rejects expired segments immediately and the other uses the server's actual ManifestReadWindow. Require real use of that window in the second replay. Keep the 22 s maximum gap check and apply it to both. Require at least one measured advance per two seconds on average and at least 30 advances in the last 40 seconds with no gap reaching six seconds. Count only visible, unpaused samples with advancing media time and frame count net of dropped frames. These are additional CI checks on synthetic media and a stand-in RD surface. No live evidence rules change.

The disposable single-node PostgreSQL container runs two read-only guard loops and concurrent health probes under a half-CPU limit. Compare statement counts to the ordinary path. This tests query budget and contention on fixture data only. It cannot establish production throughput or cost savings.

After review, merge only with green PR CI. Wait for green main CI and operator deployment of both services on the same revision. Verify the physical client identity and fresh signed evidence on that revision. Check the post-expiry restart, final coordinated receipt, Control Room and calendar independently. Retain every existing release and qualification gate. Do not carry a total across revisions, reset attempts or upgrade the plan.

## Release maintenance on the same single node

The historical 1255 to 1256 observer reached promotion history fourteen times
from 12:55 to 14:29 UTC on 24 December, despite a completed fleet startup.
Only an exact reviewed successor, its closed registry, the correction base and
the matching root startup proof can supersede this historical check. The API
reconstructs the report before retiring the periodic task for this lifespan.
The independent current-store verification, installation and rollback workers
and all 33 live checks continue. An unknown registry or failed startup proof
cannot establish completion.

A scheduling read can defer work only. It reads selected columns and a JSON
timestamp, without hydrating full inventories or locking idle clients. Before
queueing, read again under ordered client and control locks with the original
authority and channel checks. A completed local retirement invalidates prior
surveys. Full evidence collection still validates the complete latest batch.
Check deployment and event history with at most two queries per batch, using
each client's own timestamp if cutoffs differ. Output the full validated
rollback list on changes and after 30 minutes, counting repeats separately.
Do not cache authorization, gate results or commands.

The isolated half-CPU smoke test runs the concurrent guards, API probes and a
PostgreSQL reader with an intentional, local statement timeout. Require a
successful fresh transaction and the same two history statements for 1, 100
and 1,000 absent fixture IDs. This measures statement counts, not physical
fleet throughput. Keep the existing temporary HTTP 503 playback tests and
persistent single-node restart proof. No new service, retention grant, change
to the three-release store or client installation is included.

## Consecutive playlist rollover

The strict replay on ad62d8da stalled for 85.2 seconds. It had consecutive
expired segment responses, a player rebuild and another consecutive pair
during the latency burst. A first proven cancellation consumed the buffered
flag, so the second denial could surface immediately despite a new playlist.
A deterministic loader test reproduces this branch.

Only after a buffered, explicitly listed fragment is proven retired may
the next fragment from that exact replacement playlist await its own
ordinary refresh. Its URL and sequence must match. Require independent
same-stream advancement past each rejected fragment. A third failure
without new buffered media is forwarded, as are 403 responses. A reset
or intervening playlist invalidates the handoff. No new transport requests,
timeout changes, successful-load substitutions or extra player rebuilds.
