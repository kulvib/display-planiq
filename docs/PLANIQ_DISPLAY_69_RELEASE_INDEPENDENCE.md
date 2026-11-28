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

## Proposed subsequent client lifecycle: suspend and selective retire

Keep reversible subscription suspension separate from irreversible retirement
and backend record purge. Existing local wipe.py and lifecycle.py are
building blocks, not a remote retirement protocol: permanent backend deletion
can remove credentials and deployment evidence before a remote client
acknowledges local cleanup. Do not expose the current local wipe as a remote
shell command or call it from an unpaid-invoice trigger.

Recommended future design (requires review of hardware ownership, customer
contract, and privacy retention):
- Suspend ordinary access first; retain the client identity and audit record.
- Explicit irreversible retire request, superadmin step-up, exact client and
  organization confirmation, reason, second-person approval for high-impact
  requests, immutable idempotency ID, bounded validity and cancellation before
  claim. No arbitrary commands, paths or bulk action by default.
- Durable restricted retirement channel with an identity-bound authenticated
  command; fence all ordinary sessions and new commands, without disabling
  the only channel capable of completing retirement. Offline stays pending,
  not verified. Retry/reconnect without executing a stale request against a
  re-enrolled client.
- Local least-privilege cleanup worker verifies its own enrollment generation
  and owned resources, preserves OS and unrelated customer accounts/data,
  removes only ClientFlow-owned credentials, cached content/browser profile,
  managed runtime/state and proven owned service/autologin/sudoers definitions.
  Restore only settings ClientFlow changed, with ownership/conflict checks.
  Never remove customer access or change networking indiscriminately.
- Durable progress and authenticated completion receipt; separate final
  credential revocation/tombstone. If final receipt is lost, status remains
  unverified and requires local evidence; no claim that an offline/unreachable
  host was wiped. No automatic re-enrollment with old credentials.
- Local unlink is not forensic disk sanitization. If stronger erasure is
  required, independently design encrypted managed-data storage and key
  destruction or an owner-approved device disposal procedure.
- Keep minimal necessary audit evidence per contractual/legal retention;
  purge customer content and credentials separately, not before evidence is
  captured. Add fault, replay, cross-tenant, offline and partial-cleanup tests
  on disposable hardware. No production retirement operation is authorized
  or implemented by this batch.
