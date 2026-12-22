# I427 — functional RDP evidence gap, independent CI diagnostic

## Evidence and scope

Authoritative reviewed main: `c6e8d775b7e34006ac33de4cdc84dbd55537f44f`.
The 2026-12-19 live workflow run `50486421173` reported 29 PASS, four
NOT_OBSERVED, zero FAIL. Release 1267 remains installed; its three
current-epoch official RD attempts have been exhausted. All three reached
`root_mapped` and stopped at `input_pointer_armed_pixels` with
`marker_nonuniform_mismatch`. Transport alone cannot prove input. A separate
ordinary physical manual diagnostic demonstrated the five gestures, not an
authenticated qualification receipt. Repeating the CDP click with verified
canvas focus still did not advance the arm marker. A startup-instrumentation
variant stopped before confirming ordinary RD geometry. None establishes a
specific underlying FreeRDP, compositor or GTK defect.

The three native functional gates require the same independent root, browser
and relay completion journal. The fourth gate also requires a trusted
ordinary operator receipt with actual simultaneous RD and Livestream,
playback and tab visibility. Machine-only media overlap is supporting evidence,
not a substitute. See `clientflow_automated_qualification.py` and
`clientflow_native_rdp_qualification.py`.

The existing Chromium startup proof ends at the first RDP negotiation bytes;
its coordinated proof uses a stand-in RD page and synthetic HLS. The current
focus regression verifies DOM focus rather than a delivered physical input.
This leaves the browser-to-RDP-to-input test boundary uncovered.

## New test lane

The new PR-scoped CI diagnostic runs the exact production-built RDP browser,
pinned WASM, actual dedicated headless Chromium and unchanged Python browser
exercise. A real FreeRDP shadow TLS server shares a disposable Xvfb desktop.
Its only listener is a Unix socket under a private temporary directory; test
credentials and a synthetic root authorization are used solely on that
isolated socket. No Render, physical client, production credentials, or
release authority are used. The disposable GTK surface is copied from source;
only its platform lookup is adapted to X11, plus a bounded fixed-action trace
before the existing input guard. Real event handlers, geometry checks, marker
state machine, actual image observations, completion and deadlines remain.
No result is injected into the official journal. The X11 setup is **not**
claimed to match the physical Ubuntu GNOME Wayland environment.

If the independent test fails before connection or mapping, report the
fixture stage and fix only the fixture. If it reproduces the same input
failure, compare actual callback evidence against the browser stage. If it
passes, this narrows the physical investigation to differences between the
X11 test and GNOME/Wayland/host environment, without proving causation. No
root-cause patch is justified by any of these results alone.

No existing CI gate is weakened, removed or replaced; the additional workflow
runs separately on scoped PR changes. No change to release 1267, attempt
counters, evidence readers, deployment, or official qualification. Do not
merge or use this diagnostic as a physical PASS. Do not run another official
attempt merely because the CI diagnostic is green.

## I428 — first completed TLS/relay observation, readiness gap

Run `50502898230` completed all four harness checks and verified the private
X11 server certificate. The exact browser opened the RDP tunnel and exchanged
34,598 inbound and 4,289 outbound bytes, but `source_geometry` failed before
`root_mapped` or any gesture. This does not establish an RDP desktop or a
physical input defect. The fixture therefore records allowlisted geometry
fields from the existing readiness checks, the precise `_clip` stage (if
reached), one bounded DOM observation only after readiness has failed, and
sanitized FreeRDP server log classes. The original source-geometry function,
physical marker lifecycle, timeout, and all success conditions remain in
force. No secret, raw browser message, raw server log or RDP payload is printed.
The failure is intentionally still a failing CI test until actual readiness
and all gestures are demonstrated.

## I429 — independently reproduced lost transport status transition

Run `50504201477` passed seven harness tests and recorded 127 null readiness
observations without reaching `_clip`. After transport had exchanged 34,598
inbound and 4,289 outbound bytes, the real iframe still showed `connecting`
with `status_hidden=false`. The 2560×1080 canvas also exceeded the observed
1067-pixel viewport height. Server logs did not establish a specific TLS or
RDP protocol failure. This does not reproduce the physical input-marker
failure, because it precedes the GTK exercise.

Two distinct deterministic regressions explain how bidirectional transport
progress can be lost even with correct packet counters. The probe drops
callbacks within one second and never flushes the pending observation on
its timer. The viewer then suppresses the first bidirectional observation
if less than three seconds have elapsed since the previous report. The new
tests fail on those exact source paths independently, and an integrated
test runs both actual JS files with a controlled clock and fake socket.
The probe now flushes only coalesced pending observations; the viewer reports
the initial bidirectional transition before applying its existing telemetry
throttle. No transport deadlines, security controls, input evidence or
physical acceptance conditions are changed. `Forbundet` remains a transport
status, not a proof of desktop painting or physical input. The public
viewer/probe code changes are draft-only and must not be deployed without
review and the normal release process. The CI display size and original
geometry checks remain unchanged pending the next real run.

## I430 — actual CI confirmation of status fix and independent geometry gap

