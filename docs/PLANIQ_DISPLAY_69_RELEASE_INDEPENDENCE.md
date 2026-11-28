# Phase 69 — release independence and safe retention

## Baseline and acceptance boundary (2026-11-28)

Operator reported 25/25 functional physical checks on Viborg1 after normal
Control Room deployment 92e7df3c-0d5e-4546-8460-8f54eadc973b. Read-only backend
review reported succeeded, observed 1252, previous 1251, authenticated outcome,
canonical presence, exact store, no active deployment and no unacknowledged
recovery failure. This does not prove a failed update recovers. The first
update used the 1251 updater. The active standard remains 1251 revision 3;
1252 is a proven installed candidate, not formally promoted. Independent
physical recovery and off-host database restore remain outstanding. Do not
invent acceptance or a reviewer. No new package, live mutation or deletion
is authorized by this phase draft.

## Target architecture

Separate append-only registration (identity, digest, approval, certified
compatibility and security revocations), installed evidence, package location
and operation authority. Render steady state: three most recent safe approved
packages, subject to exact catalog/active-order/repair pins. GitHub: same
three plus necessary intermediates and independently required recovery
packages. A historical installed source alone is not a package pin.
An unknown/offline client is not absent: use durable installation evidence
and fail closed if it cannot be resolved. Keep all existing data until a
complete dependency audit, exact destination-byte proof and guarded execution.

## Delivery sequence in the same draft

1. Pure retention/compatibility planning with exact snapshot inputs, complete
   inventory, security policy and protected artifact dependencies. Historical
   graph paths are planning evidence only, not current execution authority.
2. Integrate permanent source identity admission: prove authenticated completed
   deployment/enrollment and recovery history independent of stored source TAR.
   Preserve exact credential, platform, security floor, canonical presence,
   active deployment and recovery restrictions. Do not weaken download or
   activation checks for target bytes. Cover closed and active policy modes,
   including old registered runtime without a TAR and revoked/unknown runtime.
3. Certify explicit forward transitions independent of source retention.
   Actual client updater compatibility, package format and migration are
   required. Multi-hop routes require reviewed authorization at every step;
   do not infer direct compatibility from a version interval or chain alone.
4. Generic read-only inventory of every non-deleted client, active orders,
   enrollment, rollback/recovery and catalog pins; compare artifact bytes and
   approval identities on both stores. Design resumable staged publication
   and locked revalidation before deletion, no pruning on partial evidence.
   No automatic deletion until reviewed live proof and independent backup.
5. Tests: mixed/offline fleets, >=100 clients, unknown and revoked versions,
   failed recovery, interrupted publication, absent/corrupt target bytes,
   concurrent order/cleanup and stale/replayed evidence. Separate functional
   physical test of an approved subsequent candidate and bounded failure
   injection with repair path. Do not downgrade 1252 to manufacture evidence.

The pure planner is deliberately not wired to runtime endpoints or a cleanup
executor yet. It cannot authorize deletion or deployment. Future integration
must distinguish actual byte-verified inventory from registry metadata, and
must verify current active-revision authority for every operation. Formal
promotion is a separate reviewed process; phase 69 code review may proceed
without falsely recording recovery or promotion.


## Source identity separation (second implementation batch)

Explicit secondary edges in the active revision may point from an older
registered source outside the retained inventory. The primary stable catalog
and target remain retained pins. Security checks apply to the selected source
and target at client validation, queue admission and artifact/activation
access, not merely the primary policy. The generic native RDP path uses
registered identity, platform, central revocation and installation evidence
instead of opening an installed version's TAR. Existing legacy bootstrap
paths without managed proof retain their original admission rules. Target
artifact validation at publication/download/activation remains unchanged.
No historical direct edge has been added to the live registry; no new
compatibility certification is implied by synthetic tests.

## Phase 71 proposed client lifecycle: suspend, resume and selective retire

Operator decision: suspension disables customer use and kiosk content, NOT
PlanIQ superadministrator management. Keep subscription entitlement distinct
from enrolled device identity, connectivity, authorization and release safety.
This replaces the earlier proposal to fence ordinary administrative domains
at suspension. No runtime, schema, client package or destructive command is
changed by this documentation.

### Reversible suspension

- Model desired and observed entitlement separately, with monotonic revision,
  immutable client/organization and enrollment generation, authenticated
  acknowledgements, retry/reconciliation and audit. Connectivity is orthogonal:
  an offline client is not a suspended client, and a pending suspension is
  not a confirmed local suspension.
