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

The separate Python replay deliberately rejects every segment outside its instantaneous four-entry playlist. It lacks the real server's bounded history of previously served references. In the first CI run, repeated denials exhausted the two rebuilds and left a frozen interval even though the restart check passed. Treat that replay as evidence for transitions and deadline handling only. The physical run must still be inspected for sustained progress. No extra reads or retries are granted after exhaustion. A second isolated Python replay runs alongside that stress test. It uses the actual server ManifestReadWindow for a viewer's exact served playlist references. It requires real use of those references and independently checks advancing video during the resumed interval. A gap of 22 seconds or more fails this additional CI check. The original strict replay still has to pass independently. Both use synthetic media and a stand-in RD surface.

The disposable single-node PostgreSQL container runs two read-only guard loops and concurrent health probes under a half-CPU limit. Compare statement counts to the ordinary path. This tests query budget and contention on fixture data only. It cannot establish production throughput or cost savings.

After review, merge only with green PR CI. Wait for green main CI and operator deployment of both services on the same revision. Verify the physical client identity and fresh signed evidence on that revision. Check the post-expiry restart, final coordinated receipt, Control Room and calendar independently. Retain every existing release and qualification gate. Do not carry a total across revisions, reset attempts or upgrade the plan.