Run `50504753101` passed the ten JavaScript transport/viewer tests and seven
harness checks. Its real Chromium iframe now reached `connected` and
`status_hidden=true`; 120 geometry clips succeeded (previously zero).
Still, the worker correctly denied native readiness: the unchanged 2560×1080
framebuffer was fitted to 2529×1067 in a 2858×1067 viewport. The 2880×1440
requested Chrome window had an observed outer CSS viewport of 2880×1297.
The 13-pixel native-height shortfall is separately observable. The CI-only
launcher therefore allocates 64 additional vertical pixels while keeping
the exact framebuffer and all production geometry and physical acceptance
rules. The next real browser run must still prove native fit and actual
GTK marker input; it cannot grant physical qualification. No production
worker/browser sizing or physical environment is changed.

## I431 — trace the reproduced physical-failure boundary

Run `50505063127` passed all ten JS and eight harness checks, established
native-fit readiness with a 2858×1131 viewport and an actual 2560×1080
framebuffer, and reached the GTK mapped/painted protocol. It independently
reproduced `input_pointer_armed_pixels / marker_nonuniform_mismatch`, the
same stage and observation as the three exhausted physical attempts. There
was no recorded positive GTK callback; the reason is not yet established.

This diagnostic adds a strictly bounded, passive event observer in the
verified inner iframe's isolated CDP world, installed before the GTK
challenge begins. It never dispatches input, changes focus or prevents
events. It records only fixed event kinds, trusted/canvas/focus/center
booleans and bounded mouse button fields. It samples content-blind relay
byte totals alongside the existing exercise phases and CDP acknowledgements.
The private X11 root has a passive XI2 event monitor; only fixed pointer
and focus aggregate counts are exported, not raw logs, coordinates or
keys. The disposable GTK copy records fixed callback/guard, center/single
classification, marker transition and redraw/leave states without exposing
marker values or changing the guard, challenge, geometry, event order,
deadlines or completion contract. Missing diagnostic data proves no absence
of input. These data are diagnostic only and never satisfy a qualification
gate. No production source changes beyond the already reviewed draft status
fixes, no physical attempts, credentials, Render writes, evidence mutation,
or release promotion.

## I432 — narrow diagnosis to X11 window delivery

Run `50507667181` passed 12 harness checks and the ten JS tests. Native fit
and initial GTK marker paint succeeded. Chromium's passive observer recorded
trusted center-canvas `pointerdown`, `mousedown`, `pointerup`, `mouseup` and
`click`, with both frame and canvas focused. Relay outbound totals advanced
from 4356 to 4452 during the arm sequence. The isolated X11 observer recorded
one raw button press and one raw button release, with zero observed raw motion.
No GTK callback or armed draw was recorded. The unchanged exercise failed at
`input_pointer_armed_pixels / marker_nonuniform_mismatch`. This locates the
observable gap after raw X11 button reception but before the recorded GTK
challenge callback in this CI reproducer. It does not identify the physical
GNOME/Wayland root cause or the X11 window receiving the button.

The next CI-only trace uses read-only `xdotool`/`xwininfo` queries against the
unique, visible fixture title. In a bounded independent coroutine it samples
pointer location relative to the fixture, exact client/descendant/frame target,
window focus and EWMH active window, alongside the exercise phase before and
after the sample and opaque relay byte totals. A location over a WM frame is
distinct from proof of event delivery; a missing/ambiguous window is explicitly
unidentified. No pointer movement, input injection, active-window change,
raw coordinates, window IDs, or arbitrary titles are exported. The original
input sequence and clock are untouched; this observation does not add a gate.

## I433 — controlled observer comparison (CI only)

The two executions of run `50508142838` (attempts 1 and 2, same commit
`372b0e4ca050cad513684e1946e2533997822748`) both completed all original
functional input and presentation observations, including the actual GTK
compositor challenge and cleanup, with 13 harness checks and ten JS tests.
The only new change from I431 affecting the exercise environment was the
independent target sampler and its X11 query dependency; no production
functional-input repair was demonstrated. A repeatable failure followed by
two successes is not proof of a root cause or proof that the sampler itself
is required, and none of these X11 runs grants physical Wayland qualification.

To isolate that diagnostic variable, two separate hosted runners execute
balanced sequences A-B-B-A and B-A-A-B, A being target sampler disabled and
B being enabled. Each worker builds one archive and verifies its hash before
every trial. Each trial starts a fresh private X server, shadow peer,
browser and GTK fixture through unchanged initialization and strict
functional checks. All other diagnostic hooks, dependencies and geometry
are identical within each runner. The sampler mode is explicit and validated;
disabled mode creates no target-sampling task. Every trial runs once and
exports its actual exit code. A failure is retained, not retried until green;
the job fails if any of its four trials fails. Both jobs run independently
without fail-fast cancellation. The comparison can establish an association
with this observer under the tested CI environment, not physical causality.
No physical attempts, release, approval, deployment or evidence mutation.

## I434 — discriminate native GDK delivery and initial click duration

Run `50533165418` used the same PR merge commit
`2ec931132f4c53f403f3f475405504b674412316` and byte-identical archive on both
runners (SHA256 `df6eae83027bc992a932c6524fc9e0ed8787e4574b9adeddcc17eeb7d6b48880`).
All 15 harness and 10 JS tests passed in both jobs. ABBA exits 1,1,0,0;
BAAB exits 1,1,0,1. Target sampler disabled 2/4 PASS, enabled 1/4 PASS.
All five failures were the identical arm-marker mismatch. Trusted center
canvas button events and raw X11 button press/release were observed in every
failed trial, but no GTK click press/release callback (three had only a
motion callback). All three full successes had the original GTK center
single click, armed redraw and subsequent original gestures/presentation.
This shows the sampler is neither necessary nor sufficient in these trials.

