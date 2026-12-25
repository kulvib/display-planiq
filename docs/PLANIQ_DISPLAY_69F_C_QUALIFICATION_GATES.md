# 69F — current 33-gate qualification contract and historical 69F-C note

See [I669 · Isolated compatibility and closed promotion](CLIENTFLOW_I669_CLOSED_PROMOTION.md) for the 1273 evidence, new archive protocol, separate operator decisions and restart procedure.

See [I668 · Formal release review](CLIENTFLOW_I668_FORMAL_REVIEW.md) for the 1273 technical decision, approved archive replay and remaining distribution requirements.

[I667 · Machine acceptance and closed promotion review](CLIENTFLOW_I667_MACHINE_ACCEPTANCE.md) — All 33 checks including the scheduled calendar cycle remain mandatory. A successful observation schedules independent verification.

Gate inventory: I309, 2026-12-13; I335 source cross-check and current handoff below. This is the ordered gate index for
the current reviewed engineering exercise, not a replacement for the
executable verifiers or a promotion grant. For the source-to-release
sequence use [the release runbook](CLIENTFLOW_RELEASE_RUNBOOK.md) and
[mandatory compatibility policy](CLIENTFLOW_RELEASE_COMPATIBILITY_POLICY.md).
For the browser trust boundary use [live operator browser observation](CLIENTFLOW_LIVE_OPERATOR_BROWSER_OBSERVATION.md).
The original 69F-C historical design note is preserved verbatim below;
its private staging and human acceptance instructions are superseded for
the current ordinary workflow.

## I440 qualification checkpoint (2026-12-20, source-only)

The last official 1267 observation (workflow 50486421173, artifact 17308933310)
recorded 29 PASS, four NOT_OBSERVED and zero FAIL. Three native RD gates
share the missing genuine functional root/browser/relay exercise; concurrent
Livestream and ordinary RD also requires the independent trusted operator
browser receipt. The proposed 1268 candidate is not installed or accepted.
The independent CI input regression is engineering evidence only, not a
physical PASS; all 33 predicates and their freshness, boot, installation,
authority and deployment binding requirements remain exactly as below.

## Canonical gate inventory

The ordered identifiers are taken from
`backend/service1/clientflow_qualification_summary.py` (MACHINE_REQUIRED +
FUNCTIONAL_REQUIRED). The consumer is
`scripts/clientflow_automated_qualification.py`; producers are under
`backend/service1` or `scripts/clientflow_*`. The names below abbreviate
module prefixes where evident. The exact executable predicates, schema,
freshness constants and denial handling remain authoritative; this table
is an index of the actual predicate and producer, not a second gate engine.