- Suspended denies customer/organization access and customer content delivery,
  including existing customer sessions and cached/alternate content routes.
  Keep enrolled device identity, status, system and management credentials,
  update authority and superadministrator access to all existing management
  functions (RD, Livestream, Terminal/files, diagnostics, configuration, power,
  ClientFlow/Ubuntu/firmware updates). Existing security, step-up, compatibility
  and recovery gates continue to apply. No automatic privilege elevation.
  Access must remain contractually authorized and restricted to device
  administration; do not extend access to unrelated customer data.
- Stop the kiosk browser and prevent kiosk watchdogs, autostart, power schedules,
  reconnect and reboot from starting customer content while suspended.
  Preserve the managed graphical session and capture infrastructure needed
  by RD/Livestream. Operator decision: show an explicit local suspension screen
  ("Klienten er suspenderet"), without access to the Ubuntu desktop or cached
  customer content. The screen must work offline after acknowledged suspension.
  Suggested neutral help text: contact the administrator; do not disclose
  billing details or the reason for suspension. Administrative maintenance is allowed
  but must not bypass customer entitlement. Ensure kiosk does not reappear
  merely because an administrator restarts the browser or device.
- Persist authenticated suspension locally across restarts and loss of network.
  Deny customer content centrally immediately. Offline suspension remains
  pending until local acknowledgement; cannot guarantee immediate removal of
  already cached content on a disconnected machine. An offline entitlement
  lease may bound cached playback if explicitly designed and agreed, but
  ordinary outages must not themselves silently trigger destructive action.
  Lease duration and outage grace remain separate design decisions.
- Resume only on a newer authorized revision, with fresh local acknowledgement
  and normal runtime/security gates. Restore normal kiosk/calendar behavior
  without reinstalling or rotating identity merely because of suspension.
  Do not resume a claimed retirement or retired enrollment.

### Irreversible retirement (separate from subscription and purge)

Existing local wipe.py and lifecycle.py are building blocks, not a remote
retirement protocol. Permanent backend deletion can remove credentials and
deployment evidence before a remote client acknowledges cleanup. Do not expose
the current local wipe as a remote shell command, or call it from an unpaid
invoice, ordinary suspension or subscription cancellation automatically.

- Final contractual offboarding: check ownership, continued authority to
  administer, exact client/organization, enrollment generation and local
  customer access. A superadmin explicitly requests selective retirement,
  reauthenticates, supplies reason and confirms irreversible consequences.
  Recommend independent approval for destructive/high-impact actions.
  No arbitrary commands, paths or bulk action by default.
- Durable idempotent retirement request, bounded validity and cancellation
  only before claim. While awaiting claim, keep suspension and authorized
  management access. At irreversible claim, fence concurrent ordinary sessions
  and new commands (including admin operations that conflict with cleanup);
  preserve only the restricted identity-bound retirement/receipt channel.
  Block during active activation/recovery or other conflicting operations.
  Offline remains pending; expired or superseded requests must not run.
- Local least-privilege cleanup worker verifies the exact enrollment
  generation, command authorization and owned resources, preserves OS,
  networking, unrelated customer accounts/data and legitimate owner access.
  Remove only ClientFlow-owned credentials, cached content/browser profile,
  managed runtime/state and proven owned service/autologin/sudoers definitions.
  Restore only settings ClientFlow changed, with ownership/conflict checks.
  Verify customer access before removing any ClientFlow-created local admin
  account that may be the only working administration path.
- Durable progress and authenticated completion receipt, then final credential
  revocation/tombstone. The protocol must accurately distinguish completed
  managed-data cleanup from any final local removal that cannot be observed
  remotely. Lost receipt or partial cleanup remains unverified; require
  trusted local evidence rather than claim success. Never run old requests
  against a new enrollment. Reuse requires fresh explicit enrollment.
- Separate retirement from backend record purge. Keep minimal necessary audit
  and status evidence per contractual/legal retention; purge customer content
  and credentials separately, not before evidence is captured. Local unlink
  is not forensic disk sanitization. Stronger erasure requires independently
  designed encrypted managed-data storage/key destruction or an owner-approved
  disposal procedure.
- Acceptance: active/suspended/resumed, role/tenant isolation, admin RD and
  Livestream while kiosk is stopped, reboot/reconnect/watchdog persistence,
  updates while suspended, offline and stale-command handling, conflicting
  actions, replay, partial cleanup and failed receipt on disposable hardware.
  No production retirement operation is authorized or implemented by this batch.

Future UI: client status and observed state in Control Room and client list;
separate Suspend/Resume actions, and a clearly segregated irreversible
retirement workflow. The explicit local suspension screen is approved in
principle; its exact visual design, offline policy, retention durations and
approval roles need review before implementation.