The next controlled experiment instruments the native GTK capture phase at
the unique fixture window and drawing area, independently of the gesture
callbacks. A small C helper is compiled against the signed distribution GTK4
development packages only in the private CI harness; it avoids GdkEvent
marshalling through older PyGObject releases. Both observers preserve
propagation (return FALSE), export only bounded fixed event kinds, primary
button, active/focused/surface-match booleans and timing, and never inject
input or change focus. Binding is fail-closed to the unique expected window
and its drawing area. Missing capture records alone cannot identify a
physical failure. Existing callbacks/marker checks remain intact.

The target sampler is disabled in all eight new trials. Four independent
runners each build one archive and run a matched pair in order AB or BA
(two repetitions per order). A uses the original immediate click; B adds
a single 150 ms hold **after** the original initial arm press CDP ack and
**before** the original release's existing frame/geometry guard. The hold is
a diagnostic contrast, not an asserted fix or a new production timeout.
No other gestures, click count, coordinates, frame checks, marker criteria,
deadlines, or input paths change. Both modes employ identical native capture.
The CDP trace records monotonic time and exact hold count. Every trial runs
once in a fresh private Xvfb/peer/browser/GTK environment; all exits retained.
Even eight successes would remain CI-only, not physical Wayland qualification.
No release, merge, runtime mutation, or official qualification attempt.

## I435 — verify pointer reposition against equal-RPC and original controls

I434 run `50534048390` checked out PR merge commit
`ac321ad7d34d2664085ed9a2899ba8050edfccf6` and built byte-identical archive
SHA256 `df6eae83027bc992a932c6524fc9e0ed8787e4574b9adeddcc17eeb7d6b48880`
on all four runners. All 17 harness tests and ten JS tests passed in every
job; all eight native C builds and capture attachments succeeded. Immediate
click: 1/4 complete PASS, held click: 2/4 complete PASS, five identical
arm-marker failures. In every failure both primary events reached the active
and focused GTK window's native capture with a matching surface, but not the
drawing area's capture or click callbacks. Every complete success delivered
both events to both scopes and produced the original armed marker followed
by all remaining gesture and presentation evidence. The failed trials
recorded a window motion event with event_ms=0 after the first press (or
after the release). A hold of 150 ms was not a sufficient or necessary fix.

This suggests a pointer targeting/position transition rather than missing
transport. It does not prove a specific GTK cache bug. Compare three
conditions on three independent runners using cyclic order ABC/BCA/CAB:
A unchanged original arm approach, B one extra guarded move to the same
center, C one extra guarded move to the original challenge RIGHT position
before the original center move. B and C have identical extra RPC count;
only C changes the position. All use the original immediate click and
disabled target sampler, identical native capture and unchanged timeouts.
The original production mouse method, including all frame/geometry guards,
is called for extra moves. No extra presses, retries or new gesture gates;
the unarmed challenge cannot advance on preposition motion. Modes are
validated and exact extra move count is checked on success. Each run is
fresh, once only, with unchanged required compositor markers and cleanup.

Native capture now classifies real event positions after the documented
surface-to-widget and widget-to-child transforms, checks containment and
the GTK pick result at that event coordinate, and records targetability
and PRELIGHT. These read-only classifications are diagnostic, not the
cached actual target or acceptance evidence; no coordinates/IDs are exported.
Window/area capture and original callbacks are still independently logged.
All three conditions use the same instrumentation. A consistent association
between actual preposition motion, area delivery and the complete exercise
would support an isolated correction candidate; it is not physical Wayland
evidence. Every failing trial remains visible. No deployment/release/attempt
or qualification state mutation.

## I436 — decoded input and shadow-forwarded input at the same native boundary

I435 run `50534856603` used merge commit
`7af2f1c4f03f858bab94c7252ddfd9eff3b14206` and the same verified browser
archive SHA256 `df6eae83027bc992a932c6524fc9e0ed8787e4574b9adeddcc17eeb7d6b48880`.
Every job passed 18 harness and 10 JS tests. Original approach 1/3, duplicate
center 2/3, displaced 0/3 complete functional PASS. All six failed at the
original arm marker. In displaced trials the trusted DOM observed movement
right and then center and a center click; GTK received right move and right
press/release with no intervening center motion. The other failures had center
clicks in native window capture but no area capture or gesture callback.
Neither extra motion is a reliable correction.

The pinned upstream FreeRDP source `65bcca1913a28cbdd7eb913599f692bd2b707991`
(`server/shadow/shadow_input.c`, `shadow_input_mouse_event`) can remove
PTR_FLAGS_MOVE and skip forwarding if the input coordinate equals the
subsystem's pointer position. `server/shadow/X11/x11_shadow.c` only changes
X11 pointer position when PTR_FLAGS_MOVE is present. This is a concrete
candidate for stale positioning in this **X11 lab**, not a demonstrated
cause, and not an assertion about physical GNOME/Wayland behavior. The
actual signed Ubuntu package is used, not a substituted upstream binary.