| Gate | Independent verifier | PASS requirement / proof boundary |
| --- | --- | --- |
| `closed_order_policy` | `automated_qualification._observe_client` | Exact current registered policy has enabled=False. |
| `exact_source_control_binding` | `clientflow_closed_selection.require_observed_control` | Require the original source binding or verify the exact closed successor catalog, control, Git selection, authorization and committed transition. The order gate remains source-only. |
| `release_security_policy` | `managed.require_transition_security` | Current security floor, revocation and transition security are satisfied for the exact policy. |
| `quiescent_release_authority` | `managed.require_quiescent_release_authority` | Existing authority inventory is quiescent at the observation time. |
| `installation_and_recovery_interlocks` | `managed.require_managed_interlocks` | Existing managed install and recovery interlocks verified. |
| `retained_store_exact` | `automated_qualification._observe_client` | Caller-owned secure store lock and actual store verifier return True; no caller report substitute. |
| `reviewed_archive_provenance` | `automated_qualification._archive` | Exact policy target equals independently pinned archive snapshot, with approval/run/manifest/source-tree provenance. |
| `client_inventory_complete` | `automated_qualification._inventory` | Complete DB inventory without blockers, all identities known; selected client online with exact durable target. |
| `target_client_installation` | `managed.require_physical_target` | Authenticated completed exact target and live presence independently validated. |
| `authenticated_recovery` | `automated_qualification._recovery_check` | Verified authenticated recovery inventory; local return follows only the verified original incoming edge. Aggregate recovery exception below. |
| `live_domains_same_boot` | `qualification_live_runtime.observe_live_runtime` | Status/Display/System fresh durable online observations after latest installation, exact version and canonical common boot; independent LS/RD/Terminal domain identity and credential checks all PASS. |
| `live_kiosk_runtime_and_fullscreen` | `qualification_live_runtime._kiosk` | Current reported running/requested kiosk, PID, fullscreen measurement freshness and fullscreen state. Planned sleep is NOT_OBSERVED, not a failure or PASS. |
| `live_kiosk_lockdown` | `qualification_live_runtime._lockdown` | Schema 1, desired True, applied, enforcement.ok True. |
| `live_critical_services` | `qualification_live_runtime._services` | Every CRITICAL_UNITS status active. |
| `live_network_and_time` | `qualification_live_runtime._network` | Network ok/connected, NTP enabled/synced, timezone nonempty, fresh measured diagnostics and UTC time within defined skew. |
| `live_display_configuration` | `qualification_live_runtime._configuration` | Exact desired revision/schema, agent-version-specific wire schema, configured kiosk URL and identical reported refresh interval. |
| `live_update_inventory` | `qualification_live_runtime._inventory` | Broker socket, fresh apt-cache inventory and index, known counts/no error; fresh supported fwupd inventory with consistent count/availability and no error. |
| `exact_release_source_ci` | `qualification_source_ci.matches_source_observation` | Canonical successful source-CI observation matches immutable target source commit, not a different deploy SHA. |
| `current_boot_and_kiosk_content` | `qualification_live_runtime._kiosk_document / automated_qualification` | Authenticated decoded compositor surface for current running configured kiosk, with same-boot, fullscreen, lockdown and configuration gates PASS. This is software-rendered content, not a panel light measurement. |
| `remote_desktop_connect_and_login` | `clientflow_native_rdp_qualification.observe_functional` | Exact native browser/root/relay journal with real login, input and geometry proof. Transport alone NOT_OBSERVED. |
| `remote_desktop_pointer_click_drag_scroll_keyboard` | `clientflow_native_rdp_qualification.observe_functional` | Same independent functional journal and actual pointer/click/drag/scroll/keyboard exercise; cannot use transport or ordinary connected flag alone. |
| `remote_desktop_zoom_fullscreen_resolution` | `clientflow_native_rdp_qualification.observe_functional` | Same independent functional journal; actual zoom/fullscreen/resolution and geometry checks. |
| `livestream_actual_frames_and_proportions` | `clientflow_livestream_browser_qualification.observe` | Actual browser frames, native proportions, nonuniform decoded frames and independently bound expected visual content all True. Publication or unmarked decoded content alone NOT_OBSERVED. |
| `livestream_tab_visibility_and_concurrent_remote_desktop` | `clientflow_operator_browser_receipt.observe / automated_qualification` | Independent functional RD plus trusted ordinary browser playback, tab visibility and simultaneous native RD on the same runtime, deployment and boot, or the complete I664 joint functional proof. Concurrent publication alone stays NOT_OBSERVED. |
| `terminal_round_trip` | `clientflow_terminal_qualification.observe` | Authenticated current standard PTY challenge round-trip. |
| `file_transfer_round_trip` | `clientflow_file_qualification.observe` | Authenticated current private file area round-trip. |
| `shout_out_round_trip` | `clientflow_visual_shout_qualification.observe` | Actual authenticated compositor Shout and restored browser surface; overlay lifecycle alone NOT_OBSERVED. |
| `system_network_diagnostics_configuration_updates` | `qualification_control_room.observe / clientflow_operator_browser_receipt.observe / automated_qualification` | All live checks, the independently verified current five-domain projection and trusted ordinary rendering with automatic refresh on the same installation, boot and runtime, or the complete I664 joint functional proof including the same live and projection checks. |
| `browser_release_administration` | `qualification_release_administration.compare_projection / machine_browser_proof` | Closed exact release/version projection and both authenticated cycles; either trusted ordinary rendered/refresh/history receipt or independent v4 machine shared Releases proof (not a human receipt). First nine machine gates must PASS. |
| `selected_server_rollback` | `qualification_reentry.observe_cycles` | Verified closed authenticated Server rollback and matching return journal. |
| `selected_local_rollback` | `qualification_reentry.observe_cycles` | Verified closed authenticated Local rollback and matching return journal. |
| `forward_reinstall_after_selected_rollback` | `qualification_reentry.observe_cycles` | Verified authenticated forward reinstall after at least one selected rollback; both separate rollback gates are independently required. |
| `calendar_scheduled_sleep_wake_reboot` | `qualification_live_runtime.verify_calendar_cycle / _observe_calendar` | Actual scheduled off/wake chronology, exact client/credential/revision and installation, cross-boot reboot and restored kiosk; manual override, stale cycle or absent schedule proof does not pass. |

