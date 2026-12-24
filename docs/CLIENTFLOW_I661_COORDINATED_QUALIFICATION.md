# I661 – Coordinated browser and Control Room verification

## Evidence on 1273, main 78b998c6, 24 December 2026 (UTC)

* The Render observation ran 11:14:41–11:15:29. The OIDC cache read at
  11:14:55 returned 409 and the green workflow skipped Chromium. During
  the separately approved rerun, the cache read at 11:42:21, both actual
  administration reads and the receipt POST at 11:43:30 returned 200.
  The independent observation at 11:44:45 recorded 30/33, zero failures.
* Viborg1 reached absolute expiry at 11:05:09 and 11:27:13. Both attempts
  entered coordinated_pending in the same second before restart proof.
  The other attempt exhausted playback startup after manifest denials.
  The Status worker posted a result at 11:26:21. That POST cannot prove
  continued playback, restart or a joined receipt.
* The worker compares the real restart canvas dimensions with the decoded
  video. A 1920px preview cannot satisfy that invariant on a wider source.
  Passive teardown also allows the phase to change before detachment.
  The phase log alone cannot distinguish the two conditions.

## Implementation and verification

* Only the explicit fresh-observation 409 can retry the same cached read
  after 20 and 40 seconds. No observer invocation, journal replay, new
  OIDC token, DB query, stale result or changed-commit fallback.
* The machine heartbeat exposes running playback only with a published
  manifest for this exact generation. Independent media access checks
  are unchanged. The isolated UI captures the final decoded frame once
  within the existing worker pixel bounds, never substitutes an older
  lease's frame and tears down playback during layout. Ordinary preview
  sizing, 27–30 second short switch, hidden and 180 second deadlines,
  button click and actual restarted playback remain required.
* At most three leases per epoch remain possible, with the original
  expiry and cooldown. A previous private result can coexist only with
  a distinct lease and generation. A fresh live child hint is required
  for a replacement read. Recheck all stored pairs, reject duplicates
  and consider only the newest result. Never reset a budget or delete
  evidence. The one in-process RD interval comes from the independently
  revalidated v2 journal in this exact observation. Both private reads
  and the advancing manifest must be inside the resumed child's window.
  The window is never accepted from an endpoint or persisted. Reuse
  the read history and verified RD interval to avoid duplicate scans.
* Require green PR and main checks and a separately coordinated deployment.
  Do not reset exhausted attempts or restart the host to solicit evidence.
  Require a fresh eligible run with the actual physical client. Check
  playback, both switches, resume, absolute expiry, restart, closure,
  machine Releases verification and both same-document private reads.
  Keep client IDs, viewer identifiers, video, private values and tokens
  out of aggregate output.

## Acceptance boundary

I569-F still applies. The automatic shared-window review must reach
review_ready on genuine evidence. Until explicit review of functional
equivalence, only the existing trusted signed browser path can satisfy
the two ordinary gates. No synthetic fixture, flag, pending result or
review status grants PASS. Require current scheduled sleep/wake/reboot
evidence for the calendar gate. All 33 gates and all release controls
are retained.