I436 uses the private peer's exported `freerdp_peer_context_new_ex` call
from the shadow library to wrap its original Initialize callback. The
original initialization must succeed, and the peer context size must match
the installed shadow header. The observer then wraps the original decoded
`rdpInput::MouseEvent` callback and its actual shadow subsystem `MouseEvent`
callback. Both receive precisely the original arguments and their unchanged
return values propagate; no keyboard data, credentials, raw coordinates,
input injection, or policy changes. Same-thread sequence IDs distinguish
actual forwarding from skipped or changed flags. The only output is bounded
fixed classifications, coarse position and monotonic time through a private
inherited regular file FD. No preload is applied to GTK, browser, or any
physical client. CI verifies the signed installed core/shadow/development
package versions match and the shadow import symbol exists dynamically.
A complete functional CI PASS additionally requires an actual valid bound
trace; missing traces do not count as evidence. All nine fresh controlled
trials retain previous unmodified exercise, geometry, gate and deadline
requirements. No change to production WASM or ClientFlow runtime, release,
attempt counters, Render or qualification status.

Initial I436 workflow `50536164654` reached native observer compilation but
the signed WinPR headers expose BSD socket typedefs and system fd_set, and
FreeRDP headers themselves reference deprecated declarations. The C observer
now enables those system types and scopes suppression of header-only
deprecation warnings around the external headers; its own compiler warnings
remain errors. Added a preflight compile and exported-symbol check before
building the archive or starting trials. No functional result inferred from
the initial failed compile.

## I437 — require actual receiver position readiness before the original arm click

The corrected I436 workflow `50536388263` (head
`73317205801907ab5d7366ae70b43d55d11c2f73`, merge checkout
`4d10d32a1db38991e6259413cc92e7b1b5defedb`) observed **9/9 decoded center
MOVE events not forwarded** by the real signed X11 shadow peer. All centered
button events were forwarded. Every displaced trial delivered right MOVE,
then filtered center MOVE; GTK actually received right-positioned button
events. Three other trials failed with center press at window, no area
capture, PRELIGHT=false. Original 1/3, duplicate-center 2/3, displaced 0/3.
All nine traces valid, untruncated, no rejected records; 20 harness and 10 JS
tests in all three jobs. This documents the CI boundary, not the physical
GNOME Wayland implementation.

I437 implements a candidate in both sides of the dedicated native functional
qualification, not ordinary RD. The GTK challenge preserves the original
six gesture codes and separate armed code, and adds distinct, bounded,
seed-specific position codes (idle/right/center) in two auxiliary bands
away from the established primary sample bands and center guide. Its
original presentation marker is invariant under mere motion. Actual guarded
local motion to the right establishes the approach; an actual center motion
then establishes center readiness. Wrong button input, leave, invalid motion
or moving away from the held center cancels the relevant readiness/press.
Button coordinates alone cannot establish readiness; the original single
neutral click and original armed marker are still mandatory. The pointer
phase still advances only on the following actual leftward motion, and the
other four original gestures and six original marker observations remain
unchanged. No acceptance count, proof schema, geometry, login, cleanup,
release policy, attempt or time limit is relaxed.

The browser drives one guarded move right, waits for the matching auxiliary
right code and original initial code in the **same actual screenshot**, at
unchanged anchored geometry, then one guarded center move with the equivalent
center check. It performs no click if either checkpoint fails. The decoder
requires every bit at both auxiliary bands, independently of existing full
primary-band checks. Auxiliary evidence never substitutes for the original
arm, pointer, click, drag, scroll, keyboard, presentation or completion proof.
The ordinary marker-only decoder retains its previous return schema and
sampling. New stage names and failure classification remain content-free.
The earlier CI-only blind extra-motion and hold interventions are retired;
traces now observe the unmodified candidate exercise. Nine independent
full trials (three fresh trials per three runners, separately seeded) use
identical browser archive and strict native peer tracing, same timers,
geometry and cleanup. All results, including failures, are retained.
This draft changes candidate qualification runtime source but cannot affect
installed release 1267 until an explicitly authorized release process.
No merge, deployment, physical run, attempt reset, or physical PASS granted.


### I437 — two independent CI series

- Run `50537861745`, head `daec51f784d9cbc01b2ad446fa58993c499fda06`,
  merge checkout `77ad499d144467b3f63e22ac079b7a5022fe1a27`: 9/9 real
  browser / RDP / GTK / presentation trials passed.
- Run `50537944922`, head `6abad26a952ded8c5a52bc8c5339d04c4e93c61a`,
  merge checkout `feb401d61ffa58fbe7b67bd520cf0fe286653720`: 9/9 passed
  again after updating the earlier synthetic compositor regression fixture.
- Both used archive SHA-256
  `df6eae83027bc992a932c6524fc9e0ed8787e4574b9adeddcc17eeb7d6b48880`.
  Each job passed 19 diagnostic harness tests, 51 challenge/pixel tests
  and six focused input failure tests. All 18 trials actually confirmed
  right and center readiness before the original click.
- Every peer trace recorded right MOVE decoded and forwarded, center MOVE
  decoded and forwarded, center button press and release decoded and
  forwarded. In the newest nine runs, every trace was valid, untruncated,
  with 12 decoded and 12 forwarded mouse events and zero rejected records.
  Compare I436's 9/9 center MOVE events filtered.