### State and scope

Machine structural checks fail closed if the exact assertion raises its
denial exceptions. The runtime producer returns NOT_OBSERVED if current
installation/presence prerequisites cannot be established; within an
observed runtime a violated predicate is FAIL except explicitly recognized
pending states (e.g. scheduled display sleep). Functional producers return
PASS only from the verified evidence, FAIL on invalid evidence as specified
by the consumer, NOT_OBSERVED for missing proof or unmet prerequisites.
An isolated synthetic browser, CI, transport, availability or aggregate
publication is never reclassified as physical input/pixel/ordinary login
proof. A prior installation, boot, credential, policy or runtime may not
satisfy a current gate.

Every selected observed client runs all 33 checks. The aggregate contract
rejects missing/extra gates, mismatched counts, false authority claims and
empty-fleet PASS. The reviewed exercise scope selects at most one client
and independently reports approved fleet size; do not confuse this with
measured 100-client deployment. The exact release recovery aggregate has
its separately validated coverage rule (verified, absent, unavailable,
not_observed): at least one actual verified recovery, no unavailable or
unobserved coverage, without cloning per-client PASS. Other gates require
all clients in the observed scope. Both authorization flags in the
observation remain false even at 33/33; independent promotion admission
must revalidate the evidence and existing authority. No manual gate setter.

## Historical I309 reviewed checkpoint, not a new physical result

- PR #615, pre-I309 HEAD eff67e4d023e4d64be70fb29e0d1909cba487abe:
  CI 49098982438, PostgreSQL 49098982487, Chrome 49098982443 all successful;
  backend 5741 passed, 2 skipped, 20 subtests passed. The PR contains
  99 changed files and 33 commits relative to main. Main push CI
  48995966722 successful on dc52917298d3fba4ed85b7af557f0fd1613d6c3d.
- Render 2026-12-13 10:36:27 UTC: same main, release 1.4.15/1265,
  1 observed client, 27 PASS/0 FAIL/6 NOT_OBSERVED, no promotion authority.
  Missing: three RD gates, LS visibility/concurrency, Control Room and
  Releases. Calendar and LS actual content were not blockers in this
  observation; a successor must independently re-establish their proof.
