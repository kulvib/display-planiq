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