- Broad CI `50537944853` found three obsolete imports (F401) in the
  hosted-only harness; remove those imports only. Neither candidate
  runtime, viewer, proof nor test behavior changes in that cleanup.

The isolated Ubuntu 24.04 X11 shadow peer is not Viborg1's Ubuntu 26.04
GNOME Wayland environment. These are engineering regression PASS results
only; the last official physical score remains 29/33 (four not observed).
No release or attempt-counter change, no merge/deployment, no physical
qualification granted. Full green PR CI and separately authorized physical
admission remain required.


### I438 — confirm the CI boundary and keep the JavaScript observer test mandatory

A third independent nine-trial native RDP series passed in workflow
`50538327056` (head `4721f80e3f2ed6b55424b12a2fdf250ba0729be3`,
merge checkout `cad5f7a52747c1e03f8f9e3d748f7281aac1abe9`), using the
same verified archive. Total I437 engineering regression: 27/27 complete.
All 19 harness tests, 51 challenge/pixel tests and six focused input
failure tests passed on every diagnostic runner. Broad CI 50538327017
passed the static check and all frontend, worker, platform and other
backend lanes; one Python suite test failed because the Python-only
backend environment lacks Node.js (6009 passed, two skipped).

The Node-dependent observer test is now explicitly assigned to the
Node-enabled diagnostic lane, whose pinned version is checked immediately
before executing the tests. In that lane, absence of Node is a hard
failure. A Python-only lane can report the JavaScript observer test as
dependency-skipped rather than failing before JS execution. All Python
and full functional RDP tests are unchanged. No product, physical gate,
release, proof or runtime change.

### I439 — cross-check the full CI fixture before successor source preparation

The fourth nine-trial native RDP diagnostic series in `50539033289`
again passed every actual private X11 shadow/GTK trial, bringing I437/I438
to 36/36 complete engineering regressions. The Node observer dependency
routing passed in the full backend CI `50539033237`; the sole failed proof
lane in that run was the synthetic focus fixture in frontend core
(job `155942438306`). It failed before the first control trial's first
pixel check because the owned top-level page had committed but the exact
viewer child frame had not appeared in Page.getFrameTree. This is
consistent with asynchronous iframe startup, not evidence of a failed
RDP gesture or the physical GNOME mechanism.

The focus fixture now reuses the actual worker's bounded stable
source-geometry preflight before starting any trial, checks the exact
framebuffer, waits up to five seconds for its two synthetic documents
and fixed fixture functions, and binds **all eight original trials** to
that exact anchored frame tree. Any later frame change fails closed.
No production startup timer, input, focus, pixel, trial deadline, gate,
proof schema or release authority is changed. The new unit case verifies
delayed readiness and stops for wrong framebuffer or changed frame.
The actual Chromium focus control/treated trials remain mandatory.

Henrik authorized only preparation of an immutable successor draft,
not a new build, merge, technical approval, publication, deployment,
registration or installation. Reviewed registry revision 17 is closed
and has highest identity 1.4.17/1267, retained 1255/1266/1267. The
registry implies proposed source identity 1.4.18/1268 under the version-
neutral candidate contract. Exact archive/tag/build collision checks
and applicable reviewed predecessor admission remain mandatory before
any build. Do not alter 1267, existing archive, locks, attempt history,
acceptance or ordinary order authority. The successor draft source
identity will be prepared after full green CI. No physical PASS added.

## I440 — immutable successor source preparation only

The fifth independent 9/9 private X11 diagnostic series (50603784693)
recorded nine REAL_BROWSER_RDP_GTK_REGRESSION_PASS_PHYSICAL_QUALIFICATION_FALSE
results across jobs 156144416760, 156144417029 and 156144417056 on exact head
91974c0a2745f891777322f345494e9b60951d5c, all with the same signed position
study archive SHA256 df6eae83027bc992a932c6524fc9e0ed8787e4574b9adeddcc17eeb7d6b48880.
Together with the preceding four series this is 45/45 isolated actual browser
regressions, not GNOME physical acceptance. The source-only version proposal
is 1.4.18 / 1268. The closed predecessor registry, catalog, security policy,
release locks, physical installation, attempts, gate predicates and ordinary
release authority are not modified. Candidate source must pass its own CI;
a later separately authorized build must pass canonical collision checks.
No new physical PASS is claimed.

Exact I439 prerequisite PR workflows completed successfully: CI 50603784716,
PostgreSQL 50603784694, reproducible FreeRDP WASM 50603784695 and the
fifth native RD diagnostic 50603784693. Frontend core job 156144417402
recorded FOCUS_FIXTURE_FRAME_AND_SCRIPTS_READY=PASS and
NATIVE_RDP_QUALIFICATION_FOCUS_CHROMIUM=4/4_PASS, explicitly fixture-only.
These precede the candidate metadata commit and do not certify its own CI.

## I445 — physical 1268 mapping boundary and independent read consistency

Read-only I443 on Viborg1 on 2026-12-20 at 11:16:13 UTC verified
installed 1268 (all five expected source SHA256 values match). Two
physical native RDP attempts reached source_geometry and root_mapped,
then stopped at presentation_initial_fit / geometry_before_source
(10:55:06 and 11:06:18 UTC). Render subsequently reports
rd_attempts_exhausted, not a successful third functional proof.
The previous 1267 pointer-marker failure has **not** been physically
retested past the new, earlier geometry boundary. The log does not
contain the actual pre/post-map dimensions; a resize is a reproduced
code-level failure mode, not a claim about a measured physical size.

