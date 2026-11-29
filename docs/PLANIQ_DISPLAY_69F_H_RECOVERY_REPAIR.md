# 69F-H · Recovery repair boundary (draft, 2026-11-29)

## Physical observations

Viborg1 (client 3), deployment 04af4495-7b30-46ff-89f2-6b409876845d.
1252 → privately staged approved 1253. Authenticated arm, download, verify,
stage and activation-start succeeded. The intended exit 42 occurred at
11:59:24 CET before stable-host promotion. Both rollback attempts restored the
1252 symlink but failed display-runtime health while waiting for the graphical
session; systemd start-post timed out at 90 s. The backend received
recovery_failed at 12:03:38. With the local kiosk Wayland session active and
unlocked, canonical recover-failed-update succeeded at 12:45:54. Original
failure events remain; activation intent is clear, high-water remains 1253,
1253 remains staged and the exact installation coordinator is retained.
All eleven checked units are active; no failed units or pending jobs;
NeedDaemonReload=no. Operator reports physical functions work.

Render main 768a12ccc7e08575659b6ba10c9618e895269606, qualification disabled,
closed standard 1251/revision 3, no active order. Read-only H1 reports
installation_in_progress_or_failed for native RDP and installation evidence
blocked: Genopretning er ikke verificeret. This is admission, not a FreeRDP
transport regression.

## Non-negotiable invariants

- Keep original recovery_failed and both local failure events immutable.
- Do not use manual repair as automatic recovery qualification or promote 1252.
- Preserve exact approved artifacts, retention, high-water, and identity.
- No direct SQL status changes, journal edits, coordinator deletion, disabled
  health gates, blanket RDP bypass, paid infrastructure or fleet opening.

## Required continuation in this draft PR

1. Machine proof: DPoP-authenticated, exact historical deployment/client/scope
   and original credential, failed and restored snapshots, prepared tree and
   actual committed recovery history, current health/NeedDaemonReload, exact
   coordinator. Separate append-only event; never synthesize rolled_back.
   Machine credential is not hardware remote attestation.
2. Operator proof: superadmin step-up, explicit physical acceptance of repair,
   exact machine proof digest, current canonical presence. Existing human ACK
   alone is insufficient for managed release provenance.
3. Two-phase coordinator close: verify server receipt before exact CAS release;
   finalize via authenticated idempotent event after local release; recovery
   gate stays closed until final verification. Lost responses and restart
   must be recoverable without deleting evidence or opening a new order.
4. Historical installation proof: re-prove original successful source and every
   subsequent tail row; separately accept validated completed repair for runtime
   admission, never for signed automatic recovery classification. Keep security,
   organization, credential and release checks. No RDP transport change.
5. Qualification/retry: physically attended authorization must not strand the
   kiosk in an inactive virtual terminal; check active local Wayland before
   activation, return to GUI immediately after arming. For a future corrected
   client, defer activation before quiescing if session not ready, then safely
   resume recovery with bounded durable state when session returns. Distinguish
   absent session from unhealthy active GUI; do not silently waive readiness.
   Preserve maintenance visibility and fail-closed boot rules.
6. Frontend: distinct local repair pending / verified / acknowledged / finalized
   state; explain native RDP fallback, no false success, no synthetic progress.
7. Test actual DPoP + PostgreSQL path, wrong ID/scope/credential/release, stale
   status, duplicate/mismatched receipts, partial finalization, reboot,
   concurrent install, fail-closed recovery, UI and existing signed proof.
   Physical retry is separate from original failed test. Verify exact immutable
   source eligibility and equal-sequence staging before retry. No new candidate
   or archive mutation until release plan is independently reviewed.

## Initial code in this draft

Normalize inherited setgid only on a newly created empty private stage under
the store lock (never on existing directories). Record bounded canonical
failed unit names in future transaction health failures. Regression coverage
for both. Neither change alters the existing signed 1252 or 1253 bundle.
The next draft commit adds a separate three-stage machine report, operator
step-up acknowledgement, and machine finalization. Historical gates require
all three before accepting a managed failed row as restored installation
evidence. The root helper re-proves committed journal, exact immutable source,
target, high-water and service health; it releases only the exact coordinator
binding after acknowledgement and supports retry after a lost response.
The administration UI exposes the separate repair step on recent failures.

This remains draft: validate actual DPoP/HTTP/PostgreSQL transactions,
cross-plane races, UI review, the full CI matrix, and session-aware forward
activation/recovery. The source and target TARs remain immutable. Neither
manual repair nor this draft is a successful automatic recovery qualification.
Do not merge or deploy until these open items are resolved.


## H3 session and finalization boundaries

Future source controllers read logind seat0 before requesting activation;
they never switch VTs or unlock a session. A staged order remains cancellable.
For an exact predecessor-only display health failure with a missing session,
the controller journals a maximum 600-second recovery wait and reports
rollback_started. It retains the original intent and installation reservation,
rechecks the same authenticated deployment, and makes at most one deferred
retry. Other failures use the original fail-closed path. Expiry preserves
recovery_failed; no service health check is waived. A terminal backend result
does not erase an unresolved local recovery journal. A durable completed
restoration is re-proved before retry/report after interruption.

The root repair helper now serializes with the controller and transaction
locks, writes a root-owned exact finalization receipt before releasing the
coordinator, and requires that receipt to resume after a lost response.

HTTP regression coverage uses the real Update DPoP authentication and replay
storage with an isolated SQLite fixture, real authorization/event handlers,
step-up acknowledgement, and native RDP admission before/after finalization.
A separate automatic rollback test is preserved. These are synthetic tests;
the new controller cannot run from the immutable approved 1252 or 1253 TAR.
The physical retry on 1252 therefore still requires immediate return to its
unlocked kiosk session after local console arming. New controller behavior
requires a later approved client artifact; no existing TAR is rewritten.

Open: verify the newly added tests and actual PostgreSQL/runtime integration,
verify the helper physically before claiming restored RDP, review cancellation
of a staged order while waiting for the kiosk, and review the next release
build policy. No changes to production, approval, retention or fleet authority.


## H3 follow-up verification

The first H3 CI run reached the end of the repair HTTP chain; native admission
was denied because the test's imported catalog reader still used the historical
1248 fixture. Bind both order and RDP modules to the same exact closed 1251
catalog, not a bypass of admission. Run the same real DPoP/admin/admission
test in SQLite and an isolated random schema on the existing local CI
PostgreSQL service. No test may connect to an external/production database.

A staged/observed controller whose active order disappears must obtain a
separate DPoP-authenticated terminal pre-activation proof. The endpoint
requires exactly one matching cancellation/failure event and no activation,
rollback or success evidence. Only a matching untouched local state and
coordinator binding may be closed. An absent endpoint or ambiguous result
does not release the reservation. Tests cover no proof, wrong proof and
exact closure. The controller's verified release state remains immutable.
