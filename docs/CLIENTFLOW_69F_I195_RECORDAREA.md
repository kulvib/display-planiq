# 69F-I195 — verified alternative Livestream capture candidate

Physical evidence on immutable 1.4.13/1263 (Viborg1): I188 RecordMonitor normal and bounded had zero frames; DMA-BUF five black samples before encoder. I194 RecordArea normal and bounded each delivered eight nonuniform native 2560x1080 samples (sampled luma 16–235); DMA-BUF eight black samples. I187 independently decoded 15 black frames from published local HLS segments. I192 human RD passed login, input, and presentation; LS failed. These are diagnostic observations, not release authorization or proof that arbitrary content is correct.

Use the tested RecordArea method for an unambiguous single unscaled, unrotated monitor, including exact dynamically derived geometry. Preserve existing RecordMonitor for other layouts; do not infer area dimensions for them. Recheck topology during the area pipeline and terminate if changed. Disable automatic DMA-BUF admission; retain the explicit diagnostic path. Existing normal/bounded startup and backoff, native geometry, HLS, permissions, RD, and WSS opt-in stay unchanged. No per-client exception. A legitimate black scene is not a permanent failure criterion.

This source candidate is not a new signed release and not a qualification PASS. Before promotion: full CI; verify actual native content across start/stop, resolution changes, visibility, simultaneous native RD and Shout, multiple clients and resource limits. Scaled, rotated and multi-monitor area paths remain unqualified. The separate automatic RD marker mismatch and LS expected-content challenge still require correction; existing transport-only/frame-progress evidence cannot substitute. No OS change, database reset, new artifact, deployment or installation is authorized by this change.

## I196 — content qualification hardening

The locked browser decodes the actual published media and samples only a detached
64x36 canvas during advancing presentation callbacks. At least three successive
nonuniform observations are required; black/solid media and old metric contracts
are rejected. Only the count, existing geometry and progression metrics return.
The new heartbeat capability distinguishes old clients; no new content job is
admitted from the former capability. This is qualification-only; legitimate
dark/static scenes do not restart ordinary streaming. Nonuniform playback remains
supporting evidence, not proof of the expected scene, until the independent
generation-bound visual challenge is connected. The aggregate gate therefore
remains NOT_OBSERVED for current successful nonuniform receipts.

The existing authenticated Shout probe uses RecordArea for the same unambiguous
single-monitor topology, checks its binding before and after each sample, and
disables automatic DMA-BUF selection after the black-frame evidence. Its exact
random marker, disappearance, timestamp, same-monitor and restoration checks
are unchanged. Ordinary RD capture continues on its existing path and cannot
reuse the qualification area stream. New physical qualification is required;
I194 did not itself prove the Shout marker or native RDP browser marker.

CI adds actual positive HLS TS/fMP4 fixtures and rejects uniform black and solid
red fixtures, checks legacy/malformed receipts, and verifies that unbound
nonuniform content cannot satisfy the aggregate gate.

## I197 — native RDP initial surface readiness and deliberate input arming

I190 failed three times at presentation_initial_fit/marker_match after the
root reported mapping. Review found two independent shortcomings: GTK
reported ready on focus/mapping without proving the initial marker draw, and
any motion in the left target could advance the initial marker before the
browser finished its presentation exercise. Neither is asserted to be the
confirmed physical cause.

The fixed GTK child now requires a draw of the initial marker and completion
of that same Gdk frame before emitting the existing exact readiness marker.
The hard lifetime, root authorization, browser identity, and final process
receipt remain unchanged. After the complete presentation exercise, the
browser performs a real neutral-center click to arm the pointer challenge,
re-observes the same marker at the same geometry, then moves left. All five
original gestures still require six distinct seed-bound markers, ordered
actual GTK events, stable compositor evidence and cleanup. An unsolicited
motion, incomplete arm or leaving the surface cannot consume the initial
marker. The fixed failure classification distinguishes uniform and
nonuniform mismatched browser surfaces without leaking any color or marker.