The original worker used a preliminary stable source measured before
the authenticated root mapping as the final source for the GTK marker
and every subsequent presentation/input check. A later negotiation
therefore fails the exact geometry comparison irrespective of marker
content. Retain the preliminary fully visible fit/resource admission,
then on the same document tree establish two identical complete
post-map geometry observations before the first visual proof or input.
Limit this step to four seconds within the **original** root deadline,
keep the original document/tree identities and fail closed for partial,
unstable or replaced surfaces. Freeze the resulting dimensions for all
unchanged presentation, marker, input and coordinated media checks.
Record bounded numeric preliminary/final dimensions, not content.
The regression supplies synthetic 1024x768 -> 1920x1080 to demonstrate
the old comparison rejection and new correctly anchored comparison;
these are not measured Viborg1 dimensions. Full repository CI and the
real existing isolated browser functional fixture remain required.

Render reports two Livestream closures live_same_boot (10:55:51 and
11:01:15 UTC) and a third proof.mjs HTTP 409 followed by worker_failed
(11:07:13-14 UTC). Media DENIED was intentionally generic externally:
the exact historical third rejection cannot be reconstructed from
these logs. A server-owned presence timestamp can be written after
the caller captured now but before its SQL read. This reproducible
clock-ordering defect rejects a valid, newly sampled durable status
as future. For LS execution only, read bounded durable domain rows
before selecting the actual server observation clock; preserve the
common boot, version, credential, freshness, installation and
configuration checks, and retain deterministic caller-time read-only
observations. Log only allowlisted media-denial phases internally;
no raw exception, credential, asset name or content is added.
Do not extend an existing media claim/job during validation.

The independent scheduled keyless workflow 50617878625, job
156188657895, succeeded but reported MACHINE_BROWSER_READ=PENDING
at initial_read (11:14:52 UTC); Render recorded application_projection.
Do not equate workflow success with a verified signed receipt.
The existing projection presence helper included process-local
heartbeats that postdated the chosen repeatable-read snapshot. Keep
the normal operator hot-read default; the scoped machine browser
uses the same application projection/comparators with durable,
credential-bound status rows, and its repeatable-read observation
clock is sampled after the snapshot is pinned. Genuine stale/future
durable payloads remain denied. Log only the existing fixed
projection phase via uvicorn.error. No human receipt is fabricated.

Last observed official 1268 qualification: 25/33 PASS, 0 FAIL,
8 NOT_OBSERVED (11:26:57 UTC, main e7253d7c2a6c337d28cba8b871851edc8f36f702).
The two physical rollback/return cycles remain complete. This draft
changes source/tests/documentation only: no release version, archive,
registry, authority, deployment, promotion, physical test or attempt
reset. The calendar gate still requires its genuine scheduled cycle.
Do not infer physical causes or new PASS from the synthetic regressions.

## I446 — immutable successor source preparation only

PR 635 passed its full CI (50620154473), PostgreSQL smoke (50620154502)
and all three Native RDP functional diagnostic jobs (50620154460).
Merged main c15a8adbc3a928bfbca24e2d6bb19249496597e7 passed CI
50620677611. Exact Render frontend and backend deployments are live
on that commit. Automatic build admission 50621162643 reported
NO_NEW_BUILD_ELIGIBLE_SOURCE; the installed and approved release 1268
does not include the new worker. Do not patch its signed runtime.

Post-deployment official observations advanced from 25/33 on the
previous deployment to 27/33 PASS, zero FAIL and six NOT_OBSERVED
(2026-12-20 12:35:12 UTC). The recovered gates are
livestream_actual_frames_and_proportions and browser_release_administration.
The independent signed browser read is verified=1/not_observed=0/
unavailable=0. Remaining gates are calendar_scheduled_sleep_wake_reboot,
livestream_tab_visibility_and_concurrent_remote_desktop,
remote_desktop_connect_and_login,
remote_desktop_pointer_click_drag_scroll_keyboard,
remote_desktop_zoom_fullscreen_resolution and
system_network_diagnostics_configuration_updates.
This is physical 1268 evidence, not successor qualification.

Henrik authorized candidate preparation only. Reviewed predecessor
registry revision 18 remains closed, retains 1255/1267/1268 and has
highest identity 1.4.18/1268. The proposed next source identity is
1.4.19/1269; the visible GitHub tag/release inventory contains no
matching version or sequence. Canonical automated build admission
must independently recheck all source, archive, CI and remote inventory
requirements before any unsigned build; no build attempt is reset.
The candidate modifies version metadata and documentation only and
preserves the already merged I445 implementation and all prior code,
platform input pins, reviewed registry, security policy, gate predicates
and attempt history. No merge, installation, promotion, ordinary
distribution or physical grant is authorized by this source draft.
An actual new installation must re-establish identity-bound evidence,
including the genuine calendar lifecycle.

## I507 — physical input readiness, source-only candidate