- On 1265 the physical RD worker attempts are exhausted; prior physical
  journal reached exercise_complete and browser_retired but failed cleanup
  (I294 in #614). I294's ordering correction is on the review branch,
  not installed. Do not reset the attempt budget or reinstall 1265 merely
  to reproduce uninstalled code.
- Main keyless run 49097480600: actual observation and key possession
  verified, machine browser read pending. Its old output cannot
  distinguish initial read, refresh or finalization; do not guess the
  reason. I309 adds fixed pending-stage logs and validated aggregate
  operator-browser readiness only. No identities, credentials, response
  bodies or raw errors logged. Pending does not grant authority.

## I335 — current source and unresolved physical evidence

All 33 ordered identifiers match MACHINE_REQUIRED + FUNCTIONAL_REQUIRED, including LIVE_REQUIRED, at the initial #624 source. No predicate changes. Main 925e8721 is green (49164987968); latest documented pre-sleep 1266 result on deployed backend 5e0d1669 was 27 PASS, 0 FAIL, 6 NOT_OBSERVED ([I330](https://github.com/kulvib/display-planiq/issues/614#issuecomment-7679714631)). Historical counts, not current post-wake or candidate result.
The six missing gates were calendar_scheduled_sleep_wake_reboot, remote_desktop_connect_and_login, remote_desktop_pointer_click_drag_scroll_keyboard, remote_desktop_zoom_fullscreen_resolution, livestream_tab_visibility_and_concurrent_remote_desktop and system_network_diagnostics_configuration_updates. Native worker 1266 attempts reached mapped surface but failed pointer pixel comparison; #622 adds a distinct neutral-arm visual checkpoint, not a new gate. Actual ordinary manual RD success and fixture CI cannot substitute for independent current journal evidence. Missing protected workstation key/incomplete actual signed ordinary report still blocks the ordinary receipt path. The v4 scoped machine Releases receipt was verified separately; no expansion of authority.
Calendar pending reasons include scheduled_off, prior_schedule_revision, manual_override and reboot_not_yet_observed; wait for actual scheduled wake/reboot and restored kiosk before asserting PASS. Invalid evidence is FAIL, missing prerequisites NOT_OBSERVED. Consult exact reason codes in clientflow_qualification_summary.py. Fresh report must match installed release, credential, policy, boot and current runtime. Do not erase old attempts or manufacture observation. Candidate 1267 (draft #624) is not deployed; all installation-dependent gates must be independently re-established.

## Closure sequence and explicit trust boundary

1. Review the complete branch (including Chrome platform, versioned profile,
   kiosk cursor, RD worker cleanup, HLS proof, shared presentation and
   ordinary browser admission); exact green PR CI before merge, then exact
   green main push CI. Source tests cannot prove the actual successor.
2. Follow the runbook for reproducible candidate build, exact artifact
   approval/independent archive/recovery and local-pair registration,
   coordinated frontend/backend deployment and controlled ordinary release
   exercise. Preserve central and permanent local three-release limits;
   no routine pilot, no manual acceptance UI, no unnecessary deployments
   or reinstalls. Verify actual Chrome executable/profile and 5s cursor
   behavior, including legacy-profile rollback and natural calendar.
3. Independently observe current native RD functional journal, both
   authenticated Server/Local rollback-return cycles, and live machine
   v4 shared Releases proof. The previous installation evidence is not
   the next installation's evidence.
4. The current ordinary runner requires an independently protected
   workstation signing key and ordinary active non-impersonated user
   login. I247 provisioning plus I308 exact fingerprint/runtime admission
   are the existing approved path for an engineering browser test. The
   ordinary receipt needs actual RD/LS tab behavior and Control Room values
   and refresh. Missing genuine historical human receipts remain absent;
   the independent v4 Releases path can verify its separate shared surface.
   The current machine OIDC identity has no authority for ordinary RD or
   private Control Room data. It cannot replace this ordinary receipt.
   A fully unattended producer with equivalent actual functionality and
   least-privilege authority remains an architectural requirement, not a
   completed feature. Do not silently mint a user/session or reclassify
   scoped read-only proof. Attended engineering login is not a permanent
   superadministrator manual acceptance action.
   I315-C8 coordinates the local private Control Room read with the resumed
   child of the authenticated RD/LS browser exercise. The existing Status
   responses carry a short-lived Boolean readiness hint only, without an
   additional database query, user identity, lease or permission. Explicit
   pre-lease pending may retry on a subsequent positive hint; once a lease
   may have been issued, the original 480-second cooldown remains. Older
   backends retain checkpoint-only polling. This is scheduling integration,
   not a replacement for the ordinary UI trust boundary above.
   I315-C9 preserves the previously verified functional and coordinated
   session when a later bounded attempt is needed solely for a missing
   eligible local Control Room receipt. Both the RD three-attempt/cooldown
   limit and the independent private read budget remain in force. A combined
   supporting observation additionally requires the exact resumed-child
   media generation and both private read timestamps within that child's
   verified visible interval. A missing correlation does not invalidate
   otherwise independent valid receipts or establish ordinary operator UI PASS.
5. Verify the fresh complete exact 33-gate report, independently recheck
   promotion eligibility and only then close #614; complete final document
   consolidation and actual deployed-version verification before closing
   #613. This index does not claim that broader documentation audit,
   unattended authority design or physical qualification is complete.

## Historical 69F-C note (superseded target design, retained evidence)

# 69F-C – qualification staging and unified recovery gate

Draft continuation; no live changes or deployment authority. A separately
reviewed future edge can be privately staged via the existing descriptor-bound
publisher with --qualification. The three ordinary TAR files must be exact and
unchanged; --publish cannot be combined with qualification. The existing
stage copy, reserve, hash, inode and crash-reconciliation rules are reused.
The ordinary artifact endpoint is deliberately unchanged by this commit.
Backup fails closed during a preregistered qualification/rotation interval,
rather than claim a complete new recovery ZIP while omitting its fourth TAR.
The existing verified backup and independently verified candidate archive must
be preserved. Restore of a normal three-package ZIP remains unchanged.

The actual physical-acceptance API, preview, stored evidence and promotion
recheck now require a selected authenticated recovery deployment for the exact
client and release. A separate human reference remains required. The proof
is persisted and compared again before promotion; the completion must precede
acceptance. Readiness reports the same two recovery directions and checks
that recorded acceptance is bound to the machine evidence. An old free-text
attestation alone is insufficient. No automatic human physical acceptance.
The integration fixture exercises real rollback start/terminal events followed
by normal retry and acceptance, rather than mocking the selected proof.

Still required: explicitly reviewed one-client qualification order authority,
authenticated private artifact serving, a release-bound bounded fault exercise
on the real immutable candidate, and controlled transition to the normal
three-package registry. No candidate bytes or future edge registered yet.
No production merge/deploy or physical test until these gates are complete.

## I569 — two diagnostic tracks, unchanged full qualification contract

The approved acceleration design distinguishes the 32 ordinary checks from
the one actual scheduled sleep/wake/reboot check. The initial
`qualification_tracks` view validates the complete existing report before
subtracting exactly the calendar gate from ordinary diagnostic totals.
Empty or invalid coverage cannot pass. Calendar PASS, FAIL and NOT_OBSERVED
remain distinct, and the original full 33-gate counts and blockers remain
authoritative. These track diagnostics do not grant any release authority.
The formal admission split requires separate dependency-aware calendar
impact verification, including fail-closed handling of uncertain impact.
A calendar-related change still requires a genuine current cross-day cycle.
See I569 in the [release runbook](CLIENTFLOW_RELEASE_RUNBOOK.md) for the
verified baseline, remaining automation and timing goals.

I569-B adds the independent calendar-impact review in the existing keyless
workflow. Only a verified unchanged comparison of both immutable source
trees to the documented 1270/0019945a calendar baseline can defer a
NOT_OBSERVED calendar for ordinary qualification review. Changed or
unclassified paths, unavailable Git objects, and actual calendar FAIL
cannot be excused. The 33-gate contract and authorization flags still
remain unchanged. The decision has its own artifact, not a calendar PASS
or release authorization.

I569-E strengthens the existing supporting coordinated machine evidence
with a versioned, conservatively bounded 27–30 second actual tab switch
and independent server chronology, and adds exact shared ordinary System
read values to the local Control Room's two real browser reads. This is
not an ordinary interactive login or a change to any official PASS
predicate. See the runbook for compatibility and the remaining evidence
boundary. The authenticated ordinary signed browser requirement and
all release authority interlocks remain in force.

I569-F versions the private local Control Room receipt to require exact
five-domain rendered observations on both measured reads, document
continuity and the existing independently reverified lease/asset/pair
bindings. The coordinated v2 tab-switch and private read pair must be
linked inside the same authenticated RD/HLS child window for the
separate `unattended_browser_candidate.review_ready` diagnostic.
The reviewed machine Releases receipt and independent live/RD/frame
checks must also PASS. This diagnostic is not an alternative PASS path;
it deliberately leaves both ordinary browser gates NOT_OBSERVED until
the remaining equivalence and authority review is separately approved.
Legacy supporting proofs remain readable, but cannot claim review-ready.


## I664 · Paired machine proof for two functional checks

The [functional and authority review](CLIENTFLOW_I664_BROWSER_QUALIFICATION.md)
defines an alternative for exactly the two rows above. It supersedes the
I569-F diagnostic-only boundary for a fresh, complete machine pair. The
`review_ready` diagnostic itself has no authority. The ordinary signed
browser path and the separate calendar and release conditions are unchanged.