Deterministic tests cover draw/paint ordering, unsolicited motion, wrong and
incomplete arm, geometry/navigation rejection during arming, and both
classes of marker mismatch. They are not a physical GTK/FreeRDP proof.
The generation-bound expected HLS challenge scheduler is still open; the
aggregate continues to reject mere nonuniform playback as a release PASS.

## I198 — independently authenticated HLS marker exercise

The visual coordinator reuses its existing bounded, credential-bound Shout
overlay with a separate server-owned purpose and attempt journal for HLS.
The browser job nonce derives a balanced 24-bit code; only the hash and
visual session identity are stored in the job binding. Before admission the
exact generation must be running, have fresh geometry and actual publication,
and have only its machine viewer. The existing RD exclusion, graphical lock,
reviewed scope, release quiescence, deadlines and cooldown are retained.
The normal Shout qualification remains independent; a successful normal
Shout receipt does not authorize an HLS receipt or vice versa.

After the authenticated marker lifecycle completes, the server selects the
existing last 3–4 published segments, requires every selected sequence to be
strictly newer than the pre-challenge floor, and checks generation and
geometry. No media retention, operator viewer policy or storage limit is
expanded. A late/rotated snapshot or absence of the pattern fails closed.
The isolated browser derives the expected code from the nonce and matches
both bands of at least three advancing decoded frames using the original
RGB criteria. Only counts return. Finish and read-only observation reverify
the independent visual journal, exact shared release/boot/client identity,
chronology and sequence floor; read-only PASS additionally requires an
independent restored configured kiosk surface. This proves a controlled
compositor challenge, not arbitrary kiosk content or operator UI visibility.

Actual Chromium TS/fMP4 fixtures now use the expected colored code;
black, solid red and wrong balanced code must all be rejected. Physical
timing, segment availability and the new coordinator have not yet been
qualified. A successful independent visual test can precede a failed HLS
snapshot; separate bounded retries do not reset existing attempts. No
promotion or runtime changes are made by this source candidate.

I198 follow-up review: an independently successful local overlay may be
followed by a failed browser job. Only the LS-purpose journal permits another
local overlay after its original cooldown and within both existing attempt
bounds. Prior local proofs are revalidated, never adopted as HLS receipts.
Ordinary Shout still stops after its first valid proof. Claim and successful
completion recheck exclusive machine viewer ownership; the exact published
segment names and generation mapping are also revalidated with the journal.

## I199 — desktop viewing lifetime and restart overlay

Control Room and the Livestream overview retain their existing layout, mobile
timed controls, aspect ratios, fullscreen controls and transport. Desktop
starts automatically, remains warm for short tab changes, releases its viewer
after 30 seconds hidden, and has an absolute 180-second viewing period that
does not reset on resumption or player recovery. No visible countdown. Only
after absolute expiry a centered, slightly translucent Start livestream button
is rendered above the last available decoded frame, retained in a bounded
local canvas without serialization or persistence. If no frame was decoded,
the background remains black. A new period requires a deliberate restart or
opening a new view. Desktop sessions use the existing viewer table with a
versioned root identity and one-use child leases, no schema migration. Server
deadlines derive from the durable original root; visibility messages are
ordered and hidden renewals cannot extend the hidden deadline. An expired
desktop viewer is retired independently and skips the additional ordinary
stop grace when it is the last viewer. Other viewers, explicit-stop authority,
mobile, RD, and machine qualification leases retain their own lifecycle.
A server sweep/agent command still needs bounded processing time, and a
network failure before a hidden notification arrives uses the existing
lease-expiry fallback, capped by the absolute root deadline. Regression tests
cover hidden 5/20/30s, throttled timers, 180s, manual restart, late responses,
other active viewers and frozen image handling. No live release PASS is implied.