Baseline main and both live deployments:
`b0aedb8a119ae31776c360612227e54f83a033c6`. Installed Viborg1
(client 3) remains ClientFlow 1.4.19/1269. I503 produced the verified
signed operator-browser receipt; I504's read-only audit observed
29/33 PASS, zero FAIL and four NOT_OBSERVED (the three native RDP
functional gates and coordinated livestream/RDP). I505 observed the
three automatic RDP attempts: one accepted 300x150 as the post-mapping
source then failed at geometry_before_source; two reached the
2560x1080 framebuffer but stopped at pointer_marker_mismatch in
input_pointer_preposition_pixels. No attempt reset is authorized.

I475 in the preceding conversation is evidence of a successful
individual diagnostic on the ordinary authenticated, focused Mac
browser against the physical GTK surface (Dec 20 2026 UTC), not an
automatic machine qualification. The recovered diagnostic's 13 literal
source substitutions reproduce the candidate input code exactly:
original exercise SHA-256
`38bad2916ba9f57b1bff938be95926d9cab1c079176370b5eca354bfbff24428`,
I475 intermediate candidate
`8621c88af0f00787513d7471831460fee678462771d8618592ba72220d308f34`.
The physical journal observed right, center, armed, left, click, drag,
scroll, keyboard and complete at the genuine focused GTK surface;
the diagnostic explicitly did not grant physical qualification.
The evidence does not isolate a unique browser/SDL/transport cause.

This source candidate integrates the exact bounded I475 movement path
and two consecutive same-geometry primary+auxiliary pixel observations
for right and center, plus the independently observed initial idle
marker and one explicit focus handoff to the exact anchored inner
canvas. An already visible, focused outer document is a prerequisite.
All gesture dispatches in the exercise require the unchanged document,
full geometry and inner focus; focus loss stops rather than retries or
sends additional focus/click events. The original seed-bound six
markers, neutral armed checkpoint, original source/presentation checks,
real drag/scroll/key state machine, root completion and cleanup remain
mandatory. No evidence is synthesized by focus or CDP acknowledgements.
The machine worker's existing post-map four-second maximum now waits
for two stable fits of the independently bound physical display size;
a stable default framebuffer cannot become the final source anchor.
The pre-map resource check remains separate, and the original frame
tree, physical lifetime, step deadlines and retry budget stay fixed.

Regression coverage includes stable placeholders, delayed negotiated
size, changed/expired/partial geometry, focus loss before or during
gesture dispatch, initial idle and independent armed checkpoint failures,
consecutive marker samples including rejection/reset, and every
original ordered challenge transition. The existing actual Chromium
synthetic compositor and private native RDP CI lanes remain required;
they are not physical evidence. Source-only draft: no version, archive,
release orders, registry, server deployment, live client installation,
promotion, attempt reset, or gate predicate changes. Genuine independent
physical qualification and all original release interlocks remain
required.

### I508 — hosted diagnostic trace contract reconciliation

PR 640 head `2a76fdd169a3360b4a65dc6e48d449acaf3dbe26`:
regular CI 50816448978 and PostgreSQL smoke 50816449135 succeeded.
Native RDP functional diagnostic 50816449109 failed in all three
matrix jobs (nine trials). Every trial reached the actual GTK
all-gestures-completed stage, mapped 2560x1080 to 2560x1080, and retained
a valid decoded peer trace (104 decoded and 104 forwarded events).
Every trial then failed the CI-only readiness trace assertion
`native_pointer_readiness_order_unverified`. The old recorder retained
96 CDP samples, ending during preposition (23 sends, 22 acks), and the
passive browser event buffer retained 96 of 210 events. In addition
to truncation, the exact old expectation still allowed only one
preposition and one center movement. The previous run therefore did
not produce a complete regression PASS.

Reconcile only the CI harness and its dedicated tests with the actual
I507 path: exactly 25 preposition moves (entry + 16 path + eight settle)
and 24 center moves (16 path + eight settle), each with ordered send/ack,
initial idle and focus stages, and unchanged independent image stages
and the single original neutral click. The diagnostic rejects omitted,
duplicated, reordered or premature dispatches, including overflow.
The passive and CDP recording limits stay finite (384 each); only the
existing allowlisted, content-blind fields are captured. The complete
production input method is now exercised through the real diagnostic
recorder in a host-free regression test, with mocked CDP/pixel/focus
dependencies, to detect this contract mismatch before hosted runs.
The local environment passed all 20 runnable harness tests including
the Node observer; its sandbox denied AF_UNIX creation for the one
existing socket test. Full hosted CI remains mandatory.

No production input, timing, markers, physical mapping, peer decoding,
authorization, evidence, admission, attempt budget or release code was
changed in I508. This is not a physical PASS or permission to merge,
deploy, reset attempts, or install a successor.

## I512 — immutable successor source preparation only

PR 640 exact head `9cfb82aa51b5e10f62e224f3954bd8771d635f32`
passed complete CI 50818395294, PostgreSQL smoke 50818395379 and all
three jobs of Native RDP functional diagnostic 50818395419. All nine
private X11 real browser/RDP/GTK trials observed the entire gesture
sequence, exact independent readiness stages, 276 CDP samples and 210
passive browser events with zero dropped events; both browser focus
checks remained true. Every trial reported
REAL_BROWSER_RDP_GTK_REGRESSION_PASS_PHYSICAL_QUALIFICATION_FALSE.
This is engineering/CI evidence, never actual GNOME/Wayland physical
qualification, human attestation or promotion authority.

Squash-merged main `d820f642ae3e9fa5a1d1672556bb0d06afef06a8`
has the identical reviewed candidate tree
`fcd1f21a7de4a3327bd64a7c1e647eb51020d058` and passed push CI
50820063748. Automatic build admission 50821037986 reported
NO_NEW_BUILD_ELIGIBLE_SOURCE because the version/sequence remained
1.4.19/1269. Both current Render deployments remain on
`b0aedb8a119ae31776c360612227e54f83a033c6`; auto-deploy is off.
Do not patch the installed, immutable 1269 runtime (archive source
`fb146e6ba85b897acca42b34280935cbe6e25656`). The latest official
physical observation I504 was 29/33 PASS, zero FAIL and four
NOT_OBSERVED: the three native RDP functional gates and
livestream_tab_visibility_and_concurrent_remote_desktop. All three
automatic RDP attempts for the preceding physical epoch are retained.

Henrik authorized only source preparation of the possible immutable
successor. The exact predecessor registry revision 19 is unchanged,
closed, targets 1269, retains 1255/1268/1269, and has highest approved
identity 1.4.19/1269. The proposed next source identity is
1.4.20/1270; the visible GitHub tag, release and asset inventory has
no collision. Update only the two canonical source identity fields,
this evidence note, README and their checksum entries, preserving all
production I507/I508 changes, platform inputs, security policy,
reviewed registry, archives, existing gate predicates, build controls
and attempt history. Canonical automated build admission must
independently recheck reviewed predecessor, complete source integrity,
remote inventory, prior build attempt, platform and exact green main
CI before dispatching an unsigned build.

No merge, build dispatch, signing, release publication, deployment,
registration, installation, promotion, physical test or attempt reset
is authorized by this source draft. Existing release locks remain
closed. Any later immutable installation requires separately
authorized canonical technical review, genuine current-identity
qualification evidence and all original recovery and release
interlocks. Earlier 29/33 observations are not automatically transferred
to a new source or installation epoch.

## I595 — coordinated admission HTTP framing and content-free phase evidence

Physical audit I594 on 2026-12-22 in the current 1271 installation
(`3e3f11875cc783433386a4f9afa62384bfdd9580`; deployed runtime
`376fe9b557ee6026c28b8444ff7e98ecaf0d1429`) independently verified
functional RDP. Its earlier completed session contained a server-owned
coordinated START and CLOSE, zero viewer transitions, zero viewer rows,
and no coordinated browser receipt. The next attempt likewise received a
200 admission response immediately before its relay retired. The latest
reviewed observation is 30/33 PASS (calendar and the two coordinated
browser/control-room gates remain NOT_OBSERVED). HTTP status alone does
not establish that the agent accepted the response or that the browser ran.
The exact production response framing is not captured; the production root
cause remains unproved.

An isolated real standard-library HTTP decoder fixture reproduced a
specific transport incompatibility: the existing agent rejects a valid
200 chunked admission acknowledgement without Content-Length. The new
reader permits exactly one unambiguous length-framed or decoded chunked
response within the original operation-specific byte cap. It rejects
ambiguous/duplicate framing, unsupported encodings, wrong media types,
implicit EOF framing, empty, oversized and truncated bodies. Control
admission/close acknowledgements must still be exact boolean JSON; no
operation, URL, token, identity, authorization, lease, viewer, timing,
physical proof, or server receipt validation contract is changed.

The agent writes fixed operation, response outcome, framing or rejection
stage through the existing remote-desktop service logger. The browser
worker emits fixed milestones from admission to tab creation, activation,
playback, short switch, hidden/absolute expiry, restart and retirement.
No raw headers, response bodies, credentials, URLs, session identifiers
or exception messages are introduced into those diagnostics. The original
pending/cleanup semantics and independent functional RD proof remain.

Regression coverage exercises the real HTTP parser with fixed-length and
chunked JSON/HLS/transport-stream/MP4 bodies, bounds and framing rejection,
acknowledgement integrity, existing agent request ownership and correlated
worker admission/close. The complete CI, real browser/runtime exercise and
a fresh physical current-identity proof remain separate requirements.
This source change neither patches installed 1271 nor changes its release
identity or approved artifacts. No successor build, release, registration,
deployment, promotion, qualification PASS, or attempt reset is implied.

### I596 — pre-release proof through the actual HTTPS reader

The existing Chromium qualification fixture previously called its synthetic
media producer directly, bypassing the agent HTTPS reader. Keep its exact
owned-document, decoded-frame, short-hidden, hidden-expiry, absolute-expiry
and restart assertions, but route admission, viewer/media operations and
retirement through the real candidate agent request against a loopback-only
HTTPS fixture. Its private temporary trust anchor is explicitly trusted
with hostname and certificate verification enabled. Every response is
actually HTTP/1.1 chunked without Content-Length. Synthetic credentials,
media and geometry are never sent outside the runner; no installed runtime,
production database, release authority or physical proof is touched.

Local A/B through this real TLS fixture reproduced the original reader's
rejection after fixture admission (zero viewers). The I595 reader accepted
admission, heartbeat, manifest and segment, leave and close, retiring all
three owned fixture viewers. The full Chromium lifecycle through this
transport is independently required by the existing coordinated Python
worker CI job; it is not an additional physical or production test, and it
still cannot establish how Render framed the actual physical response.
No version or sequence bump is part of this test-only change.
